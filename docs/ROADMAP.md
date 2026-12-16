# Roadmap & Workstreams

## Workstreams

| ID | Workstream | Objective |
|---|---|---|
| **WS1** | **Data Ingestion & Catalog** | Reproducible Python/DuckDB scripts to download, validate, and cache LODES, ACS, ATUS, TIGER, and Chicago Traffic Tracker archives as local Parquet. |
| **WS2** | **24h Commuter Flow Model** | Implement the workday temporal model (departure, travel time, shift length), LODES artifact cleaning, and spatial aggregation (H3 hexes + Chicago Traffic Regions). |
| **WS3** | **Traffic Speed Integration & Correlation** | Ingest historical Chicago Traffic Tracker (Region + Segment), compute weekday diurnal speed profiles, and correlate against simulated commuter demand and directional flows. |
| **WS4** | **Multi-Year & Demographic Slicing** | Extend pipeline to `2019` vs. `2024` and slice by earnings (`SE01–SE03`), age (`SA01–SA03`), industry (`SI01–SI03`), and mode/WFH (`B08301`). |
| **WS5** | **Exploratory Visualization** | Build interactive Marimo notebooks (`Altair` + `PyDeck`) and optionally a lightweight `MapLibre` + `deck.gl` HTML/JS explorer. |

---

## Milestones

### M0 — Project Foundation *(Completed)*
- [x] Research GeoPanda methodology and Chicago Traffic Tracker schema
- [x] Initialize git repo, `pyproject.toml`, directory layout, and `docs/` coordination files
- [x] Run `uv sync` and verify local environment (`duckdb`, `marimo`, `geopandas`, `pydeck`)

### M1 — Chicago LODES + ACS Baseline (2024) *(Completed)*
- [x] Download IL/IN/WI LODES 8 (2024) + crosswalks and Chicago-metro ACS 2020–2024 (`B08301–B08303`)
- [x] Build cleaned `od_clean_2024.parquet` with lat/lon, H3 indices, Traffic Region IDs, WFH scaling, and distance filtering
- [x] Build first Marimo notebook (`notebooks/01_commuter_explorer.py`) showing home vs. work density and top employment hubs (Loop, O'Hare, Hyde Park/UChicago, Near North)

### M2 — 24-Hour Workday Simulation *(Completed)*
- [x] Implement 10-minute temporal profile convolution (exact 1-min FFT of ACS departure + travel time + ATUS shift length)
- [x] Validate aggregate curves (`home` / `in transit` / `at work`) against GeoPanda's Chicago totals (3.71M physical commuters in 2024; 4.22M in 2019)
- [x] Add interactive time-of-day slider in Marimo + PyDeck

### M3 — Traffic Speed Correlation *(Completed)*
- [x] Identify and download Chicago Traffic Tracker **Historical Congestion Estimates** (Region `kf7e-cur8` + Region boxes `t2qc-9pjd` + Community Areas `igwz-8jzy`)
- [x] Compute clean weekday diurnal speed curves (filtering `<= 0` missing probes, weekends, holidays) and relative speed-drop metrics
- [x] Join to commuter flows at the 29-region level and test correlation hypotheses (citywide ρ=0.85, +30 min rush lag, 29-region PM r=0.73–0.80)
- [x] Drill down into top arterial corridors (segment-level directional analysis across 11 major corridors / 530 segments using `sxs8-h27x`, `4g9f-3jbs` & `n4j6-wkkf` — 10/11 AM↔PM reversal match, r=0.711)

### M4 — Multi-Year (2019 vs. 2024) & Slicing Analysis *(Completed)*
- [x] Ingest 2019 LODES + 2015–2019 ACS + 2019 Traffic Tracker slice
- [x] Compare pre- vs. post-COVID spatial shifts (CBD physical commuters -15.1% vs. suburbs -11.3%, WFH 5.0%→17.1%, earnings/age/industry slicing)
- [x] Correlate 2019→2024 commuter changes against 2019→2024 arterial speed changes by region and directional corridor
- [x] Export compact processed slices for a lightweight MapLibre GL + deck.gl HTML/JS explorer (`web/`)
