"""Read-only daily free-agent recommendations using legal lineup assignments."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from html import escape
import json
import hashlib
import math
from itertools import combinations
import numpy as np
import pandas as pd
import streamlit as st
from espn_api.basketball.player import Player
from espn_api.basketball.constant import POSITION_MAP
from projections import averages, COUNTS, CATEGORIES, BENCH, category_score, remaining_matchup_periods, number
from injury_impact import impacts
from matchup_impact import baseline_pool, matchup_impacts, opponent_code, optional, recent_games
from matchup_history import save_plan

LOCAL_ZONE = ZoneInfo("Asia/Jerusalem")


def game_time(player, day):
    schedule = getattr(player, "schedule", {}) or {}
    game = schedule.get(str(day), schedule.get(int(day), {}))
    date = game.get("date")
    # espn-api builds naive schedule dates with datetime.fromtimestamp, so
    # timestamp() recovers the original instant in the host's timezone.
    return datetime.fromtimestamp(date.timestamp(), timezone.utc) if date else None


def has_remaining_game_today(player, scoring_day, now):
    """Use ESPN's scoring day, not a calendar-date comparison across midnight."""
    date = game_time(player, scoring_day)
    return date is not None and date > now.astimezone(timezone.utc)


def shooting(totals):
    totals = totals.copy()
    for cat, made, attempted in (("FG%", "FGM", "FGA"), ("FT%", "FTM", "FTA")):
        totals[cat] = totals[made] / totals[attempted] if totals[attempted] else 0.0
    return totals


def objective(totals, opponent):
    """Smooth category advantages favor reachable categories over already safe ones."""
    return sum(category_utilities(totals, opponent).values())


def category_utilities(totals, opponent):
    scores = {}
    for cat in CATEGORIES:
        scale = max(abs(opponent[cat]) * .08, .012 if cat in ("FG%", "FT%") else 2.0)
        margin = (totals[cat] - opponent[cat]) / scale
        if cat == "TO":
            margin = -margin
        scores[cat] = 1 / (1 + math.exp(-max(-40, min(40, margin))))
    return scores


def rank_matchup_contributions(player_ids, players, today, totals, opponent):
    baseline = objective(totals, opponent)
    def rank(pid):
        projected = shooting({k: totals[k] + today[pid][k] for k in COUNTS})
        gain = objective(projected, opponent) - baseline
        return (-gain, players[pid].name.casefold(), pid)
    return sorted(player_ids, key=rank)


def weekly_candidate_order(players, gains):
    return sorted((pid for pid in gains if pid in players),
                  key=lambda pid: (-gains[pid], players[pid].name.casefold(), pid))


def category_statuses(totals, opponent, remaining, opponent_remaining):
    """Heuristic closeness bands from remaining production, not probabilities."""
    result = {}
    for cat in CATEGORIES:
        gap = totals[cat] - opponent[cat]
        advantage = -gap if cat == "TO" else gap
        if cat in ("FG%", "FT%"):
            attempts = "FGA" if cat == "FG%" else "FTA"
            variance = sum(max(0, future[attempts]) * final[cat] * (1 - final[cat])
                           / max(final[attempts], 1) ** 2
                           for final, future in ((totals, remaining), (opponent, opponent_remaining)))
            band = 1.5 * math.sqrt(max(0, variance))
        else:
            band = 1.5 * math.sqrt(max(0, remaining[cat]) + max(0, opponent_remaining[cat]))
        close = abs(advantage) <= band
        label = ("Protect" if close else "Strong lead") if advantage > 0 else ("Chase" if close else "Long shot")
        result[cat] = {"label": label, "gap": gap, "band": band, "close": close}
    return result


def style_player_contributions(frame, statuses):
    styles = pd.DataFrame("", index=frame.index, columns=frame.columns)
    for cat in CATEGORIES:
        if statuses[cat]["close"]:
            styles[cat] = "background-color:#fff2cc;color:#493b17;"
        best = frame[cat].min() if cat == "TO" else frame[cat].max()
        if frame[cat].nunique() > 1:
            styles.loc[frame[cat] == best, cat] = "background-color:#d9f2df;color:#14532d;font-weight:700;"
    return styles


def compare_lineup_players(lineup, first, second, slots, first_stats, second_stats, weekly_total, opponent):
    """Swap today's players only; preserve the rest of the weekly plan."""
    players = [p for p, _ in lineup if p.playerId != first.playerId] + [second]
    alternative = legal_lineup(players, slots, {p.playerId: 1 for p in players})
    if len(alternative) != len(players):
        raise ValueError("This swap cannot fit the legal positions while keeping the other starters.")
    after = shooting({k: weekly_total[k] - first_stats[k] + second_stats[k] for k in COUNTS})
    before_utility, after_utility = category_utilities(weekly_total, opponent), category_utilities(after, opponent)
    rows = [{"Category": cat, first.name: shooting(first_stats)[cat], second.name: shooting(second_stats)[cat],
             "Week with " + first.name: weekly_total[cat], "Week with " + second.name: after[cat],
             "Opponent": opponent[cat], "Category impact": after_utility[cat] - before_utility[cat]}
            for cat in CATEGORIES]
    return after, alternative, rows


def legal_lineup(players, slots, values):
    """Maximum-weight matching; each player can occupy only one eligible slot."""
    states = {0: (0.0, [])}
    for player in players:
        next_states = dict(states)
        for mask, (score, lineup) in states.items():
            for index, slot in enumerate(slots):
                if mask & (1 << index) or slot not in player.eligibleSlots:
                    continue
                new_mask = mask | (1 << index)
                candidate = (score + values[player.playerId], lineup + [(player, slot)])
                if new_mask not in next_states or candidate[0] > next_states[new_mask][0]:
                    next_states[new_mask] = candidate
        states = next_states
    return max(states.values(), key=lambda item: item[0])[1]


