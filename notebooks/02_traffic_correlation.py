import marimo

__generated_with = "0.26.1"
app = marimo.App(width="full", app_title="Chicago Commuter Flux vs. Arterial Traffic Speeds")


@app.cell
def _():
    import json

    import altair as alt
    import duckdb
    import geopandas as gpd
    import marimo as mo
    import pandas as pd
    import pydeck as pdk

    from chicago_commute.config import DATA_INTERIM, DATA_PROCESSED

    return DATA_INTERIM, DATA_PROCESSED, alt, duckdb, gpd, json, mo, pd, pdk


@app.cell
def _(mo):
    mo.md(
        """# Chicago Commuter Demand vs. Arterial Traffic Speeds
Correlating 10-minute modeled commuter flows (**LODES 8 + ACS + ATUS**) against empirical
**City of Chicago Traffic Tracker** arterial speeds (`kf7e-cur8`) across 29 Traffic Regions
for both **2019** (pre-COVID) and **2024** (post-COVID)."""
    )
    return


@app.cell
def _(DATA_PROCESSED, duckdb, mo):
    year_selector = mo.ui.dropdown(
        options={
            "2026* (Jan–Apr, vs 2024 LODES)": 2026,
            "2024 (Post-COVID)": 2024,
            "2019 (Pre-COVID)": 2019,
        },
        value="2024 (Post-COVID)",
        label="Year",
    )
    con_init = duckdb.connect()
    reg_list = con_init.execute(
        f"SELECT DISTINCT region_id, region FROM read_parquet('{DATA_PROCESSED}/region_correlation_summary_2024.parquet') ORDER BY region_id"
    ).df()
    con_init.close()
    region_options = {f"{r.region_id}: {r.region}": int(r.region_id) for r in reg_list.itertuples()}
    region_selector = mo.ui.dropdown(
        options=region_options,
        value="13: Chicago Loop",
        label="Inspect Traffic Region",
    )
    peak_selector = mo.ui.dropdown(
        options={"AM Rush (07:00-09:00)": "am", "PM Rush (16:00-18:00)": "pm"},
        value="PM Rush (16:00-18:00)",
        label="Cross-Sectional Rush Window",
    )
    mo.hstack([year_selector, region_selector, peak_selector], justify="start", gap=1.5)
    return con_init, peak_selector, reg_list, region_options, region_selector, year_selector


@app.cell
def _(DATA_INTERIM, DATA_PROCESSED, duckdb, gpd, json, year_selector):
    yr = year_selector.value
    con = duckdb.connect()
    joined_df = con.execute(
        f"SELECT * FROM read_parquet('{DATA_PROCESSED}/region_commute_traffic_{yr}.parquet') ORDER BY region_id, time_bin"
    ).df()
    summary_df = con.execute(
        f"SELECT * FROM read_parquet('{DATA_PROCESSED}/region_correlation_summary_{yr}.parquet') ORDER BY region_id"
    ).df()
    lag_df = con.execute(
        f"SELECT * FROM read_parquet('{DATA_PROCESSED}/region_lag_analysis_{yr}.parquet') ORDER BY region_id, lag_minutes"
    ).df()
    diff_reg_df = con.execute(
        f"SELECT * FROM read_parquet('{DATA_PROCESSED}/diff_regions_2019_2024.parquet') ORDER BY region_id"
    ).df()
    demo_diff_df = con.execute(
        f"SELECT * FROM read_parquet('{DATA_PROCESSED}/diff_demographics_2019_2024.parquet')"
    ).df()
    con.close()

    report = json.loads((DATA_PROCESSED / f"traffic_correlation_report_{yr}.json").read_text())
    diff_summary = json.loads((DATA_PROCESSED / "diff_summary_2019_2024.json").read_text())
    regions_gdf = gpd.read_parquet(DATA_INTERIM / "chicago_traffic" / "traffic_regions.parquet")
    return (
        con,
        demo_diff_df,
        diff_reg_df,
        diff_summary,
        joined_df,
        lag_df,
        regions_gdf,
        report,
        summary_df,
        yr,
    )


