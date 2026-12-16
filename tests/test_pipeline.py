"""Unit and integration tests for the Chicago Commute & Traffic Analysis pipeline."""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

from chicago_commute.config import DATA_PROCESSED, N_TIME_BINS, TOP_ARTERIAL_CORRIDORS
from chicago_commute.export_web import WEB_DATA_DIR, WEB_DIR
from chicago_commute.model.corridors import CorridorAxis, clip_od_to_corridor
from chicago_commute.model.workday import (
    B08302_BINS,
    B08303_BINS,
    build_atus_shift_pmf,
    compute_state_profiles_from_acs,
)


def test_atus_shift_pmf_properties() -> None:
    pmf = build_atus_shift_pmf()
    assert pmf.shape == (1440,)
    assert np.isclose(pmf.sum(), 1.0, atol=1e-9)
    assert np.all(pmf >= 0.0)
    mean_hours = float(np.sum(np.arange(1440) * pmf) / 60.0)
    # BLS ATUS weekday workday average is ~7.5 - 8.2 hours
    assert 7.0 <= mean_hours <= 8.5


def test_workday_fft_probability_conservation() -> None:
    """Every tract and every 10-min bin must sum to 1.0 and preserve expected duration integrals."""
    row: dict[str, object] = {"tract_fips": "17031010100"}
    for col, _, _, _ in B08302_BINS:
        row[col] = 0.0
    # Put all departures in 07:30-07:59 AM
    row["B08302_E008"] = 1000.0

    for col, _, _ in B08303_BINS:
        row[col] = 0.0
    # Put all commutes in 30-34 minutes (mean 32 min)
    row["B08303_E008"] = 1000.0

    df = pd.DataFrame([row])
    prof = compute_state_profiles_from_acs(df, key_col="tract_fips")

    assert len(prof) == N_TIME_BINS
    prob_sum = (
        prof["p_home"]
        + prof["p_transit_to_work"]
        + prof["p_work"]
        + prof["p_transit_to_home"]
    )
    assert np.allclose(prob_sum, 1.0, atol=1e-5)
    assert (prof[["p_home", "p_transit_to_work", "p_work", "p_transit_to_home"]] >= 0.0).all().all()

    # Expected daily minutes in each direction should match mean travel time (~32 min)
    # Note: survival S(k) = P(tau > k) for k=0..1439 sums to E[tau] exactly!
    am_transit_min = float(prof["p_transit_to_work"].sum() * 10.0)
    pm_transit_min = float(prof["p_transit_to_home"].sum() * 10.0)
    assert 31.0 <= am_transit_min <= 33.0
    assert 31.0 <= pm_transit_min <= 33.0

    # Peak AM transit should occur around 07:30-08:10 (bins 45..49)
    peak_am_bin = int(prof.loc[prof["p_transit_to_work"].idxmax(), "time_bin"])
    assert 45 <= peak_am_bin <= 50

    # All workers arrive by ~08:35 AM (bin 51-52) and remain at work with p_work ~ 1.0 until earliest shift ends
    peak_work_bin = int(prof.loc[prof["p_work"].idxmax(), "time_bin"])
    assert 51 <= peak_work_bin <= 65
    assert float(prof["p_work"].max()) > 0.99


@pytest.mark.parametrize("year", [2019, 2024])
def test_processed_metro_summary_invariants(year: int) -> None:
    path = DATA_PROCESSED / f"metro_diurnal_summary_{year}.parquet"
    if not path.exists():
        pytest.skip(f"{path} not built yet")
    df = pd.read_parquet(path)
    assert len(df) == N_TIME_BINS
    total_reconstructed = df["all_workers_at_home"] + df["in_transit_total"] + df["at_work"]
    assert np.allclose(total_reconstructed, df["total_jobs"], rtol=1e-4)
    assert df["in_transit_to_work"].max() > 300_000
    assert df["at_work"].max() > 2_000_000


@pytest.mark.parametrize("year", [2019, 2024, 2026])
def test_traffic_correlation_outputs(year: int) -> None:
    summary_path = DATA_PROCESSED / f"region_correlation_summary_{year}.parquet"
    if not summary_path.exists():
        pytest.skip(f"{summary_path} not built yet")
    df = pd.read_parquet(summary_path)
    assert len(df) == 29
    assert df["r_24h_flux_vs_drop"].median() > 0.5
    assert (df["pm_speed_drop_pct"] >= 0.0).all()
    assert (df["freeflow_speed_mph"] > 10.0).all()


def test_multiyear_diff_outputs() -> None:
    reg_diff = DATA_PROCESSED / "diff_regions_2019_2024.parquet"
    demo_diff = DATA_PROCESSED / "diff_demographics_2019_2024.parquet"
    if not reg_diff.exists() or not demo_diff.exists():
        pytest.skip("Multi-year diff outputs not built yet")
    rdf = pd.read_parquet(reg_diff)
    ddf = pd.read_parquet(demo_diff)
    assert len(rdf) == 29
    assert len(ddf) == 30  # 3 work zones x 10 demographic slices


