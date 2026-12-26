"""Season records from completed ESPN category matchups."""
from html import escape
import math
import streamlit as st
import pandas as pd

CATEGORIES = {"PTS": "Points", "REB": "Rebounds", "AST": "Assists", "STL": "Steals",
              "BLK": "Blocks", "3PM": "Three-pointers", "FG%": "Field goal accuracy",
              "FT%": "Free throw accuracy", "TO": "Fewest turnovers"}


def short_name(name):
    words = name.split() if name else []
    if len(words) > 1 and words[0].lower() == "team":
        words = words[1:]
    return words[0].removesuffix("'s").removesuffix("’s").strip(",-–—") if words else "Unknown"


def capture_records(week, boxes):
    rows = []
    for box in boxes:
        if not all(hasattr(getattr(box, side + "_team", None), "team_name") for side in ("home", "away")):
            continue
        for side, other in (("home", "away"), ("away", "home")):
            stats = getattr(box, side + "_stats", {}) or {}
            row = {"Week": week, "Team": getattr(box, side + "_team").team_name.strip(),
                   "Opponent": getattr(box, other + "_team").team_name.strip(),
                   "Wins": int(getattr(box, side + "_wins", 0)),
                   "Losses": int(getattr(box, other + "_wins", 0))}
            for cat in (*CATEGORIES, "FGA", "FTA"):
                raw = stats.get(cat)
                raw = raw.get("value") if isinstance(raw, dict) else raw
                try:
                    value = float(raw)
                    row[cat] = value if math.isfinite(value) else None
                except (TypeError, ValueError):
                    row[cat] = None
            if any(row[c] is not None and row[c] > 0 for c in ("PTS", "REB", "AST", "FGA")):
                rows.append(row)
    return rows


def display_value(value, category):
    return f"{value:.2%}" if category in ("FG%", "FT%") else f"{value:,.1f}".removesuffix(".0")


def sum_record_stats(groups):
    stats = [cat for cat in CATEGORIES if cat not in ("FG%", "FT%")]
    totals = groups[stats + ["FGM", "FGA", "FTM", "FTA"]].sum(min_count=1)
    for made, attempts, category in (("FGM", "FGA", "FG%"), ("FTM", "FTA", "FT%")):
        totals[category] = totals[made] / totals[attempts].where(totals[attempts] > 0)
    return totals


def daily_team_totals(rows):
    keys = ["Team", "Day"]
    players = pd.DataFrame(rows, columns=keys + ["Date", *CATEGORIES, "FGM", "FGA", "FTM", "FTA"])
    players["Date"] = pd.to_datetime(players["Date"], format="%d/%m/%Y")
    groups = players.groupby(keys)
    totals = sum_record_stats(groups)
    totals["Date"] = groups["Date"].min().dt.strftime("%d/%m/%Y")
    return totals.reset_index()


def weekly_player_totals(payload):
    keys = ["player_id", "Week"]
    players = pd.DataFrame(payload.get("rows", []),
                           columns=[*keys, "Day", "Player", "Team", *CATEGORIES, "FGM", "FGA", "FTM", "FTA"])
    complete = set(payload.get("completed_weeks", ())).difference(payload.get("failed_weeks", ()))
    players = players[players.Week.isin(complete)].sort_values("Day")
    groups = players.groupby(keys)
    totals = sum_record_stats(groups)
    totals["Player"] = groups["Player"].last()
    totals["Team"] = groups["Team"].agg(lambda names: " / ".join(dict.fromkeys(names.map(short_name))))
    return totals.reset_index()


