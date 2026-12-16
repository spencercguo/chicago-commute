"""Spatial-temporal join and statistical correlation between 24h commuter flux and Chicago arterial traffic speeds."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import pandas as pd
from scipy import stats

from chicago_commute.config import (
    DATA_INTERIM,
    DATA_PROCESSED,
    DEFAULT_TRAFFIC_YEARS,
    TRAFFIC_YEAR_META,
    demand_year_for_traffic_year,
)

logger = logging.getLogger(__name__)


def _safe_corr(x: np.ndarray, y: np.ndarray) -> tuple[float, float, float, float]:
    """Return (pearson_r, pearson_p, spearman_rho, spearman_p) handling constant arrays gracefully."""
    mask = np.isfinite(x) & np.isfinite(y)
    x, y = x[mask], y[mask]
    if len(x) < 5 or np.std(x) == 0 or np.std(y) == 0:
        return (float("nan"), float("nan"), float("nan"), float("nan"))
    pr, pp = stats.pearsonr(x, y)
    sr, sp = stats.spearmanr(x, y)
    return (float(pr), float(pp), float(sr), float(sp))


def run_traffic_correlation(year: int, force: bool = False) -> dict[str, Path]:
    """Join 29 Chicago Traffic Region commuter curves to weekday arterial speed profiles."""
    DATA_PROCESSED.mkdir(parents=True, exist_ok=True)
    demand_year = demand_year_for_traffic_year(year)
    year_meta = TRAFFIC_YEAR_META.get(year, {})
    is_partial = bool(year_meta.get("partial", False))
    reg_commute_path = DATA_PROCESSED / f"region_workday_{demand_year}.parquet"
    reg_traffic_path = DATA_INTERIM / "chicago_traffic" / f"traffic_region_diurnal_{year}.parquet"

    for p in (reg_commute_path, reg_traffic_path):
        if not p.exists():
            raise FileNotFoundError(f"Missing prerequisite file: {p}")

    out_paths = {
        "joined": DATA_PROCESSED / f"region_commute_traffic_{year}.parquet",
        "regional_stats": DATA_PROCESSED / f"region_correlation_summary_{year}.parquet",
        "lag_analysis": DATA_PROCESSED / f"region_lag_analysis_{year}.parquet",
        "report": DATA_PROCESSED / f"traffic_correlation_report_{year}.json",
    }
    if all(p.exists() for p in out_paths.values()) and not force:
        logger.info("Using existing traffic correlation outputs for %d", year)
        return out_paths

    con = duckdb.connect()
    try:
        # 1. Exact 1:1 join on (region_id, time_bin)
        joined_df = con.execute(
            f"""
            SELECT
                {year}::SMALLINT AS year,
                c.region_id,
                c.region,
                c.area_km2,
                c.time_bin,
                c.minute_of_day,
                c.home_physical,
                c.home_wfh,
                c.at_work,
                c.total_present,
                c.home_departing_am,
                c.home_returning_pm,
                c.work_arriving_am,
                c.work_departing_pm,
                c.commuter_flux_total,
                c.car_commuter_flux,
                c.transit_commuter_flux,
                c.commuter_flux_per_km2,
                c.car_flux_per_km2,
                c.se01_at_work,
                c.se02_at_work,
                c.se03_at_work,
                t.n_obs,
                t.median_speed_mph,
                t.mean_speed_mph,
                t.p25_speed_mph,
                t.p75_speed_mph,
                t.avg_bus_count,
                t.avg_num_reads,
                t.freeflow_speed_mph,
                t.speed_drop_mph,
                t.speed_drop_pct,
                t.travel_time_index,
                -- Transit share of this region's active commuter flux
                c.transit_commuter_flux / NULLIF(c.car_commuter_flux + c.transit_commuter_flux, 0) AS flux_transit_share
            FROM read_parquet('{reg_commute_path}') c
            JOIN read_parquet('{reg_traffic_path}') t
              ON c.region_id = t.region_id AND c.time_bin = t.time_bin
            ORDER BY c.region_id, c.time_bin
            """
        ).df()

        con.register("joined_df", joined_df)
        con.execute(f"COPY joined_df TO '{out_paths['joined']}' (FORMAT PARQUET, COMPRESSION ZSTD)")

        # 2. Per-region diurnal correlation (active daytime/commute window 05:00-22:00 + full 24h)
        # Plus lag analysis (-60 to +60 min in 10-min steps): positive lag means speed drop peaks AFTER commuter flux!
        reg_rows: list[dict[str, Any]] = []
        lag_rows: list[dict[str, Any]] = []

        min_bin_obs = 10 if is_partial else 20
        for reg_id, grp in joined_df.groupby("region_id", sort=True):
            grp = grp.sort_values("time_bin")
            # Focus on well-observed bins (n_obs >= 20 for full years, >= 10 for partial years)
            obs = grp[grp["n_obs"] >= min_bin_obs]
            day = obs[(obs["time_bin"] >= 30) & (obs["time_bin"] <= 132)]  # 05:00 - 22:00

            pr_flux, pp_flux, sr_flux, _ = _safe_corr(obs["commuter_flux_total"].to_numpy(), obs["speed_drop_pct"].to_numpy())
            pr_day, _, _, _ = _safe_corr(day["commuter_flux_total"].to_numpy(), day["speed_drop_pct"].to_numpy())
            pr_work, _, _, _ = _safe_corr(obs["at_work"].to_numpy(), obs["speed_drop_pct"].to_numpy())
            pr_car, _, _, _ = _safe_corr(obs["car_commuter_flux"].to_numpy(), obs["speed_drop_pct"].to_numpy())

            # Lag cross-correlation over full 144-bin circular day (reindexed to 0..143; _safe_corr masks NaN gaps)
            best_lag_min = 0
            best_lag_r = pr_flux
            if len(grp) >= 96:
                g144 = grp.set_index("time_bin").reindex(range(144))
                flux_arr = g144["commuter_flux_total"].to_numpy(dtype=np.float64)
                drop_arr = g144["speed_drop_pct"].to_numpy(dtype=np.float64)
                best_r_val = -2.0
                for lag_bins in range(-6, 7):
                    # Shift speed_drop backwards by lag_bins -> correlates flux(t) with speed_drop(t + lag_bins)
                    shifted_drop = np.roll(drop_arr, -lag_bins)
                    r_lag, p_lag, rho_lag, _ = _safe_corr(flux_arr, shifted_drop)
                    lag_rows.append(
                        {
                            "year": year,
                            "region_id": int(reg_id),
                            "region": str(grp["region"].iloc[0]),
                            "lag_minutes": lag_bins * 10,
                            "pearson_r": r_lag,
                            "spearman_rho": rho_lag,
                            "p_value": p_lag,
                        }
                    )
                    if np.isfinite(r_lag) and r_lag > best_r_val:
                        best_r_val = r_lag
                        best_lag_min = lag_bins * 10
                        best_lag_r = r_lag

            # Rush-hour summaries: AM peak (07:00-09:00, bins 42..53) and PM peak (16:00-18:00, bins 96..107)
            am = grp[(grp["time_bin"] >= 42) & (grp["time_bin"] <= 53)]
            pm = grp[(grp["time_bin"] >= 96) & (grp["time_bin"] <= 107)]
            mid = grp[(grp["time_bin"] >= 60) & (grp["time_bin"] <= 83)]  # 10:00-14:00

            reg_rows.append(
                {
                    "year": year,
                    "region_id": int(reg_id),
                    "region": str(grp["region"].iloc[0]),
                    "area_km2": float(grp["area_km2"].iloc[0]),
                    "freeflow_speed_mph": float(grp["freeflow_speed_mph"].iloc[0]),
                    "am_median_speed_mph": float(am["median_speed_mph"].mean()),
                    "pm_median_speed_mph": float(pm["median_speed_mph"].mean()),
                    "am_speed_drop_pct": float(am["speed_drop_pct"].mean()),
                    "pm_speed_drop_pct": float(pm["speed_drop_pct"].mean()),
                    "midday_speed_drop_pct": float(mid["speed_drop_pct"].mean()),
                    "peak_at_work": float(grp["at_work"].max()),
                    "am_commuter_flux": float(am["commuter_flux_total"].mean()),
                    "pm_commuter_flux": float(pm["commuter_flux_total"].mean()),
                    "am_flux_per_km2": float(am["commuter_flux_per_km2"].mean()),
                    "pm_flux_per_km2": float(pm["commuter_flux_per_km2"].mean()),
                    "am_car_flux_per_km2": float(am["car_flux_per_km2"].mean()),
                    "transit_share_of_flux": float(grp["flux_transit_share"].mean()),
                    "r_24h_flux_vs_drop": pr_flux,
                    "p_24h_flux_vs_drop": pp_flux,
                    "rho_24h_flux_vs_drop": sr_flux,
                    "r_daytime_flux_vs_drop": pr_day,
                    "r_24h_work_vs_drop": pr_work,
                    "r_24h_car_vs_drop": pr_car,
                    "best_lag_minutes": best_lag_min,
                    "best_lag_r": best_lag_r,
                }
            )

        reg_summary_df = pd.DataFrame(reg_rows).sort_values("region_id").reset_index(drop=True)
        lag_df = pd.DataFrame(lag_rows)

        con.register("reg_summary_df", reg_summary_df)
        con.execute(f"COPY reg_summary_df TO '{out_paths['regional_stats']}' (FORMAT PARQUET, COMPRESSION ZSTD)")
        con.register("lag_df", lag_df)
        con.execute(f"COPY lag_df TO '{out_paths['lag_analysis']}' (FORMAT PARQUET, COMPRESSION ZSTD)")

        # 3. Cross-regional spatial correlations (across the 29 regions) & citywide diurnal curve correlation
        city_diurnal = (
            joined_df.groupby("time_bin", as_index=False)
            .agg(
                commuter_flux_total=("commuter_flux_total", "sum"),
                car_commuter_flux=("car_commuter_flux", "sum"),
                at_work=("at_work", "sum"),
                mean_speed_drop_pct=("speed_drop_pct", "mean"),
                mean_speed_mph=("median_speed_mph", "mean"),
            )
            .sort_values("time_bin")
        )
        city_flux_r, city_flux_p, city_flux_rho, _ = _safe_corr(
            city_diurnal["commuter_flux_total"].to_numpy(),
            city_diurnal["mean_speed_drop_pct"].to_numpy(),
        )
        city_work_r, city_work_p, city_work_rho, _ = _safe_corr(
            city_diurnal["at_work"].to_numpy(),
            city_diurnal["mean_speed_drop_pct"].to_numpy(),
        )

        # Cross-sectional across 29 regions: AM flux density vs AM speed drop, PM flux density vs PM speed drop
        xs_am_r, xs_am_p, xs_am_rho, _ = _safe_corr(
            np.log1p(reg_summary_df["am_flux_per_km2"].to_numpy()),
            reg_summary_df["am_speed_drop_pct"].to_numpy(),
        )
        xs_pm_r, xs_pm_p, xs_pm_rho, _ = _safe_corr(
            np.log1p(reg_summary_df["pm_flux_per_km2"].to_numpy()),
            reg_summary_df["pm_speed_drop_pct"].to_numpy(),
        )
        xs_car_am_r, xs_car_am_p, xs_car_am_rho, _ = _safe_corr(
            np.log1p(reg_summary_df["am_car_flux_per_km2"].to_numpy()),
            reg_summary_df["am_speed_drop_pct"].to_numpy(),
        )

        # Citywide optimal lag (reindexed to 0..143 so overnight missing bins don't skip lag computation)
        best_city_lag = None
        if len(city_diurnal) >= 96:
            c144 = city_diurnal.set_index("time_bin").reindex(range(144))
            c_flux = c144["commuter_flux_total"].to_numpy(dtype=np.float64)
            c_drop = c144["mean_speed_drop_pct"].to_numpy(dtype=np.float64)
            best_val = -2.0
            for lag_bins in range(-6, 7):
                r_l, _, _, _ = _safe_corr(c_flux, np.roll(c_drop, -lag_bins))
                if np.isfinite(r_l) and r_l > best_val:
                    best_val = r_l
                    best_city_lag = {"lag_minutes": lag_bins * 10, "pearson_r": round(r_l, 4)}

        report: dict[str, Any] = {
            "year": year,
            "demand_year": demand_year,
            "is_partial_year": is_partial,
            "coverage": str(year_meta.get("coverage", year)),
            "n_regions_matched": int(reg_summary_df["region_id"].nunique()),
            "citywide_diurnal": {
                "commuter_flux_vs_speed_drop": {
                    "pearson_r": round(city_flux_r, 4),
                    "p_value": city_flux_p,
                    "spearman_rho": round(city_flux_rho, 4),
                },
                "at_work_vs_speed_drop": {
                    "pearson_r": round(city_work_r, 4),
                    "p_value": city_work_p,
                    "spearman_rho": round(city_work_rho, 4),
                },
                "best_citywide_lag": best_city_lag,
            },
            "cross_regional_29": {
                "log_am_flux_per_km2_vs_am_speed_drop": {
                    "pearson_r": round(xs_am_r, 4),
                    "p_value": xs_am_p,
                    "spearman_rho": round(xs_am_rho, 4),
                },
                "log_am_car_flux_per_km2_vs_am_speed_drop": {
                    "pearson_r": round(xs_car_am_r, 4),
                    "p_value": xs_car_am_p,
                    "spearman_rho": round(xs_car_am_rho, 4),
                },
                "log_pm_flux_per_km2_vs_pm_speed_drop": {
                    "pearson_r": round(xs_pm_r, 4),
                    "p_value": xs_pm_p,
                    "spearman_rho": round(xs_pm_rho, 4),
                },
            },
            "median_region_r_flux_vs_drop": round(float(reg_summary_df["r_24h_flux_vs_drop"].median()), 4),
            "median_region_r_work_vs_drop": round(float(reg_summary_df["r_24h_work_vs_drop"].median()), 4),
            "median_best_lag_minutes": float(reg_summary_df["best_lag_minutes"].median()),
            "top_5_congested_pm_regions": reg_summary_df.nlargest(5, "pm_speed_drop_pct")[
                ["region_id", "region", "pm_speed_drop_pct", "pm_median_speed_mph", "pm_flux_per_km2", "transit_share_of_flux"]
            ].to_dict(orient="records"),
        }
        out_paths["report"].write_text(json.dumps(report, indent=2), encoding="utf-8")
        logger.info(
            "Traffic correlation %d complete | citywide r(flux, drop)=%.3f, r(at_work, drop)=%.3f | "
            "29-region cross-sectional r(log AM flux/km2, AM drop)=%.3f, PM=%.3f",
            year,
            city_flux_r,
            city_work_r,
            xs_am_r,
            xs_pm_r,
        )
    finally:
        con.close()

    return out_paths


def run_traffic_correlation_pipeline(
    years: tuple[int, ...] = DEFAULT_TRAFFIC_YEARS,
    force: bool = False,
) -> dict[int, dict[str, Path]]:
    """Run traffic correlation for all requested years."""
    return {yr: run_traffic_correlation(year=yr, force=force) for yr in years}


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    run_traffic_correlation_pipeline()
