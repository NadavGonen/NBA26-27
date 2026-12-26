import os
from inspect import signature
import time
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from html import escape
import streamlit as st
import streamlit.components.v1 as components
import pandas as pd
import altair as alt
from espn_api.basketball import League
import plotly.express as px
from matchup_history import tracked_projections, save_finals
from projections import category_winner, category_score, remaining_matchup_periods
from power import calculate_roster_power, standing_rows, CATEGORIES
from records_view import capture_records, render_records_header, render_team_records, render_record_leaderboards, short_name
from matchup_cards import week_picker, matchup_cards
from win_plan import render_win_plan
from roster_analysis import analyze_rosters, render_roster_analysis
from trades import build_trade_model, render_trades
from ui_theme import apply_background
from ml_projections import load_latest, active_model_stamp
from injury_updates import check_injuries, latest_injuries, render_injuries, reported_out_today
from player_records import load_player_records, render_player_records
from forecast_review import save_daily_forecasts, save_white_thomas_forecasts, render_forecast_review


# --- PAGE CONFIG ---
st.set_page_config(page_title="NBA Fantasy Dashboard 2026-27", layout="wide")
apply_background()

LEAGUE_ID = 258148190
YEAR = 2027


def project_matchup(league, box, week, category_totals=None):
    snapshot = st.session_state.get("projection_data", {})
    result = snapshot.get("results", {}).get((week, box.home_team.team_id, box.away_team.team_id))
    if result:
        if category_totals is not None:
            category_totals.update(result["totals"])
        note = "Current totals + scheduled starters + eligible bench replacements."
        for team in (box.home_team, box.away_team):
            budget = snapshot.get("acquisitions", {}).get(team.team_id)
            if budget:
                note += (f" {team.team_name}: {budget['remaining']}/{budget['limit']} adds left,"
                         f" {budget['expected']:.1f} projected for open slots.")
        if result["warnings"]:
            note += " Partial estimate: " + "; ".join(result["warnings"])
        return category_score(result["totals"]["home"], result["totals"]["away"]), note
    if week < int(league.currentMatchupPeriod):
        if category_totals is not None:
            category_totals.update(home=getattr(box, "home_stats", {}), away=getattr(box, "away_stats", {}))
        return (int(box.home_wins), int(box.away_wins)), "Completed matchup: projected equals final result."
    return None, "Projection not loaded. Click Load / Refresh Data."


# ==========================================
# region 1: DATA FETCHING & COMPUTATION
# ==========================================

@contextmanager
def timed(stage):
    start = time.perf_counter()
    try:
        yield
    finally:
        print(f"[dashboard] {stage}: {time.perf_counter() - start:.3f}s", flush=True)


def build_league():
    return st.session_state["league"]


def new_league() -> League:
    espn_s2 = os.getenv("ESPN_S2")
    swid = os.getenv("SWID")

    if espn_s2 and swid:
        return League(league_id=LEAGUE_ID, year=YEAR, espn_s2=espn_s2, swid=swid)
    return League(league_id=LEAGUE_ID, year=YEAR)


@st.cache_data(ttl=120, max_entries=1, show_spinner=False)
def load_league_data():
    # League fetches its teams and rosters in the constructor.
    with timed("ESPN league"):
        league = new_league()

    # 1. שליפת השבוע הנוכחי המדויק
    current_week = getattr(league, "currentMatchupPeriod", 1)

    team_rows = []
    player_rows = []

    for team in league.teams:
        team_rows.append({
            "team_id": getattr(team, "team_id", None),
            "team_name": getattr(team, "team_name", "Unknown"),
            "wins": getattr(team, "wins", 0),
            "losses": getattr(team, "losses", 0),
            "ties": getattr(team, "ties", 0),
            "standing": getattr(team, "standing", 0)
        })

        for player in getattr(team, "roster", []):
            stats = getattr(player, "stats", {})
            fallback = stats.get(f'{league.year}_projected', {}).get('avg') or {}
            season = stats.get(f'{league.year}_total', {}).get('avg') or {}
            avg_stats = {**fallback, **{key: value for key, value in season.items() if value is not None}}

            player_rows.append({
                "team_name": team.team_name,
                "player_name": getattr(player, "name", "Unknown"),
                "position": getattr(player, "position", "N/A"),
                "lineup_slot": getattr(player, "lineupSlot", ""),
                "injury_status": getattr(player, "injuryStatus", "ACTIVE"),
                "PTS": avg_stats.get('PTS', 0.0),
                "REB": avg_stats.get('REB', 0.0),
                "AST": avg_stats.get('AST', 0.0),
                "STL": avg_stats.get('STL', 0.0),
                "BLK": avg_stats.get('BLK', 0.0),
                "3PM": avg_stats.get('3PM', 0.0),
                "FG%": avg_stats.get('FG%', 0.0),
                "FT%": avg_stats.get('FT%', 0.0),
                "TO": avg_stats.get('TO', 0.0),
                "raw_stats": stats
            })

    df_teams = pd.DataFrame(team_rows)
    df_players = pd.DataFrame(player_rows)

    # --- 2. בניית טבלת ניצחונות הקטגוריות השבועית (Week Score Matrix) ---
    score_records = []
    record_rows, record_errors = [], []

    def fetch_week(week):
        with timed(f"ESPN week {week}"):
            return league.box_scores(week)

    # Keep the original week order and isolate failures to the affected week.
    with ThreadPoolExecutor(max_workers=3) as pool:
        weeks = {w: pool.submit(fetch_week, w) for w in range(1, current_week + 1)}
    for w, future in weeks.items():
        try:
            boxes = future.result()
            if w < current_week:
                record_rows.extend(capture_records(w, boxes))
                try:
                    save_finals(league, w, boxes)
                except Exception as error:
                    print(f"[dashboard] Matchup archive week {w}: {error}", flush=True)
            for box in boxes:
                if not hasattr(box.home_team, "team_name") or not hasattr(box.away_team, "team_name"):
                    continue
                score_records.extend(standing_rows(box, w, current_week))
        except Exception as err:
            if w < current_week:
                record_errors.append(w)

    weekly_matchups = pd.DataFrame(score_records, columns=["Week", "Team", "Opponent", "Category Wins", *CATEGORIES])
    if not weekly_matchups.empty:
        df_week_scores = weekly_matchups.pivot(index="Team", columns="Week", values="Category Wins").fillna(0)
        df_week_scores.columns = [f"Week {week}" for week in df_week_scores.columns]
        df_week_scores.index.name = None
        df_week_scores.columns.name = None
    else:
        df_week_scores = pd.DataFrame()

    df_team_scores = calculate_roster_power(league.teams, league.year)

    with timed("projections"):
        projection_data = tracked_projections(league)
    projection_data["records"] = record_rows
    projection_data["record_errors"] = record_errors
    return league, df_teams, weekly_matchups, df_players, df_team_scores, current_week, df_week_scores, projection_data


