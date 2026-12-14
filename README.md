# Chicago Commute & Traffic Analysis

An exploratory data engineering and visualization project modeling Chicago metro commuter flows over a 24-hour workday—inspired by [GeoPanda Maps](https://www.geopandamaps.com/commute/chicago/)—and correlating them with City of Chicago arterial traffic speeds.

## Goals
1. **Reproduce & extend commuter modeling:** Ingest U.S. Census LEHD LODES 8 (IL/IN/WI), ACS 5-year commute timing tables, and BLS ATUS work-duration distributions to model commuter presence across a 24-hour workday.
2. **Multi-year & demographic slicing:** Compare pre-COVID (2019) vs. post-COVID (2024) patterns and slice flows by earnings tier, age group, and industry sector.
3. **Traffic speed correlation:** Join simulated commuter demand and directional flows with City of Chicago Traffic Tracker historical congestion estimates (by region and arterial segment) to study congestion elasticity, corridor bottlenecks, and time-of-day lag.
4. **Exploratory visualization:** Interactive Python notebooks (`marimo` + `pydeck`/`altair`) and optional lightweight HTML/JS map views (`MapLibre`/`deck.gl`).

## Project Layout
- `docs/` — Architecture, data catalog, roadmap, task board, and decision log
- `src/chicago_commute/` — Ingestion, modeling, and spatial-join Python modules
- `notebooks/` — Interactive Marimo/Jupyter notebooks for exploratory analysis
- `web/` — Optional standalone HTML/JS map prototypes
- `data/` — Local data lake (`raw/`, `interim/`, `processed/`, gitignored)

## Documentation & Coordination
- [Architecture](docs/ARCHITECTURE.md)
- [Data Sources](docs/DATA_SOURCES.md)
- [Roadmap & Workstreams](docs/ROADMAP.md)
- [Task Board](docs/TASKS.md)
- [Architecture Decisions](docs/DECISIONS.md)

## Quick Start
```bash
uv sync --extra dev
# Run the full reproducible pipeline (2019 & 2024 LODES, ACS, Traffic Tracker, workday model, correlation, diffs)
uv run chicago-commute all
# Launch interactive Marimo notebooks
uv run marimo edit notebooks/01_commuter_explorer.py
uv run marimo edit notebooks/02_traffic_correlation.py
```
