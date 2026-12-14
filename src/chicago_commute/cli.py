"""Command-line interface for running the Chicago Commute & Traffic Analysis pipeline."""

from __future__ import annotations

import argparse
import logging

from chicago_commute.config import DEFAULT_YEARS, ensure_data_dirs
from chicago_commute.ingest.acs import run_acs_pipeline
from chicago_commute.ingest.chicago_traffic import (
    compute_region_diurnal_profiles,
    download_historical_region_speeds,
    download_traffic_regions_and_communities,
)
from chicago_commute.ingest.lodes import run_lodes_pipeline
from chicago_commute.model.cleaning import run_cleaning_pipeline
from chicago_commute.model.multiyear import run_multiyear_diff
from chicago_commute.model.traffic_correlation import run_traffic_correlation_pipeline
from chicago_commute.model.workday import run_workday_pipeline


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="chicago-commute",
        description="Reproducible Chicago commuter flow & arterial traffic speed pipeline.",
    )
    parser.add_argument(
        "stage",
        choices=["all", "ingest-lodes", "ingest-acs", "ingest-traffic", "clean", "workday", "correlate", "diff"],
        help="Pipeline stage to execute.",
    )
    parser.add_argument(
        "--years",
        type=int,
        nargs="+",
        default=list(DEFAULT_YEARS),
        help="Analysis years (default: 2024 2019).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-download or rebuild outputs even if cached files already exist.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    args = parse_args(argv)
    ensure_data_dirs()
    years = tuple(args.years)

    if args.stage in ("all", "ingest-lodes"):
        run_lodes_pipeline(years=years, force=args.force)
    if args.stage in ("all", "ingest-acs"):
        run_acs_pipeline(years=years, force=args.force)
    if args.stage in ("all", "ingest-traffic"):
        download_traffic_regions_and_communities(force=args.force)
        for yr in years:
            download_historical_region_speeds(year=yr, force=args.force)
            compute_region_diurnal_profiles(year=yr, force=args.force)
    if args.stage in ("all", "clean"):
        run_cleaning_pipeline(years=years, force=args.force)
    if args.stage in ("all", "workday"):
        run_workday_pipeline(years=years, force=args.force)
    if args.stage in ("all", "correlate"):
        run_traffic_correlation_pipeline(years=years, force=args.force)
    if args.stage in ("all", "diff") and 2019 in years and 2024 in years:
        run_multiyear_diff(base_year=2019, target_year=2024, force=args.force)


if __name__ == "__main__":
    main()
