"""LODES cleaning pipeline: bbox clip, distance filter, HQ spike audit, spatial indexing, and ACS WFH scaling."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import duckdb
import h3
import pandas as pd

from chicago_commute.config import (
    DATA_INTERIM,
    DATA_PROCESSED,
    DEFAULT_YEARS,
    HQ_SPIKE_BLOCK_JOBS_THRESHOLD,
    MAX_COMMUTE_KM,
)

logger = logging.getLogger(__name__)

INTERIM_LODES_DIR = DATA_INTERIM / "lodes"
INTERIM_ACS_DIR = DATA_INTERIM / "acs"
INTERIM_TRAFFIC_DIR = DATA_INTERIM / "chicago_traffic"


def _build_block_spatial_lookup(con: duckdb.DuckDBPyConnection, od_raw_path: Path, regions_path: Path) -> pd.DataFrame:
    """Compute H3 res-7/res-8 indices and Chicago Traffic Region IDs once per distinct block in the OD table."""
    blocks_df = con.execute(
        f"""
        SELECT DISTINCT block_geoid, lat, lon
        FROM (
            SELECT h_geocode AS block_geoid, h_lat AS lat, h_lon AS lon
            FROM read_parquet('{od_raw_path}')
            WHERE h_in_bbox AND w_in_bbox
            UNION
            SELECT w_geocode AS block_geoid, w_lat AS lat, w_lon AS lon
            FROM read_parquet('{od_raw_path}')
            WHERE h_in_bbox AND w_in_bbox
        )
        WHERE lat IS NOT NULL AND lon IS NOT NULL
        """
    ).df()

    logger.info("Indexing %d unique blocks to H3 (res 7, 8) and 29 Chicago Traffic Regions...", len(blocks_df))
    lats = blocks_df["lat"].to_numpy()
    lons = blocks_df["lon"].to_numpy()

    blocks_df["h3_r7"] = [h3.latlng_to_cell(float(la), float(lo), 7) for la, lo in zip(lats, lons)]
    blocks_df["h3_r8"] = [h3.latlng_to_cell(float(la), float(lo), 8) for la, lo in zip(lats, lons)]

    # Assign each block to at most one Chicago Traffic Region (breaking tiny boundary overlaps by nearest region center)
    con.register("blocks_tmp", blocks_df)
    assigned = con.execute(
        f"""
        WITH matches AS (
            SELECT
                b.block_geoid,
                b.h3_r7,
                b.h3_r8,
                r.region_id,
                POWER(b.lat - r.center_lat, 2) + POWER(b.lon - r.center_lon, 2) AS dist2
            FROM blocks_tmp b
            LEFT JOIN read_parquet('{regions_path}') r
              ON b.lon >= r.west AND b.lon <= r.east
             AND b.lat >= r.south AND b.lat <= r.north
        )
        SELECT
            block_geoid,
            h3_r7,
            h3_r8,
            region_id
        FROM matches
        QUALIFY ROW_NUMBER() OVER (
            PARTITION BY block_geoid
            ORDER BY CASE WHEN region_id IS NULL THEN 1 ELSE 0 END, dist2 ASC, region_id ASC
        ) = 1
        """
    ).df()
    return assigned


def clean_lodes_year(
    year: int,
    max_commute_km: float = MAX_COMMUTE_KM,
    hq_threshold: int = HQ_SPIKE_BLOCK_JOBS_THRESHOLD,
    force: bool = False,
) -> tuple[Path, Path]:
    """Clean and enrich LODES OD for a given year, logging all filtering/adjustment steps transparently."""
    DATA_PROCESSED.mkdir(parents=True, exist_ok=True)
    od_raw_path = INTERIM_LODES_DIR / f"od_metro_raw_{year}.parquet"
    acs_tract_path = INTERIM_ACS_DIR / f"acs_commute_tract_{year}.parquet"
    acs_county_path = INTERIM_ACS_DIR / f"acs_commute_county_{year}.parquet"
    regions_path = INTERIM_TRAFFIC_DIR / "traffic_regions.parquet"

    for p in (od_raw_path, acs_tract_path, acs_county_path, regions_path):
        if not p.exists():
            raise FileNotFoundError(f"Missing prerequisite file: {p}")

    out_path = DATA_PROCESSED / f"od_clean_{year}.parquet"
    audit_path = DATA_PROCESSED / f"lodes_cleaning_audit_{year}.json"
    if out_path.exists() and audit_path.exists() and not force:
        logger.info("Using existing %s and %s", out_path.name, audit_path.name)
        return out_path, audit_path

    con = duckdb.connect()
    try:
        # 1. Pre-filter audit counts on raw metro-touching OD
        raw_audit = con.execute(
            f"""
            SELECT
                COUNT(*) AS raw_od_rows,
                SUM(S000) AS raw_total_jobs,
                SUM(CASE WHEN h_in_bbox AND w_in_bbox THEN S000 ELSE 0 END) AS both_in_bbox_jobs,
                SUM(CASE WHEN NOT h_in_bbox AND w_in_bbox THEN S000 ELSE 0 END) AS external_home_to_metro_work_jobs,
                SUM(CASE WHEN h_in_bbox AND NOT w_in_bbox THEN S000 ELSE 0 END) AS metro_home_to_external_work_jobs
            FROM read_parquet('{od_raw_path}')
            """
        ).fetchone()

        # 2. Spatial lookup per unique block (H3 r7/r8 + Traffic Region ID)
        block_lookup = _build_block_spatial_lookup(con, od_raw_path, regions_path)
        con.register("block_lookup", block_lookup)

        # 3. Compute metro-wide ACS fallback values
        metro_acs = con.execute(
            f"""
            SELECT
                SUM(wfh_workers) / NULLIF(SUM(workers_total), 0) AS wfh_share,
                SUM(B08301_E002) / NULLIF(SUM(physical_commuters), 0) AS car_share_of_physical,
                SUM(B08301_E010) / NULLIF(SUM(physical_commuters), 0) AS transit_share_of_physical
            FROM read_parquet('{acs_county_path}')
            """
        ).fetchone()
        metro_wfh = float(metro_acs[0])
        metro_car_phys = float(metro_acs[1])
        metro_transit_phys = float(metro_acs[2])

        # 4. Build cleaned OD table with Haversine distance, HQ spike flag, spatial IDs, and WFH-adjusted jobs
        # Haversine formula in km: 2 * 6371.0088 * ASIN(SQRT(SIN(dlat/2)^2 + COS(lat1)*COS(lat2)*SIN(dlon/2)^2))
        con.execute(
            f"""
            CREATE TEMP TABLE od_with_dist AS
            SELECT
                o.*,
                2.0 * 6371.0088 * ASIN(
                    LEAST(
                        1.0,
                        SQRT(
                            POWER(SIN(RADIANS(o.w_lat - o.h_lat) / 2.0), 2)
                            + COS(RADIANS(o.h_lat)) * COS(RADIANS(o.w_lat))
                            * POWER(SIN(RADIANS(o.w_lon - o.h_lon) / 2.0), 2)
                        )
                    )
                ) AS commute_km
            FROM read_parquet('{od_raw_path}') o
            WHERE o.h_in_bbox AND o.w_in_bbox
              AND o.h_lat IS NOT NULL AND o.h_lon IS NOT NULL
              AND o.w_lat IS NOT NULL AND o.w_lon IS NOT NULL;
            """
        )

        dist_audit = con.execute(
            f"""
            SELECT
                COUNT(*) AS bbox_rows,
                SUM(S000) AS bbox_jobs,
                SUM(CASE WHEN commute_km > {max_commute_km} THEN 1 ELSE 0 END) AS dropped_dist_rows,
                SUM(CASE WHEN commute_km > {max_commute_km} THEN S000 ELSE 0 END) AS dropped_dist_jobs,
                MEDIAN(CASE WHEN commute_km <= {max_commute_km} THEN commute_km END) AS median_commute_km,
                AVG(CASE WHEN commute_km <= {max_commute_km} THEN commute_km END) AS mean_commute_km
            FROM od_with_dist
            """
        ).fetchone()

        # 5. HQ concentration spike audit on distance-filtered OD
        top_blocks_df = con.execute(
            f"""
            SELECT
                w_geocode,
                ANY_VALUE(w_county_fips) AS w_county_fips,
                ANY_VALUE(w_tract_fips) AS w_tract_fips,
                ANY_VALUE(w_lat) AS w_lat,
                ANY_VALUE(w_lon) AS w_lon,
                ANY_VALUE(wb.region_id) AS w_region_id,
                SUM(S000) AS total_jobs,
                COUNT(*) AS n_origin_blocks,
                AVG(commute_km) AS mean_commute_km,
                MEDIAN(commute_km) AS median_commute_km,
                (SUM(S000) >= {hq_threshold}) AS is_hq_spike_block
            FROM od_with_dist o
            LEFT JOIN block_lookup wb ON o.w_geocode = wb.block_geoid
            WHERE commute_km <= {max_commute_km}
            GROUP BY w_geocode
            ORDER BY total_jobs DESC
            LIMIT 25
            """
        ).df()

        # Create temp table of HQ spike flags
        con.execute(
            f"""
            CREATE TEMP TABLE hq_blocks AS
            SELECT
                w_geocode,
                SUM(S000) AS w_block_total_jobs,
                (SUM(S000) >= {hq_threshold}) AS is_hq_spike_block
            FROM od_with_dist
            WHERE commute_km <= {max_commute_km}
            GROUP BY w_geocode;
            """
        )

        # 6. Join ACS tract/county fallback + block spatial IDs and write final cleaned Parquet
        con.execute(
            f"""
            COPY (
                WITH acs_t AS (
                    SELECT
                        tract_fips,
                        workers_total,
                        wfh_share,
                        car_share_of_physical,
                        transit_share_of_physical
                    FROM read_parquet('{acs_tract_path}')
                    WHERE workers_total > 0
                ),
                acs_c AS (
                    SELECT
                        county_fips,
                        wfh_share,
                        car_share_of_physical,
                        transit_share_of_physical
                    FROM read_parquet('{acs_county_path}')
                )
                SELECT
                    o.year,
                    o.h_geocode,
                    o.w_geocode,
                    o.h_state_fips,
                    o.h_county_fips,
                    o.h_tract_fips,
                    o.w_state_fips,
                    o.w_county_fips,
                    o.w_tract_fips,
                    o.h_lat,
                    o.h_lon,
                    o.w_lat,
                    o.w_lon,
                    hb.h3_r7 AS h_h3_r7,
                    hb.h3_r8 AS h_h3_r8,
                    wb.h3_r7 AS w_h3_r7,
                    wb.h3_r8 AS w_h3_r8,
                    hb.region_id AS h_region_id,
                    wb.region_id AS w_region_id,
                    o.commute_km,
                    hq.w_block_total_jobs,
                    hq.is_hq_spike_block,
                    CASE
                        WHEN t_acs.tract_fips IS NOT NULL THEN 'tract'
                        WHEN c_acs.county_fips IS NOT NULL THEN 'county'
                        ELSE 'metro'
                    END AS acs_match_level,
                    COALESCE(t_acs.wfh_share, c_acs.wfh_share, {metro_wfh}) AS wfh_share,
                    1.0 - COALESCE(t_acs.wfh_share, c_acs.wfh_share, {metro_wfh}) AS physical_factor,
                    COALESCE(t_acs.car_share_of_physical, c_acs.car_share_of_physical, {metro_car_phys}) AS car_share_of_physical,
                    COALESCE(t_acs.transit_share_of_physical, c_acs.transit_share_of_physical, {metro_transit_phys}) AS transit_share_of_physical,
                    o.S000,
                    o.SA01, o.SA02, o.SA03,
                    o.SE01, o.SE02, o.SE03,
                    o.SI01, o.SI02, o.SI03,
                    o.S000 * (1.0 - COALESCE(t_acs.wfh_share, c_acs.wfh_share, {metro_wfh})) AS S000_physical,
                    o.S000 * COALESCE(t_acs.wfh_share, c_acs.wfh_share, {metro_wfh}) AS S000_wfh,
                    o.SA01 * (1.0 - COALESCE(t_acs.wfh_share, c_acs.wfh_share, {metro_wfh})) AS SA01_physical,
                    o.SA02 * (1.0 - COALESCE(t_acs.wfh_share, c_acs.wfh_share, {metro_wfh})) AS SA02_physical,
                    o.SA03 * (1.0 - COALESCE(t_acs.wfh_share, c_acs.wfh_share, {metro_wfh})) AS SA03_physical,
                    o.SE01 * (1.0 - COALESCE(t_acs.wfh_share, c_acs.wfh_share, {metro_wfh})) AS SE01_physical,
                    o.SE02 * (1.0 - COALESCE(t_acs.wfh_share, c_acs.wfh_share, {metro_wfh})) AS SE02_physical,
                    o.SE03 * (1.0 - COALESCE(t_acs.wfh_share, c_acs.wfh_share, {metro_wfh})) AS SE03_physical,
                    o.SI01 * (1.0 - COALESCE(t_acs.wfh_share, c_acs.wfh_share, {metro_wfh})) AS SI01_physical,
                    o.SI02 * (1.0 - COALESCE(t_acs.wfh_share, c_acs.wfh_share, {metro_wfh})) AS SI02_physical,
                    o.SI03 * (1.0 - COALESCE(t_acs.wfh_share, c_acs.wfh_share, {metro_wfh})) AS SI03_physical
                FROM od_with_dist o
                JOIN block_lookup hb ON o.h_geocode = hb.block_geoid
                JOIN block_lookup wb ON o.w_geocode = wb.block_geoid
                JOIN hq_blocks hq ON o.w_geocode = hq.w_geocode
                LEFT JOIN acs_t t_acs ON o.h_tract_fips = t_acs.tract_fips
                LEFT JOIN acs_c c_acs ON o.h_county_fips = c_acs.county_fips
                WHERE o.commute_km <= {max_commute_km}
            ) TO '{out_path}' (FORMAT PARQUET, COMPRESSION ZSTD);
            """
        )

        # 7. Final post-cleaning summary & ACS match audit
        clean_stats = con.execute(
            f"""
            SELECT
                COUNT(*) AS clean_od_rows,
                SUM(S000) AS clean_total_jobs,
                SUM(S000_physical) AS clean_physical_commuters,
                SUM(S000_wfh) AS clean_wfh_workers,
                SUM(CASE WHEN acs_match_level = 'tract' THEN S000 ELSE 0 END) AS jobs_matched_tract,
                SUM(CASE WHEN acs_match_level = 'county' THEN S000 ELSE 0 END) AS jobs_matched_county,
                SUM(CASE WHEN acs_match_level = 'metro' THEN S000 ELSE 0 END) AS jobs_matched_metro,
                SUM(CASE WHEN is_hq_spike_block THEN S000 ELSE 0 END) AS hq_spike_flagged_jobs,
                COUNT(DISTINCT CASE WHEN is_hq_spike_block THEN w_geocode END) AS hq_spike_block_count,
                SUM(CASE WHEN h_region_id IS NOT NULL THEN S000_physical ELSE 0 END) AS chicago_home_physical,
                SUM(CASE WHEN w_region_id IS NOT NULL THEN S000_physical ELSE 0 END) AS chicago_work_physical
            FROM read_parquet('{out_path}')
            """
        ).fetchone()

        audit: dict[str, Any] = {
            "year": year,
            "parameters": {
                "max_commute_km": max_commute_km,
                "hq_threshold_jobs": hq_threshold,
            },
            "raw_metro_touching": {
                "od_rows": int(raw_audit[0]),
                "total_jobs": int(raw_audit[1]),
                "both_in_bbox_jobs": int(raw_audit[2]),
                "dropped_external_home_jobs": int(raw_audit[3]),
                "dropped_external_work_jobs": int(raw_audit[4]),
            },
            "distance_filter": {
                "bbox_od_rows": int(dist_audit[0]),
                "bbox_jobs": int(dist_audit[1]),
                "dropped_over_max_km_rows": int(dist_audit[2]),
                "dropped_over_max_km_jobs": int(dist_audit[3]),
                "median_commute_km": round(float(dist_audit[4]), 2),
                "mean_commute_km": round(float(dist_audit[5]), 2),
            },
            "clean_output": {
                "od_rows": int(clean_stats[0]),
                "total_jobs": int(clean_stats[1]),
                "physical_commuters": round(float(clean_stats[2]), 1),
                "wfh_workers": round(float(clean_stats[3]), 1),
                "effective_wfh_pct": round(100.0 * float(clean_stats[3]) / max(float(clean_stats[1]), 1.0), 2),
                "acs_tract_match_pct": round(100.0 * float(clean_stats[4]) / max(float(clean_stats[1]), 1.0), 2),
                "acs_county_fallback_pct": round(100.0 * float(clean_stats[5]) / max(float(clean_stats[1]), 1.0), 2),
                "acs_metro_fallback_pct": round(100.0 * float(clean_stats[6]) / max(float(clean_stats[1]), 1.0), 2),
                "hq_spike_flagged_blocks": int(clean_stats[8]),
                "hq_spike_flagged_jobs": int(clean_stats[7]),
                "chicago_region_home_physical": round(float(clean_stats[9]), 1),
                "chicago_region_work_physical": round(float(clean_stats[10]), 1),
            },
            "top_25_workplace_blocks": top_blocks_df.to_dict(orient="records"),
        }

        audit_path.write_text(json.dumps(audit, indent=2), encoding="utf-8")
        logger.info(
            "Cleaned LODES %d -> %s | total_jobs=%d, physical=%.0f, WFH=%.1f%%, tract_match=%.1f%%, median_km=%.2f",
            year,
            out_path.name,
            audit["clean_output"]["total_jobs"],
            audit["clean_output"]["physical_commuters"],
            audit["clean_output"]["effective_wfh_pct"],
            audit["clean_output"]["acs_tract_match_pct"],
            audit["distance_filter"]["median_commute_km"],
        )
    finally:
        con.close()

    return out_path, audit_path


def run_cleaning_pipeline(years: tuple[int, ...] = DEFAULT_YEARS, force: bool = False) -> dict[int, tuple[Path, Path]]:
    """Run LODES cleaning for all requested years."""
    return {yr: clean_lodes_year(year=yr, force=force) for yr in years}


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    run_cleaning_pipeline()
