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
from records_view import CATEGORIES, short_name, display_value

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
    periods = {int(day): int(week) for week, days in _league.matchup_ids.items() for day in days if int(day) < scoring_day}
    rows, failed = [], []
    with ThreadPoolExecutor(max_workers=3) as pool:
        tasks = {pool.submit(fetch, week, day): day for day, week in periods.items()}
        for task in as_completed(tasks):
            try:
                rows.extend(task.result())
            except Exception:
                failed.append(tasks[task])
    return {"rows": rows, "failed_days": sorted(failed), "through_day": scoring_day - 1}


def render_player_records(payload):
    st.divider()
    st.markdown('<h2 style="text-align:center;margin:24px 0;">Player Records</h2>', unsafe_allow_html=True)
    if not payload or not payload.get("rows"):
        st.info("Refresh data to load individual records from completed daily active lineups.")
        return
    if payload.get("failed_days"):
        st.warning("Some scoring days are missing: " + ", ".join(map(str, payload["failed_days"])))
    df = pd.DataFrame(payload["rows"])
    items = list(CATEGORIES.items())
    st.markdown('''<style>
.st-key-player_records_row .record-card {padding:14px 6px;min-height:260px;}
.st-key-player_records_row .record-label {font-size:12px;letter-spacing:.5px;}
.st-key-player_records_row .record-number {font-size:30px;margin:8px 0;}
.st-key-player_records_row .record-holder {font-size:12px;}
.st-key-player_records_row .record-meta {font-size:10px;}
</style>''', unsafe_allow_html=True)
    with st.container(key="player_records_row"):
        columns = st.columns(len(items), gap="small")
        for col, (cat, label) in zip(columns, items):
            with col:
                valid = df[df[cat].notna()]
                record_key = cat
                if cat == "FG%":
                    valid = valid[(valid.FGA > 0) & ((valid.FGM - valid.FGA).abs() < 1e-7)]
                    record_key = "FGM"
                    label = "Most makes · 100% FG"
                elif cat == "FT%":
                    valid = valid[(valid.FTA > 0) & ((valid.FTM - valid.FTA).abs() < 1e-7)]
                    record_key = "FTM"
                    label = "Most makes · 100% FT"
                elif cat == "TO":
                    label = "Most turnovers"
                if valid.empty:
                    continue
                best = valid[record_key].max()
                holders = valid[(valid[record_key] - best).abs() < 1e-7].sort_values(["Day", "Player"])
                record_value = f"{int(best)}/{int(best)}" if cat in ("FG%", "FT%") else display_value(best, cat)
                def detail(row):
                    return (f'<div class="record-holder">{escape(row.Player)}</div><div class="record-meta">'
                            f'{escape(short_name(row.Team))} · {row.Date} · Week {int(row.Week)}</div>')
                details = "".join(detail(row) for _, row in holders.head(3).iterrows())
                leader = holders.iloc[0]
                st.markdown(f'<div class="record-card"><div class="record-label">{cat} · {escape(label)}</div>'
                            f'<img src="https://a.espncdn.com/i/headshots/nba/players/full/{int(leader.player_id)}.png" '
                            f'alt="{escape(leader.Player, quote=True)}" loading="lazy" style="width:90px;height:65px;object-fit:contain;margin-top:10px;">'
                            f'<div class="record-number">{record_value}</div>{details}</div>', unsafe_allow_html=True)
                if len(holders) > 3:
                    with st.expander(f"All {len(holders)} shared records"):
                        table = holders[["Player", "Team", "Date", "Week"]].copy()
                        table["Team"] = table.Team.map(short_name)
                        st.dataframe(table, hide_index=True, use_container_width=True)
