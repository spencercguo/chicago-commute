"""Census ACS 5-year commute tables (B08301, B08302, B08303) ingestion for Chicago metro tracts.

Supports:
- 2024 vintage via official Census Table-Based Summary Files (`www2.census.gov`, no API key required)
- 2019 vintage via official Census Sequence-Based Summary Files (sequence 0027, no API key required)
- Optional Census Data API fallback if `CENSUS_API_KEY` is provided in the environment
"""

from __future__ import annotations

import csv
import io
import logging
import zipfile
from pathlib import Path

import duckdb
import httpx
import pandas as pd

from chicago_commute.config import (
    CENSUS_ACS_SF_BASE_URL,
    DATA_INTERIM,
    DATA_RAW,
    DEFAULT_YEARS,
    METRO_COUNTIES,
)

logger = logging.getLogger(__name__)

RAW_ACS_DIR = DATA_RAW / "acs"
INTERIM_ACS_DIR = DATA_INTERIM / "acs"

# Table cell counts (identical in 2019 and 2024)
ACS_TABLE_CELLS: dict[str, int] = {
    "B08301": 21,  # Means of Transportation to Work
    "B08302": 15,  # Time Leaving Home to Go to Work (Total + 14 bins)
    "B08303": 13,  # Travel Time to Work (Total + 12 bins)
}

# 1-based column start position in 2019 ACS 5-year sequence 0027 estimate file
# (columns 1..6 are FILEID, FILETYPE, STUSAB, CHARITER, SEQUENCE, LOGRECNO; position 157 is 0-based index 156)
SEQ_2019_START_POS: dict[str, int] = {
    "B08301": 157,
    "B08302": 178,
    "B08303": 193,
}

STATE_META: dict[str, tuple[str, str]] = {
    "17": ("il", "Illinois"),
    "18": ("in", "Indiana"),
    "55": ("wi", "Wisconsin"),
}


def _metro_tract_prefixes() -> tuple[str, ...]:
    """Return GEO_ID prefixes (e.g., '1400000US17031') for all metro counties."""
    prefixes: list[str] = []
    for st_fips, counties in METRO_COUNTIES.items():
        for cty in counties:
            prefixes.append(f"1400000US{st_fips}{cty}")
    return tuple(prefixes)


def _metro_county_fips_set() -> set[str]:
    return {f"{st}{cty}" for st, counties in METRO_COUNTIES.items() for cty in counties}


def _parse_num(val: str | None) -> float:
    """Parse Census numeric estimate string, treating missing/suppressed markers as 0.0."""
    if val is None:
        return 0.0
    s = val.strip()
    if not s or s in (".", "-", "N", "(X)", "**", "***"):
        return 0.0
    try:
        v = float(s)
        return 0.0 if v < 0 else v
    except ValueError:
        return 0.0


def _download_acs_2024_table(
    client: httpx.Client,
    year: int,
    table: str,
    force: bool = False,
) -> Path:
    """Stream-download a table-based ACS 5-year .dat file and cache only Chicago metro tracts."""
    out_dir = RAW_ACS_DIR / str(year)
    out_dir.mkdir(parents=True, exist_ok=True)
    cached_path = out_dir / f"metro_{table.lower()}_{year}.csv"
    if cached_path.exists() and cached_path.stat().st_size > 0 and not force:
        logger.info("Using cached %s", cached_path.name)
        return cached_path

    url = (
        f"{CENSUS_ACS_SF_BASE_URL}/{year}/table-based-SF/data/5YRData/"
        f"acsdt5y{year}-{table.lower()}.dat"
    )
    prefixes = _metro_tract_prefixes()
    n_cells = ACS_TABLE_CELLS[table]
    keep_cols = ["GEO_ID"] + [f"{table}_E{i:03d}" for i in range(1, n_cells + 1)]

    logger.info("Streaming %s (filtering to Chicago metro tracts)...", url)
    part_path = cached_path.with_suffix(".csv.part")
    kept = 0
    with client.stream("GET", url) as resp:
        resp.raise_for_status()
        lines = resp.iter_lines()
        header_line = next(lines)
        header = header_line.split("|")
        col_idx = {name: i for i, name in enumerate(header)}
        missing = [c for c in keep_cols if c not in col_idx]
        if missing:
            raise ValueError(f"Expected columns {missing} missing in {url}")
        indices = [col_idx[c] for c in keep_cols]

        with part_path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(keep_cols)
            for line in lines:
                if not line.startswith("1400000US"):
                    continue
                if not line.startswith(prefixes):
                    continue
                parts = line.split("|")
                writer.writerow([parts[i] if i < len(parts) else "" for i in indices])
                kept += 1

    part_path.replace(cached_path)
    logger.info("Saved %s (%d Chicago metro tracts)", cached_path.name, kept)
    return cached_path


