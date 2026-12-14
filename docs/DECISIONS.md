# Architecture Decisions (ADRs)

Record key technical and modeling choices here so rationale stays clear across sessions.

---

## ADR-001: DuckDB + Parquet as Local Data Layer
* **Status:** Accepted
* **Context:** Chicago-metro LODES OD (3 states × 2 years) + historical 10-minute traffic speed archives span millions of rows, which is slow in plain Pandas but tiny for a columnar engine.
* **Decision:** Use **DuckDB** (with `spatial`) and **Apache Parquet** in `data/interim/` and `data/processed/`.
* **Consequences:** Sub-second aggregations and spatial joins on a laptop; easy interoperability with Polars, GeoPandas, and Marimo.

## ADR-002: Marimo as Primary Exploratory Notebook
* **Status:** Accepted
* **Context:** We want interactive exploratory analysis (time-of-day sliders, demographic filters, map views) without building a full frontend app first.
* **Decision:** Use **Marimo** (`.py` reactive notebooks) with **Altair** (charts) and **PyDeck** (interactive 2D/3D maps). Keep `web/` available for a lightweight HTML/JS MapLibre/deck.gl viewer if needed later.
* **Consequences:** Notebooks are plain `.py` files (clean git diffs, versionable), reactive UI widgets work out of the box, and zero frontend boilerplate is needed to start exploring.

## ADR-003: Historical Traffic Tracker Archives over Live `5a25-jnzd` Endpoint
* **Status:** Accepted
* **Context:** `5a25-jnzd` on the Chicago Data Portal only stores the current single snapshot of 1,250 arterial segments, and live updates to Traffic Tracker were deprecated in August 2026.
* **Decision:** Use the archived **Chicago Traffic Tracker Historical Congestion Estimates** (by Region and by Segment) covering 2018–2026 so we can build stable weekday diurnal speed curves for both **2019** and **2024**.
* **Consequences:** Direct temporal alignment with LODES 2019 and 2024; avoids scraping/polling a deprecated live endpoint.

## ADR-004: Dual Spatial Units — H3 Hexagons + 29 Chicago Traffic Regions
* **Status:** Accepted
* **Context:** GeoPanda uses a `1024 × 1024` raster grid (~185 m cells) optimized for WebGL raymarching, whereas Chicago's cleanest historical traffic data is aggregated to 29 Traffic Regions (and ~1,250 arterial segments).
* **Decision:** Index LODES blocks to both **H3 hexagons** (resolutions 7–8 for metro-wide exploratory maps and slicing) and **Chicago Traffic Region polygons** (for direct statistical correlation with regional traffic speeds).
* **Consequences:** Clean 1:1 joins for traffic correlation without raster-to-polygon distortion, while still supporting fine-grained metro-wide visualization.

## ADR-005: Relative Speed Drop over Raw MPH for Traffic Correlation
* **Status:** Accepted
* **Context:** Chicago Traffic Tracker speeds are derived from CTA bus GPS traces, which include bus stop dwell times and vary structurally by street type.
* **Decision:** Normalize each region/segment against its own overnight free-flow baseline (1:00–4:00 AM median speed, falling back to 95th percentile if overnight observations are sparse) to compute `% speed reduction` and `travel time index`, while keeping raw mph available for reference.
* **Consequences:** Makes congestion comparable across different arterial corridors and regions when correlating against commuter volume (validated empirically: `r = 0.73–0.80` across 29 regions).

## ADR-006: Official Census ACS Summary Files (`www2.census.gov`) as Keyless Primary Ingestion
* **Status:** Accepted
* **Context:** The Census Data API (`api.census.gov`) requires an API key (`CENSUS_API_KEY`), returning a "Missing Key" HTML error without one.
* **Decision:** Ingest ACS 5-year tables (`B08301`–`B08303`) directly from official public Census Summary Files on `www2.census.gov` (table-based `.dat` files for 2022–2024; sequence `0027` + geography files for 2019), streaming and filtering to Chicago-metro tracts on the fly.
* **Consequences:** Zero credential setup required; 100% reproducible and verified to match `workers - WFH == B08302_tot == B08303_tot` to the exact single worker in both 2019 and 2024.
