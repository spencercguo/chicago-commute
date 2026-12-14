"""Unit and integration tests for the Chicago Commute & Traffic Analysis pipeline."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from chicago_commute.config import DATA_PROCESSED, N_TIME_BINS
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


@pytest.mark.parametrize("year", [2019, 2024])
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
