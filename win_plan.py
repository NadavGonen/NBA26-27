"""Read-only daily free-agent recommendations using legal lineup assignments."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from html import escape
import json
import math
import pandas as pd
import streamlit as st
from espn_api.basketball.player import Player
from espn_api.basketball.constant import POSITION_MAP
from projections import averages, COUNTS, CATEGORIES, BENCH
from records_view import short_name

LOCAL_ZONE = ZoneInfo("Asia/Jerusalem")


def game_time(player, day):
    game = (getattr(player, "schedule", {}) or {}).get(str(day), {})
    date = game.get("date")
    return datetime.fromtimestamp(date.timestamp(), timezone.utc) if date else None


def shooting(totals):
    totals = totals.copy()
    for cat, made, attempted in (("FG%", "FGM", "FGA"), ("FT%", "FTM", "FTA")):
        totals[cat] = totals[made] / totals[attempted] if totals[attempted] else 0.0
    return totals


def objective(totals, opponent):
    """Smooth category advantages favor reachable categories over already safe ones."""
    score = 0.0
    for cat in CATEGORIES:
        scale = max(abs(opponent[cat]) * .08, .012 if cat in ("FG%", "FT%") else 2.0)
        margin = (totals[cat] - opponent[cat]) / scale
        if cat == "TO":
            margin = -margin
        score += 1 / (1 + math.exp(-max(-40, min(40, margin))))
    return score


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


@st.cache_resource(ttl=180, show_spinner=False)
def market_data(_league, scoring_day):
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
    existing_rows = [r for r in snapshot.get("players", []) if r["Team"] == team.team_name and r["Day"] == day]
    baseline_day = {key: sum(r[key] for r in existing_rows) for key in COUNTS}
    # Locked active slots are preserved, including games already underway.
    available_slots = slots.copy()
    locked = []
    roster = list(team.roster)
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
    valid_roster = [p for p in roster if game_time(p, day) and game_time(p, day) > now
                    and slot_by_id.get(p.playerId) not in ("IR", "IL", "IL+")
                    and p.injuryStatus not in ("OUT", "INJURED_RESERVE", "SUSPENSION", "SUSPENDED")]
    avg = {}
    for p in roster + free:
        value, source = averages(p, league.year)
        if "Missing" not in source:
            avg[p.playerId] = value
    valid_roster = [p for p in valid_roster if p.playerId in avg]

    def estimate(lineup, drop=None):
        new = {key: base[key] - baseline_day[key] + sum(avg[p.playerId][key] for p, _ in lineup) for key in COUNTS}
        # A released player also loses any remaining projected contributions this matchup.
        if drop is not None:
            for row in snapshot.get("players", []):
                if row["Team"] == team.team_name and row["Player"] == drop.name and row["Day"] > day:
                    for key in COUNTS:
                        new[key] -= row[key]
        return shooting(new)

    values = {pid: objective(shooting({k: base[k] + stats[k] for k in COUNTS}), opponent) - objective(base, opponent)
              for pid, stats in avg.items()}
    # Prefer filling legal slots, even if an individual player adds turnovers.
    values = {pid: value + 2 for pid, value in values.items()}
    baseline_lineup = legal_lineup(valid_roster, available_slots, values)
    no_add = estimate(baseline_lineup)
    drops = [p for p in roster if p.playerId not in locked and p.playerId in avg
             and metadata.get(p.playerId, {}).get("playerPoolEntry", {}).get("player", {}).get("droppable") is True
             and not (game_time(p, day) and game_time(p, day) <= now)
             and not metadata.get(p.playerId, {}).get("pendingTransactionIds")]
    # Protect the stronger half of the roster from daily streaming recommendations.
    def roster_quality(player):
        value = avg[player.playerId]
        return (value["PTS"] / 20 + value["REB"] / 6 + value["AST"] / 5 +
                value["STL"] + value["BLK"] + value["3PM"] / 2 - value["TO"] / 3)
    ranked_roster = sorted([p for p in roster if p.playerId in avg
                            and slot_by_id.get(p.playerId) not in ("IR", "IL", "IL+")], key=roster_quality)
    streamable = {p.playerId for p in ranked_roster[:max(1, len(ranked_roster) // 2)]}
    drops = [p for p in drops if p.playerId in streamable]
    idle_drops = [p for p in drops if not game_time(p, day)]
    if idle_drops:
        drops = idle_drops
    recommendations = []
    position_limits = roster_settings.get("positionLimits", {})
    for add in free:
        date = game_time(add, day)
        if not date or date <= now or add.playerId not in avg or add.injuryStatus in ("OUT", "INJURED_RESERVE", "SUSPENDED", "SUSPENSION"):
            continue
        choices = []
        for drop in drops:
            # ESPN default-position limits (e.g. max four centers).
            position_id = next((str(k + 1) for k, v in POSITION_MAP.items() if isinstance(k, int) and v == add.position), None)
            limit = position_limits.get(position_id, -1)
            count = sum(p.position == add.position for p in roster if p.playerId != drop.playerId) + 1
            if limit >= 0 and count > limit:
                continue
            lineup = legal_lineup([p for p in valid_roster if p.playerId != drop.playerId] + [add], available_slots, values)
            if not any(p.playerId == add.playerId for p, _ in lineup):
                continue
            final = estimate(lineup, drop)
            gain = objective(final, opponent) - objective(no_add, opponent)
            choices.append((gain, not bool(game_time(drop, day)), -sum(avg[drop.playerId].values()), drop, final, lineup))
        if choices:
            gain, _, _, drop, final, lineup = max(choices, key=lambda row: row[:3])
            if gain <= 1e-6:
                continue
            improvements, harms = [], []
            for cat in CATEGORIES:
                delta = final[cat] - base[cat]
                helpful = delta < -1e-8 if cat == "TO" else delta > 1e-8
                harmful = delta > 1e-8 if cat == "TO" else delta < -1e-8
                if helpful:
                    improvements.append(cat)
                if harmful:
                    harms.append(cat)
            win = sum(final[c] < opponent[c] if c == "TO" else final[c] > opponent[c] for c in CATEGORIES)
            loss = sum(final[c] > opponent[c] if c == "TO" else final[c] < opponent[c] for c in CATEGORIES)
            recommendations.append({"add": add, "drop": drop, "gain": gain, "totals": final,
                                    "helps": improvements, "hurts": harms, "score": (win, loss), "lineup": lineup})
    return rows, baseline_lineup, sorted(recommendations, key=lambda row: row["gain"], reverse=True)[:5], raw_team


def render_win_plan(league, box, week, snapshot):
    st.divider()
    st.markdown('<h2 style="text-align:center;">Daily Win Plan</h2>', unsafe_allow_html=True)
    if week != int(league.currentMatchupPeriod):
        st.info("Win Plan is available for the current matchup only.")
        return
    team = st.radio("Your team", [box.home_team, box.away_team], format_func=lambda t: short_name(t.team_name),
                    horizontal=True, key=f"win_plan_team_{week}_{box.home_team.team_id}")
    now = datetime.now(timezone.utc)
    st.caption(f'{now.astimezone(LOCAL_ZONE):%d/%m/%Y %H:%M} Israel · ESPN scoring day {league.current_week}')
    if not st.button("Find today's top 5 adds", key=f"plan_run_{team.team_id}", use_container_width=False):
        return
    try:
        with st.spinner("Checking free agents, legal positions and projected category changes…"):
            raw, free = market_data(league, int(league.current_week))
            rows, lineup, recommendations, raw_team = recommend(league, box, team, snapshot, raw, free, now)
        st.markdown("#### Your players playing today")
        st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True)
        st.markdown("#### Suggested active lineup · Maximum six")
        started = [r for r in rows if r["Status"] == "Started / locked" and r["Slot"] not in BENCH]
        st.dataframe(pd.DataFrame(started + [{"Player": p.name, "Slot": slot, "Status": "Suggested"} for p, slot in lineup]),
                     hide_index=True, use_container_width=True)
        settings = raw["settings"]["acquisitionSettings"]
        if settings.get("matchupLimitPerScoringPeriod"):
            st.caption(f"ESPN allows {int(settings['matchupAcquisitionLimit'])} add(s) per scoring day. These are alternatives, not a combined plan. Check remaining adds and effective date in ESPN before adding.")
        if not recommendations:
            st.info("No eligible free-agent add improves the projected matchup over your best available lineup today.")
        transactions = raw.get("plan_transactions")
        if transactions is not None and settings.get("matchupLimitPerScoringPeriod"):
            used = sum(t.get("teamId") == team.team_id and int(t.get("scoringPeriodId", -1)) == int(league.current_week)
                       and t.get("status") == "EXECUTED" for t in transactions)
            if used >= int(settings["matchupAcquisitionLimit"]):
                st.info("Today's acquisition limit has already been used. No additional add is recommended today.")
                return
        roster_lock = raw["settings"]["rosterSettings"].get("rosterLocktimeType")
        if roster_lock == "FIRSTGAME_SCORINGPERIOD":
            dates = [game["date"] for schedule in league.pro_schedule.values()
                     for game in schedule.get(str(league.current_week), []) if game.get("date")]
            if dates and min(dates) / 1000 <= now.timestamp():
                st.info("Today's roster-add window may be locked after the first game. No same-day add recommendations are shown.")
                return
        for index, rec in enumerate(recommendations, 1):
            add, drop = rec["add"], rec["drop"]
            with st.container(border=True):
                st.markdown(f"#### {index}. Add {escape(add.name)} · Drop {escape(drop.name)}")
                st.write(f"{add.position} · {game_time(add, int(league.current_week)).astimezone(LOCAL_ZONE):%d/%m %H:%M} Israel · Projected result: {rec['score'][0]}–{rec['score'][1]}")
                st.write("Helps: " + (", ".join(rec["helps"]) or "No net category increases"))
                st.write("Hurts: " + (", ".join(rec["hurts"]) or "None"))
                st.caption("Drop does not play today" if not game_time(drop, int(league.current_week)) else "Drop has a game today; alternatives offered less benefit")
                with st.expander("Projected category changes and legal lineup"):
                    side = "home" if team.team_id == box.home_team.team_id else "away"
                    base = snapshot["results"][(week, box.home_team.team_id, box.away_team.team_id)]["totals"][side]
                    st.dataframe(pd.DataFrame([{"Category": cat, "Before": base[cat], "After": rec["totals"][cat],
                                                 "Change": rec["totals"][cat] - base[cat]} for cat in CATEGORIES]), hide_index=True)
                    st.write(" · ".join(f"{slot}: {p.name}" for p, slot in rec["lineup"]))
        st.caption("Estimates use the same player averages as Projected. Future projected contributions of the released player are removed. No future adds are assumed. ESPN eligibility and availability can change.")
    except Exception as error:
        st.warning(f"Win Plan unavailable: {error}")
