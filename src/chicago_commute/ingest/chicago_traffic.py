"""City of Chicago Traffic Tracker metadata, region boundaries, and historical speed ingestion."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import duckdb
import geopandas as gpd
import httpx
from shapely.geometry import box

from chicago_commute.config import (
    CHICAGO_DATASETS,
    CHICAGO_PORTAL_BASE_URL,
    DATA_INTERIM,
    DATA_RAW,
    TRAFFIC_REGION_MONTHS,
)

logger = logging.getLogger(__name__)

RAW_TRAFFIC_DIR = DATA_RAW / "chicago_traffic"
INTERIM_TRAFFIC_DIR = DATA_INTERIM / "chicago_traffic"

# Major US federal holidays to exclude from clean weekday speed profiles
US_HOLIDAYS: dict[int, set[str]] = {
    2019: {
        "2019-01-01", "2019-01-21", "2019-02-18", "2019-05-27", "2019-07-04",
        "2019-09-02", "2019-10-14", "2019-11-11", "2019-11-28", "2019-11-29", "2019-12-25",
    },
    2024: {
        "2024-01-01", "2024-01-15", "2024-02-19", "2024-05-27", "2024-06-19",
        "2024-07-04", "2024-09-02", "2024-10-14", "2024-11-11", "2024-11-28", "2024-11-29", "2024-12-25",
    },
    2026: {
        "2026-01-01", "2026-01-19", "2026-02-16", "2026-05-25", "2026-06-19",
        "2026-07-03", "2026-09-07", "2026-10-12", "2026-11-11", "2026-11-26", "2026-11-27", "2026-12-25",
    },
}


def download_traffic_regions_and_communities(force: bool = False) -> tuple[Path, Path]:
    """Download the 29 Chicago Traffic Region definitions (t2qc-9pjd) and Community Areas GeoJSON (igwz-8jzy)."""
    RAW_TRAFFIC_DIR.mkdir(parents=True, exist_ok=True)
    INTERIM_TRAFFIC_DIR.mkdir(parents=True, exist_ok=True)

    raw_regions = RAW_TRAFFIC_DIR / "traffic_regions_t2qc-9pjd.json"
    raw_comm = RAW_TRAFFIC_DIR / "community_areas_igwz-8jzy.geojson"

    with httpx.Client(timeout=60.0, follow_redirects=True) as client:
        if force or not raw_regions.exists():
            ds_id = CHICAGO_DATASETS["traffic_regions_meta"]
            url = f"{CHICAGO_PORTAL_BASE_URL}/resource/{ds_id}.json"
            resp = client.get(url, params={"$limit": 100})
            resp.raise_for_status()
            raw_regions.write_text(resp.text, encoding="utf-8")
            logger.info("Downloaded %s (%d regions)", raw_regions.name, len(resp.json()))

        if force or not raw_comm.exists():
            ds_id = CHICAGO_DATASETS["community_areas"]
            url = f"{CHICAGO_PORTAL_BASE_URL}/resource/{ds_id}.geojson"
            resp = client.get(url, params={"$limit": 200})
            resp.raise_for_status()
            raw_comm.write_text(resp.text, encoding="utf-8")
            logger.info("Downloaded %s", raw_comm.name)

    # Build clean Parquet & GeoJSON for the 29 Traffic Regions
    rows = json.loads(raw_regions.read_text(encoding="utf-8"))
    records = []
    geoms = []
    for r in rows:
        west = float(r["_west"])
        east = float(r["_east"])
        south = float(r["_south"])
        north = float(r["_north"])
        records.append(
            {
                "region_id": int(r["_region_id"]),
                "region": r["region"].strip(),
                "description": r.get("_description", "").strip(),
                "west": west,
                "east": east,
                "south": south,
                "north": north,
                "center_lat": (south + north) / 2.0,
                "center_lon": (west + east) / 2.0,
            }
        )
        geoms.append(box(west, south, east, north))

    gdf = gpd.GeoDataFrame(records, geometry=geoms, crs="EPSG:4326").sort_values("region_id").reset_index(drop=True)
    # Approximate area in sq km using Illinois East State Plane / EPSG:3857 or equal-area EPSG:26916 (UTM 16N)
    gdf["area_km2"] = gdf.to_crs("EPSG:26916").geometry.area / 1e6

    regions_parquet = INTERIM_TRAFFIC_DIR / "traffic_regions.parquet"
    regions_geojson = INTERIM_TRAFFIC_DIR / "traffic_regions.geojson"
    gdf.to_parquet(regions_parquet, index=False)
    gdf.to_file(regions_geojson, driver="GeoJSON")
    logger.info("Wrote %s and %s (%d regions)", regions_parquet.name, regions_geojson.name, len(gdf))
    return regions_parquet, regions_geojson


def download_historical_region_speeds(
    year: int,
    months: tuple[int, ...] | None = None,
    force: bool = False,
) -> Path:
    """Download weekday historical 10-min region speeds from kf7e-cur8 for a given year into Parquet.

    Downloads month-by-month via Socrata CSV endpoint (clean, resumable, filters speed > 0 and weekdays
    day_of_week IN (2,3,4,5,6) where Socrata/Chicago uses 1=Sun, 2=Mon .. 6=Fri, 7=Sat — we verify
    day_of_week empirically from the timestamp in DuckDB!).
    """
    RAW_TRAFFIC_DIR.mkdir(parents=True, exist_ok=True)
    INTERIM_TRAFFIC_DIR.mkdir(parents=True, exist_ok=True)

    out_parquet = INTERIM_TRAFFIC_DIR / f"traffic_region_speeds_{year}.parquet"
    if out_parquet.exists() and not force:
        logger.info("Using existing %s", out_parquet.name)
        return out_parquet

    target_months = months or TRAFFIC_REGION_MONTHS.get(year, (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12))
    ds_id = CHICAGO_DATASETS["traffic_region_2018_2026"]
    base_url = f"{CHICAGO_PORTAL_BASE_URL}/resource/{ds_id}.csv"
    year_dir = RAW_TRAFFIC_DIR / f"region_speeds_{year}"
    year_dir.mkdir(parents=True, exist_ok=True)

    csv_files: list[Path] = []
    with httpx.Client(timeout=180.0, follow_redirects=True) as client:
        for m in target_months:
            dest = year_dir / f"kf7e-cur8_{year}_{m:02d}.csv"
            if dest.exists() and dest.stat().st_size > 100 and not force:
                logger.info("Using cached %s", dest.name)
                csv_files.append(dest)
                continue

            next_year = year + 1 if m == 12 else year
            next_month = 1 if m == 12 else m + 1
            where = (
                f"time >= '{year}-{m:02d}-01T00:00:00' "
                f"AND time < '{next_year}-{next_month:02d}-01T00:00:00' "
                f"AND speed > 0"
            )
            params = {
                "$select": "time,region_id,region,speed,bus_count,num_reads,hour,day_of_week,month",
                "$where": where,
                "$order": "time ASC, region_id ASC",
                "$limit": "250000",
            }
            logger.info("Fetching Chicago Traffic Tracker %d-%02d...", year, m)
            part = dest.with_suffix(".csv.part")
            with client.stream("GET", base_url, params=params) as resp:
                resp.raise_for_status()
                with part.open("wb") as fh:
                    for chunk in resp.iter_bytes(chunk_size=1024 * 256):
                        fh.write(chunk)
            part.replace(dest)
            if dest.stat().st_size > 100:
                csv_files.append(dest)
                logger.info("Saved %s (%.1f MB)", dest.name, dest.stat().st_size / 1e6)
            else:
                logger.warning("Skipping empty month %d-%02d (%d bytes)", year, m, dest.stat().st_size)

    if not csv_files:
        raise RuntimeError(f"No valid regional speed CSV data downloaded for year={year}")

    # Convert all monthly CSVs to a single typed Parquet with exact 10-minute bin & weekday/holiday flags
    holidays = US_HOLIDAYS.get(year, set())
    holidays_sql = ", ".join(f"DATE '{d}'" for d in sorted(holidays)) if holidays else "DATE '1900-01-01'"
    file_list_sql = ", ".join(f"'{p}'" for p in csv_files)

    con = duckdb.connect()
    try:
        query = f"""
        COPY (
            WITH raw AS (
                SELECT
                    TRY_CAST(time AS TIMESTAMP) AS ts,
                    TRY_CAST(region_id AS INTEGER) AS region_id,
                    TRIM(CAST(region AS VARCHAR)) AS region,
                    TRY_CAST(speed AS DOUBLE) AS speed_mph,
                    TRY_CAST(bus_count AS INTEGER) AS bus_count,
                    TRY_CAST(num_reads AS INTEGER) AS num_reads
                FROM read_csv(
                    [{file_list_sql}],
                    header = true,
                    ignore_errors = true
                )
            )
            SELECT
                ts,
                CAST(ts AS DATE) AS obs_date,
                EXTRACT(YEAR FROM ts)::SMALLINT AS year,
                EXTRACT(MONTH FROM ts)::TINYINT AS month,
                EXTRACT(ISODOW FROM ts)::TINYINT AS iso_dow,  -- 1=Mon .. 5=Fri, 6=Sat, 7=Sun
                (EXTRACT(ISODOW FROM ts) BETWEEN 1 AND 5) AS is_weekday,
                (CAST(ts AS DATE) IN ({holidays_sql})) AS is_holiday,
                ((EXTRACT(HOUR FROM ts) * 60 + EXTRACT(MINUTE FROM ts)) // 10)::SMALLINT AS time_bin,
                region_id,
                region,
                speed_mph,
                bus_count,
                num_reads
            FROM raw
            WHERE ts IS NOT NULL
              AND region_id IS NOT NULL
              AND speed_mph > 0
              AND speed_mph < 80  -- filter obvious GPS glitches
        ) TO '{out_parquet}' (FORMAT PARQUET, COMPRESSION ZSTD);
        """
        con.execute(query)
        stats = con.execute(
            f"""
            SELECT
                COUNT(*) AS total_obs,
                SUM(CASE WHEN is_weekday AND NOT is_holiday THEN 1 ELSE 0 END) AS clean_weekday_obs,
                COUNT(DISTINCT region_id) AS n_regions,
                MIN(ts) AS min_ts,
                MAX(ts) AS max_ts,
                AVG(speed_mph) AS avg_speed
            FROM read_parquet('{out_parquet}')
            """
        ).fetchone()
        logger.info(
            "Built %s: %d valid obs (%d clean weekday), %d regions, %s -> %s, mean=%.2f mph",
            out_parquet.name,
            stats[0],
            stats[1],
            stats[2],
            stats[3],
            stats[4],
            stats[5],
        )
    finally:
        con.close()

    return out_parquet


def compute_region_diurnal_profiles(year: int, force: bool = False) -> Path:
    """Compute clean weekday 10-minute diurnal speed profiles and relative speed-drop metrics per region."""
    speeds_path = INTERIM_TRAFFIC_DIR / f"traffic_region_speeds_{year}.parquet"
    if not speeds_path.exists():
        raise FileNotFoundError(f"Missing {speeds_path}. Run download_historical_region_speeds({year}) first.")

    out_path = INTERIM_TRAFFIC_DIR / f"traffic_region_diurnal_{year}.parquet"
    if out_path.exists() and not force:
        logger.info("Using existing %s", out_path.name)
        return out_path

    con = duckdb.connect()
    try:
        # Overnight free-flow baseline: median speed between 01:00 and 04:00 (time_bin 6..23) on clean weekdays
        # Fallback if a region has sparse overnight buses: 95th percentile of its 10-min median speeds
        query = f"""
        COPY (
            WITH clean_wd AS (
                SELECT
                    region_id,
                    region,
                    time_bin,
                    speed_mph,
                    bus_count,
                    num_reads
                FROM read_parquet('{speeds_path}')
                WHERE is_weekday AND NOT is_holiday
            ),
            binned AS (
                SELECT
                    {year}::SMALLINT AS year,
                    region_id,
                    ANY_VALUE(region) AS region,
                    time_bin,
                    COUNT(*) AS n_obs,
                    MEDIAN(speed_mph) AS median_speed_mph,
                    AVG(speed_mph) AS mean_speed_mph,
                    QUANTILE_CONT(speed_mph, 0.25) AS p25_speed_mph,
                    QUANTILE_CONT(speed_mph, 0.75) AS p75_speed_mph,
                    AVG(bus_count) AS avg_bus_count,
                    AVG(num_reads) AS avg_num_reads
                FROM clean_wd
                GROUP BY region_id, time_bin
            ),
            freeflow AS (
                SELECT
                    region_id,
                    COALESCE(
                        MEDIAN(CASE WHEN time_bin BETWEEN 6 AND 23 AND n_obs >= 20 THEN median_speed_mph END),
                        QUANTILE_CONT(median_speed_mph, 0.95)
                    ) AS freeflow_speed_mph
                FROM binned
                GROUP BY region_id
            )
            SELECT
                b.year,
                b.region_id,
                b.region,
                b.time_bin,
                b.time_bin * 10 AS minute_of_day,
                b.n_obs,
                b.median_speed_mph,
                b.mean_speed_mph,
                b.p25_speed_mph,
                b.p75_speed_mph,
                b.avg_bus_count,
                b.avg_num_reads,
                f.freeflow_speed_mph,
                (f.freeflow_speed_mph - b.median_speed_mph) AS speed_drop_mph,
                GREATEST(0.0, (f.freeflow_speed_mph - b.median_speed_mph) / NULLIF(f.freeflow_speed_mph, 0)) AS speed_drop_pct,
                (f.freeflow_speed_mph / NULLIF(b.median_speed_mph, 0)) AS travel_time_index
            FROM binned b
            JOIN freeflow f USING (region_id)
            ORDER BY b.region_id, b.time_bin
        ) TO '{out_path}' (FORMAT PARQUET, COMPRESSION ZSTD);
        """
        con.execute(query)
        summary = con.execute(
            f"""
            SELECT
                COUNT(*) AS rows,
                COUNT(DISTINCT region_id) AS regions,
                AVG(freeflow_speed_mph) AS avg_ff,
                MAX(speed_drop_pct) AS max_drop_pct
            FROM read_parquet('{out_path}')
            """
        ).fetchone()
        logger.info(
            "Built %s: %d rows across %d regions, avg freeflow=%.2f mph, peak drop=%.1f%%",
            out_path.name,
            summary[0],
            summary[1],
            summary[2],
            100.0 * summary[3],
        )
    finally:
        con.close()

    return out_path


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    download_traffic_regions_and_communities()
