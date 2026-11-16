"""Prospective daily forecast archive; never reconstruct historical predictions."""
from datetime import datetime, timezone
from pathlib import Path
import json
import hashlib
import pandas as pd
import streamlit as st
from projections import CATEGORIES, COUNTS, number

ROOT = Path(__file__).resolve().parent / ".forecast_history"


def save_white_thomas_forecasts(league, root=ROOT):
    """Explicit watch pair, including bench players; immutable pregame capture."""
    from projections import averages
    from ml_projections import load_latest, game_projection
    now = datetime.now(timezone.utc)
    day = int(league.current_week)
    rows = []
    model = load_latest()
    for team in league.teams:
        for player in team.roster:
            if player.name not in ("Derrick White", "Meleek Thomas"):
                continue
            schedule = getattr(player, "schedule", {}) or {}
            date = schedule.get(str(day), schedule.get(day, {})).get("date")
            if date is None or date.timestamp() <= now.timestamp():
                continue
            stats, source = averages(player, league.year)
            if "Missing" in source:
                continue
            prediction = game_projection(model, league, player.playerId, day)
            if prediction is not None:
                stats = {key: prediction[key] for key in COUNTS}
                source = "Validated ML / baseline blend"
            from injury_updates import latest_injuries, reported_out_today
            if getattr(player, "injuryStatus", "") in ("OUT", "INJURED_RESERVE", "SUSPENDED", "SUSPENSION") or reported_out_today(latest_injuries(), league, player.playerId, day):
                stats, source = dict.fromkeys(COUNTS, 0.0), "Unavailable today"
            rows.append({"Day": day, "Team": team.team_name, "Player": player.name,
                         "Source": source, "Slot": getattr(player, "lineupSlot", ""),
                         "Game time (UTC)": datetime.fromtimestamp(date.timestamp(), timezone.utc).isoformat(), **stats})
    save_daily_forecasts({"week": int(league.currentMatchupPeriod), "loaded_at": now.isoformat(), "players": rows},
                         league.league_id, league.year, day, root)
    return [row["Player"] for row in rows]


def save_daily_forecasts(snapshot, league_id, season, scoring_day, root=ROOT):
    now = datetime.now(timezone.utc)
    saved_at = datetime.fromisoformat(snapshot["loaded_at"])
    directory = root / f"{league_id}_{season}"
    directory.mkdir(parents=True, exist_ok=True)
    for row in snapshot.get("players", []):
        if row["Day"] != scoring_day:
            continue
        start = datetime.fromisoformat(row["Game time (UTC)"])
        if saved_at >= start or now >= start:
            continue
        # One immutable first pregame forecast per player/team/day.
        token = hashlib.sha256(f'{row["Team"]}:{row["Player"]}'.encode()).hexdigest()[:20]
        path = directory / f"{scoring_day}_{token}.json"
        record = {**row, "Week": snapshot["week"], "Saved at": snapshot["loaded_at"]}
        try:
            with path.open("x", encoding="utf-8") as handle:
                json.dump(record, handle, ensure_ascii=False)
        except FileExistsError:
            pass


def review_rows(saved, boxes):
    actuals = {}
    for box in boxes:
        for side in ("home", "away"):
            team = getattr(box, side + "_team", None)
            for player in getattr(box, side + "_lineup", []) or []:
                actuals[(getattr(team, "team_name", ""), player.name)] = player
    rows = []
    for forecast in saved:
        player = actuals.get((forecast["Team"], forecast["Player"]))
        stats = (getattr(player, "stats", {}) or {}).get(str(forecast["Day"]), {}).get("total")
        if stats is None:
            continue  # Missing data is never treated as a DNP or zero.
        dnp = number(stats, "MIN") == 0
        row = {k: forecast[k] for k in ("Day", "Week", "Team", "Player", "Saved at", "Source")}
        for cat in CATEGORIES:
            if cat in ("FG%", "FT%"):
                made, attempts = ("FGM", "FGA") if cat == "FG%" else ("FTM", "FTA")
                predicted = forecast[made] / forecast[attempts] if forecast[attempts] else None
                m, a = number(stats, made), number(stats, attempts)
                actual = m / a if m is not None and a else None
            else:
                predicted = forecast[cat]
                actual = number(stats, cat)
                if actual is None and dnp:
                    actual = 0.0
            row[f"Predicted {cat}"] = predicted
            row[f"Actual {cat}"] = actual
        rows.append(row)
    return rows


