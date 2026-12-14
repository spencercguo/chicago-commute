import marimo

__generated_with = "0.26.1"
app = marimo.App(width="full", app_title="Chicago 24h Commuter Explorer")


@app.cell
def _():
    import json
    from pathlib import Path

    import altair as alt
    import duckdb
    import marimo as mo
    import pandas as pd
    import pydeck as pdk

    from chicago_commute.config import DATA_PROCESSED

    return DATA_PROCESSED, Path, alt, duckdb, json, mo, pd, pdk


@app.cell
def _(mo):
    mo.md(
        """# Chicago Metro 24-Hour Commuter Explorer
Interactive exploration of Census **LEHD LODES 8** (IL/IN/WI) convolved with **ACS 5-Year**
commute timing (`B08301`–`B08303`) and **BLS ATUS** work-shift durations across 144 ten-minute bins."""
    )
    return


@app.cell
def _(mo):
    year_dropdown = mo.ui.dropdown(
        options={"2024 (Post-COVID)": 2024, "2019 (Pre-COVID)": 2019},
        value="2024 (Post-COVID)",
        label="LODES / ACS Vintage",
    )
    time_slider = mo.ui.slider(
        start=0,
        stop=143,
        step=1,
        value=66,  # 11:00 AM peak workday
        label="Time of Day (10-min bin)",
        full_width=True,
    )
    metric_dropdown = mo.ui.dropdown(
        options={
            "Workers At Work": "at_work",
            "Net Commuter Delta (Day - Night)": "net_commuter_delta",
            "Total Workers Present": "total_present",
            "Morning Wave Flux (AM Transit)": "morning_wave_flux",
            "Evening Wave Flux (PM Transit)": "evening_wave_flux",
            "High-Wage (>$3,333/mo) At Work": "se03_at_work",
        },
        value="Workers At Work",
        label="Map Metric (H3 Res-7)",
    )
    viewport_dropdown = mo.ui.dropdown(
        options={"City of Chicago": "city", "Greater Chicago Metro": "metro"},
        value="City of Chicago",
        label="Map Focus",
    )
    mo.hstack([year_dropdown, metric_dropdown, viewport_dropdown], justify="start", gap=1.5)
    return metric_dropdown, time_slider, viewport_dropdown, year_dropdown


@app.cell
def _(mo, time_slider):
    mins = time_slider.value * 10
    hh, mm = divmod(mins, 60)
    time_label = f"{hh:02d}:{mm:02d}"
    mo.vstack([time_slider, mo.md(f"### Selected Time: **{time_label}**")])
    return hh, mins, mm, time_label


@app.cell
def _(DATA_PROCESSED, duckdb, json, year_dropdown):
    yr = year_dropdown.value
    con = duckdb.connect()
    metro_df = con.execute(
        f"SELECT * FROM read_parquet('{DATA_PROCESSED}/metro_diurnal_summary_{yr}.parquet') ORDER BY time_bin"
    ).df()
    metro_2019_df = con.execute(
        f"SELECT * FROM read_parquet('{DATA_PROCESSED}/metro_diurnal_summary_2019.parquet') ORDER BY time_bin"
    ).df()
    metro_2024_df = con.execute(
        f"SELECT * FROM read_parquet('{DATA_PROCESSED}/metro_diurnal_summary_2024.parquet') ORDER BY time_bin"
    ).df()
    audit = json.loads((DATA_PROCESSED / f"lodes_cleaning_audit_{yr}.json").read_text())
    con.close()
    return audit, metro_2019_df, metro_2024_df, metro_df, yr


@app.cell
def _(audit, metro_df, mo, time_label, time_slider, yr):
    row = metro_df.iloc[time_slider.value]
    co = audit["clean_output"]
    mo.hstack(
        [
            mo.stat(label=f"{yr} Total Metro Jobs", value=f"{co['total_jobs']:,.0f}"),
            mo.stat(label="Physical Commuters", value=f"{co['physical_commuters']:,.0f}", caption=f"WFH: {co['effective_wfh_pct']:.1f}%"),
            mo.stat(label=f"At Work ({time_label})", value=f"{row['at_work']:,.0f}"),
            mo.stat(label=f"In Transit ({time_label})", value=f"{row['in_transit_total']:,.0f}", caption=f"→Work: {row['in_transit_to_work']:,.0f} | →Home: {row['in_transit_to_home']:,.0f}"),
            mo.stat(label=f"At Home ({time_label})", value=f"{row['all_workers_at_home']:,.0f}", caption=f"Incl. {row['wfh_at_home']:,.0f} WFH"),
        ],
        widths="equal",
        gap=1.0,
    )
    return co, row


