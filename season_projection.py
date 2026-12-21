"""Regular-season category wins from ESPN opponents and scheduled player games."""
from types import SimpleNamespace

from lineup_forecast import fill_slots, SLOTS
from projections import averages, category_score, COUNTS, remaining_matchup_periods


def future_totals(team, days, year, budget, now):
    roster = {p.playerId: p for p in team.roster if p.lineupSlot not in ("IR", "IL", "IL+")}
    stats = {pid: averages(p, year)[0] for pid, p in roster.items()}
    entries = [SimpleNamespace(playerId=i, slot_position=p.lineupSlot) for i, p in roster.items()]
    totals = dict.fromkeys(COUNTS, 0.0)
    vacancies = 0
    for day in days:
        playing = [e for e in entries if str(day) in roster[e.playerId].schedule
                   or day in roster[e.playerId].schedule]
        picks, empty = fill_slots(playing, roster, day, now, lambda p: False,
                                  lambda p: stats[p.playerId]["PTS"])
        if playing:
            vacancies += empty
        for entry in playing:
            if entry.slot_position in SLOTS or entry.playerId in picks:
                for key in COUNTS:
                    totals[key] += stats[entry.playerId][key]
    if budget and budget["profile"]["adds"]:
        factor = min(vacancies, budget["weekly_rate"]) / budget["profile"]["adds"]
        for key, amount in zip(COUNTS, budget["profile"]["totals"]):
            totals[key] += factor * amount
    for prefix in ("FG", "FT"):
        totals[prefix+"%"] = totals[prefix+"M"] / (totals[prefix+"A"] or 1)
    return totals


def projected_rows(league, snapshot, now):
    current = int(league.currentMatchupPeriod)
    end = int(league.settings.reg_season_count)
    if current > end:
        return []
    day = remaining_matchup_periods(league, current)[-1] + 1
    rows = []
    for week in range(current, end + 1):
        if week > current:
            length = 7 * len(league.settings.matchup_periods[str(week)])
            days = range(day, day + length)
            day += length
            totals = {t.team_id: future_totals(t, days, league.year,
                      snapshot.get("acquisitions", {}).get(t.team_id), now) for t in league.teams}
        for team in league.teams:
            game = team.schedule[week - 1]
            home, away = game.home_team, game.away_team
            if home.team_id != team.team_id:
                continue
            if week == current:
                score = snapshot["results"][week, home.team_id, away.team_id]["score"]
            else:
                score = category_score(totals[home.team_id], totals[away.team_id])
            if score is None:
                raise ValueError(f"Missing projection for week {week}")
            ties = 9 - sum(score)
            for side, wins in zip((home, away), score):
                rows.append(dict(team_name=side.team_name.strip(), week=week,
                                 weekly_cat_wins=wins + ties / 2))
    return rows