@st.cache_data(ttl=900, show_spinner=False)
def collect_results(_league, league_id, season, scoring_day, archive_stamp):
    directory = ROOT / f"{league_id}_{season}"
    saved, failures = [], []
    for path in sorted(directory.glob("*.json")):
        saved.append(json.loads(path.read_text(encoding="utf-8")))
    completed = [r for r in saved if r["Day"] < scoring_day]
    results = []
    for week, day in sorted({(r["Week"], r["Day"]) for r in completed}):
        try:
            boxes = _league.box_scores(matchup_period=week, scoring_period=day, matchup_total=False)
            results.extend(review_rows([r for r in completed if r["Day"] == day], boxes))
        except Exception:
            failures.append(day)
    return saved, completed, results, failures


def render_forecast_review(league):
    st.markdown("### Forecast accuracy")
    st.caption("Daily player forecasts saved before tipoff, compared with ESPN results after the scoring day closes. First saved forecast is kept; no retrospective predictions. This measures individual game predictions, not lineup optimization quality.")
    directory = ROOT / f"{league.league_id}_{league.year}"
    stamp = tuple(p.name for p in sorted(directory.glob("*.json")))
    if not stamp:
        st.info("No pregame forecasts saved yet. Load / Refresh Data before games begin to start tracking.")
        return
    if st.button("Load / refresh completed results", key="review_refresh"):
        collect_results.clear()
    with st.spinner("Comparing saved forecasts with completed games…"):
        saved, completed, results, failures = collect_results(
            league, league.league_id, league.year, int(league.current_week), stamp)
    st.caption(f"{len(saved)} saved player forecasts · {len(completed)} eligible for evaluation · {len(results)} matched results")
    if failures:
        st.warning("Could not load scoring days: " + ", ".join(map(str, failures)))
    if not results:
        st.info("Awaiting completed scoring days with saved pregame forecasts. Earlier games cannot be evaluated honestly without a saved prediction.")
        return
    frame = pd.DataFrame(results)
    team = st.selectbox("Team", ["Entire league"] + sorted(frame.Team.unique()), key="review_team")
    if team != "Entire league":
        frame = frame[frame.Team == team]
    metrics = []
    for cat in CATEGORIES:
        valid = frame[[f"Predicted {cat}", f"Actual {cat}"]].dropna()
        error = valid.iloc[:, 0] - valid.iloc[:, 1]
        scale = 100 if cat in ("FG%", "FT%") else 1
        metrics.append({"Category": cat, "Games": len(valid), "Mean absolute error": error.abs().mean() * scale,
                        "Bias (prediction − actual)": error.mean() * scale})
    st.dataframe(pd.DataFrame(metrics).round(3), hide_index=True, width="stretch")
    st.caption("Lower absolute error is better. Positive bias = overprediction. Shooting errors are percentage points; games with no shooting attempts are excluded from those categories. Small samples are provisional.")
    cat = st.selectbox("Inspect category", list(CATEGORIES), key="review_category")
    detail = frame[["Day", "Team", "Player", "Saved at", "Source", f"Predicted {cat}", f"Actual {cat}"]].copy()
    detail["Error"] = detail[f"Predicted {cat}"] - detail[f"Actual {cat}"]
    st.dataframe(detail.sort_values(["Day", "Team", "Player"], ascending=[False, True, True]), hide_index=True, width="stretch")
