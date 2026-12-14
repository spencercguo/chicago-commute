"""24-hour workday commuter state model (10-minute bins: home / in_transit_to_work / at_work / in_transit_to_home).

Computes exact 1-minute circular convolutions of:
  1. Home-tract ACS B08302 departure time distribution
  2. Home-tract ACS B08303 one-way travel time distribution
  3. BLS ATUS weekday work-shift duration distribution (full-time + part-time mixture)
Then averages to 144 ten-minute bins per day and aggregates across:
  - Metro-wide curves (total + earnings SE01-03, age SA01-03, industry SI01-03)
  - H3 resolution-7 hexagons (for interactive PyDeck time-of-day maps)
  - 29 Chicago Traffic Regions (for direct correlation with arterial traffic speeds)
"""

from __future__ import annotations

import logging
from pathlib import Path

import duckdb
import h3
import numpy as np
import pandas as pd

from chicago_commute.config import (
    BIN_MINUTES,
    DATA_INTERIM,
    DATA_PROCESSED,
    DEFAULT_YEARS,
    N_TIME_BINS,
)

logger = logging.getLogger(__name__)

MINUTES_PER_DAY = 1440

# ACS B08302 departure time bins: (column_name, start_minute_inclusive, end_minute_exclusive, weight_shape)
# E002 (12:00 AM - 4:59 AM) uses a rising ramp peaked near 4:00-4:59 AM;
# E015 (4:00 PM - 11:59 PM) uses a decaying profile peaked near 4:00-6:00 PM;
# All 30-min and 60-min peak bins use uniform distribution within their exact interval.
B08302_BINS: tuple[tuple[str, int, int, str], ...] = (
    ("B08302_E002", 0, 300, "ramp_up"),       # 12:00 AM - 4:59 AM
    ("B08302_E003", 300, 330, "uniform"),     # 5:00 - 5:29 AM
    ("B08302_E004", 330, 360, "uniform"),     # 5:30 - 5:59 AM
    ("B08302_E005", 360, 390, "uniform"),     # 6:00 - 6:29 AM
    ("B08302_E006", 390, 420, "uniform"),     # 6:30 - 6:59 AM
    ("B08302_E007", 420, 450, "uniform"),     # 7:00 - 7:29 AM
    ("B08302_E008", 450, 480, "uniform"),     # 7:30 - 7:59 AM
    ("B08302_E009", 480, 510, "uniform"),     # 8:00 - 8:29 AM
    ("B08302_E010", 510, 540, "uniform"),     # 8:30 - 8:59 AM
    ("B08302_E011", 540, 600, "uniform"),     # 9:00 - 9:59 AM
    ("B08302_E012", 600, 660, "uniform"),     # 10:00 - 10:59 AM
    ("B08302_E013", 660, 720, "uniform"),     # 11:00 - 11:59 AM
    ("B08302_E014", 720, 960, "uniform"),     # 12:00 - 3:59 PM
    ("B08302_E015", 960, 1440, "ramp_down"),  # 4:00 - 11:59 PM
)

# ACS B08303 travel time bins: (column_name, min_minutes, max_minutes_inclusive)
B08303_BINS: tuple[tuple[str, int, int], ...] = (
    ("B08303_E002", 1, 4),      # Less than 5 min
    ("B08303_E003", 5, 9),      # 5 to 9 min
    ("B08303_E004", 10, 14),    # 10 to 14 min
    ("B08303_E005", 15, 19),    # 15 to 19 min
    ("B08303_E006", 20, 24),    # 20 to 24 min
    ("B08303_E007", 25, 29),    # 25 to 29 min
    ("B08303_E008", 30, 34),    # 30 to 34 min
    ("B08303_E009", 35, 39),    # 35 to 39 min
    ("B08303_E010", 40, 44),    # 40 to 44 min
    ("B08303_E011", 45, 59),    # 45 to 59 min
    ("B08303_E012", 60, 89),    # 60 to 89 min
    ("B08303_E013", 90, 115),   # 90 or more min (capped at 115 min for physical commuters)
)


