"""City of Chicago Traffic Tracker segment metadata and historical directional corridor speed ingestion."""

from __future__ import annotations

import json
import logging
import math
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import duckdb
import geopandas as gpd
import httpx
from shapely.geometry import LineString

from chicago_commute.config import (
    CHICAGO_DATASETS,
    CHICAGO_PORTAL_BASE_URL,
    DEFAULT_TRAFFIC_YEARS,
    SEGMENT_SAMPLE_WEEKS,
    TOP_ARTERIAL_CORRIDORS,
)
from chicago_commute.ingest.chicago_traffic import (
    INTERIM_TRAFFIC_DIR,
    RAW_TRAFFIC_DIR,
    US_HOLIDAYS,
    download_traffic_regions_and_communities,
)

logger = logging.getLogger(__name__)


def _bearing_degrees(start_lat: float, start_lon: float, end_lat: float, end_lon: float) -> float:
    """Compute initial compass bearing (0=N, 90=E, 180=S, 270=W) in degrees."""
    phi1 = math.radians(start_lat)
    phi2 = math.radians(end_lat)
    dlam = math.radians(end_lon - start_lon)
    y = math.sin(dlam) * math.cos(phi2)
    x = math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(phi2) * math.cos(dlam)
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


def _fetch_with_retries(
    client: httpx.Client,
    url: str,
    params: dict[str, str | int],
    max_attempts: int = 4,
) -> httpx.Response:
    """GET with exponential backoff for occasional Socrata 5xx hiccups."""
    last_exc: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            resp = client.get(url, params=params)
            if resp.status_code >= 500 and attempt < max_attempts:
                logger.warning("HTTP %d from %s (attempt %d/%d); retrying...", resp.status_code, url, attempt, max_attempts)
                time.sleep(2.0 * attempt)
                continue
            resp.raise_for_status()
            return resp
        except httpx.HTTPError as exc:
            last_exc = exc
            if attempt < max_attempts:
                logger.warning("Request error (%s) attempt %d/%d; retrying...", exc, attempt, max_attempts)
                time.sleep(2.0 * attempt)
    assert last_exc is not None
    raise last_exc


