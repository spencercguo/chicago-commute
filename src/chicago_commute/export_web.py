"""Export compact browser-ready data slices for the MapLibre + deck.gl explorer (T-014)."""

from __future__ import annotations

import json
import logging
import math
from pathlib import Path
from typing import Any

import duckdb
import geopandas as gpd
import h3
import numpy as np
import pandas as pd

from chicago_commute.config import (
    DATA_INTERIM,
    DATA_PROCESSED,
    DEFAULT_TRAFFIC_YEARS,
    DEFAULT_YEARS,
    N_TIME_BINS,
    ROOT_DIR,
    TRAFFIC_YEAR_META,
)

logger = logging.getLogger(__name__)

WEB_DIR = ROOT_DIR / "web"
WEB_DATA_DIR = WEB_DIR / "data"


def _round_list(arr: np.ndarray | pd.Series, decimals: int = 2) -> list[float | None]:
    out: list[float | None] = []
    for v in arr:
        if v is None or (isinstance(v, float) and not math.isfinite(v)):
            out.append(None)
        else:
            out.append(round(float(v), decimals))
    return out


def _offset_segment_coords(
    start_lon: float,
    start_lat: float,
    end_lon: float,
    end_lat: float,
    offset_deg: float = 0.00045,
) -> list[list[float]]:
    """Offset a directional segment slightly to the right-hand side of travel so opposite directions render side-by-side."""
    dx = end_lon - start_lon
    dy = end_lat - start_lat
    norm = math.hypot(dx, dy)
    if norm < 1e-9:
        return [[round(start_lon, 5), round(start_lat, 5)], [round(end_lon, 5), round(end_lat, 5)]]
    # Right-hand perpendicular vector (dy, -dx) / norm
    rx = (dy / norm) * offset_deg
    ry = (-dx / norm) * offset_deg * 0.75  # account for latitude aspect ratio at ~41.85 N
    return [
        [round(start_lon + rx, 5), round(start_lat + ry, 5)],
        [round(end_lon + rx, 5), round(end_lat + ry, 5)],
    ]