def best_daily_option(options, rest, opponent, matrix):
    """Score large sets together, resolving close finishes in the original order."""
    if len(options) == 1:
        return options[0]
    if matrix is not None:
        totals = matrix + [rest[k] for k in COUNTS]
        values = np.empty((len(options), len(CATEGORIES)))
        for i, cat in enumerate(CATEGORIES):
            if cat in ("FG%", "FT%"):
                made = totals[:, COUNTS.index(cat[:2] + "M")]
                attempts = totals[:, COUNTS.index(cat[:2] + "A")]
                values[:, i] = np.divide(made, attempts, out=np.zeros_like(made), where=attempts != 0)
            else:
                values[:, i] = totals[:, COUNTS.index(cat)]
        target = np.array([opponent[c] for c in CATEGORIES])
        scale = np.maximum(np.abs(target) * .08, [.012 if c in ("FG%", "FT%") else 2. for c in CATEGORIES])
        margins = (values - target) / scale
        margins[:, CATEGORIES.index("TO")] *= -1
        scores = (1 / (1 + np.exp(-np.clip(margins, -40, 40)))).sum(axis=1)
        if np.isfinite(scores).all():
            leaders = np.flatnonzero(scores >= scores.max() - 1e-12)
            if len(leaders) == 1:
                return options[leaders[0]]
            options = [options[i] for i in leaders]
    return max(options, key=lambda option: objective(
        shooting({k: rest[k] + option[1][k] for k in COUNTS}), opponent))


def weekly_lineup_plan(roster, periods, slots_by_day, contributions, fixed, opponent, option_cache=None):
    """Optimize whole-week category utility by repeated exact daily searches.

    Every daily candidate is a legal full lineup. Coordinate ascent accounts for
    category saturation across days, but does not promise a global optimum.
    """
    cache = option_cache if option_cache is not None else {}
    def assignment(group, slots):
        key = ("assignment", tuple(sorted(p.playerId for p in group)), tuple(slots))
        if key not in cache:
            ordered = sorted(group, key=lambda p: sum(s in p.eligibleSlots for s in slots))
            def place(index, remaining):
                if index == len(ordered):
                    return []
                player = ordered[index]
                for slot in dict.fromkeys(remaining):
                    if slot not in player.eligibleSlots:
                        continue
                    rest = list(remaining)
                    rest.remove(slot)
                    tail = place(index + 1, rest)
                    if tail is not None:
                        return [(player, slot)] + tail
                return None
            cache[key] = place(0, slots)
        return cache[key]
    options, matrices = {}, {}
    for day in periods:
        players = [p for p in roster if (day, p.playerId) in contributions]
        slots = slots_by_day[day]
        key = (day, tuple(sorted(p.playerId for p in players)), tuple(slots))
        if key not in cache:
            candidates = []
            for size in range(min(len(players), len(slots)), -1, -1):
                for group in combinations(players, size):
                    lineup = assignment(group, slots)
                    if lineup is None:
                        continue
                    # Different drops often leave the same six players available.
                    group_key = ("group", day, tuple(p.playerId for p in group))
                    if group_key not in cache:
                        totals = {k: sum(contributions[day, p.playerId][k] for p in group) for k in COUNTS}
                        cache[group_key] = lineup, totals
                    candidates.append(cache[group_key])
                if candidates:
                    break
            matrix = None
            if len(candidates) >= 16:
                matrix = np.array([[stats[k] for k in COUNTS] for _, stats in candidates], dtype=float)
            cache[key] = candidates, matrix
        options[day], matrices[day] = cache[key]
    best = None
    # Opposite day orders reduce sensitivity to the starting weekly allocation.
    for order in (list(periods), list(reversed(periods))):
        chosen = {d: options[d][0] for d in periods}
        total = {k: fixed[k] + sum(chosen[d][1][k] for d in periods) for k in COUNTS}
        for _ in range(6):
            changed = False
            for d in order:
                rest = {k: total[k] - chosen[d][1][k] for k in COUNTS}
                winner = best_daily_option(options[d], rest, opponent, matrices[d])
                changed |= winner is not chosen[d]
                chosen[d] = winner
                total = {k: rest[k] + winner[1][k] for k in COUNTS}
            if not changed:
                break
        final = shooting(total)
        score = objective(final, opponent)
        if best is None or score > best[0]:
            best = (score, final, {d: chosen[d][0] for d in periods})
    return best[1], best[2]


def lineup_changes(before, after, added_id):
    after_ids = {p.playerId for p, _ in after}
    benched = [(p.name, slot) for p, slot in before if p.playerId not in after_ids]
    added_slot = next((slot for p, slot in after if p.playerId == added_id), None)
    before_slots = {p.playerId: slot for p, slot in before}
    moved = [(p.name, before_slots[p.playerId], slot) for p, slot in after
             if p.playerId in before_slots and before_slots[p.playerId] != slot]
    return benched, added_slot, moved