def download_traffic_segments_metadata(force: bool = False) -> tuple[Path, Path]:
    """Download ~1,257 arterial segment definitions & endpoints (n4j6-wkkf) into Parquet and GeoJSON."""
    RAW_TRAFFIC_DIR.mkdir(parents=True, exist_ok=True)
    INTERIM_TRAFFIC_DIR.mkdir(parents=True, exist_ok=True)

    regions_parquet = INTERIM_TRAFFIC_DIR / "traffic_regions.parquet"
    if not regions_parquet.exists():
        download_traffic_regions_and_communities(force=False)

    raw_path = RAW_TRAFFIC_DIR / "traffic_segments_n4j6-wkkf.json"
    out_parquet = INTERIM_TRAFFIC_DIR / "traffic_segments.parquet"
    out_geojson = INTERIM_TRAFFIC_DIR / "traffic_segments.geojson"

    if out_parquet.exists() and out_geojson.exists() and raw_path.exists() and not force:
        logger.info("Using existing %s and %s", out_parquet.name, out_geojson.name)
        return out_parquet, out_geojson

    if force or not raw_path.exists():
        ds_id = CHICAGO_DATASETS["traffic_segments_meta"]
        url = f"{CHICAGO_PORTAL_BASE_URL}/resource/{ds_id}.json"
        with httpx.Client(timeout=60.0, follow_redirects=True) as client:
            resp = _fetch_with_retries(client, url, params={"$limit": 5000})
            raw_path.write_text(resp.text, encoding="utf-8")
            logger.info("Downloaded %s (%d segments)", raw_path.name, len(resp.json()))

    rows = json.loads(raw_path.read_text(encoding="utf-8"))
    top_set = set(TOP_ARTERIAL_CORRIDORS)
    records: list[dict[str, Any]] = []
    geoms: list[LineString] = []

    for r in rows:
        try:
            seg_id = int(r["segmentid"])
            start_lon = float(r["start_lon"])
            start_lat = float(r["_lif_lat"])
            end_lon = float(r["_lit_lon"])
            end_lat = float(r["_lit_lat"])
            length_mi = float(r.get("_length", 0.0) or 0.0)
        except (KeyError, TypeError, ValueError):
            continue

        street = str(r.get("street", "")).strip()
        direction = str(r.get("_direction", "")).strip().upper()
        mid_lat = 0.5 * (start_lat + end_lat)
        mid_lon = 0.5 * (start_lon + end_lon)
        records.append(
            {
                "segment_id": seg_id,
                "street": street,
                "direction": direction,
                "from_street": str(r.get("_fromst", "")).strip(),
                "to_street": str(r.get("_tost", "")).strip(),
                "length_mi": length_mi,
                "street_heading": str(r.get("_strheading", "")).strip(),
                "start_lat": start_lat,
                "start_lon": start_lon,
                "end_lat": end_lat,
                "end_lon": end_lon,
                "mid_lat": mid_lat,
                "mid_lon": mid_lon,
                "bearing_deg": _bearing_degrees(start_lat, start_lon, end_lat, end_lon),
                "is_top_corridor": street in top_set,
            }
        )
        geoms.append(LineString([(start_lon, start_lat), (end_lon, end_lat)]))

    gdf = gpd.GeoDataFrame(records, geometry=geoms, crs="EPSG:4326").drop_duplicates("segment_id").sort_values("segment_id").reset_index(drop=True)

    # Assign each segment midpoint to its containing Chicago Traffic Region (breaking tiny overlaps by nearest center)
    con = duckdb.connect()
    try:
        seg_pts = gdf[["segment_id", "mid_lat", "mid_lon"]]
        con.register("seg_pts", seg_pts)
        reg_map = con.execute(
            f"""
            WITH matches AS (
                SELECT
                    s.segment_id,
                    r.region_id,
                    r.region,
                    POWER(s.mid_lat - r.center_lat, 2) + POWER(s.mid_lon - r.center_lon, 2) AS dist2
                FROM seg_pts s
                LEFT JOIN read_parquet('{regions_parquet}') r
                  ON s.mid_lon >= r.west AND s.mid_lon <= r.east
                 AND s.mid_lat >= r.south AND s.mid_lat <= r.north
            )
            SELECT segment_id, region_id, region
            FROM matches
            QUALIFY ROW_NUMBER() OVER (
                PARTITION BY segment_id
                ORDER BY CASE WHEN region_id IS NULL THEN 1 ELSE 0 END, dist2 ASC, region_id ASC
            ) = 1
            """
        ).df()
    finally:
        con.close()

    gdf = gdf.merge(reg_map, on="segment_id", how="left")
    gdf.to_parquet(out_parquet, index=False)
    gdf.to_file(out_geojson, driver="GeoJSON")
    logger.info(
        "Wrote %s and %s (%d total segments, %d in top %d corridors)",
        out_parquet.name,
        out_geojson.name,
        len(gdf),
        int(gdf["is_top_corridor"].sum()),
        len(TOP_ARTERIAL_CORRIDORS),
    )
    return out_parquet, out_geojson


def _segment_dataset_id_for_year(year: int) -> str:
    if year <= 2023:
        return CHICAGO_DATASETS["traffic_segment_2018_2023"]
    return CHICAGO_DATASETS["traffic_segment_2024_2026"]