def build_atus_shift_pmf() -> np.ndarray:
    """Build 1-minute resolution BLS ATUS weekday workplace-presence duration PMF (length 1440).

    Calibrated to BLS American Time Use Survey weekday work-duration statistics:
    - Full-time component (~79%): mean 8.6 hours (516 min, including midday break/lunch on site), std 70 min
    - Part-time component (~21%): mean 4.5 hours (270 min), std 80 min
    - Truncated to [60, 840] minutes (1h to 14h); overall mean ~7.75 hours (~465 min).
    """
    mins = np.arange(MINUTES_PER_DAY, dtype=np.float64)
    ft = np.exp(-0.5 * ((mins - 516.0) / 70.0) ** 2)
    pt = np.exp(-0.5 * ((mins - 270.0) / 80.0) ** 2)
    ft /= ft.sum()
    pt /= pt.sum()
    pmf = 0.79 * ft + 0.21 * pt
    pmf[(mins < 60) | (mins > 840)] = 0.0
    pmf /= pmf.sum()
    return pmf


def _build_departure_basis() -> np.ndarray:
    """Precompute (14, 1440) basis mapping B08302 bin counts to 1-minute departure probabilities."""
    basis = np.zeros((len(B08302_BINS), MINUTES_PER_DAY), dtype=np.float64)
    for idx, (_, start, end, shape) in enumerate(B08302_BINS):
        length = end - start
        if shape == "uniform":
            w = np.ones(length, dtype=np.float64)
        elif shape == "ramp_up":
            # Exponentially concentrated toward 4:00-4:59 AM while retaining small overnight shift tail
            x = np.linspace(0.0, 1.0, length)
            w = 0.05 + np.exp(4.5 * (x - 1.0))
        elif shape == "ramp_down":
            # Concentrated toward 4:00-7:00 PM with tapering late-evening tail
            x = np.linspace(0.0, 1.0, length)
            w = 0.08 + np.exp(-3.5 * x)
        else:
            raise ValueError(f"Unknown shape: {shape}")
        basis[idx, start:end] = w / w.sum()
    return basis


def _build_travel_time_basis() -> np.ndarray:
    """Precompute (12, 1440) basis mapping B08303 bin counts to 1-minute travel time PMFs."""
    basis = np.zeros((len(B08303_BINS), MINUTES_PER_DAY), dtype=np.float64)
    for idx, (_, lo, hi) in enumerate(B08303_BINS):
        length = hi - lo + 1
        if idx == len(B08303_BINS) - 1:
            # 90+ min decays smoothly from 90 to 115 min
            x = np.linspace(0.0, 1.0, length)
            w = np.exp(-2.2 * x)
            basis[idx, lo : hi + 1] = w / w.sum()
        else:
            basis[idx, lo : hi + 1] = 1.0 / length
    return basis


