"""Backend-only history of weekly projections, separate from player forecasts."""
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from projections import CATEGORIES, category_winner, load_projections, number

ROOT = Path(__file__).resolve().parent / ".forecast_history" / "matchups"
log = logging.getLogger(__name__)


def directory(league, week, root):
    return root / str(league.league_id) / str(league.year) / str(week)


def write_record(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf8") as f:
        temp = Path(f.name)
        try:
            json.dump(data, f, ensure_ascii=False, allow_nan=False)
        except Exception:
            f.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        # Publish only complete files. Replaying a cached snapshot cannot replace it.
        if path.name == "final.json":
            temp.replace(path)
        else:
            try:
                if os.name == "nt":
                    temp.rename(path)  # Windows rejects an existing destination.
                else:
                    path.hardlink_to(temp)
            except FileExistsError:
                pass
    finally:
        temp.unlink(missing_ok=True)


def save_snapshot(league, snapshot, root=ROOT):
    week = snapshot["week"]
    if week != int(league.currentMatchupPeriod):
        return
    names = {t.team_id: t.team_name for t in league.teams}
    games = [
        dict(home_id=h, away_id=a, home=names[h], away=names[a], **result)
        for (w, h, a), result in snapshot["results"].items() if w == week
    ]
    if not games:
        return
    data = {k: snapshot.get(k) for k in ("week", "loaded_at", "days_remaining", "ml_stamp", "injury_stamp")}
    data.update(league_id=league.league_id, season=league.year, games=games)
    timestamp = datetime.fromisoformat(data["loaded_at"]).astimezone(timezone.utc)
    write_record(directory(league, week, root) / timestamp.strftime("%Y%m%dT%H%M%S%fZ.json"), data)


def tracked_projections(league):
    snapshot = load_projections(league)
    try:
        save_snapshot(league, snapshot)
    except Exception:
        log.exception("Weekly forecast archive failed")
    return snapshot


def save_finals(league, week, boxes, root=ROOT):
    folder = directory(league, week, root)
    if week >= int(league.currentMatchupPeriod) or not folder.is_dir():
        return
    games = {}
    for box in boxes:
        if not all(hasattr(team, "team_id") for team in (box.home_team, box.away_team)):
            continue
        if box.home_wins + box.away_wins + box.home_ties != len(CATEGORIES):
            continue
        results = {c: box.home_stats.get(c, {}).get("result") for c in CATEGORIES}
        if any(v not in ("WIN", "LOSS", "TIE") for v in results.values()):
            continue
        games[f"{box.home_team.team_id}-{box.away_team.team_id}"] = {
            "score": [box.home_wins, box.away_wins], "results": results,
            "totals": {s: {c: number(getattr(box, s + "_stats"), c) for c in CATEGORIES}
                       for s in ("home", "away")}}
    if games:
        path = folder / "final.json"
        old = json.loads(path.read_text(encoding="utf8")) if path.exists() else {}
        if any(old.get(key) != value for key, value in games.items()):
            write_record(path, {**old, **games})


def history(league_id, season, week, team_id, root=ROOT):
    """Chronological forecasts. Positive error means too many wins predicted."""
    folder = root / str(league_id) / str(season) / str(week)
    path = folder / "final.json"
    finals = json.loads(path.read_text(encoding="utf8")) if path.exists() else {}
    for file in sorted(folder.glob("*Z.json")):
        snapshot = json.loads(file.read_text(encoding="utf8"))
        for game in snapshot["games"]:
            h, a = game["home_id"], game["away_id"]
            if team_id not in (h, a):
                continue
            index = int(team_id == a)
            row = {"loaded_at": snapshot["loaded_at"], "days_remaining": snapshot["days_remaining"],
                   "opponent": game["home" if index else "away"], "warnings": game["warnings"],
                   "forecast": game["score"][::1-2*index] if game["score"] else None,
                   "projected_stats": game["totals"]["away" if index else "home"]}
            final = finals.get(f"{h}-{a}")
            if final and row["forecast"]:
                row["actual"] = final["score"][::1-2*index]
                row["win_error"] = row["forecast"][0] - row["actual"][0]
                row["actual_stats"] = final["totals"]["away" if index else "home"]
                row["missed_categories"] = [
                    c for c in CATEGORIES
                    if category_winner(game["totals"]["home"][c], game["totals"]["away"][c], c)
                    != {"WIN": 1, "TIE": 0, "LOSS": -1}[final["results"][c]]
                ]
            plan_file = folder / "plans" / str(team_id) / file.name
            if plan_file.exists():
                plan = json.loads(plan_file.read_text(encoding="utf8"))
                row["suggested_plan"] = plan
                if "actual" in row and plan["score"]:
                    plan["win_error"] = plan["score"][0] - row["actual"][0]
            yield row

def save_plan(league, team_id, snapshot, comparison, root=ROOT):
    """Pair the first suggested lineup for this team with the original forecast."""
    from projections import category_score
    try:
        stamp = datetime.fromisoformat(snapshot["loaded_at"]).astimezone(timezone.utc)
        file = directory(league, snapshot["week"], root) / "plans" / str(team_id) / stamp.strftime("%Y%m%dT%H%M%S%fZ.json")
        if not file.exists():
            write_record(file, {"saved_at": datetime.now(timezone.utc).isoformat(),
                                "stats": comparison["suggested"],
                                "score": category_score(comparison["suggested"], comparison["opponent"])})
    except Exception:
        log.exception("Could not archive suggested lineup")
