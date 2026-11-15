"""Free ESPN game logs, chronological validation and current-matchup ML forecasts."""
from datetime import datetime, timezone
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import math
import os
import time
import numpy as np
import pandas as pd
import requests

CACHE = Path(__file__).resolve().parent / ".ml_cache"
TARGETS = ["MIN", "PTS", "REB", "AST", "STL", "BLK", "3PM", "TO", "FGM", "FGA", "FTM", "FTA"]
VERSION = 2


class RegressionBlend:
    """Per-target algorithm choices frozen using validation, before held-out testing."""
    def __init__(self, models, choices):
        self.models = models
        self.choices = choices

    def fit(self, x, y):
        for model in self.models:
            model.fit(x, y)
        return self

    def predict(self, x):
        predictions = [model.predict(x) for model in self.models]
        return np.column_stack([predictions[int(choice)][:, index] for index, choice in enumerate(self.choices)])


def atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False), encoding="utf-8")
    os.replace(temp, path)


def parse_log(data, player_id, season):
    names = data.get("names", [])
    events = data.get("events", {})
    rows = []
    for section in data.get("seasonTypes", []):
        if "Regular Season" not in section.get("displayName", ""):
            continue
        for category in section.get("categories", []):
            if category.get("type") != "event":
                continue
            for item in category.get("events", []):
                event = events.get(str(item.get("eventId")), {})
                stats = dict(zip(names, item.get("stats", [])))
                try:
                    minute = str(stats["minutes"])
                    minutes = sum(float(v) / (60 ** i) for i, v in enumerate(minute.split(":")))
                    if minutes <= 0:
                        continue
                    row = {"player_id": int(player_id), "season": int(season), "event_id": str(item["eventId"]),
                           "date": event["gameDate"], "team": str(event["team"]["id"]),
                           "opponent": str(event["opponent"]["id"]), "home": int(event.get("atVs") == "vs"), "MIN": minutes}
                    if event.get("homeTeamScore") is not None and event.get("awayTeamScore") is not None:
                        row["team_points"] = float(event["homeTeamScore"] if row["home"] else event["awayTeamScore"])
                        row["opponent_points"] = float(event["awayTeamScore"] if row["home"] else event["homeTeamScore"])
                    for field, target in (("points", "PTS"), ("totalRebounds", "REB"), ("assists", "AST"),
                                          ("steals", "STL"), ("blocks", "BLK"), ("turnovers", "TO")):
                        row[target] = float(stats[field])
                    for field, made, attempts in (("fieldGoalsMade-fieldGoalsAttempted", "FGM", "FGA"),
                                                  ("freeThrowsMade-freeThrowsAttempted", "FTM", "FTA"),
                                                  ("threePointFieldGoalsMade-threePointFieldGoalsAttempted", "3PM", "3PA")):
                        first, second = str(stats[field]).split("-")
                        row[made], row[attempts] = float(first), float(second)
                    if all(math.isfinite(row[t]) and row[t] >= 0 for t in TARGETS):
                        rows.append(row)
                except (KeyError, TypeError, ValueError):
                    continue
    return rows


def fetch_log(player_id, season, current_season):
    path = CACHE / "logs" / f"{player_id}_{season}.json"
    if path.exists() and (season < current_season or time.time() - path.stat().st_mtime < 1800):
        return parse_log(json.loads(path.read_text(encoding="utf-8")), player_id, season)
    url = f"https://site.web.api.espn.com/apis/common/v3/sports/basketball/nba/athletes/{player_id}/gamelog"
    for attempt in range(3):
        try:
            response = requests.get(url, params={"season": season}, timeout=(8, 25))
            response.raise_for_status()
            data = response.json()
            if isinstance(data, dict) and "filters" in data and "seasonTypes" not in data and "events" not in data:
                # ESPN returns filters only for seasons before a player's NBA debut.
                data["seasonTypes"] = []
            if not isinstance(data, dict) or "seasonTypes" not in data:
                raise ValueError("Unexpected ESPN gamelog response")
            atomic_json(path, data)
            return parse_log(data, player_id, season)
        except (requests.RequestException, ValueError):
            if attempt == 2:
                raise
            time.sleep(attempt + 1)