@app.cell
def _(DATA_PROCESSED, duckdb, metric_dropdown, mo, pdk, time_slider, viewport_dropdown, yr):
    con_map = duckdb.connect()
    h3_slice = con_map.execute(
        f"""
        SELECT
            h3_cell,
            cell_lat,
            cell_lon,
            home_physical,
            home_wfh,
            at_work,
            total_present,
            net_commuter_delta,
            morning_wave_flux,
            evening_wave_flux,
            se03_at_work
        FROM read_parquet('{DATA_PROCESSED}/h3_r7_workday_{yr}.parquet')
        WHERE time_bin = {time_slider.value}
        """
    ).df()
    con_map.close()

    metric = metric_dropdown.value
    vals = h3_slice[metric].astype(float)
    abs_p98 = max(float(vals.abs().quantile(0.98)), 1.0)

    if metric == "net_commuter_delta":
        # Diverging color: blue = net daytime outflow (residential), orange/red = net daytime inflow (employment hub)
        norm = (vals / abs_p98).clip(-1.0, 1.0)
        h3_slice["r"] = (norm.clip(0.0, 1.0) * 235 + 20).astype(int)
        h3_slice["g"] = ((1.0 - norm.abs()) * 140 + 40).astype(int)
        h3_slice["b"] = ((-norm).clip(0.0, 1.0) * 235 + 20).astype(int)
        h3_slice["elevation"] = (vals.abs() / abs_p98 * 4500.0).clip(0, 12000)
    else:
        norm = (vals.clip(lower=0.0) / abs_p98).clip(0.0, 1.0)
        h3_slice["r"] = (norm * 255).astype(int)
        h3_slice["g"] = (norm ** 0.7 * 175 + 25).astype(int)
        h3_slice["b"] = ((1.0 - norm) * 180 + 30).astype(int)
        h3_slice["elevation"] = (norm * 5000.0).clip(0, 12000)

    h3_slice["metric_fmt"] = vals.map(lambda v: f"{v:,.0f}")
    plot_df = h3_slice[h3_slice[metric].abs() >= 25.0].copy()

    view = (
        pdk.ViewState(latitude=41.8781, longitude=-87.65, zoom=10.3, pitch=45, bearing=-12)
        if viewport_dropdown.value == "city"
        else pdk.ViewState(latitude=41.85, longitude=-87.75, zoom=8.4, pitch=40, bearing=0)
    )

    layer = pdk.Layer(
        "H3HexagonLayer",
        data=plot_df,
        pickable=True,
        stroked=False,
        filled=True,
        extruded=True,
        get_hexagon="h3_cell",
        get_fill_color="[r, g, b, 210]",
        get_elevation="elevation",
        elevation_scale=1.0,
    )

    deck = pdk.Deck(
        layers=[layer],
        initial_view_state=view,
        map_style="https://basemaps.cartocdn.com/gl/dark-matter-gl-style/style.json",
        tooltip={"html": f"<b>H3 Cell:</b> {{h3_cell}}<br/><b>{metric}:</b> {{metric_fmt}}"},
    )
    mo.iframe(deck.to_html(as_string=True), height="540px")
    return abs_p98, con_map, deck, h3_slice, layer, metric, norm, plot_df, vals, view