@st.cache_resource(ttl=300, max_entries=8, show_spinner=False)
def market_data(_league, scoring_day, league_id=None, season=None, projection_stamp=""):
    settings_data = _league.espn_request.league_get(params={"view": ["mSettings", "mRoster", "mTeam"]})
    filters = {"players": {"filterStatus": {"value": ["FREEAGENT"]}, "limit": 500,
                           "sortPercOwned": {"sortPriority": 1, "sortAsc": False}}}
    data = _league.espn_request.league_get(
        params={"view": "kona_player_info", "scoringPeriodId": scoring_day},
        headers={"x-fantasy-filter": json.dumps(filters)})
    free = []
    for entry in data.get("players", []):
        if entry.get("status") != "FREEAGENT" or entry.get("onTeamId", 0) != 0:
            continue
        if entry.get("lineupLocked") or entry.get("rosterLocked"):
            continue
        if not entry.get("player", {}).get("active", False):
            continue
        try:
            free.append(Player(entry, _league.year, _league.pro_schedule))
        except (KeyError, TypeError, ValueError):
            continue
    try:
        transaction_data = _league.espn_request.league_get(
            params={"view": "mTransactions2", "scoringPeriodId": scoring_day},
            headers={"x-fantasy-filter": json.dumps({"transactions": {"filterType": {"value": ["FREEAGENT", "WAIVER"]}}})})
        settings_data["plan_transactions"] = transaction_data.get("transactions")
    except Exception:
        settings_data["plan_transactions"] = None
    return settings_data, free


def recommend(league, box, team, snapshot, raw, free, now):
    day = int(league.current_week)
    week = int(league.currentMatchupPeriod)
    key = (week, box.home_team.team_id, box.away_team.team_id)
    result = snapshot.get("results", {}).get(key)
    if not result or result["warnings"]:
        raise ValueError("Refresh data to load a complete matchup projection before generating a Win Plan.")
    side = "home" if team.team_id == box.home_team.team_id else "away"
    other = "away" if side == "home" else "home"
    base = result["totals"][side]
    opponent = result["totals"][other]
    if any(base.get(key) is None for key in COUNTS) or any(opponent.get(cat) is None for cat in CATEGORIES):
        raise ValueError("Shooting totals or category projections are missing. Refresh data first.")
    settings = raw["settings"]
    roster_settings = settings["rosterSettings"]
    slots = [POSITION_MAP[int(key)] for key, count in roster_settings["lineupSlotCounts"].items()
             if POSITION_MAP.get(int(key)) not in BENCH for _ in range(count)]
    if len(slots) != 6:
        raise ValueError("The current league configuration does not have six active slots.")
    raw_team = next(t for t in raw["teams"] if t["id"] == team.team_id)
    if raw_team.get("isTransactionLocked"):
        raise ValueError("Transactions are locked for this team in ESPN.")
    daily = league.box_scores(matchup_period=week, scoring_period=day, matchup_total=False)
    daily_box = next(b for b in daily if any(getattr(getattr(b, s + "_team", None), "team_id", None) == team.team_id for s in ("home", "away")))
    daily_side = "home" if daily_box.home_team.team_id == team.team_id else "away"
    entries = getattr(daily_box, daily_side + "_lineup")
    slot_by_id = {p.playerId: p.slot_position for p in entries}
    metadata = {e["playerId"]: e for e in raw_team["roster"]["entries"]}
    # Locked active slots are preserved, including games already underway.
    available_slots = slots.copy()
    locked = []
    roster = list(team.roster)
    from injury_updates import latest_injuries, reported_out_today
    injury_payload = latest_injuries()
    for p in roster:
        date = game_time(p, day)
        slot = slot_by_id.get(p.playerId, "BE")
        if date and date <= now and slot not in BENCH and slot in available_slots:
            available_slots.remove(slot)
            locked.append(p.playerId)
    rows = []
    for p in roster:
        date = game_time(p, day)
        if date:
            rows.append({"Player": p.name, "Position": p.position, "Slot": slot_by_id.get(p.playerId, "BE"),
                         "Game time (Israel)": date.astimezone(LOCAL_ZONE).strftime("%d/%m %H:%M"),
                         "Status": "Started / locked" if date <= now else p.injuryStatus})
    from ml_projections import load_latest, game_projection
    ml_payload = load_latest()
    periods = [d for d in remaining_matchup_periods(league, week) if d >= day]
    slots_by_day = {d: available_slots if d == day else slots for d in periods}
    contributions, avg = {}, {}
    for p in roster + free:
        value, source = averages(p, league.year)
        if "Missing" in source:
            continue
        avg[p.playerId] = value
        if (slot_by_id.get(p.playerId, getattr(p, "lineupSlot", "")) in ("IR", "IL", "IL+")
                or p.injuryStatus in ("OUT", "INJURED_RESERVE", "SUSPENDED", "SUSPENSION")):
            continue
        for d in periods:
            date = game_time(p, d)
            if date is None or date <= now or reported_out_today(injury_payload, league, p.playerId, d):
                continue
            prediction = game_projection(ml_payload, league, p.playerId, d)
            contributions[d, p.playerId] = {k: prediction[k] for k in COUNTS} if prediction else value
    # Remove every previously forecast future game before rebuilding daily lineups.
    # Actual production and already locked games remain unchanged.
    future_rows = [r for r in snapshot.get("players", []) if r["Team"] == team.team_name
                   and r["Day"] in periods and datetime.fromisoformat(r["Game time (UTC)"]) > now]
    fixed = {k: base[k] - sum(r[k] for r in future_rows) for k in COUNTS}
    option_cache = {}
    def plan(players):
        return weekly_lineup_plan(players, periods, slots_by_day, contributions, fixed, opponent, option_cache)
    no_add, baseline_plan = plan(roster)
    baseline_lineup = baseline_plan.get(day, [])
    ir_slots = ("IR", "IL", "IL+")
    regular_capacity = sum(count for key, count in roster_settings["lineupSlotCounts"].items()
                           if POSITION_MAP.get(int(key)) not in ir_slots)
    regular_count = sum(slot_by_id.get(p.playerId, getattr(p, "lineupSlot", "")) not in ir_slots for p in roster)
    drops = [p for p in roster if p.playerId not in locked and p.playerId in avg
             and (regular_count < regular_capacity or slot_by_id.get(p.playerId, getattr(p, "lineupSlot", "")) not in ir_slots)
             and metadata.get(p.playerId, {}).get("playerPoolEntry", {}).get("player", {}).get("droppable") is True
             and not (game_time(p, day) and game_time(p, day) <= now)
             and not metadata.get(p.playerId, {}).get("pendingTransactionIds")]
    recommendations = []
    weekly_gains = {}
    position_limits = roster_settings.get("positionLimits", {})
    roster_cache = option_cache
    for add in free:
        date = game_time(add, day)
        if not has_remaining_game_today(add, day, now):
            continue
        if not any((d, add.playerId) in contributions for d in periods) or add.playerId not in avg or add.injuryStatus in ("OUT", "INJURED_RESERVE", "SUSPENDED", "SUSPENSION") or reported_out_today(injury_payload, league, add.playerId, day):
            continue
        # Keep roster-only options, releasing the previous free agent's combinations.
        option_cache = roster_cache.copy()
        choices = []
        for drop in drops:
            # ESPN default-position limits (e.g. max four centers).
            position_id = next((str(k + 1) for k, v in POSITION_MAP.items() if isinstance(k, int) and v == add.position), None)
            limit = position_limits.get(position_id, -1)
            count = sum(p.position == add.position for p in roster if p.playerId != drop.playerId) + 1
            if limit >= 0 and count > limit:
                continue
            final, weekly_plan = plan([p for p in roster if p.playerId != drop.playerId] + [add])
            if not any(p.playerId == add.playerId for daily_lineup in weekly_plan.values() for p, _ in daily_lineup):
                continue
            lineup = weekly_plan.get(day, [])
            gain = objective(final, opponent) - objective(no_add, opponent)
            choices.append((gain, not bool(game_time(drop, day)), -sum(avg[drop.playerId].values()), drop, final, lineup, weekly_plan))
        if choices:
            gain, _, _, drop, final, lineup, weekly_plan = max(choices, key=lambda row: row[:3])
            weekly_gains[add.playerId] = gain
            if gain <= 1e-6:
                continue
            improvements, harms = [], []
            for cat in CATEGORIES:
                delta = final[cat] - no_add[cat]
                helpful = delta < -1e-8 if cat == "TO" else delta > 1e-8
                harmful = delta > 1e-8 if cat == "TO" else delta < -1e-8
                if helpful:
                    improvements.append(cat)
                if harmful:
                    harms.append(cat)
            win, loss = category_score(final, opponent)
            benched, added_slot, moved = lineup_changes(baseline_lineup, lineup, add.playerId)
            recommendations.append({"add": add, "drop": drop, "gain": gain, "totals": final,
                                    "before": no_add, "benched": benched, "added_slot": added_slot, "moved": moved,
                                    "helps": improvements, "hurts": harms, "score": (win, loss), "lineup": lineup, "weekly_plan": weekly_plan})
    raw_team = dict(raw_team)
    # Match the scoreboard. The optimized lineup is a separate what-if scenario.
    own_remaining = {k: sum(r[k] for r in future_rows) for k in COUNTS}
    opponent_rows = [r for r in snapshot.get("players", []) if r["Team"] == getattr(box, other + "_team").team_name
                     and datetime.fromisoformat(r["Game time (UTC)"]) > now]
    opponent_remaining = {k: sum(r[k] for r in opponent_rows) for k in COUNTS}
    raw_team["comparison"] = {"totals": base, "opponent": opponent, "suggested": no_add,
                              "weekly_gains": weekly_gains,
                              "per_game": avg,
                              "current": {cat: number(getattr(box, side + "_stats", {}), cat) for cat in CATEGORIES},
                              "opponent_current": {cat: number(getattr(box, other + "_stats", {}), cat) for cat in CATEGORIES},
                              "statuses": category_statuses(base, opponent, own_remaining, opponent_remaining),
                              "today": {pid: stats for (d, pid), stats in contributions.items() if d == day},
                              "slots": available_slots}
    recommendation_by_id = {row["add"].playerId: row for row in recommendations}
    ordered_ids = weekly_candidate_order({p.playerId: p for p in free}, weekly_gains)
    ordered_recommendations = [recommendation_by_id[pid] for pid in ordered_ids if pid in recommendation_by_id]
    return rows, baseline_lineup, ordered_recommendations[:4], raw_team


