"""Measure first-day production for new roster IDs in completed matchups."""
from concurrent.futures import ThreadPoolExecutor
import requests
import json
from pathlib import Path

URL = "https://lm-api-reads.fantasy.espn.com/apis/v3/games/fba/seasons/2027/segments/0/leagues/258148190"

def daily(day):
    response = requests.get(URL, params={"view":["mMatchup","mMatchupScore"],"scoringPeriodId":day}, timeout=30)
    response.raise_for_status()
    teams = {}
    for game in response.json()["schedule"]:
        for side in ("home","away"):
            team = game.get(side,{})
            entries = team.get("rosterForCurrentScoringPeriod",{}).get("entries",[])
            if not entries:
                continue
            roster = teams[team["teamId"]] = {}
            for entry in entries:
                stats = entry["playerPoolEntry"]["player"].get("stats",[])
                line = next((s.get("stats") or {} for s in stats if s["scoringPeriodId"]==day),{})
                roster[entry["playerId"]] = line if entry["lineupSlotId"] not in (12,13) else {}
    return teams

if __name__ == "__main__":
    with ThreadPoolExecutor(4) as pool:
        days = list(pool.map(daily,range(34,63)))
    assert all(len(d)==8 for d in days)
    Path(".ml_cache/additions_sample.json").write_text(json.dumps(days))

STAT_IDS = (0,6,3,2,1,17,11,13,14,15,16)

def summarize(days):
    profiles = {}
    for team in sorted(days[0]):
        lines = [after[team][pid] for before, after in zip(days, days[1:])
                 for pid in after[team].keys() - before[team].keys()]
        profiles[team] = dict(adds=len(lines), starts=sum(bool(s.get("40")) for s in lines),
            totals=[sum(s.get(str(k), 0) for s in lines) for k in STAT_IDS])
    return profiles

if __name__ == "__main__":
    days = json.loads(Path(".ml_cache/additions_sample.json").read_text())
    Path("adds_258148190_2027_w6_9.json").write_text(json.dumps(summarize(days),indent=2))