def render_records_header():
    st.markdown("""
<style>
.records-hero {text-align:center;padding:25px 12px 28px;}
.records-hero .eyebrow {font-size:11px;letter-spacing:3px;color:#ad8442;font-weight:750;}
.records-hero h2 {font-size:38px;margin:6px 0 8px;letter-spacing:-1px;}
.records-hero p {opacity:.6;margin:0;font-size:13px;}
.record-card {text-align:center;border:1px solid #80808030;border-radius:18px;padding:24px;margin-bottom:16px;
    background:linear-gradient(145deg,#8080800b,#80808002);min-height:210px;}
.record-card.gold {border-color:#bc965c65;background:linear-gradient(140deg,#c69b4820,#c69b4805);}
.record-label {font-size:11px;font-weight:750;letter-spacing:1.8px;text-transform:uppercase;opacity:.7;}
.record-number {font-size:40px;line-height:1.2;font-weight:800;margin:14px 0 12px;letter-spacing:-1px;}
.record-holder {font-size:14px;font-weight:650;line-height:1.8;overflow-wrap:anywhere;}
.record-meta {font-size:12px;opacity:.6;font-weight:400;}
:is(.st-key-category_highs_row,.st-key-category_lows_row,.st-key-daily_team_records_row,.st-key-daily_team_lows_row) .record-card {padding:14px 6px;min-height:0;}
:is(.st-key-category_highs_row,.st-key-category_lows_row,.st-key-daily_team_records_row,.st-key-daily_team_lows_row) .record-label {font-size:16px;letter-spacing:.5px;}
:is(.st-key-category_highs_row,.st-key-category_lows_row,.st-key-daily_team_records_row,.st-key-daily_team_lows_row) .record-number {font-size:36px;margin:6px 0 10px;}
.records-section {text-align:center;font-size:23px;margin:24px 0 20px;}
.st-key-record_card_filters {width:340px;max-width:100%;margin-inline:auto;}
</style>
""", unsafe_allow_html=True)
    st.markdown('<div class="records-hero"><div class="eyebrow">2026–27 · THE RECORD BOOK</div>'
                '<h2>Season Records</h2></div>', unsafe_allow_html=True)
    with st.container(key="record_card_filters"):
        scope_col, period_col = st.columns(2, gap="small")
    return record_scope_and_period(scope_col, period_col, key_prefix="record_cards")


def record_scope_and_period(scope_col, period_col, key_prefix):
    with scope_col:
        scope = st.selectbox("Records for", ["Team", "Player"], key=f"{key_prefix}_scope")
    with period_col:
        period = st.selectbox("Period", ["Weekly", "Daily"], index=int(scope == "Player"),
                              key=f"{key_prefix}_{scope.lower()}_period")
    return scope, period


def render_team_records(snapshot, period):
    def holders(data, daily=False):
        parts = []
        colors = st.session_state.get("TEAM_COLORS", {})
        def colored_team(name):
            color = escape(colors.get(name, "inherit"), quote=True)
            return f'<span style="color:{color};font-size:14px;font-weight:700;">{escape(short_name(name))}</span>'
        for _, row in data.sort_values(["Day" if daily else "Week", "Team"]).iterrows():
            date_label = escape(row.Date) if daily else f"Week {int(row.Week)}"
            parts.append(f'<div class="record-meta">{date_label}</div>'
                         f'<div>{colored_team(row.Team)}</div>')
        return '<div style="height:6px;"></div>'.join(parts)

    def card(label, value, details, gold=False):
        st.markdown(f'<div class="record-card {"gold" if gold else ""}">'
                    f'<div class="record-label">{escape(label)}</div><div class="record-number">{escape(value)}</div>'
                    f'<div class="record-holder">{details}</div></div>', unsafe_allow_html=True)

    if period == "Weekly":
        rows = snapshot.get("records", [])
        if not rows:
            st.info("Load / Refresh Data to display records from completed matchups.")
        if snapshot.get("record_errors"):
            st.warning("Some weeks could not be loaded: " + ", ".join(map(str, snapshot["record_errors"])))
        df = pd.DataFrame(rows, columns=["Week", "Team", *CATEGORIES, "FGA", "FTA"])
        for negative, heading, key in ((False, "Weekly Team Highs", "category_highs_row"),
                                       (True, "Weekly Team Lows", "category_lows_row")):
            st.markdown(f'<h3 class="records-section">{heading}</h3>', unsafe_allow_html=True)
            with st.container(key=key):
                columns = st.columns(len(CATEGORIES), gap="small")
                for column, cat in zip(columns, CATEGORIES):
                    with column:
                        valid = record_category_data(df, cat)
                        if valid.empty:
                            card(cat, "—", "No recorded data")
                            continue
                        lowest = (cat == "TO") != negative
                        value = valid[cat].min() if lowest else valid[cat].max()
                        record = valid[(valid[cat] - value).abs() < 1e-8]
                        card(cat, display_value(value, cat), holders(record))
        return

    player_records = snapshot.get("player_records") or {}
    if player_records.get("failed_days"):
        st.warning("Some scoring days are missing: " + ", ".join(map(str, player_records["failed_days"])))
    daily = daily_team_totals(player_records.get("rows", []))
    for negative, heading, key in ((False, "Daily Team Highs", "daily_team_records_row"),
                                   (True, "Daily Team Lows", "daily_team_lows_row")):
        st.markdown(f'<h3 class="records-section">{heading}</h3>', unsafe_allow_html=True)
        with st.container(key=key):
            for column, cat in zip(st.columns(len(CATEGORIES), gap="small"), CATEGORIES):
                with column:
                    valid = daily[daily[cat].notna()]
                    if valid.empty:
                        card(cat, "—", "No recorded data")
                        continue
                    best = valid[cat].min() if negative and cat != "TO" else valid[cat].max()
                    count_days = best == 0
                    if not negative and cat in ("FT%", "TO"):
                        best = 1 if cat == "FT%" else 0
                        count_days = True
                    leaders = valid[(valid[cat] - best).abs() < 1e-8].sort_values(["Day", "Team"])
                    if count_days:
                        label = f"{cat} · {display_value(best, cat)}"
                        if leaders.empty:
                            card(label, "—", "No qualifying days")
                            continue
                        counts = leaders.groupby("Team")["Day"].nunique()
                        most_days = counts.max()
                        winners = leaders[leaders.Team.isin(counts[counts == most_days].index)]
                        latest = winners.drop_duplicates("Team", keep="last")
                        card(label, f"{most_days} {'day' if most_days == 1 else 'days'}", holders(latest, daily=True))
                        continue
                    card(cat, display_value(best, cat), holders(leaders, daily=True))


