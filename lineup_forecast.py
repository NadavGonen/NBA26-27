"""Fill only unused ESPN slots and estimate first-day production from adds."""
import json
from pathlib import Path

SLOTS = ("G","G","F","F","C","UT")


def fill_slots(lineup, players, day, now, unavailable, rank):
    free = list(SLOTS)
    candidates = []
    for entry in lineup:
        slot = getattr(entry, "slot_position", None)
        player = players.get(entry.playerId, entry)
        schedule = getattr(player, "schedule", {}) or {}
        date = schedule.get(str(day), schedule.get(day, {})).get("date")
        if not date:
            continue
        locked = date.timestamp() <= now.timestamp()
        if slot in free and (locked or not unavailable(player)):
            free.remove(slot)
        elif slot in ("BE","BN") and not locked and not unavailable(player):
            candidates.append((entry, player))
    # Keep the best legal bench combination for each subset of vacancies.
    states = {0: (0, {})}
    for entry, player in candidates:
        value = rank(player)
        for mask, (score, picks) in list(states.items()):
            for i, slot in enumerate(free):
                bit = 1 << i
                if mask & bit or slot not in (getattr(player,"eligibleSlots",None) or []):
                    continue
                if score + value > states.get(mask | bit, (-1,))[0]:
                    states[mask | bit] = score + value, {**picks, entry.playerId:slot}
    _, picks = max(states.values(), key=lambda s:(len(s[1]),s[0]))
    return picks, len(free)-len(picks)


def budgets(league, week, periods):
    if (getattr(league,"league_id",None), league.year) != (258148190,2027) or week <= 9:
        return {}
    data = league.espn_request.league_get(params={"view":["mSettings","mTeam"]})
    settings = data["settings"]["acquisitionSettings"]
    limit = int(settings["matchupAcquisitionLimit"])
    if limit < 0:
        return {}
    if settings["matchupLimitPerScoringPeriod"]:
        limit *= len(periods)
    profiles = json.loads(Path(__file__).with_name("adds_258148190_2027_w6_9.json").read_text())
    # Pool raw totals so each acquisition carries equal weight across the league.
    profile = {
        "adds": sum(p["adds"] for p in profiles.values()),
        "totals": [sum(column) for column in zip(*(p["totals"] for p in profiles.values()))],
    }
    result = {}
    for team in data["teams"]:
        counts = team["transactionCounter"]["matchupAcquisitionTotals"]
        used = counts.get(str(week),0)
        history = sum(counts.get(str(w),0) for w in range(week-4,week))
        capacity = sum(len(league.matchup_ids[w]) for w in range(week-4,week))
        result[team["id"]] = dict(remaining=max(0,limit-used), limit=limit,
            weekly_rate=min(limit, limit*history/capacity),
            expected=max(0,min(limit-used, limit*history/capacity-used)),
            profile=profile)
    return result
