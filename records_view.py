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


def daily_team_totals(rows):
    stats = [cat for cat in CATEGORIES if cat not in ("FG%", "FT%")]
    stats += ["FGM", "FGA", "FTM", "FTA"]
    keys = ["Team", "Day"]
    players = pd.DataFrame(rows, columns=keys + ["Date"] + stats)
    players["Date"] = pd.to_datetime(players["Date"], format="%d/%m/%Y")
    groups = players.groupby(keys)
    totals = groups[stats].sum(min_count=1)
    totals["Date"] = groups["Date"].min().dt.strftime("%d/%m/%Y")
    for made, attempts, category in (("FGM", "FGA", "FG%"), ("FTM", "FTA", "FT%")):
        totals[category] = totals[made] / totals[attempts].where(totals[attempts] > 0)
    return totals.reset_index()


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
:is(.st-key-category_highs_row,.st-key-category_lows_row,.st-key-daily_team_records_row,.st-key-daily_team_lows_row) .record-card {padding:14px 6px;min-height:0;}
:is(.st-key-category_highs_row,.st-key-category_lows_row,.st-key-daily_team_records_row,.st-key-daily_team_lows_row) .record-label {font-size:16px;letter-spacing:.5px;}
:is(.st-key-category_highs_row,.st-key-category_lows_row,.st-key-daily_team_records_row,.st-key-daily_team_lows_row) .record-number {font-size:36px;margin:6px 0 10px;}
.records-section {text-align:center;font-size:23px;margin:24px 0 20px;}
</style>
""", unsafe_allow_html=True)
    rows = snapshot.get("records", [])
    if not rows:
        st.info("Load / Refresh Data to display records from completed matchups.")
    df = pd.DataFrame(rows, columns=["Week", "Team", "Opponent", *CATEGORIES, "FGA", "FTA"])
    title = "Season Records"
    st.markdown(f'<div class="records-hero"><div class="eyebrow">2026–27 · THE RECORD BOOK</div>'
                f'<h2>{escape(title)}</h2></div>', unsafe_allow_html=True)
    if snapshot.get("record_errors"):
        st.warning("Some weeks could not be loaded: " + ", ".join(map(str, snapshot["record_errors"])))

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

    def category_data(category):
        valid = df[df[category].notna()].copy()
        if category in ("FG%", "FT%"):
            valid = valid[valid["FGA" if category == "FG%" else "FTA"] > 0]
        return valid

    for negative, heading, key in ((False, "Category Highs", "category_highs_row"),
                                   (True, "Category Lows", "category_lows_row")):
        st.markdown(f'<h3 class="records-section">{heading}</h3>', unsafe_allow_html=True)
        with st.container(key=key):
            columns = st.columns(len(CATEGORIES), gap="small")
            for column, cat in zip(columns, CATEGORIES):
                with column:
                    valid = category_data(cat)
                    if valid.empty:
                        card(cat, "—", "No recorded data")
                        continue
                    lowest = (cat == "TO") != negative
                    value = valid[cat].min() if lowest else valid[cat].max()
                    record = valid[(valid[cat] - value).abs() < 1e-8]
                    card(cat, display_value(value, cat), holders(record))

    daily = daily_team_totals((snapshot.get("player_records") or {}).get("rows", []))
    for negative, heading, key in ((False, "Daily Team Records", "daily_team_records_row"),
                                   (True, "Daily Team Lows", "daily_team_lows_row")):
        st.markdown(f'<h3 class="records-section">{heading}</h3>', unsafe_allow_html=True)
        with st.container(key=key):
            for column, cat in zip(st.columns(len(CATEGORIES), gap="small"), CATEGORIES):
                with column:
                    valid = daily[daily[cat].notna()]
                    if valid.empty:
                        card(cat, "—", "No recorded data")
                        continue
                    if not negative and cat in ("FT%", "TO"):
                        target = 1 if cat == "FT%" else 0
                        label = "FT% · 100%" if cat == "FT%" else "TO · 0"
                        qualifying = valid[valid[cat] == target]
                        if qualifying.empty:
                            card(label, "—", "No qualifying days")
                            continue
                        counts = qualifying.groupby("Team")["Day"].nunique()
                        best = counts.max()
                        leaders = qualifying[qualifying.Team.isin(counts[counts == best].index)]
                        latest = leaders.sort_values("Day").drop_duplicates("Team", keep="last")
                        card(label, f"{best} {'day' if best == 1 else 'days'}", holders(latest, daily=True))
                        continue
                    best = valid[cat].min() if negative and cat != "TO" else valid[cat].max()
                    leaders = valid[(valid[cat] - best).abs() < 1e-8].sort_values(["Day", "Team"])
                    card(cat, display_value(best, cat), holders(leaders.head(3), daily=True))
                    if len(leaders) > 3:
                        with st.expander(f"All {len(leaders)} shared records"):
                            st.dataframe(leaders[["Date", "Team"]], hide_index=True)

    if not rows:
        return
    positive_column, negative_column = st.columns(2, gap="medium")
    for column, negative in ((positive_column, False), (negative_column, True)):
        with column:
            with st.expander("Negative record leaderboard" if negative else "Positive record leaderboard", expanded=True):
                picker_key = "negative_record_picker" if negative else "positive_record_picker"
                st.markdown(f'''<style>
.st-key-{picker_key} {{width:110px;max-width:100%;margin-inline:auto;}}
.st-key-{picker_key} label {{justify-content:center;}}
.st-key-{picker_key} [data-baseweb="select"] {{text-align:center;}}
</style>''', unsafe_allow_html=True)
                with st.container(key=picker_key):
                    category = st.selectbox("Category", list(CATEGORIES),
                                            key="records_negative_category" if negative else "records_category")
                table = category_data(category)
                table["Rank"] = table[category].rank(ascending=(category == "TO") != negative, method="min").astype(int)
                table = table[table.Rank <= 5].sort_values(["Rank", "Week"])
                table["Team"] = table.Team.map(short_name)
                table["Opponent"] = table.Opponent.map(short_name)
                table["Record"] = table[category].map(lambda value: display_value(value, category))
                styled = (table[["Rank", "Team", "Record", "Week", "Opponent"]].style
                          .hide(axis="index").format(escape="html")
                          .set_table_attributes('style="width:100%;border-collapse:collapse;margin:0 auto;"')
                          .set_table_styles([{"selector": "th, td", "props": [
                              ("text-align", "center"), ("padding", "8px"),
                              ("border", "1px solid #cbd5e1"), ("font-size", "13px")]}]))
                st.markdown('<div style="overflow-x:auto;">' + styled.to_html() + '</div>', unsafe_allow_html=True)