def clean_predictions(values):
    values = np.maximum(np.asarray(values, dtype=float), 0)
    if values.ndim == 1:
        values = values[None, :]
    ix = {key: i for i, key in enumerate(TARGETS)}
    values[:, ix["MIN"]] = np.minimum(values[:, ix["MIN"]], 48)
    for made, attempts in (("FGM", "FGA"), ("FTM", "FTA")):
        values[:, ix[made]] = np.minimum(values[:, ix[made]], values[:, ix[attempts]])
    values[:, ix["3PM"]] = np.minimum(values[:, ix["3PM"]], values[:, ix["FGM"]])
    # A coherent scoring line: 2*FGM + 3PM + FTM.
    values[:, ix["PTS"]] = 2 * values[:, ix["FGM"]] + values[:, ix["3PM"]] + values[:, ix["FTM"]]
    return values


def feature_row(history, date, origin, team, opponent, home):
    """Everything in history must strictly precede the forecast origin."""
    past = history[history.date < origin].sort_values("date")
    if len(past) < 8:
        return None
    recent = past.tail(20)
    current = past[past.season == int(date.year + (date.month >= 8))]
    season = current if len(current) >= 5 else recent
    features = {"team": str(team), "opponent": str(opponent), "home": int(home),
                "days_since_last_at_origin": min(60, (origin - past.date.iloc[-1]).total_seconds() / 86400),
                "horizon_days": (date - origin).total_seconds() / 86400,
                "prior_games": len(current)}
    for target in TARGETS:
        for window in (5, 10, 20):
            features[f"{target}_last{window}"] = float(past[target].tail(window).mean())
        features[f"{target}_season"] = float(season[target].mean())
        features[f"{target}_std"] = float(recent[target].std(ddof=0))
    baseline = season[TARGETS].mean().to_numpy(float)
    weighted = .6 * baseline + .3 * past[TARGETS].tail(10).mean().to_numpy(float) + .1 * past[TARGETS].tail(5).mean().to_numpy(float)
    return features, baseline, weighted


def team_context(history):
    if not {"team_points", "opponent_points"}.issubset(history.columns):
        return {}
    games = history.dropna(subset=["team_points", "opponent_points"]).drop_duplicates("event_id")
    rows = []
    for row in games.itertuples():
        rows.extend([{"team": row.team, "date": row.date, "scored": row.team_points, "allowed": row.opponent_points},
                     {"team": row.opponent, "date": row.date, "scored": row.opponent_points, "allowed": row.team_points}])
    if not rows:
        return {}
    frame = pd.DataFrame(rows)
    return {str(team): data.sort_values("date") for team, data in frame.groupby("team")}


def add_team_features(features, context, origin, cache):
    features = features.copy()
    for role in ("team", "opponent"):
        key = (features[role], origin)
        if key not in cache:
            games = context.get(features[role])
            games = games[games.date < origin].tail(10) if games is not None else None
            cache[key] = {"scored10": float(games.scored.mean()) if games is not None and len(games) else 0.0,
                          "allowed10": float(games.allowed.mean()) if games is not None and len(games) else 0.0,
                          "context_games": len(games) if games is not None else 0}
        features.update({f"{role}_{k}": v for k, v in cache[key].items()})
    return features


def training_rows(history, progress=None):
    features, labels, simple, weighted, dates, seasons, player_ids = [], [], [], [], [], [], []
    context, context_cache = team_context(history), {}
    grouped = history.groupby("player_id")
    for count, (_, player) in enumerate(grouped, 1):
        player = player.sort_values("date")
        origins = {}
        for _, row in player.iterrows():
            date = row.date
            # Simulate issuing a full week forecast at Monday midnight New York.
            local = date.tz_convert("America/New_York")
            origin = (local.normalize() - pd.Timedelta(days=local.weekday())).tz_convert("UTC")
            if origin not in origins:
                origins[origin] = feature_row(player, date, origin, row.team, row.opponent, row.home)
            value = origins[origin]
            if value is None:
                continue
            x, b, w = value
            x = {**x, "team": str(row.team), "opponent": str(row.opponent), "home": int(row.home),
                 "horizon_days": (date - origin).total_seconds() / 86400}
            x = add_team_features(x, context, origin, context_cache)
            features.append(x)
            labels.append([row[t] for t in TARGETS])
            simple.append(b)
            weighted.append(w)
            dates.append(date)
            seasons.append(row.season)
            player_ids.append(row.player_id)
        if progress and (count % 20 == 0 or count == len(grouped)):
            progress(f"Historical features: {count}/{len(grouped)} players · {len(features):,} weekly-origin game forecasts")
    return pd.DataFrame(features), np.array(labels), np.array(simple), np.array(weighted), pd.DatetimeIndex(dates), np.array(seasons), np.array(player_ids)


