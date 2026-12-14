"""Central configuration for the Chicago Commute & Traffic Analysis pipeline."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

# Project directory layout
PACKAGE_DIR = Path(__file__).resolve().parent
SRC_DIR = PACKAGE_DIR.parent
ROOT_DIR = SRC_DIR.parent

DATA_DIR = ROOT_DIR / "data"
DATA_RAW = DATA_DIR / "raw"
DATA_INTERIM = DATA_DIR / "interim"
DATA_PROCESSED = DATA_DIR / "processed"

# Default analysis years (pre-COVID baseline vs. latest LODES 8)
DEFAULT_YEARS: tuple[int, ...] = (2024, 2019)
LODES_STATES: tuple[str, ...] = ("il", "in", "wi")


@dataclass(frozen=True)
class BoundingBox:
    """Geographic bounding box in WGS84 degrees."""

    min_lon: float
    min_lat: float
    max_lon: float
    max_lat: float

    @property
    def center(self) -> tuple[float, float]:
        """Return (lat, lon) center."""
        return ((self.min_lat + self.max_lat) / 2.0, (self.min_lon + self.max_lon) / 2.0)


# Greater Chicago commuter shed (~190 km x 190 km centered at 41.85 N, -87.75 W)
CHICAGO_METRO_BBOX = BoundingBox(
    min_lon=-88.90,
    min_lat=40.99,
    max_lon=-86.60,
    max_lat=42.71,
)

# Tighter City of Chicago bounding box for traffic tracker views
CHICAGO_CITY_BBOX = BoundingBox(
    min_lon=-87.95,
    min_lat=41.64,
    max_lon=-87.52,
    max_lat=42.03,
)

# Core 10-county Chicago metro area + fringe counties overlapping the 190 km study box
# Mapping: state_fips -> tuple of 3-digit county FIPS codes
METRO_COUNTIES: dict[str, tuple[str, ...]] = {
    # Illinois: Cook, DuPage, Lake, Will, Kane, McHenry, Kendall + fringe (DeKalb, Grundy, Kankakee, Boone, LaSalle)
    "17": ("031", "043", "097", "197", "089", "111", "093", "037", "063", "091", "007", "099"),
    # Indiana: Lake, Porter, Jasper, Newton, LaPorte
    "18": ("089", "127", "073", "111", "091"),
    # Wisconsin: Kenosha, Racine, Walworth
    "55": ("059", "101", "127"),
}

CORE_METRO_COUNTIES: dict[str, tuple[str, ...]] = {
    "17": ("031", "043", "097", "197", "089", "111", "093"),
    "18": ("089", "127"),
    "55": ("059",),
}

# LODES cleaning parameters
MAX_COMMUTE_KM: float = 120.0
HQ_SPIKE_BLOCK_JOBS_THRESHOLD: int = 5_000
H3_RESOLUTIONS: tuple[int, ...] = (7, 8)

# 24-hour workday model resolution (144 bins of 10 minutes each)
BIN_MINUTES: int = 10
N_TIME_BINS: int = (24 * 60) // BIN_MINUTES  # 144

# External data source URLs
LODES_BASE_URL = "https://lehd.ces.census.gov/data/lodes/LODES8"
CENSUS_API_BASE_URL = "https://api.census.gov/data"
CENSUS_ACS_SF_BASE_URL = "https://www2.census.gov/programs-surveys/acs/summary_file"
CHICAGO_PORTAL_BASE_URL = "https://data.cityofchicago.org"

# Verified City of Chicago Data Portal (Socrata) dataset IDs
CHICAGO_DATASETS: dict[str, str] = {
    # Historical Congestion Estimates by Region (29 regions, 2018-03-09 to 2026-04-30, ~10.8M rows)
    "traffic_region_2018_2026": "kf7e-cur8",
    # Historical Congestion Estimates by Region (2013-2018)
    "traffic_region_2013_2018": "emtn-qqdi",
    # Region definitions & bounding boxes (29 regions, deprecated live feed)
    "traffic_regions_meta": "t2qc-9pjd",
    # Historical Congestion Estimates by Segment (2018-2023)
    "traffic_segment_2018_2023": "sxs8-h27x",
    # Historical Congestion Estimates by Segment (2024-2026)
    "traffic_segment_2024_2026": "4g9f-3jbs",
    # Segment definitions & endpoints (~1,250 arterial segments, deprecated live feed)
    "traffic_segments_meta": "n4j6-wkkf",
    # Official 77 Community Areas polygon boundaries (GeoJSON)
    "community_areas": "igwz-8jzy",
}


def ensure_data_dirs() -> None:
    """Create standard raw/interim/processed data directories if missing."""
    for base in (DATA_RAW, DATA_INTERIM, DATA_PROCESSED):
        base.mkdir(parents=True, exist_ok=True)