def record_category_data(data, category):
    eligible = data[category].notna()
    if category in ("FG%", "FT%"):
        attempts = "FGA" if category == "FG%" else "FTA"
        eligible &= data[attempts] > 0
    return data.loc[eligible].copy()


def top_ten_records(data, category, negative):
    table = record_category_data(data, category)
    table["Rank"] = table[category].rank(ascending=(category == "TO") != negative, method="min").astype(int)
    return table[table.Rank <= 10].copy()


def team_top_ten_appearances(data, team_names, negative):
    appearances = pd.concat([top_ten_records(data, category, negative)["Team"] for category in CATEGORIES])
    counts = appearances.value_counts().reindex(sorted(team_names), fill_value=0)
    summary = counts.rename_axis("Team").reset_index(name="Top 10 appearances")
    summary["Rank"] = summary["Top 10 appearances"].rank(ascending=False, method="min").astype(int)
    summary = summary.sort_values(["Rank", "Team"])
    summary["Team"] = summary["Team"].map(short_name)
    return summary[["Rank", "Team", "Top 10 appearances"]]


def render_record_leaderboards(snapshot, team_names=()):
    st.divider()
    st.markdown('<h3 class="records-section">Record Leaderboards</h3>', unsafe_allow_html=True)
    st.html("""
<style>
.st-key-record_leaderboard_filters {width:700px;max-width:100%;margin-inline:auto;}
.st-key-record_category_filter {width:250px;max-width:100%;margin-inline:auto;}
.st-key-record_category_filter [data-testid="stSelectbox"] {
    min-height:44px;display:flex;flex-direction:row;align-items:center;gap:12px;
}
.st-key-record_category_filter [data-testid="stWidgetLabel"] {flex:none;margin:0;}
.st-key-record_category_filter [data-baseweb="select"] {flex:1;min-width:0;}
.record-category-spacer {height:44px;}
@media (max-width:640px) {.record-category-spacer {height:0;}}
:is(.st-key-record_card_filters,.st-key-record_leaderboard_filters,.st-key-record_category_filter) label {
    justify-content:center;text-align:center;
}
:is(.st-key-record_card_filters,.st-key-record_leaderboard_filters,.st-key-record_category_filter) [data-baseweb="select"] > div > div:first-child {
    justify-content:center;padding-inline:8px;text-align:center;
}
body:has(:is(.st-key-record_card_filters,.st-key-record_leaderboard_filters,.st-key-record_category_filter) [role="combobox"][aria-owns])
    [role="listbox"] [role="option"] {justify-content:center;text-align:center;}
.st-key-record_leaderboard_tables h3,
.st-key-record_leaderboard_tables [data-testid="stAlert"] {text-align:center;}
.record-leaderboard-table {width:100%;border-spacing:0;}
.record-leaderboard-table :is(th,td) {
    text-align:center;padding:8px 10px;border-bottom:1px solid #80808030;border-inline-end:1px solid #80808030;
}
.record-leaderboard-table th {font-weight:500;}
.record-leaderboard-table tr > :last-child {border-inline-end:0;}
.record-leaderboard-table tbody tr:last-child > td {border-bottom:0;}
.record-leaderboard-table-wrap {overflow-x:auto;border:1px solid #80808030;border-radius:8px;}
</style>
""")
    with st.container(key="record_leaderboard_filters"):
        scope_col, period_col, type_col, entity_col = st.columns([1, 1, 1, 1.5], gap="small")
    scope, period = record_scope_and_period(scope_col, period_col, key_prefix="record")
    with type_col:
        record_type = st.selectbox("Record type", ["Positive", "Negative"], key="record_type")
    negative = record_type == "Negative"

    player_payload = snapshot.get("player_records") or {}
    player_rows = player_payload.get("rows", [])
    weekly = pd.DataFrame(snapshot.get("records", []), columns=["Team", "Week", "Opponent", *CATEGORIES, "FGA", "FTA"])
    team_data = daily_team_totals(player_rows) if period == "Daily" else weekly

    if scope == "Player":
        entity_key = "player_id"
        if period == "Daily":
            columns = ["Player", "Team", "Date", "Week"]
            data = pd.DataFrame(player_rows, columns=["player_id", "Day", *columns, *CATEGORIES, "FGA", "FTA"])
            time_key = "Day"
        else:
            columns = ["Player", "Team", "Week"]
            data = weekly_player_totals(player_payload)
            time_key = "Week"
        names = data.sort_values(time_key).drop_duplicates(entity_key, keep="last")
        entity_names = names.set_index(entity_key)["Player"].to_dict()
    else:
        entity_key = "Team"
        columns = ["Team", "Date"] if period == "Daily" else ["Team", "Week", "Opponent"]
        data = team_data
        entity_names = {name: name for name in data["Team"].unique()}

    with entity_col:
        entity = st.selectbox(
            scope, [None, *sorted(entity_names, key=lambda key: entity_names[key].casefold())],
            format_func=lambda key: f"All {scope.lower()}s" if key is None else entity_names[key],
            key=f"record_entity_{scope.lower()}_{period.lower()}",
        )
    if entity is not None:
        data = data[data[entity_key] == entity]
    order = ["Day", entity_key] if period == "Daily" else ["Week", entity_key]

    with st.container(key="record_leaderboard_tables"):
        records_column, teams_column = st.columns([3, 2], gap="medium")
    with records_column:
        st.subheader(f"{record_type} Record Leaderboard")
        with st.container(key="record_category_filter"):
            category = st.selectbox("Category", list(CATEGORIES), key="records_category")
        table = top_ten_records(data, category, negative).sort_values(["Rank", *order])
        if table.empty:
            st.info("No qualifying records for this category.")
        else:
            if "Opponent" in table:
                table["Opponent"] = table.Opponent.map(short_name)
            if scope == "Team" or period == "Daily":
                table["Team"] = table.Team.map(short_name)
            table["Record"] = table[category].map(lambda value: display_value(value, category))
            render_leaderboard_table(table[["Rank", columns[0], "Record", *columns[1:]]])


    with teams_column:
        st.subheader("Team Top 10 Appearances")
        st.html('<div class="record-category-spacer" aria-hidden="true"></div>')
        all_teams = set(team_names).union(team_data["Team"].dropna(), weekly["Team"].dropna(), weekly["Opponent"].dropna())
        summary = team_top_ten_appearances(team_data, all_teams, negative)
        render_leaderboard_table(summary)
    if scope == "Player" and period == "Weekly" and player_payload.get("failed_weeks"):
        st.caption("Weeks with missing scoring days are excluded.")


def render_leaderboard_table(table):
    markup = table.to_html(index=False, classes="record-leaderboard-table", border=0)
    st.html(f'<div class="record-leaderboard-table-wrap">{markup}</div>')