# מילון צבעים קבוע לכל הקבוצות בליגה
TEAM_COLORS = {
    "Orpaz, Owner of Sachim": "#1f77b4",  # כחול
    "Nadav's Nifty Team": "#ff7f0e",  # כתום
    "Idan- Kendis's P1mp": "#2ca02c",  # ירוק
    "Alon’s Average Heroes": "#e377c2",  # ורוד
    "Eldad's Endless Excuses Team": "#9467bd",  # סגול
    "Ethan's Fat Homeboys": "#8c564b",  # חום
    "Team Galgal": "#17becf",  # טורקיז
    "Amit's Awesome Team": "#7f7f7f"  # אפור
}

if "TEAM_COLORS" not in st.session_state:
    st.session_state["TEAM_COLORS"] = TEAM_COLORS

if "df_teams" not in st.session_state:
    st.session_state["df_teams"] = None
    st.session_state["df_players"] = None
    st.session_state["df_team_scores"] = None
    st.session_state["current_week"] = 1
    st.session_state["df_week_scores"] = None

st.markdown("""
<style>
.dashboard-heading {text-align:center;font-size:clamp(28px,3.5vw,48px);font-weight:800;letter-spacing:-1px;margin:4px 0 22px;}
.st-key-dashboard_refresh {width:580px;max-width:100%;margin:0 auto 18px;}
[data-testid="stTabs"] [data-baseweb="tab-list"] {justify-content:center;gap:12px;border-bottom:none;padding:10px 4px 18px;}
[data-testid="stTabs"] [data-baseweb="tab"] {height:54px;padding:0 30px;border-radius:14px;background:#eef0f3;border:1px solid rgba(128,128,128,.15);transition:background .15s;}
[data-testid="stTabs"] [data-baseweb="tab"] p {font-size:18px;font-weight:650;}
[data-testid="stTabs"] [data-baseweb="tab"]:hover {background:#e2e6eb;}
[data-testid="stTabs"] [data-baseweb="tab"][aria-selected="true"] {background:#26364b;color:#fff;border-color:#26364b;box-shadow:0 3px 10px #00000015;}
[data-testid="stTabs"] [data-baseweb="tab-highlight"], [data-testid="stTabs"] [data-baseweb="tab-border"] {display:none;}
@media(max-width:600px) {[data-testid="stTabs"] [data-baseweb="tab"] {padding:0 17px;}}
</style>
<h1 class="dashboard-heading">NBA Fantasy Dashboard 2026-27</h1>
""", unsafe_allow_html=True)
with st.container(key="dashboard_refresh"):
    identity_column, refresh_column = st.columns([1.2, 1.6], vertical_alignment="bottom")
    with identity_column:
        identity_picker = st.empty()
    with refresh_column:
        refresh_clicked = st.button("Refresh data", icon=":material/refresh:", key="refresh_data", width="stretch")

if refresh_clicked or "league" not in st.session_state or "PTS" not in st.session_state.get("weekly_matchups", {}):
    try:
        if refresh_clicked:
            load_league_data.clear()
        with timed("league snapshot including cache"), st.spinner("Fetching data from ESPN API..."):
            league, df_t, df_m, df_p, df_s, curr_w, df_ws, projection_data = load_league_data()
            if df_t is not None and not df_t.empty:
                df_t["color"] = df_t["team_name"].map(st.session_state["TEAM_COLORS"]).fillna("#333333")
            st.session_state.update(league=league, df_teams=df_t, weekly_matchups=df_m,
                                    df_players=df_p, df_team_scores=df_s, current_week=curr_w,
                                    projection_data=projection_data, df_week_scores=df_ws)
    except Exception as error:
        st.warning(f"Could not load data. Please click 'Refresh data' to retry. Error: {error}")
        if "league" not in st.session_state:
            st.stop()

injury_latest = latest_injuries()

ml_latest = load_latest()
existing_projection = st.session_state.get("projection_data")
if existing_projection:
    try:
        league = build_league()
        expected_model_stamp = active_model_stamp(ml_latest, league)
        expected_injury_stamp = (injury_latest or {}).get("checked_at", "")
        if (existing_projection.get("ml_stamp", "") != expected_model_stamp or
                existing_projection.get("injury_stamp", "") != expected_injury_stamp):
            existing_projection.update(tracked_projections(league))
    except Exception as error:
        st.warning(f"Could not refresh the projection snapshot; previous data preserved. {error}")
# endregion

# region 2: APP TABS & VIEWS

def sync_user_team():
    name = st.session_state["user_team_select"]
    data = st.session_state["df_teams"]
    tid = int(data.loc[data.team_name == name, "team_id"].iloc[0])
    st.session_state["user_team_name"] = name
    st.session_state["user_team_id"] = tid
    st.session_state["roster_team"] = name
    st.session_state["standing_selected_team"] = name
    st.session_state["trade_yours"] = tid
    st.session_state["injury_team_id"] = tid
    st.session_state["records_scope"] = "My team"


