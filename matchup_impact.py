"""Experimental opponent splits for the comparison table, isolated from forecasts."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from statistics import mean
from zoneinfo import ZoneInfo
import logging
import json
from ml_projections import CACHE

import requests
import streamlit as st

from injury_impact import TEAM_IDS, injury_feed, player_games
from matchup_history import ROOT, write_record
from projections import CATEGORIES, COUNTS

BASE = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/"
LOG = logging.getLogger(__name__)
EAST = ZoneInfo("America/New_York")


def get_json(path):
    for attempt in range(2):
        try:
            response = requests.get(BASE + path, timeout=(5, 10))
            response.raise_for_status()
            return response.json()
        except requests.RequestException as exc:
            if attempt or (exc.response is not None and exc.response.status_code < 500):
                raise


def timestamp(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


@st.cache_data(ttl=1800, max_entries=60, show_spinner=False)
def recent_games(team, season):
    path = CACHE / "opponents" / f"{int(team)}_{int(season)}" / "final.json"
    try:
        games = fetch_schedule(team, season)
    except (requests.RequestException, ValueError, KeyError, IndexError):
        if path.exists() and 0 <= datetime.now(timezone.utc).timestamp() - path.stat().st_mtime < 86400:
            return json.loads(path.read_text(encoding="utf8"))
        raise
    if games:
        optional(write_record, path, games)
    return games


def fetch_schedule(team, season):
    data = get_json(f"teams/{team}/schedule?season={season}&seasontype=2")
    completed = [(e["date"], str(e["id"])) for e in data["events"]
                 if e["competitions"][0]["status"]["type"]["completed"]]
    return sorted(completed, reverse=True)[:10]


def player_line(keys, athlete):
    stats = dict(zip(keys, athlete["stats"]))
    minutes = sum(float(v) / 60**i for i, v in enumerate(str(stats["minutes"]).split(":")))
    row = {"MIN": minutes}
    for field, cat in zip(("points", "rebounds", "assists", "steals", "blocks", "turnovers"),
                          ("PTS", "REB", "AST", "STL", "BLK", "TO")):
        row[cat] = float(stats[field])
    for field, prefix in (("fieldGoals", "FG"), ("freeThrows", "FT"), ("threePointFieldGoals", "3P")):
        made, attempts = stats[f"{field}Made-{field}Attempted"].split("-")
        row[prefix+"M"], row[prefix+"A"] = float(made), float(attempts)
    return int(athlete["athlete"]["id"]), row


@st.cache_data(ttl=86400, max_entries=400, show_spinner=False)
def box_lines(event):
    path = CACHE / "opponents" / "games" / f"{int(event)}.json"
    if path.exists():
        try:
            teams, possessions = json.loads(path.read_text(encoding="utf8"))
            return {k: {int(pid): row for pid, row in rows.items()} for k, rows in teams.items()}, possessions
        except (OSError, ValueError, TypeError, AttributeError):
            LOG.warning("Unreadable game cache for %s", event)
    result = fetch_box(event)
    optional(write_record, path, result)
    return result


def fetch_box(event):
    data = get_json(f"summary?event={event}")
    if not data["header"]["competitions"][0]["status"]["type"]["completed"]:
        raise ValueError("Unfinished game")
    teams = {}
    for group in data["boxscore"]["players"]:
        stats = group["statistics"][0]
        lines = {}
        for athlete in stats["athletes"]:
            if athlete.get("didNotPlay") or not athlete.get("stats"):
                continue
            pid, row = player_line(stats["keys"], athlete)
            if row["MIN"] > 0:
                lines[pid] = row
        teams[str(group["team"]["id"])] = lines
    possessions = []
    for group in data["boxscore"]["teams"]:
        stats = {s["name"]: s["displayValue"] for s in group["statistics"]}
        fga = float(stats["fieldGoalsMade-fieldGoalsAttempted"].split("-")[1])
        fta = float(stats["freeThrowsMade-freeThrowsAttempted"].split("-")[1])
        possessions.append(fga + .44 * fta - float(stats["offensiveRebounds"]) + float(stats["totalTurnovers"]))
    if len(teams) != 2 or len(possessions) != 2 or min(possessions) <= 0:
        raise ValueError("Incomplete game")
    return teams, mean(possessions)


def baseline_pool(players, season):
    pool = {}
    for p in players:
        avg = (p.stats.get(f"{season}_total") or {}).get("avg") or {}
        if (avg.get("MIN") or 0) > 0 and (avg.get("GP") or 0) >= 3 and all(avg.get(k) is not None for k in COUNTS):
            pool[p.playerId] = (p.position, avg)
    return pool


def estimate(pid, opponent, boxes, pool, baseline):
    """Minute-matched opponent production. Shrink small samples toward zero."""
    if pid not in pool:
        return None
    position, profile = pool[pid]
    actual, expected = (dict.fromkeys(COUNTS, 0.) for _ in range(2))
    peers, events, pace, defense, margins = set(), [], [], [], []
    for event, (teams, possessions) in boxes.items():
        if opponent not in teams:
            continue
        lines = next(rows for team, rows in teams.items() if team != opponent)
        minutes = sum(r["MIN"] for r in lines.values())
        if minutes < 225:
            continue
        margins.append(abs(sum(r["PTS"] for r in lines.values()) - sum(r["PTS"] for r in teams[opponent].values())))
        pace.append(possessions * 240 / minutes)
        defense.append(100 * sum(r["PTS"] for r in lines.values()) / possessions)
        for other, line in lines.items():
            if other not in pool or pool[other][0] != position:
                continue
            avg = pool[other][1]
            peers.add(other)
            events.append(event)
            for k in COUNTS:
                actual[k] += line[k]
                expected[k] += avg[k] * line["MIN"] / avg["MIN"]
    games = len(set(events))
    if games < 5 or len(peers) < 5 or len(events) < 8:
        return None
    # Ten neutral games of prior weight; this is an estimate, not a win probability.
    shrink = games / (games + 10)
    changes, weights, adjusted = {}, {}, {}
    for cat in CATEGORIES:
        if cat.endswith("%"):
            made, attempts = cat[:2]+"M", cat[:2]+"A"
            if not actual[attempts] or not expected[made] or not baseline[attempts]:
                continue
            ratio = (actual[made] / actual[attempts]) / (expected[made] / expected[attempts])
            base = baseline[made] / baseline[attempts]
            volume = attempts
        else:
            if not expected[cat]:
                continue
            ratio = actual[cat] / expected[cat]
            base, volume = baseline[cat], cat
        if not base:
            continue
        delta = (ratio - 1) * shrink
        if cat.endswith("%"):
            delta = min(delta, 1 / base - 1)
        changes[cat] = 100 * delta
        adjusted[cat] = base * (1 + delta)
        # Emphasize the player's high-volume skills relative to position peers.
        rate = profile[volume] / profile["MIN"]
        norm = mean(pool[i][1][volume] / pool[i][1]["MIN"] for i in peers)
        weights[cat] = min(2., rate / norm) if norm else 1.
    if len(changes) < 5 or not sum(weights.values()):
        return None
    impact = sum(weights[k] * v * (-1 if k == "TO" else 1) for k, v in changes.items()) / sum(weights.values())
    return dict(position=position, games=games, appearances=len(events), peers=len(peers),
                pace=mean(pace), defense=mean(defense), large_margins=sum(v >= 15 for v in margins), games_seen=len(margins), changes=changes, weights=weights,
                impact=impact, adjusted=adjusted, baseline=baseline)


def category_deltas(result):
    """Use counting units and percentage points, not relative changes."""
    base = result["baseline"]
    deltas = {}
    for cat, adjusted in result["adjusted"].items():
        if cat.endswith("%"):
            rate = base[cat[:2] + "M"] / base[cat[:2] + "A"]
            deltas[cat] = (adjusted - rate) * 100
        else:
            deltas[cat] = adjusted - base[cat]
    return deltas


def describe(result):
    change = result["impact"]
    label = f"{change:+.1f}%" if abs(change) >= .05 else "0.0%"
    detail = (f"{result['opponent']} · {result['position']} · {result['games']} games, "
              f"{result['peers']} players, {result['appearances']} appearances. "
              f"Estimated pace {result['pace']:.1f} · Points allowed per 100 possessions {result['defense']:.1f}. "
              + " · ".join(f"{k} {result['changes'][k]:+.1f}%" if k in result["changes"] else f"{k} —"
                           for k in CATEGORIES))
    return label, detail + ". " + result["context"]


def optional(fn, *args):
    try:
        return fn(*args)
    except Exception as exc:
        LOG.warning("Matchup data unavailable for %s: %s", fn.__name__, exc)
        return None


def opponent_code(p, day, schedule=None):
    game = p.schedule.get(str(day), p.schedule.get(day, {})) or {}
    opponent = game.get("team")
    if opponent not in TEAM_IDS:
        own = int(TEAM_IDS.get(getattr(p, "proTeam", None), 0))
        dates = (schedule or {}).get(own, {})
        fixtures = dates.get(str(day), dates.get(day, []))
        if fixtures:
            other = next((str(fixtures[0].get(k)) for k in ("homeProTeamId", "awayProTeamId")
                          if str(fixtures[0].get(k)) != str(own)), None)
            opponent = next((name for name, code in TEAM_IDS.items() if code == other), None)
    return opponent


def matchup_impacts(players, starts, season, day, league_id, pool, today, schedule=None, deltas=None):
    if not players:
        return {}
    opponents = {p.playerId: opponent_code(p, day, schedule) for p in players}
    ids = {TEAM_IDS[o] for o in opponents.values() if o in TEAM_IDS}
    now = datetime.now(timezone.utc)
    with ThreadPoolExecutor(max_workers=4) as executor:
        schedules = dict(zip(ids, executor.map(lambda t: optional(recent_games, t, season), ids)))
        events = {event for games in schedules.values() for date, event in games or [] if timestamp(date) < now}
        boxes = dict(zip(events, executor.map(lambda e: optional(box_lines, e), events)))
        logs = list(executor.map(lambda p: optional(player_games, p.playerId, season), players))
    feed = optional(injury_feed)
    now = datetime.now(timezone.utc)
    output = {}
    for p, log in zip(players, logs):
        pid = p.playerId
        opp = opponents[pid]
        team_id = TEAM_IDS.get(opp)
        if not team_id:
            output[pid] = ("No opponent", "ESPN did not identify the opponent for this game.")
            continue
        if not schedules.get(team_id):
            output[pid] = ("Schedule missing", f"{opp} · ESPN schedule unavailable. Retry shortly.")
            continue
        sample = {e: boxes[e] for _, e in schedules[team_id] if boxes.get(e)}
        if not sample:
            output[pid] = ("No box scores", f"{opp} · ESPN returned no usable completed game data.")
            continue
        try:
            result = estimate(pid, team_id, sample, pool, today[pid])
        except (ValueError, TypeError, KeyError, ArithmeticError, StopIteration):
            LOG.exception("Matchup calculation failed for player %s", pid)
            output[pid] = ("Data error", f"{opp} · Incomplete player or team statistics.")
            continue
        if not result:
            output[pid] = ("Limited data", f"{opp} · {p.position} · Need player averages and 8 appearances "
                           "from at least 5 players across 5 games at this position.")
            continue
        try:
            context = matchup_context(p, schedule, day, team_id, result, log, now, starts, feed)
        except (ValueError, TypeError, KeyError, IndexError, AttributeError):
            LOG.exception("Optional context missing for %s", pid)
            context = []
        saved = datetime.now(timezone.utc)
        result.update(opponent=opp, context=" · ".join(context), game_start=starts[pid].isoformat(),
                      saved_at=saved.isoformat(), player_id=pid, player=p.name, version=1)
        output[pid] = describe(result)
        if deltas is not None:
            deltas[pid] = category_deltas(result)
        if saved < starts[pid]:
            folder = ROOT.parent / "matchup_impact" / str(league_id) / str(season) / str(day)
            optional(write_record, folder / f"{pid}_{opp}.json", result)
    return output



def matchup_context(p, schedule, day, team_id, result, log, now, starts, feed):
    pid = p.playerId
    opp = next(name for name, code in TEAM_IDS.items() if code == team_id)
    context = []
    team_schedule = (schedule or {}).get(int(TEAM_IDS.get(p.proTeam, 0)), {})
    fixtures = team_schedule.get(str(day), team_schedule.get(day, []))
    if fixtures:
        context.append("Home" if str(fixtures[0]["awayProTeamId"]) == team_id else "Away")
    context.append(f"15+ point margins: {result['large_margins']}/{result['games_seen']} games")
    if log:
        prior = [g for g in log if g["opponent"] == team_id and timestamp(g["date"]) < now]
        if prior:
            context.append(f"vs {opp}: {mean(g['PTS'] for g in prior):.1f} PTS in {len(prior)} games")
        dates = [timestamp(g["date"]).astimezone(EAST).date() for g in log if timestamp(g["date"]) < now]
        if dates:
            gap = (starts[pid].astimezone(EAST).date() - max(dates)).days
            context.append("Back-to-back" if gap == 1 else f"Rest days: {max(0, gap-1)}")
    if feed and feed.get("source_updated_at") and 0 <= (now-timestamp(feed["source_updated_at"])).total_seconds() <= 21600:
        out = [r["name"] for r in feed["reports"].values() if r["team_id"] == team_id and r["status"] == "OUT"]
        context.append("Opponent OUT: " + (", ".join(out) or "None listed"))
    return context
