import marimo

__generated_with = "0.26.1"
app = marimo.App(
    width="full",
    app_title="Chicago Directional Arterial Corridors",
)


@app.cell
def _():
    import json
    import math

    import altair as alt
    import duckdb
    import marimo as mo
    import pandas as pd
    import pydeck as pdk

    from chicago_commute.config import DATA_PROCESSED

    return DATA_PROCESSED, alt, duckdb, json, math, mo, pdk


@app.cell
def _(mo):
    mo.md("""
    # Chicago Directional Arterial Corridor Analysis (T-013)
    Segment-level directional analysis across **11 major Chicago arterial corridors** (530 segments from `n4j6-wkkf`),
    correlating directional **LODES 8 + ACS/ATUS** commuter demand against historical **Chicago Traffic Tracker**
    segment speeds (`sxs8-h27x` for 2019; `4g9f-3jbs` for 2024) across 3 seasonally matched clean workweeks.
    """)


@app.cell
def _(DATA_PROCESSED, duckdb, mo):
    year_dropdown = mo.ui.dropdown(
        options={
            "2026* (Jan–Apr, vs 2024 LODES)": 2026,
            "2024 (Post-COVID)": 2024,
            "2019 (Pre-COVID)": 2019,
        },
        value="2024 (Post-COVID)",
        label="Year",
    )
    con_init = duckdb.connect()
    corridors_list = (
        con_init.execute(
            f"SELECT DISTINCT street FROM read_parquet('{DATA_PROCESSED}/corridor_directional_asymmetry_2024.parquet') ORDER BY street"
        )
        .df()["street"]
        .tolist()
    )
    con_init.close()
    corridor_dropdown = mo.ui.dropdown(
        options=corridors_list,
        value="Lake Shore Dr" if "Lake Shore Dr" in corridors_list else corridors_list[0],
        label="Inspect Arterial Corridor",
    )
    peak_dropdown = mo.ui.dropdown(
        options={"PM Rush (16:00-18:00)": "pm", "AM Rush (07:00-09:00)": "am"},
        value="PM Rush (16:00-18:00)",
        label="Map Rush Window",
    )
    mo.hstack([year_dropdown, corridor_dropdown, peak_dropdown], justify="start", gap=1.5)
    return corridor_dropdown, peak_dropdown, year_dropdown


@app.cell
def _(DATA_PROCESSED, duckdb, json, year_dropdown):
    yr = year_dropdown.value
    con = duckdb.connect()
    joined_df = con.execute(
        f"SELECT * FROM read_parquet('{DATA_PROCESSED}/corridor_commute_traffic_{yr}.parquet') ORDER BY street, direction, time_bin"
    ).df()
    summary_df = con.execute(
        f"SELECT * FROM read_parquet('{DATA_PROCESSED}/corridor_correlation_summary_{yr}.parquet') ORDER BY street, direction"
    ).df()
    asym_df = con.execute(
        f"SELECT * FROM read_parquet('{DATA_PROCESSED}/corridor_directional_asymmetry_{yr}.parquet') ORDER BY street"
    ).df()
    seg_df = con.execute(
        f"SELECT * FROM read_parquet('{DATA_PROCESSED}/segment_corridor_summary_{yr}.parquet')"
    ).df()
    diff_df = con.execute(
        f"SELECT * FROM read_parquet('{DATA_PROCESSED}/diff_corridors_2019_2024.parquet') ORDER BY pm_speed_diff_mph"
    ).df()
    con.close()

    report = json.loads((DATA_PROCESSED / f"corridor_analysis_report_{yr}.json").read_text())
    diff_report = json.loads((DATA_PROCESSED / "corridor_diff_report_2019_2024.json").read_text())
    return asym_df, diff_df, diff_report, joined_df, report, seg_df, yr