identity_data = st.session_state.get("df_teams")
if identity_data is not None and not identity_data.empty:
    identity_names = identity_data.team_name.tolist()
    preferred = next((name for prefix in ("nadav", "alon") for name in identity_names
                      if name.casefold().startswith(prefix)), identity_names[0])
    if st.session_state.get("user_team_select") not in identity_names:
        st.session_state["user_team_select"] = preferred
        sync_user_team()
    elif "user_team_name" not in st.session_state:
        sync_user_team()
    with identity_picker.container():
        identity_label_column, identity_choice_column = st.columns([.7, 1.6], gap="small", vertical_alignment="center")
        with identity_label_column:
            st.markdown('<span style="white-space:nowrap;font-size:18px;font-weight:650;">My team:</span>', unsafe_allow_html=True)
        with identity_choice_column:
            st.selectbox("Your team", identity_names, key="user_team_select", on_change=sync_user_team,
                         label_visibility="collapsed", format_func=short_name)
    identity_color = st.session_state["TEAM_COLORS"].get(st.session_state["user_team_name"], "#26364b")
    rgb = [int(identity_color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    linear_rgb = [value / 12.92 if value <= .04045 else ((value + .055) / 1.055) ** 2.4 for value in rgb]
    luminance = sum(weight * value for weight, value in zip((.2126, .7152, .0722), linear_rgb))
    active_text = "#162131" if luminance > .179 else "#ffffff"
    st.markdown(f'''<style>
.dashboard-heading {{color:{identity_color} !important;}}
.st-key-refresh_data button {{background:{identity_color};color:{active_text};border:0;border-radius:12px;min-height:44px;font-weight:700;box-shadow:0 3px 10px #00000015;}}
.st-key-refresh_data button p {{color:{active_text} !important;background:transparent !important;box-shadow:none !important;font-weight:700;}}
.st-key-refresh_data button:hover {{filter:brightness(.95);}}
[data-testid="stTabs"] [data-baseweb="tab"][aria-selected="true"] {{
    background:{identity_color} !important;border-color:{identity_color} !important;color:{active_text} !important;
}}
[data-testid="stTabs"] [data-baseweb="tab"][aria-selected="true"] p {{color:{active_text} !important;}}
</style>''', unsafe_allow_html=True)

snapshot_to_track = st.session_state.get("projection_data")
if snapshot_to_track:
    try:
        with timed("forecast archive"):
            save_daily_forecasts(snapshot_to_track, LEAGUE_ID, YEAR, int(build_league().current_week))
            save_white_thomas_forecasts(build_league())
    except (OSError, ValueError, KeyError) as error:
        st.warning(f"Forecast history could not be saved: {error}")
# Keep selections when Streamlit removes widgets belonging to hidden tabs.
for key in list(st.session_state):
    if key.startswith(("matchup_choice_", "trade_", "records_", "compare_")) or key in (
        "roster_team", "matchup_week", "review_team", "review_category", "injury_team_id", "injury_player_news"
    ):
        st.session_state[key] = st.session_state[key]

track_tabs = "on_change" in signature(st.tabs).parameters
tab_options = dict(key="dashboard_tab", on_change="rerun") if track_tabs else {}
tabs = st.tabs(["Standing", "Roster", "Matchup", "Trades", "Records", "Injuries", "Forecast accuracy"],
               **tab_options)

# ------------------------------------------
# region SUB-REGION: TAB 0 - STANDINGS
# ------------------------------------------
def wins_chart(df_graph, teams_list, team_colors, end_week, marker=None):
    selection_name = "team_select" if marker is None else "season_select"
    domain_teams = [t for t in teams_list if t in team_colors]
    range_colors = [team_colors[t] for t in domain_teams]

    selection = alt.selection_point(fields=['team_name'], name=selection_name)

    chart = alt.Chart(df_graph).mark_line(point=True).encode(
        x=alt.X('week:Q', title='Week', axis=alt.Axis(labelAngle=0, values=list(range(0, end_week + 1)), format='d'),
                scale=alt.Scale(domain=[0, max(1, end_week)], nice=False, padding=0)),
        y=alt.Y('wins:Q', title='Cumulative Category Wins', scale=alt.Scale(zero=True)),
        color=alt.Color('team_name:N', scale=alt.Scale(domain=domain_teams, range=range_colors),
                        legend=None),
        opacity=alt.condition(selection, alt.value(1.0), alt.value(0.2)),
        strokeWidth=alt.condition(selection, alt.value(4), alt.value(1.5)),
        tooltip=['team_name', 'week', alt.Tooltip('wins:Q', title='Total Cat Wins')]
    ).add_params(selection)
    if marker is not None:
        rule = alt.Chart(pd.DataFrame({"week": [marker]})).mark_rule(
            color="#475569", strokeWidth=2, opacity=0.75).encode(x="week:Q")
        chart = rule + chart
    return chart.properties(height=380, background="#f7f8fa").configure_view(fill="#f7f8fa")


def show_standing():
    st.html("""<style>
.category-win-card {background-color:#f7f8fa;text-align:center;border:1px solid #80808045;border-radius:12px;padding:12px 4px;}
.category-win-card > b {font-size:18px;}
.category-win-card strong {display:block;font-size:30px;line-height:1.3;}
.category-win-card span {font-size:12px;}
.category-win-card:has(.category-win-teams) {display:flex;flex-direction:column;}
.category-win-teams {padding-top:8px;}
.category-win-team {font-size:13px;font-weight:700;overflow-wrap:anywhere;margin:5px 0;}
</style>""")
    if st.session_state.get("df_teams") is not None and not st.session_state["df_teams"].empty:
        df_teams_raw = st.session_state["df_teams"].copy()

        # ניקוי שמות
        df_teams_raw["team_name"] = df_teams_raw["team_name"].astype(str).str.strip()

        # שליפת מילון הצבעים מ-session_state
        team_colors = st.session_state.get("TEAM_COLORS", {})


        # עיגול צבעוני ממורכז
        def make_color_circle(color_hex):
            return f'<div style="display: flex; justify-content: center; align-items: center;"><span style="color:{color_hex}; font-size: 22px; line-height: 1;">●</span></div>'


        df_teams_raw["Color_Hex"] = df_teams_raw["team_name"].map(team_colors).fillna("#333333")
        df_teams_raw["Color"] = df_teams_raw["Color_Hex"].apply(make_color_circle)

        # מיון לפי standing מ-ESPN
        df_sorted = (
            df_teams_raw
            .drop(columns=["team_id", "abbrev", "owner"], errors="ignore")
            .sort_values(by="standing", ascending=True)
            .reset_index(drop=True)
        )

        # הוספת כתר וכדורסל למקום הראשון
        if not df_sorted.empty:
            min_standing = df_sorted["standing"].min()
            max_standing = df_sorted["standing"].max()


            def add_first_place_icon(row):
                display_name = escape(row["team_name"])
                if row["team_name"] == st.session_state.get("user_team_name"):
                    color = team_colors.get(row["team_name"], "#26364b")
                    display_name = f'<span style="color:{color};font-weight:700;">{display_name}</span>'
                if row["standing"] == min_standing:
                    return f"{display_name} 👑 🏀"
                if row["standing"] == max_standing:
                    poop_icon = (
                        '<svg xmlns="http://www.w3.org/2000/svg" width="25" height="25" viewBox="0 0 32 32" '
                        'style="vertical-align:middle;" role="img" aria-label="Last place">'
                        '<path fill="#8b5435" d="M11 12C8 9 14 8 13 3c6 1 8 5 6 8 6-1 9 4 6 7 7 1 8 11 1 11H6c-7 0-6-10 1-11-3-3-1-6 4-6Z"/>'
                        '<path fill="#a86b43" d="M11 12h9c4 0 5 3 2 4H9c-3-1-2-4 2-4ZM7 19h18c4 0 5 4 1 5H6c-3-1-3-4 1-5Z"/>'
                        '<ellipse cx="12" cy="19" rx="3" ry="3.5" fill="white"/>'
                        '<ellipse cx="21" cy="19" rx="3" ry="3.5" fill="white"/>'
                        '<circle cx="12.5" cy="19.5" r="1.4" fill="#30231d"/>'
                        '<circle cx="20.5" cy="19.5" r="1.4" fill="#30231d"/>'
                        '<path d="M12 25q4 4 8 0" fill="none" stroke="#30231d" stroke-width="1.8" stroke-linecap="round"/></svg>'
                    )
                    return f"{display_name} {poop_icon}"
                return display_name


            df_sorted["team_name"] = df_sorted.apply(add_first_place_icon, axis=1)

        # סדר העמודות ושינוי שמות
        cols_order = ["team_name", "wins", "losses", "ties", "Color"]
        df_display = df_sorted[[col for col in cols_order if col in df_sorted.columns]].copy()
        df_display = df_display.rename(columns={
            "team_name": "Team",
            "wins": "Wins",
            "losses": "Losses",
            "ties": "Ties"
        })

        # מרכוז מלא של הטבלה
        styled_df = (
            df_display.style
            .hide(axis="index")
            .set_table_styles([
                {'selector': 'th',
                 'props': [('text-align', 'center !important'), ('vertical-align', 'middle !important'),
                           ('font-weight', 'bold')]},
                {'selector': 'td',
                 'props': [('text-align', 'center !important'), ('vertical-align', 'middle !important')]}
            ])
        )

        teams_list = df_teams_raw["team_name"].unique().tolist()

        # חלוקה לעמודות
        col_left, col_right = st.columns([1.3, 3], gap="small")

        with col_left:
            st.markdown("<h3 style='text-align: center;'>Teams Table Regular Season</h3>", unsafe_allow_html=True)
            st.write(styled_df.to_html(escape=False), unsafe_allow_html=True)

        selected_from_chart = None

        with col_right:
            st.markdown("<h3 style='text-align: center;'>Weekly Wins Progression</h3>",
                        unsafe_allow_html=True)

            df_week_scores = st.session_state.get("df_week_scores")
            curr_w = st.session_state.get("current_week", 1)

            if df_week_scores is not None and not df_week_scores.empty:
                try:
                    history_records = []
                    for t in teams_list:
                        history_records.append({"team_name": t, "week": 0, "weekly_cat_wins": 0})

                    for team_name in df_week_scores.index:
                        for col in df_week_scores.columns:
                            week_num = int(col.replace("Week ", "").strip())
                            cat_wins = float(df_week_scores.loc[team_name, col])
                            history_records.append({
                                "team_name": team_name,
                                "week": week_num,
                                "weekly_cat_wins": cat_wins
                            })

                    df_graph = pd.DataFrame(history_records)

                    if not df_graph.empty:
                        df_graph = df_graph.sort_values(['team_name', 'week'])
                        df_graph['wins'] = df_graph.groupby('team_name')['weekly_cat_wins'].cumsum()

                        chart = wins_chart(df_graph, teams_list, team_colors, curr_w)
                        event = st.altair_chart(chart, width="stretch", on_select="rerun",
                                               key=f"standing_history_{st.session_state.get('user_team_id', '')}")

                        if event and "selection" in event and "team_select" in event["selection"]:
                            points = event["selection"]["team_select"]
                            if points and len(points) > 0:
                                selected_from_chart = points[0].get("team_name")

                except Exception as e:
                    st.error(f"Could not build graph: {e}")
            else:
                st.info("Please click 'Load / Refresh Data' to display the graph.")

        # ----------------------------------------------------
        # 🎯 פירוט 9 הקטגוריות לגובה (רק לפי לחיצה בגרף)
        # ----------------------------------------------------
        st.divider()
        selected_team = selected_from_chart if selected_from_chart in teams_list else st.session_state.get("standing_selected_team", teams_list[0])
        st.session_state["standing_selected_team"] = selected_team
        team_hex = team_colors.get(selected_team, "#1f77b4")
        st.markdown(f'<h2 style="text-align:center;color:{team_hex};">{escape(selected_team)}</h2>', unsafe_allow_html=True)
        df_cat_scores = st.session_state.get("df_team_scores")
        if (df_cat_scores is not None and "power_score" in df_cat_scores
                and selected_team in df_cat_scores.team_name.values):
            categories = ["PTS", "REB", "AST", "STL", "BLK", "3PM", "FG%", "FT%", "TO"]
            df_cat_scores = df_cat_scores.copy()
            selected = df_cat_scores[df_cat_scores.team_name == selected_team].iloc[0]
            n = len(df_cat_scores)
            ordered = sorted(categories, key=lambda cat: selected[f"{cat}_rank"])
            category_data = pd.DataFrame([{
                "Category": cat, "Rank": int(selected[f"{cat}_rank"]),
                "Label": f"{int(selected[f'{cat}_rank'])} / {n}",
                "Strength": round(float(selected[cat]) * 100, 1),
                "Color": "#a6a6a6" if selected[f"{cat}_color"] == "#6c757d" else selected[f"{cat}_color"]} for cat in ordered])
            category_column, power_column = st.columns(2, gap="small")
            chart_height = max(440, n * 44 + 70)
            chart_layout = dict(
                height=chart_height, showlegend=False, bargap=0.28,
                font=dict(size=13), paper_bgcolor="#f7f8fa",
                plot_bgcolor="#f7f8fa",
            )
            with category_column:
                st.markdown('<h3 style="text-align:right;font-size:24px;margin-bottom:12px;padding-right:60px;">Category strengths</h3>', unsafe_allow_html=True)
                category_fig = px.bar(category_data, x="Strength", y="Category", orientation="h", text="Label",
                                      category_orders={"Category": ordered},
                                      labels={"Strength": "Relative category strength (0-100)"},
                                      hover_data={"Rank": True, "Label": False, "Color": False})
                category_fig.update_traces(marker_color=category_data.Color.tolist(), textposition="outside", cliponaxis=False, width=0.72)
                category_fig.update_layout(**chart_layout, xaxis_range=[110, 0],
                                           margin=dict(l=55, r=45, t=15, b=65))
                category_fig.update_yaxes(side="right", title=None, tickfont_size=13, automargin=False)
                category_fig.update_yaxes(categoryorder="array", categoryarray=ordered,
                                         autorange=False, range=[max(9, n) - 0.5, -0.5])
                category_fig.update_xaxes(visible=False)
                st.plotly_chart(category_fig, width="stretch", config={"displayModeBar": False})
            with power_column:
                st.markdown('<h3 style="text-align:left;font-size:24px;margin-bottom:12px;padding-left:60px;">Overall league power</h3>', unsafe_allow_html=True)
                league_data = df_cat_scores.sort_values("power_score", ascending=False).copy()
                league_data["Color"] = league_data.team_name.map(lambda name: team_hex if name == selected_team else "#a6a6a6")
                league_data["Label"] = league_data.apply(lambda row: f"#{int(row.power_rank)} | {row.power_score:.1f}", axis=1)
                league_fig = px.bar(league_data, x="power_score", y="team_name", orientation="h", text="Label",
                                    category_orders={"team_name": league_data.team_name.tolist()},
                                    labels={"power_score": "Power (0-100)", "team_name": ""}, hover_data=["power_rank"])
                league_fig.update_traces(marker_color=league_data.Color.tolist(), textposition="outside", cliponaxis=False, width=0.72)
                league_fig.update_layout(**chart_layout, xaxis_range=[0, 110],
                                         margin=dict(l=45, r=55, t=15, b=65))
                short_names = [short_name(name) for name in league_data.team_name]
                league_fig.update_yaxes(title=None, tickfont_size=13, automargin=False,
                                        tickmode="array", tickvals=league_data.team_name.tolist(),
                                        ticktext=short_names)
                league_fig.update_yaxes(categoryorder="array", categoryarray=league_data.team_name.tolist(),
                                       autorange=False, range=[max(9, n) - 0.5, -0.5])
                league_fig.update_xaxes(visible=False)
                st.plotly_chart(league_fig, width="stretch", config={"displayModeBar": False})
        else:
            st.info("Refresh data to calculate power ratings from player averages.")

        matchups = st.session_state.get("weekly_matchups")
        weekly_wins = (matchups.loc[matchups["Team"] == selected_team].sort_values("Week")
                       if matchups is not None else pd.DataFrame())
        if not weekly_wins.empty:
            opponent_colors = team_colors.copy()
            available_colors = (color for color in px.colors.qualitative.Dark24
                                if color.lower() not in {value.lower() for value in team_colors.values()})
            for opponent in sorted(set(matchups["Opponent"]) - opponent_colors.keys()):
                opponent_colors[opponent] = next(available_colors, "#a6a6a6")
            bar_colors = weekly_wins["Opponent"].map(opponent_colors).tolist()

            chart_column, summary_column = st.columns(2, gap="small")
            with chart_column:
                weekly_wins_fig = px.bar(weekly_wins, x="Week", y="Category Wins", text="Category Wins",
                                         hover_data=["Opponent"])
                weekly_wins_fig.update_traces(marker_color=bar_colors, textposition="outside", cliponaxis=False)
                weekly_wins_fig.update_layout(
                    title=dict(text="Weekly Category Wins", x=0.5, xanchor="center", y=0.96, yanchor="top"),
                    height=360,
                    showlegend=False, paper_bgcolor="#f7f8fa", plot_bgcolor="#f7f8fa",
                    margin=dict(l=45, r=45, t=70, b=45),
                )
                weekly_wins_fig.update_xaxes(tickmode="array", tickvals=weekly_wins["Week"].tolist())
                weekly_wins_fig.update_yaxes(range=[0, 10], dtick=1)
                weekly_average = weekly_wins["Category Wins"].mean()
                average_label = f"{weekly_average:.2f}".rstrip("0").rstrip(".")
                weekly_wins_fig.add_annotation(
                    text=f"Average: {average_label}", showarrow=False, font=dict(size=12),
                    x=0.5, xref="paper", xanchor="center",
                    y=1, yref="paper", yanchor="bottom", yshift=10,
                )
                weekly_wins_fig.add_hline(
                    y=weekly_average, line=dict(color="#26364b", width=1, dash="dash"), opacity=0.5,
                )
                st.plotly_chart(weekly_wins_fig, width="stretch", config={"displayModeBar": False})

            opponent_averages = weekly_wins.groupby("Opponent")["Category Wins"].mean()
            opponent_cards = []
            for title, average in (
                ("Highest Avg", opponent_averages.max()),
                ("Lowest Avg", opponent_averages.min()),
            ):
                card = [f'<div class="category-win-card"><b>{title}</b>']
                if opponent_averages.empty:
                    card.append('<div class="opponent-average-note">No matchups with identified opponents.</div>')
                else:
                    display_average = f"{average:.2f}".rstrip("0").rstrip(".")
                    card.append(f'<strong>{display_average}</strong><div class="category-win-teams">')
                    for opponent in opponent_averages.index[opponent_averages == average]:
                        color = opponent_colors[opponent]
                        card.append(
                            f'<div class="category-win-team" style="color:{color};">{escape(opponent)}</div>'
                        )
                    card.append("</div>")
                card.append("</div>")
                opponent_cards.append("".join(card))
            summary_column.html("""
<style>
.opponent-average-heading {text-align:center;font-size:16px;margin:0 0 10px;}
.opponent-average-grid {
    display:grid;grid-template-columns:minmax(0,1fr);gap:10px;
    max-width:300px;margin:0 auto;
}
.opponent-average-note {font-size:12px;opacity:.72;}
</style>
<h3 class="opponent-average-heading">Category Wins by Opponent</h3>
""" + f'<div class="opponent-average-grid">{"".join(opponent_cards)}</div>')
        else:
            st.info("Weekly category wins are unavailable for this team.")

        snapshot = st.session_state.get("projection_data", {})
        completed = matchups[matchups["Week"] < st.session_state["current_week"]]
        league_wins = (completed.groupby("Team")[list(CATEGORIES)].sum()
                       .reindex(teams_list, fill_value=0).to_dict("index"))
        wins = league_wins[selected_team]
        cards = "".join(
            f'<div class="category-win-card"><b>{category}</b><strong>{count:g}</strong>'
            f'<span>{"win" if count == 1 else "wins"}</span></div>'
            for category, count in wins.items()
        )
        leader_cards = []
        for category in wins:
            count = max(counts[category] for counts in league_wins.values())
            leaders = [
                f'<div class="category-win-team" style="color:{team_colors.get(name, "#1f77b4")};">'
                f'{escape(name)}</div>'
                for name, counts in league_wins.items() if count > 0 and counts[category] == count
            ]
            leader_cards.append(
                f'<div class="category-win-card"><b>{category}</b>'
                f'<strong>{count:g}</strong>'
                f'<span>{"win" if count == 1 else "wins"}</span>'
                f'<div class="category-win-teams">{"".join(leaders) or "—"}</div></div>'
            )
        st.html("""
<style>
.category-win-grid {display:grid;grid-template-columns:repeat(9,minmax(0,1fr));gap:10px;padding-bottom:8px;}
@media(max-width:850px) {.category-win-grid {grid-template-columns:repeat(3,minmax(0,1fr));}}
</style>
<h3 style="text-align:center;">Season Wins by Category</h3>
""" + f'<div class="category-win-grid">{cards}</div>')
        st.html('<h3 style="text-align:center;">Most Wins by Category · League Leaders</h3>'
                f'<div class="category-win-grid">{"".join(leader_cards)}</div>')
        if snapshot.get("record_errors"):
            st.caption("Some completed matchups could not be loaded. Counts may be incomplete.")

        st.divider()
        st.html('<h3 style="text-align:center;">Projected Weekly Wins Progression</h3>')
        try:
            from datetime import datetime, timezone
            from season_projection import projected_rows
            league = st.session_state["league"]
            end_week = int(league.settings.reg_season_count)
            current = int(league.currentMatchupPeriod)
            history = completed.loc[completed["Week"] <= end_week,
                                    ["Team", "Week", "Category Wins"]].rename(columns={
                "Team": "team_name", "Week": "week", "Category Wins": "weekly_cat_wins"})
            rows = [dict(team_name=t, week=0, weekly_cat_wins=0) for t in teams_list]
            rows.extend(history.to_dict("records"))
            rows.extend(projected_rows(league, snapshot, datetime.now(timezone.utc)))
            season = pd.DataFrame(rows).sort_values(["team_name", "week"])
            season["wins"] = season.groupby("team_name")["weekly_cat_wins"].cumsum()
            chart = wins_chart(season, teams_list, team_colors, end_week, min(current, end_week))
            st.altair_chart(chart, width="stretch", key="standing_season_projection")
        except Exception as error:
            st.warning(f"Season projection unavailable. Refresh league data. {error}")

    else:
        st.info("Please click the 'Load / Refresh Data' button above to load the league table.")
# endregion

# ------------------------------------------
# region SUB-REGION: TAB 1 - TEAM ROSTER
# ------------------------------------------
def show_roster():
    snapshot = st.session_state["projection_data"]
    if "roster_analysis" not in snapshot:
        league = build_league()
        with timed("roster_analysis"):
            snapshot["roster_analysis"] = analyze_rosters(league.teams, league.year)
    st.subheader("Team Roster & 9-Cat Stats")

    df_p = st.session_state.get("df_players")
    df_t = st.session_state.get("df_teams")
    df_s = st.session_state.get("df_team_scores")

    if df_p is not None and not df_p.empty and df_t is not None:
        teams_list = df_t["team_name"].unique().tolist()
        st.markdown('<style>.st-key-roster_team_picker {width:380px;max-width:100%;}</style>',
                    unsafe_allow_html=True)
        with st.container(key="roster_team_picker"):
            selected_team = st.selectbox("Select Team to View Roster:", teams_list, key="roster_team")

        if selected_team:
            cols_to_show = ["player_name", "position", "injury_status", "PTS", "REB", "AST", "STL", "BLK", "3PM", "FG%",
                            "FT%", "TO"]
            team_roster = df_p[df_p["team_name"] == selected_team][cols_to_show].copy()
            if "lineup_slot" in df_p.columns:
                roster_slots = df_p.loc[team_roster.index, "lineup_slot"]
            else:
                # Existing Streamlit sessions may predate the lineup_slot column.
                league_team = next((t for t in build_league().teams if t.team_name == selected_team), None)
                slot_map = {p.name: getattr(p, "lineupSlot", "") for p in league_team.roster} if league_team else {}
                roster_slots = team_roster["player_name"].map(slot_map).fillna("")
            ir_mask = roster_slots.isin(["IR", "IL", "IL+"])

            # 1. המרת עמודות הסטטיסטיקה למספריות
            stat_cols = ["PTS", "REB", "AST", "STL", "BLK", "3PM", "FG%", "FT%", "TO"]
            for col in stat_cols:
                if col in team_roster.columns:
                    team_roster[col] = pd.to_numeric(team_roster[col], errors='coerce').fillna(0.0)


            # 2. פונקציית צבעים רכה ועדינה לטבלה
            def highlight_stats(val, col_name):
                if not isinstance(val, (int, float)) and col_name != "injury_status":
                    return ""

                c_elite = "background-color: #c3e6cb; color: #155724; font-weight: bold;"
                c_good = "background-color: #e2f0d9; color: #276a3c;"
                c_bad = "background-color: #fff3cd; color: #856404;"
                c_poor = "background-color: #f8d7da; color: #721c24; font-weight: bold;"

                if col_name == "FG%":
                    if val >= 0.55: return c_elite
                    if val >= 0.48: return c_good
                    if val >= 0.43: return c_bad
                    return c_poor
                elif col_name == "FT%":
                    if val >= 0.85: return c_elite
                    if val >= 0.78: return c_good
                    if val >= 0.70: return c_bad
                    return c_poor
                elif col_name == "TO":
                    if val >= 3.2: return c_poor
                    if val >= 2.3: return c_bad
                    if val >= 1.2: return c_good
                    if val > 0:   return c_elite
                elif col_name == "PTS":
                    if val >= 24.0: return c_elite
                    if val >= 16.0: return c_good
                    if val >= 10.0: return c_bad
                    return c_poor
                elif col_name == "REB":
                    if val >= 10.0: return c_elite
                    if val >= 6.5:  return c_good
                    if val >= 4.0:  return c_bad
                    return c_poor
                elif col_name == "AST":
                    if val >= 7.5:  return c_elite
                    if val >= 4.5:  return c_good
                    if val >= 2.5:  return c_bad
                    return c_poor
                elif col_name == "STL":
                    if val >= 1.5:  return c_elite
                    if val >= 1.0:  return c_good
                    if val >= 0.6:  return c_bad
                    return c_poor
                elif col_name == "BLK":
                    if val >= 1.5:  return c_elite
                    if val >= 0.9:  return c_good
                    if val >= 0.4:  return c_bad
                    return c_poor
                elif col_name == "3PM":
                    if val >= 3.0:  return c_elite
                    if val >= 1.8:  return c_good
                    if val >= 1.0:  return c_bad
                    return c_poor
                elif col_name == "injury_status":
                    if val in ["OUT", "INJURED_RESERVE", "SUSPENDED"]:
                        return c_poor
                    elif val in ["DAY_TO_DAY", "QUESTIONABLE"]:
                        return c_bad

                return ""


            # 3. פרמוט מדויק ל-2 ספרות עשרוניות בטבלה
            format_dict = {col: "{:.2f}" for col in stat_cols}

            roster_heading_color = st.session_state["TEAM_COLORS"].get(selected_team, "#000")
            st.markdown(f'<h3 style="color:#000;">Roster for: <span style="color:{roster_heading_color};">{escape(selected_team)}</span></h3>',
                        unsafe_allow_html=True)
            def show_roster_table(frame, table_key="roster_table"):
                styled = frame.style.set_properties(**{"background-color": "#f7f8fa", "text-align": "center"}).apply(
                    lambda col: [highlight_stats(v, col.name) for v in col], axis=0
                ).format(format_dict).hide(axis="index").set_table_attributes(
                    'style="width:100%;border-collapse:collapse;"'
                ).set_table_styles([{"selector": "th, td", "props": [
                    ("text-align", "center"), ("padding", "7px 8px"),
                    ("font-size", "13px"), ("border", "1px solid #dce1e8")]}])
                st.markdown('<style>.st-key-roster_table,.st-key-roster_ir_table {max-width:1100px;margin-left:0;margin-right:auto;}</style>', unsafe_allow_html=True)
                with st.container(key=table_key):
                    st.markdown('<div style="overflow-x:auto;">' + styled.to_html() + '</div>', unsafe_allow_html=True)

            roster_column, strengths_column = st.columns([2.3, 1], gap="large")
            with roster_column:
                show_roster_table(team_roster[~ir_mask])
                if ir_mask.any():
                    st.markdown("#### IR · Injured Reserve")
                    show_roster_table(team_roster[ir_mask], "roster_ir_table")
            with strengths_column:
                st.markdown("#### Your category profile")
                scores = st.session_state.get("df_team_scores")
                selected_scores = scores[scores.team_name == selected_team.strip()] if scores is not None and not scores.empty else pd.DataFrame()
                if selected_scores.empty:
                    st.info("Refresh data to calculate your category profile.")
                else:
                    row = selected_scores.iloc[0]
                    ranks = sorted(((cat, int(row[f"{cat}_rank"])) for cat in ("PTS", "REB", "AST", "STL", "BLK", "3PM", "FG%", "FT%", "TO")), key=lambda item: item[1])
                    total_teams = len(scores)
                    strong = [cat for cat, rank in ranks if rank <= 2]
                    weak = [cat for cat, rank in ranks if rank > total_teams - 2]
                    st.write("**Strong categories:** " + (", ".join(strong) or "No top-two categories"))
                    st.write("**Could strengthen:** " + (", ".join(weak) or "No bottom-two categories"))
                    st.dataframe(pd.DataFrame([{"Category": cat, "League rank": f"#{rank} / {total_teams}"} for cat, rank in ranks]), hide_index=True, width="stretch")
                    st.caption("Season-average roster strength versus the league; OUT/IR players excluded. Describes roster identity, not this week's close categories or a recommendation to release anyone.")
            render_roster_analysis(st.session_state.get("projection_data", {}).get("roster_analysis", {}).get(selected_team.strip()))

    else:
        st.info("Please load data first using the 'Load / Refresh Data' button at the top.")
# endregion


# ------------------------------------------
# region SUB-REGION: TAB 2 - MATCHUP ANALYSIS
# ------------------------------------------
def show_matchup():

    st.markdown('<h2 style="text-align:center;">Weekly Matchup</h2>',
                unsafe_allow_html=True)
    st.markdown("""
<style>
.matchup-score {font-size:clamp(32px,5vw,56px);font-weight:800;line-height:1.2;text-align:center;margin:12px 0;}
.matchup-summary {text-align:center;font-size:13px;opacity:.7;min-height:42px;margin-bottom:18px;}
</style>
""", unsafe_allow_html=True)

    try:
        league = build_league()
        curr_w = st.session_state.get("current_week", getattr(league, "currentMatchupPeriod", 2))

        selected_week = week_picker(curr_w)
        boxes = league.box_scores(selected_week)
        games = {(box.home_team.team_id, box.away_team.team_id): box for box in boxes
                 if hasattr(box.home_team, "team_id") and hasattr(box.away_team, "team_id")}
        if games:
            selected_pair = matchup_cards(games, selected_week, curr_w,
                                          st.session_state.get("projection_data", {}).get("results", {}))
            box = games[selected_pair]
            h_team = box.home_team.team_name.strip()
            a_team = box.away_team.team_name.strip()

            team_colors = st.session_state.get("TEAM_COLORS", {})
            h_color = team_colors.get(h_team, "#1f77b4")
            a_color = team_colors.get(a_team, "#e377c2")

            h_cat_wins = int(getattr(box, 'home_wins', 0))
            a_cat_wins = int(getattr(box, 'away_wins', 0))

            ties = max(0, 9 - h_cat_wins - a_cat_wins)
            projected_categories = {}
            try:
                projected_score, projection_note = project_matchup(league, box, selected_week, projected_categories)
            except (AttributeError, TypeError, ValueError, KeyError):
                projected_score, projection_note = None, "Projection unavailable: incomplete ESPN data."
            if projected_score is not None:
                p_home, p_away = projected_score
                projected_html = (f'<span style="color:{h_color}">{p_home}</span> '
                                  f'<span style="opacity:.3">:</span> <span style="color:{a_color}">{p_away}</span>')
            else:
                projected_html = '<span style="opacity:.45">— : —</span>'
            h_stats = getattr(box, "home_stats", {}) or {}
            a_stats = getattr(box, "away_stats", {}) or {}
            categories = ["PTS", "REB", "AST", "STL", "BLK", "3PM", "FG%", "FT%", "TO"]

            def category_table(home_stats, away_stats):
                rows = []
                for cat in categories:
                    def read_value(stats):
                        value = stats.get(cat)
                        return value.get("value") if isinstance(value, dict) else value

                    h_value, a_value = read_value(home_stats), read_value(away_stats)
                    available = h_value is not None and a_value is not None
                    h_value = float(h_value) if h_value is not None else None
                    a_value = float(a_value) if a_value is not None else None
                    winner = category_winner(h_value, a_value, cat) if available else 0
                    h_leads = winner == 1
                    a_leads = winner == -1

                    def cell(value, leads, color):
                        text = "&mdash;" if value is None else (f"{value:.3f}" if cat in ("FG%", "FT%") else f"{value:,.1f}".removesuffix(".0"))
                        style = f"color:{color};font-weight:750;" if leads else "color:inherit;opacity:.7;"
                        return f'<td style="{style}">{text}</td>'

                    rows.append(f'<tr>{cell(h_value, h_leads, h_color)}<td><b>{cat}</b></td>{cell(a_value, a_leads, a_color)}</tr>')
                return (f'<table class="matchup-breakdown"><thead><tr><th style="color:{h_color};">{escape(h_team)}</th>'
                        f'<th>Category</th><th style="color:{a_color};">{escape(a_team)}</th></tr></thead>'
                        f'<tbody>{"".join(rows)}</tbody></table>')

            st.markdown("""
<style>
.matchup-breakdowns {display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px;direction:ltr;max-width:940px;margin:0 auto;}
.matchup-breakdowns section {display:flex;flex-direction:column;min-width:0;border:1px solid #80808035;border-radius:12px;padding:8px 10px 10px;background:linear-gradient(135deg,#8080800b,#80808002);}
.matchup-breakdowns .matchup-breakdown {margin:0;}
.matchup-breakdowns .result-title {font-weight:700;text-align:center;font-size:22px;line-height:1.25;margin:0;padding:0;}
.matchup-breakdowns .remaining-days {display:block;text-align:center;margin:2px 0 0;line-height:1.2;font-size:13px;font-weight:400;opacity:.7;white-space:nowrap;}
.matchup-breakdowns .matchup-score {font-size:34px;line-height:1.1;margin:2px 0 6px;}
.matchup-breakdowns .matchup-summary {font-size:13px;min-height:0;margin-bottom:12px;}
.matchup-breakdown {width:100%;border-collapse:collapse;table-layout:fixed;}
.matchup-breakdown th,.matchup-breakdown td {border:1px solid #80808035;padding:7px 8px;text-align:center;font-size:16px;font-variant-numeric:tabular-nums;}
.matchup-breakdown th {font-size:15px;overflow-wrap:anywhere;}
.matchup-breakdown th:nth-child(2) {width:22%;}
@media(min-width:751px) {
    .matchup-breakdowns section:first-child:not(:only-child) .result-title {margin-bottom:calc(13px * 1.2 + 2px);}
}
@media(max-width:750px) {.matchup-breakdowns {grid-template-columns:1fr;}}
</style>
""", unsafe_allow_html=True)
            current_table = category_table(h_stats, a_stats)
            projected_table = category_table(projected_categories.get("home", {}), projected_categories.get("away", {}))
            current_score_html = (f'<span style="color:{h_color}">{h_cat_wins}</span> '
                                  f'<span style="opacity:.3">:</span> <span style="color:{a_color}">{a_cat_wins}</span>')
            remaining_html = ""
            if selected_week <= int(league.currentMatchupPeriod):
                days_remaining = 0
                if selected_week == int(league.currentMatchupPeriod):
                    days_remaining = sum(day >= int(league.current_week)
                                         for day in remaining_matchup_periods(league, selected_week))
                remaining_label = f"{days_remaining} {'day' if days_remaining == 1 else 'days'} remaining"
                remaining_html = f'<span class="remaining-days">({remaining_label})</span>'
            if selected_week < int(league.currentMatchupPeriod):
                st.markdown(
                    '<div class="matchup-breakdowns" style="grid-template-columns:minmax(0,1fr);max-width:567px;">'
                    '<section><div class="result-title" role="heading" aria-level="3">Final results</div>'
                    f'<p>Week {selected_week} &middot; Completed matchup</p>'
                    f'<div class="matchup-score">{current_score_html}</div>'
                    f'<div class="matchup-summary">{ties} tied categories</div>'
                    f'{current_table}</section></div>', unsafe_allow_html=True)
            else:
                st.markdown(
                    f'<div class="matchup-breakdowns"><section><div class="result-title" role="heading" aria-level="3">Current results</div>'
                    f'<div class="matchup-score">{current_score_html}</div>'
                    f'{current_table}</section>'
                    f'<section><div class="result-title" role="heading" aria-level="3">Projected final results</div>{remaining_html}'
                    f'<div class="matchup-score">{projected_html}</div>'
                    f'{projected_table}</section></div>',
                    unsafe_allow_html=True)
                render_win_plan(league, box, selected_week, st.session_state.get("projection_data", {}))

        else:
            st.info(f"No matchups found for Week {selected_week}.")

    except Exception as e:
        st.error(f"Could not load Matchup Analysis: {e}")

# endregion


def show_trades():
    snapshot = st.session_state["projection_data"]
    if "trade_model" not in snapshot:
        league = build_league()
        with timed("trade_model"):
            snapshot["trade_model"] = build_trade_model(league.teams, league.year)
    render_trades(st.session_state.get("projection_data", {}).get("trade_model"))


def show_records():
    snapshot = st.session_state["projection_data"]
    if "completed_weeks" not in (snapshot.get("player_records") or {}):
        league = build_league()
        with timed("player_records"):
            snapshot["player_records"] = load_player_records(league, league.league_id, league.year, int(league.current_week))
    scope, period = render_records_header()
    if scope == "Player":
        render_player_records(snapshot.get("player_records"), period)
    else:
        render_team_records(snapshot, period)
    teams = st.session_state.get("df_teams")
    team_names = teams["team_name"].str.strip().dropna() if teams is not None and "team_name" in teams else ()
    render_record_leaderboards(snapshot, team_names)


def show_injuries():
    st.markdown('<h2 style="text-align:center;">Injuries &amp; news</h2>', unsafe_allow_html=True)
    st.markdown('<style>.st-key-injury_controls {width:650px;max-width:100%;margin:0 auto 20px;}</style>', unsafe_allow_html=True)
    with st.container(key="injury_controls"):
        injury_select_column, injury_refresh_column = st.columns([2, 1.25], gap="small", vertical_alignment="bottom")
        with injury_select_column:
            injury_picker_host = st.empty()
        with injury_refresh_column:
            injury_clicked = st.button("Refresh injury updates", key="injury_tab_refresh", width="stretch")
    if injury_clicked:
        try:
            with st.spinner("Checking ESPN injury reports and player updates…"):
                injury_payload = check_injuries()
                league = build_league()
                league.fetch_league()
                for team in league.teams:
                    for player in team.roster:
                        if reported_out_today(injury_payload, league, player.playerId, league.current_week):
                            player.injuryStatus = "OUT"
                st.session_state["df_team_scores"] = calculate_roster_power(league.teams, league.year)
                st.session_state.setdefault("projection_data", {}).update(tracked_projections(league))
                st.session_state["projection_data"].pop("roster_analysis", None)
                st.session_state["projection_data"].pop("trade_model", None)
                load_league_data.clear()
                roster_data = st.session_state.get("df_players")
                if roster_data is not None:
                    injury_statuses = {(t.team_name, p.name): p.injuryStatus for t in league.teams for p in t.roster}
                    roster_data["injury_status"] = roster_data.apply(
                        lambda row: injury_statuses.get((row["team_name"], row["player_name"]), row["injury_status"]), axis=1)
            st.rerun()
        except Exception as error:
            st.warning(f"Injury update failed; previous data preserved. {error}")

    current_injuries = latest_injuries()
    if current_injuries:
        try:
            render_injuries(build_league(), current_injuries, selection_host=injury_picker_host)
        except Exception as error:
            st.warning(f"Injury reports could not be displayed: {error}")
    else:
        st.info("Refresh injury updates to load ESPN reports and player news.")


def show_forecasts():
    render_forecast_review(build_league())

views = (show_standing, show_roster, show_matchup, show_trades, show_records, show_injuries, show_forecasts)
for tab, view in zip(tabs, views):
    if not track_tabs or tab.open:
        with tab, timed(view.__name__):
            view()

# region no copyright
# --- Footer - Legal & Educational Disclaimer ---
# יצירת מרווח משמעותי מהתוכן שמעל
st.write("<br>" * 5, unsafe_allow_html=True)

st.divider() # קו מפריד דק נוסף לפני הכיתוב

st.markdown(
    """
    <div style="text-align: center; color: gray; font-size: 0.8em;">
        <strong>Disclaimer & Copyright Information:</strong><br>
        This application is developed strictly for <strong>educational and non-commercial purposes</strong>.<br>
        All NBA-related data, team names, and statistics are the property of the <strong>National Basketball Association (NBA)</strong> and/or <strong>ESPN</strong>.<br>
        This tool does not claim any ownership over the retrieved data and is intended for personal use and learning only.
    </div>
    """,
    unsafe_allow_html=True
)
# endregion