def fit_and_validate(history, season, progress=lambda message: None):
    from sklearn.ensemble import ExtraTreesRegressor
    from sklearn.linear_model import Ridge
    from sklearn.preprocessing import StandardScaler
    from sklearn.pipeline import make_pipeline
    from sklearn.compose import TransformedTargetRegressor
    progress("Building historical weekly forecasts without future information")
    x, y, simple, weighted, dates, seasons, player_ids = training_rows(history, progress)
    # The first experiment inspected season-1; reserve current completed games
    # as a fresh holdout for this revised recipe instead of retuning on that test.
    train, valid, test = seasons <= season - 2, seasons == season - 1, seasons == season
    if min(int(train.sum()), int(valid.sum()), int(test.sum())) < 200:
        raise ValueError("Not enough historical observations in train, validation and test seasons.")
    # Fit category encoding on training data only; unseen teams become zero columns.
    encoded = pd.get_dummies(x.loc[train], columns=["team", "opponent"], dtype=float)
    columns = encoded.columns.tolist()
    def encode(frame):
        return pd.get_dummies(frame, columns=["team", "opponent"], dtype=float).reindex(columns=columns, fill_value=0)
    forest = TransformedTargetRegressor(
        regressor=ExtraTreesRegressor(n_estimators=100, min_samples_leaf=12, max_features=.8, n_jobs=2, random_state=27),
        transformer=StandardScaler())
    ridge = make_pipeline(StandardScaler(), Ridge(alpha=30))
    algorithms = [forest, ridge]
    names = ["Extra Trees", "Ridge"]
    progress("Training Extra Trees and Ridge on the two earlier seasons")
    candidate_errors = []
    validation_x = encode(x.loc[valid])
    for algorithm in algorithms:
        algorithm.fit(encoded, y[train])
        candidate_errors.append(np.abs(clean_predictions(algorithm.predict(validation_x)) - y[valid]).mean(axis=0))
    algorithm_choice = np.argmin(candidate_errors, axis=0)
    model = RegressionBlend(algorithms, algorithm_choice)
    vpred = clean_predictions(model.predict(validation_x))
    baselines = [clean_predictions(simple), clean_predictions(weighted)]
    val_errors = [np.abs(b[valid] - y[valid]).mean(axis=0) for b in baselines]
    baseline_choice = np.argmin(val_errors, axis=0)
    selected_baseline = np.column_stack([baselines[baseline_choice[i]][:, i] for i in range(len(TARGETS))])
    # Select model/baseline using validation only; keep the next season untouched.
    use_ml = np.abs(vpred - y[valid]).mean(axis=0) < np.minimum(*val_errors) * .99
    progress("Evaluating on the fresh current-season holdout")
    test_ml = clean_predictions(model.predict(encode(x.loc[test])))
    prediction = clean_predictions(np.where(use_ml[None, :], test_ml, selected_baseline[test]))
    reference = selected_baseline[test]
    errors = np.abs(prediction - y[test]).mean(axis=0)
    base_errors = np.abs(reference - y[test]).mean(axis=0)
    # Compare weekly totals too. These are player-week totals, not fantasy rosters.
    week_keys = dates[test].tz_convert("America/New_York").tz_localize(None).to_period("W-SUN").astype(str)
    def weekly(values):
        frame = pd.DataFrame(values, columns=TARGETS)
        frame["player"] = player_ids[test]
        frame["week"] = week_keys
        return frame.groupby(["player", "week"])[TARGETS].sum()
    weekly_truth = weekly(y[test])
    weekly_errors = (weekly(prediction) - weekly_truth).abs().mean()
    weekly_base_errors = (weekly(reference) - weekly_truth).abs().mean()
    report = {"version": VERSION, "train_seasons": sorted(set(seasons[train].tolist())),
              "validation_season": season - 1, "test_season": season, "partial_test_season": True,
              "train_rows": int(train.sum()), "validation_rows": int(valid.sum()), "test_rows": int(test.sum()),
              "forecast_origin": "Monday 00:00 America/New_York; historical features frozen for the week",
              "limitations": ["Conditional on playing; historical DNP and pregame injury snapshots are unavailable.",
                              "Historical sample uses current roster/free-agent cohort, not the full historical NBA population.",
                              "No historical starting-lineup or teammate-injury features are claimed."]}
    report["targets"] = [{"target": t, "ML selected": bool(use_ml[i]),
                           "algorithm": names[int(algorithm_choice[i])] if use_ml[i] else ("Season mean" if baseline_choice[i] == 0 else "Weighted mean"),
                           "test MAE": float(errors[i]),
                           "baseline MAE": float(base_errors[i]),
                           "improvement %": float(100 * (1 - errors[i] / base_errors[i])) if base_errors[i] else 0}
                          for i, t in enumerate(TARGETS)]
    relevant = [TARGETS.index(t) for t in ("PTS", "REB", "AST", "STL", "BLK", "3PM", "TO", "FGM", "FGA", "FTM", "FTA")]
    aggregate = float(np.mean(errors[relevant] / np.maximum(base_errors[relevant], 1e-6)))
    report["relative_test_error"] = aggregate
    report["weekly_targets"] = [{"target": t, "test weekly MAE": float(weekly_errors[t]),
                                 "baseline weekly MAE": float(weekly_base_errors[t])} for t in TARGETS]
    weekly_relative = float(np.mean(weekly_errors.iloc[relevant] / np.maximum(weekly_base_errors.iloc[relevant], 1e-6)))
    report["relative_weekly_test_error"] = weekly_relative
    test_weeks = len(set(week_keys))
    report["test_weeks"] = test_weeks
    report["promoted"] = aggregate < .99 and weekly_relative < .99 and test_weeks >= 4 and bool(use_ml.any())
    progress("Refitting the validated recipe using all completed history")
    full = pd.get_dummies(x, columns=["team", "opponent"], dtype=float)
    model.fit(full, y)
    return model, full.columns.tolist(), use_ml, baseline_choice, report