@app.cell
def _(diff_report, mo, report, yr):
    rev = report["directional_reversal_validation"]
    diu = report["corridor_diurnal_summary"]
    mo.hstack(
        [
            mo.stat(
                label=f"AM↔PM Reversal Match ({yr})",
                value=f"{rev['corridors_matching_reversal_sign']} / {rev['total_corridors']}",
                caption=f"Cross-corridor swing r = {rev['swing_flux_vs_swing_drop_pearson_r']:.3f}",
            ),
            mo.stat(
                label="Median 24h Corridor ρ",
                value=f"{diu['median_rho_24h_flux_vs_drop']:.3f}",
                caption=f"Pearson r = {diu['median_r_24h_flux_vs_drop']:.3f}",
            ),
            mo.stat(
                label="Segments Analyzed",
                value=f"{report['n_segments_with_speeds']:,}",
                caption=f"Across {report['n_corridors']} major corridors",
            ),
            mo.stat(
                label="19→24 Corridor Flux Δ",
                value=f"{diff_report['mean_pm_flux_pct_change']:+.1f}%",
                caption=f"PM drop Δ: {diff_report['mean_pm_drop_pct_pt_change']:+.2f} pts",
            ),
        ],
        widths="equal",
        gap=1.0,
    )


@app.cell
def _(alt, corridor_dropdown, joined_df, mo, yr):
    street = corridor_dropdown.value
    sub = joined_df[joined_df["street"] == street].copy()
    sub["hour"] = sub["minute_of_day"] / 60.0
    sub["speed_drop_pct_100"] = sub["speed_drop_pct"] * 100.0

    drop_chart = (
        alt.Chart(sub)
        .mark_line(strokeWidth=2.4)
        .encode(
            x=alt.X("hour:Q", title="Hour of Day", scale=alt.Scale(domain=[0, 24])),
            y=alt.Y("speed_drop_pct_100:Q", title="Empirical Arterial Speed Drop (%)"),
            color=alt.Color("direction:N", title="Direction"),
            tooltip=["direction:N", alt.Tooltip("hour:Q", format=".1f"), alt.Tooltip("weighted_speed_mph:Q", format=".1f"), alt.Tooltip("speed_drop_pct_100:Q", format=".1f")],
        )
        .properties(width=460, height=260, title=f"{street} ({yr}): Empirical Speed Drop by Direction")
    )

    flux_chart = (
        alt.Chart(sub)
        .mark_line(strokeWidth=2.4, strokeDash=[5, 3])
        .encode(
            x=alt.X("hour:Q", title="Hour of Day", scale=alt.Scale(domain=[0, 24])),
            y=alt.Y("directional_flux:Q", title="Modeled Directional Commuter Flux"),
            color=alt.Color("direction:N", title="Direction"),
            tooltip=["direction:N", alt.Tooltip("hour:Q", format=".1f"), alt.Tooltip("directional_flux:Q", format=",.0f")],
        )
        .properties(width=460, height=260, title=f"{street} ({yr}): Modeled Directional Commuter Demand")
    )
    mo.hstack([drop_chart, flux_chart], gap=1.0)


@app.cell
def _(alt, asym_df, mo, yr):
    plot_asym = asym_df.copy()
    plot_asym["drop_swing_pts"] = plot_asym["drop_directional_swing"] * 100.0
    scatter = (
        alt.Chart(plot_asym)
        .mark_circle(size=120)
        .encode(
            x=alt.X("flux_directional_swing:Q", title="Modeled Commuter Flux Swing (Pos−Neg, AM−PM)"),
            y=alt.Y("drop_swing_pts:Q", title="Empirical Speed Drop Swing (pct pts, AM−PM)"),
            color=alt.Color("reversal_sign_match:N", title="Sign Match", scale=alt.Scale(domain=[True, False], range=["#10b981", "#f43f5e"])),
            tooltip=["street:N", "pos_dir:N", "neg_dir:N", alt.Tooltip("flux_directional_swing:Q", format="+.3f"), alt.Tooltip("drop_swing_pts:Q", format="+.2f")],
        )
    )
    labels = scatter.mark_text(align="left", dx=8, dy=-4, fontSize=11).encode(text="street:N")
    zero_x = alt.Chart(plot_asym).mark_rule(strokeDash=[3, 3], color="gray").encode(x=alt.datum(0))
    zero_y = alt.Chart(plot_asym).mark_rule(strokeDash=[3, 3], color="gray").encode(y=alt.datum(0))
    mo.vstack(
        [
            mo.md(f"## Directional AM↔PM Reversal Validation ({yr})"),
            (zero_x + zero_y + scatter + labels).properties(width=760, height=340),
        ]
    )


