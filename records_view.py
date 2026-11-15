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


def render_records(snapshot):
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
.records-section {text-align:center;font-size:23px;margin:24px 0 20px;}
</style>
""", unsafe_allow_html=True)
    user_team = st.session_state.get("user_team_name")
    scope = st.radio("Records scope", ["My team", "League"], horizontal=True, key="records_scope") if user_team else "League"
    rows = snapshot.get("records", [])
    if not rows:
        st.info("Load / Refresh Data to display records from completed matchups.")
        return
    df = pd.DataFrame(rows)
    if scope == "My team":
        df = df[df.Team == user_team].copy()
        if df.empty:
            st.info("No completed team records yet.")
            return
    title = f"{short_name(user_team)} · Team Records" if scope == "My team" else "Season Records"
    matchup_count = len(df) if scope == "My team" else len(df) // 2
    st.markdown(f'<div class="records-hero"><div class="eyebrow">2026–27 · THE RECORD BOOK</div>'
                f'<h2>{escape(title)}</h2><p>{df.Week.nunique()} completed matchup weeks · '
                f'{matchup_count} matchups · Shared records include every holder</p></div>', unsafe_allow_html=True)
    if snapshot.get("record_errors"):
        st.warning("Some weeks could not be loaded: " + ", ".join(map(str, snapshot["record_errors"])))

    def holders(data, include_score=False):
        parts = []
        for _, row in data.sort_values(["Week", "Team"]).iterrows():
            score = f" · {int(row.Wins)}–{int(row.Losses)}" if include_score else ""
            parts.append(f'{escape(short_name(row.Team))}<span class="record-meta"> · Week {int(row.Week)}'
                         f' vs {escape(short_name(row.Opponent))}{score}</span>')
        return "<br>".join(parts)

    def card(label, value, details, gold=False):
        st.markdown(f'<div class="record-card {"gold" if gold else ""}">'
                    f'<div class="record-label">{escape(label)}</div><div class="record-number">{escape(value)}</div>'
                    f'<div class="record-holder">{details}</div></div>', unsafe_allow_html=True)

    first, third = st.columns(2)
    df["Margin"] = df.Wins - df.Losses
    with first:
        winners = df[df.Margin > 0]
        if not winners.empty:
            record = winners[winners.Margin == winners.Margin.max()]
            card("Biggest victory", f"{int(record.Wins.iloc[0])}-{int(record.Losses.iloc[0])}", holders(record, True), True)
        else:
            card("Biggest victory", "No wins yet", "All completed matchups are tied", True)
    with third:
        streaks = []
        for team, history in df.groupby("Team"):
            streak = 0
            last_week = None
            for _, row in history.sort_values("Week").iterrows():
                if last_week is not None and row.Week != last_week + 1:
                    streak = 0
                streak = streak + 1 if row.Margin > 0 else 0
                if streak:
                    streaks.append((streak, team, int(row.Week - streak + 1), int(row.Week)))
                last_week = row.Week
        if streaks:
            best = max(item[0] for item in streaks)
            details = "<br>".join(f'{escape(short_name(team))}<span class="record-meta"> · Weeks {start}–{end}</span>'
                                  for length, team, start, end in streaks if length == best)
            card("Longest winning streak", f"{best} matchups", details, True)
        else:
            card("Longest winning streak", "0", "No completed matchup wins", True)

    st.markdown('<h3 class="records-section">Category Highs</h3>', unsafe_allow_html=True)
    for offset in range(0, 9, 4):
        columns = st.columns(4)
        for column, (cat, label) in zip(columns, list(CATEGORIES.items())[offset:offset + 4]):
            with column:
                valid = df[df[cat].notna()]
                if cat in ("FG%", "FT%"):
                    valid = valid[valid["FGA" if cat == "FG%" else "FTA"] > 0]
                if valid.empty:
                    card(f"{cat} · {label}", "—", "No recorded data")
                    continue
                best = valid[cat].min() if cat == "TO" else valid[cat].max()
                record = valid[(valid[cat] - best).abs() < 1e-8]
                card(f"{cat} · {label}", display_value(best, cat), holders(record))

    with st.expander("Record leaderboard"):
        category = st.selectbox("Category", list(CATEGORIES), key="records_category")
        table = df[df[category].notna()].copy()
        if category in ("FG%", "FT%"):
            table = table[table["FGA" if category == "FG%" else "FTA"] > 0]
        table["Rank"] = table[category].rank(ascending=category == "TO", method="min").astype(int)
        table = table[table.Rank <= 5].sort_values(["Rank", "Week"])
        table["Team"] = table.Team.map(short_name)
        table["Opponent"] = table.Opponent.map(short_name)
        table["Record"] = table[category].map(lambda value: display_value(value, category))
        st.dataframe(table[["Rank", "Team", "Record", "Week", "Opponent"]], hide_index=True, use_container_width=True)
