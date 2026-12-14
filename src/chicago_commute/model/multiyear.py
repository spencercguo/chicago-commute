"""Multi-year (2019 vs. 2024) and demographic slicing analysis (earnings SE01-03, age SA01-03, industry SI01-03)."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import duckdb
from scipy import stats

from chicago_commute.config import DATA_PROCESSED

logger = logging.getLogger(__name__)


def run_multiyear_diff(
    base_year: int = 2019,
    target_year: int = 2024,
    force: bool = False,
) -> dict[str, Path]:
    """Compare pre- vs. post-COVID commuter shifts across geography, demographics, and regional traffic speeds."""
    DATA_PROCESSED.mkdir(parents=True, exist_ok=True)

    od_base = DATA_PROCESSED / f"od_clean_{base_year}.parquet"
    od_target = DATA_PROCESSED / f"od_clean_{target_year}.parquet"
    corr_base = DATA_PROCESSED / f"region_correlation_summary_{base_year}.parquet"
    corr_target = DATA_PROCESSED / f"region_correlation_summary_{target_year}.parquet"

    out_paths = {
        "demographic_diff": DATA_PROCESSED / f"diff_demographics_{base_year}_{target_year}.parquet",
        "h3_diff": DATA_PROCESSED / f"diff_h3_r7_{base_year}_{target_year}.parquet",
        "region_diff": DATA_PROCESSED / f"diff_regions_{base_year}_{target_year}.parquet",
        "summary_json": DATA_PROCESSED / f"diff_summary_{base_year}_{target_year}.json",
    }
    if all(p.exists() for p in out_paths.values()) and not force:
        logger.info("Using existing multi-year diff outputs (%d vs %d)", base_year, target_year)
        return out_paths

    con = duckdb.connect()
    try:
        # 1. Demographic slicing across earnings (SE), age (SA), industry (SI), split by Loop vs. Rest of Chicago vs. Suburbs
        con.execute(
            f"""
            COPY (
                WITH combined AS (
                    SELECT
                        year,
                        CASE
                            WHEN w_region_id IN (12, 13, 29) THEN 'Central Business District (Loop / Near North / Lakefront)'
                            WHEN w_region_id IS NOT NULL THEN 'Rest of City of Chicago (26 Regions)'
                            ELSE 'Suburban Chicago Metro'
                        END AS work_zone,
                        S000, S000_physical, S000_wfh,
                        SE01, SE02, SE03, SE01_physical, SE02_physical, SE03_physical,
                        SA01, SA02, SA03, SA01_physical, SA02_physical, SA03_physical,
                        SI01, SI02, SI03, SI01_physical, SI02_physical, SI03_physical
                    FROM read_parquet('{od_base}')
                    UNION ALL
                    SELECT
                        year,
                        CASE
                            WHEN w_region_id IN (12, 13, 29) THEN 'Central Business District (Loop / Near North / Lakefront)'
                            WHEN w_region_id IS NOT NULL THEN 'Rest of City of Chicago (26 Regions)'
                            ELSE 'Suburban Chicago Metro'
                        END AS work_zone,
                        S000, S000_physical, S000_wfh,
                        SE01, SE02, SE03, SE01_physical, SE02_physical, SE03_physical,
                        SA01, SA02, SA03, SA01_physical, SA02_physical, SA03_physical,
                        SI01, SI02, SI03, SI01_physical, SI02_physical, SI03_physical
                    FROM read_parquet('{od_target}')
                ),
                long_slices AS (
                    SELECT year, work_zone, 'Total' AS dimension, 'All Jobs' AS segment, SUM(S000) AS total_jobs, SUM(S000_physical) AS physical_commuters FROM combined GROUP BY 1, 2
                    UNION ALL SELECT year, work_zone, 'Earnings', 'SE01 (<= $1,250/mo)', SUM(SE01), SUM(SE01_physical) FROM combined GROUP BY 1, 2
                    UNION ALL SELECT year, work_zone, 'Earnings', 'SE02 ($1,251-$3,333/mo)', SUM(SE02), SUM(SE02_physical) FROM combined GROUP BY 1, 2
                    UNION ALL SELECT year, work_zone, 'Earnings', 'SE03 (> $3,333/mo)', SUM(SE03), SUM(SE03_physical) FROM combined GROUP BY 1, 2
                    UNION ALL SELECT year, work_zone, 'Age', 'SA01 (<= 29)', SUM(SA01), SUM(SA01_physical) FROM combined GROUP BY 1, 2
                    UNION ALL SELECT year, work_zone, 'Age', 'SA02 (30-54)', SUM(SA02), SUM(SA02_physical) FROM combined GROUP BY 1, 2
                    UNION ALL SELECT year, work_zone, 'Age', 'SA03 (>= 55)', SUM(SA03), SUM(SA03_physical) FROM combined GROUP BY 1, 2
                    UNION ALL SELECT year, work_zone, 'Industry', 'SI01 (Goods Producing)', SUM(SI01), SUM(SI01_physical) FROM combined GROUP BY 1, 2
                    UNION ALL SELECT year, work_zone, 'Industry', 'SI02 (Trade/Transp/Util)', SUM(SI02), SUM(SI02_physical) FROM combined GROUP BY 1, 2
                    UNION ALL SELECT year, work_zone, 'Industry', 'SI03 (All Other Services)', SUM(SI03), SUM(SI03_physical) FROM combined GROUP BY 1, 2
                )
                SELECT
                    b.work_zone,
                    b.dimension,
                    b.segment,
                    b.total_jobs AS total_jobs_{base_year},
                    t.total_jobs AS total_jobs_{target_year},
                    t.total_jobs - b.total_jobs AS total_jobs_diff,
                    (t.total_jobs - b.total_jobs) / NULLIF(b.total_jobs, 0) AS total_jobs_pct_change,
                    b.physical_commuters AS physical_{base_year},
                    t.physical_commuters AS physical_{target_year},
                    t.physical_commuters - b.physical_commuters AS physical_diff,
                    (t.physical_commuters - b.physical_commuters) / NULLIF(b.physical_commuters, 0) AS physical_pct_change
                FROM long_slices b
                JOIN long_slices t
                  ON b.work_zone = t.work_zone
                 AND b.dimension = t.dimension
                 AND b.segment = t.segment
                WHERE b.year = {base_year} AND t.year = {target_year}
                ORDER BY b.work_zone, b.dimension, b.segment
            ) TO '{out_paths['demographic_diff']}' (FORMAT PARQUET, COMPRESSION ZSTD);
            """
        )

        # 2. H3 Res-7 workplace & residential shift (2019 -> 2024)
        con.execute(
            f"""
            COPY (
                WITH w_base AS (
                    SELECT w_h3_r7 AS h3_cell, SUM(S000) AS jobs, SUM(S000_physical) AS phys, SUM(SE03_physical) AS se03_phys
                    FROM read_parquet('{od_base}') GROUP BY 1
                ),
                w_target AS (
                    SELECT w_h3_r7 AS h3_cell, SUM(S000) AS jobs, SUM(S000_physical) AS phys, SUM(SE03_physical) AS se03_phys
                    FROM read_parquet('{od_target}') GROUP BY 1
                )
                SELECT
                    COALESCE(b.h3_cell, t.h3_cell) AS h3_cell,
                    COALESCE(b.jobs, 0) AS work_jobs_{base_year},
                    COALESCE(t.jobs, 0) AS work_jobs_{target_year},
                    COALESCE(t.jobs, 0) - COALESCE(b.jobs, 0) AS work_jobs_diff,
                    COALESCE(b.phys, 0.0) AS work_phys_{base_year},
                    COALESCE(t.phys, 0.0) AS work_phys_{target_year},
                    COALESCE(t.phys, 0.0) - COALESCE(b.phys, 0.0) AS work_phys_diff,
                    (COALESCE(t.phys, 0.0) - COALESCE(b.phys, 0.0)) / NULLIF(COALESCE(b.phys, 0.0), 0.0) AS work_phys_pct_change,
                    COALESCE(t.se03_phys, 0.0) - COALESCE(b.se03_phys, 0.0) AS se03_work_phys_diff
                FROM w_base b
                FULL OUTER JOIN w_target t USING (h3_cell)
                ORDER BY work_phys_diff ASC
            ) TO '{out_paths['h3_diff']}' (FORMAT PARQUET, COMPRESSION ZSTD);
            """
        )

        # 3. 29 Chicago Traffic Regions: 2019 -> 2024 commuter change vs. arterial speed change
        summary: dict[str, Any] = {"base_year": base_year, "target_year": target_year}
        if corr_base.exists() and corr_target.exists():
            reg_diff_df = con.execute(
                f"""
                SELECT
                    b.region_id,
                    b.region,
                    b.area_km2,
                    b.peak_at_work AS peak_at_work_{base_year},
                    t.peak_at_work AS peak_at_work_{target_year},
                    (t.peak_at_work - b.peak_at_work) / NULLIF(b.peak_at_work, 0) AS peak_work_pct_change,
                    b.am_commuter_flux AS am_flux_{base_year},
                    t.am_commuter_flux AS am_flux_{target_year},
                    (t.am_commuter_flux - b.am_commuter_flux) / NULLIF(b.am_commuter_flux, 0) AS am_flux_pct_change,
                    b.pm_commuter_flux AS pm_flux_{base_year},
                    t.pm_commuter_flux AS pm_flux_{target_year},
                    (t.pm_commuter_flux - b.pm_commuter_flux) / NULLIF(b.pm_commuter_flux, 0) AS pm_flux_pct_change,
                    b.am_median_speed_mph AS am_speed_{base_year},
                    t.am_median_speed_mph AS am_speed_{target_year},
                    t.am_median_speed_mph - b.am_median_speed_mph AS am_speed_diff_mph,
                    b.pm_median_speed_mph AS pm_speed_{base_year},
                    t.pm_median_speed_mph AS pm_speed_{target_year},
                    t.pm_median_speed_mph - b.pm_median_speed_mph AS pm_speed_diff_mph,
                    b.am_speed_drop_pct AS am_drop_{base_year},
                    t.am_speed_drop_pct AS am_drop_{target_year},
                    t.am_speed_drop_pct - b.am_speed_drop_pct AS am_drop_pct_pt_change,
                    b.pm_speed_drop_pct AS pm_drop_{base_year},
                    t.pm_speed_drop_pct AS pm_drop_{target_year},
                    t.pm_speed_drop_pct - b.pm_speed_drop_pct AS pm_drop_pct_pt_change,
                    t.transit_share_of_flux AS transit_share_{target_year}
                FROM read_parquet('{corr_base}') b
                JOIN read_parquet('{corr_target}') t USING (region_id)
                ORDER BY region_id
                """
            ).df()
            con.register("reg_diff_df", reg_diff_df)
            con.execute(f"COPY reg_diff_df TO '{out_paths['region_diff']}' (FORMAT PARQUET, COMPRESSION ZSTD)")

            am_r, am_p = stats.pearsonr(reg_diff_df["am_flux_pct_change"], reg_diff_df["am_drop_pct_pt_change"])
            pm_r, pm_p = stats.pearsonr(reg_diff_df["pm_flux_pct_change"], reg_diff_df["pm_drop_pct_pt_change"])
            summary["region_change_vs_speed_change"] = {
                "am_flux_pct_vs_am_drop_change": {"pearson_r": round(float(am_r), 4), "p_value": float(am_p)},
                "pm_flux_pct_vs_pm_drop_change": {"pearson_r": round(float(pm_r), 4), "p_value": float(pm_p)},
                "mean_am_speed_change_mph": round(float(reg_diff_df["am_speed_diff_mph"].mean()), 2),
                "mean_pm_speed_change_mph": round(float(reg_diff_df["pm_speed_diff_mph"].mean()), 2),
            }

        demo_df = con.execute(
            f"""
            SELECT work_zone, dimension, segment,
                   ROUND(total_jobs_pct_change * 100, 1) AS total_jobs_pct,
                   ROUND(physical_pct_change * 100, 1) AS physical_pct
            FROM read_parquet('{out_paths['demographic_diff']}')
            WHERE dimension IN ('Total', 'Earnings')
            """
        ).df()
        summary["zone_and_earnings_highlights"] = demo_df.to_dict(orient="records")
        out_paths["summary_json"].write_text(json.dumps(summary, indent=2), encoding="utf-8")
        logger.info("Multi-year diff (%d -> %d) complete -> %s", base_year, target_year, out_paths["summary_json"].name)
    finally:
        con.close()

    return out_paths


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    run_multiyear_diff()
