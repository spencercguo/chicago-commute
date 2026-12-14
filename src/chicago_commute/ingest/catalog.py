"""Catalog discovery and verification for Chicago Data Portal, LODES 8, and ACS 5-year."""

from __future__ import annotations

import json
from typing import Any

import httpx

from chicago_commute.config import CENSUS_API_BASE_URL, LODES_BASE_URL


def search_chicago_portal(query: str, limit: int = 25) -> list[dict[str, Any]]:
    """Query the Socrata Discovery API for datasets on data.cityofchicago.org."""
    resp = httpx.get(
        "https://api.us.socrata.com/api/catalog/v1",
        params={"domains": "data.cityofchicago.org", "q": query, "limit": limit},
        timeout=30.0,
    )
    resp.raise_for_status()
    results = []
    for item in resp.json().get("results", []):
        res = item.get("resource", {})
        results.append(
            {
                "id": res.get("id"),
                "name": res.get("name"),
                "type": res.get("type"),
                "updatedAt": res.get("updatedAt"),
                "columns_field_name": res.get("columns_field_name", []),
                "page_views": res.get("page_views", {}).get("page_views_total"),
                "link": item.get("link"),
            }
        )
    return results


def check_lodes_availability(states: tuple[str, ...] = ("il", "in", "wi"), years: tuple[int, ...] = (2019, 2023, 2024)) -> list[dict[str, Any]]:
    """Check HTTP HEAD availability for LODES 8 OD and crosswalk files."""
    rows: list[dict[str, Any]] = []
    with httpx.Client(timeout=20.0, follow_redirects=True) as client:
        for st in states:
            xwalk_url = f"{LODES_BASE_URL}/{st}/{st}_xwalk.csv.gz"
            r = client.head(xwalk_url)
            rows.append({"file": f"{st}_xwalk.csv.gz", "status": r.status_code, "size": r.headers.get("content-length")})
            for yr in years:
                for kind in ("main", "aux"):
                    fname = f"{st}_od_{kind}_JT00_{yr}.csv.gz"
                    url = f"{LODES_BASE_URL}/{st}/od/{fname}"
                    r = client.head(url)
                    rows.append({"file": fname, "status": r.status_code, "size": r.headers.get("content-length")})
    return rows


def check_acs_availability(years: tuple[int, ...] = (2019, 2023, 2024)) -> list[dict[str, Any]]:
    """Check Census ACS 5-year API availability for B08301_001E on Cook County tracts."""
    rows: list[dict[str, Any]] = []
    with httpx.Client(timeout=20.0, follow_redirects=True) as client:
        for yr in years:
            url = f"{CENSUS_API_BASE_URL}/{yr}/acs/acs5"
            r = client.get(
                url,
                params={"get": "NAME,B08301_001E", "for": "tract:*", "in": "state:17 county:031"},
            )
            n_rows = 0
            err = None
            if r.status_code == 200 and r.content.strip():
                try:
                    n_rows = len(r.json()) - 1
                except ValueError as exc:
                    err = f"{exc}: {r.text[:120]}"
            else:
                err = r.text[:120]
            rows.append({"year": yr, "status": r.status_code, "cook_tracts": n_rows, "error": err})
    return rows


def inspect_chicago_traffic_regions() -> dict[str, Any]:
    """Fetch sample rows from Chicago Traffic Tracker region datasets to verify schema."""
    with httpx.Client(timeout=30.0, follow_redirects=True) as client:
        regions = client.get("https://data.cityofchicago.org/resource/t2qc-9pjd.json", params={"$limit": 50}).json()
        hist_sample = client.get(
            "https://data.cityofchicago.org/resource/kf7e-cur8.json",
            params={"$limit": 3, "$order": "time DESC"},
        ).json()
        hist_min = client.get(
            "https://data.cityofchicago.org/resource/kf7e-cur8.json",
            params={"$select": "min(time) as min_time, max(time) as max_time, count(*) as total_rows"},
        ).json()
    return {
        "n_regions": len(regions),
        "regions_sample": regions[:3],
        "hist_sample": hist_sample[:2],
        "hist_range": hist_min,
    }


if __name__ == "__main__":
    print("=== ACS 5-Year Availability ===")
    for r in check_acs_availability():
        print(json.dumps(r))

    print("\n=== Chicago Traffic Regions Schema & Range ===")
    print(json.dumps(inspect_chicago_traffic_regions(), indent=2))
