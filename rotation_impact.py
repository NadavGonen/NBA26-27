"""Estimate additional minutes from overlapping NBA depth-chart roles."""
from collections import defaultdict
import requests
import streamlit as st


@st.cache_data(ttl=1800, max_entries=40, show_spinner=False)
def depth_chart(team_id, season):
    url = f"https://site.api.espn.com/apis/site/v2/sports/basketball/nba/teams/{team_id}/depthcharts"
    response = requests.get(url, timeout=(3, 6))
    response.raise_for_status()
    data = response.json()
    if int(data["season"]["year"]) != season:
        return {}
    return {pos.upper(): [int(p["id"]) for p in line["athletes"]]
            for pos, line in data["depthchart"][0]["positions"].items()}


def rotation_minutes(chart, events, team_id, out, logs, pool):
    """Split each absence once, using minutes per team game, including DNPs."""
    if not chart or len(events) < 3:
        return {}
    roles = defaultdict(dict)
    for pos, ids in chart.items():
        for rank, pid in enumerate(ids, 1):
            roles[pid][pos] = rank
    active = set(roles) - set(out)
    baseline = {pid: pool[pid][1]["MIN"] for pid in active if pid in pool}
    available = {}
    for pid in out:
        if pid not in roles or not logs.get(pid):
            continue
        minutes = {g["event_id"]: g["MIN"] for g in logs[pid] if g["team"] == team_id
                   and g["event_id"] in events}
        if minutes:
            available[pid] = sum(minutes.values()) / len(events)
    if not available:
        return {}
    gains = defaultdict(float)
    for missing, minutes in available.items():
        # A player's first listed position in the rotation carries more weight.
        slots = roles[missing]
        total = sum(1 / rank for rank in slots.values())
        for pos, rank in slots.items():
            share = minutes / rank / total
            weights = {}
            for pid in active:
                if pos not in roles[pid]:
                    continue
                depth = roles[pid][pos]
                # Favor regular rotation players and the next available replacement.
                capacity = max(0, 48 - baseline.get(pid, 0))
                weights[pid] = capacity / (depth * (1 + abs(depth - rank - 1)))
            denom = sum(weights.values())
            if denom:
                for pid, weight in weights.items():
                    gains[pid] += share * weight / denom
    return {pid: dict(extra=min(gains[pid], 48 - minutes), base=minutes,
                      vacant=available, games=len(events))
            for pid, minutes in baseline.items() if 0 < minutes <= 48}


def combine(history, rotation, player, reports):
    label, text, split = history
    if not rotation or label in ("Out", "No OUT", "Unknown"):
        if split:
            split["method"] = "History"
            split["confidence"] = "Low" if len(split["compared_ids"]) < len(split["out_ids"]) else "Medium"
            text = f"History · {split['confidence']} confidence · {text}"
        return label, text, split
    base, extra = rotation["base"], rotation["extra"]
    weight = 0.
    confidence = "Low"
    method = "Rotation"
    if split:
        method = "Blended"
        n = min(split["with_games"], split["without_games"])
        # Five observations of prior weight; partial splits carry less evidence.
        coverage = len(split["compared_ids"]) / len(split["out_ids"])
        weight = n / (n + 5) * coverage
        if coverage == 1 and set(rotation["vacant"]) == set(split["out_ids"]):
            confidence = "Medium" if n >= 5 else "Low"
    # Compare changes in minutes on a common scale, never sum both effects.
    hist_delta = split["without_team"]["MIN"] - split["with_team"]["MIN"] if split else 0.
    estimate = min(48., max(0., base + weight * hist_delta + (1 - weight) * extra))
    change = (estimate / base - 1) * 100
    out = [r for r in reports.values() if r["status"] == "OUT" and r["player_id"] in rotation["vacant"]]
    names = ", ".join(r["name"] for r in out)
    detail = f"{method} · {confidence} confidence · {base:.1f} → {estimate:.1f} min. Rotation: {names}."
    if split:
        compared = ", ".join(reports[str(i)]["name"] for i in split["compared_ids"])
        detail += f" History: {compared} ({split['with_games']} with / {split['without_games']} without)."
    record = dict(split or {}, method=method, confidence=confidence, rotation=rotation,
                  history_weight=weight, historical_change=split["change"] if split else None,
                  change=change, estimated_minutes=estimate, position=player.position)
    return f"{change:+.1f}%", detail, record
