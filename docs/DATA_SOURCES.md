# Data Sources & Catalog

All datasets below are public domain or open government data. Raw downloads are stored in `data/raw/` (gitignored), and cleaned/modeled Parquet tables live in `data/interim/` and `data/processed/`.

---

## 1. Commuter Origin–Destination: Census LEHD LODES 8

* **URL:** `https://lehd.ces.census.gov/data/lodes/LODES8/`
* **License:** Public domain (U.S. Census Bureau)
* **Geography:** 2020 Census Blocks (`h_geocode` = residence block, `w_geocode` = workplace block)
* **States Ingested:** `il`, `in`, `wi` (`777k` crosswalk blocks; `4.87M` metro-touching OD pairs in 2024, `4.77M` in 2019)
* **Files per State & Year (`2019`, `2024`):**
  * `od/{st}_od_main_JT00_{year}.csv.gz` — Both home and work in `{st}` (All Jobs).
  * `od/{st}_od_aux_JT00_{year}.csv.gz` — Work in `{st}`, home outside `{st}` (captures IN/WI ↔ IL cross-border commuters).
  * `{st}_xwalk.csv.gz` — Maps 2020 block `tabblk2020` to tract, county, CBSA, and lat/lon (`blklatdd`, `blklondd`).
* **Key Columns:**
  * `S000`: Total jobs
  * `SA01`, `SA02`, `SA03`: Age (`≤29`, `30–54`, `≥55`)
  * `SE01`, `SE02`, `SE03`: Monthly earnings (`≤$1,250`, `$1,251–$3,333`, `>$3,333`)
  * `SI01`, `SI02`, `SI03`: Industry (`Goods Producing`, `Trade/Transport/Utilities`, `All Other Services`)
* **Known Caveats & Mitigations:**
  * Excludes military and certain security-sensitive federal jobs.
  * **Payroll/HQ reporting bias:** Multi-site employers occasionally report distributed staff at one central office block; blocks with `≥ 5,000` jobs are flagged and logged in `lodes_cleaning_audit_{year}.json`.
  * **Distance & WFH artifacts:** One-way commutes `> 120 km` are filtered out, and physical commuter counts are scaled by `(1 - wfh_share)` using ACS `B08301` (`4.22M` physical commuters in 2019 → `3.71M` in 2024).

---

## 2. Commute Timing & Mode: Census ACS 5-Year Estimates

* **Primary (keyless, used by `ingest/acs.py`):** Official Census ACS 5-Year Summary Files on `https://www2.census.gov/programs-surveys/acs/summary_file/`
  * `2024`: Table-based Summary Files (`2024/table-based-SF/data/5YRData/acsdt5y2024-{b08301,b08302,b08303}.dat`) — **2,510** metro tracts.
  * `2019`: Sequence-based Summary Files (`2019/data/5_year_seq_by_state/{State}/Tracts_Block_Groups_Only/`, sequence `0027` + `g20195{st}.csv`) — **2,375** metro tracts.
* **Alternative (optional if `CENSUS_API_KEY` is set):** Census Data API (`https://api.census.gov/data/{year}/acs/acs5`).
* **License:** Public domain (U.S. Census Bureau)
* **Geography:** Census Tracts & Counties across IL (`Cook`, `DuPage`, `Lake`, `Will`, `Kane`, `McHenry`, `Kendall` + 5 fringe counties), IN (`Lake`, `Porter` + 3 fringe counties), and WI (`Kenosha`, `Racine`, `Walworth`).
* **Tables:**
  * `B08301` — Means of Transportation to Work (21 cells: *Worked from home*, *Drove alone*, *Carpooled*, *Public transportation*, *Walked/Biked*).
  * `B08302` — Time Leaving Home to Go to Work (15 cells: total + 14 departure-time bins).
  * `B08303` — Travel Time to Work (13 cells: total + 12 duration bins).

---

## 3. Work Shift Duration: BLS American Time Use Survey (ATUS)

* **URL:** `https://www.bls.gov/tus/`
* **License:** Public domain (U.S. Bureau of Labor Statistics)
* **Implementation (`model/workday.py`):** Parametric weekday workplace-presence PMF calibrated to BLS ATUS weekday workday statistics — `79%` full-time Gaussian ($\mu = 8.6\text{h} = 516\text{m}$, $\sigma = 70\text{m}$, including on-site midday break) + `21%` part-time Gaussian ($\mu = 4.5\text{h} = 270\text{m}$, $\sigma = 80\text{m}$), truncated to `[60, 840]` minutes (overall mean `7.75h`), convolved at exact 1-minute resolution via FFT.

