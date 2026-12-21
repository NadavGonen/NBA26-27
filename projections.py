"""Daily lineup projections, calculated once when dashboard data is loaded."""
from datetime import datetime, timezone
import math
from zoneinfo import ZoneInfo

CATEGORIES = ("PTS", "REB", "AST", "STL", "BLK", "3PM", "FG%", "FT%", "TO")
COUNTS = ("PTS", "REB", "AST", "STL", "BLK", "3PM", "TO", "FGM", "FGA", "FTM", "FTA")
BENCH = {"BE", "BN", "IR", "IL", "IL+", "FA"}


def category_winner(home, away, category):
    """Compare at the same precision shown in the matchup table; 0 is a tie."""
    if home is None or away is None:
        return 0
    precision = 3 if category in ("FG%", "FT%") else 1
    home, away = float(f"{home:.{precision}f}"), float(f"{away:.{precision}f}")
    if home == away:
        return 0
    return 1 if (home < away if category == "TO" else home > away) else -1


def category_score(home, away):
    if any(number(stats, cat) is None for stats in (home, away) for cat in CATEGORIES):
        return None
    winners = [category_winner(number(home, cat), number(away, cat), cat) for cat in CATEGORIES]
    return winners.count(1), winners.count(-1)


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
    from ml_projections import load_latest, game_projection, active_model_stamp
    from injury_updates import latest_injuries, reported_out_today
    ml_payload = load_latest()
    injury_payload = latest_injuries()
    week = int(league.currentMatchupPeriod)
    today = int(league.current_week)
    now = datetime.now(timezone.utc)
    boxes = league.box_scores(week)
    players = {p.playerId: p for team in league.teams for p in team.roster}
    periods = remaining_matchup_periods(league, week)
    rows, issues, additions = [], [], {}
    from lineup_forecast import fill_slots, budgets
    vacancies = {}
    try:
        limits = budgets(league, week, periods)
    except Exception as error:
        limits = {}
        issues.append(f"Acquisition estimate unavailable ({type(error).__name__})")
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
                def unavailable(p):
                    return (day == today and getattr(p, "injuryStatus", "") in
                            ("OUT", "INJURED_RESERVE", "SUSPENDED", "SUSPENSION")) or reported_out_today(injury_payload, league, p.playerId, day)

                picks, empty = fill_slots(lineup, players, day, now, unavailable,
                                          lambda p: averages(p, league.year)[0]["PTS"])
                active.extend(p for p in lineup if p.playerId in picks)
                if lineup and any((g := (getattr(p, "schedule", {}) or {})).get(str(day), g.get(day, {})).get("date")
                                  and g.get(str(day), g.get(day, {}))["date"].timestamp() > now.timestamp()
                                  for p in players.values()):
                    vacancies[team.team_id] = vacancies.get(team.team_id, 0) + empty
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
                    prediction = game_projection(ml_payload, league, player.playerId, day)
                    if prediction is not None:
                        avg = {key: prediction[key] for key in COUNTS}
                        source = "Validated ML / baseline blend"
                    if unavailable(player):
                        avg = dict.fromkeys(COUNTS, 0.0)
                        source = "Unavailable today"
                    total = additions.setdefault(team.team_id, dict.fromkeys(COUNTS, 0.0))
                    for key in COUNTS:
                        total[key] += avg[key]
                    rows.append({"Day": day, "Game time (UTC)": datetime.fromtimestamp(date.timestamp(), timezone.utc).isoformat(),
                                 "Team": team.team_name, "Player": entry.name,
                                 "Slot": picks.get(entry.playerId, entry.slot_position),
                                 "Source": ("Suggested · " if entry.playerId in picks else "") + source, **avg})
    for tid, budget in limits.items():
        profile = budget["profile"]
        count = min(vacancies.get(tid, 0), budget["expected"])
        budget["expected"] = count
        if count and profile["adds"]:
            extra = additions.setdefault(tid, dict.fromkeys(COUNTS, 0.0))
            for stat, total in zip(COUNTS, profile["totals"]):
                extra[stat] += count * total / profile["adds"]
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
        key = (week, box.home_team.team_id, box.away_team.team_id)
        results[key] = {"totals": totals, "score": category_score(totals["home"], totals["away"]),
                        "warnings": sorted(set(warnings))}
    return {"results": results, "players": rows, "acquisitions": limits, "loaded_at": now.isoformat(), "week": week,
            "days_remaining": sum(day >= today for day in periods),
            "ml_stamp": active_model_stamp(ml_payload, league),
            "injury_stamp": (injury_payload or {}).get("checked_at", "")}


def remaining_matchup_periods(league, week):
    """ESPN's score map contains elapsed days only; extend to the final Sunday.

    League settings map each matchup to one or more Monday–Sunday NBA weeks.
    Schedule timestamps identify the US game date, including games after midnight
    in the user's local timezone.
    """
    observed = sorted(int(day) for day in league.matchup_ids.get(week, []))
    if not observed:
        return []
    anchor = observed[0]
    for team in league.teams:
        for player in team.roster:
            schedule = getattr(player, "schedule", {}) or {}
            date = schedule.get(str(anchor), schedule.get(anchor, {})).get("date")
            if date is None:
                continue
            game_date = datetime.fromtimestamp(date.timestamp(), ZoneInfo("America/New_York"))
            settings = getattr(league, "settings", None)
            weeks = getattr(settings, "matchup_periods", {}).get(str(week), [week])
            last = anchor + (6 - game_date.weekday()) + 7 * (len(weeks) - 1)
            return list(range(anchor, max(last, observed[-1]) + 1))
    raise ValueError("Cannot determine full matchup dates from NBA schedules")