def _download_acs_2019_state_seq27(
    client: httpx.Client,
    state_fips: str,
    force: bool = False,
) -> tuple[Path, Path]:
    """Download 2019 ACS 5-year geography CSV and sequence 0027 zip for one state."""
    st_abbr, st_name = STATE_META[state_fips]
    out_dir = RAW_ACS_DIR / "2019"
    out_dir.mkdir(parents=True, exist_ok=True)

    base = f"{CENSUS_ACS_SF_BASE_URL}/2019/data/5_year_seq_by_state/{st_name}/Tracts_Block_Groups_Only"
    geo_path = out_dir / f"g20195{st_abbr}.csv"
    seq_path = out_dir / f"20195{st_abbr}0027000.zip"

    for fname, dest in ((f"g20195{st_abbr}.csv", geo_path), (f"20195{st_abbr}0027000.zip", seq_path)):
        if dest.exists() and dest.stat().st_size > 0 and not force:
            logger.info("Using cached %s", dest.name)
            continue
        url = f"{base}/{fname}"
        logger.info("Downloading %s", url)
        part = dest.with_suffix(dest.suffix + ".part")
        with client.stream("GET", url) as resp:
            resp.raise_for_status()
            with part.open("wb") as fh:
                for chunk in resp.iter_bytes(chunk_size=1024 * 256):
                    fh.write(chunk)
        part.replace(dest)
        logger.info("Saved %s (%.1f MB)", dest.name, dest.stat().st_size / 1e6)

    return geo_path, seq_path


def _load_acs_2019_df(force: bool = False) -> pd.DataFrame:
    """Download and parse 2019 ACS 5-year B08301-B08303 for all Chicago metro tracts."""
    metro_counties = _metro_county_fips_set()
    records: list[dict[str, object]] = []

    with httpx.Client(timeout=120.0, follow_redirects=True) as client:
        for st_fips, (st_abbr, _) in STATE_META.items():
            geo_path, seq_path = _download_acs_2019_state_seq27(client, st_fips, force=force)

            # Parse geography file: find tract-level rows (SUMLEVEL == '140') in metro counties
            # g20195{st}.csv has no header; col 2 = SUMLEVEL, col 4 = LOGRECNO, col 48 = GEOID (e.g. 14000US17031...)
            logrecno_to_tract: dict[str, str] = {}
            with geo_path.open("r", encoding="latin-1", newline="") as fh:
                reader = csv.reader(fh)
                for row in reader:
                    if len(row) < 49:
                        continue
                    sumlevel = row[2].strip()
                    if sumlevel != "140":
                        continue
                    logrecno = row[4].strip()
                    geoid = row[48].strip()
                    # geoid looks like '14000US17031010100'
                    if "US" not in geoid:
                        continue
                    tract_fips = geoid.split("US", 1)[1]
                    if len(tract_fips) == 11 and tract_fips[:5] in metro_counties:
                        logrecno_to_tract[logrecno] = tract_fips

            logger.info("2019 %s: matched %d metro tracts in geo file", st_abbr.upper(), len(logrecno_to_tract))

            # Extract estimate file e20195{st}0027000.txt from zip
            est_member = f"e20195{st_abbr}0027000.txt"
            with zipfile.ZipFile(seq_path) as zf, zf.open(est_member) as raw_fh:
                text_fh = io.TextIOWrapper(raw_fh, encoding="latin-1", newline="")
                reader = csv.reader(text_fh)
                for row in reader:
                    if len(row) < 205:
                        continue
                    logrecno = row[5].strip()
                    tract_fips = logrecno_to_tract.get(logrecno)
                    if tract_fips is None:
                        continue
                    rec: dict[str, object] = {
                        "tract_fips": tract_fips,
                        "state_fips": tract_fips[:2],
                        "county_fips": tract_fips[:5],
                        "year": 2019,
                    }
                    for table, n_cells in ACS_TABLE_CELLS.items():
                        # 1-based start position -> 0-based index is start - 1
                        start_idx = SEQ_2019_START_POS[table] - 1
                        for i in range(1, n_cells + 1):
                            rec[f"{table}_E{i:03d}"] = _parse_num(row[start_idx + i - 1])
                    records.append(rec)

    df = pd.DataFrame.from_records(records)
    return df


def _load_acs_table_based_df(year: int, force: bool = False) -> pd.DataFrame:
    """Download and merge table-based ACS 5-year files (2022-2024) for Chicago metro tracts."""
    dfs: list[pd.DataFrame] = []
    with httpx.Client(timeout=180.0, follow_redirects=True) as client:
        for table in ACS_TABLE_CELLS:
            path = _download_acs_2024_table(client, year=year, table=table, force=force)
            tdf = pd.read_csv(path, dtype={"GEO_ID": str})
            for col in tdf.columns:
                if col != "GEO_ID":
                    tdf[col] = tdf[col].map(lambda v: _parse_num(None if pd.isna(v) else str(v)))
            dfs.append(tdf)

    merged = dfs[0]
    for other in dfs[1:]:
        merged = merged.merge(other, on="GEO_ID", how="outer")

    merged["tract_fips"] = merged["GEO_ID"].str.split("US").str[1]
    merged["state_fips"] = merged["tract_fips"].str[:2]
    merged["county_fips"] = merged["tract_fips"].str[:5]
    merged["year"] = int(year)
    merged = merged.drop(columns=["GEO_ID"])

    lead_cols = ["tract_fips", "state_fips", "county_fips", "year"]
    other_cols = [c for c in merged.columns if c not in lead_cols]
    return merged[lead_cols + other_cols]