---

## 4. City of Chicago Traffic Speeds (Chicago Traffic Tracker)

* **Portal:** `https://data.cityofchicago.org/`
* **License:** Open data (City of Chicago)
* **How it's measured:** Congestion estimates on ~300 miles of **arterial (non-freeway)** streets, computed every 10 minutes from CTA bus GPS traces.
* **Verified & Ingested Chicago Data Portal Dataset IDs:**
  1. **Historical Congestion Estimates by Region — 2018–2026 (`kf7e-cur8`):**
     * Coverage: `2018-03-09` through `2026-04-30T01:10:21` (~10.78M rows across 29 regions; formally deprecated `2026-08-06`).
     * Schema: `time`, `region_id`, `region`, `speed` (`0` or `-1` = missing), `bus_count`, `num_reads`, `hour`, `day_of_week`, `month`, `description`, `west`, `east`, `south`, `north`, `record_id`.
     * *Ingestion:* Full calendar years `2019` and `2024`, plus partial **`2026` (Jan–Apr 2026; 441,559 valid obs / 307,820 clean weekday obs)**, downloaded month-by-month and filtered to clean non-holiday weekdays and `0 < speed < 80 mph`.
  2. **Traffic Regions Metadata (`t2qc-9pjd`, deprecated live feed):**
     * 29 region bounding-box definitions (`_region_id`, `region`, `_description`, `_west`, `_east`, `_south`, `_north`).
  3. **Historical Congestion Estimates by Segment (`sxs8-h27x` & `4g9f-3jbs`):**
     * **2018–2023 (`sxs8-h27x`):** Used for `2019` baseline (**734,340** valid weekday observations across 549 segments in 11 corridors).
     * **2024–2026 (`4g9f-3jbs`):** Used for `2024` (**748,815** valid weekday observations) and partial **`2026` (Jan–Apr; 838,745 valid weekday observations across 549 segments in 11 corridors)** — `n4j6-wkkf` officially points here as containing all its historical data through `2026-04-30T01:10:21`.
     * Schema (identical across both archives): `time`, `segment_id`, `speed`, `street`, `direction`, `from_street`, `to_street`, `length`, `street_heading`, `bus_count`, `message_count`, `hour`, `day_of_week`, `month`, `start_latitude`, `start_longitude`, `end_latitude`, `end_longitude`.
     * *Sampling Window:* 3 clean non-holiday Mon–Fri workweeks per year (15 weekdays/year) across 11 major corridors (`Western`, `Ashland`, `Cicero`, `Halsted`, `Pulaski`, `Lake Shore Dr`, `Roosevelt`, `North`, `Irving Park`, `Milwaukee`, `Michigan`): `Jul / Sep / Oct` for `2019` & `2024`; `Feb 9–13`, `Mar 16–20`, `Apr 20–24` for `2026`.
  4. **Segment Metadata & Endpoints (`n4j6-wkkf`, deprecated live snapshot):**
     * **1,257** arterial segments with start/end coordinates (`start_lon`, `_lif_lat`, `_lit_lon`, `_lit_lat`), `_direction`, `_fromst`, `_tost`, and `_length` (miles); frozen at `2026-04-30 01:10:21` and deprecated `2026-08-06`.
  5. **Boundaries — Community Areas (`igwz-8jzy`):**
     * Official 77 Community Area polygons (GeoJSON) for city context & overlay.
* **Known Caveats:**
  * Measures **arterial streets only** (excludes expressways like I-90/94, I-290, I-55 — though expressway construction such as the 2024 Kennedy project can spill traffic onto nearby arterials like Lake Shore Dr and Milwaukee Ave).
  * Derived from **CTA bus GPS speeds**, which include stop dwell times and vary by street geometry — analyzed primarily via **relative speed drop %** below overnight free-flow (`01:00–04:00` median, `p95` fallback) per **ADR-005**.
  * **2024 Feed Outage:** Regional archive `kf7e-cur8` has a data outage in April–May 2024, and the `4g9f-3jbs` segment archive begins mid-2024; matching 2019 & 2024 to `Jul / Sep / Oct` avoids seasonal bias.
  * **2026 Partial Year & Deprecation (`c28d-stgw`):** All Traffic Tracker feeds were deprecated on `2026-08-06`, with final speed observations on `2026-04-30 01:10:21` (and overnight `:30` polls omitted between `00:30–04:30` in 2026). Because 2026 LODES/ACS are not yet published, 2026 traffic speeds are paired against the latest **2024 LODES/ACS** commuter demand baseline.