@app.cell
def _(alt, metro_2019_df, metro_2024_df, metro_df, mo, pd, time_slider, yr):
    chart_df = metro_df.copy()
    chart_df["hour"] = chart_df["minute_of_day"] / 60.0
    melted = chart_df.melt(
        id_vars=["hour"],
        value_vars=["at_work", "in_transit_to_work", "in_transit_to_home", "physical_at_home", "wfh_at_home"],
        var_name="state",
        value_name="workers",
    )
    label_map = {
        "at_work": "At Work",
        "in_transit_to_work": "In Transit → Work",
        "in_transit_to_home": "In Transit → Home",
        "physical_at_home": "At Home (Commuters)",
        "wfh_at_home": "At Home (WFH)",
    }
    melted["state"] = melted["state"].map(label_map)
    selected_hr = time_slider.value * 10 / 60.0

    state_chart = (
        alt.Chart(melted)
        .mark_line(strokeWidth=2.4)
        .encode(
            x=alt.X("hour:Q", title="Hour of Day", scale=alt.Scale(domain=[0, 24])),
            y=alt.Y("workers:Q", title="Workers", axis=alt.Axis(format="~s")),
            color=alt.Color("state:N", title="Workday State"),
            tooltip=["hour:Q", "state:N", alt.Tooltip("workers:Q", format=",.0f")],
        )
        .properties(title=f"Chicago Metro 24-Hour Workday State Curves ({yr})", height=320, width="container")
    )
    cursor = alt.Chart(pd.DataFrame({"hour": [selected_hr]})).mark_rule(color="crimson", strokeDash=[4, 4], strokeWidth=2).encode(x="hour:Q")

    # 2019 vs 2024 transit wave comparison
    comp = pd.concat(
        [
            metro_2019_df[["minute_of_day", "in_transit_total", "at_work"]].assign(year="2019"),
            metro_2024_df[["minute_of_day", "in_transit_total", "at_work"]].assign(year="2024"),
        ],
        ignore_index=True,
    )
    comp["hour"] = comp["minute_of_day"] / 60.0
    transit_comp = (
        alt.Chart(comp)
        .mark_line(strokeWidth=2.5)
        .encode(
            x=alt.X("hour:Q", title="Hour of Day", scale=alt.Scale(domain=[0, 24])),
            y=alt.Y("in_transit_total:Q", title="Active Commuters In Transit", axis=alt.Axis(format="~s")),
            color=alt.Color("year:N", title="Year"),
            tooltip=["year:N", "hour:Q", alt.Tooltip("in_transit_total:Q", format=",.0f")],
        )
        .properties(title="Pre- vs. Post-COVID Active Commuter Transit Wave (2019 vs. 2024)", height=320, width="container")
    )

    mo.hstack([state_chart + cursor, transit_comp + cursor], widths="equal", gap=1.5)
    return chart_df, comp, cursor, label_map, melted, selected_hr, state_chart, transit_comp


@app.cell
def _(DATA_PROCESSED, alt, audit, duckdb, mo, pd, yr):
    con_hubs = duckdb.connect()
    top_regions = con_hubs.execute(
        f"""
        SELECT
            region_id,
            region,
            MAX(at_work) AS peak_at_work,
            MAX(commuter_flux_total) AS peak_commuter_flux,
            MAX(se03_at_work) / NULLIF(MAX(at_work), 0) AS high_wage_share
        FROM read_parquet('{DATA_PROCESSED}/region_workday_{yr}.parquet')
        GROUP BY region_id, region
        ORDER BY peak_at_work DESC
        LIMIT 12
        """
    ).df()
    con_hubs.close()

    hub_chart = (
        alt.Chart(top_regions)
        .mark_bar()
        .encode(
            x=alt.X("peak_at_work:Q", title="Peak On-Site Workers", axis=alt.Axis(format="~s")),
            y=alt.Y("region:N", sort="-x", title="Chicago Traffic Region"),
            color=alt.Color("high_wage_share:Q", title="High-Wage Share (>$3.3k/mo)", scale=alt.Scale(scheme="viridis")),
            tooltip=[
                "region:N",
                alt.Tooltip("peak_at_work:Q", format=",.0f"),
                alt.Tooltip("peak_commuter_flux:Q", format=",.0f"),
                alt.Tooltip("high_wage_share:Q", format=".1%"),
            ],
        )
        .properties(title=f"Top Chicago Traffic Regions by Peak Workplace Presence ({yr})", height=320, width="container")
    )

    hq_df = pd.DataFrame(audit["top_25_workplace_blocks"][:10])[
        ["w_geocode", "w_county_fips", "w_region_id", "total_jobs", "mean_commute_km", "is_hq_spike_block"]
    ]
    mo.vstack(
        [
            hub_chart,
            mo.md(f"### Top 10 Single-Block Workplace Concentrations — HQ Spike Audit ({yr})"),
            mo.ui.table(hq_df, selection=None),
        ]
    )
    return con_hubs, hq_df, hub_chart, top_regions


if __name__ == "__main__":
    app.run()
