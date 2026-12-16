# Chicago Commute & Traffic Analysis

An exploratory data engineering and visualization project modeling Chicago metro commuter flows over a 24-hour workday—inspired by [GeoPanda Maps](https://www.geopandamaps.com/commute/chicago/)—and correlating them with empirical City of Chicago arterial traffic speeds for **2019** (pre-COVID), **2024** (post-COVID), and **2026\*** (partial Jan–Apr 2026 prior to the Aug 6, 2026 Traffic Tracker deprecation).

## Highlights & Empirical Findings
* **24-Hour Workday Model (LODES 8 + ACS + ATUS):** Exact 1-minute FFT circular convolution across 4.87M OD pairs and 2,510 metro tracts, capturing **3.71M physical commuters in 2024** vs. **4.22M in 2019** as WFH surged from **5.0% → 17.1%** (CBD physical commuters **-15.1%**, suburbs **-11.3%**).
* **29 Chicago Traffic Regions (`kf7e-cur8`):** Citywide 10-minute commuter flux correlates at **Spearman ρ = 0.84 (2026\*) / 0.85 (2024) / 0.86 (2019)** against arterial speed drop with a **+30 min rush-hour lag**; cross-sectional 29-region PM peak correlation reaches **$r = 0.73\text{–}0.80$** (`0.748` in 2026\*).
* **11 Directional Arterial Corridors (`sxs8-h27x`, `4g9f-3jbs`, `n4j6-wkkf`):** **10 of 11 corridors** match the exact modeled AM↔PM directional congestion reversal sign across all three vintages (**$r = 0.724, p = 0.012$** in 2026\*; **$r = 0.711, p = 0.014$** in 2024; **$r = 0.688$** in 2019), led by DuSable Lake Shore Drive NB (**$r = 0.917$** in 2026\*, **+2.11 mph** faster PM rush than 2024).

## Project Layout
* `docs/` — [Architecture](docs/ARCHITECTURE.md), [Data Sources](docs/DATA_SOURCES.md), [Roadmap](docs/ROADMAP.md), [Task Board](docs/TASKS.md), and [ADRs](docs/DECISIONS.md)
* `src/chicago_commute/` — Ingestion (`lodes`, `acs`, `chicago_traffic`, `chicago_segments`), modeling (`cleaning`, `workday`, `traffic_correlation`, `corridors`, `multiyear`), web exporter (`export_web`), and CLI (`cli`)
* `notebooks/` — Interactive Marimo notebooks (`01_commuter_explorer.py`, `02_traffic_correlation.py`, `03_corridor_analysis.py`)
* `web/` — Standalone 60fps **MapLibre GL JS + deck.gl** explorer with Help/Methodology guide and expandable 144-bin chart & CSV data inspector
* `data/` — Local data lake (`raw/`, `interim/`, `processed/`, gitignored)

## Quick Start
```bash
uv sync --extra dev

# Run the full reproducible pipeline (2019 & 2024 LODES, ACS, Traffic Tracker regions & segments,
# workday FFT model, region correlation, directional corridors, multi-year diffs, and web export)
uv run chicago-commute all

# Launch the 60fps MapLibre GL + deck.gl web explorer at http://127.0.0.1:8765/
uv run chicago-commute serve-web

# Launch interactive Marimo notebooks
uv run marimo edit notebooks/01_commuter_explorer.py
uv run marimo edit notebooks/02_traffic_correlation.py
uv run marimo edit notebooks/03_corridor_analysis.py

# Run test suite & linter
uv run pytest -v
uv run ruff check src tests
```

## CLI Stages
`uv run chicago-commute <stage>` supports: `all`, `ingest-lodes`, `ingest-acs`, `ingest-traffic`, `ingest-segments`, `clean`, `workday`, `correlate`, `corridors`, `diff`, `export-web`, and `serve-web` (`--port 8765`, `--years 2024 2019`, `--traffic-years 2026 2024 2019`, `--force`).
