"""Segment-level directional arterial corridor analysis (T-013).

Aligns LODES 8 physical commuter OD pairs to Chicago's top arterial corridors using
planar corridor-strip slab clipping + directional cosine alignment, convolves them with
exact 10-minute home-tract workday profiles (ACS + ATUS), and correlates directional
commuter demand against Chicago Traffic Tracker segment & corridor arterial speed drops
for both 2019 and 2024.
"""

from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass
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
    TOP_ARTERIAL_CORRIDORS,
    TRAFFIC_YEAR_META,
    demand_year_for_traffic_year,
)

logger = logging.getLogger(__name__)

# Local planar projection center for Chicago (error < 0.1% across city footprint)
ORIGIN_LAT = 41.85
ORIGIN_LON = -87.75
KM_PER_DEG_LAT = 111.132
KM_PER_DEG_LON = 111.320 * math.cos(math.radians(ORIGIN_LAT))

# Canonical positive direction preference for opposite pairs
OPPOSITE_PAIRS: tuple[tuple[str, str], ...] = (
    ("NB", "SB"),
    ("EB", "WB"),
    ("NW", "SE"),
    ("NE", "SW"),
)

# Directional alignment & strip buffer parameters
MIN_TRIP_KM = 1.5
MIN_OVERLAP_KM = 1.0
COS_ALIGNMENT_THRESHOLD = math.cos(math.radians(35.0))  # ~0.8192
DEFAULT_HALF_WIDTH_KM = 2.0
CORRIDOR_HALF_WIDTH_OVERRIDES: dict[str, float] = {
    "Lake Shore Dr": 2.6,  # gently curves along the Lake Michigan shoreline
}


@dataclass(frozen=True)
class CorridorAxis:
    """Principal geometric axis and extent of a bidirectional arterial corridor in local km."""

    street: str
    pos_dir: str
    neg_dir: str
    cx: float
    cy: float
    ux: float
    uy: float
    s_min: float
    s_max: float
    length_km: float
    half_width_km: float
    n_segments: int