def compute_state_profiles_from_acs(acs_df: pd.DataFrame, key_col: str) -> pd.DataFrame:
    """Vectorized FFT circular convolution yielding 144 ten-minute state probabilities per geography.

    Returns DataFrame with columns:
      [key_col, time_bin, minute_of_day, p_home, p_transit_to_work, p_work, p_transit_to_home, p_transit_total]
    """
    dep_cols = [c for c, _, _, _ in B08302_BINS]
    tt_cols = [c for c, _, _ in B08303_BINS]

    dep_counts = acs_df[dep_cols].to_numpy(dtype=np.float64)
    tt_counts = acs_df[tt_cols].to_numpy(dtype=np.float64)

    dep_totals = dep_counts.sum(axis=1, keepdims=True)
    tt_totals = tt_counts.sum(axis=1, keepdims=True)

    # Metro-wide average fallback for any zero-count tract
    metro_dep_share = dep_counts.sum(axis=0, keepdims=True) / max(dep_counts.sum(), 1.0)
    metro_tt_share = tt_counts.sum(axis=0, keepdims=True) / max(tt_counts.sum(), 1.0)

    dep_shares = np.where(dep_totals > 0, dep_counts / np.where(dep_totals > 0, dep_totals, 1.0), metro_dep_share)
    tt_shares = np.where(tt_totals > 0, tt_counts / np.where(tt_totals > 0, tt_totals, 1.0), metro_tt_share)

    dep_basis = _build_departure_basis()       # (14, 1440)
    tt_basis = _build_travel_time_basis()      # (12, 1440)
    shift_pmf = build_atus_shift_pmf()         # (1440,)

    # 1-minute PMFs for every row: shape (N, 1440)
    p_dep = dep_shares @ dep_basis
    p_tau = tt_shares @ tt_basis

    # Survival functions S(k) = P(X > k) = 1 - CDF(k)
    # Note: for k = 0, P(tau > 0) = 1.0 since tau >= 1.
    surv_tau = 1.0 - np.cumsum(p_tau, axis=1)
    surv_tau = np.clip(surv_tau, 0.0, 1.0)

    surv_shift = 1.0 - np.cumsum(shift_pmf)
    surv_shift = np.clip(surv_shift, 0.0, 1.0)

    # Circular convolutions via rfft along minute axis (axis=1)
    f_dep = np.fft.rfft(p_dep, axis=1)
    f_tau = np.fft.rfft(p_tau, axis=1)
    f_surv_tau = np.fft.rfft(surv_tau, axis=1)
    f_shift = np.fft.rfft(shift_pmf)[None, :]
    f_surv_shift = np.fft.rfft(surv_shift)[None, :]

    # 1. P(transit_to_work, t) = (p_dep * surv_tau)(t)
    p_t_work_1m = np.fft.irfft(f_dep * f_surv_tau, n=MINUTES_PER_DAY, axis=1)
    # 2. Arrival at work PMF = p_dep * p_tau; P(at_work, t) = (p_arr_work * surv_shift)(t)
    f_arr_work = f_dep * f_tau
    p_work_1m = np.fft.irfft(f_arr_work * f_surv_shift, n=MINUTES_PER_DAY, axis=1)
    # 3. Departure from work PMF = p_arr_work * p_shift; P(transit_to_home, t) = (p_dep_work * surv_tau)(t)
    f_dep_work = f_arr_work * f_shift
    p_t_home_1m = np.fft.irfft(f_dep_work * f_surv_tau, n=MINUTES_PER_DAY, axis=1)

    # Clean floating-point jitter
    p_t_work_1m = np.clip(p_t_work_1m, 0.0, 1.0)
    p_work_1m = np.clip(p_work_1m, 0.0, 1.0)
    p_t_home_1m = np.clip(p_t_home_1m, 0.0, 1.0)
    p_home_1m = np.clip(1.0 - (p_t_work_1m + p_work_1m + p_t_home_1m), 0.0, 1.0)

    # Renormalize strictly to 1.0 per minute
    total_1m = p_home_1m + p_t_work_1m + p_work_1m + p_t_home_1m
    p_home_1m /= total_1m
    p_t_work_1m /= total_1m
    p_work_1m /= total_1m
    p_t_home_1m /= total_1m

    # Average into 144 ten-minute bins
    n_geo = len(acs_df)
    p_home_10m = p_home_1m.reshape(n_geo, N_TIME_BINS, BIN_MINUTES).mean(axis=2)
    p_t_work_10m = p_t_work_1m.reshape(n_geo, N_TIME_BINS, BIN_MINUTES).mean(axis=2)
    p_work_10m = p_work_1m.reshape(n_geo, N_TIME_BINS, BIN_MINUTES).mean(axis=2)
    p_t_home_10m = p_t_home_1m.reshape(n_geo, N_TIME_BINS, BIN_MINUTES).mean(axis=2)
    p_t_total_10m = p_t_work_10m + p_t_home_10m

    keys = np.repeat(acs_df[key_col].to_numpy(), N_TIME_BINS)
    time_bins = np.tile(np.arange(N_TIME_BINS, dtype=np.int16), n_geo)

    return pd.DataFrame(
        {
            key_col: keys,
            "time_bin": time_bins,
            "minute_of_day": (time_bins * BIN_MINUTES).astype(np.int16),
            "p_home": p_home_10m.ravel().astype(np.float32),
            "p_transit_to_work": p_t_work_10m.ravel().astype(np.float32),
            "p_work": p_work_10m.ravel().astype(np.float32),
            "p_transit_to_home": p_t_home_10m.ravel().astype(np.float32),
            "p_transit_total": p_t_total_10m.ravel().astype(np.float32),
        }
    )


