"""Observational minutes splits for Compare players. Never modify projections."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from statistics import mean
import logging

import requests
import streamlit as st
from espn_api.basketball.constant import PRO_TEAM_MAP
from injury_updates import parse_reports
from ml_projections import parse_log
from matchup_history import ROOT, write_record
from rotation_impact import combine, depth_chart, rotation_minutes

TEAM_IDS = {abbr: str(key) for key, abbr in PRO_TEAM_MAP.items() if key}
LOG = logging.getLogger(__name__)


@st.cache_data(ttl=900, show_spinner=False)
def injury_feed():
    response = requests.get("https://site.api.espn.com/apis/site/v2/sports/basketball/nba/injuries",
                            timeout=(3, 6))
    response.raise_for_status()
    data = response.json()
    if not data.get("injuries"):
        raise ValueError("Missing injury feed")
    return parse_reports(data, datetime.now(timezone.utc))


@st.cache_data(ttl=1800, max_entries=500, show_spinner=False)
def player_games(pid, year):
    url = f"https://site.web.api.espn.com/apis/common/v3/sports/basketball/nba/athletes/{pid}/gamelog"
    response = requests.get(url, params={"season": year}, timeout=(3, 6))
    response.raise_for_status()
    return parse_log(response.json(), pid, year)


def split_minutes(games, teammate_logs, team_id, now):
    """Compare appearances with all listed teammates vs without all of them."""
    def eligible(rows):
        return {r["event_id"]: r for r in rows if r["team"] == team_id and
                datetime.fromisoformat(r["date"].replace("Z", "+00:00")) < now}
    own = eligible(games)
    others = [eligible(rows) for rows in teammate_logs]
    if not own or not others or not all(others):
        return None
    # Avoid counting games before a teammate first appeared for this team.
    start = max(min(row["date"] for row in log.values()) for log in others)
    together, missing = [], []
    for event, row in own.items():
        if row["date"] < start:
            continue
        appearances = sum(event in log for log in others)
        if appearances == len(others):
            together.append(row)
        elif not appearances:
            missing.append(row)
    if min(len(together), len(missing)) < 3:
        return None

    def averages(rows):
        return {k: mean(r[k] for r in rows) for k in ("MIN", "PTS", "REB", "AST", "FGA")}
    before, after = averages(together), averages(missing)
    return dict(with_games=len(together), without_games=len(missing), with_team=before,
                without_team=after, season_minutes=mean(r["MIN"] for r in own.values()),
                change=100 * (after["MIN"] / before["MIN"] - 1))


def assess(player, reports, logs, now):
    team_id = TEAM_IDS.get(player.proTeam)
    if not team_id:
        return "Unknown", "NBA team unavailable.", None
    if reports.get(str(player.playerId), {}).get("status") == "OUT":
        return "Out", "Player is listed out.", None
    teammates = [r for r in reports.values() if r["team_id"] == team_id
                 and r["player_id"] != player.playerId and r["status"] == "OUT"]
    if not teammates:
        return "No OUT", "No teammates listed OUT. Questionable players are excluded.", None
    names = ", ".join(r["name"] + (f" ({r['position']})" if r["position"] else "") for r in teammates)
    ids = [r["player_id"] for r in teammates]
    games = logs.get(player.playerId, [])
    split = split_minutes(games, [logs.get(pid, []) for pid in ids], team_id, now)
    partial = False
    scope = f"OUT: {names}."
    if not split and len(ids) > 1:
        # Pick by sample coverage only, never by the size or sign of the effect.
        candidates = []
        for teammate in teammates:
            single = split_minutes(games, [logs.get(teammate["player_id"], [])], team_id, now)
            if single:
                n, m = single["with_games"], single["without_games"]
                candidates.append((min(n, m), n + m, teammate, single))
        if candidates:
            _, _, chosen, split = max(candidates, key=lambda item: item[:2])
            partial = True
            scope = f"* {chosen['name']} only. Other absences not modeled."
            split["compared_ids"] = [chosen["player_id"]]
    if not split:
        return "Limited data", f"OUT: {names}. No split with 3 games on each side.", None
    split["out_ids"] = ids
    split.setdefault("compared_ids", ids)
    a, b = split["with_team"], split["without_team"]
    text = (f"{scope} With ({split['with_games']} games) → without ({split['without_games']} games): "
            + " · ".join(f"{k} {a[k]:.1f} → {b[k]:.1f}" for k in a))
    return f"{split['change']:+.1f}%" + ("*" if partial else ""), text, split


def injury_summary(player, reports, chart, split):
    team_id = TEAM_IDS.get(player.proTeam)
    positions = ("PG", "SG", "SF", "PF", "C")
    absent = []
    for report in reports.values():
        pid = report["player_id"]
        if not team_id or report["team_id"] != team_id or pid == player.playerId or report["status"] != "OUT":
            continue
        roles = [pos for pos in positions if pid in chart.get(pos, [])]
        absent.append((report["name"], "/".join(roles) or report.get("position") or "—"))
    minutes = None
    if split:
        if "rotation" in split:
            minutes = (split["rotation"]["base"], split["estimated_minutes"])
        else:
            minutes = (split["with_team"]["MIN"], split["without_team"]["MIN"])
    return {"minutes": minutes, "out": absent}


def impacts(players, starts, season, day, league_id, baselines=None, schedule_loader=None, summaries=None):
    if not players:
        return {}
    try:
        feed = injury_feed()
        now = datetime.now(timezone.utc)
        stamp = datetime.fromisoformat(feed["source_updated_at"].replace("Z", "+00:00"))
        if not 0 <= (now - stamp).total_seconds() <= 21600:
            raise ValueError("Stale report")
        reports = feed["reports"]
        needed = set()
        teams = {}
        for p in players:
            absent = [r["player_id"] for r in reports.values() if r["status"] == "OUT"
                      and r["team_id"] == TEAM_IDS.get(p.proTeam) and r["player_id"] != p.playerId]
            if absent:
                needed.update([p.playerId, *absent])
                teams.setdefault(TEAM_IDS[p.proTeam], set()).update(absent)

        def fetch(pid):
            try:
                return pid, player_games(pid, season)
            except (requests.RequestException, ValueError, KeyError, TypeError):
                return pid, []
        def roster(team_id):
            try:
                chart = depth_chart(team_id, season)
                events = {event for date, event in schedule_loader(team_id, season)
                          if datetime.fromisoformat(date.replace("Z", "+00:00")) < now}
                return chart, events
            except Exception:
                LOG.exception("No rotation data for NBA team %s", team_id)
                return {}, set()

        rotations, charts = {}, {}
        with ThreadPoolExecutor(max_workers=4) as pool:
            jobs = {tid: pool.submit(roster, tid) for tid in teams if baselines and schedule_loader}
            logs = dict(pool.map(fetch, needed))
            for tid, job in jobs.items():
                chart, events = job.result()
                charts[tid] = chart
                rotations.update(rotation_minutes(chart, events, tid, teams[tid], logs, baselines))
        output = {}
        for p in players:
            pid = p.playerId
            history = assess(p, reports, logs, now)
            label, detail, split = combine(history, rotations.get(pid), p, reports)
            output[pid] = (label, detail)
            if summaries is not None:
                summaries[pid] = injury_summary(p, reports, charts.get(TEAM_IDS.get(p.proTeam), {}), split)
            saved = datetime.now(timezone.utc)
            if split and saved < starts[pid]:
                path = ROOT.parent / "injury_impact" / str(league_id) / str(season) / str(day)
                try:
                    write_record(path / f"v2_{pid}_{stamp.strftime('%Y%m%dT%H%M%SZ')}.json",
                                 dict(player_id=pid, name=p.name, nba_team=p.proTeam,
                                      game_start=starts[pid].isoformat(), saved_at=saved.isoformat(),
                                      report_at=stamp.isoformat(), **split))
                except OSError:
                    LOG.exception("Could not save injury split")
        return output
    except Exception:
        LOG.exception("Injury comparison unavailable")
        return {p.playerId: ("Unavailable", "Could not verify a recent ESPN report.") for p in players}
