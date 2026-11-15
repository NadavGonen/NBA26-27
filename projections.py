"""Daily lineup projections, calculated once when dashboard data is loaded."""
from datetime import datetime, timezone
import math

CATEGORIES = ("PTS", "REB", "AST", "STL", "BLK", "3PM", "FG%", "FT%", "TO")
COUNTS = ("PTS", "REB", "AST", "STL", "BLK", "3PM", "TO", "FGM", "FGA", "FTM", "FTA")
BENCH = {"BE", "BN", "IR", "IL", "IL+", "FA"}


def number(stats, key):
    value = stats.get(key)
    value = value.get("value") if isinstance(value, dict) else value
    try:
        value = float(value)
        return value if math.isfinite(value) else None
    except (TypeError, ValueError):
        return None


def averages(player, year):
    """Prefer current-season averages, with per-stat ESPN projection fallback."""
    stats = getattr(player, "stats", {}) or {}
    season = stats.get(f"{year}_total", {}).get("avg") or {}
    fallback = stats.get(f"{year}_projected", {}).get("avg") or {}
    result, sources = {}, set()
    for key in COUNTS:
        value = number(season, key)
        source = "Current season"
        if value is None:
            value = number(fallback, key)
            source = "ESPN projection"
        if value is None:
            source = "Missing (zero contribution)"
        result[key] = value or 0.0
        sources.add(source)
    return result, " / ".join(sorted(sources))


def load_projections(league):
    week = int(league.currentMatchupPeriod)
    today = int(league.current_week)
    now = datetime.now(timezone.utc)
    boxes = league.box_scores(week)
    players = {p.playerId: p for team in league.teams for p in team.roster}
    periods = sorted(int(day) for day in league.matchup_ids.get(week, []))
    rows, issues, additions = [], [], {}
    for day in periods:
        if day < today:
            continue
        try:
            daily = league.box_scores(matchup_period=week, scoring_period=day, matchup_total=False)
        except Exception as error:
            issues.append(f"Day {day}: daily lineup unavailable ({type(error).__name__})")
            continue
        for matchup in daily:
            for side in ("home", "away"):
                team = getattr(matchup, f"{side}_team", None)
                if not hasattr(team, "team_id"):
                    continue
                lineup = getattr(matchup, f"{side}_lineup", []) or []
                if not lineup:
                    issues.append(f"Day {day}: lineup missing for {team.team_name}")
                active = [p for p in lineup if getattr(p, "slot_position", None) not in BENCH
                          and getattr(p, "slot_position", None)]
                if len(active) > 6:
                    issues.append(f"Day {day}: more than six active players for {team.team_name}; excluded")
                    continue
                seen = set()
                for entry in active:
                    if entry.playerId in seen:
                        continue
                    seen.add(entry.playerId)
                    player = players.get(entry.playerId)
                    if player is None:
                        issues.append(f"Missing season stats for {entry.name}")
                        player = entry
                    schedule = getattr(player, "schedule", {}) or {}
                    game = schedule.get(str(day), schedule.get(day, {}))
                    date = game.get("date")
                    # Player dates are local naive datetimes in espn-api.
                    if date is None or date.timestamp() <= now.timestamp():
                        continue
                    avg, source = averages(player, league.year)
                    total = additions.setdefault(team.team_id, dict.fromkeys(COUNTS, 0.0))
                    for key in COUNTS:
                        total[key] += avg[key]
                    rows.append({"Day": day, "Game time (UTC)": datetime.fromtimestamp(date.timestamp(), timezone.utc).isoformat(),
                                 "Team": team.team_name, "Player": entry.name,
                                 "Slot": entry.slot_position, "Source": source, **avg})
    results = {}
    for box in boxes:
        if not all(hasattr(getattr(box, f"{side}_team", None), "team_id") for side in ("home", "away")):
            continue
        totals, warnings = {}, list(issues)
        for side in ("home", "away"):
            team = getattr(box, f"{side}_team")
            actual = getattr(box, f"{side}_stats", {}) or {}
            extra = additions.get(team.team_id, dict.fromkeys(COUNTS, 0.0))
            final = {}
            for key in COUNTS:
                value = number(actual, key)
                if value is None:
                    warnings.append(f"{team.team_name}: missing current {key}")
                final[key] = value + extra[key] if value is not None else None
            for percent, made, attempts in (("FG%", "FGM", "FGA"), ("FT%", "FTM", "FTA")):
                if final[made] is not None and final[attempts] is not None:
                    final[percent] = final[made] / final[attempts] if final[attempts] else 0.0
                else:
                    final[percent] = number(actual, percent) if not extra[attempts] else None
            totals[side] = final
        wins = [0, 0]
        complete = all(totals[side].get(cat) is not None for side in totals for cat in CATEGORIES)
        for cat in CATEGORIES:
            h, a = totals["home"][cat], totals["away"][cat]
            if h is not None and a is not None and not math.isclose(h, a, abs_tol=1e-8):
                wins[0 if (h < a if cat == "TO" else h > a) else 1] += 1
        key = (week, box.home_team.team_id, box.away_team.team_id)
        results[key] = {"totals": totals, "score": tuple(wins) if complete else None,
                        "warnings": sorted(set(warnings))}
    return {"results": results, "players": rows, "loaded_at": now.isoformat(), "week": week}