def recommendation_state(raw, free, roster, day, now):
    """Invalidate on roster/market changes and game locks, rather than each minute."""
    locked = sorted(p.playerId for p in roster + free
                    if game_time(p, day) is not None and game_time(p, day) <= now)
    market = [(p.playerId, p.injuryStatus, p.eligibleSlots, p.stats) for p in free]
    payload = {"settings": raw.get("settings"), "teams": raw.get("teams"),
               "market": market, "locked": locked}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


@st.cache_data(ttl=900, max_entries=24, show_spinner=False)
def cached_recommend(_league, _box, _team, _snapshot, _raw, _free, league_id, season, week, day, team_id,
                     projection_stamp, model_stamp, injury_stamp, state_stamp):
    # Comparison schema v2 includes actual matchup totals.
    schema_version = 7
    return recommend(_league, _box, _team, _snapshot, _raw, _free, datetime.now(timezone.utc))


def impact_grid(deltas):
    cells = []
    for cat in CATEGORIES:
        value = deltas.get(cat)
        color, text = "#64748b", "—"
        if value is not None:
            rounded = round(value, 1)
            if rounded:
                good = rounded < 0 if cat == "TO" else rounded > 0
                color = "#16703e" if good else "#b42318"
            text = f"{rounded:+.1f}" if rounded else "0.0"
        cells.append(f'<span>{cat}: <b style="color:{color}">{text}</b></span>')
    return '<div class="impact-grid">' + "".join(cells) + '</div>'


