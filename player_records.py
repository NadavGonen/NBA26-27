"""Individual game records from historical active fantasy lineups."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
from html import escape
import json
import math
import pandas as pd
import streamlit as st
from projections import BENCH
from records_view import CATEGORIES, short_name, display_value, weekly_player_totals

CACHE = Path(__file__).resolve().parent / ".records_cache"


def capture_player_day(boxes, week, day):
    rows, seen = [], set()
    for box in boxes:
        for side in ("home", "away"):
            team = getattr(box, side + "_team", None)
            if not hasattr(team, "team_name"):
                continue
            for player in getattr(box, side + "_lineup", []) or []:
                slot = getattr(player, "slot_position", None)
                if not slot or slot in BENCH:
                    continue
                bucket = (getattr(player, "stats", {}) or {}).get(str(day), {})
                stats = bucket.get("total") or {}
                if not stats or float(stats.get("MIN", 0) or 0) <= 0:
                    continue
                key = (player.playerId, day)
                if key in seen:
                    continue
                seen.add(key)
                date = bucket.get("date") or (getattr(player, "schedule", {}) or {}).get(str(day), {}).get("date")
                if date is None:
                    continue
                date = datetime.fromtimestamp(date.timestamp(), timezone.utc).astimezone(ZoneInfo("Asia/Jerusalem"))
                row = {"Player": player.name, "player_id": player.playerId, "Team": team.team_name,
                       "Week": week, "Day": day, "Date": date.strftime("%d/%m/%Y"), "Slot": slot}
                for cat in (*CATEGORIES, "FGA", "FTA", "FGM", "FTM"):
                    try:
                        value = float(stats[cat])
                        row[cat] = value if math.isfinite(value) else None
                    except (KeyError, TypeError, ValueError):
                        row[cat] = None
                rows.append(row)
    return rows


@st.cache_data(ttl=1800, show_spinner=False)
def load_player_records(_league, league_id, season, scoring_day):
    CACHE.mkdir(exist_ok=True)
    def fetch(week, day):
        path = CACHE / f"{league_id}_{season}_{day}_v1.json"
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
        boxes = _league.box_scores(matchup_period=week, scoring_period=day, matchup_total=False)
        rows = capture_player_day(boxes, week, day)
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
        temp.replace(path)
        return rows
    schedule = {int(week): [int(day) for day in days] for week, days in _league.matchup_ids.items()}
    periods = {day: week for week, days in schedule.items() for day in days if day < scoring_day}
    completed_weeks = sorted(week for week, days in schedule.items() if days and max(days) < scoring_day)
    rows, failed = [], []
    with ThreadPoolExecutor(max_workers=3) as pool:
        tasks = {pool.submit(fetch, week, day): day for day, week in periods.items()}
        for task in as_completed(tasks):
            try:
                rows.extend(task.result())
            except Exception:
                failed.append(tasks[task])
    return {
        "rows": rows,
        "failed_days": sorted(failed),
        "through_day": scoring_day - 1,
        "completed_weeks": completed_weeks,
        "failed_weeks": sorted({periods[day] for day in failed}.intersection(completed_weeks)),
    }


def render_player_records(payload, period="Daily"):
    payload = payload or {}
    st.markdown(f'<h3 class="records-section">{period} Player Highs</h3>', unsafe_allow_html=True)
    daily = period == "Daily"
    if daily and payload.get("failed_days"):
        st.warning("Some scoring days are missing: " + ", ".join(map(str, payload["failed_days"])))
    if not daily and payload.get("failed_weeks"):
        st.warning("Weeks with missing scoring days are excluded: " + ", ".join(map(str, payload["failed_weeks"])))
    df = pd.DataFrame(payload.get("rows", [])) if daily else weekly_player_totals(payload)
    if df.empty:
        st.info(f"No completed {period.lower()} player records are available.")
        return
    st.markdown('''<style>
:is(.st-key-player_records_row,.st-key-player_lows_row) .record-card {padding:14px 6px;min-height:260px;}
:is(.st-key-player_records_row,.st-key-player_lows_row) .record-label {font-size:12px;letter-spacing:.5px;}
:is(.st-key-player_records_row,.st-key-player_lows_row) .record-number {font-size:30px;margin:8px 0;}
:is(.st-key-player_records_row,.st-key-player_lows_row) .record-holder {font-size:12px;}
:is(.st-key-player_records_row,.st-key-player_lows_row) .record-meta {font-size:10px;}
</style>''', unsafe_allow_html=True)
    render_player_record_cards(df, period, negative=False)
    st.markdown(f'<h3 class="records-section">{period} Player Lows</h3>', unsafe_allow_html=True)
    render_player_record_cards(df, period, negative=True)


def render_player_record_cards(df, period, negative):
    daily = period == "Daily"
    time_key, unit = ("Day", "day") if daily else ("Week", "week")
    items = list(CATEGORIES.items())
    with st.container(key="player_lows_row" if negative else "player_records_row"):
        columns = st.columns(len(items), gap="small")
        for col, (cat, label) in zip(columns, items):
            with col:
                valid = df[df[cat].notna()]
                record_key = cat
                shooting = cat in ("FG%", "FT%")
                if shooting:
                    shot = cat.removesuffix("%")
                    made, attempts = f"{shot}M", f"{shot}A"
                    if negative:
                        valid = df[(df[attempts] > 0) & df[made].eq(0)]
                        record_key = attempts
                        label = f"Most misses · 0% {shot}"
                    else:
                        valid = valid[(valid[attempts] > 0) & ((valid[made] - valid[attempts]).abs() < 1e-7)]
                        record_key = made
                        label = f"Most makes · 100% {shot}"
                elif cat == "TO":
                    label = "Most turnovers" if daily or negative else "Fewest turnovers"
                if valid.empty:
                    if negative and shooting:
                        st.markdown(f'<div class="record-card"><div class="record-label">{cat} · {escape(label)}</div>'
                                    f'<div class="record-number">—</div><div class="record-meta">No qualifying {unit}s</div></div>',
                                    unsafe_allow_html=True)
                    continue

                lowest = (negative and not shooting and cat != "TO") or (cat == "TO" and not daily and not negative)
                best = valid[record_key].min() if lowest else valid[record_key].max()
                holders = valid[(valid[record_key] - best).abs() < 1e-7].sort_values([time_key, "Player"])
                count_zeroes = not shooting and best == 0
                if count_zeroes:
                    counts = holders.groupby("player_id")[time_key].nunique()
                    most_periods = counts.max()
                    winners = counts[counts == most_periods].index
                    holders = holders[holders.player_id.isin(winners)].drop_duplicates("player_id", keep="last")
                    holders = holders.sort_values(["Player", "player_id"])
                    label = "Turnovers · 0" if cat == "TO" else f"{label} · 0"
                    record_value = f"{most_periods} {unit if most_periods == 1 else unit + 's'}"
                elif shooting:
                    made_count = 0 if negative else int(best)
                    record_value = f"{made_count}/{int(best)}"
                else:
                    record_value = display_value(best, cat)

                def detail(row):
                    latest = "Latest " if count_zeroes else ""
                    team = short_name(row.Team) if daily else row.Team
                    when = f"{row.Date} · Week {int(row.Week)}" if daily else f"Week {int(row.Week)}"
                    return (f'<div class="record-holder">{escape(row.Player)}</div><div class="record-meta">'
                            f'{escape(team)} · {latest}{when}</div>')
                details = "".join(detail(row) for _, row in holders.head(3).iterrows())
                leader = holders.iloc[0]
                st.markdown(f'<div class="record-card"><div class="record-label">{cat} · {escape(label)}</div>'
                            f'<img src="https://a.espncdn.com/i/headshots/nba/players/full/{int(leader.player_id)}.png" '
                            f'alt="{escape(leader.Player, quote=True)}" loading="lazy" style="width:90px;height:65px;object-fit:contain;margin-top:10px;">'
                            f'<div class="record-number">{record_value}</div>{details}</div>', unsafe_allow_html=True)
                if len(holders) > 3:
                    with st.expander(f"All {len(holders)} shared records"):
                        columns = ["Player", "Team", "Date", "Week"] if daily else ["Player", "Team", "Week"]
                        table = holders[columns].copy()
                        if daily:
                            table["Team"] = table.Team.map(short_name)
                        if count_zeroes:
                            table = table.rename(columns={"Date": "Latest Date", "Week": "Latest Week"})
                        st.dataframe(table, hide_index=True, width="stretch")