@app.cell
def _(diff_summary, mo, report, yr):
    cw = report["citywide_diurnal"]
    xs = report["cross_regional_29"]
    chg = diff_summary.get("region_change_vs_speed_change", {})
    mo.hstack(
        [
            mo.stat(
                label=f"{yr} Citywide r (Flux vs Speed Drop)",
                value=f"{cw['commuter_flux_vs_speed_drop']['pearson_r']:.3f}",
                caption=f"Spearman ρ={cw['commuter_flux_vs_speed_drop']['spearman_rho']:.3f}",
            ),
            mo.stat(
                label="Best Citywide Rush Lag",
                value=f"{cw['best_citywide_lag']['lag_minutes']:+d} min",
                caption=f"Peak r={cw['best_citywide_lag']['pearson_r']:.3f}",
            ),
            mo.stat(
                label="29-Region AM Cross-Section r",
                value=f"{xs['log_am_flux_per_km2_vs_am_speed_drop']['pearson_r']:.3f}",
                caption="log(AM Flux/km²) vs AM Speed Drop",
            ),
            mo.stat(
                label="29-Region PM Cross-Section r",
                value=f"{xs['log_pm_flux_per_km2_vs_pm_speed_drop']['pearson_r']:.3f}",
                caption="log(PM Flux/km²) vs PM Speed Drop",
            ),
            mo.stat(
                label="2019→2024 Avg PM Speed Change",
                value=f"{chg.get('mean_pm_speed_change_mph', 0.0):+.2f} mph",
                caption=f"AM change: {chg.get('mean_am_speed_change_mph', 0.0):+.2f} mph",
            ),
        ],
        widths="equal",
        gap=1.0,
    )
    return chg, cw, xs


@app.cell
def _(alt, joined_df, lag_df, mo, region_selector, yr):
    rid = region_selector.value
    sub = joined_df[joined_df["region_id"] == rid].copy()
    sub["hour"] = sub["minute_of_day"] / 60.0
    sub["speed_drop_pct_100"] = sub["speed_drop_pct"] * 100.0
    reg_name = sub["region"].iloc[0]

    base = alt.Chart(sub).encode(x=alt.X("hour:Q", title="Hour of Day", scale=alt.Scale(domain=[0, 24])))

    flux_line = base.mark_area(opacity=0.25, color="#3b82f6").encode(
        y=alt.Y("commuter_flux_total:Q", title="Simulated Commuter Flux", axis=alt.Axis(format="~s", titleColor="#3b82f6")),
        tooltip=["hour:Q", alt.Tooltip("commuter_flux_total:Q", format=",.0f")],
    )
    drop_line = base.mark_line(strokeWidth=2.6, color="#ef4444").encode(
        y=alt.Y("speed_drop_pct_100:Q", title="Arterial Speed Drop (% below free-flow)", axis=alt.Axis(titleColor="#ef4444")),
        tooltip=[
            "hour:Q",
            alt.Tooltip("median_speed_mph:Q", format=".1f", title="Median mph"),
            alt.Tooltip("speed_drop_pct_100:Q", format=".1f", title="Drop %"),
        ],
    )
    overlay = (
        alt.layer(flux_line, drop_line)
        .resolve_scale(y="independent")
        .properties(title=f"Diurnal Overlay: {reg_name} ({yr})", height=320, width="container")
    )

    reg_lag = lag_df[lag_df["region_id"] == rid]
    lag_chart = (
        alt.Chart(reg_lag)
        .mark_line(point=True, strokeWidth=2.2, color="#10b981")
        .encode(
            x=alt.X("lag_minutes:Q", title="Lag (min; + = speed drop lags commuter flux)"),
            y=alt.Y("pearson_r:Q", title="Pearson r"),
            tooltip=["lag_minutes:Q", alt.Tooltip("pearson_r:Q", format=".3f"), alt.Tooltip("spearman_rho:Q", format=".3f")],
        )
        .properties(title=f"Cross-Correlation Lag Profile: {reg_name} ({yr})", height=320, width="container")
    )

    mo.hstack([overlay, lag_chart], widths="equal", gap=1.5)
    return base, drop_line, flux_line, lag_chart, overlay, reg_lag, reg_name, rid, sub