def test_corridor_slab_clipping_geometry() -> None:
    """Verify directional corridor slab clipping accepts parallel in-strip trips and rejects perpendicular/outside ones."""
    # North-South corridor along x=0, y in [-5, +5], half-width 2.0 km
    axis = CorridorAxis(
        street="TestAve",
        pos_dir="NB",
        neg_dir="SB",
        cx=0.0,
        cy=0.0,
        ux=0.0,
        uy=1.0,
        s_min=-5.0,
        s_max=5.0,
        length_km=10.0,
        half_width_km=2.0,
        n_segments=20,
    )
    # Trip 0: NB parallel inside corridor (x=0.5, y=-4 -> y=+4) -> ACCEPT, pos=True, overlap=8 km
    # Trip 1: SB parallel inside corridor (x=-1.0, y=+3 -> y=-3) -> ACCEPT, pos=False, overlap=6 km
    # Trip 2: EW perpendicular crossing corridor (x=-4 -> x=+4, y=0) -> REJECT (angle)
    # Trip 3: NB parallel outside lateral strip (x=4.0, y=-4 -> y=+4) -> REJECT (lateral distance)
    # Trip 4: NB too short (x=0, y=0 -> y=0.5) -> REJECT (min trip length)
    hx = np.array([0.5, -1.0, -4.0, 4.0, 0.0])
    hy = np.array([-4.0, 3.0, 0.0, -4.0, 0.0])
    wx = np.array([0.5, -1.0, 4.0, 4.0, 0.0])
    wy = np.array([4.0, -3.0, 0.0, 4.0, 0.5])

    mask, is_pos, ov_lo, ov_hi, ov_km = clip_od_to_corridor(hx, hy, wx, wy, axis)
    assert mask.tolist() == [True, True, False, False, False]
    assert bool(is_pos[0]) is True
    assert bool(is_pos[1]) is False
    assert np.isclose(ov_km[0], 8.0)
    assert np.isclose(ov_km[1], 6.0)
    assert np.isclose(ov_lo[0], -4.0) and np.isclose(ov_hi[0], 4.0)


@pytest.mark.parametrize("year", [2019, 2024, 2026])
def test_corridor_analysis_outputs(year: int) -> None:
    sum_path = DATA_PROCESSED / f"corridor_correlation_summary_{year}.parquet"
    asym_path = DATA_PROCESSED / f"corridor_directional_asymmetry_{year}.parquet"
    seg_path = DATA_PROCESSED / f"segment_corridor_summary_{year}.parquet"
    if not (sum_path.exists() and asym_path.exists() and seg_path.exists()):
        pytest.skip(f"Corridor outputs for {year} not built yet")

    sdf = pd.read_parquet(sum_path)
    adf = pd.read_parquet(asym_path)
    segdf = pd.read_parquet(seg_path)

    assert len(adf) == len(TOP_ARTERIAL_CORRIDORS)
    assert len(sdf) == 2 * len(TOP_ARTERIAL_CORRIDORS)
    assert len(segdf) >= 500
    assert (sdf["corridor_freeflow_mph"] > 15.0).all()
    assert (sdf["pm_speed_drop_pct"] >= 0.0).all()
    # Empirical validation: majority of corridors match AM<->PM directional congestion reversal
    assert int(adf["reversal_sign_match"].sum()) >= 8


def test_corridor_diff_output() -> None:
    diff_path = DATA_PROCESSED / "diff_corridors_2019_2024.parquet"
    if not diff_path.exists():
        pytest.skip("Corridor diff not built yet")
    df = pd.read_parquet(diff_path)
    assert len(df) == 2 * len(TOP_ARTERIAL_CORRIDORS)
    assert df["pm_flux_pct_change"].mean() < 0.0  # Post-COVID physical commute decline


def test_web_explorer_assets_and_contracts() -> None:
    for fname in ("index.html", "styles.css", "app.js"):
        assert (WEB_DIR / fname).exists(), f"Missing web/{fname}"

    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    for required_id in ("help-modal", "chart-modal", "expanded-canvas", "inspector-table", "btn-download-csv"):
        assert f'id="{required_id}"' in html, f"Missing #{required_id} in web/index.html"

    summary_path = WEB_DATA_DIR / "summary.json"
    h3_meta_path = WEB_DATA_DIR / "h3_cells.json"
    regions_path = WEB_DATA_DIR / "regions.json"
    corridors_path = WEB_DATA_DIR / "corridors.json"
    if not summary_path.exists():
        pytest.skip("web/data/ not exported yet")

    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    assert summary["n_bins"] == N_TIME_BINS
    assert set(summary["years"]) == {2019, 2024}
    assert {2019, 2024, 2026}.issubset(set(summary["traffic_years"]))

    h3_meta = json.loads(h3_meta_path.read_text(encoding="utf-8"))
    n_cells = h3_meta["n_cells"]
    assert n_cells > 2_000
    assert len(h3_meta["polygons"]) == n_cells
    for yr in (2019, 2024):
        bin_path = WEB_DATA_DIR / f"h3_{yr}.bin"
        assert bin_path.exists()
        assert bin_path.stat().st_size == 3 * N_TIME_BINS * n_cells * 4

    regions = json.loads(regions_path.read_text(encoding="utf-8"))
    assert len(regions["features"]) == 29
    assert "2026" in regions["features"][0]["properties"]["diurnal"]

    corridors = json.loads(corridors_path.read_text(encoding="utf-8"))
    assert len(corridors["corridors"]) == len(TOP_ARTERIAL_CORRIDORS)
    assert len(corridors["segments"]) >= 500
    first_corr = next(iter(corridors["corridors"].values()))
    assert "2026" in first_corr["asymmetry"]
