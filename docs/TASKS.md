# Task Board

Track active and upcoming tasks here. Update status as work progresses: `[ ]` Backlog, `[-]` In Progress, `[x]` Done.

---

## Active / Next Up

| ID | Status | WS | Task | Depends On | Notes |
|---|---|---|---|---|---|
| T-001 | `[x]` | M0 | Initialize repo, `pyproject.toml`, `.gitignore`, and `docs/` structure | — | Completed |
| T-002 | `[x]` | M0 | Run `uv sync` and smoke-test DuckDB + Marimo + PyDeck | T-001 | Completed (`duckdb 2.0.1` + `spatial`, `marimo 0.26.1`, `h3 4.5.1`) |
| T-003 | `[x]` | WS1 | Write LODES 8 downloader & Parquet converter for IL, IN, WI (`2024`, `2019`) | T-002 | `src/chicago_commute/ingest/lodes.py` — 777k blocks, 4.87M (2024) & 4.77M (2019) OD pairs |
| T-004 | `[x]` | WS1 | Write ACS 5-year Census fetcher (`B08301`, `B08302`, `B08303`) for metro tracts | T-002 | `src/chicago_commute/ingest/acs.py` — 2,510 (2024) & 2,375 (2019) metro tracts via `www2.census.gov` Summary Files |
| T-005 | `[x]` | WS1 | Resolve exact Chicago Data Portal dataset IDs for Historical Congestion (Region & Segment) + Region polygons | T-002 | Verified: `kf7e-cur8` (Region 2018–2026), `t2qc-9pjd` (Region boxes), `sxs8-h27x` (Seg 2018–2023), `4g9f-3jbs` (Seg 2024–2026), `n4j6-wkkf` (Seg meta), `igwz-8jzy` (Community Areas) |

---

## Backlog

| ID | Status | WS | Task | Depends On | Notes |
|---|---|---|---|---|---|
| T-006 | `[x]` | WS2 | Implement LODES cleaning pipeline (bbox clip, distance filter, HQ spike audit, WFH scaling) | T-003, T-004 | `src/chicago_commute/model/cleaning.py` — 3.71M (2024) & 4.22M (2019) physical commuters; JSON audits logged |
| T-007 | `[x]` | WS2 | Build 10-minute 24h workday state model (ACS timing + ATUS shift duration) | T-004, T-006 | `src/chicago_commute/model/workday.py` — exact 1-min FFT circular convolution, aggregated to metro, H3 r7 & 29 Traffic Regions |
| T-008 | `[x]` | WS5 | Create `notebooks/01_commuter_explorer.py` (Marimo) with time-of-day PyDeck map & Altair summary curves | T-007 | Verified via `marimo check` |
| T-009 | `[x]` | WS3 | Ingest Chicago Historical Traffic Tracker (Region level, 2019 & 2024 weekdays) into Parquet | T-005 | `src/chicago_commute/ingest/chicago_traffic.py` — filtered `speed <= 0`, weekends & US holidays; 2024-04/05 feed outage noted |
| T-010 | `[x]` | WS3 | Spatial-temporal join: 29 Traffic Regions commuter flux vs. arterial speed drop | T-007, T-009 | `src/chicago_commute/model/traffic_correlation.py` — citywide ρ=0.85 (2024) / 0.86 (2019), +30 min rush lag, 29-region PM r=0.73–0.80 |
| T-011 | `[x]` | WS5 | Create `notebooks/02_traffic_correlation.py` (Marimo) for commuter-vs-speed exploration | T-010 | Diurnal overlays, lag curves, 29-region PyDeck choropleth & 2019→2024 shift views |
| T-012 | `[x]` | WS4 | Run 2019 vs. 2024 diff analysis across wage (`SE01–SE03`), age (`SA01–SA03`), and industry (`SI01–SI03`) | T-007, T-009 | `src/chicago_commute/model/multiyear.py` — CBD physical commuters -15.1%, WFH 5.0%→17.1% |
| T-013 | `[x]` | WS3 | Segment-level directional corridor analysis (top arterial corridors, e.g., Western, Ashland, Cicero) | T-005, T-010 | `src/chicago_commute/ingest/chicago_segments.py` + `model/corridors.py` + `notebooks/03_corridor_analysis.py` — 11 corridors (530 segs), 10/11 AM↔PM directional reversal match (r=0.711 in 2024, r=0.688 in 2019), LSD NB r=0.901 |
| T-014 | `[x]` | WS5 | Optional: Lightweight HTML/JS MapLibre + deck.gl explorer in `web/` | T-008 | `src/chicago_commute/export_web.py` + `web/{index.html,styles.css,app.js}` — 60fps 3D H3 pulse, 29 Regions, 11 directional corridors, 2019→2024 diff, Help/Docs modal & expandable 144-bin plot/CSV data inspector (`uv run chicago-commute serve-web`) |