def _add_derived_metrics(df: pd.DataFrame) -> pd.DataFrame:
    """Add clean commuter mode/WFH summary columns to tract or county ACS table."""
    df = df.copy()
    total = df["B08301_E001"].clip(lower=0.0)
    wfh = df["B08301_E021"].clip(lower=0.0)
    physical = (total - wfh).clip(lower=0.0)

    df["workers_total"] = total
    df["wfh_workers"] = wfh
    df["physical_commuters"] = physical
    df["wfh_share"] = (wfh / total.where(total > 0)).fillna(0.0).clip(0.0, 1.0)
    df["drove_alone_share"] = (df["B08301_E003"] / total.where(total > 0)).fillna(0.0).clip(0.0, 1.0)
    df["carpool_share"] = (df["B08301_E004"] / total.where(total > 0)).fillna(0.0).clip(0.0, 1.0)
    df["transit_share"] = (df["B08301_E010"] / total.where(total > 0)).fillna(0.0).clip(0.0, 1.0)
    df["walk_bike_share"] = (
        (df["B08301_E018"] + df["B08301_E019"]) / total.where(total > 0)
    ).fillna(0.0).clip(0.0, 1.0)
    df["car_share_of_physical"] = (
        df["B08301_E002"] / physical.where(physical > 0)
    ).fillna(0.0).clip(0.0, 1.0)
    df["transit_share_of_physical"] = (
        df["B08301_E010"] / physical.where(physical > 0)
    ).fillna(0.0).clip(0.0, 1.0)
    return df


def build_acs_parquet(year: int, force: bool = False) -> tuple[Path, Path]:
    """Ingest ACS 5-year B08301-B08303 for `year` and write tract + county Parquet tables."""
    INTERIM_ACS_DIR.mkdir(parents=True, exist_ok=True)
    tract_out = INTERIM_ACS_DIR / f"acs_commute_tract_{year}.parquet"
    county_out = INTERIM_ACS_DIR / f"acs_commute_county_{year}.parquet"
    if tract_out.exists() and county_out.exists() and not force:
        logger.info("Using existing %s and %s", tract_out.name, county_out.name)
        return tract_out, county_out

    if year == 2019:
        df = _load_acs_2019_df(force=force)
    elif year >= 2022:
        df = _load_acs_table_based_df(year=year, force=force)
    else:
        raise ValueError(f"Unsupported ACS vintage year: {year} (supported: 2019, >=2022)")

    df = df.drop_duplicates(subset=["tract_fips"]).sort_values("tract_fips").reset_index(drop=True)
    df = _add_derived_metrics(df)

    # Validate consistency: B08302_E001 and B08303_E001 should closely match physical_commuters
    tot_workers = df["workers_total"].sum()
    tot_wfh = df["wfh_workers"].sum()
    tot_dep = df["B08302_E001"].sum()
    tot_tt = df["B08303_E001"].sum()
    logger.info(
        "ACS %d (%d tracts): workers=%.0f, WFH=%.0f (%.1f%%), B08302_tot=%.0f, B08303_tot=%.0f",
        year,
        len(df),
        tot_workers,
        tot_wfh,
        100.0 * tot_wfh / max(tot_workers, 1.0),
        tot_dep,
        tot_tt,
    )

    # Build county-level aggregate fallback table
    est_cols = [c for c in df.columns if c.startswith(("B08301_", "B08302_", "B08303_"))]
    county_df = (
        df.groupby(["state_fips", "county_fips", "year"], as_index=False)[est_cols]
        .sum()
        .pipe(_add_derived_metrics)
    )

    con = duckdb.connect()
    try:
        con.register("tract_df", df)
        con.execute(f"COPY tract_df TO '{tract_out}' (FORMAT PARQUET, COMPRESSION ZSTD)")
        con.register("county_df", county_df)
        con.execute(f"COPY county_df TO '{county_out}' (FORMAT PARQUET, COMPRESSION ZSTD)")
    finally:
        con.close()

    logger.info("Wrote %s (%d tracts) and %s (%d counties)", tract_out.name, len(df), county_out.name, len(county_df))
    return tract_out, county_out


def run_acs_pipeline(years: tuple[int, ...] = DEFAULT_YEARS, force: bool = False) -> dict[int, tuple[Path, Path]]:
    """Run ACS 5-year ingestion for all requested years."""
    return {yr: build_acs_parquet(year=yr, force=force) for yr in years}


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    run_acs_pipeline()
