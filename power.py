"""Schedule-neutral category strength from actual weekly team production."""
import math
import pandas as pd

CATEGORIES = ("PTS", "REB", "AST", "STL", "BLK", "3PM", "FG%", "FT%", "TO")


def category_win_counts(records, team_name):
    """Count category wins against each completed matchup's actual opponent."""
    from projections import category_winner

    matchups = {(row["Week"], row["Team"], row["Opponent"]): row for row in records}
    wins = dict.fromkeys(CATEGORIES, 0)
    for (week, team, opponent), own in matchups.items():
        if team != team_name:
            continue
        rival = matchups.get((week, opponent, team))
        if rival is None:
            continue
        for cat in CATEGORIES:
            wins[cat] += category_winner(own.get(cat), rival.get(cat), cat) == 1
    return wins


def excluded_from_power(player):
    return (str(getattr(player, "lineupSlot", "")).upper() in ("IR", "IL", "IL+")
            or str(getattr(player, "injuryStatus", "")).upper() in ("OUT", "IR", "INJURED_RESERVE"))


def calculate_roster_power(teams, year):
    """Equal per-game weight per roster player, independent of schedules/results."""
    from projections import averages, COUNTS

    rows = []
    for team in teams:
        values = []
        missing = 0
        for player in team.roster:
            # Available bench players count; OUT and injured reserve players do not.
            if excluded_from_power(player):
                continue
            avg, source = averages(player, year)
            if "Missing" in source:
                missing += 1
                continue
            values.append(avg)
        if not values:
            continue
        totals = {key: sum(value[key] for value in values) for key in COUNTS}
        row = {"team_name": team.team_name.strip(), "players_used": len(values), "missing_players": missing}
        for cat in CATEGORIES:
            if cat in ("FG%", "FT%"):
                made, attempts = ("FGM", "FGA") if cat == "FG%" else ("FTM", "FTA")
                row[cat] = totals[made] / totals[attempts] if totals[attempts] else 0.0
            else:
                row[cat] = totals[cat] / len(values)
        rows.append(row)
    result = pd.DataFrame(rows)
    if result.empty:
        return result
    n = len(result)
    zscores = []
    for cat in CATEGORIES:
        raw = result[cat].copy()
        result[f"{cat}_value"] = raw
        result[f"{cat}_rank"] = raw.round(10).rank(ascending=cat == "TO", method="min").astype(int)
        deviation = raw.std(ddof=0)
        z = (raw - raw.mean()) / deviation if deviation > 1e-10 else raw * 0
        if cat == "TO":
            z = -z
        zscores.append(z)
        result[cat] = z.map(lambda value: (1 + math.erf(value / math.sqrt(2))) / 2)
        result[f"{cat}_score"] = (1 + 9 * result[cat]).round(1)
        result[f"{cat}_color"] = result[f"{cat}_rank"].map(
            lambda rank: "#28a745" if rank <= 2 else ("#dc3545" if rank > n - 2 else "#6c757d"))
    composite = sum(zscores) / len(zscores)
    result["power_score"] = composite.map(lambda value: 50 * (1 + math.erf(value / math.sqrt(2)))).round(1)
    result["power_rank"] = composite.round(10).rank(ascending=False, method="min").astype(int)
    return result


def weekly_record(week, team, stats):
    result = {"week": week, "team_name": team.strip()}
    for cat in CATEGORIES:
        value = stats.get(cat)
        value = value.get("value") if isinstance(value, dict) else value
        try:
            value = float(value)
        except (ValueError, TypeError):
            return None
        if not math.isfinite(value):
            return None
        result[cat] = value
    return result


def calculate_power(records, teams, current_week):
    if not records:
        return pd.DataFrame()
    data = pd.DataFrame(records).drop_duplicates(["week", "team_name"])
    # Use complete league weeks so no team receives an easier comparison pool.
    teams = set(teams)
    valid = [week for week, group in data.groupby("week") if set(group.team_name) == teams]
    data = data[data.week.isin(valid)]
    finished = data[data.week < current_week]
    provisional = finished.empty
    data = data[data.week == current_week] if provisional else finished
    if data.empty or len(teams) < 2:
        return pd.DataFrame()
    rows = []
    for _, group in data.groupby("week"):
        for _, row in group.iterrows():
            rivals = group[group.team_name != row.team_name]
            record = {"team_name": row.team_name}
            for cat in CATEGORIES:
                better = row[cat] < rivals[cat] if cat == "TO" else row[cat] > rivals[cat]
                tied = (rivals[cat] - row[cat]).abs() < 1e-8
                record[cat] = (better[~tied].sum() + tied.sum() * .5) / len(rivals)
            rows.append(record)
    result = pd.DataFrame(rows).groupby("team_name")[list(CATEGORIES)].mean().reset_index()
    n = len(result)
    for cat in CATEGORIES:
        result[f"{cat}_rank"] = result[cat].round(10).rank(ascending=False, method="min").astype(int)
        result[f"{cat}_score"] = (1 + 9 * result[cat]).round(1)
        result[f"{cat}_color"] = result[f"{cat}_rank"].map(
            lambda rank: "#28a745" if rank <= 2 else ("#dc3545" if rank > n - 2 else "#6c757d"))
    result["power_score"] = (100 * result[list(CATEGORIES)].mean(axis=1)).round(1)
    result["power_rank"] = result.power_score.rank(ascending=False, method="min").astype(int)
    result["weeks_used"] = data.week.nunique()
    result["provisional"] = provisional
    return result