def _run_ml(league, progress=lambda message: None):
    from win_plan import market_data
    import joblib
    started = time.monotonic()
    season = int(league.year)
    _, free = market_data(league, int(league.current_week))
    # Finite, transparent cohort: all fantasy rosters plus up to 100 free agents.
    players = {p.playerId: p for team in league.teams for p in team.roster}
    players.update({p.playerId: p for p in free[:100]})
    latest = load_latest()
    if (latest and latest.get("season") == season and latest.get("week") == int(league.currentMatchupPeriod)
            and latest.get("player_ids") == sorted(players)
            and (datetime.now(timezone.utc) - datetime.fromisoformat(latest["created_at"])).total_seconds() < 1800):
        progress("Reusing the recent completed run for this matchup and player pool")
        return latest
    rows, failures = [], []
    jobs = [(pid, year) for pid in players for year in range(season - 3, season + 1)]
    progress(f"Downloading free ESPN game logs: {len(players)} players, four seasons (cached locally)")
    with ThreadPoolExecutor(max_workers=3) as pool:
        tasks = {pool.submit(fetch_log, pid, year, season): (pid, year) for pid, year in jobs}
        for count, task in enumerate(as_completed(tasks), 1):
            try:
                rows.extend(task.result())
            except Exception as error:
                failures.append({"player": tasks[task][0], "season": tasks[task][1], "error": type(error).__name__})
            if count % 20 == 0 or count == len(jobs):
                progress(f"Downloaded {count}/{len(jobs)} logs · {len(rows):,} game lines · {len(failures)} failed requests")
    if not rows:
        raise ValueError("No historical ESPN game logs downloaded. Existing projections were preserved.")
    history = pd.DataFrame(rows).drop_duplicates(["player_id", "event_id"])
    history["date"] = pd.to_datetime(history.date, utc=True)
    now = pd.Timestamp.now(tz="UTC")
    history = history[history.date < now - pd.Timedelta(hours=4)].sort_values("date")
    model, columns, use_ml, baseline_choice, report = fit_and_validate(history, season, progress)
    report["download_failures"] = failures
    report["players"] = len(players)
    report["created_at"] = now.isoformat()
    if len(failures) > len(jobs) * .1:
        report["promoted"] = False
        report["blocked_reason"] = "More than 10% of historical requests failed."
    # Forecast only dates in the current ESPN matchup, never later weeks.
    periods = {str(day) for day in league.matchup_ids.get(league.currentMatchupPeriod, [])}
    future, fallback_count = [], 0
    from espn_api.basketball.constant import PRO_TEAM_MAP
    team_ids = {name: str(pid) for pid, name in PRO_TEAM_MAP.items()}
    context, context_cache = team_context(history), {}
    for pid, player in players.items():
        past = history[history.player_id == pid]
        for day, game in (getattr(player, "schedule", {}) or {}).items():
            if str(day) not in periods or not game.get("date"):
                continue
            date = pd.Timestamp(datetime.fromtimestamp(game["date"].timestamp(), timezone.utc))
            if date <= now:
                continue
            # Home/away from the professional schedule, not inferred from the fantasy matchup.
            pro_id = int(team_ids.get(player.proTeam, 0))
            schedule = league.pro_schedule.get(pro_id, {}).get(str(day), [])
            nba_game = next((g for g in schedule if abs(g.get("date", 0) / 1000 - date.timestamp()) < 60), None)
            if not nba_game:
                fallback_count += 1
                continue
            home = int(nba_game["homeProTeamId"] == pro_id)
            opponent = str(nba_game["awayProTeamId"] if home else nba_game["homeProTeamId"])
            features = feature_row(past, date, now, str(pro_id), opponent, home)
            if features is None:
                fallback_count += 1
                continue
            x, simple, weighted = features
            x = add_team_features(x, context, now, context_cache)
            encoded = pd.get_dummies(pd.DataFrame([x]), columns=["team", "opponent"], dtype=float).reindex(columns=columns, fill_value=0)
            pred = clean_predictions(model.predict(encoded))[0]
            baseline = np.array([simple[i] if baseline_choice[i] == 0 else weighted[i] for i in range(len(TARGETS))])
            pred = clean_predictions(np.where(use_ml, pred, baseline))[0]
            future.append({"player_id": int(pid), "day": int(day), "date": date.isoformat(),
                           "stats": dict(zip(TARGETS, map(float, pred)))})
    report["predicted_games"] = len(future)
    report["fallback_games"] = fallback_count
    report["duration_seconds"] = round(time.monotonic() - started, 1)
    if not future:
        report["promoted"] = False
        report["blocked_reason"] = "No remaining games with sufficient history in this matchup."
    payload = {"version": VERSION, "week": int(league.currentMatchupPeriod), "season": season, "player_ids": sorted(players),
               "created_at": now.isoformat(), "promoted": report["promoted"], "games": future, "report": report}
    CACHE.mkdir(exist_ok=True)
    # Save artifacts atomically; keep the last successfully trained artifact on errors.
    temp = CACHE / "model.tmp"
    joblib.dump({"model": model, "columns": columns, "use_ml": use_ml, "baseline_choice": baseline_choice}, temp)
    os.replace(temp, CACHE / "model.joblib")
    stamp = datetime.fromisoformat(payload["created_at"]).strftime("%Y%m%dT%H%M%SZ")
    atomic_json(CACHE / "forecast_history" / f"{stamp}_v{VERSION}.json", payload)
    atomic_json(CACHE / "latest.json", payload)
    return payload