def injury_card(player, summary):
    slots = getattr(player, "eligibleSlots", None) or []
    primary = getattr(player, "position", "")
    roles = [pos for pos in ("PG", "SG", "SF", "PF", "C") if pos in slots or pos == primary]
    suffix = f' <span class="injury-role">· {"/".join(roles)}</span>' if roles else ""
    minutes = summary.get("minutes")
    line = "—"
    if minutes:
        before, after = (round(v, 1) for v in minutes)
        delta = after - before
        color = "#16703e" if delta > 0 else "#b42318" if delta < 0 else "#475569"
        line = f'{before:.1f} → {after:.1f} <b style="color:{color}">({delta:+.1f})</b>'
    absent = " · ".join(f"{escape(name)} <b>({escape(pos)})</b>" for name, pos in summary["out"])
    return suffix, f'<div><b>Minutes:</b> {line}</div><div><b>OUT:</b> {absent or "None listed"}</div>'


def impact_panel(title, explanation, values, players, deltas=None, opponents=None, injuries=None):
    entries = []
    for pid, (label, detail) in values.items():
        color = "#16703e" if label.startswith("+") else "#b42318" if label.startswith("-") else "#475569"
        opponent = (opponents or {}).get(pid)
        suffix = f" vs {escape(opponent)}" if opponent else ""
        content = escape(detail) if deltas is None else (impact_grid(deltas[pid]) if pid in deltas else "")
        if injuries and pid in injuries:
            suffix, content = injury_card(players[pid], injuries[pid])
        entries.append(
            f'<div class="impact-entry" title="{escape(detail)}"><div class="impact-line"><b>{escape(players[pid].name)}{suffix}</b>'
            f'<b style="color:{color}">{escape(label)}</b></div>{content}</div>')
    body = "".join(entries) or "No upcoming games for the selected players."
    st.html(f'<section class="impact-panel"><div class="impact-title" title="{escape(explanation)}">'
            f'{escape(title)} ⓘ</div><div class="impact-list" tabindex="0">{body}</div></section>')


