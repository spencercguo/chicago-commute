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
* **Decision:** Use the archived **Chicago Traffic Tracker Historical Congestion Estimates** (by Region `kf7e-cur8` and by Segment `sxs8-h27x` / `4g9f-3jbs`) covering 2018–2026 so we can build stable weekday diurnal speed curves for both **2019** and **2024**.
* **Consequences:** Direct temporal alignment with LODES 2019 and 2024; avoids scraping/polling a deprecated live endpoint.

## ADR-004: Dual Spatial Units — H3 Hexagons + 29 Chicago Traffic Regions
* **Status:** Accepted
* **Context:** GeoPanda uses a `1024 × 1024` raster grid (~185 m cells) optimized for WebGL raymarching, whereas Chicago's cleanest historical traffic data is aggregated to 29 Traffic Regions (and ~1,257 arterial segments).
* **Decision:** Index LODES blocks to both **H3 hexagons** (resolutions 7–8 for metro-wide exploratory maps and slicing) and **Chicago Traffic Region polygons** (for direct statistical correlation with regional traffic speeds).
* **Consequences:** Clean 1:1 joins for traffic correlation without raster-to-polygon distortion, while still supporting fine-grained metro-wide visualization.

## ADR-005: Relative Speed Drop over Raw MPH for Traffic Correlation
* **Status:** Accepted
* **Context:** Chicago Traffic Tracker speeds are derived from CTA bus GPS traces, which include bus stop dwell times and vary structurally by street type.
* **Decision:** Normalize each region/segment against its own overnight free-flow baseline (1:00–4:00 AM median speed, falling back to 95th percentile if overnight observations are sparse) to compute `% speed reduction` and `travel time index`, while keeping raw mph available for reference.
* **Consequences:** Makes congestion comparable across different arterial corridors and regions when correlating against commuter volume (validated empirically: `r = 0.73–0.80` across 29 regions, and `r = 0.901` on Lake Shore Dr NB).

## ADR-006: Official Census ACS Summary Files (`www2.census.gov`) as Keyless Primary Ingestion
* **Status:** Accepted
* **Context:** The Census Data API (`api.census.gov`) requires an API key (`CENSUS_API_KEY`), returning a "Missing Key" HTML error without one.
* **Decision:** Ingest ACS 5-year tables (`B08301`–`B08303`) directly from official public Census Summary Files on `www2.census.gov` (table-based `.dat` files for 2022–2024; sequence `0027` + geography files for 2019), streaming and filtering to Chicago-metro tracts on the fly.
* **Consequences:** Zero credential setup required; 100% reproducible and verified to match `workers - WFH == B08302_tot == B08303_tot` to the exact single worker in both 2019 and 2024.

## ADR-007: Planar Slab-Clipping & Seasonally Matched Workweeks for Directional Corridors (T-013)
* **Status:** Accepted
* **Context:** Full-year raw downloads of 10-minute segment speeds (`sxs8-h27x` and `4g9f-3jbs`) span hundreds of millions of rows and exceed Socrata's query timeout on full-year server-side aggregations; furthermore, `4g9f-3jbs` begins mid-2024 (after the April–May 2024 feed outage). On the demand side, routing millions of block-to-block OD pairs through a full OSM street graph adds heavy external dependency overhead.
* **Decision:**
  1. Ingest **3 seasonally matched, non-holiday Mon–Fri workweeks** (`Jul`, `Sep`, `Oct` — 15 weekdays/year, ~750k valid observations/year) across 11 major bidirectional corridors (~530 segments) for apples-to-apples 2019 vs. 2024 comparisons.
  2. Fit oriented principal axes (SVD aligned with segment travel vectors) and apply **vectorized planar slab clipping** (`±2.0 km` lateral strip, `±2.6 km` for Lake Shore Dr, `≤ 35°` directional alignment, `≥ 1.0 km` overlap) to assign LODES physical OD trips to their AM travel direction and opposite PM return direction.
* **Consequences:** Runs end-to-end in ~20 seconds locally, requires no OSM router, and empirically validates AM↔PM directional congestion reversals on **10 / 11 corridors** ($r = 0.711$ in 2024, $r = 0.688$ in 2019).

## ADR-008: Zero-Build MapLibre GL + deck.gl Explorer with Precomputed H3 Polygons & Binary TypedArrays (T-014)
* **Status:** Accepted
* **Context:** Rendering 144 ten-minute snapshots of ~3,200 H3 hexagons plus 29 Traffic Regions and 530 directional arterial segments at 60fps in notebooks is limited by widget round-trips, while introducing a Node/Vite build toolchain adds unnecessary maintenance friction to a Python-first repository. Also, deck.gl CDN builds frequently suffer from `h3-js` v3 vs. v4 version mismatches.
* **Decision:** Build a **zero-build static HTML/CSS/JS explorer** (`web/`) using pinned **MapLibre GL JS 4.7 + deck.gl 8.9** CDN bundles, fed by `export_web.py` which precomputes exact 6-vertex H3 hexagon rings in Python (rendered via `PolygonLayer` with zero browser `h3-js` dependency) and packs 144-bin H3 matrices into flat little-endian `Int32Array` `.bin` files (`~5.4 MB` per year).
* **Consequences:** Zero Node/bundler setup (`uv run chicago-commute serve-web`), sub-50ms local load time, locked 60fps time-scrubbing across all layers, and an interactive in-browser Help guide and expandable 144-bin plot/table inspector with CSV export.