def run_workday_model(year: int, force: bool = False) -> dict[str, Path]:
    """Build 24h 10-minute commuter state tables (tract profiles, metro summary, H3 r7, 29 Traffic Regions)."""
    DATA_PROCESSED.mkdir(parents=True, exist_ok=True)
    od_clean_path = DATA_PROCESSED / f"od_clean_{year}.parquet"
    acs_tract_path = DATA_INTERIM / "acs" / f"acs_commute_tract_{year}.parquet"
    acs_county_path = DATA_INTERIM / "acs" / f"acs_commute_county_{year}.parquet"
    regions_path = DATA_INTERIM / "chicago_traffic" / "traffic_regions.parquet"

    for p in (od_clean_path, acs_tract_path, acs_county_path, regions_path):
        if not p.exists():
            raise FileNotFoundError(f"Missing prerequisite file: {p}")

    out_paths = {
        "tract_profiles": DATA_PROCESSED / f"tract_workday_profiles_{year}.parquet",
        "metro_summary": DATA_PROCESSED / f"metro_diurnal_summary_{year}.parquet",
        "h3_r7": DATA_PROCESSED / f"h3_r7_workday_{year}.parquet",
        "regions": DATA_PROCESSED / f"region_workday_{year}.parquet",
    }
    if all(p.exists() for p in out_paths.values()) and not force:
        logger.info("Using existing workday model outputs for %d", year)
        return out_paths

    logger.info("Computing 1-minute FFT workday state profiles for %d...", year)
    acs_tract_df = pd.read_parquet(acs_tract_path)
    acs_county_df = pd.read_parquet(acs_county_path)

    # Filter to tracts with positive physical commuters so zero-pop tracts cleanly fall back to county
    acs_tract_valid = acs_tract_df[acs_tract_df["B08302_E001"] > 0].copy()
    tract_prof_df = compute_state_profiles_from_acs(acs_tract_valid, key_col="tract_fips")
    county_prof_df = compute_state_profiles_from_acs(acs_county_df, key_col="county_fips")

    # Metro-wide fallback profile (single row summed over all counties)
    est_cols = [c for c in acs_county_df.columns if c.startswith(("B08302_", "B08303_"))]
    metro_row = pd.DataFrame([{"metro_id": "ALL", **{c: acs_county_df[c].sum() for c in est_cols}}])
    metro_prof_df = compute_state_profiles_from_acs(metro_row, key_col="metro_id")

    con = duckdb.connect()
    try:
        con.register("tract_prof", tract_prof_df)
        con.register("county_prof", county_prof_df)
        con.register("metro_prof", metro_prof_df)

        con.execute(
            f"COPY tract_prof TO '{out_paths['tract_profiles']}' (FORMAT PARQUET, COMPRESSION ZSTD)"
        )

        # Build resolved home-tract -> 144-bin profile table ONLY for tracts appearing in od_clean
        con.execute(
            f"""
            CREATE TEMP TABLE od_home_tracts AS
            SELECT DISTINCT h_tract_fips, h_county_fips
            FROM read_parquet('{od_clean_path}');

            CREATE TEMP TABLE resolved_tract_prof AS
            SELECT
                ht.h_tract_fips,
                m.time_bin,
                m.minute_of_day,
                COALESCE(tp.p_home, cp.p_home, m.p_home) AS p_home,
                COALESCE(tp.p_transit_to_work, cp.p_transit_to_work, m.p_transit_to_work) AS p_transit_to_work,
                COALESCE(tp.p_work, cp.p_work, m.p_work) AS p_work,
                COALESCE(tp.p_transit_to_home, cp.p_transit_to_home, m.p_transit_to_home) AS p_transit_to_home,
                COALESCE(tp.p_transit_total, cp.p_transit_total, m.p_transit_total) AS p_transit_total
            FROM od_home_tracts ht
            CROSS JOIN metro_prof m
            LEFT JOIN tract_prof tp
              ON ht.h_tract_fips = tp.tract_fips AND m.time_bin = tp.time_bin
            LEFT JOIN county_prof cp
              ON ht.h_county_fips = cp.county_fips AND m.time_bin = cp.time_bin;
            """
        )

        # 1. Metro-wide diurnal summary (with demographic slices SE01-03, SA01-03, SI01-03)
        con.execute(
            f"""
            COPY (
                WITH home_tract_totals AS (
                    SELECT
                        h_tract_fips,
                        SUM(S000) AS S000,
                        SUM(S000_physical) AS S000_physical,
                        SUM(S000_wfh) AS S000_wfh,
                        SUM(SE01_physical) AS SE01_physical,
                        SUM(SE02_physical) AS SE02_physical,
                        SUM(SE03_physical) AS SE03_physical,
                        SUM(SA01_physical) AS SA01_physical,
                        SUM(SA02_physical) AS SA02_physical,
                        SUM(SA03_physical) AS SA03_physical,
                        SUM(SI01_physical) AS SI01_physical,
                        SUM(SI02_physical) AS SI02_physical,
                        SUM(SI03_physical) AS SI03_physical
                    FROM read_parquet('{od_clean_path}')
                    GROUP BY h_tract_fips
                )
                SELECT
                    {year}::SMALLINT AS year,
                    p.time_bin,
                    p.minute_of_day,
                    SUM(t.S000) AS total_jobs,
                    SUM(t.S000_physical) AS total_physical_commuters,
                    SUM(t.S000_wfh) AS wfh_at_home,
                    SUM(t.S000_physical * p.p_home) AS physical_at_home,
                    SUM(t.S000_physical * p.p_home + t.S000_wfh) AS all_workers_at_home,
                    SUM(t.S000_physical * p.p_transit_to_work) AS in_transit_to_work,
                    SUM(t.S000_physical * p.p_transit_to_home) AS in_transit_to_home,
                    SUM(t.S000_physical * p.p_transit_total) AS in_transit_total,
                    SUM(t.S000_physical * p.p_work) AS at_work,
                    -- Earnings slices in transit & at work
                    SUM(t.SE01_physical * p.p_transit_total) AS se01_in_transit,
                    SUM(t.SE02_physical * p.p_transit_total) AS se02_in_transit,
                    SUM(t.SE03_physical * p.p_transit_total) AS se03_in_transit,
                    SUM(t.SE01_physical * p.p_work) AS se01_at_work,
                    SUM(t.SE02_physical * p.p_work) AS se02_at_work,
                    SUM(t.SE03_physical * p.p_work) AS se03_at_work,
                    -- Age slices at work
                    SUM(t.SA01_physical * p.p_work) AS sa01_at_work,
                    SUM(t.SA02_physical * p.p_work) AS sa02_at_work,
                    SUM(t.SA03_physical * p.p_work) AS sa03_at_work,
                    -- Industry slices at work
                    SUM(t.SI01_physical * p.p_work) AS si01_at_work,
                    SUM(t.SI02_physical * p.p_work) AS si02_at_work,
                    SUM(t.SI03_physical * p.p_work) AS si03_at_work
                FROM home_tract_totals t
                JOIN resolved_tract_prof p USING (h_tract_fips)
                GROUP BY p.time_bin, p.minute_of_day
                ORDER BY p.time_bin
            ) TO '{out_paths['metro_summary']}' (FORMAT PARQUET, COMPRESSION ZSTD);
            """
        )

        # 2. H3 Resolution-7 24-hour presence & commuter flux table
        # Pre-aggregate OD by (h_h3_r7, h_tract_fips) for home presence and (w_h3_r7, h_tract_fips) for work presence!
        con.execute(
            f"""
            CREATE TEMP TABLE h3_home_base AS
            SELECT
                h_h3_r7 AS h3_cell,
                h_tract_fips,
                SUM(S000_physical) AS phys_jobs,
                SUM(S000_wfh) AS wfh_jobs,
                SUM(SE03_physical) AS se03_phys
            FROM read_parquet('{od_clean_path}')
            GROUP BY h_h3_r7, h_tract_fips;

            CREATE TEMP TABLE h3_work_base AS
            SELECT
                w_h3_r7 AS h3_cell,
                h_tract_fips,
                SUM(S000_physical) AS phys_jobs,
                SUM(SE03_physical) AS se03_phys
            FROM read_parquet('{od_clean_path}')
            GROUP BY w_h3_r7, h_tract_fips;
            """
        )

        # Compute H3 cell centroids once in Python
        h3_cells = con.execute(
            """
            SELECT DISTINCT h3_cell FROM h3_home_base
            UNION
            SELECT DISTINCT h3_cell FROM h3_work_base
            """
        ).df()
        coords = [h3.cell_to_latlng(c) for c in h3_cells["h3_cell"]]
        h3_cells["cell_lat"] = [c[0] for c in coords]
        h3_cells["cell_lon"] = [c[1] for c in coords]
        con.register("h3_centroids", h3_cells)

        con.execute(
            f"""
            COPY (
                WITH home_ts AS (
                    SELECT
                        b.h3_cell,
                        p.time_bin,
                        p.minute_of_day,
                        SUM(b.phys_jobs * p.p_home) AS home_physical,
                        SUM(b.wfh_jobs) AS home_wfh,
                        SUM(b.phys_jobs * p.p_transit_to_work) AS origin_transit_to_work,
                        SUM(b.phys_jobs * p.p_transit_to_home) AS origin_transit_to_home,
                        SUM(b.phys_jobs) AS resident_physical_commuters
                    FROM h3_home_base b
                    JOIN resolved_tract_prof p USING (h_tract_fips)
                    GROUP BY b.h3_cell, p.time_bin, p.minute_of_day
                ),
                work_ts AS (
                    SELECT
                        b.h3_cell,
                        p.time_bin,
                        p.minute_of_day,
                        SUM(b.phys_jobs * p.p_work) AS at_work,
                        SUM(b.phys_jobs * p.p_transit_to_work) AS dest_transit_to_work,
                        SUM(b.phys_jobs * p.p_transit_to_home) AS dest_transit_to_home,
                        SUM(b.phys_jobs) AS workplace_physical_commuters,
                        SUM(b.se03_phys * p.p_work) AS se03_at_work
                    FROM h3_work_base b
                    JOIN resolved_tract_prof p USING (h_tract_fips)
                    GROUP BY b.h3_cell, p.time_bin, p.minute_of_day
                )
                SELECT
                    {year}::SMALLINT AS year,
                    COALESCE(h.h3_cell, w.h3_cell) AS h3_cell,
                    c.cell_lat,
                    c.cell_lon,
                    COALESCE(h.time_bin, w.time_bin) AS time_bin,
                    COALESCE(h.minute_of_day, w.minute_of_day) AS minute_of_day,
                    COALESCE(h.home_physical, 0.0) AS home_physical,
                    COALESCE(h.home_wfh, 0.0) AS home_wfh,
                    COALESCE(w.at_work, 0.0) AS at_work,
                    COALESCE(h.home_physical, 0.0) + COALESCE(h.home_wfh, 0.0) + COALESCE(w.at_work, 0.0) AS total_present,
                    (COALESCE(h.home_physical, 0.0) + COALESCE(w.at_work, 0.0)) - COALESCE(h.resident_physical_commuters, 0.0) AS net_commuter_delta,
                    COALESCE(h.origin_transit_to_work, 0.0) + COALESCE(w.dest_transit_to_work, 0.0) AS morning_wave_flux,
                    COALESCE(h.origin_transit_to_home, 0.0) + COALESCE(w.dest_transit_to_home, 0.0) AS evening_wave_flux,
                    COALESCE(w.se03_at_work, 0.0) AS se03_at_work
                FROM home_ts h
                FULL OUTER JOIN work_ts w
                  ON h.h3_cell = w.h3_cell AND h.time_bin = w.time_bin
                JOIN h3_centroids c
                  ON COALESCE(h.h3_cell, w.h3_cell) = c.h3_cell
                ORDER BY h3_cell, time_bin
            ) TO '{out_paths['h3_r7']}' (FORMAT PARQUET, COMPRESSION ZSTD);
            """
        )

        # 3. 29 Chicago Traffic Regions 24-hour presence & directional commuter flux table
        # Captures home-based departing/returning commuters, work-based arriving/departing commuters,
        # intra-region commuters, and car-vs-transit weighted demand for direct traffic speed correlation!
        con.execute(
            f"""
            COPY (
                WITH reg_home AS (
                    SELECT
                        h_region_id AS region_id,
                        h_tract_fips,
                        SUM(S000_physical) AS phys,
                        SUM(S000_wfh) AS wfh,
                        SUM(S000_physical * car_share_of_physical) AS phys_car,
                        SUM(S000_physical * transit_share_of_physical) AS phys_transit,
                        SUM(CASE WHEN w_region_id = h_region_id THEN S000_physical ELSE 0 END) AS intra_phys
                    FROM read_parquet('{od_clean_path}')
                    WHERE h_region_id IS NOT NULL
                    GROUP BY h_region_id, h_tract_fips
                ),
                reg_work AS (
                    SELECT
                        w_region_id AS region_id,
                        h_tract_fips,
                        SUM(S000_physical) AS phys,
                        SUM(S000_physical * car_share_of_physical) AS phys_car,
                        SUM(S000_physical * transit_share_of_physical) AS phys_transit,
                        SUM(SE01_physical) AS se01_phys,
                        SUM(SE02_physical) AS se02_phys,
                        SUM(SE03_physical) AS se03_phys
                    FROM read_parquet('{od_clean_path}')
                    WHERE w_region_id IS NOT NULL
                    GROUP BY w_region_id, h_tract_fips
                ),
                home_ts AS (
                    SELECT
                        b.region_id,
                        p.time_bin,
                        p.minute_of_day,
                        SUM(b.phys * p.p_home) AS home_physical,
                        SUM(b.wfh) AS home_wfh,
                        SUM(b.phys * p.p_transit_to_work) AS home_departing_am,
                        SUM(b.phys * p.p_transit_to_home) AS home_returning_pm,
                        SUM(b.phys_car * p.p_transit_total) AS home_car_in_transit,
                        SUM(b.phys_transit * p.p_transit_total) AS home_transit_in_transit,
                        SUM(b.intra_phys * p.p_transit_total) AS intra_in_transit
                    FROM reg_home b
                    JOIN resolved_tract_prof p USING (h_tract_fips)
                    GROUP BY b.region_id, p.time_bin, p.minute_of_day
                ),
                work_ts AS (
                    SELECT
                        b.region_id,
                        p.time_bin,
                        p.minute_of_day,
                        SUM(b.phys * p.p_work) AS at_work,
                        SUM(b.phys * p.p_transit_to_work) AS work_arriving_am,
                        SUM(b.phys * p.p_transit_to_home) AS work_departing_pm,
                        SUM(b.phys_car * p.p_transit_total) AS work_car_in_transit,
                        SUM(b.phys_transit * p.p_transit_total) AS work_transit_in_transit,
                        SUM(b.se01_phys * p.p_work) AS se01_at_work,
                        SUM(b.se02_phys * p.p_work) AS se02_at_work,
                        SUM(b.se03_phys * p.p_work) AS se03_at_work
                    FROM reg_work b
                    JOIN resolved_tract_prof p USING (h_tract_fips)
                    GROUP BY b.region_id, p.time_bin, p.minute_of_day
                )
                SELECT
                    {year}::SMALLINT AS year,
                    r.region_id,
                    r.region,
                    r.area_km2,
                    COALESCE(h.time_bin, w.time_bin) AS time_bin,
                    COALESCE(h.minute_of_day, w.minute_of_day) AS minute_of_day,
                    COALESCE(h.home_physical, 0.0) AS home_physical,
                    COALESCE(h.home_wfh, 0.0) AS home_wfh,
                    COALESCE(w.at_work, 0.0) AS at_work,
                    COALESCE(h.home_physical, 0.0) + COALESCE(h.home_wfh, 0.0) + COALESCE(w.at_work, 0.0) AS total_present,
                    COALESCE(h.home_departing_am, 0.0) AS home_departing_am,
                    COALESCE(h.home_returning_pm, 0.0) AS home_returning_pm,
                    COALESCE(w.work_arriving_am, 0.0) AS work_arriving_am,
                    COALESCE(w.work_departing_pm, 0.0) AS work_departing_pm,
                    -- Total active commuter trip-ends in motion touching this region (deduplicating intra-region double count)
                    (
                        COALESCE(h.home_departing_am, 0.0) + COALESCE(h.home_returning_pm, 0.0)
                        + COALESCE(w.work_arriving_am, 0.0) + COALESCE(w.work_departing_pm, 0.0)
                        - COALESCE(h.intra_in_transit, 0.0)
                    ) AS commuter_flux_total,
                    (
                        COALESCE(h.home_car_in_transit, 0.0) + COALESCE(w.work_car_in_transit, 0.0)
                    ) AS car_commuter_flux,
                    (
                        COALESCE(h.home_transit_in_transit, 0.0) + COALESCE(w.work_transit_in_transit, 0.0)
                    ) AS transit_commuter_flux,
                    (
                        COALESCE(h.home_departing_am, 0.0) + COALESCE(h.home_returning_pm, 0.0)
                        + COALESCE(w.work_arriving_am, 0.0) + COALESCE(w.work_departing_pm, 0.0)
                        - COALESCE(h.intra_in_transit, 0.0)
                    ) / NULLIF(r.area_km2, 0.0) AS commuter_flux_per_km2,
                    (
                        COALESCE(h.home_car_in_transit, 0.0) + COALESCE(w.work_car_in_transit, 0.0)
                    ) / NULLIF(r.area_km2, 0.0) AS car_flux_per_km2,
                    COALESCE(w.se01_at_work, 0.0) AS se01_at_work,
                    COALESCE(w.se02_at_work, 0.0) AS se02_at_work,
                    COALESCE(w.se03_at_work, 0.0) AS se03_at_work
                FROM read_parquet('{regions_path}') r
                LEFT JOIN home_ts h ON r.region_id = h.region_id
                LEFT JOIN work_ts w ON r.region_id = w.region_id AND h.time_bin = w.time_bin
                ORDER BY r.region_id, time_bin
            ) TO '{out_paths['regions']}' (FORMAT PARQUET, COMPRESSION ZSTD);
            """
        )

        # Log validation stats for aggregate curves
        peak_stats = con.execute(
            f"""
            SELECT
                MAX(total_jobs) AS total_jobs,
                MAX(total_physical_commuters) AS physical_commuters,
                MAX(at_work) AS peak_at_work,
                ARG_MAX(minute_of_day, at_work) AS peak_work_min,
                MAX(in_transit_to_work) AS peak_am_transit,
                ARG_MAX(minute_of_day, in_transit_to_work) AS peak_am_min,
                MAX(in_transit_to_home) AS peak_pm_transit,
                ARG_MAX(minute_of_day, in_transit_to_home) AS peak_pm_min
            FROM read_parquet('{out_paths['metro_summary']}')
            """
        ).fetchone()
        logger.info(
            "Workday model %d complete | total_jobs=%.0f, physical=%.0f | peak_work=%.0f @ %02d:%02d | "
            "peak_AM_transit=%.0f @ %02d:%02d | peak_PM_transit=%.0f @ %02d:%02d",
            year,
            peak_stats[0],
            peak_stats[1],
            peak_stats[2],
            int(peak_stats[3]) // 60,
            int(peak_stats[3]) % 60,
            peak_stats[4],
            int(peak_stats[5]) // 60,
            int(peak_stats[5]) % 60,
            peak_stats[6],
            int(peak_stats[7]) // 60,
            int(peak_stats[7]) % 60,
        )
    finally:
        con.close()

    return out_paths


def run_workday_pipeline(years: tuple[int, ...] = DEFAULT_YEARS, force: bool = False) -> dict[int, dict[str, Path]]:
    """Run the 24-hour workday simulation for all requested years."""
    return {yr: run_workday_model(year=yr, force=force) for yr in years}


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    run_workday_pipeline()
