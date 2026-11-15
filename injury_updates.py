"""Timestamped free ESPN injury reports; no invented participation probabilities."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
import re
import json
import requests
from ml_projections import CACHE, atomic_json


def athlete_id(athlete):
    if athlete.get("id"):
        return int(athlete["id"])
    for link in athlete.get("links", []):
        match = re.search(r"/id/(\d+)", link.get("href", ""))
        if match:
            return int(match.group(1))
    return None


def parse_reports(data, now):
    reports = {}
    for team in data.get("injuries", []):
        for report in team.get("injuries", []):
            athlete = report.get("athlete", {})
            pid = athlete_id(athlete)
            if pid is None:
                continue
            details = report.get("details", {})
            designation = str(details.get("fantasyStatus", {}).get("abbreviation", ""))
            status = str(report.get("status", "Unknown"))
            normalized = status.upper().replace("-", "_").replace(" ", "_")
            assessment = ("Reported out" if normalized == "OUT" else
                          "Unlikely (doubtful)" if normalized == "DOUBTFUL" or designation == "D" else
                          "Likely (probable), not confirmed" if designation == "P" else "Uncertain · Game-time decision")
            item = {"player_id": pid, "name": athlete.get("displayName", "Unknown"), "status": normalized,
                    "assessment": assessment, "designation": designation, "reported_at": report.get("date"),
                    "headline": report.get("shortComment", ""), "news": report.get("longComment", ""),
                    "expected_return": details.get("returnDate"),
                    "source": f"https://www.espn.com/nba/player/_/id/{pid}"}
            existing = reports.get(str(pid))
            if existing is None or str(item["reported_at"] or "") > str(existing["reported_at"] or ""):
                reports[str(pid)] = item
    return {"checked_at": now.isoformat(), "source_updated_at": data.get("timestamp"), "reports": reports}


def check_injuries():
    response = requests.get("https://site.api.espn.com/apis/site/v2/sports/basketball/nba/injuries", timeout=(8, 25))
    response.raise_for_status()
    data = response.json()
    if "injuries" not in data:
        raise ValueError("ESPN did not return a valid injury feed")
    payload = parse_reports(data, datetime.now(timezone.utc))
    stamp = datetime.fromisoformat(payload["checked_at"]).strftime("%Y%m%dT%H%M%SZ")
    atomic_json(CACHE / "injury_history" / f"{stamp}.json", payload)
    atomic_json(CACHE / "injuries_latest.json", payload)
    return payload


def latest_injuries():
    try:
        return json.loads((CACHE / "injuries_latest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def reported_out_today(payload, league, player_id, day):
    if not payload or int(day) != int(league.current_week):
        return False
    now = datetime.now(timezone.utc)
    if (now - datetime.fromisoformat(payload["checked_at"])).total_seconds() > 6 * 3600:
        return False
    report = payload["reports"].get(str(player_id))
    if not report or report["status"] != "OUT" or not report.get("reported_at"):
        return False
    reported = datetime.fromisoformat(report["reported_at"].replace("Z", "+00:00"))
    return 0 <= (now - reported).total_seconds() <= 48 * 3600


def render_injuries(league, payload, expanded=False, selection_host=None):
    import pandas as pd
    import streamlit as st
    teams = sorted(league.teams, key=lambda t: 0 if t.team_name.casefold().startswith("nadav") else
                   (1 if t.team_name.casefold().startswith("alon") else 2))
    team_map = {t.team_id: t for t in teams}
    preferred = st.session_state.get("user_team_id")
    choices = list(team_map) + [None]
    host = selection_host.container() if selection_host is not None else st.container()
    with host:
        selected_team = st.selectbox("Team", choices, index=choices.index(preferred) if preferred in team_map else 0,
                                     format_func=lambda tid: team_map[tid].team_name if tid is not None else "All teams",
                                     key="injury_team_id", label_visibility="collapsed")
    with st.container():
        checked = datetime.fromisoformat(payload["checked_at"]).astimezone(ZoneInfo("Asia/Jerusalem"))
        st.caption(f"Checked: {checked:%d/%m/%Y %H:%M} Israel · Source: ESPN injury reports")
        rows = []
        for team in league.teams:
            if selected_team is not None and team.team_id != selected_team:
                continue
            for player in team.roster:
                report = payload["reports"].get(str(player.playerId))
                if report:
                    rows.append({"Player": player.name, "Team": team.team_name, "Status": report["status"],
                                 "Assessment": report["assessment"], "Latest update": report["headline"],
                                 "Report time (UTC)": report["reported_at"], "Source": report["source"]})
                elif player.injuryStatus in ("DAY_TO_DAY", "DTD", "OUT", "QUESTIONABLE"):
                    rows.append({"Player": player.name, "Team": team.team_name, "Status": player.injuryStatus,
                                 "Assessment": "No matching update; availability remains uncertain", "Latest update": "", "Report time (UTC)": "", "Source": ""})
        if rows:
            st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True, height=38 + 35 * len(rows) + 4,
                         column_config={"Source": st.column_config.LinkColumn(display_text="ESPN")})
            selected = st.selectbox("Read player update", [r["Player"] for r in rows], key="injury_player_news")
            pid = next(p.playerId for t in league.teams for p in t.roster if p.name == selected)
            report = payload["reports"].get(str(pid))
            if report:
                st.write(report["news"] or report["headline"])
                st.markdown(f'[ESPN player report]({report["source"]})')
        else:
            st.info("No injury reports matched the fantasy rosters. This is not a guarantee that every player will play.")
        st.caption("Uncertain players keep their conditional-on-playing projection. No uncalibrated probability is applied. Only a fresh OUT designation sets today's remaining projection to zero; future days are not automatically zeroed.")
    render_return_watch(league, payload, team_map.get(selected_team))


def render_return_watch(league, payload, selected_team):
    import pandas as pd
    import streamlit as st
    from win_plan import market_data
    from projections import averages
    from power import calculate_roster_power, CATEGORIES
    st.markdown('<h3 style="text-align:center;">Injured free agents · Return watch</h3>', unsafe_allow_html=True)
    try:
        _, free = market_data(league, int(league.current_week))
    except Exception as error:
        st.info(f"Free agents could not be loaded: {error}")
        return
    today = datetime.now(ZoneInfo("America/New_York")).date()
    power = calculate_roster_power(league.teams, league.year) if selected_team else None
    team_row = power[power.team_name == selected_team.team_name.strip()].iloc[0] if power is not None and not power.empty else None
    candidates = []
    for player in free:
        report = payload["reports"].get(str(player.playerId))
        if not report:
            continue
        text = (report["headline"] + " " + report["news"]).lower()
        if any(phrase in text for phrase in ("season-ending", "out for the season", "no timetable", "out indefinitely")):
            continue
        try:
            return_date = datetime.fromisoformat(report["expected_return"]).date()
        except (TypeError, ValueError):
            continue
        days = (return_date - today).days
        if not 0 <= days <= 14:
            continue
        avg, source = averages(player, league.year)
        helps = []
        if team_row is not None and "Missing" not in source:
            for cat in CATEGORIES:
                if cat in ("FG%", "FT%"):
                    made, attempts = ("FGM", "FGA") if cat == "FG%" else ("FTM", "FTA")
                    value = avg[made] / avg[attempts] if avg[attempts] else None
                else:
                    value = avg[cat]
                if value is not None and (value < team_row[f"{cat}_value"] if cat == "TO" else value > team_row[f"{cat}_value"]):
                    helps.append(cat)
        quality = avg["PTS"] / 20 + avg["REB"] / 6 + avg["AST"] / 5 + avg["STL"] + avg["BLK"] + avg["3PM"] / 2
        caution = "Re-evaluation is not a return date" if re.search(r"re.?evaluat", text) else "Estimated date; not confirmed"
        candidates.append({"Player": player.name, "Position": player.position, "Status": report["status"],
                           "Return estimate": return_date.isoformat(), "Could help": ", ".join(helps) or "—",
                           "Caution": caution, "Latest update": report["headline"], "Source": report["source"],
                           "_days": days, "_quality": quality})
    if not candidates:
        st.info("No immediately available injured players have a usable return estimate within 14 days.")
        return
    table = pd.DataFrame(candidates).sort_values(["_days", "_quality"], ascending=[True, False]).drop(columns=["_days", "_quality"])
    st.dataframe(table, hide_index=True, use_container_width=True,
                 column_config={"Source": st.column_config.LinkColumn(display_text="ESPN")})
    st.caption("Watchlist only: these players are free agents available to add now, not pending waiver claims. ESPN return estimates may move; verify the report and your IR space before using an acquisition.")
