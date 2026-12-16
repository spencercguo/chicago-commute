"""Command-line interface for running the Chicago Commute & Traffic Analysis pipeline."""

from __future__ import annotations

import argparse
import functools
import http.server
import logging
import socketserver

from chicago_commute.config import DEFAULT_TRAFFIC_YEARS, DEFAULT_YEARS, ensure_data_dirs
from chicago_commute.export_web import WEB_DATA_DIR, WEB_DIR, export_web_data
from chicago_commute.ingest.acs import run_acs_pipeline
from chicago_commute.ingest.chicago_segments import run_segment_ingestion_pipeline
from chicago_commute.ingest.chicago_traffic import (
    compute_region_diurnal_profiles,
    download_historical_region_speeds,
    download_traffic_regions_and_communities,
)
from chicago_commute.ingest.lodes import run_lodes_pipeline
from chicago_commute.model.cleaning import run_cleaning_pipeline
from chicago_commute.model.corridors import run_corridor_pipeline
from chicago_commute.model.multiyear import run_multiyear_diff
from chicago_commute.model.traffic_correlation import run_traffic_correlation_pipeline
from chicago_commute.model.workday import run_workday_pipeline

logger = logging.getLogger(__name__)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="chicago-commute",
        description="Reproducible Chicago commuter flow & arterial traffic speed pipeline.",
    )
    parser.add_argument(
        "stage",
        choices=[
            "all",
            "ingest-lodes",
            "ingest-acs",
            "ingest-traffic",
            "ingest-segments",
            "clean",
            "workday",
            "correlate",
            "corridors",
            "diff",
            "export-web",
            "serve-web",
        ],
        help="Pipeline stage to execute.",
    )
    parser.add_argument(
        "--years",
        type=int,
        nargs="+",
        default=None,
        help="Commuter demand analysis years (default: 2024 2019). Also applies to traffic-only stages if --traffic-years is omitted.",
    )
    parser.add_argument(
        "--traffic-years",
        type=int,
        nargs="+",
        default=None,
        help="Traffic Tracker analysis years (default: 2026 2024 2019).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-download or rebuild outputs even if cached files already exist.",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8765,
        help="HTTP port for serve-web (default: 8765).",
    )
    return parser.parse_args(argv)


def _serve_web(port: int, years: tuple[int, ...], traffic_years: tuple[int, ...]) -> None:
    """Serve the standalone MapLibre + deck.gl explorer in web/ over local HTTP."""
    if not (WEB_DATA_DIR / "summary.json").exists():
        logger.info("web/data/ not found; exporting web explorer assets first...")
        export_web_data(years=years, traffic_years=traffic_years)

    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(WEB_DIR))
    socketserver.TCPServer.allow_reuse_address = True
    with socketserver.TCPServer(("127.0.0.1", port), handler) as httpd:
        logger.info("Serving Chicago Commute Web Explorer at http://127.0.0.1:%d/", port)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            logger.info("Shutting down web server.")


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    args = parse_args(argv)
    ensure_data_dirs()
    years = tuple(args.years) if args.years is not None else DEFAULT_YEARS
    if args.traffic_years is not None:
        traffic_years = tuple(args.traffic_years)
    elif args.years is not None and args.stage in ("ingest-traffic", "ingest-segments", "correlate", "corridors"):
        traffic_years = tuple(args.years)
    else:
        traffic_years = DEFAULT_TRAFFIC_YEARS

    if args.stage in ("all", "ingest-lodes"):
        run_lodes_pipeline(years=years, force=args.force)
    if args.stage in ("all", "ingest-acs"):
        run_acs_pipeline(years=years, force=args.force)
    if args.stage in ("all", "ingest-traffic"):
        download_traffic_regions_and_communities(force=args.force)
        for yr in traffic_years:
            download_historical_region_speeds(year=yr, force=args.force)
            compute_region_diurnal_profiles(year=yr, force=args.force)
    if args.stage in ("all", "ingest-segments"):
        run_segment_ingestion_pipeline(years=traffic_years, force=args.force)
    if args.stage in ("all", "clean"):
        run_cleaning_pipeline(years=years, force=args.force)
    if args.stage in ("all", "workday"):
        run_workday_pipeline(years=years, force=args.force)
    if args.stage in ("all", "correlate"):
        run_traffic_correlation_pipeline(years=traffic_years, force=args.force)
    if args.stage in ("all", "corridors"):
        run_corridor_pipeline(years=traffic_years, force=args.force)
    if args.stage in ("all", "diff") and 2019 in years and 2024 in years:
        run_multiyear_diff(base_year=2019, target_year=2024, force=args.force)
    if args.stage in ("all", "export-web"):
        export_web_data(years=years, traffic_years=traffic_years)
    if args.stage == "serve-web":
        _serve_web(port=args.port, years=years, traffic_years=traffic_years)


if __name__ == "__main__":
    main()
