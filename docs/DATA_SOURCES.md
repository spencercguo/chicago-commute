# Data Sources & Catalog

All datasets below are public domain or open government data. Raw downloads are stored in `data/raw/` (gitignored).

---

## 1. Commuter Origin–Destination: Census LEHD LODES 8

* **URL:** `https://lehd.ces.census.gov/data/lodes/LODES8/`
* **License:** Public domain (U.S. Census Bureau)
* **Geography:** 2020 Census Blocks (`h_geocode` = residence block, `w_geocode` = workplace block)
* **States Needed for Chicago Metro:** `il`, `in`, `wi`
* **Files per State & Year (e.g., 2019, 2024):**
  * `od/{st}_od_main_JT00_{year}.csv.gz` — Both home and work in `{st}` (All Jobs; `JT01` for Primary Jobs only).
  * `od/{st}_od_aux_JT00_{year}.csv.gz` — Work in `{st}`, home outside `{st}` (captures IN/WI → IL and IL → IN/WI cross-border commuters).
  * `{st}_xwalk.csv.gz` — Maps 2020 block `tabblk2020` to tract, county, CBSA, and lat/lon (`blklatdd`, `blklondd`).
* **Key Columns:**
  * `S000`: Total jobs
  * `SA01`, `SA02`, `SA03`: Age (≤29, 30–54, ≥55)
  * `SE01`, `SE02`, `SE03`: Monthly earnings (≤$1,250, $1,251–$3,333, >$3,333)
  * `SI01`, `SI02`, `SI03`: Industry (Goods Producing, Trade/Transport/Utilities, All Other Services)
* **Known Caveats:**
  * No military or certain security-sensitive federal jobs.
  * Payroll/HQ reporting bias: some multi-site employers report all staff at one central office block.
  * Does not directly distinguish remote/WFH workers from on-site commuters (must be adjusted using ACS `B08301`).

---

## 2. Commute Timing & Mode: Census ACS 5-Year Estimates

* **Primary (no API key required):** Official Census ACS 5-Year Summary Files on `https://www2.census.gov/programs-surveys/acs/summary_file/`
  * `2024`: Table-based Summary Files (`2024/table-based-SF/data/5YRData/acsdt5y2024-{b08301,b08302,b08303}.dat`)
  * `2019`: Sequence-based Summary Files (`2019/data/5_year_seq_by_state/{State}/Tracts_Block_Groups_Only/`, sequence `0027` contains all three tables `B08301`–`B08303` + `g20195{st}.csv`)
* **Alternative (if `CENSUS_API_KEY` is set):** Census Data API (`https://api.census.gov/data/{year}/acs/acs5`)
* **License:** Public domain (U.S. Census Bureau)
* **Geography:** Census Tract (Cook, DuPage, Lake, Will, Kane, McHenry, Kendall + fringe IL counties; Lake, Porter + fringe IN counties; Kenosha + fringe WI counties)
* **Vintages:** `2019` (2015–2019 5-yr, 2010 tract geographies) and `2024` (2020–2024 5-yr, 2020 tract geographies)
* **Tables:**
  * `B08301` — Means of Transportation to Work (21 cells: includes *Worked from home*, *Drove alone*, *Public transportation*, *Walked/Biked*)
  * `B08302` — Time Leaving Home to Go to Work (15 cells: total + 14 time-of-day bins)
  * `B08303` — Travel Time to Work (13 cells: total + 12 duration bins)

---

## 3. Work Shift Duration: BLS American Time Use Survey (ATUS)

* **URL:** `https://www.bls.gov/tus/`
* **License:** Public domain (U.S. Bureau of Labor Statistics)
* **Use:** Empirical distribution of hours worked on weekdays (full-time vs. part-time) to estimate evening departure times from work.
* **Note:** Can start with published summary tables / parametric distributions for rapid prototyping, then refine with ATUS microdata (`atusact` + `atusresp`).

---

## 4. City of Chicago Traffic Speeds (Chicago Traffic Tracker)

* **Portal:** `https://data.cityofchicago.org/`
* **License:** Open data (City of Chicago)
* **How it's measured:** Real-time and historical congestion estimates on ~300 miles of **arterial (non-freeway)** streets, computed every 10 minutes from CTA bus GPS traces.
* **Verified Chicago Data Portal Dataset IDs:**
  1. **Historical Congestion Estimates by Region — 2018–2026 (`kf7e-cur8`):**
     * Coverage: `2018-03-09` through `2026-04-30` (~10.78M rows across 29 regions, matching both `2019` and `2024` LODES years).
     * Schema: `time`, `region_id`, `region`, `speed` (mph; `0` or `-1` = missing), `bus_count`, `num_reads`, `hour`, `day_of_week`, `month`, `description`, `west`, `east`, `south`, `north`, `record_id`.
     * Predecessor archive (2013–2018): `emtn-qqdi`.
  2. **Traffic Regions Metadata (`t2qc-9pjd`, deprecated live feed):**
     * Contains the 29 region definitions (`_region_id`, `region`, `_description`, `_west`, `_east`, `_south`, `_north`) defining each region's street-grid bounding box.
  3. **Historical Congestion Estimates by Segment:**
     * **2018–2023:** `sxs8-h27x` (covers `2019` LODES baseline)
     * **2024–2026:** `4g9f-3jbs` (covers `2024` LODES comparison)
     * **2011–2018:** `77hq-huss`
     * **Segment metadata & endpoints (deprecated live feed):** `n4j6-wkkf` (and legacy snapshot `5a25-jnzd`)
  4. **Boundaries — Community Areas (`igwz-8jzy`):**
     * Official 77 Community Area polygons (GeoJSON) for city context & overlay.
* **Known Caveats:**
  * Measures **arterial streets only** (excludes expressways like I-90/94, I-290, I-55).
  * Derived from **CTA bus speeds**, which include bus dwell/stop effects and are systematically slower than private car free-flow speeds — best analyzed as **relative speed drop** (e.g., `% below overnight free-flow` or `congestion index`) rather than raw mph.
  * `-1` values indicate insufficient bus GPS probes in that 10-minute window (common overnight and on low-frequency routes).

---

## 5. Reference Geographies: TIGER/Line & City Boundaries

* **Census TIGER/Line (2024):** 2020 Census Tract & Block shapefiles, water bodies, and primary/secondary roads (`https://www.census.gov/geographies/mapping-files/time-series/geo/tiger-line-file.html`).
* **Chicago Traffic Regions & Community Areas:** Boundary GeoJSON from Chicago Data Portal (for exact polygon joins with the 29 Traffic Regions).