def download_historical_segment_speeds(
    year: int,
    corridors: tuple[str, ...] = TOP_ARTERIAL_CORRIDORS,
    date_windows: tuple[tuple[str, str], ...] | None = None,
    force: bool = False,
) -> Path:
    """Download historical 10-minute segment speeds for top corridors across representative clean workweeks.

    Uses sxs8-h27x for 2018-2023 and 4g9f-3jbs for 2024-2026. Streams each Mon-Fri window as a cached CSV
    and builds a typed ZSTD Parquet table in data/interim/chicago_traffic/.
    """
    RAW_TRAFFIC_DIR.mkdir(parents=True, exist_ok=True)
    INTERIM_TRAFFIC_DIR.mkdir(parents=True, exist_ok=True)

    out_parquet = INTERIM_TRAFFIC_DIR / f"traffic_segment_speeds_{year}.parquet"
    if out_parquet.exists() and not force:
        logger.info("Using existing %s", out_parquet.name)
        return out_parquet

    windows = date_windows or SEGMENT_SAMPLE_WEEKS.get(year)
    if not windows:
        raise ValueError(f"No default SEGMENT_SAMPLE_WEEKS defined for year={year}; pass date_windows explicitly.")

    ds_id = _segment_dataset_id_for_year(year)
    base_url = f"{CHICAGO_PORTAL_BASE_URL}/resource/{ds_id}.csv"
    year_dir = RAW_TRAFFIC_DIR / f"segment_speeds_{year}"
    year_dir.mkdir(parents=True, exist_ok=True)

    corridor_sql_in = "(" + ", ".join(f"'{c}'" for c in corridors) + ")"
    csv_files: list[Path] = []

    def _download_window(start_d: str, end_d: str) -> Path:
        dest = year_dir / f"{ds_id}_{start_d}_{end_d}.csv"
        if dest.exists() and dest.stat().st_size > 1_000 and not force:
            logger.info("Using cached %s (%.1f MB)", dest.name, dest.stat().st_size / 1e6)
            return dest

        where = (
            f"time >= '{start_d}T00:00:00' AND time < '{end_d}T00:00:00' "
            f"AND speed > 0 AND street IN {corridor_sql_in}"
        )
        params = {
            "$select": "time,segment_id,street,direction,from_street,to_street,length,speed,bus_count,message_count",
            "$where": where,
            "$order": "time ASC, segment_id ASC",
            "$limit": "600000",
        }
        logger.info("Fetching Chicago Traffic Tracker segments %s [%s -> %s)...", ds_id, start_d, end_d)
        part = dest.with_suffix(".csv.part")
        with httpx.Client(timeout=240.0, follow_redirects=True) as client:
            for attempt in range(1, 4):
                try:
                    with client.stream("GET", base_url, params=params) as resp:
                        if resp.status_code >= 500 and attempt < 3:
                            logger.warning("HTTP %d for %s; retrying...", resp.status_code, dest.name)
                            time.sleep(3.0 * attempt)
                            continue
                        resp.raise_for_status()
                        with part.open("wb") as fh:
                            for chunk in resp.iter_bytes(chunk_size=1024 * 256):
                                fh.write(chunk)
                    break
                except httpx.HTTPError as exc:
                    if attempt == 3:
                        raise
                    logger.warning("Stream error (%s) on %s; retrying...", exc, dest.name)
                    time.sleep(3.0 * attempt)
        part.replace(dest)
        logger.info("Saved %s (%.2f MB)", dest.name, dest.stat().st_size / 1e6)
        return dest

    with ThreadPoolExecutor(max_workers=min(4, len(windows))) as pool:
        futures = [pool.submit(_download_window, s, e) for s, e in windows]
        for fut in as_completed(futures):
            csv_files.append(fut.result())
    csv_files.sort()

    holidays = US_HOLIDAYS.get(year, set())
    holidays_sql = ", ".join(f"DATE '{d}'" for d in sorted(holidays)) if holidays else "DATE '1900-01-01'"
    file_list_sql = ", ".join(f"'{p}'" for p in csv_files)

    con = duckdb.connect()
    try:
        con.execute(
            f"""
            COPY (
                WITH raw AS (
                    SELECT
                        TRY_CAST(time AS TIMESTAMP) AS ts,
                        TRY_CAST(segment_id AS INTEGER) AS segment_id,
                        TRIM(CAST(street AS VARCHAR)) AS street,
                        UPPER(TRIM(CAST(direction AS VARCHAR))) AS direction,
                        TRIM(CAST(from_street AS VARCHAR)) AS from_street,
                        TRIM(CAST(to_street AS VARCHAR)) AS to_street,
                        TRY_CAST(length AS DOUBLE) AS length_mi,
                        TRY_CAST(speed AS DOUBLE) AS speed_mph,
                        TRY_CAST(bus_count AS INTEGER) AS bus_count,
                        TRY_CAST(message_count AS INTEGER) AS message_count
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
                    EXTRACT(ISODOW FROM ts)::TINYINT AS iso_dow,
                    (EXTRACT(ISODOW FROM ts) BETWEEN 1 AND 5) AS is_weekday,
                    (CAST(ts AS DATE) IN ({holidays_sql})) AS is_holiday,
                    ((EXTRACT(HOUR FROM ts) * 60 + EXTRACT(MINUTE FROM ts)) // 10)::SMALLINT AS time_bin,
                    segment_id,
                    street,
                    direction,
                    from_street,
                    to_street,
                    length_mi,
                    speed_mph,
                    bus_count,
                    message_count
                FROM raw
                WHERE ts IS NOT NULL
                  AND segment_id IS NOT NULL
                  AND speed_mph > 0
                  AND speed_mph < 80
            ) TO '{out_parquet}' (FORMAT PARQUET, COMPRESSION ZSTD);
            """
        )
        stats = con.execute(
            f"""
            SELECT
                COUNT(*) AS total_obs,
                SUM(CASE WHEN is_weekday AND NOT is_holiday THEN 1 ELSE 0 END) AS clean_wd,
                COUNT(DISTINCT segment_id) AS n_segs,
                COUNT(DISTINCT street) AS n_corridors,
                COUNT(DISTINCT obs_date) AS n_days,
                AVG(speed_mph) AS avg_speed
            FROM read_parquet('{out_parquet}')
            """
        ).fetchone()
        logger.info(
            "Built %s: %d valid obs (%d clean weekday across %d days), %d segments across %d corridors, mean=%.2f mph",
            out_parquet.name,
            stats[0],
            stats[1],
            stats[4],
            stats[2],
            stats[3],
            stats[5],
        )
    finally:
        con.close()

    return out_parquet