def run_ml(league, progress=lambda message: None):
    """An OS file lock prevents concurrent runs and is released on process exit."""
    CACHE.mkdir(parents=True, exist_ok=True)
    handle = (CACHE / "run.lock").open("a+b")
    try:
        if os.name == "nt":
            import msvcrt
            if handle.seek(0, 2) == 0:
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as error:
                raise RuntimeError("An ML run is already in progress. Wait for it to finish.") from error
        else:
            import fcntl
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as error:
                raise RuntimeError("An ML run is already in progress. Wait for it to finish.") from error
        return _run_ml(league, progress)
    finally:
        handle.close()


def load_latest():
    try:
        value = json.loads((CACHE / "latest.json").read_text(encoding="utf-8"))
        return value if value.get("version") == VERSION else None
    except (OSError, ValueError):
        return None


def active_model_stamp(payload, league):
    if not payload or not payload.get("promoted") or payload.get("week") != int(league.currentMatchupPeriod) or payload.get("season") != int(league.year):
        return ""
    # Avoid using an old run as if it reflected today's injury/role information.
    if (datetime.now(timezone.utc) - datetime.fromisoformat(payload["created_at"])).total_seconds() > 24 * 3600:
        return ""
    return payload["created_at"]


def game_projection(payload, league, player_id, day):
    if not active_model_stamp(payload, league):
        return None
    return next((g["stats"] for g in payload["games"] if g["player_id"] == player_id and g["day"] == int(day)), None)