@st.fragment
def render_player_comparison(team, lineup, context, week, day, free, season, league_id, pool=None, schedule=None):
    statuses = context["statuses"]
    st.markdown('<h4 style="text-align:center;">Compare players</h4>', unsafe_allow_html=True)
    today = context["today"]
    per_game = context["per_game"]
    roster_ids = {p.playerId for p in team.roster}
    players = {p.playerId: p for p in team.roster}
    weekly_gains = context["weekly_gains"]
    market_today = {p.playerId: p for p in free
                    if p.playerId in weekly_gains and p.playerId in today and p.playerId not in roster_ids}
    market_off_day = {p.playerId: p for p in free
                      if p.playerId not in roster_ids and p.playerId in per_game
                      and game_time(p, day) is None}
    players.update(market_today)
    players.update(market_off_day)
    starters = [p.playerId for p, _ in lineup if p.playerId in today]
    bench = [p.playerId for p in team.roster if p.playerId in today and p.playerId not in starters]
    defaults = starters[:1] + bench[:1]
    if len(defaults) < 2:
        defaults = (defaults + [pid for pid in players if pid in roster_ids and pid in today and pid not in defaults])[:2]
    st.markdown("""<style>
:is(.st-key-compare_roster_picker,.st-key-compare_market_picker) [data-baseweb="tag"] {
    background-color:#dbe5ef !important;color:#243b53 !important;
    padding-inline:5px !important;margin:2px !important;font-size:14px !important;
    flex:0 0 auto;max-width:calc(100% - 4px);
}
:is(.st-key-compare_roster_picker,.st-key-compare_market_picker) [data-baseweb="tag"] * {
    color:#243b53 !important;font-size:14px !important;
}
:is(.st-key-compare_roster_picker,.st-key-compare_market_picker) [data-baseweb="select"] div:has(> [data-baseweb="tag"]) {
    padding-inline:4px !important;column-gap:0 !important;flex-wrap:wrap;min-width:0;
}
.impact-panel {background:#f7f8fa;border:1px solid #cbd5e1;border-radius:12px;padding:10px 12px;color:#26364b;}
.impact-title {font-size:16px;font-weight:700;text-align:center;cursor:help;margin-bottom:6px;}
.impact-list {max-height:178px;overflow-y:auto;font-size:13px;line-height:1.45;overflow-wrap:anywhere;padding-right:4px;}
.impact-entry + .impact-entry {border-top:1px solid #d8dee6;margin-top:8px;padding-top:8px;}
.impact-line {display:flex;justify-content:space-between;gap:6px;margin-bottom:3px;}
.impact-grid {display:grid;grid-template-columns:repeat(10,minmax(0,1fr));gap:3px;font-variant-numeric:tabular-nums;}
.impact-grid span {grid-column:span 2;white-space:nowrap;background:#edf1f5;border-radius:5px;padding:3px 0;text-align:center;font-size:12px;}
.impact-grid span:nth-child(6) {grid-column:2 / span 2;}
.impact-entry {container-type:inline-size;}
@container (max-width:340px) {
    .impact-grid span {font-size:clamp(10px,3.4cqw,12px);}
}
@container (max-width:290px) {
    .impact-grid span {white-space:normal;}
    .impact-grid span b {display:block;}
}
.injury-role {color:#52657a;font-size:12px;white-space:nowrap;}
.impact-line b:last-child {white-space:nowrap;}
</style>""", unsafe_allow_html=True)
    left, table, details = st.columns([22, 52, 26], gap="small")
    prefix = f"compare_{team.team_id}_{week}_{day}"
    with left:
        with st.container(border=True, key="compare_roster_picker"):
            st.markdown("**Your team**")
            own_selected = st.multiselect(
                "Roster players", [p.playerId for p in team.roster], default=defaults,
                format_func=lambda pid: players[pid].name,
                placeholder="Search your roster…", key=prefix + "_roster")
    with left:
        with st.container(border=True, key="compare_market_picker"):
            st.markdown("**Waiver / Free agents**")
            ranked_free = weekly_candidate_order(market_today, weekly_gains)
            ranked_free += sorted(market_off_day, key=lambda pid: (market_off_day[pid].name.casefold(), pid))
            free_selected = st.multiselect(
                "Available players", ranked_free,
                format_func=lambda pid: players[pid].name,
                placeholder="Type a player's name to search…", key=prefix + "_market")
            st.caption("Players with a projection today are sorted by weekly swap value. Players without a game today follow alphabetically.")
    with table:
        selected = own_selected + free_selected
        if not selected:
            st.info("Add players above to build your comparison.")
            return
        starts = {pid: game_time(players[pid], day) for pid in selected}
        now = datetime.now(timezone.utc)
        eligible = [players[pid] for pid in selected if pid in today and starts[pid] and starts[pid] > now]
        injuries = {}
        impact = impacts(eligible, starts, season, day, league_id, pool, recent_games, injuries)
        deltas = {}
        matchup = optional(matchup_impacts, eligible, starts, season, day, league_id, pool or {}, today, schedule, deltas)
        if matchup is None:
            matchup = {p.playerId: ("Unavailable", "Opponent data unavailable.") for p in eligible}
        rows = []
        for pid in selected:
            player = players[pid]
            counts = today.get(pid, per_game.get(pid))
            stats = shooting(counts) if counts is not None else dict.fromkeys(CATEGORIES)
            availability = ""
            if pid not in today:
                date = game_time(player, day)
                if date is None:
                    availability = "No game today"
                elif date <= datetime.now(timezone.utc):
                    availability = "Game started / locked"
                elif player.injuryStatus in ("OUT", "INJURED_RESERVE", "SUSPENDED", "SUSPENSION"):
                    availability = player.injuryStatus
                else:
                    availability = "No projection today"
            rows.append({"Player": player.name + (" · FA" if pid not in roster_ids else "")
                         + (f" · {availability}" if availability else ""),
                         "Injury Impact": pid, "Matchup Impact": pid,
                         **{cat: stats[cat] for cat in CATEGORIES}})
        player_count = len(rows)
        rows.extend({"Player": label, **{cat: values[cat] for cat in CATEGORIES}} for label, values in (
            ("Your team · Current", context["current"]),
            ("Opponent · Current", context["opponent_current"]),
            ("Your team · Projected", context["totals"]),
            ("Opponent · Projected", context["opponent"])))
        frame = pd.DataFrame(rows, columns=["Player", *CATEGORIES, "Injury Impact", "Matchup Impact"])
        def impact_cell(pid, values):
            label, detail = values.get(int(pid), ("—", "No upcoming player projection."))
            color = "#16703e" if label.startswith("+") else "#b42318" if label.startswith("-") else "#475569"
            return f'<span title="{escape(detail)}" style="color:{color};font-weight:700;white-space:nowrap;cursor:help">{escape(label)}</span>'

        def comparison_styles(data):
            styles = pd.DataFrame("", index=data.index, columns=data.columns)
            styles.iloc[:player_count] = style_player_contributions(data.iloc[:player_count], statuses)
            styles.iloc[player_count:] = "background-color:#edf1f5;color:#475569;"
            styles.iloc[player_count] = "background-color:#edf1f5;color:#475569;border-top:4px solid #475569;"
            return styles
        styled = frame.style.apply(comparison_styles, axis=None)
        st.caption("🎯 Close or tied · 🛡️ Narrow lead · 🔴 Far behind · 🟢 Strong lead · Green cells = best in category")
        labels = {cat: f"{'🎯 ' if statuses[cat]['label'] == 'Chase' else '🛡️ ' if statuses[cat]['label'] == 'Protect' else '🔴 ' if statuses[cat]['label'] == 'Long shot' else '🟢 '}{cat}"
                  for cat in CATEGORIES}
        styled = (styled.hide(axis="index")
                  .format({cat: "{:.3f}" if cat in ("FG%", "FT%") else "{:.2f}" for cat in CATEGORIES},
                          na_rep="—", escape="html")
                  .format(lambda pid: impact_cell(pid, impact), subset=["Injury Impact"], na_rep="")
                  .format(lambda pid: impact_cell(pid, matchup), subset=["Matchup Impact"], na_rep="")
                  .format({cat: "{:.3f}" if cat in ("FG%", "FT%") else lambda v: f"{v:,.1f}".removesuffix(".0")
                           for cat in CATEGORIES}, subset=(frame.index[-2:], list(CATEGORIES)), na_rep="—")
                  .relabel_index(["Player"] + [labels[cat] for cat in CATEGORIES] + ["Injury Impact", "Matchup Impact"], axis="columns")
                  .set_table_attributes('style="width:100%;margin:0;border-collapse:collapse;"')
                  .set_table_styles([
                      {"selector": "th, td", "props": [("padding", "9px 8px"), ("border", "1px solid #cbd5e1"), ("font-size", "13px"), ("text-align", "center"), ("vertical-align", "middle")]},
                      {"selector": "th:first-child, td:first-child", "props": [("white-space", "nowrap")]},
                      {"selector": "th", "props": [("font-weight", "500"), ("color", "#64748b")]},
                  ]))
        st.markdown('<div style="overflow-x:auto;">' + styled.to_html() + '</div>', unsafe_allow_html=True)
    with details:
        impact_panel("Matchup Impact",
                     "Last 10 games vs players at the same position, adjusted for minutes. "
                     "Changes vs baseline. FG% and FT% in percentage points. Fewer turnovers are better.",
                     matchup, players, deltas, {pid: opponent_code(players[pid], day, schedule) for pid in matchup})
        impact_panel("Injury Impact",
                     "Estimated minutes change from absences. Rotation uses depth charts and the last 10 team games. "
                     "Blended adds historical splits. Confidence is qualitative. Does not change forecasts.", impact, players, injuries=injuries)


