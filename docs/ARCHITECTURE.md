# Architecture

## 1. System Overview

This project builds a local, reproducible analytics pipeline that models 24-hour Chicago commuter dynamics from public federal datasets and correlates them with empirical arterial traffic speeds collected by the City of Chicago.

Unlike a pre-baked WebGL demo (such as GeoPanda Maps), this architecture preserves **relational origin–destination (OD) structure**, **demographic/economic dimensions**, and **multi-year snapshots** in local Parquet/DuckDB tables so we can run arbitrary spatial-temporal queries and exploratory visualizations.

```mermaid
flowchart TD
    subgraph Sources["External Public Data"]
        LODES["Census LEHD LODES 8<br/>(IL, IN, WI — 2019, 2024)"]
        ACS["Census ACS 5-Year<br/>(B08301, B08302, B08303)"]
        ATUS["BLS ATUS<br/>(Work Shift Duration)"]
        TIGER["Census TIGER/Line<br/>(2020 Blocks, Tracts, Roads)"]
        CHI["Chicago Data Portal<br/>(Traffic Tracker: Regions & Segments)"]
    end

    subgraph Pipeline["Local DuckDB + Python Pipeline (src/chicago_commute)"]
        RAW["data/raw/<br/>Original CSV.gz, ZIP, JSON"]
        INTERIM["data/interim/<br/>Cleaned Parquet + Spatial Joins"]
        MODEL["24h Workday Simulator<br/>(10-min bins: Home / Transit / Work)"]
        CORR["Traffic-Commute Joiner<br/>(Region, H3, Corridor Alignment)"]
        PROC["data/processed/<br/>Analytics-Ready Parquet & DuckDB"]
    end

    subgraph Viz["Exploratory Analysis & Visualization"]
        MARIMO["Marimo Notebooks<br/>(Altair + PyDeck + DuckDB SQL)"]
        WEB["Optional HTML/JS Explorer<br/>(MapLibre GL + deck.gl)"]
    end

    LODES & ACS & ATUS & TIGER & CHI --> RAW
    RAW --> INTERIM
    INTERIM --> MODEL
    INTERIM --> CORR
    MODEL --> CORR
    MODEL & CORR --> PROC
    PROC --> MARIMO
    PROC --> WEB
```

---

## 2. Storage & Compute Layer

* **Engine:** **DuckDB** (in-process SQL + `spatial` extension) paired with **Polars / GeoPandas** for tabular and geometric operations.
* **Format:** Partitioned **Apache Parquet** across three tiers in `data/` (gitignored):
  * `data/raw/` — Immutable downloads directly from Census, BLS, and Chicago Data Portal.
  * `data/interim/` — Typed, filtered, and geocoded Parquet tables (e.g., Chicago-metro LODES OD with lat/lon & H3 indices, cleaned traffic speed observations).
  * `data/processed/` — Modeled 10-minute commuter grids, region-level time series, multi-year diffs, and commute-vs-speed correlation tables.
* **Spatial Domain:** Default study bounding box matches the Greater Chicago commuter shed (~`190 km × 190 km` centered at `41.85°N, -87.75°W`, spanning Cook, DuPage, Lake, Will, Kane, McHenry, Kendall, plus NW Indiana and SE Wisconsin). Traffic-speed correlation focuses on the City of Chicago footprint (29 Traffic Regions + ~1,250 arterial segments).

---

## 3. Core Analytical Models

### A. 24-Hour Workday Commuter Model
LODES provides static home-block (`h_geocode`) → work-block (`w_geocode`) job counts with no timestamps. We synthesize a 144-step (10-minute resolution) workday profile:
1. **Home-tract timing profile:** From ACS 5-year estimates (`B08302` departure time, `B08303` travel time, `B08301` mode & work-from-home share).
2. **Work shift duration:** From BLS ATUS full-time and part-time workday length distributions.
3. **State probabilities per 10-min bin:** For each home tract (and optionally distance band), compute $P(\text{home}, t)$, $P(\text{in\_transit}, t)$, and $P(\text{work}, t)$ by convolving departure time, commute duration, and shift length.
4. **Artifact cleaning:**
   * Filter extreme-distance OD pairs (e.g., >120 km one-way) that represent remote payroll or clerical reporting.
   * Detect and flag/adjust single-block HQ concentration spikes where distributed workforces are reported at one office address.
   * Scale out work-from-home (WFH) share from ACS `B08301` when estimating *physical* commuters (crucial for 2019 vs. 2024 comparisons!).

### B. Multi-Year & Demographic Slicing
Every LODES OD record carries built-in segment counts that are preserved through the pipeline:
* **Years:** `2019` (pre-COVID baseline) vs. `2024` (latest LODES 8; optionally intermediate years `2020–2023`).
* **Earnings (`SE01–SE03`):** ≤$1,250/mo, $1,251–$3,333/mo, >$3,333/mo.
* **Age (`SA01–SA03`):** ≤29, 30–54, ≥55.
* **Industry (`SI01–SI03`):** Goods Producing, Trade/Transportation/Utilities, All Other Services.

### C. Commuter-to-Traffic Speed Correlation
Chicago Traffic Tracker data measures arterial (non-freeway) speeds every 10 minutes via CTA bus GPS traces. We correlate commuter flows with traffic speeds at two complementary granularities:
1. **Region Level (29 Chicago Traffic Regions — Primary):**
   * *Why start here:* Individual half-mile arterial segments are noisy (signals, bus stops, incidents), whereas the 29 regions average across ~2–3 community areas and provide stable 10-minute time series.
   * *Join:* Map LODES home/work blocks and straight-line/corridor pass-through flows into the 29 Traffic Region polygons.
   * *Metrics:* Compare simulated *in-transit* / *inbound-to-work* / *outbound-to-home* commuter flux per region and 10-minute bin against weekday average arterial speed (and speed drop relative to overnight free-flow speed).
2. **Segment / Corridor Level (~1,250 Arterial Segments — Secondary):**
   * *Join:* Aggregate segment speeds along major arterial corridors (e.g., Western Ave, Ashland Ave, Lake Shore / Michigan, Roosevelt, Cicero) by direction (`NB`/`SB`/`EB`/`WB`).
   * *Metrics:* Correlate directional peak-hour speed drops against directional OD commuter demand (using either straight-line corridor buffers or an optional OSM shortest-path routing step).

---

## 4. Visualization Strategy

1. **Primary — Marimo Notebooks (`notebooks/`):**
   * Reactive Python notebooks with DuckDB queries directly over `data/processed/*.parquet`.
   * **Altair** for time-of-day curves, scatter/regression plots (commuter flux vs. speed drop), and 2019 vs. 2024 small multiples.
   * **PyDeck** (`HexagonLayer`, `PolygonLayer`, `PathLayer`, `ArcLayer`) for interactive 2D/3D choropleths, H3 grids, and directional OD arcs with time-of-day sliders.
2. **Secondary — Lightweight HTML/JS (`web/`):**
   * If we want smoother 60fps time-scrubbing or shareable static views, export compact GeoJSON / Arrow / JSON summaries from `data/processed/` and render with **MapLibre GL JS + deck.gl** in a single-file or minimal Vite app.