@app.cell
def _(alt, mo, peak_selector, regions_gdf, summary_df, yr, pdk):
    pk = peak_selector.value
    flux_col = f"{pk}_flux_per_km2"
    drop_col = f"{pk}_speed_drop_pct"
    speed_col = f"{pk}_median_speed_mph"

    scat_df = summary_df.copy()
    scat_df["drop_pct_100"] = scat_df[drop_col] * 100.0

    scatter = (
        alt.Chart(scat_df)
        .mark_circle(size=120, opacity=0.85)
        .encode(
            x=alt.X(f"{flux_col}:Q", title=f"{pk.upper()} Commuter Flux / km² (log)", scale=alt.Scale(type="log")),
            y=alt.Y("drop_pct_100:Q", title=f"{pk.upper()} Speed Drop (% below overnight free-flow)"),
            color=alt.Color("transit_share_of_flux:Q", title="Transit Share", scale=alt.Scale(scheme="plasma")),
            size=alt.Size("peak_at_work:Q", title="Peak At Work", scale=alt.Scale(range=[60, 500])),
            tooltip=[
                "region:N",
                alt.Tooltip(f"{flux_col}:Q", format=",.0f", title="Flux/km²"),
                alt.Tooltip("drop_pct_100:Q", format=".1f", title="Speed Drop %"),
                alt.Tooltip(f"{speed_col}:Q", format=".1f", title="Median mph"),
                alt.Tooltip("transit_share_of_flux:Q", format=".1%", title="Transit Share"),
            ],
        )
        .properties(title=f"29 Chicago Traffic Regions: {pk.upper()} Commuter Density vs. Speed Drop ({yr})", height=380, width="container")
    )

    # PyDeck choropleth of the 29 Chicago Traffic Regions
    map_gdf = regions_gdf.merge(summary_df[["region_id", drop_col, speed_col, flux_col]], on="region_id")
    max_drop = max(float(map_gdf[drop_col].max()), 0.01)
    features = []
    for r in map_gdf.itertuples():
        norm = min(max(getattr(r, drop_col) / max_drop, 0.0), 1.0)
        coords = [list(r.geometry.exterior.coords)]
        features.append(
            {
                "region": r.region,
                "polygon": coords,
                "drop_pct": f"{getattr(r, drop_col) * 100:.1f}%",
                "speed_mph": f"{getattr(r, speed_col):.1f} mph",
                "flux_km2": f"{getattr(r, flux_col):,.0f}",
                "fill": [int(60 + 195 * norm), int(200 - 150 * norm), int(120 - 90 * norm), 180],
                "elev": float(getattr(r, drop_col) * 8000.0),
            }
        )

    poly_layer = pdk.Layer(
        "PolygonLayer",
        data=features,
        pickable=True,
        stroked=True,
        filled=True,
        extruded=True,
        get_polygon="polygon",
        get_fill_color="fill",
        get_line_color=[240, 240, 240, 180],
        get_elevation="elev",
        line_width_min_pixels=1,
    )
    reg_deck = pdk.Deck(
        layers=[poly_layer],
        initial_view_state=pdk.ViewState(latitude=41.835, longitude=-87.68, zoom=10.1, pitch=42, bearing=-10),
        map_style="https://basemaps.cartocdn.com/gl/dark-matter-gl-style/style.json",
        tooltip={"html": "<b>{region}</b><br/>Speed Drop: {drop_pct}<br/>Median Speed: {speed_mph}<br/>Flux/km²: {flux_km2}"},
    )

    mo.hstack([scatter, mo.iframe(reg_deck.to_html(as_string=True), height="420px")], widths="equal", gap=1.5)
    return drop_col, features, flux_col, map_gdf, max_drop, pk, poly_layer, reg_deck, scat_df, scatter, speed_col


@app.cell
def _(alt, demo_diff_df, diff_reg_df, mo):
    earn = demo_diff_df[demo_diff_df["dimension"] == "Earnings"].copy()
    earn["physical_pct_100"] = earn["physical_pct_change"] * 100.0

    earn_chart = (
        alt.Chart(earn)
        .mark_bar()
        .encode(
            x=alt.X("physical_pct_100:Q", title="2019 → 2024 Change in Physical Commuters (%)"),
            y=alt.Y("segment:N", title="Earnings Tier"),
            color=alt.Color("work_zone:N", title="Workplace Zone"),
            yOffset="work_zone:N",
            tooltip=[
                "work_zone:N",
                "segment:N",
                alt.Tooltip("physical_pct_100:Q", format="+.1f", title="Physical % Chg"),
                alt.Tooltip("total_jobs_pct_change:Q", format="+.1%", title="All Jobs % Chg"),
            ],
        )
        .properties(title="2019 → 2024 Physical Commuter Shift by Earnings Tier & Zone", height=320, width="container")
    )

    reg_chg = diff_reg_df.copy()
    reg_chg["am_flux_chg_100"] = reg_chg["am_flux_pct_change"] * 100.0
    reg_chg["am_drop_chg_100"] = reg_chg["am_drop_pct_pt_change"] * 100.0

    chg_scatter = (
        alt.Chart(reg_chg)
        .mark_circle(size=120, opacity=0.85, color="#f59e0b")
        .encode(
            x=alt.X("am_flux_chg_100:Q", title="2019 → 2024 AM Commuter Flux Change (%)"),
            y=alt.Y("am_drop_chg_100:Q", title="2019 → 2024 AM Congestion Drop Change (pct pts)"),
            tooltip=[
                "region:N",
                alt.Tooltip("am_flux_chg_100:Q", format="+.1f", title="AM Flux % Chg"),
                alt.Tooltip("am_speed_diff_mph:Q", format="+.2f", title="AM Speed Δ (mph)"),
                alt.Tooltip("pm_speed_diff_mph:Q", format="+.2f", title="PM Speed Δ (mph)"),
            ],
        )
        .properties(title="2019 → 2024: Regional Commuter Drop vs. AM Congestion Change", height=320, width="container")
    )

    mo.hstack([earn_chart, chg_scatter], widths="equal", gap=1.5)
    return chg_scatter, earn, earn_chart, reg_chg


if __name__ == "__main__":
    app.run()