def compute_segment_and_corridor_diurnal_profiles(year: int, force: bool = False) -> tuple[Path, Path]:
    """Compute clean weekday 10-minute diurnal speed & relative speed-drop profiles at segment and corridor-direction levels."""
    speeds_path = INTERIM_TRAFFIC_DIR / f"traffic_segment_speeds_{year}.parquet"
    meta_path = INTERIM_TRAFFIC_DIR / "traffic_segments.parquet"
    for p in (speeds_path, meta_path):
        if not p.exists():
            raise FileNotFoundError(f"Missing prerequisite file: {p}")

    seg_out = INTERIM_TRAFFIC_DIR / f"traffic_segment_diurnal_{year}.parquet"
    corr_out = INTERIM_TRAFFIC_DIR / f"traffic_corridor_diurnal_{year}.parquet"
    if seg_out.exists() and corr_out.exists() and not force:
        logger.info("Using existing %s and %s", seg_out.name, corr_out.name)
        return seg_out, corr_out

    con = duckdb.connect()
    try:
        # 1. Per-segment 10-min diurnal profile (ADR-005 free-flow: overnight 01:00-04:00 median with p95 fallback)
        con.execute(
            f"""
            COPY (
                WITH clean_wd AS (
                    SELECT
                        segment_id,
                        street,
                        direction,
                        time_bin,
                        speed_mph,
                        bus_count,
                        message_count
                    FROM read_parquet('{speeds_path}')
                    WHERE is_weekday AND NOT is_holiday
                ),
                binned AS (
                    SELECT
                        {year}::SMALLINT AS year,
                        segment_id,
                        ANY_VALUE(street) AS street,
                        ANY_VALUE(direction) AS direction,
                        time_bin,
                        COUNT(*) AS n_obs,
                        MEDIAN(speed_mph) AS median_speed_mph,
                        AVG(speed_mph) AS mean_speed_mph,
                        QUANTILE_CONT(speed_mph, 0.25) AS p25_speed_mph,
                        QUANTILE_CONT(speed_mph, 0.75) AS p75_speed_mph,
                        AVG(bus_count) AS avg_bus_count
                    FROM clean_wd
                    GROUP BY segment_id, time_bin
                ),
                freeflow AS (
                    SELECT
                        segment_id,
                        COALESCE(
                            MEDIAN(CASE WHEN time_bin BETWEEN 6 AND 23 AND n_obs >= 5 THEN median_speed_mph END),
                            QUANTILE_CONT(median_speed_mph, 0.95)
                        ) AS freeflow_speed_mph
                    FROM binned
                    GROUP BY segment_id
                )
                SELECT
                    b.year,
                    b.segment_id,
                    m.street,
                    m.direction,
                    m.from_street,
                    m.to_street,
                    m.length_mi,
                    m.region_id,
                    m.mid_lat,
                    m.mid_lon,
                    b.time_bin,
                    b.time_bin * 10 AS minute_of_day,
                    b.n_obs,
                    b.median_speed_mph,
                    b.mean_speed_mph,
                    b.p25_speed_mph,
                    b.p75_speed_mph,
                    b.avg_bus_count,
                    f.freeflow_speed_mph,
                    (f.freeflow_speed_mph - b.median_speed_mph) AS speed_drop_mph,
                    GREATEST(0.0, (f.freeflow_speed_mph - b.median_speed_mph) / NULLIF(f.freeflow_speed_mph, 0)) AS speed_drop_pct,
                    (f.freeflow_speed_mph / NULLIF(b.median_speed_mph, 0)) AS travel_time_index
                FROM binned b
                JOIN freeflow f USING (segment_id)
                JOIN read_parquet('{meta_path}') m USING (segment_id)
                ORDER BY b.segment_id, b.time_bin
            ) TO '{seg_out}' (FORMAT PARQUET, COMPRESSION ZSTD);
            """
        )

        # 2. Corridor-direction 10-min diurnal profile (length-weighted harmonic/arithmetic across active segments)
        con.execute(
            f"""
            COPY (
                WITH seg_d AS (
                    SELECT *
                    FROM read_parquet('{seg_out}')
                    WHERE n_obs >= 3
                ),
                corr_bin AS (
                    SELECT
                        {year}::SMALLINT AS year,
                        street,
                        direction,
                        time_bin,
                        time_bin * 10 AS minute_of_day,
                        COUNT(DISTINCT segment_id) AS n_active_segments,
                        SUM(n_obs) AS total_obs,
                        SUM(length_mi) AS active_length_mi,
                        -- Length-weighted average of segment median speeds
                        SUM(median_speed_mph * GREATEST(length_mi, 0.1)) / SUM(GREATEST(length_mi, 0.1)) AS weighted_speed_mph,
                        -- Length-weighted harmonic speed (exact corridor travel-time speed = sum(L) / sum(L/v))
                        SUM(GREATEST(length_mi, 0.1)) / SUM(GREATEST(length_mi, 0.1) / NULLIF(median_speed_mph, 0)) AS harmonic_speed_mph,
                        MEDIAN(median_speed_mph) AS median_segment_speed_mph,
                        SUM(freeflow_speed_mph * GREATEST(length_mi, 0.1)) / SUM(GREATEST(length_mi, 0.1)) AS weighted_seg_freeflow_mph,
                        SUM(speed_drop_pct * GREATEST(length_mi, 0.1)) / SUM(GREATEST(length_mi, 0.1)) AS avg_seg_speed_drop_pct
                    FROM seg_d
                    GROUP BY street, direction, time_bin
                ),
                corr_ff AS (
                    SELECT
                        street,
                        direction,
                        COALESCE(
                            MEDIAN(CASE WHEN time_bin BETWEEN 6 AND 23 AND n_active_segments >= 3 THEN weighted_speed_mph END),
                            QUANTILE_CONT(weighted_speed_mph, 0.95)
                        ) AS corridor_freeflow_mph
                    FROM corr_bin
                    GROUP BY street, direction
                )
                SELECT
                    c.year,
                    c.street,
                    c.direction,
                    c.time_bin,
                    c.minute_of_day,
                    c.n_active_segments,
                    c.total_obs,
                    c.active_length_mi,
                    c.weighted_speed_mph,
                    c.harmonic_speed_mph,
                    c.median_segment_speed_mph,
                    f.corridor_freeflow_mph,
                    (f.corridor_freeflow_mph - c.weighted_speed_mph) AS speed_drop_mph,
                    GREATEST(0.0, (f.corridor_freeflow_mph - c.weighted_speed_mph) / NULLIF(f.corridor_freeflow_mph, 0)) AS speed_drop_pct,
                    c.avg_seg_speed_drop_pct,
                    (f.corridor_freeflow_mph / NULLIF(c.harmonic_speed_mph, 0)) AS travel_time_index
                FROM corr_bin c
                JOIN corr_ff f USING (street, direction)
                ORDER BY c.street, c.direction, c.time_bin
            ) TO '{corr_out}' (FORMAT PARQUET, COMPRESSION ZSTD);
            """
        )
        summary = con.execute(
            f"""
            SELECT
                COUNT(DISTINCT street) AS n_corridors,
                COUNT(DISTINCT street || '_' || direction) AS n_corr_dirs,
                AVG(corridor_freeflow_mph) AS avg_ff,
                MAX(speed_drop_pct) AS peak_drop
            FROM read_parquet('{corr_out}')
            """
        ).fetchone()
        logger.info(
            "Built %s & %s: %d corridors (%d directional pairs), avg freeflow=%.2f mph, peak drop=%.1f%%",
            seg_out.name,
            corr_out.name,
            summary[0],
            summary[1],
            summary[2],
            100.0 * summary[3],
        )
    finally:
        con.close()

    return seg_out, corr_out


def run_segment_ingestion_pipeline(
    years: tuple[int, ...] = DEFAULT_TRAFFIC_YEARS,
    force: bool = False,
) -> dict[str, Any]:
    """Download segment metadata and build 10-min weekday diurnal profiles for all requested years."""
    meta_parquet, meta_geojson = download_traffic_segments_metadata(force=force)
    per_year: dict[int, dict[str, Path]] = {}
    for yr in years:
        speeds_path = download_historical_segment_speeds(year=yr, force=force)
        seg_diurnal, corr_diurnal = compute_segment_and_corridor_diurnal_profiles(year=yr, force=force)
        per_year[yr] = {
            "speeds": speeds_path,
            "segment_diurnal": seg_diurnal,
            "corridor_diurnal": corr_diurnal,
        }
    return {"meta_parquet": meta_parquet, "meta_geojson": meta_geojson, "years": per_year}


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    run_segment_ingestion_pipeline()
