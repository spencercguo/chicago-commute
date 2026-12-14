"""Census LEHD LODES 8 downloader and Parquet converter for IL, IN, and WI."""

from __future__ import annotations

import logging
from pathlib import Path

import duckdb
import httpx

from chicago_commute.config import (
    CHICAGO_METRO_BBOX,
    DATA_INTERIM,
    DATA_RAW,
    DEFAULT_YEARS,
    LODES_BASE_URL,
    LODES_STATES,
)

logger = logging.getLogger(__name__)

RAW_LODES_DIR = DATA_RAW / "lodes"
INTERIM_LODES_DIR = DATA_INTERIM / "lodes"


def _download_file(client: httpx.Client, url: str, dest: Path, force: bool = False) -> Path:
    """Stream-download a URL to dest atomically, skipping if already cached."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size > 0 and not force:
        logger.info("Using cached %s (%.1f MB)", dest.name, dest.stat().st_size / 1e6)
        return dest

    part = dest.with_suffix(dest.suffix + ".part")
    logger.info("Downloading %s -> %s", url, dest.name)
    with client.stream("GET", url) as resp:
        resp.raise_for_status()
        with part.open("wb") as fh:
            for chunk in resp.iter_bytes(chunk_size=1024 * 256):
                fh.write(chunk)
    part.replace(dest)
    logger.info("Saved %s (%.1f MB)", dest.name, dest.stat().st_size / 1e6)
    return dest


def download_lodes(
    years: tuple[int, ...] = DEFAULT_YEARS,
    states: tuple[str, ...] = LODES_STATES,
    job_type: str = "JT00",
    force: bool = False,
) -> dict[str, list[Path]]:
    """Download LODES 8 crosswalks and OD main/aux files for requested states and years."""
    RAW_LODES_DIR.mkdir(parents=True, exist_ok=True)
    downloaded: dict[str, list[Path]] = {"xwalk": [], "od": []}

    with httpx.Client(timeout=120.0, follow_redirects=True) as client:
        for st in states:
            xwalk_url = f"{LODES_BASE_URL}/{st}/{st}_xwalk.csv.gz"
            xwalk_path = RAW_LODES_DIR / f"{st}_xwalk.csv.gz"
            downloaded["xwalk"].append(_download_file(client, xwalk_url, xwalk_path, force=force))

            for yr in years:
                for kind in ("main", "aux"):
                    fname = f"{st}_od_{kind}_{job_type}_{yr}.csv.gz"
                    url = f"{LODES_BASE_URL}/{st}/od/{fname}"
                    dest = RAW_LODES_DIR / fname
                    downloaded["od"].append(_download_file(client, url, dest, force=force))

    return downloaded


def build_xwalk_parquet(
    states: tuple[str, ...] = LODES_STATES,
    force: bool = False,
) -> Path:
    """Convert raw IL/IN/WI LODES crosswalk CSV.gz files to a unified Parquet table."""
    INTERIM_LODES_DIR.mkdir(parents=True, exist_ok=True)
    out_path = INTERIM_LODES_DIR / "xwalk_tri_state.parquet"
    if out_path.exists() and not force:
        logger.info("Using existing %s", out_path)
        return out_path

    xwalk_files = [str(RAW_LODES_DIR / f"{st}_xwalk.csv.gz") for st in states]
    for p in xwalk_files:
        if not Path(p).exists():
            raise FileNotFoundError(f"Missing raw crosswalk file: {p}. Run download_lodes() first.")

    bbox = CHICAGO_METRO_BBOX
    con = duckdb.connect()
    try:
        file_list_sql = ", ".join(f"'{p}'" for p in xwalk_files)
        query = f"""
        COPY (
            SELECT
                LPAD(CAST(tabblk2020 AS VARCHAR), 15, '0') AS block_geoid,
                LPAD(CAST(st AS VARCHAR), 2, '0') AS state_fips,
                CAST(stusps AS VARCHAR) AS state_abbr,
                LPAD(CAST(cty AS VARCHAR), 5, '0') AS county_fips,
                CAST(ctyname AS VARCHAR) AS county_name,
                LPAD(CAST(trct AS VARCHAR), 11, '0') AS tract_fips,
                CAST(cbsa AS VARCHAR) AS cbsa,
                CAST(cbsaname AS VARCHAR) AS cbsa_name,
                TRY_CAST(blklatdd AS DOUBLE) AS lat,
                TRY_CAST(blklondd AS DOUBLE) AS lon,
                (
                    TRY_CAST(blklatdd AS DOUBLE) BETWEEN {bbox.min_lat} AND {bbox.max_lat}
                    AND TRY_CAST(blklondd AS DOUBLE) BETWEEN {bbox.min_lon} AND {bbox.max_lon}
                ) AS in_metro_bbox
            FROM read_csv(
                [{file_list_sql}],
                header = true,
                all_varchar = true
            )
            WHERE TRY_CAST(blklatdd AS DOUBLE) IS NOT NULL
              AND TRY_CAST(blklondd AS DOUBLE) IS NOT NULL
        ) TO '{out_path}' (FORMAT PARQUET, COMPRESSION ZSTD);
        """
        con.execute(query)
        stats = con.execute(
            f"""
            SELECT
                COUNT(*) AS total_blocks,
                SUM(CASE WHEN in_metro_bbox THEN 1 ELSE 0 END) AS metro_blocks
            FROM read_parquet('{out_path}')
            """
        ).fetchone()
        logger.info(
            "Built %s: %d total blocks (%d inside Chicago metro bbox)",
            out_path.name,
            stats[0],
            stats[1],
        )
    finally:
        con.close()

    return out_path


def build_od_metro_raw_parquet(
    year: int,
    states: tuple[str, ...] = LODES_STATES,
    job_type: str = "JT00",
    force: bool = False,
) -> Path:
    """Combine IL/IN/WI OD main+aux for a year, join block centroids, and filter to metro-touching OD pairs."""
    INTERIM_LODES_DIR.mkdir(parents=True, exist_ok=True)
    xwalk_path = INTERIM_LODES_DIR / "xwalk_tri_state.parquet"
    if not xwalk_path.exists():
        build_xwalk_parquet(states=states)

    out_path = INTERIM_LODES_DIR / f"od_metro_raw_{year}.parquet"
    if out_path.exists() and not force:
        logger.info("Using existing %s", out_path)
        return out_path

    od_sources: list[tuple[str, str, Path]] = []
    for st in states:
        for kind in ("main", "aux"):
            p = RAW_LODES_DIR / f"{st}_od_{kind}_{job_type}_{year}.csv.gz"
            if not p.exists():
                raise FileNotFoundError(f"Missing raw OD file: {p}. Run download_lodes() first.")
            od_sources.append((st, kind, p))

    union_parts = []
    for st, kind, p in od_sources:
        union_parts.append(
            f"""
            SELECT
                LPAD(CAST(w_geocode AS VARCHAR), 15, '0') AS w_geocode,
                LPAD(CAST(h_geocode AS VARCHAR), 15, '0') AS h_geocode,
                CAST(S000 AS INTEGER) AS S000,
                CAST(SA01 AS INTEGER) AS SA01,
                CAST(SA02 AS INTEGER) AS SA02,
                CAST(SA03 AS INTEGER) AS SA03,
                CAST(SE01 AS INTEGER) AS SE01,
                CAST(SE02 AS INTEGER) AS SE02,
                CAST(SE03 AS INTEGER) AS SE03,
                CAST(SI01 AS INTEGER) AS SI01,
                CAST(SI02 AS INTEGER) AS SI02,
                CAST(SI03 AS INTEGER) AS SI03,
                '{st}' AS source_state,
                '{kind}' AS od_file_type
            FROM read_csv(
                '{p}',
                header = true,
                columns = {{
                    'w_geocode': 'VARCHAR',
                    'h_geocode': 'VARCHAR',
                    'S000': 'INTEGER',
                    'SA01': 'INTEGER',
                    'SA02': 'INTEGER',
                    'SA03': 'INTEGER',
                    'SE01': 'INTEGER',
                    'SE02': 'INTEGER',
                    'SE03': 'INTEGER',
                    'SI01': 'INTEGER',
                    'SI02': 'INTEGER',
                    'SI03': 'INTEGER',
                    'createdate': 'VARCHAR'
                }}
            )
            """
        )
    union_sql = "\nUNION ALL\n".join(union_parts)

    con = duckdb.connect()
    try:
        # Keep OD pairs where either home OR work block is inside the Chicago metro bbox
        # (filtering both endpoints + distance happens transparently in cleaning.py with full audit counts)
        query = f"""
        COPY (
            WITH raw_od AS (
                {union_sql}
            ),
            xw AS (
                SELECT
                    block_geoid,
                    state_fips,
                    county_fips,
                    tract_fips,
                    lat,
                    lon,
                    in_metro_bbox
                FROM read_parquet('{xwalk_path}')
            )
            SELECT
                {year}::SMALLINT AS year,
                o.h_geocode,
                o.w_geocode,
                o.S000,
                o.SA01,
                o.SA02,
                o.SA03,
                o.SE01,
                o.SE02,
                o.SE03,
                o.SI01,
                o.SI02,
                o.SI03,
                o.source_state,
                o.od_file_type,
                h.state_fips AS h_state_fips,
                h.county_fips AS h_county_fips,
                h.tract_fips AS h_tract_fips,
                h.lat AS h_lat,
                h.lon AS h_lon,
                COALESCE(h.in_metro_bbox, FALSE) AS h_in_bbox,
                w.state_fips AS w_state_fips,
                w.county_fips AS w_county_fips,
                w.tract_fips AS w_tract_fips,
                w.lat AS w_lat,
                w.lon AS w_lon,
                COALESCE(w.in_metro_bbox, FALSE) AS w_in_bbox
            FROM raw_od o
            LEFT JOIN xw h ON o.h_geocode = h.block_geoid
            LEFT JOIN xw w ON o.w_geocode = w.block_geoid
            WHERE COALESCE(h.in_metro_bbox, FALSE) OR COALESCE(w.in_metro_bbox, FALSE)
        ) TO '{out_path}' (FORMAT PARQUET, COMPRESSION ZSTD);
        """
        con.execute(query)

        stats = con.execute(
            f"""
            SELECT
                COUNT(*) AS n_rows,
                COUNT(DISTINCT h_geocode || '|' || w_geocode) AS n_distinct_pairs,
                SUM(S000) AS total_jobs,
                SUM(CASE WHEN h_in_bbox AND w_in_bbox THEN S000 ELSE 0 END) AS both_in_bbox_jobs
            FROM read_parquet('{out_path}')
            """
        ).fetchone()
        logger.info(
            "Built %s: %d OD rows (%d distinct pairs), %d total jobs (%d both endpoints in bbox)",
            out_path.name,
            stats[0],
            stats[1],
            stats[2],
            stats[3],
        )
        if stats[0] != stats[1]:
            logger.warning(
                "Duplicate (h_geocode, w_geocode) pairs detected in %s: %d rows vs %d distinct",
                out_path.name,
                stats[0],
                stats[1],
            )
    finally:
        con.close()

    return out_path


def run_lodes_pipeline(
    years: tuple[int, ...] = DEFAULT_YEARS,
    states: tuple[str, ...] = LODES_STATES,
    force: bool = False,
) -> dict[int, Path]:
    """Download and convert LODES 8 data for all requested years."""
    download_lodes(years=years, states=states, force=force)
    build_xwalk_parquet(states=states, force=force)
    outputs: dict[int, Path] = {}
    for yr in years:
        outputs[yr] = build_od_metro_raw_parquet(year=yr, states=states, force=force)
    return outputs


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    run_lodes_pipeline()