def export_web_data(
    years: tuple[int, ...] = DEFAULT_YEARS,
    traffic_years: tuple[int, ...] = DEFAULT_TRAFFIC_YEARS,
    min_h3_present: float = 25.0,
) -> dict[str, Path]:
    """Export compact JSON & binary TypedArray payloads into web/data/ for 60fps browser visualization."""
    WEB_DATA_DIR.mkdir(parents=True, exist_ok=True)
    sorted_years = sorted(years)
    # Keep traffic years that have been processed (always includes demand years if built)
    available_traffic_years = sorted(
        {
            yr
            for yr in (*sorted_years, *traffic_years)
            if (DATA_PROCESSED / f"region_correlation_summary_{yr}.parquet").exists()
        }
    )
    if not available_traffic_years:
        available_traffic_years = list(sorted_years)

    out_paths: dict[str, Path] = {
        "summary": WEB_DATA_DIR / "summary.json",
        "h3_cells": WEB_DATA_DIR / "h3_cells.json",
        "regions": WEB_DATA_DIR / "regions.json",
        "corridors": WEB_DATA_DIR / "corridors.json",
    }

    con = duckdb.connect()
    try:
        # 1. Summary metadata, metro diurnal curves, audits, correlation reports, multi-year diffs
        metro_diurnal: dict[str, Any] = {}
        audits: dict[str, Any] = {}
        traffic_reports: dict[str, Any] = {}
        corridor_reports: dict[str, Any] = {}

        for yr in sorted_years:
            m_df = pd.read_parquet(DATA_PROCESSED / f"metro_diurnal_summary_{yr}.parquet").sort_values("time_bin")
            metro_diurnal[str(yr)] = {
                "time_bin": m_df["time_bin"].astype(int).tolist(),
                "at_work": _round_list(m_df["at_work"], 0),
                "in_transit_to_work": _round_list(m_df["in_transit_to_work"], 0),
                "in_transit_to_home": _round_list(m_df["in_transit_to_home"], 0),
                "in_transit_total": _round_list(m_df["in_transit_total"], 0),
                "all_workers_at_home": _round_list(m_df["all_workers_at_home"], 0),
                "wfh_at_home": _round_list(m_df["wfh_at_home"], 0),
                "se01_at_work": _round_list(m_df["se01_at_work"], 0),
                "se02_at_work": _round_list(m_df["se02_at_work"], 0),
                "se03_at_work": _round_list(m_df["se03_at_work"], 0),
                "total_jobs": round(float(m_df["total_jobs"].max()), 0),
                "total_physical_commuters": round(float(m_df["total_physical_commuters"].max()), 0),
            }
            audit_file = DATA_PROCESSED / f"lodes_cleaning_audit_{yr}.json"
            if audit_file.exists():
                raw_a = json.loads(audit_file.read_text(encoding="utf-8"))
                audits[str(yr)] = {
                    "clean_output": raw_a.get("clean_output", {}),
                    "distance_filter": raw_a.get("distance_filter", {}),
                }

        for yr in available_traffic_years:
            tr_file = DATA_PROCESSED / f"traffic_correlation_report_{yr}.json"
            if tr_file.exists():
                traffic_reports[str(yr)] = json.loads(tr_file.read_text(encoding="utf-8"))
            cr_file = DATA_PROCESSED / f"corridor_analysis_report_{yr}.json"
            if cr_file.exists():
                corridor_reports[str(yr)] = json.loads(cr_file.read_text(encoding="utf-8"))

        diff_summary_file = DATA_PROCESSED / "diff_summary_2019_2024.json"
        diff_summary = json.loads(diff_summary_file.read_text(encoding="utf-8")) if diff_summary_file.exists() else {}
        corr_diff_file = DATA_PROCESSED / "corridor_diff_report_2019_2024.json"
        corr_diff_report = json.loads(corr_diff_file.read_text(encoding="utf-8")) if corr_diff_file.exists() else {}
        corr_diff_24_26_file = DATA_PROCESSED / "corridor_diff_report_2024_2026.json"
        corr_diff_24_26_report = (
            json.loads(corr_diff_24_26_file.read_text(encoding="utf-8")) if corr_diff_24_26_file.exists() else {}
        )

        demo_diff_file = DATA_PROCESSED / "diff_demographics_2019_2024.parquet"
        demo_diff = pd.read_parquet(demo_diff_file).to_dict(orient="records") if demo_diff_file.exists() else []

        traffic_year_meta = {
            str(yr): TRAFFIC_YEAR_META.get(
                yr,
                {"label": str(yr), "demand_year": yr, "partial": False, "coverage": str(yr)},
            )
            for yr in available_traffic_years
        }

        summary_payload = {
            "years": sorted_years,
            "traffic_years": available_traffic_years,
            "traffic_year_meta": traffic_year_meta,
            "n_bins": N_TIME_BINS,
            "bin_minutes": 10,
            "metro_diurnal": metro_diurnal,
            "audits": audits,
            "traffic_reports": traffic_reports,
            "corridor_reports": corridor_reports,
            "diff_summary": diff_summary,
            "corridor_diff_report": corr_diff_report,
            "corridor_diff_2024_2026_report": corr_diff_24_26_report,
            "demographics_diff": demo_diff,
        }
        out_paths["summary"].write_text(json.dumps(summary_payload, separators=(",", ":")), encoding="utf-8")

        # 2. H3 Res-7 active cells + precomputed hexagon polygons + packed Int32 binary matrices
        h3_union_parts = [
            f"""
            SELECT h3_cell, ANY_VALUE(cell_lat) AS lat, ANY_VALUE(cell_lon) AS lon, MAX(total_present) AS max_p
            FROM read_parquet('{DATA_PROCESSED}/h3_r7_workday_{yr}.parquet')
            GROUP BY h3_cell
            """
            for yr in sorted_years
        ]
        active_cells_df = con.execute(
            f"""
            SELECT h3_cell, AVG(lat) AS lat, AVG(lon) AS lon, MAX(max_p) AS max_p
            FROM ({" UNION ALL ".join(h3_union_parts)})
            GROUP BY h3_cell
            HAVING MAX(max_p) >= {min_h3_present}
            ORDER BY h3_cell
            """
        ).df()

        # Attach 2019 -> 2024 workplace diff per H3 cell if available
        h3_diff_path = DATA_PROCESSED / "diff_h3_r7_2019_2024.parquet"
        if h3_diff_path.exists():
            h3_diff_df = pd.read_parquet(h3_diff_path)[
                ["h3_cell", "work_phys_2019", "work_phys_2024", "work_phys_diff", "work_phys_pct_change", "se03_work_phys_diff"]
            ]
            active_cells_df = active_cells_df.merge(h3_diff_df, on="h3_cell", how="left")
        else:
            for col in ("work_phys_2019", "work_phys_2024", "work_phys_diff", "work_phys_pct_change", "se03_work_phys_diff"):
                active_cells_df[col] = 0.0

        cell_ids = active_cells_df["h3_cell"].tolist()
        cell_to_idx = {c: i for i, c in enumerate(cell_ids)}
        n_cells = len(cell_ids)

        # Precompute exact 6-vertex [lon, lat] polygon boundary in Python (eliminates browser h3-js dependency!)
        polygons: list[list[list[float]]] = []
        for c in cell_ids:
            boundary = h3.cell_to_boundary(c)  # list of (lat, lon)
            ring = [[round(lon, 4), round(lat, 4)] for lat, lon in boundary]
            ring.append(ring[0])
            polygons.append(ring)

        h3_meta_payload = {
            "n_cells": n_cells,
            "n_bins": N_TIME_BINS,
            "metrics": ["at_work", "net_commuter_delta", "transit_wave"],
            "years": sorted_years,
            "ids": cell_ids,
            "lat": [round(float(v), 4) for v in active_cells_df["lat"]],
            "lon": [round(float(v), 4) for v in active_cells_df["lon"]],
            "polygons": polygons,
            "work_phys_2019": [round(float(v or 0.0), 0) for v in active_cells_df["work_phys_2019"].fillna(0.0)],
            "work_phys_2024": [round(float(v or 0.0), 0) for v in active_cells_df["work_phys_2024"].fillna(0.0)],
            "work_phys_diff": [round(float(v or 0.0), 0) for v in active_cells_df["work_phys_diff"].fillna(0.0)],
            "se03_work_phys_diff": [round(float(v or 0.0), 0) for v in active_cells_df["se03_work_phys_diff"].fillna(0.0)],
        }
        out_paths["h3_cells"].write_text(json.dumps(h3_meta_payload, separators=(",", ":")), encoding="utf-8")

        # Pack Int32 binary file per year: shape (3, 144, n_cells) little-endian int32
        for yr in sorted_years:
            arr = np.zeros((3, N_TIME_BINS, n_cells), dtype="<i4")
            h3_df = con.execute(
                f"""
                SELECT
                    h3_cell,
                    time_bin,
                    ROUND(at_work)::INTEGER AS at_work,
                    ROUND(net_commuter_delta)::INTEGER AS net_delta,
                    ROUND(morning_wave_flux + evening_wave_flux)::INTEGER AS transit_wave
                FROM read_parquet('{DATA_PROCESSED}/h3_r7_workday_{yr}.parquet')
                """
            ).df()
            mapped = h3_df["h3_cell"].map(cell_to_idx)
            valid = mapped.notna()
            c_idx = mapped[valid].astype(np.int64).to_numpy()
            t_idx = h3_df.loc[valid, "time_bin"].astype(np.int64).to_numpy()
            arr[0, t_idx, c_idx] = h3_df.loc[valid, "at_work"].to_numpy(dtype=np.int32)
            arr[1, t_idx, c_idx] = h3_df.loc[valid, "net_delta"].to_numpy(dtype=np.int32)
            arr[2, t_idx, c_idx] = h3_df.loc[valid, "transit_wave"].to_numpy(dtype=np.int32)

            bin_path = WEB_DATA_DIR / f"h3_{yr}.bin"
            arr.tofile(bin_path)
            out_paths[f"h3_{yr}_bin"] = bin_path

        # 3. 29 Chicago Traffic Regions polygons + 144-bin speed & commuter flux + 2019->2024 diff
        reg_gdf = gpd.read_parquet(DATA_INTERIM / "chicago_traffic" / "traffic_regions.parquet").sort_values("region_id")
        reg_diff_path = DATA_PROCESSED / "diff_regions_2019_2024.parquet"
        reg_diff_map = (
            pd.read_parquet(reg_diff_path).set_index("region_id").to_dict(orient="index")
            if reg_diff_path.exists()
            else {}
        )

        reg_summary_by_yr: dict[int, dict[int, dict[str, Any]]] = {}
        reg_diurnal_by_yr: dict[int, dict[int, dict[str, list[float | None]]]] = {}
        for yr in available_traffic_years:
            s_df = pd.read_parquet(DATA_PROCESSED / f"region_correlation_summary_{yr}.parquet")
            reg_summary_by_yr[yr] = s_df.set_index("region_id").to_dict(orient="index")

            j_df = pd.read_parquet(DATA_PROCESSED / f"region_commute_traffic_{yr}.parquet")
            per_reg: dict[int, dict[str, list[float | None]]] = {}
            for reg_id, grp in j_df.groupby("region_id"):
                # Reindex to full 0..143 so JS indexing by timeBin is exact O(1)
                g = grp.set_index("time_bin").reindex(range(N_TIME_BINS))
                per_reg[int(reg_id)] = {
                    "speed_mph": _round_list(g["median_speed_mph"], 1),
                    "drop_pct": _round_list(g["speed_drop_pct"] * 100.0, 1),
                    "flux": _round_list(g["commuter_flux_total"], 0),
                    "flux_per_km2": _round_list(g["commuter_flux_per_km2"], 0),
                    "at_work": _round_list(g["at_work"], 0),
                }
            reg_diurnal_by_yr[yr] = per_reg

        region_features: list[dict[str, Any]] = []
        for row in reg_gdf.itertuples(index=False):
            rid = int(row.region_id)
            coords = [[round(float(x), 5), round(float(y), 5)] for x, y in row.geometry.exterior.coords]
            props: dict[str, Any] = {
                "region_id": rid,
                "region": str(row.region),
                "description": str(row.description),
                "area_km2": round(float(row.area_km2), 2),
                "center_lat": round(float(row.center_lat), 4),
                "center_lon": round(float(row.center_lon), 4),
                "summary": {},
                "diurnal": {},
            }
            for yr in available_traffic_years:
                sr = reg_summary_by_yr[yr].get(rid, {})
                props["summary"][str(yr)] = {
                    "freeflow_mph": round(float(sr.get("freeflow_speed_mph", 0.0)), 1),
                    "am_speed_mph": round(float(sr.get("am_median_speed_mph", 0.0)), 1),
                    "pm_speed_mph": round(float(sr.get("pm_median_speed_mph", 0.0)), 1),
                    "am_drop_pct": round(float(sr.get("am_speed_drop_pct", 0.0)) * 100.0, 1),
                    "pm_drop_pct": round(float(sr.get("pm_speed_drop_pct", 0.0)) * 100.0, 1),
                    "peak_at_work": round(float(sr.get("peak_at_work", 0.0)), 0),
                    "am_flux_per_km2": round(float(sr.get("am_flux_per_km2", 0.0)), 0),
                    "pm_flux_per_km2": round(float(sr.get("pm_flux_per_km2", 0.0)), 0),
                    "r_24h": round(float(sr.get("r_24h_flux_vs_drop", 0.0)), 3),
                    "best_lag_min": int(sr.get("best_lag_minutes", 0)),
                    "transit_share_pct": round(float(sr.get("transit_share_of_flux", 0.0)) * 100.0, 1),
                }
                props["diurnal"][str(yr)] = reg_diurnal_by_yr[yr].get(rid, {})

            if 2024 in reg_summary_by_yr and 2026 in reg_summary_by_yr:
                s24 = reg_summary_by_yr[2024].get(rid, {})
                s26 = reg_summary_by_yr[2026].get(rid, {})
                if s24 and s26:
                    props["diff_24_26"] = {
                        "am_speed_diff_mph": round(float(s26["am_median_speed_mph"] - s24["am_median_speed_mph"]), 2),
                        "pm_speed_diff_mph": round(float(s26["pm_median_speed_mph"] - s24["pm_median_speed_mph"]), 2),
                        "am_drop_pt_change": round(float(s26["am_speed_drop_pct"] - s24["am_speed_drop_pct"]) * 100.0, 1),
                        "pm_drop_pt_change": round(float(s26["pm_speed_drop_pct"] - s24["pm_speed_drop_pct"]) * 100.0, 1),
                    }

            dr = reg_diff_map.get(rid)
            if dr:
                props["diff"] = {
                    "peak_work_pct": round(float(dr.get("peak_work_pct_change", 0.0)) * 100.0, 1),
                    "am_flux_pct": round(float(dr.get("am_flux_pct_change", 0.0)) * 100.0, 1),
                    "pm_flux_pct": round(float(dr.get("pm_flux_pct_change", 0.0)) * 100.0, 1),
                    "am_speed_diff_mph": round(float(dr.get("am_speed_diff_mph", 0.0)), 2),
                    "pm_speed_diff_mph": round(float(dr.get("pm_speed_diff_mph", 0.0)), 2),
                    "pm_drop_pt_change": round(float(dr.get("pm_drop_pct_pt_change", 0.0)) * 100.0, 1),
                }
            region_features.append({"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [coords]}, "properties": props})

        out_paths["regions"].write_text(
            json.dumps({"type": "FeatureCollection", "features": region_features}, separators=(",", ":")),
            encoding="utf-8",
        )

        # 4. Directional Arterial Corridors & Segments (T-013)
        corridors_payload: dict[str, Any] = {"corridors": {}, "segments": []}
        corridor_years = [
            yr
            for yr in available_traffic_years
            if (DATA_PROCESSED / f"corridor_commute_traffic_{yr}.parquet").exists()
        ]

        if corridor_years:
            corr_diff_path = DATA_PROCESSED / "diff_corridors_2019_2024.parquet"
            corr_diff_df = pd.read_parquet(corr_diff_path) if corr_diff_path.exists() else pd.DataFrame()
            corr_diff_24_26_path = DATA_PROCESSED / "diff_corridors_2024_2026.parquet"
            corr_diff_24_26_df = pd.read_parquet(corr_diff_24_26_path) if corr_diff_24_26_path.exists() else pd.DataFrame()

            for yr in corridor_years:
                cj_df = pd.read_parquet(DATA_PROCESSED / f"corridor_commute_traffic_{yr}.parquet")
                cs_df = pd.read_parquet(DATA_PROCESSED / f"corridor_correlation_summary_{yr}.parquet")
                ca_df = pd.read_parquet(DATA_PROCESSED / f"corridor_directional_asymmetry_{yr}.parquet")

                for _, arow in ca_df.iterrows():
                    st = str(arow["street"])
                    entry = corridors_payload["corridors"].setdefault(
                        st,
                        {
                            "street": st,
                            "pos_dir": str(arow["pos_dir"]),
                            "neg_dir": str(arow["neg_dir"]),
                            "length_km": round(float(arow["corridor_length_km"]), 2),
                            "n_segments": int(arow["n_segments"]),
                            "asymmetry": {},
                            "directions": {},
                        },
                    )
                    entry["asymmetry"][str(yr)] = {
                        "flux_swing": round(float(arow["flux_directional_swing"]), 3),
                        "drop_swing_pts": round(float(arow["drop_directional_swing"]) * 100.0, 2),
                        "reversal_sign_match": bool(arow["reversal_sign_match"]),
                    }

                for _, srow in cs_df.iterrows():
                    st = str(srow["street"])
                    d = str(srow["direction"])
                    if st not in corridors_payload["corridors"]:
                        continue
                    d_entry = corridors_payload["corridors"][st]["directions"].setdefault(d, {"summary": {}, "diurnal": {}})
                    d_entry["summary"][str(yr)] = {
                        "freeflow_mph": round(float(srow["corridor_freeflow_mph"]), 1),
                        "am_speed_mph": round(float(srow["am_speed_mph"]), 1),
                        "pm_speed_mph": round(float(srow["pm_speed_mph"]), 1),
                        "am_drop_pct": round(float(srow["am_speed_drop_pct"]) * 100.0, 1),
                        "pm_drop_pct": round(float(srow["pm_speed_drop_pct"]) * 100.0, 1),
                        "am_flux": round(float(srow["am_directional_flux"]), 0),
                        "pm_flux": round(float(srow["pm_directional_flux"]), 0),
                        "r_24h": round(float(srow["r_24h_flux_vs_drop"]), 3) if pd.notna(srow["r_24h_flux_vs_drop"]) else None,
                        "rho_24h": round(float(srow["rho_24h_flux_vs_drop"]), 3) if pd.notna(srow["rho_24h_flux_vs_drop"]) else None,
                        "best_lag_min": int(srow["best_lag_minutes"]),
                    }

                for (st, d), grp in cj_df.groupby(["street", "direction"]):
                    if str(st) not in corridors_payload["corridors"]:
                        continue
                    g = grp.set_index("time_bin").reindex(range(N_TIME_BINS))
                    d_entry = corridors_payload["corridors"][str(st)]["directions"].setdefault(str(d), {"summary": {}, "diurnal": {}})
                    d_entry["diurnal"][str(yr)] = {
                        "speed_mph": _round_list(g["weighted_speed_mph"], 1),
                        "drop_pct": _round_list(g["speed_drop_pct"] * 100.0, 1),
                        "flux": _round_list(g["directional_flux"], 0),
                        "car_flux": _round_list(g["car_directional_flux"], 0),
                    }

            if not corr_diff_df.empty:
                for _, drow in corr_diff_df.iterrows():
                    st = str(drow["street"])
                    d = str(drow["direction"])
                    if st in corridors_payload["corridors"] and d in corridors_payload["corridors"][st]["directions"]:
                        corridors_payload["corridors"][st]["directions"][d]["diff"] = {
                            "am_speed_diff_mph": round(float(drow["am_speed_diff_mph"]), 2),
                            "pm_speed_diff_mph": round(float(drow["pm_speed_diff_mph"]), 2),
                            "am_drop_pt_change": round(float(drow["am_drop_pct_pt_change"]) * 100.0, 1),
                            "pm_drop_pt_change": round(float(drow["pm_drop_pct_pt_change"]) * 100.0, 1),
                            "am_flux_pct": round(float(drow["am_flux_pct_change"]) * 100.0, 1),
                            "pm_flux_pct": round(float(drow["pm_flux_pct_change"]) * 100.0, 1),
                        }

            if not corr_diff_24_26_df.empty:
                for _, drow in corr_diff_24_26_df.iterrows():
                    st = str(drow["street"])
                    d = str(drow["direction"])
                    if st in corridors_payload["corridors"] and d in corridors_payload["corridors"][st]["directions"]:
                        corridors_payload["corridors"][st]["directions"][d]["diff_24_26"] = {
                            "am_speed_diff_mph": round(float(drow["am_speed_diff_mph"]), 2),
                            "pm_speed_diff_mph": round(float(drow["pm_speed_diff_mph"]), 2),
                            "am_drop_pt_change": round(float(drow["am_drop_pct_pt_change"]) * 100.0, 1),
                            "pm_drop_pt_change": round(float(drow["pm_drop_pct_pt_change"]) * 100.0, 1),
                        }

            # Merge segment summaries across all available traffic years so each segment carries AM/PM speeds + directional flux
            seg_frames = {yr: pd.read_parquet(DATA_PROCESSED / f"segment_corridor_summary_{yr}.parquet") for yr in corridor_years}
            base_seg = seg_frames[corridor_years[-1]].copy()
            seg_by_yr = {yr: df.set_index("segment_id") for yr, df in seg_frames.items()}

            for seg in base_seg.itertuples(index=False):
                sid = int(seg.segment_id)
                path_coords = _offset_segment_coords(seg.start_lon, seg.start_lat, seg.end_lon, seg.end_lat)
                seg_rec: dict[str, Any] = {
                    "id": sid,
                    "street": str(seg.street),
                    "direction": str(seg.direction),
                    "from": str(seg.from_street),
                    "to": str(seg.to_street),
                    "length_mi": round(float(seg.length_mi), 2),
                    "region": str(seg.region) if pd.notna(seg.region) else "",
                    "path": path_coords,
                    "stats": {},
                }
                for yr in corridor_years:
                    if sid in seg_by_yr[yr].index:
                        r = seg_by_yr[yr].loc[sid]
                        seg_rec["stats"][str(yr)] = {
                            "ff": round(float(r["freeflow_speed_mph"]), 1) if pd.notna(r["freeflow_speed_mph"]) else None,
                            "am_spd": round(float(r["am_speed_mph"]), 1) if pd.notna(r["am_speed_mph"]) else None,
                            "pm_spd": round(float(r["pm_speed_mph"]), 1) if pd.notna(r["pm_speed_mph"]) else None,
                            "am_drop": round(float(r["am_speed_drop_pct"]) * 100.0, 1) if pd.notna(r["am_speed_drop_pct"]) else None,
                            "pm_drop": round(float(r["pm_speed_drop_pct"]) * 100.0, 1) if pd.notna(r["pm_speed_drop_pct"]) else None,
                            "am_flux": round(float(r["am_directional_flux"]), 0),
                            "pm_flux": round(float(r["pm_directional_flux"]), 0),
                        }
                corridors_payload["segments"].append(seg_rec)

        out_paths["corridors"].write_text(json.dumps(corridors_payload, separators=(",", ":")), encoding="utf-8")

        total_mb = sum(p.stat().st_size for p in out_paths.values()) / 1e6
        logger.info("Exported web explorer assets to %s (%.2f MB across %d files)", WEB_DATA_DIR, total_mb, len(out_paths))
    finally:
        con.close()

    return out_paths


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    export_web_data()