def latlon_to_xy_km(lat: np.ndarray, lon: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Convert WGS84 lat/lon arrays to local metric (x_east_km, y_north_km)."""
    x = (lon - ORIGIN_LON) * KM_PER_DEG_LON
    y = (lat - ORIGIN_LAT) * KM_PER_DEG_LAT
    return x, y


def build_corridor_axes(
    segments_df: pd.DataFrame,
    corridors: tuple[str, ...] = TOP_ARTERIAL_CORRIDORS,
) -> tuple[list[CorridorAxis], pd.DataFrame]:
    """Fit oriented principal axes for each top corridor and project each segment onto its axis."""
    top_segs = segments_df[segments_df["street"].isin(corridors)].copy()
    sx, sy = latlon_to_xy_km(top_segs["start_lat"].to_numpy(), top_segs["start_lon"].to_numpy())
    ex, ey = latlon_to_xy_km(top_segs["end_lat"].to_numpy(), top_segs["end_lon"].to_numpy())
    mx, my = latlon_to_xy_km(top_segs["mid_lat"].to_numpy(), top_segs["mid_lon"].to_numpy())
    top_segs["sx_km"], top_segs["sy_km"] = sx, sy
    top_segs["ex_km"], top_segs["ey_km"] = ex, ey
    top_segs["mx_km"], top_segs["my_km"] = mx, my

    axes: list[CorridorAxis] = []
    seg_proj_frames: list[pd.DataFrame] = []

    for street in corridors:
        grp = top_segs[top_segs["street"] == street].copy()
        if grp.empty:
            continue

        dirs_present = set(grp["direction"].unique())
        pos_dir, neg_dir = "", ""
        for p_d, n_d in OPPOSITE_PAIRS:
            if p_d in dirs_present and n_d in dirs_present:
                pos_dir, neg_dir = p_d, n_d
                break
        if not pos_dir:
            # Fallback to the two most common directions
            top_two = grp["direction"].value_counts().index.tolist()[:2]
            if len(top_two) < 2:
                continue
            pos_dir, neg_dir = top_two[0], top_two[1]

        grp = grp[grp["direction"].isin((pos_dir, neg_dir))].copy()
        pts = np.column_stack([grp["mx_km"].to_numpy(), grp["my_km"].to_numpy()])
        centroid = pts.mean(axis=0)
        centered = pts - centroid
        _, _, vt = np.linalg.svd(centered, full_matrices=False)
        u = vt[0]
        u = u / np.linalg.norm(u)

        # Orient u strictly to match actual start->end travel vector of pos_dir segments
        pos_segs = grp[grp["direction"] == pos_dir]
        mean_vec = np.array(
            [
                float((pos_segs["ex_km"] - pos_segs["sx_km"]).mean()),
                float((pos_segs["ey_km"] - pos_segs["sy_km"]).mean()),
            ]
        )
        if float(np.dot(u, mean_vec)) < 0:
            u = -u

        cx, cy = float(centroid[0]), float(centroid[1])
        ux, uy = float(u[0]), float(u[1])

        s_start = (grp["sx_km"].to_numpy() - cx) * ux + (grp["sy_km"].to_numpy() - cy) * uy
        s_end = (grp["ex_km"].to_numpy() - cx) * ux + (grp["ey_km"].to_numpy() - cy) * uy
        s_mid = (grp["mx_km"].to_numpy() - cx) * ux + (grp["my_km"].to_numpy() - cy) * uy

        s_min = float(min(s_start.min(), s_end.min()))
        s_max = float(max(s_start.max(), s_end.max()))
        length_km = max(s_max - s_min, 0.5)
        half_w = CORRIDOR_HALF_WIDTH_OVERRIDES.get(street, DEFAULT_HALF_WIDTH_KM)

        axes.append(
            CorridorAxis(
                street=street,
                pos_dir=pos_dir,
                neg_dir=neg_dir,
                cx=cx,
                cy=cy,
                ux=ux,
                uy=uy,
                s_min=s_min,
                s_max=s_max,
                length_km=length_km,
                half_width_km=half_w,
                n_segments=len(grp),
            )
        )

        grp["seg_s_mid_km"] = s_mid
        grp["seg_s_lo_km"] = np.minimum(s_start, s_end)
        grp["seg_s_hi_km"] = np.maximum(s_start, s_end)
        grp["pos_dir"] = pos_dir
        grp["neg_dir"] = neg_dir
        seg_proj_frames.append(grp)

    seg_proj_df = pd.concat(seg_proj_frames, ignore_index=True) if seg_proj_frames else pd.DataFrame()
    return axes, seg_proj_df


def clip_od_to_corridor(
    hx: np.ndarray,
    hy: np.ndarray,
    wx: np.ndarray,
    wy: np.ndarray,
    axis: CorridorAxis,
    min_trip_km: float = MIN_TRIP_KM,
    min_overlap_km: float = MIN_OVERLAP_KM,
    cos_threshold: float = COS_ALIGNMENT_THRESHOLD,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Vectorized exact slab clipping of straight-line OD trips against an oriented corridor strip.

    Returns (mask, is_am_pos, ov_s_lo, ov_s_hi, overlap_km) for trips aligned with and passing
    through the corridor strip |d_perp| <= half_width_km with longitudinal overlap >= min_overlap_km.
    """
    # Project endpoints to corridor frame (s along axis, d perpendicular)
    dhx = hx - axis.cx
    dhy = hy - axis.cy
    dwx = wx - axis.cx
    dwy = wy - axis.cy

    sh = dhx * axis.ux + dhy * axis.uy
    dh = -dhx * axis.uy + dhy * axis.ux
    sw = dwx * axis.ux + dwy * axis.uy
    dw = -dwx * axis.uy + dwy * axis.ux

    ds = sw - sh
    dd = dw - dh
    trip_len = np.hypot(ds, dd)

    # 1. Length and directional cosine alignment filter
    aligned = (trip_len >= min_trip_km) & (np.abs(ds) >= cos_threshold * trip_len)

    # 2. Exact parametric slab intersection for |dh + t * dd| <= W, t in [0, 1]
    w_buf = axis.half_width_km
    eps = 1e-9
    t_lo = np.zeros_like(dh)
    t_hi = np.ones_like(dh)

    parallel = np.abs(dd) < eps
    # If parallel to axis, either always inside strip or always outside
    in_parallel = np.abs(dh) <= w_buf

    safe_dd = np.where(parallel, 1.0, dd)
    t1 = (-w_buf - dh) / safe_dd
    t2 = (w_buf - dh) / safe_dd
    slab_lo = np.minimum(t1, t2)
    slab_hi = np.maximum(t1, t2)

    t_lo = np.where(parallel, np.where(in_parallel, 0.0, 2.0), np.maximum(t_lo, slab_lo))
    t_hi = np.where(parallel, np.where(in_parallel, 1.0, -1.0), np.minimum(t_hi, slab_hi))

    # Longitudinal interval while inside lateral strip
    s_at_lo = sh + t_lo * ds
    s_at_hi = sh + t_hi * ds
    strip_s_lo = np.minimum(s_at_lo, s_at_hi)
    strip_s_hi = np.maximum(s_at_lo, s_at_hi)

    # Overlap with corridor's monitored longitudinal span [s_min, s_max]
    ov_s_lo = np.maximum(strip_s_lo, axis.s_min)
    ov_s_hi = np.minimum(strip_s_hi, axis.s_max)
    overlap_km = np.maximum(0.0, ov_s_hi - ov_s_lo)

    mask = aligned & (t_hi >= t_lo) & (overlap_km >= min_overlap_km)
    is_am_pos = ds > 0.0
    return mask, is_am_pos, ov_s_lo, ov_s_hi, overlap_km


def _safe_corr(x: np.ndarray, y: np.ndarray) -> tuple[float, float, float, float]:
    mask = np.isfinite(x) & np.isfinite(y)
    x, y = x[mask], y[mask]
    if len(x) < 5 or np.std(x) == 0 or np.std(y) == 0:
        return (float("nan"), float("nan"), float("nan"), float("nan"))
    pr, pp = stats.pearsonr(x, y)
    sr, sp = stats.spearmanr(x, y)
    return (float(pr), float(pp), float(sr), float(sp))


def run_corridor_analysis_year(year: int, force: bool = False) -> dict[str, Path]:
    """Compute directional corridor commuter flux and correlate against Chicago Traffic Tracker speeds."""
    DATA_PROCESSED.mkdir(parents=True, exist_ok=True)
    demand_year = demand_year_for_traffic_year(year)
    year_meta = TRAFFIC_YEAR_META.get(year, {})

    od_path = DATA_PROCESSED / f"od_clean_{demand_year}.parquet"
    tract_prof_path = DATA_PROCESSED / f"tract_workday_profiles_{demand_year}.parquet"
    acs_county_path = DATA_INTERIM / "acs" / f"acs_commute_county_{demand_year}.parquet"
    seg_meta_path = DATA_INTERIM / "chicago_traffic" / "traffic_segments.parquet"
    seg_diurnal_path = DATA_INTERIM / "chicago_traffic" / f"traffic_segment_diurnal_{year}.parquet"
    corr_diurnal_path = DATA_INTERIM / "chicago_traffic" / f"traffic_corridor_diurnal_{year}.parquet"

    for p in (od_path, tract_prof_path, acs_county_path, seg_meta_path, seg_diurnal_path, corr_diurnal_path):
        if not p.exists():
            raise FileNotFoundError(f"Missing prerequisite file: {p}")

    out_paths = {
        "corridor_joined": DATA_PROCESSED / f"corridor_commute_traffic_{year}.parquet",
        "corridor_summary": DATA_PROCESSED / f"corridor_correlation_summary_{year}.parquet",
        "corridor_asymmetry": DATA_PROCESSED / f"corridor_directional_asymmetry_{year}.parquet",
        "segment_summary": DATA_PROCESSED / f"segment_corridor_summary_{year}.parquet",
        "report": DATA_PROCESSED / f"corridor_analysis_report_{year}.json",
    }
    if all(p.exists() for p in out_paths.values()) and not force:
        logger.info("Using existing corridor analysis outputs for %d", year)
        return out_paths

    segments_df = pd.read_parquet(seg_meta_path)
    axes, seg_proj_df = build_corridor_axes(segments_df)
    logger.info("Running directional corridor analysis for %d across %d corridors (%d segments)...", year, len(axes), len(seg_proj_df))

    con = duckdb.connect()
    try:
        # Load physical OD trips whose bounding box overlaps Chicago's arterial corridor footprint
        # (retains suburban commuters passing through Chicago corridors!)
        od_df = con.execute(
            f"""
            SELECT
                h_tract_fips,
                h_county_fips,
                h_lat,
                h_lon,
                w_lat,
                w_lon,
                S000_physical AS phys,
                S000_physical * car_share_of_physical AS phys_car,
                S000_physical * transit_share_of_physical AS phys_transit
            FROM read_parquet('{od_path}')
            WHERE GREATEST(h_lon, w_lon) >= -87.96
              AND LEAST(h_lon, w_lon) <= -87.52
              AND GREATEST(h_lat, w_lat) >= 41.63
              AND LEAST(h_lat, w_lat) <= 42.04
              AND commute_km >= {MIN_TRIP_KM}
            """
        ).df()

        hx, hy = latlon_to_xy_km(od_df["h_lat"].to_numpy(), od_df["h_lon"].to_numpy())
        wx, wy = latlon_to_xy_km(od_df["w_lat"].to_numpy(), od_df["w_lon"].to_numpy())
        phys_arr = od_df["phys"].to_numpy(dtype=np.float64)
        car_arr = od_df["phys_car"].to_numpy(dtype=np.float64)
        transit_arr = od_df["phys_transit"].to_numpy(dtype=np.float64)
        tract_arr = od_df["h_tract_fips"].to_numpy()
        county_arr = od_df["h_county_fips"].to_numpy()

        # Precompute AM/PM rush-hour probabilities per tract (and metro fallback) for fast segment-level exposure
        tract_rush = con.execute(
            f"""
            SELECT
                tract_fips,
                AVG(CASE WHEN time_bin BETWEEN 42 AND 53 THEN p_transit_to_work END) AS am_p_to_work,
                AVG(CASE WHEN time_bin BETWEEN 42 AND 53 THEN p_transit_to_home END) AS am_p_to_home,
                AVG(CASE WHEN time_bin BETWEEN 96 AND 107 THEN p_transit_to_work END) AS pm_p_to_work,
                AVG(CASE WHEN time_bin BETWEEN 96 AND 107 THEN p_transit_to_home END) AS pm_p_to_home
            FROM read_parquet('{tract_prof_path}')
            GROUP BY tract_fips
            """
        ).df()
        rush_map = tract_rush.set_index("tract_fips")
        metro_am_w = float(tract_rush["am_p_to_work"].mean())
        metro_am_h = float(tract_rush["am_p_to_home"].mean())
        metro_pm_w = float(tract_rush["pm_p_to_work"].mean())
        metro_pm_h = float(tract_rush["pm_p_to_home"].mean())

        # Map each OD row to its tract's AM/PM rush probability (vectorized)
        am_pw = pd.Series(tract_arr).map(rush_map["am_p_to_work"]).fillna(metro_am_w).to_numpy(dtype=np.float64)
        am_ph = pd.Series(tract_arr).map(rush_map["am_p_to_home"]).fillna(metro_am_h).to_numpy(dtype=np.float64)
        pm_pw = pd.Series(tract_arr).map(rush_map["pm_p_to_work"]).fillna(metro_pm_w).to_numpy(dtype=np.float64)
        pm_ph = pd.Series(tract_arr).map(rush_map["pm_p_to_home"]).fillna(metro_pm_h).to_numpy(dtype=np.float64)

        corridor_tract_rows: list[pd.DataFrame] = []
        seg_demand_rows: list[dict[str, Any]] = []

        for axis in axes:
            mask, is_am_pos, ov_lo, ov_hi, ov_km = clip_od_to_corridor(hx, hy, wx, wy, axis)
            idx = np.flatnonzero(mask)
            if len(idx) == 0:
                continue

            sub_pos = is_am_pos[idx]
            sub_lo = ov_lo[idx]
            sub_hi = ov_hi[idx]
            # Length-weighted share of corridor traversed by each trip
            w_frac = np.clip(ov_km[idx] / axis.length_km, 0.0, 1.0)
            sub_phys = phys_arr[idx]
            sub_car = car_arr[idx]
            sub_tr = transit_arr[idx]

            # Aggregate by (h_tract_fips, h_county_fips, is_am_pos) for exact 144-bin corridor flux
            df_c = pd.DataFrame(
                {
                    "h_tract_fips": tract_arr[idx],
                    "h_county_fips": county_arr[idx],
                    "is_am_pos": sub_pos,
                    "phys_raw": sub_phys,
                    "phys_weighted": sub_phys * w_frac,
                    "car_weighted": sub_car * w_frac,
                    "transit_weighted": sub_tr * w_frac,
                }
            )
            agg = df_c.groupby(["h_tract_fips", "h_county_fips", "is_am_pos"], as_index=False).sum()
            agg["street"] = axis.street
            agg["pos_dir"] = axis.pos_dir
            agg["neg_dir"] = axis.neg_dir
            corridor_tract_rows.append(agg)

            # Segment-level directional commuter volume passing each segment midpoint in AM and PM peaks
            sub_am_pw = am_pw[idx]
            sub_am_ph = am_ph[idx]
            sub_pm_pw = pm_pw[idx]
            sub_pm_ph = pm_ph[idx]

            pos_m = sub_pos
            neg_m = ~sub_pos
            corridor_segs = seg_proj_df[seg_proj_df["street"] == axis.street]
            for seg in corridor_segs.itertuples(index=False):
                s_mid = float(seg.seg_s_mid_km)
                passes = (sub_lo <= s_mid) & (sub_hi >= s_mid)
                if not np.any(passes):
                    am_flux_seg = pm_flux_seg = am_car_seg = pm_car_seg = daily_trips_seg = 0.0
                else:
                    if seg.direction == axis.pos_dir:
                        # Traveling in pos_dir: AM from pos_m (to_work) + neg_m (to_home); PM same formula with pm_*
                        am_flux_seg = float(
                            np.sum(sub_phys[passes & pos_m] * sub_am_pw[passes & pos_m])
                            + np.sum(sub_phys[passes & neg_m] * sub_am_ph[passes & neg_m])
                        )
                        pm_flux_seg = float(
                            np.sum(sub_phys[passes & pos_m] * sub_pm_pw[passes & pos_m])
                            + np.sum(sub_phys[passes & neg_m] * sub_pm_ph[passes & neg_m])
                        )
                        am_car_seg = float(
                            np.sum(sub_car[passes & pos_m] * sub_am_pw[passes & pos_m])
                            + np.sum(sub_car[passes & neg_m] * sub_am_ph[passes & neg_m])
                        )
                        pm_car_seg = float(
                            np.sum(sub_car[passes & pos_m] * sub_pm_pw[passes & pos_m])
                            + np.sum(sub_car[passes & neg_m] * sub_pm_ph[passes & neg_m])
                        )
                        daily_trips_seg = float(np.sum(sub_phys[passes & pos_m]) + np.sum(sub_phys[passes & neg_m]))
                    else:
                        # Traveling in neg_dir: AM from neg_m (to_work) + pos_m (to_home)
                        am_flux_seg = float(
                            np.sum(sub_phys[passes & neg_m] * sub_am_pw[passes & neg_m])
                            + np.sum(sub_phys[passes & pos_m] * sub_am_ph[passes & pos_m])
                        )
                        pm_flux_seg = float(
                            np.sum(sub_phys[passes & neg_m] * sub_pm_pw[passes & neg_m])
                            + np.sum(sub_phys[passes & pos_m] * sub_pm_ph[passes & pos_m])
                        )
                        am_car_seg = float(
                            np.sum(sub_car[passes & neg_m] * sub_am_pw[passes & neg_m])
                            + np.sum(sub_car[passes & pos_m] * sub_am_ph[passes & pos_m])
                        )
                        pm_car_seg = float(
                            np.sum(sub_car[passes & neg_m] * sub_pm_pw[passes & neg_m])
                            + np.sum(sub_car[passes & pos_m] * sub_pm_ph[passes & pos_m])
                        )
                        daily_trips_seg = float(np.sum(sub_phys[passes & neg_m]) + np.sum(sub_phys[passes & pos_m]))

                seg_demand_rows.append(
                    {
                        "segment_id": int(seg.segment_id),
                        "seg_s_mid_km": s_mid,
                        "am_directional_flux": am_flux_seg,
                        "pm_directional_flux": pm_flux_seg,
                        "am_car_directional_flux": am_car_seg,
                        "pm_car_directional_flux": pm_car_seg,
                        "daily_corridor_trips": daily_trips_seg,
                    }
                )

        corr_tract_df = pd.concat(corridor_tract_rows, ignore_index=True)
        con.register("corr_tract", corr_tract_df)

        # Build metro average 144-bin fallback from tract_workday_profiles
        con.execute(
            f"""
            CREATE TEMP TABLE metro_prof_avg AS
            SELECT
                time_bin,
                minute_of_day,
                AVG(p_transit_to_work) AS p_transit_to_work,
                AVG(p_transit_to_home) AS p_transit_to_home
            FROM read_parquet('{tract_prof_path}')
            GROUP BY time_bin, minute_of_day;
            """
        )

        # Exact 144-bin directional commuter flux per (street, direction, time_bin)
        # Note: a trip with is_am_pos=True travels in pos_dir during transit_to_work AND neg_dir during transit_to_home!
        corr_flux_df = con.execute(
            f"""
            WITH expanded AS (
                SELECT
                    c.street,
                    CASE WHEN c.is_am_pos THEN c.pos_dir ELSE c.neg_dir END AS am_dir,
                    CASE WHEN c.is_am_pos THEN c.neg_dir ELSE c.pos_dir END AS pm_dir,
                    m.time_bin,
                    m.minute_of_day,
                    c.phys_raw,
                    c.phys_weighted,
                    c.car_weighted,
                    c.transit_weighted,
                    COALESCE(tp.p_transit_to_work, m.p_transit_to_work) AS p_tw,
                    COALESCE(tp.p_transit_to_home, m.p_transit_to_home) AS p_th
                FROM corr_tract c
                CROSS JOIN metro_prof_avg m
                LEFT JOIN read_parquet('{tract_prof_path}') tp
                  ON c.h_tract_fips = tp.tract_fips AND m.time_bin = tp.time_bin
            ),
            dir_flows AS (
                -- Commuters heading to work in am_dir
                SELECT
                    street,
                    am_dir AS direction,
                    time_bin,
                    minute_of_day,
                    SUM(phys_weighted * p_tw) AS to_work_flux,
                    0.0 AS to_home_flux,
                    SUM(phys_raw * p_tw) AS raw_to_work_flux,
                    0.0 AS raw_to_home_flux,
                    SUM(car_weighted * p_tw) AS car_flux,
                    SUM(transit_weighted * p_tw) AS transit_flux
                FROM expanded
                GROUP BY street, am_dir, time_bin, minute_of_day
                UNION ALL
                -- Same commuters returning home in pm_dir (opposite direction!)
                SELECT
                    street,
                    pm_dir AS direction,
                    time_bin,
                    minute_of_day,
                    0.0 AS to_work_flux,
                    SUM(phys_weighted * p_th) AS to_home_flux,
                    0.0 AS raw_to_work_flux,
                    SUM(phys_raw * p_th) AS raw_to_home_flux,
                    SUM(car_weighted * p_th) AS car_flux,
                    SUM(transit_weighted * p_th) AS transit_flux
                FROM expanded
                GROUP BY street, pm_dir, time_bin, minute_of_day
            )
            SELECT
                {year}::SMALLINT AS year,
                street,
                direction,
                time_bin,
                minute_of_day,
                SUM(to_work_flux) AS to_work_flux,
                SUM(to_home_flux) AS to_home_flux,
                SUM(to_work_flux + to_home_flux) AS directional_flux,
                SUM(raw_to_work_flux + raw_to_home_flux) AS raw_directional_flux,
                SUM(car_flux) AS car_directional_flux,
                SUM(transit_flux) AS transit_directional_flux
            FROM dir_flows
            GROUP BY street, direction, time_bin, minute_of_day
            ORDER BY street, direction, time_bin
            """
        ).df()

        con.register("corr_flux", corr_flux_df)

        # Join 1:1 with empirical Chicago Traffic Tracker corridor diurnal speeds
        joined_df = con.execute(
            f"""
            SELECT
                f.year,
                f.street,
                f.direction,
                f.time_bin,
                f.minute_of_day,
                f.to_work_flux,
                f.to_home_flux,
                f.directional_flux,
                f.raw_directional_flux,
                f.car_directional_flux,
                f.transit_directional_flux,
                t.n_active_segments,
                t.total_obs,
                t.active_length_mi,
                t.weighted_speed_mph,
                t.harmonic_speed_mph,
                t.corridor_freeflow_mph,
                t.speed_drop_mph,
                t.speed_drop_pct,
                t.avg_seg_speed_drop_pct,
                t.travel_time_index
            FROM corr_flux f
            JOIN read_parquet('{corr_diurnal_path}') t
              ON f.street = t.street AND f.direction = t.direction AND f.time_bin = t.time_bin
            ORDER BY f.street, f.direction, f.time_bin
            """
        ).df()

        con.register("joined_corr", joined_df)
        con.execute(f"COPY joined_corr TO '{out_paths['corridor_joined']}' (FORMAT PARQUET, COMPRESSION ZSTD)")

        # Compute per (street, direction) correlation summary + optimal lag
        summary_rows: list[dict[str, Any]] = []
        for (street, direction), grp in joined_df.groupby(["street", "direction"], sort=True):
            grp = grp.sort_values("time_bin")
            obs = grp[grp["total_obs"] >= 20]
            pr, pp, sr, _ = _safe_corr(obs["directional_flux"].to_numpy(), obs["speed_drop_pct"].to_numpy())
            pr_car, _, sr_car, _ = _safe_corr(obs["car_directional_flux"].to_numpy(), obs["speed_drop_pct"].to_numpy())

            best_lag_min = 0
            best_lag_r = pr
            if len(grp) >= 96:
                g144 = grp.set_index("time_bin").reindex(range(144))
                flux_v = g144["directional_flux"].to_numpy(dtype=np.float64)
                drop_v = g144["speed_drop_pct"].to_numpy(dtype=np.float64)
                best_val = -2.0
                for lag_bins in range(-6, 7):
                    r_l, _, _, _ = _safe_corr(flux_v, np.roll(drop_v, -lag_bins))
                    if np.isfinite(r_l) and r_l > best_val:
                        best_val = r_l
                        best_lag_min = lag_bins * 10
                        best_lag_r = r_l

            am = grp[(grp["time_bin"] >= 42) & (grp["time_bin"] <= 53)]  # 07:00-09:00
            pm = grp[(grp["time_bin"] >= 96) & (grp["time_bin"] <= 107)]  # 16:00-18:00
            mid = grp[(grp["time_bin"] >= 60) & (grp["time_bin"] <= 83)]  # 10:00-14:00

            summary_rows.append(
                {
                    "year": year,
                    "street": str(street),
                    "direction": str(direction),
                    "max_active_segments": int(grp["n_active_segments"].max()),
                    "corridor_length_mi": float(grp["active_length_mi"].max()),
                    "corridor_freeflow_mph": float(grp["corridor_freeflow_mph"].iloc[0]),
                    "am_speed_mph": float(am["weighted_speed_mph"].mean()),
                    "pm_speed_mph": float(pm["weighted_speed_mph"].mean()),
                    "midday_speed_mph": float(mid["weighted_speed_mph"].mean()),
                    "am_speed_drop_pct": float(am["speed_drop_pct"].mean()),
                    "pm_speed_drop_pct": float(pm["speed_drop_pct"].mean()),
                    "midday_speed_drop_pct": float(mid["speed_drop_pct"].mean()),
                    "am_directional_flux": float(am["directional_flux"].mean()),
                    "pm_directional_flux": float(pm["directional_flux"].mean()),
                    "am_car_flux": float(am["car_directional_flux"].mean()),
                    "pm_car_flux": float(pm["car_directional_flux"].mean()),
                    "r_24h_flux_vs_drop": pr,
                    "p_24h_flux_vs_drop": pp,
                    "rho_24h_flux_vs_drop": sr,
                    "r_24h_car_vs_drop": pr_car,
                    "rho_24h_car_vs_drop": sr_car,
                    "best_lag_minutes": best_lag_min,
                    "best_lag_r": best_lag_r,
                }
            )

        summary_df = pd.DataFrame(summary_rows).sort_values(["street", "direction"]).reset_index(drop=True)
        con.register("corr_sum", summary_df)
        con.execute(f"COPY corr_sum TO '{out_paths['corridor_summary']}' (FORMAT PARQUET, COMPRESSION ZSTD)")

        # Directional AM vs PM Reversal / Asymmetry table (comparing pos_dir vs neg_dir per corridor!)
        asym_rows: list[dict[str, Any]] = []
        for axis in axes:
            p_row = summary_df[(summary_df["street"] == axis.street) & (summary_df["direction"] == axis.pos_dir)]
            n_row = summary_df[(summary_df["street"] == axis.street) & (summary_df["direction"] == axis.neg_dir)]
            if p_row.empty or n_row.empty:
                continue
            pr_i = p_row.iloc[0]
            nr_i = n_row.iloc[0]

            am_f_pos, am_f_neg = float(pr_i["am_directional_flux"]), float(nr_i["am_directional_flux"])
            pm_f_pos, pm_f_neg = float(pr_i["pm_directional_flux"]), float(nr_i["pm_directional_flux"])
            am_d_pos, am_d_neg = float(pr_i["am_speed_drop_pct"]), float(nr_i["am_speed_drop_pct"])
            pm_d_pos, pm_d_neg = float(pr_i["pm_speed_drop_pct"]), float(nr_i["pm_speed_drop_pct"])

            am_flux_asym = (am_f_pos - am_f_neg) / max(am_f_pos + am_f_neg, 1e-6)
            pm_flux_asym = (pm_f_pos - pm_f_neg) / max(pm_f_pos + pm_f_neg, 1e-6)
            am_drop_asym = am_d_pos - am_d_neg
            pm_drop_asym = pm_d_pos - pm_d_neg

            # Swing > 0 means pos_dir dominates AM while neg_dir dominates PM;
            # Swing < 0 means neg_dir dominates AM while pos_dir dominates PM!
            flux_swing = am_flux_asym - pm_flux_asym
            drop_swing = am_drop_asym - pm_drop_asym

            asym_rows.append(
                {
                    "year": year,
                    "street": axis.street,
                    "pos_dir": axis.pos_dir,
                    "neg_dir": axis.neg_dir,
                    "corridor_length_km": round(axis.length_km, 2),
                    "n_segments": axis.n_segments,
                    "am_flux_pos": am_f_pos,
                    "am_flux_neg": am_f_neg,
                    "pm_flux_pos": pm_f_pos,
                    "pm_flux_neg": pm_f_neg,
                    "am_drop_pos": am_d_pos,
                    "am_drop_neg": am_d_neg,
                    "pm_drop_pos": pm_d_pos,
                    "pm_drop_neg": pm_d_neg,
                    "am_flux_asymmetry": am_flux_asym,
                    "pm_flux_asymmetry": pm_flux_asym,
                    "am_drop_asymmetry": am_drop_asym,
                    "pm_drop_asymmetry": pm_drop_asym,
                    "flux_directional_swing": flux_swing,
                    "drop_directional_swing": drop_swing,
                    "reversal_sign_match": bool(
                        (flux_swing > 0 and drop_swing > 0) or (flux_swing < 0 and drop_swing < 0)
                    ),
                }
            )

        asym_df = pd.DataFrame(asym_rows).sort_values("street").reset_index(drop=True)
        con.register("asym_df", asym_df)
        con.execute(f"COPY asym_df TO '{out_paths['corridor_asymmetry']}' (FORMAT PARQUET, COMPRESSION ZSTD)")

        # Segment-level summary joining empirical segment AM/PM speeds with directional segment demand
        seg_demand_df = pd.DataFrame(seg_demand_rows)
        con.register("seg_demand", seg_demand_df)
        seg_summary_df = con.execute(
            f"""
            WITH seg_emp AS (
                SELECT
                    segment_id,
                    ANY_VALUE(freeflow_speed_mph) AS freeflow_speed_mph,
                    AVG(CASE WHEN time_bin BETWEEN 42 AND 53 THEN median_speed_mph END) AS am_speed_mph,
                    AVG(CASE WHEN time_bin BETWEEN 96 AND 107 THEN median_speed_mph END) AS pm_speed_mph,
                    AVG(CASE WHEN time_bin BETWEEN 60 AND 83 THEN median_speed_mph END) AS midday_speed_mph,
                    AVG(CASE WHEN time_bin BETWEEN 42 AND 53 THEN speed_drop_pct END) AS am_speed_drop_pct,
                    AVG(CASE WHEN time_bin BETWEEN 96 AND 107 THEN speed_drop_pct END) AS pm_speed_drop_pct,
                    SUM(n_obs) AS total_obs
                FROM read_parquet('{seg_diurnal_path}')
                GROUP BY segment_id
            )
            SELECT
                {year}::SMALLINT AS year,
                m.segment_id,
                m.street,
                m.direction,
                m.from_street,
                m.to_street,
                m.length_mi,
                m.region_id,
                m.region,
                m.start_lat,
                m.start_lon,
                m.end_lat,
                m.end_lon,
                m.mid_lat,
                m.mid_lon,
                m.bearing_deg,
                d.seg_s_mid_km,
                d.daily_corridor_trips,
                d.am_directional_flux,
                d.pm_directional_flux,
                d.am_car_directional_flux,
                d.pm_car_directional_flux,
                e.total_obs,
                e.freeflow_speed_mph,
                e.am_speed_mph,
                e.pm_speed_mph,
                e.midday_speed_mph,
                e.am_speed_drop_pct,
                e.pm_speed_drop_pct,
                (e.am_speed_drop_pct - e.pm_speed_drop_pct) AS am_minus_pm_drop_pct
            FROM read_parquet('{seg_meta_path}') m
            JOIN seg_demand d USING (segment_id)
            LEFT JOIN seg_emp e USING (segment_id)
            ORDER BY m.street, m.direction, d.seg_s_mid_km
            """
        ).df()

        con.register("seg_sum", seg_summary_df)
        con.execute(f"COPY seg_sum TO '{out_paths['segment_summary']}' (FORMAT PARQUET, COMPRESSION ZSTD)")

        # Report metrics
        swing_r, swing_p, swing_rho, _ = _safe_corr(
            asym_df["flux_directional_swing"].to_numpy(),
            asym_df["drop_directional_swing"].to_numpy(),
        )
        # Segment-level cross-sectional correlation (log directional flux vs speed drop across ~500 segments!)
        seg_valid = seg_summary_df.dropna(subset=["pm_speed_drop_pct", "pm_directional_flux"])
        seg_pm_r, seg_pm_p, seg_pm_rho, _ = _safe_corr(
            np.log1p(seg_valid["pm_directional_flux"].to_numpy()),
            seg_valid["pm_speed_drop_pct"].to_numpy(),
        )
        seg_am_valid = seg_summary_df.dropna(subset=["am_speed_drop_pct", "am_directional_flux"])
        seg_am_r, seg_am_p, seg_am_rho, _ = _safe_corr(
            np.log1p(seg_am_valid["am_directional_flux"].to_numpy()),
            seg_am_valid["am_speed_drop_pct"].to_numpy(),
        )

        report: dict[str, Any] = {
            "year": year,
            "demand_year": demand_year,
            "is_partial_year": bool(year_meta.get("partial", False)),
            "coverage": str(year_meta.get("coverage", year)),
            "n_corridors": int(summary_df["street"].nunique()),
            "n_corridor_directions": len(summary_df),
            "n_segments_analyzed": len(seg_summary_df),
            "n_segments_with_speeds": int(seg_summary_df["freeflow_speed_mph"].notna().sum()),
            "corridor_diurnal_summary": {
                "median_r_24h_flux_vs_drop": round(float(summary_df["r_24h_flux_vs_drop"].median()), 4),
                "median_rho_24h_flux_vs_drop": round(float(summary_df["rho_24h_flux_vs_drop"].median()), 4),
                "median_best_lag_minutes": float(summary_df["best_lag_minutes"].median()),
                "median_best_lag_r": round(float(summary_df["best_lag_r"].median()), 4),
            },
            "directional_reversal_validation": {
                "corridors_matching_reversal_sign": int(asym_df["reversal_sign_match"].sum()),
                "total_corridors": len(asym_df),
                "swing_flux_vs_swing_drop_pearson_r": round(swing_r, 4) if np.isfinite(swing_r) else None,
                "swing_flux_vs_swing_drop_p_value": swing_p if np.isfinite(swing_p) else None,
                "swing_flux_vs_swing_drop_spearman_rho": round(swing_rho, 4) if np.isfinite(swing_rho) else None,
            },
            "segment_cross_sectional": {
                "am_log_flux_vs_drop": {
                    "pearson_r": round(seg_am_r, 4),
                    "p_value": seg_am_p,
                    "spearman_rho": round(seg_am_rho, 4),
                },
                "pm_log_flux_vs_drop": {
                    "pearson_r": round(seg_pm_r, 4),
                    "p_value": seg_pm_p,
                    "spearman_rho": round(seg_pm_rho, 4),
                },
            },
            "top_congested_corridors_pm": summary_df.nlargest(8, "pm_speed_drop_pct")[
                ["street", "direction", "pm_speed_drop_pct", "pm_speed_mph", "corridor_freeflow_mph", "pm_directional_flux", "r_24h_flux_vs_drop"]
            ].to_dict(orient="records"),
            "directional_asymmetry_table": asym_df[
                ["street", "pos_dir", "neg_dir", "flux_directional_swing", "drop_directional_swing", "reversal_sign_match"]
            ].to_dict(orient="records"),
        }
        out_paths["report"].write_text(json.dumps(report, indent=2), encoding="utf-8")
        logger.info(
            "Corridor analysis %d complete | %d corr-dirs, median r=%.3f (rho=%.3f), best lag=%.0f min | "
            "directional reversal match=%d/%d (r=%.3f)",
            year,
            len(summary_df),
            report["corridor_diurnal_summary"]["median_r_24h_flux_vs_drop"],
            report["corridor_diurnal_summary"]["median_rho_24h_flux_vs_drop"],
            report["corridor_diurnal_summary"]["median_best_lag_minutes"],
            report["directional_reversal_validation"]["corridors_matching_reversal_sign"],
            report["directional_reversal_validation"]["total_corridors"],
            swing_r if np.isfinite(swing_r) else float("nan"),
        )
    finally:
        con.close()

    return out_paths


def run_corridor_multiyear_diff(
    base_year: int = 2019,
    target_year: int = 2024,
    force: bool = False,
) -> dict[str, Path]:
    """Compare 2019 vs 2024 directional corridor commuter demand and arterial speed shifts."""
    base_sum = DATA_PROCESSED / f"corridor_correlation_summary_{base_year}.parquet"
    target_sum = DATA_PROCESSED / f"corridor_correlation_summary_{target_year}.parquet"
    for p in (base_sum, target_sum):
        if not p.exists():
            raise FileNotFoundError(f"Missing prerequisite file: {p}")

    out_paths = {
        "corridor_diff": DATA_PROCESSED / f"diff_corridors_{base_year}_{target_year}.parquet",
        "report": DATA_PROCESSED / f"corridor_diff_report_{base_year}_{target_year}.json",
    }
    if all(p.exists() for p in out_paths.values()) and not force:
        logger.info("Using existing corridor diff outputs (%d vs %d)", base_year, target_year)
        return out_paths

    con = duckdb.connect()
    try:
        diff_df = con.execute(
            f"""
            SELECT
                b.street,
                b.direction,
                b.corridor_freeflow_mph AS freeflow_{base_year},
                t.corridor_freeflow_mph AS freeflow_{target_year},
                b.am_speed_mph AS am_speed_{base_year},
                t.am_speed_mph AS am_speed_{target_year},
                t.am_speed_mph - b.am_speed_mph AS am_speed_diff_mph,
                b.pm_speed_mph AS pm_speed_{base_year},
                t.pm_speed_mph AS pm_speed_{target_year},
                t.pm_speed_mph - b.pm_speed_mph AS pm_speed_diff_mph,
                b.am_speed_drop_pct AS am_drop_{base_year},
                t.am_speed_drop_pct AS am_drop_{target_year},
                t.am_speed_drop_pct - b.am_speed_drop_pct AS am_drop_pct_pt_change,
                b.pm_speed_drop_pct AS pm_drop_{base_year},
                t.pm_speed_drop_pct AS pm_drop_{target_year},
                t.pm_speed_drop_pct - b.pm_speed_drop_pct AS pm_drop_pct_pt_change,
                b.am_directional_flux AS am_flux_{base_year},
                t.am_directional_flux AS am_flux_{target_year},
                (t.am_directional_flux - b.am_directional_flux) / NULLIF(b.am_directional_flux, 0) AS am_flux_pct_change,
                b.pm_directional_flux AS pm_flux_{base_year},
                t.pm_directional_flux AS pm_flux_{target_year},
                (t.pm_directional_flux - b.pm_directional_flux) / NULLIF(b.pm_directional_flux, 0) AS pm_flux_pct_change
            FROM read_parquet('{base_sum}') b
            JOIN read_parquet('{target_sum}') t USING (street, direction)
            ORDER BY b.street, b.direction
            """
        ).df()

        con.register("diff_corr", diff_df)
        con.execute(f"COPY diff_corr TO '{out_paths['corridor_diff']}' (FORMAT PARQUET, COMPRESSION ZSTD)")

        report = {
            "base_year": base_year,
            "target_year": target_year,
            "n_corridor_directions": len(diff_df),
            "mean_am_flux_pct_change": round(float(diff_df["am_flux_pct_change"].mean() * 100.0), 2),
            "mean_pm_flux_pct_change": round(float(diff_df["pm_flux_pct_change"].mean() * 100.0), 2),
            "mean_am_speed_diff_mph": round(float(diff_df["am_speed_diff_mph"].mean()), 2),
            "mean_pm_speed_diff_mph": round(float(diff_df["pm_speed_diff_mph"].mean()), 2),
            "mean_am_drop_pct_pt_change": round(float(diff_df["am_drop_pct_pt_change"].mean() * 100.0), 2),
            "mean_pm_drop_pct_pt_change": round(float(diff_df["pm_drop_pct_pt_change"].mean() * 100.0), 2),
            "biggest_pm_speed_changes": diff_df.sort_values("pm_speed_diff_mph")[
                ["street", "direction", f"pm_speed_{base_year}", f"pm_speed_{target_year}", "pm_speed_diff_mph", "pm_flux_pct_change"]
            ].to_dict(orient="records"),
        }
        out_paths["report"].write_text(json.dumps(report, indent=2), encoding="utf-8")
        logger.info("Corridor diff (%d -> %d) complete -> %s", base_year, target_year, out_paths["report"].name)
    finally:
        con.close()

    return out_paths


def run_corridor_pipeline(years: tuple[int, ...] = DEFAULT_TRAFFIC_YEARS, force: bool = False) -> dict[str, Any]:
    """Run directional corridor analysis for all requested years plus multi-year diffs when pairs are present."""
    results: dict[str, Any] = {
        "years": {yr: run_corridor_analysis_year(year=yr, force=force) for yr in years},
    }
    if 2019 in years and 2024 in years:
        results["diff"] = run_corridor_multiyear_diff(base_year=2019, target_year=2024, force=force)
    if 2024 in years and 2026 in years:
        results["diff_2024_2026"] = run_corridor_multiyear_diff(base_year=2024, target_year=2026, force=force)
    return results


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    run_corridor_pipeline()