@app.cell
def _(math, mo, pdk, peak_dropdown, seg_df, yr):
    win = peak_dropdown.value
    drop_col = f"{win}_speed_drop_pct"
    spd_col = f"{win}_speed_mph"
    flux_col = f"{win}_directional_flux"

    map_rows = []
    for s in seg_df.dropna(subset=[drop_col]).itertuples(index=False):
        dx = float(s.end_lon - s.start_lon)
        dy = float(s.end_lat - s.start_lat)
        norm = max(math.hypot(dx, dy), 1e-9)
        rx = (dy / norm) * 0.00045
        ry = (-dx / norm) * 0.00034
        drop_pct = float(getattr(s, drop_col)) * 100.0
        t = max(0.0, min(1.0, drop_pct / 40.0))
        color = [int(25 + 220 * t), int(200 - 150 * t), int(120 - 90 * t), 225]
        map_rows.append(
            {
                "street": s.street,
                "direction": s.direction,
                "segment": f"{s.from_street} → {s.to_street}",
                "speed_mph": round(float(getattr(s, spd_col)), 1),
                "drop_pct": round(drop_pct, 1),
                "flux": round(float(getattr(s, flux_col)), 0),
                "path": [[s.start_lon + rx, s.start_lat + ry], [s.end_lon + rx, s.end_lat + ry]],
                "color": color,
                "width": max(55.0, min(220.0, 60.0 + math.sqrt(max(0.0, float(getattr(s, flux_col)))) * 2.0)),
            }
        )

    deck_map = pdk.Deck(
        layers=[
            pdk.Layer(
                "PathLayer",
                data=map_rows,
                get_path="path",
                get_color="color",
                get_width="width",
                width_min_pixels=3,
                pickable=True,
            )
        ],
        initial_view_state=pdk.ViewState(latitude=41.865, longitude=-87.68, zoom=10.5, pitch=30),
        tooltip={"text": "{street} ({direction})\n{segment}\nSpeed: {speed_mph} mph (-{drop_pct}%)\nFlux: {flux}"},
    )
    mo.vstack([mo.md(f"## Directional Segment Congestion Map — {win.upper()} Peak ({yr})"), deck_map])


@app.cell
def _(alt, diff_df, mo):
    d_plot = diff_df.copy()
    d_plot["label"] = d_plot["street"] + " (" + d_plot["direction"] + ")"
    bar = (
        alt.Chart(d_plot)
        .mark_bar()
        .encode(
            y=alt.Y("label:N", sort="x", title="Corridor & Direction"),
            x=alt.X("pm_speed_diff_mph:Q", title="2019 → 2024 PM Rush Speed Change (mph)"),
            color=alt.condition(alt.datum.pm_speed_diff_mph >= 0, alt.value("#10b981"), alt.value("#f43f5e")),
            tooltip=["label:N", alt.Tooltip("pm_speed_2019:Q", format=".1f"), alt.Tooltip("pm_speed_2024:Q", format=".1f"), alt.Tooltip("pm_speed_diff_mph:Q", format="+.2f"), alt.Tooltip("pm_flux_pct_change:Q", format="+.1%")],
        )
        .properties(width=720, height=440, title="2019 → 2024 PM Peak Speed Shift Across 22 Directional Corridors")
    )
    mo.vstack([mo.md("## 2019 → 2024 Post-COVID Corridor Shift"), bar])


if __name__ == "__main__":
    app.run()