def select_win_plan_team(box, preferred_id):
    return box.away_team if box.away_team.team_id == preferred_id else box.home_team


def render_win_plan(league, box, week, snapshot):
    st.divider()
    st.markdown('<h2 style="text-align:center;">Daily Win Plan</h2>', unsafe_allow_html=True)
    if week != int(league.currentMatchupPeriod):
        st.info("Win Plan is available for the current matchup only.")
        return
    team = select_win_plan_team(box, st.session_state.get("user_team_id"))
    st.markdown("""
<style>
.daily-lineup {display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:12px;margin:16px 0 28px;direction:ltr;}
.daily-player {border:1px solid #80808030;border-radius:16px;text-align:center;padding:14px 8px 18px;background:linear-gradient(145deg,#8080800b,#80808002);}
.daily-player-slot {font-size:20px;font-weight:750;letter-spacing:1.5px;opacity:.75;}
.daily-player img {display:block;width:110px;max-width:100%;height:85px;object-fit:contain;margin:8px auto;}
.daily-player-name {font-size:15px;font-weight:700;line-height:1.4;overflow-wrap:anywhere;}
.daily-player-empty {height:85px;display:flex;align-items:center;justify-content:center;font-size:30px;opacity:.25;margin:8px 0;}
[class*="st-key-win_card_"] {
    position:relative;
    border:1px solid #cbd5e1 !important;
    border-radius:14px;
    padding-top:14px !important;
    background-clip:padding-box !important;
}
[class*="st-key-win_card_"]::after {
    content:"";position:absolute;inset:0;z-index:5;
    border:1px solid #cbd5e1;border-radius:14px;pointer-events:none;
}
.signing-card-body {height:360px;display:flex;flex-direction:column;}
.signing-card-body .signing-summary {flex:1;display:flex;flex-direction:column;}
.signing-card-body .signing-lineup-note {min-height:54px;}
.signing-card-body .signing-drop-note {margin-top:auto !important;}
[class*="st-key-win_card_"] [data-testid="stMarkdownContainer"] p {
    box-shadow:none !important;
}
@media(max-width:900px) {.daily-lineup {grid-template-columns:repeat(3,minmax(0,1fr));}}
</style>
""", unsafe_allow_html=True)
    now = datetime.now(timezone.utc)
    try:
        with st.spinner("Checking free agents, legal positions and projected category changes…"):
            projection_stamp = snapshot.get("loaded_at", "")
            raw, free = market_data(league, int(league.current_week), league.league_id, league.year, projection_stamp)
            from ml_projections import load_latest
            from injury_updates import latest_injuries
            model_stamp = (load_latest() or {}).get("created_at", "")
            injury_stamp = (latest_injuries() or {}).get("checked_at", "")
            rows, lineup, recommendations, raw_team = cached_recommend(
                league, box, team, snapshot, raw, free, league.league_id, league.year, week, int(league.current_week),
                team.team_id, projection_stamp, model_stamp, injury_stamp,
                recommendation_state(raw, free, team.roster, int(league.current_week), now))
        st.markdown('<h4 style="text-align:center;">Suggested lineup</h4>', unsafe_allow_html=True)
        save_plan(league, team.team_id, snapshot, raw_team["comparison"])
        started = [r for r in rows if r["Status"] == "Started / locked" and r["Slot"] not in BENCH]
        suggested = [(r["Player"], r["Slot"]) for r in started] + [(p.name, slot) for p, slot in lineup]
        remaining = list(suggested)
        player_ids = {p.name: p.playerId for p in team.roster}
        cards = []
        for slot in ("G", "G", "F", "F", "C", "UT"):
            selected = next((item for item in remaining if item[1] == slot), None)
            if selected:
                remaining.remove(selected)
                name = selected[0]
                portrait = (f'<img src="https://a.espncdn.com/i/headshots/nba/players/full/{player_ids[name]}.png" '
                            f'alt="{escape(name, quote=True)}" loading="lazy">') if name in player_ids else '<div class="daily-player-empty">—</div>'
            else:
                name = "Open slot"
                portrait = '<div class="daily-player-empty">—</div>'
            cards.append(f'<div class="daily-player"><div class="daily-player-slot">{slot}</div>'
                         f'{portrait}<div class="daily-player-name">{escape(name)}</div></div>')
        st.markdown('<div class="daily-lineup">' + "".join(cards) + '</div>', unsafe_allow_html=True)
        pool = baseline_pool([p for t in league.teams for p in t.roster] + list(free), league.year)
        render_player_comparison(team, lineup, raw_team["comparison"], week, int(league.current_week),
                                 free, league.year, league.league_id, pool, league.pro_schedule)
        st.markdown('<h4 style="text-align:center;margin-top:32px;">Waiver &amp; free-agent signings</h4>', unsafe_allow_html=True)
        if not recommendations:
            st.info("No eligible roster swap improves the remaining-week estimate after rebuilding legal daily lineups for both rosters.")
        roster_lock = raw["settings"]["rosterSettings"].get("rosterLocktimeType")
        if roster_lock == "FIRSTGAME_SCORINGPERIOD":
            dates = [game["date"] for schedule in league.pro_schedule.values()
                     for game in schedule.get(str(league.current_week), []) if game.get("date")]
            if dates and min(dates) / 1000 <= now.timestamp():
                st.info("Today's roster-add window may be locked after the first game. No same-day add recommendations are shown.")
                return
        if recommendations:
            columns = st.columns(len(recommendations), gap="medium")
            for column_index, rec in enumerate(recommendations):
                with columns[column_index]:
                    add, drop = rec["add"], rec["drop"]
                    with st.container(border=True, key=f"win_card_{team.team_id}_{add.playerId}_{drop.playerId}"):
                        add_time = game_time(add, int(league.current_week))
                        drop_note = "No game today" if not game_time(drop, int(league.current_week)) else "Has a game today"
                        lineup_note = ("Out of today's active lineup: " + ", ".join(name for name, _ in rec["benched"])) if rec["benched"] else ("Fills an available active slot" if rec["added_slot"] else "Improves the remaining-week lineup")
                        lineup_note += (f' · {add.name} starts at {rec["added_slot"]}' if rec['added_slot'] else f' · {add.name} contributes later this matchup')
                        if rec["moved"]:
                            lineup_note += " · " + "; ".join(f"{name}: {old} → {new}" for name, old, new in rec["moved"])
                        st.markdown(
                            '<div class="signing-card-body">'
                            '<div style="display:grid;grid-template-columns:minmax(0,1fr) 22px minmax(0,1fr);align-items:center;gap:6px;margin:4px 0 14px;">'
                            '<div style="display:flex;flex-direction:column;align-items:center;gap:4px;min-width:0;text-align:center;">'
                            f'<img src="https://a.espncdn.com/i/headshots/nba/players/full/{add.playerId}.png" '
                            f'alt="{escape(add.name, quote=True)}" loading="lazy" style="width:64px;max-width:100%;height:54px;object-fit:contain;">'
                            f'<div><div style="font-size:14px;font-weight:700;line-height:1.3;min-height:36px;overflow-wrap:anywhere;">{escape(add.name)}</div>'
                            '<div style="font-size:11px;font-weight:650;color:#28a745;text-align:center;">ADD</div></div></div>'
                            '<span style="font-size:24px;opacity:.6;text-align:center;">⇄</span>'
                            '<div style="display:flex;flex-direction:column;align-items:center;gap:4px;min-width:0;text-align:center;">'
                            f'<img src="https://a.espncdn.com/i/headshots/nba/players/full/{drop.playerId}.png" '
                            f'alt="{escape(drop.name, quote=True)}" loading="lazy" style="width:64px;max-width:100%;height:54px;object-fit:contain;">'
                            f'<div><div style="font-size:14px;font-weight:700;line-height:1.3;min-height:36px;overflow-wrap:anywhere;">{escape(drop.name)}</div>'
                            '<div style="font-size:11px;font-weight:650;color:#dc3545;text-align:center;">DROP</div></div></div></div>'
                            '<div class="signing-summary" style="text-align:center;">'
                            f'<p style="font-size:16px;font-weight:700;margin:8px 0 4px;color:#28a745;">'
                            f'Weekly impact: +{100 * rec["gain"] / len(CATEGORIES):.2f} pts</p>'
                            f'<p style="font-size:11px;line-height:1.5;opacity:.7;margin:0 0 10px;">'
                            f'Matchup fit (0–100): {100 * objective(rec["before"], raw_team["comparison"]["opponent"]) / len(CATEGORIES):.1f}'
                            f' → {100 * objective(rec["totals"], raw_team["comparison"]["opponent"]) / len(CATEGORIES):.1f}'
                            ' · Higher impact = greater weekly improvement; not a win probability.</p>'
                            f'<p class="signing-lineup-note" style="font-size:12px;line-height:1.5;margin:10px 0 12px;">{escape(lineup_note)}</p>'
                            f'<p style="font-size:12px;line-height:1.5;margin:8px 0;"><span style="color:#28a745;">Helps:</span> {escape(", ".join(rec["helps"]) or "None")}</p>'
                            f'<p style="font-size:12px;line-height:1.5;margin:8px 0;"><span style="color:#dc3545;">Hurts:</span> {escape(", ".join(rec["hurts"]) or "None")}</p>'
                            f'<p class="signing-drop-note" style="font-size:11px;opacity:.6;margin-top:12px;">'
                            f'{escape(drop.name)}: {drop_note}</p></div></div>', unsafe_allow_html=True)
                        with st.expander("Category changes & lineup"):
                            side = "home" if team.team_id == box.home_team.team_id else "away"
                            base = rec["before"]
                            st.dataframe(pd.DataFrame([{"Category": cat, "Before": base[cat], "After": rec["totals"][cat],
                                                         "Change": rec["totals"][cat] - base[cat]} for cat in CATEGORIES]), hide_index=True,
                                         column_config={name: st.column_config.NumberColumn(format="%.2f")
                                                        for name in ("Before", "After", "Change")})
                            for scoring_day, daily_lineup in rec["weekly_plan"].items():
                                st.write(f"Day {scoring_day}: " + " · ".join(f"{slot}: {p.name}" for p, slot in daily_lineup))
        st.caption("Compares legal daily lineups through the end of the matchup, with and without each swap. Only active-lineup games count. Uses season averages or validated ML; current OUT/IR players stay excluded. Assumes the new roster is kept with no further adds. Whole-week category optimization is approximate. ESPN availability can change.")
    except Exception as error:
        st.warning(f"Win Plan unavailable: {error}")
