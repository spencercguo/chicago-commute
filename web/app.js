/* Chicago Commute & Arterial Traffic Explorer (MapLibre GL JS + deck.gl) */
(() => {
  "use strict";

  const CAMERA_PRESETS = {
    city: { center: [-87.68, 41.865], zoom: 10.7, pitch: 44, bearing: -8 },
    loop: { center: [-87.632, 41.883], zoom: 12.7, pitch: 52, bearing: -14 },
    metro: { center: [-87.82, 41.87], zoom: 8.8, pitch: 36, bearing: 0 },
  };

  const METRIC_OPTIONS = {
    h3: [
      { id: "at_work", label: "Workers At Work (3D)", unit: "workers / hex", binIdx: 0 },
      { id: "net_commuter_delta", label: "Net Commuter Delta", unit: "net workers", binIdx: 1 },
      { id: "transit_wave", label: "Active Transit Wave", unit: "in motion", binIdx: 2 },
    ],
    regions: [
      { id: "drop_pct", label: "Arterial Speed Drop (%)", unit: "% slower" },
      { id: "flux_per_km2", label: "Commuter Flux Density", unit: "commuters / km²" },
      { id: "speed_mph", label: "Arterial Median Speed", unit: "mph" },
    ],
    corridors: [
      { id: "drop_pct", label: "Directional Speed Drop (%)", unit: "% slower" },
      { id: "flux", label: "Directional Commuter Demand", unit: "in motion" },
      { id: "speed_mph", label: "Directional Speed (mph)", unit: "mph" },
    ],
  };

  const MOBILE_BREAKPOINT = 980;
  const isMobileViewport = () => window.innerWidth <= MOBILE_BREAKPOINT;

  const state = {
    mode: "h3",          // 'h3' | 'regions' | 'corridors'
    year: "2024",        // '2026' | '2024' | '2019' | 'diff'
    metric: "at_work",
    timeBin: 48,         // 08:00 AM
    is3D: true,
    playing: false,
    speedMult: 2,
    selectedRegionId: 13,        // Chicago Loop
    selectedCorridor: "Western", // Default corridor
    leftCollapsed: isMobileViewport(),
    rightCollapsed: isMobileViewport(),
    helpOpen: false,
    hoveredInfo: null,   // { object, x, y, mode }
    lastFrameMs: 0,
    frameAcc: 0,
  };

  const data = {
    summary: null,
    h3Cells: null,
    h3Bins: {},       // { "2019": Int32Array, "2024": Int32Array }
    h3Items: [],
    regions: null,
    corridors: null,
  };

  let map = null;
  let overlay = null;

  // ---------- Color Scales ----------
  function lerp(a, b, t) {
    return a + (b - a) * Math.max(0, Math.min(1, t));
  }

  function sampleRamp(stops, t) {
    const clamped = Math.max(0, Math.min(1, t));
    for (let i = 0; i < stops.length - 1; i++) {
      const [t0, c0] = stops[i];
      const [t1, c1] = stops[i + 1];
      if (clamped <= t1) {
        const u = (clamped - t0) / Math.max(t1 - t0, 1e-6);
        return [
          Math.round(lerp(c0[0], c1[0], u)),
          Math.round(lerp(c0[1], c1[1], u)),
          Math.round(lerp(c0[2], c1[2], u)),
          Math.round(lerp(c0[3] ?? 220, c1[3] ?? 220, u)),
        ];
      }
    }
    const last = stops[stops.length - 1][1];
    return [last[0], last[1], last[2], last[3] ?? 220];
  }

  const RAMP_PLASMA = [
    [0.0, [20, 28, 56, 110]],
    [0.25, [59, 82, 169, 185]],
    [0.5, [14, 165, 233, 210]],
    [0.75, [250, 204, 21, 230]],
    [1.0, [244, 63, 94, 245]],
  ];

  const RAMP_CONGESTION = [
    [0.0, [16, 185, 129, 200]],
    [0.35, [132, 204, 22, 210]],
    [0.6, [250, 204, 21, 225]],
    [0.82, [249, 115, 22, 235]],
    [1.0, [239, 68, 68, 248]],
  ];

  const RAMP_DIVERGING = [
    [0.0, [239, 68, 68, 235]],
    [0.32, [249, 115, 22, 205]],
    [0.5, [51, 65, 85, 130]],
    [0.68, [56, 189, 248, 205]],
    [1.0, [52, 211, 153, 238]],
  ];

  // ---------- Formatters ----------
  function formatTime(bin) {
    const mins = bin * 10;
    const hh = Math.floor(mins / 60);
    const mm = mins % 60;
    return `${String(hh).padStart(2, "0")}:${String(mm).padStart(2, "0")}`;
  }

  function timePeriodLabel(bin) {
    if (bin < 30) return "Overnight";
    if (bin < 42) return "Early Commute";
    if (bin <= 54) return "AM Rush";
    if (bin <= 84) return "Midday";
    if (bin < 96) return "Afternoon";
    if (bin <= 108) return "PM Rush";
    if (bin <= 126) return "Evening";
    return "Late Night";
  }

  function fmtInt(n) {
    if (n == null || !Number.isFinite(n)) return "—";
    return Math.round(n).toLocaleString("en-US");
  }

  function fmtNum(n, decimals = 1, suffix = "") {
    if (n == null || !Number.isFinite(n)) return "—";
    return `${n.toFixed(decimals)}${suffix}`;
  }

  function fmtCompact(n) {
    if (n == null || !Number.isFinite(n)) return "—";
    const abs = Math.abs(n);
    const sign = n < 0 ? "-" : "";
    if (abs >= 1e6) return `${sign}${(abs / 1e6).toFixed(2)}M`;
    if (abs >= 1e3) return `${sign}${(abs / 1e3).toFixed(1)}k`;
    return `${sign}${Math.round(abs)}`;
  }

  function fmtSigned(n, suffix = "", decimals = 1) {
    if (n == null || !Number.isFinite(n)) return "—";
    const sign = n > 0 ? "+" : "";
    return `${sign}${n.toFixed(decimals)}${suffix}`;
  }

  function activeYearKey() {
    return state.year === "diff" ? "2024" : state.year;
  }

  function demandYearKey(yrKey = activeYearKey()) {
    return data.summary?.metro_diurnal?.[yrKey] ? yrKey : "2024";
  }

  function vintageLabel(yrKey) {
    return yrKey === "2026" ? "2026* (Jan–Apr)" : yrKey;
  }

  // ---------- Data Access Helpers ----------
  function getH3Value(cellIdx, yearKey, metricId, bin) {
    if (yearKey === "diff") return data.h3Items[cellIdx].diff;
    const meta = METRIC_OPTIONS.h3.find((m) => m.id === metricId) || METRIC_OPTIONS.h3[0];
    const resolvedYr = data.h3Bins[yearKey] ? yearKey : "2024";
    const arr = data.h3Bins[resolvedYr];
    const nCells = data.h3Cells.n_cells;
    return arr[(meta.binIdx * 144 + bin) * nCells + cellIdx];
  }

  function getCorridorLiveMetrics(seg, yearKey, bin) {
    const corr = data.corridors.corridors[seg.street];
    const dirObj = corr?.directions?.[seg.direction];
    if (!dirObj) return { speed: null, drop: null, flux: 0, ff: null };

    if (yearKey === "diff") {
      const d = dirObj.diff || {};
      return {
        speed: d.pm_speed_diff_mph ?? 0,
        drop: d.pm_drop_pt_change ?? 0,
        flux: d.pm_flux_pct ?? 0,
        ff: dirObj.summary?.["2024"]?.freeflow_mph ?? null,
      };
    }

    const diu = dirObj.diurnal?.[yearKey];
    const sum = dirObj.summary?.[yearKey];
    const segStat = seg.stats?.[yearKey];
    const corrDrop = diu?.drop_pct?.[bin];
    const corrSpeed = diu?.speed_mph?.[bin];
    const corrFlux = diu?.flux?.[bin] ?? 0;

    let segDrop = corrDrop;
    let segSpeed = corrSpeed;
    if (segStat && sum) {
      const isAm = bin < 72;
      const localPeakDrop = isAm ? segStat.am_drop : segStat.pm_drop;
      const corrPeakDrop = isAm ? sum.am_drop_pct : sum.pm_drop_pct;
      if (localPeakDrop != null && corrPeakDrop > 2 && corrDrop != null) {
        const ratio = Math.max(0.45, Math.min(1.65, localPeakDrop / corrPeakDrop));
        segDrop = Math.min(70, corrDrop * ratio);
        if (segStat.ff != null) {
          segSpeed = Math.max(4, segStat.ff * (1 - segDrop / 100));
        }
      }
    }

    const segFlux =
      segStat && sum
        ? bin < 72
          ? segStat.am_flux * (corrFlux / Math.max(sum.am_flux, 1))
          : segStat.pm_flux * (corrFlux / Math.max(sum.pm_flux, 1))
        : corrFlux;

    return {
      speed: segSpeed,
      drop: segDrop,
      flux: segFlux,
      ff: segStat?.ff ?? sum?.freeflow_mph ?? null,
    };
  }

  // ---------- Deck.gl Layer Builders ----------
  function buildLayers() {
    const layers = [];
    const { mode, year, metric, timeBin, is3D } = state;

    if (mode === "h3") {
      const isDiff = year === "diff";
      const isDiverging = isDiff || metric === "net_commuter_delta";

      layers.push(
        new deck.PolygonLayer({
          id: "h3-workday-layer",
          data: data.h3Items,
          pickable: true,
          stroked: false,
          filled: true,
          extruded: is3D,
          elevationScale: is3D ? 1 : 0,
          getPolygon: (d) => d.polygon,
          getElevation: (d) => {
            const v = getH3Value(d.idx, year, metric, timeBin);
            if (isDiff) return Math.min(6000, Math.sqrt(Math.abs(v)) * 26);
            if (metric === "net_commuter_delta") return Math.min(6500, Math.sqrt(Math.abs(v)) * 22);
            if (metric === "transit_wave") return Math.min(5500, Math.sqrt(Math.max(0, v)) * 34);
            return Math.min(8000, Math.pow(Math.max(0, v), 0.62) * 8.5);
          },
          getFillColor: (d) => {
            const v = getH3Value(d.idx, year, metric, timeBin);
            if (isDiff) return sampleRamp(RAMP_DIVERGING, 0.5 + Math.tanh(v / 1800) * 0.5);
            if (isDiverging) return sampleRamp(RAMP_DIVERGING, 0.5 + Math.tanh(v / 4500) * 0.5);
            const scale = metric === "transit_wave" ? 1800 : 8500;
            return sampleRamp(RAMP_PLASMA, Math.log1p(Math.max(0, v)) / Math.log1p(scale));
          },
          updateTriggers: {
            getElevation: [year, metric, timeBin, is3D],
            getFillColor: [year, metric, timeBin],
          },
        })
      );
    } else if (mode === "regions") {
      const isDiff = year === "diff";
      layers.push(
        new deck.GeoJsonLayer({
          id: "regions-layer",
          data: data.regions,
          pickable: true,
          stroked: true,
          filled: true,
          extruded: is3D,
          lineWidthMinPixels: 1.5,
          getLineColor: (f) =>
            f.properties.region_id === state.selectedRegionId ? [56, 189, 248, 255] : [148, 163, 184, 150],
          getLineWidth: (f) => (f.properties.region_id === state.selectedRegionId ? 140 : 40),
          getElevation: (f) => {
            if (!is3D) return 0;
            const p = f.properties;
            if (isDiff) return Math.abs(p.diff?.peak_work_pct ?? 0) * 90;
            const diu = p.diurnal?.[year];
            if (!diu) return 0;
            if (metric === "drop_pct") return Math.max(0, (diu.drop_pct?.[timeBin] ?? 0) * 65);
            if (metric === "flux_per_km2") return Math.sqrt(Math.max(0, diu.flux_per_km2?.[timeBin] ?? 0)) * 28;
            return Math.max(0, (diu.speed_mph?.[timeBin] ?? 0) * 55);
          },
          getFillColor: (f) => {
            const p = f.properties;
            if (isDiff) return sampleRamp(RAMP_DIVERGING, 0.5 + Math.tanh((p.diff?.peak_work_pct ?? 0) / 16) * 0.5);
            const diu = p.diurnal?.[year];
            if (!diu) return [51, 65, 85, 120];
            if (metric === "drop_pct") return sampleRamp(RAMP_CONGESTION, (diu.drop_pct?.[timeBin] ?? 0) / 42);
            if (metric === "flux_per_km2") return sampleRamp(RAMP_PLASMA, Math.log1p(diu.flux_per_km2?.[timeBin] ?? 0) / Math.log1p(4500));
            return sampleRamp(RAMP_CONGESTION, 1 - ((diu.speed_mph?.[timeBin] ?? 20) - 10) / 22);
          },
          onClick: (info) => {
            if (info.object) {
              state.selectedRegionId = info.object.properties.region_id;
              document.getElementById("region-select").value = String(state.selectedRegionId);
              renderAll();
            }
          },
          updateTriggers: {
            getFillColor: [year, metric, timeBin],
            getElevation: [year, metric, timeBin, is3D],
            getLineColor: [state.selectedRegionId],
            getLineWidth: [state.selectedRegionId],
          },
        })
      );
    } else if (mode === "corridors") {
      const isDiff = year === "diff";
      layers.push(
        new deck.GeoJsonLayer({
          id: "corridors-bg-regions",
          data: data.regions,
          pickable: false,
          stroked: true,
          filled: false,
          lineWidthMinPixels: 1,
          getLineColor: [100, 116, 139, 55],
        })
      );

      layers.push(
        new deck.PathLayer({
          id: "corridors-segments-layer",
          data: data.corridors.segments,
          pickable: true,
          widthUnits: "meters",
          widthMinPixels: 3,
          widthMaxPixels: 14,
          capRounded: true,
          getPath: (d) => d.path,
          getWidth: (d) => {
            const m = getCorridorLiveMetrics(d, year, timeBin);
            const selectedBoost = d.street === state.selectedCorridor ? 1.55 : 0.95;
            if (isDiff) return 110 * selectedBoost;
            return (70 + Math.min(180, Math.sqrt(Math.max(0, m.flux)) * 2.2)) * selectedBoost;
          },
          getColor: (d) => {
            const m = getCorridorLiveMetrics(d, year, timeBin);
            const alphaScale = d.street === state.selectedCorridor ? 1.0 : 0.82;
            let col;
            if (isDiff) {
              col = sampleRamp(RAMP_DIVERGING, 0.5 + Math.tanh((m.speed ?? 0) / 3.0) * 0.5);
            } else if (metric === "drop_pct") {
              col = sampleRamp(RAMP_CONGESTION, (m.drop ?? 0) / 40);
            } else if (metric === "flux") {
              col = sampleRamp(RAMP_PLASMA, Math.log1p(Math.max(0, m.flux)) / Math.log1p(6500));
            } else {
              col = sampleRamp(RAMP_CONGESTION, 1 - ((m.speed ?? 20) - 10) / 24);
            }
            return [col[0], col[1], col[2], Math.round(col[3] * alphaScale)];
          },
          onClick: (info) => {
            if (info.object) {
              state.selectedCorridor = info.object.street;
              document.getElementById("corridor-select").value = state.selectedCorridor;
              renderAll();
            }
          },
          updateTriggers: {
            getColor: [year, metric, timeBin, state.selectedCorridor],
            getWidth: [year, metric, timeBin, state.selectedCorridor],
          },
        })
      );
    }

    return layers;
  }

  // ---------- Hover Tooltip ----------
  function handleHover(info) {
    if (info && info.object) {
      state.hoveredInfo = {
        object: info.object,
        x: info.x,
        y: info.y,
        mode: state.mode,
      };
    } else {
      state.hoveredInfo = null;
    }
    renderTooltip();
  }

  function renderTooltip() {
    const el = document.getElementById("tooltip");
    const info = state.hoveredInfo;
    const mobilePanelOpen = isMobileViewport() && (!state.leftCollapsed || !state.rightCollapsed);
    if (!info || !info.object || info.mode !== state.mode || state.helpOpen || mobilePanelOpen) {
      el.style.display = "none";
      return;
    }

    const { mode, year, timeBin } = state;
    let html = "";

    if (mode === "h3") {
      const d = info.object;
      const atWork = year === "diff" ? d.work2024 : getH3Value(d.idx, year, "at_work", timeBin);
      const netDelta = year === "diff" ? d.diff : getH3Value(d.idx, year, "net_commuter_delta", timeBin);
      const wave = year === "diff" ? d.se03Diff : getH3Value(d.idx, year, "transit_wave", timeBin);
      html = `
        <div class="tooltip-title">H3 Cell ${d.id}</div>
        ${
          year === "diff"
            ? `
          <div class="tooltip-row"><span class="tooltip-key">2019 Physical Jobs</span><span class="tooltip-val">${fmtInt(d.work2019)}</span></div>
          <div class="tooltip-row"><span class="tooltip-key">2024 Physical Jobs</span><span class="tooltip-val">${fmtInt(d.work2024)}</span></div>
          <div class="tooltip-row"><span class="tooltip-key">19&rarr;24 Shift</span><span class="tooltip-val ${d.diff >= 0 ? "badge-pos" : "badge-neg"}">${fmtSigned(d.diff, "", 0)}</span></div>
          <div class="tooltip-row"><span class="tooltip-key">High-Wage (SE03)</span><span class="tooltip-val">${fmtSigned(d.se03Diff, "", 0)}</span></div>
        `
            : `
          <div class="tooltip-row"><span class="tooltip-key">At Work (${formatTime(timeBin)})</span><span class="tooltip-val">${fmtInt(atWork)}</span></div>
          <div class="tooltip-row"><span class="tooltip-key">Net Commuter Delta</span><span class="tooltip-val ${netDelta >= 0 ? "badge-pos" : "badge-neg"}">${fmtSigned(netDelta, "", 0)}</span></div>
          <div class="tooltip-row"><span class="tooltip-key">Transit Wave</span><span class="tooltip-val">${fmtInt(wave)}</span></div>
        `
        }
      `;
    } else if (mode === "regions") {
      const p = info.object.properties;
      const yrKey = activeYearKey();
      const diu = p.diurnal?.[yrKey];
      const sum = p.summary?.[yrKey];
      html = `
        <div class="tooltip-title">#${p.region_id} ${p.region}</div>
        ${
          year === "diff" && p.diff
            ? `
          <div class="tooltip-row"><span class="tooltip-key">Peak Work Shift</span><span class="tooltip-val ${p.diff.peak_work_pct >= 0 ? "badge-pos" : "badge-neg"}">${fmtSigned(p.diff.peak_work_pct, "%")}</span></div>
          <div class="tooltip-row"><span class="tooltip-key">PM Speed Change</span><span class="tooltip-val">${fmtSigned(p.diff.pm_speed_diff_mph, " mph", 2)}</span></div>
          <div class="tooltip-row"><span class="tooltip-key">PM Drop Change</span><span class="tooltip-val">${fmtSigned(p.diff.pm_drop_pt_change, " pts")}</span></div>
        `
            : `
          <div class="tooltip-row"><span class="tooltip-key">Speed (${formatTime(timeBin)})</span><span class="tooltip-val">${diu?.speed_mph?.[timeBin] ?? "—"} mph (FF ${sum?.freeflow_mph ?? "—"})</span></div>
          <div class="tooltip-row"><span class="tooltip-key">Speed Drop</span><span class="tooltip-val badge-warn">${diu?.drop_pct?.[timeBin] ?? "—"}%</span></div>
          <div class="tooltip-row"><span class="tooltip-key">Commuter Flux</span><span class="tooltip-val">${fmtInt(diu?.flux?.[timeBin])}</span></div>
          <div class="tooltip-row"><span class="tooltip-key">24h Corr r</span><span class="tooltip-val">${sum?.r_24h ?? "—"} (lag ${sum?.best_lag_min ?? 0}m)</span></div>
        `
        }
      `;
    } else if (mode === "corridors") {
      const seg = info.object;
      const m = getCorridorLiveMetrics(seg, year, timeBin);
      const yrKey = activeYearKey();
      const st = seg.stats?.[yrKey];
      html = `
        <div class="tooltip-title">${seg.street} (${seg.direction})</div>
        <div class="tooltip-row"><span class="tooltip-key">Segment</span><span class="tooltip-val">${seg.from} &rarr; ${seg.to}</span></div>
        ${
          year === "diff"
            ? `
          <div class="tooltip-row"><span class="tooltip-key">PM Speed &Delta;</span><span class="tooltip-val ${m.speed >= 0 ? "badge-pos" : "badge-neg"}">${fmtSigned(m.speed, " mph", 2)}</span></div>
          <div class="tooltip-row"><span class="tooltip-key">PM Drop &Delta;</span><span class="tooltip-val">${fmtSigned(m.drop, " pts")}</span></div>
          <div class="tooltip-row"><span class="tooltip-key">PM Flux &Delta;</span><span class="tooltip-val">${fmtSigned(m.flux, "%")}</span></div>
        `
            : `
          <div class="tooltip-row"><span class="tooltip-key">Speed (${formatTime(timeBin)})</span><span class="tooltip-val">${m.speed != null ? m.speed.toFixed(1) : "—"} mph (FF ${m.ff ?? "—"})</span></div>
          <div class="tooltip-row"><span class="tooltip-key">Speed Drop</span><span class="tooltip-val badge-warn">${m.drop != null ? m.drop.toFixed(1) : "—"}%</span></div>
          <div class="tooltip-row"><span class="tooltip-key">Directional Flux</span><span class="tooltip-val">${fmtInt(m.flux)}</span></div>
          <div class="tooltip-row"><span class="tooltip-key">AM / PM Drop</span><span class="tooltip-val">${st?.am_drop ?? "—"}% / ${st?.pm_drop ?? "—"}%</span></div>
        `
        }
      `;
    }

    el.innerHTML = html;
    el.style.display = "block";
    el.style.left = `${Math.max(10, Math.min(window.innerWidth - 290, info.x + 14))}px`;
    el.style.top = `${Math.max(10, Math.min(window.innerHeight - 150, info.y + 14))}px`;
  }

  // ---------- Legend & KPI Rendering ----------
  function updateLegend() {
    const titleEl = document.getElementById("legend-title");
    const unitEl = document.getElementById("legend-unit");
    const barEl = document.getElementById("legend-bar");
    const ticksEl = document.getElementById("legend-ticks");

    const { mode, year, metric } = state;
    if (year === "diff") {
      titleEl.textContent = mode === "corridors" ? "19→24 PM Speed Δ" : "19→24 Commuter Δ";
      unitEl.textContent = mode === "corridors" ? "mph" : mode === "regions" ? "%" : "jobs/hex";
      barEl.style.background = "linear-gradient(90deg, #ef4444, #f97316, #334155, #38bdf8, #34d399)";
      ticksEl.innerHTML = mode === "corridors"
        ? "<span>-3 mph</span><span>0</span><span>+3 mph</span>"
        : mode === "regions"
          ? "<span>-25%</span><span>0%</span><span>+15%</span>"
          : "<span>-3k</span><span>0</span><span>+3k</span>";
      return;
    }

    const opt = (METRIC_OPTIONS[mode] || []).find((m) => m.id === metric) || METRIC_OPTIONS[mode][0];
    titleEl.textContent = opt.label;
    unitEl.textContent = opt.unit;

    if (mode === "h3" && metric === "net_commuter_delta") {
      barEl.style.background = "linear-gradient(90deg, #ef4444, #f97316, #334155, #38bdf8, #34d399)";
      ticksEl.innerHTML = "<span>-8k Res</span><span>0</span><span>+8k Hub</span>";
    } else if (metric === "drop_pct") {
      barEl.style.background = "linear-gradient(90deg, #10b981, #84cc16, #facc15, #f97316, #ef4444)";
      ticksEl.innerHTML = "<span>0% Free</span><span>20%</span><span>40%+</span>";
    } else if (metric === "speed_mph") {
      barEl.style.background = "linear-gradient(90deg, #ef4444, #f97316, #facc15, #84cc16, #10b981)";
      ticksEl.innerHTML = "<span>10 mph</span><span>20</span><span>32+</span>";
    } else {
      barEl.style.background = "linear-gradient(90deg, #141c38, #3b52a9, #0ea5e9, #facc15, #f43f5e)";
      ticksEl.innerHTML = mode === "h3" ? "<span>25</span><span>500</span><span>10k+</span>" : "<span>Low</span><span>Mid</span><span>Peak</span>";
    }
  }

  function updateKPIsAndDetails() {
    const kpiGrid = document.getElementById("kpi-grid");
    const detailTitle = document.getElementById("detail-title");
    const detailBody = document.getElementById("detail-body");
    const drawerHeading = document.getElementById("drawer-heading");
    const { mode, timeBin } = state;
    const yrKey = activeYearKey();
    const dYrKey = demandYearKey(yrKey);

    const metro = data.summary.metro_diurnal[dYrKey];
    const audit = data.summary.audits[dYrKey]?.clean_output || {};
    const tRep = data.summary.traffic_reports[yrKey] || {};
    const cRep = data.summary.corridor_reports[yrKey] || {};

    if (mode === "h3") {
      drawerHeading.textContent = yrKey === "2026" ? "Metro Pulse (2024 LODES)" : `Metro Pulse (${yrKey})`;
      kpiGrid.innerHTML = `
        <div class="kpi-card">
          <div class="kpi-label">At Work (${formatTime(timeBin)})</div>
          <div class="kpi-value">${fmtCompact(metro.at_work[timeBin])}</div>
          <div class="kpi-sub">physical on-site</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">In Transit</div>
          <div class="kpi-value" style="color: var(--accent-warm)">${fmtCompact(metro.in_transit_total[timeBin])}</div>
          <div class="kpi-sub">AM ${fmtCompact(metro.in_transit_to_work[timeBin])} · PM ${fmtCompact(metro.in_transit_to_home[timeBin])}</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">At Home</div>
          <div class="kpi-value" style="color: var(--accent)">${fmtCompact(metro.all_workers_at_home[timeBin])}</div>
          <div class="kpi-sub">WFH: ${audit.effective_wfh_pct ?? "—"}%</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">Physical Base</div>
          <div class="kpi-value">${fmtCompact(audit.physical_commuters)}</div>
          <div class="kpi-sub">of ${fmtCompact(audit.total_jobs)} jobs</div>
        </div>
      `;

      const highlights = data.summary.diff_summary?.zone_and_earnings_highlights || [];
      const cbdTotal = highlights.find((h) => h.work_zone.startsWith("Central") && h.dimension === "Total");
      const subTotal = highlights.find((h) => h.work_zone.startsWith("Suburban") && h.dimension === "Total");
      const cbdSe03 = highlights.find((h) => h.work_zone.startsWith("Central") && h.segment.startsWith("SE03"));

      detailTitle.textContent = yrKey === "2026" ? "2026* Traffic Vintage Note" : "2019 → 2024 Structural Shift";
      detailBody.innerHTML =
        yrKey === "2026"
          ? `
        <div class="detail-row"><span>H3 Commuter Baseline</span><span class="detail-val">2024 LODES + ACS</span></div>
        <div class="detail-row"><span>2026* Traffic Coverage</span><span class="detail-val badge-pos">Jan–Apr 2026</span></div>
        <div class="detail-row"><span>Feed Deprecation</span><span class="detail-val">Aug 6, 2026 (final Apr 30)</span></div>
        <div class="detail-row"><span>Switch Layer</span><span class="detail-val">Regions / Corridors for 2026*</span></div>
      `
          : `
        <div class="detail-row"><span>Metro WFH Share</span><span class="detail-val">${data.summary.audits["2019"]?.clean_output?.effective_wfh_pct}% &rarr; ${data.summary.audits["2024"]?.clean_output?.effective_wfh_pct}%</span></div>
        <div class="detail-row"><span>CBD Physical Commuters</span><span class="detail-val badge-neg">${cbdTotal ? fmtSigned(cbdTotal.physical_pct, "%") : "—"}</span></div>
        <div class="detail-row"><span>CBD High-Wage (SE03)</span><span class="detail-val badge-neg">${cbdSe03 ? fmtSigned(cbdSe03.physical_pct, "%") : "—"}</span></div>
        <div class="detail-row"><span>Suburban Physical</span><span class="detail-val">${subTotal ? fmtSigned(subTotal.physical_pct, "%") : "—"}</span></div>
      `;
    } else if (mode === "regions") {
      const feat = data.regions.features.find((f) => f.properties.region_id === state.selectedRegionId) || data.regions.features[0];
      const p = feat.properties;
      const sum = p.summary[yrKey] || {};
      const diu = p.diurnal[yrKey] || {};
      drawerHeading.textContent = `Region #${p.region_id} (${vintageLabel(yrKey)})`;
      kpiGrid.innerHTML = `
        <div class="kpi-card">
          <div class="kpi-label">Speed (${formatTime(timeBin)})</div>
          <div class="kpi-value">${diu.speed_mph?.[timeBin] ?? "—"} <span style="font-size:10px">mph</span></div>
          <div class="kpi-sub">Free-flow ${sum.freeflow_mph ?? "—"} mph</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">Speed Drop</div>
          <div class="kpi-value" style="color: var(--accent-hot)">${diu.drop_pct?.[timeBin] ?? "—"}%</div>
          <div class="kpi-sub">AM ${sum.am_drop_pct}% · PM ${sum.pm_drop_pct}%</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">24h Flux-Drop r</div>
          <div class="kpi-value" style="color: var(--accent-green)">${sum.r_24h ?? "—"}</div>
          <div class="kpi-sub">Lag ${sum.best_lag_min >= 0 ? "+" : ""}${sum.best_lag_min}m</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">Active Flux</div>
          <div class="kpi-value" style="color: var(--accent)">${fmtCompact(diu.flux?.[timeBin])}</div>
          <div class="kpi-sub">Transit ${sum.transit_share_pct}%</div>
        </div>
      `;

      const cityR = tRep.citywide_diurnal?.commuter_flux_vs_speed_drop;
      const xsPm = tRep.cross_regional_29?.log_pm_flux_per_km2_vs_pm_speed_drop;
      detailTitle.textContent = p.region;
      detailBody.innerHTML =
        yrKey === "2026" && p.diff_24_26
          ? `
        <div class="detail-row"><span>Coverage (Demand)</span><span class="detail-val">Jan–Apr 2026 (2024 LODES)</span></div>
        <div class="detail-row"><span>Citywide &rho; (Flux vs Drop)</span><span class="detail-val badge-pos">${cityR?.spearman_rho ?? "—"} (+${tRep.citywide_diurnal?.best_citywide_lag?.lag_minutes ?? 0}m)</span></div>
        <div class="detail-row"><span>24&rarr;26 AM Speed &Delta;</span><span class="detail-val">${fmtSigned(p.diff_24_26.am_speed_diff_mph, " mph", 2)}</span></div>
        <div class="detail-row"><span>24&rarr;26 PM Speed &Delta;</span><span class="detail-val">${fmtSigned(p.diff_24_26.pm_speed_diff_mph, " mph", 2)}</span></div>
      `
          : `
        <div class="detail-row"><span>Citywide &rho; (Flux vs Drop)</span><span class="detail-val badge-pos">${cityR?.spearman_rho ?? "—"} (+${tRep.citywide_diurnal?.best_citywide_lag?.lag_minutes ?? 0}m)</span></div>
        <div class="detail-row"><span>29-Region PM r</span><span class="detail-val">${xsPm?.pearson_r ?? "—"}</span></div>
        <div class="detail-row"><span>19&rarr;24 Work Shift</span><span class="detail-val ${(p.diff?.peak_work_pct ?? 0) >= 0 ? "badge-pos" : "badge-neg"}">${fmtSigned(p.diff?.peak_work_pct, "%")}</span></div>
        <div class="detail-row"><span>19&rarr;24 PM Speed &Delta;</span><span class="detail-val">${fmtSigned(p.diff?.pm_speed_diff_mph, " mph", 2)}</span></div>
      `;
    } else if (mode === "corridors") {
      const corr = data.corridors.corridors[state.selectedCorridor] || Object.values(data.corridors.corridors)[0];
      const posD = corr.pos_dir;
      const negD = corr.neg_dir;
      const posObj = corr.directions[posD];
      const negObj = corr.directions[negD];
      const asym = corr.asymmetry?.[yrKey] || {};
      const rev = cRep.directional_reversal_validation || {};

      drawerHeading.textContent = `${corr.street} (${vintageLabel(yrKey)})`;
      kpiGrid.innerHTML = `
        <div class="kpi-card">
          <div class="kpi-label">${posD} (${formatTime(timeBin)})</div>
          <div class="kpi-value" style="color: #38bdf8">${posObj?.diurnal?.[yrKey]?.speed_mph?.[timeBin] ?? "—"} <span style="font-size:10px">mph</span></div>
          <div class="kpi-sub">Drop ${posObj?.diurnal?.[yrKey]?.drop_pct?.[timeBin] ?? "—"}% (r=${posObj?.summary?.[yrKey]?.r_24h ?? "—"})</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">${negD} (${formatTime(timeBin)})</div>
          <div class="kpi-value" style="color: #fb923c">${negObj?.diurnal?.[yrKey]?.speed_mph?.[timeBin] ?? "—"} <span style="font-size:10px">mph</span></div>
          <div class="kpi-sub">Drop ${negObj?.diurnal?.[yrKey]?.drop_pct?.[timeBin] ?? "—"}% (r=${negObj?.summary?.[yrKey]?.r_24h ?? "—"})</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">AM&harr;PM Reversal</div>
          <div class="kpi-value ${asym.reversal_sign_match ? "badge-pos" : "badge-warn"}">${asym.reversal_sign_match ? "Aligned" : "Mixed"}</div>
          <div class="kpi-sub">${rev.corridors_matching_reversal_sign ?? "—"}/${rev.total_corridors ?? "—"} corridors</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">Span</div>
          <div class="kpi-value">${corr.length_km} <span style="font-size:10px">km</span></div>
          <div class="kpi-sub">${corr.n_segments} segments</div>
        </div>
      `;

      const posDiff = yrKey === "2026" ? posObj?.diff_24_26 || {} : posObj?.diff || {};
      const negDiff = yrKey === "2026" ? negObj?.diff_24_26 || {} : negObj?.diff || {};
      const diffLbl = yrKey === "2026" ? "24&rarr;26 PM &Delta;" : "19&rarr;24 PM &Delta;";
      detailTitle.textContent = `${corr.street} Directional Breakdown`;
      detailBody.innerHTML = `
        <div class="detail-row"><span>${posD} AM / PM Drop</span><span class="detail-val">${posObj?.summary?.[yrKey]?.am_drop_pct}% / ${posObj?.summary?.[yrKey]?.pm_drop_pct}%</span></div>
        <div class="detail-row"><span>${negD} AM / PM Drop</span><span class="detail-val">${negObj?.summary?.[yrKey]?.am_drop_pct}% / ${negObj?.summary?.[yrKey]?.pm_drop_pct}%</span></div>
        <div class="detail-row"><span>Flux Swing (${posD}&minus;${negD})</span><span class="detail-val">${fmtSigned(asym.flux_swing, "", 3)}</span></div>
        <div class="detail-row"><span>${diffLbl} (${posD}/${negD})</span><span class="detail-val">${fmtSigned(posDiff.pm_speed_diff_mph, "", 1)} / ${fmtSigned(negDiff.pm_speed_diff_mph, " mph", 1)}</span></div>
      `;
    }
  }

  // ---------- Diurnal Chart Spec Builder ----------
  function buildChartSpec() {
    const { mode } = state;
    const yrKey = activeYearKey();

    if (mode === "h3") {
      const dYrKey = demandYearKey(yrKey);
      const m = data.summary.metro_diurnal[dYrKey];
      const m19 = data.summary.metro_diurnal["2019"];
      const m24 = data.summary.metro_diurnal["2024"];

      const maxV = Math.max(...m24.all_workers_at_home, ...m19.all_workers_at_home) * 1.06;
      const series = [
        { key: "at_work", label: `At Work (${dYrKey})`, axis: "left", color: "#34d399", values: m.at_work, fill: 0.12 },
        { key: "in_transit", label: `In Transit (${dYrKey})`, axis: "left", color: "#fb923c", values: m.in_transit_total, fill: 0.15 },
        { key: "at_home", label: `At Home incl. WFH (${dYrKey})`, axis: "left", color: "#38bdf8", values: m.all_workers_at_home, fill: 0.07 },
      ];
      if (dYrKey === "2024") {
        series.push({ key: "at_work_19", label: "At Work (2019)", axis: "left", color: "#94a3b8", values: m19.at_work, dashed: true });
      }
      return {
        leftAxis: { max: maxV, fmt: (v) => `${(v / 1e6).toFixed(1)}M` },
        rightAxis: null,
        series,
      };
    }

    if (mode === "regions") {
      const feat = data.regions.features.find((f) => f.properties.region_id === state.selectedRegionId) || data.regions.features[0];
      const p = feat.properties;
      const dCur = p.diurnal[yrKey] || p.diurnal["2024"];
      const maxDrop = Math.max(35, ...dCur.drop_pct.filter(Number.isFinite)) * 1.12;
      const maxFlux = Math.max(100, ...dCur.flux.filter(Number.isFinite)) * 1.12;
      return {
        leftAxis: { max: maxDrop, fmt: (v) => `${Math.round(v)}%` },
        rightAxis: { max: maxFlux, fmt: (v) => fmtCompact(v) },
        series: [
          { key: "drop", label: "Speed Drop (%)", axis: "left", color: "#f43f5e", values: dCur.drop_pct, fill: 0.14 },
          { key: "flux", label: "Commuter Flux", axis: "right", color: "#38bdf8", values: dCur.flux, fill: 0.09 },
        ],
      };
    }

    // Corridors mode
    const corr = data.corridors.corridors[state.selectedCorridor] || Object.values(data.corridors.corridors)[0];
    const posD = corr.pos_dir;
    const negD = corr.neg_dir;
    const pDiu = corr.directions[posD]?.diurnal?.[yrKey];
    const nDiu = corr.directions[negD]?.diurnal?.[yrKey];
    const allDrops = [...(pDiu?.drop_pct || []), ...(nDiu?.drop_pct || [])].filter(Number.isFinite);
    const allFlux = [...(pDiu?.flux || []), ...(nDiu?.flux || [])].filter(Number.isFinite);
    const maxDrop = Math.max(30, ...allDrops) * 1.12;
    const maxFlux = Math.max(100, ...allFlux) * 1.12;
    return {
      leftAxis: { max: maxDrop, fmt: (v) => `${Math.round(v)}%` },
      rightAxis: { max: maxFlux, fmt: (v) => fmtCompact(v) },
      series: [
        { key: "p_drop", label: `${posD} Drop %`, axis: "left", color: "#38bdf8", values: pDiu?.drop_pct || [], fill: 0.1 },
        { key: "n_drop", label: `${negD} Drop %`, axis: "left", color: "#fb923c", values: nDiu?.drop_pct || [], fill: 0.1 },
        { key: "p_flux", label: `${posD} Flux`, axis: "right", color: "#7dd3fc", values: pDiu?.flux || [], dashed: true },
        { key: "n_flux", label: `${negD} Flux`, axis: "right", color: "#fdba74", values: nDiu?.flux || [], dashed: true },
      ],
    };
  }

  // ---------- High-DPI Mini Canvas Plotter ----------
  const MINI_CHART_PAD = { l: 38, r: 14, t: 10, b: 20 };

  function renderPlotCanvas(canvas, spec) {
    const ctx = canvas.getContext("2d");
    const dpr = window.devicePixelRatio || 1;
    const cssW = canvas.clientWidth || 320;
    const cssH = canvas.clientHeight || 175;
    if (canvas.width !== Math.round(cssW * dpr) || canvas.height !== Math.round(cssH * dpr)) {
      canvas.width = Math.round(cssW * dpr);
      canvas.height = Math.round(cssH * dpr);
    }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, cssW, cssH);

    const pad = MINI_CHART_PAD;
    const w = cssW - pad.l - pad.r;
    const h = cssH - pad.t - pad.b;
    const xOf = (bin) => pad.l + (bin / 143) * w;

    // Horizontal grid lines + Y-axis labels
    const yTicks = [0, 0.5, 1];
    ctx.font = "10px ui-monospace, Menlo, monospace";
    for (const frac of yTicks) {
      const y = pad.t + h - frac * h;
      ctx.strokeStyle = "rgba(148, 163, 184, 0.11)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(pad.l, y);
      ctx.lineTo(pad.l + w, y);
      ctx.stroke();

      ctx.fillStyle = "#94a3b8";
      ctx.textAlign = "right";
      ctx.fillText(spec.leftAxis.fmt(spec.leftAxis.max * frac), pad.l - 6, y + 3);
    }

    // Vertical time grid lines
    for (let hr = 0; hr <= 24; hr += 4) {
      const bin = Math.min(143, hr * 6);
      const x = xOf(bin);
      ctx.strokeStyle = "rgba(148, 163, 184, 0.12)";
      ctx.beginPath();
      ctx.moveTo(x, pad.t);
      ctx.lineTo(x, pad.t + h);
      ctx.stroke();

      ctx.fillStyle = "#94a3b8";
      ctx.textAlign = "center";
      ctx.fillText(`${String(hr).padStart(2, "0")}`, x, cssH - 6);
    }

    // Plot series
    for (const s of spec.series) {
      const vals = s.values;
      if (!vals || !vals.length) continue;
      const axisObj = s.axis === "right" && spec.rightAxis ? spec.rightAxis : spec.leftAxis;
      const maxVal = Math.max(axisObj.max, 1e-6);

      ctx.save();
      ctx.strokeStyle = s.color;
      ctx.lineWidth = s.dashed ? 1.6 : 2.0;
      if (s.dashed) ctx.setLineDash([5, 4]);
      ctx.beginPath();
      let started = false;
      let lastValidX = pad.l;
      let firstValidX = pad.l;
      for (let i = 0; i < vals.length; i++) {
        const v = vals[i];
        if (v == null || !Number.isFinite(v)) continue;
        const x = xOf(i);
        const y = pad.t + h - (Math.max(0, v) / maxVal) * h;
        if (!started) {
          ctx.moveTo(x, y);
          firstValidX = x;
          started = true;
        } else {
          ctx.lineTo(x, y);
        }
        lastValidX = x;
      }
      ctx.stroke();

      if (s.fill && started) {
        ctx.lineTo(lastValidX, pad.t + h);
        ctx.lineTo(firstValidX, pad.t + h);
        ctx.closePath();
        ctx.globalAlpha = s.fill;
        ctx.fillStyle = s.color;
        ctx.fill();
      }
      ctx.restore();
    }

    // Active playhead line (state.timeBin)
    const px = xOf(state.timeBin);
    ctx.strokeStyle = "rgba(248, 250, 252, 0.85)";
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    ctx.moveTo(px, pad.t);
    ctx.lineTo(px, pad.t + h);
    ctx.stroke();
  }

  function renderLegendHTML(series) {
    return series
      .map(
        (s) =>
          `<span><i class="legend-dot" style="background:${s.color};${s.dashed ? "opacity:0.75;border:1px dashed #fff;" : ""}"></i>${s.label}</span>`
      )
      .join("");
  }

  function drawMiniChart() {
    const spec = buildChartSpec();

    document.getElementById("chart-title").textContent =
      state.mode === "h3"
        ? `Metro 24h States (${demandYearKey()})`
        : state.mode === "regions"
          ? `${(data.regions.features.find((f) => f.properties.region_id === state.selectedRegionId) || data.regions.features[0]).properties.region}`
          : `${state.selectedCorridor} (${vintageLabel(activeYearKey())})`;
    document.getElementById("chart-subtitle").textContent = "Tap chart to jump to any time";
    document.getElementById("chart-legend").innerHTML = renderLegendHTML(spec.series);

    renderPlotCanvas(document.getElementById("diurnal-canvas"), spec);
  }

  function openHelpModal() {
    state.helpOpen = true;
    state.hoveredInfo = null;
    document.getElementById("tooltip").style.display = "none";
    document.getElementById("help-modal").style.display = "flex";
  }

  function closeHelpModal() {
    state.helpOpen = false;
    document.getElementById("help-modal").style.display = "none";
  }

  // ---------- Collapsible Panels (Desktop + Mobile Drawers) ----------
  function syncPanelVisibility() {
    const leftPanel = document.getElementById("panel-left");
    const rightPanel = document.getElementById("panel-right");
    const restoreLeft = document.getElementById("btn-restore-left");
    const restoreRight = document.getElementById("btn-restore-right");

    leftPanel.classList.toggle("collapsed", state.leftCollapsed);
    rightPanel.classList.toggle("collapsed", state.rightCollapsed);

    restoreLeft.style.display = state.leftCollapsed ? "inline-flex" : "none";
    restoreLeft.setAttribute("aria-expanded", String(!state.leftCollapsed));

    restoreRight.style.display = state.rightCollapsed ? "inline-flex" : "none";
    restoreRight.setAttribute("aria-expanded", String(!state.rightCollapsed));

    if (isMobileViewport() && (!state.leftCollapsed || !state.rightCollapsed)) {
      document.getElementById("tooltip").style.display = "none";
    }
  }

  function setPanelCollapsed(side, collapsed) {
    if (side === "left") {
      state.leftCollapsed = collapsed;
      if (!collapsed && isMobileViewport()) {
        state.rightCollapsed = true;
      }
    } else {
      state.rightCollapsed = collapsed;
      if (!collapsed && isMobileViewport()) {
        state.leftCollapsed = true;
      }
    }
    syncPanelVisibility();
    if (!state.rightCollapsed && data.summary) {
      requestAnimationFrame(() => drawMiniChart());
    }
  }

  // ---------- Full Render ----------
  function renderAll() {
    document.getElementById("clock-display").textContent = formatTime(state.timeBin);
    document.getElementById("clock-period").textContent = timePeriodLabel(state.timeBin);
    document.getElementById("time-slider").value = String(state.timeBin);

    updateLegend();
    updateKPIsAndDetails();
    drawMiniChart();
    renderTooltip();

    if (overlay) {
      overlay.setProps({ layers: buildLayers() });
    }
  }

  // ---------- UI Sync & Event Wiring ----------
  function syncMetricDropdown() {
    const sel = document.getElementById("metric-select");
    const opts = METRIC_OPTIONS[state.mode];
    sel.innerHTML = opts.map((o) => `<option value="${o.id}">${o.label}</option>`).join("");
    if (!opts.some((o) => o.id === state.metric)) {
      state.metric = opts[0].id;
    }
    sel.value = state.metric;

    document.getElementById("corridor-filter-section").style.display = state.mode === "corridors" ? "block" : "none";
    document.getElementById("region-filter-section").style.display = state.mode === "regions" ? "block" : "none";
    document.getElementById("metric-section").style.display = state.year === "diff" ? "none" : "block";
  }

  function wireControls() {
    document.querySelectorAll("#mode-tabs .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll("#mode-tabs .seg-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        state.mode = btn.dataset.mode;
        state.hoveredInfo = null;
        syncMetricDropdown();
        renderAll();
      });
    });

    document.querySelectorAll("#year-tabs .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll("#year-tabs .seg-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        state.year = btn.dataset.year;
        syncMetricDropdown();
        renderAll();
      });
    });

    document.getElementById("metric-select").addEventListener("change", (e) => {
      state.metric = e.target.value;
      renderAll();
    });

    document.getElementById("region-select").addEventListener("change", (e) => {
      state.selectedRegionId = Number(e.target.value);
      const feat = data.regions.features.find((f) => f.properties.region_id === state.selectedRegionId);
      if (feat && map) {
        map.easeTo({ center: [feat.properties.center_lon, feat.properties.center_lat], zoom: 11.6, duration: 550 });
      }
      renderAll();
    });

    document.getElementById("corridor-select").addEventListener("change", (e) => {
      state.selectedCorridor = e.target.value;
      renderAll();
    });

    // Camera presets
    document.querySelectorAll("[data-view]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const preset = CAMERA_PRESETS[btn.dataset.view];
        if (preset && map) {
          map.easeTo({
            center: preset.center,
            zoom: preset.zoom,
            pitch: state.is3D ? preset.pitch : 0,
            bearing: state.is3D ? preset.bearing : 0,
            duration: 650,
          });
        }
      });
    });

    // 2D / 3D toggle
    const btn3d = document.getElementById("btn-toggle-3d");
    btn3d.addEventListener("click", () => {
      state.is3D = !state.is3D;
      btn3d.classList.toggle("active", state.is3D);
      btn3d.textContent = state.is3D ? "3D" : "2D";
      if (map) {
        map.easeTo({ pitch: state.is3D ? 44 : 0, bearing: state.is3D ? -8 : 0, duration: 450 });
      }
      renderAll();
    });

    // Collapsible left & right drawers
    document.getElementById("btn-collapse-left")?.addEventListener("click", () => setPanelCollapsed("left", true));
    document.getElementById("btn-restore-left")?.addEventListener("click", () => setPanelCollapsed("left", false));
    document.getElementById("btn-collapse-right")?.addEventListener("click", () => setPanelCollapsed("right", true));
    document.getElementById("btn-restore-right")?.addEventListener("click", () => setPanelCollapsed("right", false));
    document.getElementById("map")?.addEventListener("pointerdown", () => {
      if (isMobileViewport() && (!state.leftCollapsed || !state.rightCollapsed)) {
        state.leftCollapsed = true;
        state.rightCollapsed = true;
        syncPanelVisibility();
      }
    });
    syncPanelVisibility();

    // Help / Documentation modal
    document.getElementById("btn-help").addEventListener("click", openHelpModal);
    document.getElementById("btn-close-help").addEventListener("click", closeHelpModal);
    document.getElementById("help-modal").addEventListener("click", (e) => {
      if (e.target.id === "help-modal") closeHelpModal();
    });
    document.querySelectorAll("#doc-tabs .doc-tab").forEach((tab) => {
      tab.addEventListener("click", () => {
        document.querySelectorAll("#doc-tabs .doc-tab").forEach((t) => t.classList.remove("active"));
        document.querySelectorAll(".doc-pane").forEach((p) => p.classList.remove("active"));
        tab.classList.add("active");
        document.querySelector(`.doc-pane[data-pane="${tab.dataset.doctab}"]`)?.classList.add("active");
      });
    });

    // Click/tap on mini diurnal chart to seek time
    const miniCanvas = document.getElementById("diurnal-canvas");
    miniCanvas.addEventListener("click", (e) => {
      const rect = miniCanvas.getBoundingClientRect();
      const x = e.clientX - rect.left;
      const frac = Math.max(0, Math.min(1, (x - MINI_CHART_PAD.l) / Math.max(1, rect.width - MINI_CHART_PAD.l - MINI_CHART_PAD.r)));
      state.timeBin = Math.round(frac * 143);
      renderAll();
    });

    // Scrubber controls
    document.getElementById("time-slider").addEventListener("input", (e) => {
      state.timeBin = Number(e.target.value);
      renderAll();
    });

    document.querySelectorAll("[data-bin]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.timeBin = Number(btn.dataset.bin);
        renderAll();
      });
    });

    const playBtn = document.getElementById("btn-play");
    const togglePlay = () => {
      state.playing = !state.playing;
      playBtn.innerHTML = state.playing ? "&#10074;&#10074;" : "&#9654;";
      state.lastFrameMs = performance.now();
    };
    playBtn.addEventListener("click", togglePlay);

    const speedBtn = document.getElementById("btn-speed");
    const speeds = [1, 2, 4];
    speedBtn.addEventListener("click", () => {
      state.speedMult = speeds[(speeds.indexOf(state.speedMult) + 1) % speeds.length];
      speedBtn.textContent = `${state.speedMult}×`;
    });

    // Keyboard shortcuts
    window.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        if (state.helpOpen) {
          closeHelpModal();
        } else if (isMobileViewport() && (!state.leftCollapsed || !state.rightCollapsed)) {
          state.leftCollapsed = true;
          state.rightCollapsed = true;
          syncPanelVisibility();
        } else if (state.hoveredInfo) {
          state.hoveredInfo = null;
          renderTooltip();
        }
        return;
      }
      if (e.target.tagName === "SELECT" || e.target.tagName === "INPUT") return;
      if (e.key === "?") {
        e.preventDefault();
        state.helpOpen ? closeHelpModal() : openHelpModal();
      } else if (e.code === "Space") {
        e.preventDefault();
        togglePlay();
      } else if (e.code === "ArrowRight") {
        state.timeBin = (state.timeBin + 1) % 144;
        renderAll();
      } else if (e.code === "ArrowLeft") {
        state.timeBin = (state.timeBin + 143) % 144;
        renderAll();
      } else if (e.key === "1" || e.key === "2" || e.key === "3") {
        const modes = ["h3", "regions", "corridors"];
        document.querySelector(`#mode-tabs .seg-btn[data-mode="${modes[Number(e.key) - 1]}"]`)?.click();
      }
    });

    let wasMobile = isMobileViewport();
    window.addEventListener("resize", () => {
      const nowMobile = isMobileViewport();
      if (nowMobile !== wasMobile) {
        wasMobile = nowMobile;
        if (nowMobile && !state.leftCollapsed && !state.rightCollapsed) {
          state.rightCollapsed = true;
        }
        syncPanelVisibility();
      }
      if (data.summary) drawMiniChart();
    });

    // Smooth animation loop
    function tick(now) {
      if (state.playing) {
        const dt = Math.min(100, now - state.lastFrameMs);
        state.lastFrameMs = now;
        state.frameAcc += (dt / 1000) * (4 * state.speedMult);
        if (state.frameAcc >= 1) {
          const step = Math.floor(state.frameAcc);
          state.frameAcc -= step;
          state.timeBin = (state.timeBin + step) % 144;
          renderAll();
        }
      }
      requestAnimationFrame(tick);
    }
    requestAnimationFrame(tick);
  }

  // ---------- Bootstrap ----------
  async function init() {
    const statusEl = document.getElementById("loading-status");
    try {
      statusEl.textContent = "Fetching summary, H3 polygons, regions, and corridors…";
      const [summary, h3Cells, regions, corridors, bin2024, bin2019] = await Promise.all([
        fetch("./data/summary.json").then((r) => r.json()),
        fetch("./data/h3_cells.json").then((r) => r.json()),
        fetch("./data/regions.json").then((r) => r.json()),
        fetch("./data/corridors.json").then((r) => r.json()),
        fetch("./data/h3_2024.bin").then((r) => r.arrayBuffer()),
        fetch("./data/h3_2019.bin").then((r) => r.arrayBuffer()),
      ]);

      data.summary = summary;
      data.h3Cells = h3Cells;
      data.regions = regions;
      data.corridors = corridors;
      data.h3Bins["2024"] = new Int32Array(bin2024);
      data.h3Bins["2019"] = new Int32Array(bin2019);

      const n = h3Cells.n_cells;
      data.h3Items = new Array(n);
      for (let i = 0; i < n; i++) {
        data.h3Items[i] = {
          idx: i,
          id: h3Cells.ids[i],
          lat: h3Cells.lat[i],
          lon: h3Cells.lon[i],
          polygon: h3Cells.polygons[i],
          work2019: h3Cells.work_phys_2019[i],
          work2024: h3Cells.work_phys_2024[i],
          diff: h3Cells.work_phys_diff[i],
          se03Diff: h3Cells.se03_work_phys_diff[i],
        };
      }

      const regSel = document.getElementById("region-select");
      regSel.innerHTML = regions.features
        .map((f) => `<option value="${f.properties.region_id}">#${f.properties.region_id} ${f.properties.region}</option>`)
        .join("");
      regSel.value = String(state.selectedRegionId);

      const corrSel = document.getElementById("corridor-select");
      const corrNames = Object.keys(corridors.corridors).sort();
      corrSel.innerHTML = corrNames
        .map((name) => {
          const c = corridors.corridors[name];
          return `<option value="${name}">${name} (${c.pos_dir} / ${c.neg_dir})</option>`;
        })
        .join("");
      if (corrNames.length) {
        state.selectedCorridor = corrNames.includes("Western") ? "Western" : corrNames[0];
        corrSel.value = state.selectedCorridor;
      }

      statusEl.textContent = "Initializing MapLibre GL + deck.gl canvas…";
      map = new maplibregl.Map({
        container: "map",
        style: "https://basemaps.cartocdn.com/gl/dark-matter-gl-style/style.json",
        center: CAMERA_PRESETS.city.center,
        zoom: CAMERA_PRESETS.city.zoom,
        pitch: CAMERA_PRESETS.city.pitch,
        bearing: CAMERA_PRESETS.city.bearing,
        antialias: true,
      });

      map.addControl(new maplibregl.NavigationControl({ showCompass: true }), "bottom-right");

      overlay = new deck.MapboxOverlay({
        interleaved: false,
        layers: [],
        onHover: handleHover,
      });
      map.addControl(overlay);

      syncMetricDropdown();
      wireControls();

      map.on("load", () => {
        renderAll();
        document.getElementById("loading-overlay").classList.add("hidden");
      });

      setTimeout(() => {
        renderAll();
        document.getElementById("loading-overlay").classList.add("hidden");
      }, 2200);
    } catch (err) {
      console.error(err);
      statusEl.textContent = `Error loading explorer data: ${err.message}. Run 'uv run chicago-commute export-web' first.`;
    }
  }

  init();
})();
