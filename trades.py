"""One-for-one trade analysis with fixed league baselines and player-value checks."""
from html import escape
import math
import statistics
import pandas as pd
import streamlit as st
from projections import averages
from power import CATEGORIES
from roster_analysis import team_values
from records_view import short_name


def normal_score(value):
    return 50 * (1 + math.erf(value / math.sqrt(2)))


def build_trade_model(teams, year):
    model = {"teams": {}, "players": {}}
    for team in teams:
        ids = []
        for p in team.roster:
            if getattr(p, "lineupSlot", "") in ("IR", "IL", "IL+"):
                continue
            avg, source = averages(p, year)
            if "Missing" in source:
                continue
            model["players"][p.playerId] = {"name": p.name, "avg": avg, "position": p.position,
                                            "injury": p.injuryStatus, "source": source}
            ids.append(p.playerId)
        if ids:
            model["teams"][team.team_id] = {"name": team.team_name.strip(), "ids": ids}
    if len(model["teams"]) < 2:
        return model
    raw = {tid: team_values([model["players"][pid]["avg"] for pid in t["ids"]])
           for tid, t in model["teams"].items()}
    model["mean"] = {c: statistics.mean(v[c] for v in raw.values()) for c in CATEGORIES}
    model["std"] = {c: statistics.pstdev(v[c] for v in raw.values()) for c in CATEGORIES}
    for tid, values in raw.items():
        z = category_z(model, values)
        # Fixed top-three identity for both before and after; no moving target.
        model["teams"][tid]["strengths"] = sorted(CATEGORIES, key=lambda c: z[c], reverse=True)[:3]
    # Independent per-player production: shooting impact includes attempt volume.
    players = model["players"]
    totals = {key: sum(p["avg"][key] for p in players.values()) for key in ("FGM", "FGA", "FTM", "FTA")}
    fg = totals["FGM"] / totals["FGA"] if totals["FGA"] else 0
    ft = totals["FTM"] / totals["FTA"] if totals["FTA"] else 0
    production = {}
    for pid, player in players.items():
        avg = player["avg"]
        production[pid] = {c: avg[c] for c in CATEGORIES if c not in ("FG%", "FT%")}
        production[pid].update({"FG%": avg["FGM"] - fg * avg["FGA"], "FT%": avg["FTM"] - ft * avg["FTA"]})
    pmean = {c: statistics.mean(v[c] for v in production.values()) for c in CATEGORIES}
    pstd = {c: statistics.pstdev(v[c] for v in production.values()) for c in CATEGORIES}
    for pid, stats in production.items():
        value = sum(((stats[c] - pmean[c]) / pstd[c] if pstd[c] > 1e-10 else 0) * (-1 if c == "TO" else 1)
                    for c in CATEGORIES) / 9
        players[pid]["value"] = value
        players[pid]["value_score"] = normal_score(value)
    return model


def category_z(model, values):
    return {c: ((values[c] - model["mean"][c]) / model["std"][c] if model["std"][c] > 1e-10 else 0)
            * (-1 if c == "TO" else 1) for c in CATEGORIES}


def evaluate_side(model, tid, outgoing, incoming):
    team, players = model["teams"][tid], model["players"]
    ids = team["ids"]
    before = team_values([players[pid]["avg"] for pid in ids])
    after = team_values([players[pid]["avg"] for pid in ids if pid != outgoing] + [players[incoming]["avg"]])
    bz, az = category_z(model, before), category_z(model, after)
    power_before, power_after = normal_score(sum(bz.values()) / 9), normal_score(sum(az.values()) / 9)
    strengths = team["strengths"]
    fit_before = normal_score(sum(bz[c] for c in strengths) / len(strengths))
    fit_after = normal_score(sum(az[c] for c in strengths) / len(strengths))
    changes = {c: az[c] - bz[c] for c in CATEGORIES}
    gain = (power_after - power_before + fit_after - fit_before) / 2
    return {"before": power_before, "after": power_after, "power_gain": power_after - power_before,
            "fit_before": fit_before, "fit_after": fit_after, "fit_gain": fit_after - fit_before,
            "gain": gain, "helps": sorted([c for c in CATEGORIES if changes[c] > .001], key=lambda c: -changes[c]),
            "hurts": sorted([c for c in CATEGORIES if changes[c] < -.001], key=lambda c: changes[c]),
            "details": [{"Category": c, "Before": before[c], "After": after[c], "Change": after[c] - before[c]} for c in CATEGORIES]}


def evaluate_trade(model, yours, theirs, send, receive):
    if yours == theirs or send not in model["teams"][yours]["ids"] or receive not in model["teams"][theirs]["ids"]:
        raise ValueError("Select different teams and players belonging to those teams.")
    a, b = evaluate_side(model, yours, send, receive), evaluate_side(model, theirs, receive, send)
    p, q = model["players"][send], model["players"][receive]
    gap = abs(p["value"] - q["value"])
    fair = gap <= .35
    # Both parties must gain; avoid trading away broad quality for narrow fit.
    good = fair and min(a["gain"], b["gain"]) >= .5 and min(a["power_gain"], b["power_gain"]) >= -1
    return {"yours": yours, "theirs": theirs, "send": send, "receive": receive, "a": a, "b": b,
            "fair": fair, "value_gap": gap, "good": good,
            "priority": min(a["gain"], b["gain"]) + .1 * (a["gain"] + b["gain"])}


def recommend_trades(model, yours, opponent=None, outgoing=None):
    proposals = []
    unavailable = {"OUT", "INJURED_RESERVE", "SUSPENDED", "SUSPENSION", "DOUBTFUL"}
    for theirs, team in model["teams"].items():
        if theirs == yours or (opponent is not None and opponent != theirs):
            continue
        for send in model["teams"][yours]["ids"]:
            if outgoing is not None and send != outgoing:
                continue
            if str(model["players"][send].get("injury", "")).upper() in unavailable:
                continue
            for receive in team["ids"]:
                if str(model["players"][receive].get("injury", "")).upper() in unavailable:
                    continue
                proposal = evaluate_trade(model, yours, theirs, send, receive)
                if outgoing is not None and (not proposal["fair"] or proposal["a"]["gain"] <= 0):
                    continue
                proposals.append(proposal)
    proposals.sort(key=lambda p: (p["good"], p["fair"], p["priority"]), reverse=True)
    # Keep alternatives distinct instead of repeating the same player swap idea.
    selected, seen_send, seen_receive = [], set(), set()
    for proposal in proposals:
        if proposal["send"] in seen_send or proposal["receive"] in seen_receive:
            continue
        selected.append(proposal)
        seen_send.add(proposal["send"])
        seen_receive.add(proposal["receive"])
        if len(selected) == 6:
            break
    if len(selected) < 6:
        selected_pairs = {(p["send"], p["receive"]) for p in selected}
        for proposal in proposals:
            if (proposal["send"], proposal["receive"]) in selected_pairs:
                continue
            selected.append(proposal)
            selected_pairs.add((proposal["send"], proposal["receive"]))
            if len(selected) == 6:
                break
    selected.sort(key=lambda p: (p["good"], p["fair"], p["priority"]), reverse=True)
    return selected


def render_proposal(model, proposal, manual=False, key_prefix="recommended"):
    players, teams = model["players"], model["teams"]
    send, receive = players[proposal["send"]], players[proposal["receive"]]
    with st.container(border=True, key=f"trade_card_{key_prefix}_{manual}_{proposal['yours']}_{proposal['theirs']}_{proposal['send']}_{proposal['receive']}"):
        if not manual and not proposal["good"] and not proposal["fair"]:
            st.caption("Alternative · Unequal player values; review carefully")
        st.markdown(
            '<div style="display:flex;justify-content:center;align-items:center;gap:8px;margin:4px 0 12px;flex-wrap:nowrap;">'
            f'<div style="display:flex;align-items:center;gap:8px;min-width:0;flex:0 1 auto;">'
            f'<img src="https://a.espncdn.com/i/headshots/nba/players/full/{proposal["send"]}.png" '
            f'alt="{escape(send["name"], quote=True)}" style="width:clamp(36px,4vw,64px);height:58px;object-fit:contain;flex-shrink:0;" loading="lazy">'
            f'<span style="font-size:16px;font-weight:700;overflow-wrap:anywhere;line-height:1.3;">{escape(send["name"])}</span></div>'
            '<span style="font-size:26px;opacity:.6;flex-shrink:0;">⇄</span>'
            f'<div style="display:flex;flex-direction:row-reverse;align-items:center;gap:8px;min-width:0;flex:0 1 auto;">'
            f'<img src="https://a.espncdn.com/i/headshots/nba/players/full/{proposal["receive"]}.png" '
            f'alt="{escape(receive["name"], quote=True)}" style="width:clamp(36px,4vw,64px);height:58px;object-fit:contain;flex-shrink:0;" loading="lazy">'
            f'<span style="font-size:16px;font-weight:700;overflow-wrap:anywhere;line-height:1.3;">{escape(receive["name"])}</span></div></div>',
            unsafe_allow_html=True)
        left, right = st.columns(2)
        for col, tid, result, incoming in ((left, proposal["yours"], proposal["a"], receive),
                                           (right, proposal["theirs"], proposal["b"], send)):
            with col:
                color = st.session_state.get("TEAM_COLORS", {}).get(teams[tid]["name"], "inherit")
                team_words = teams[tid]["name"].split()
                split_at = min(range(1, len(team_words)),
                               key=lambda i: abs(len(" ".join(team_words[:i])) - len(" ".join(team_words[i:])))) if len(team_words) > 1 else 1
                team_heading = escape(" ".join(team_words[:split_at])) + "<br>" + escape(" ".join(team_words[split_at:]))
                st.markdown(
                    f'<div style="text-align:center;">'
                    f'<h4 style="color:{color};font-size:18px;margin:4px 0;line-height:1.3;min-height:46px;">{team_heading}</h4>'
                    f'<div style="font-size:12px;margin:6px 0 2px;">Trade impact</div>'
                    f'<div style="font-size:28px;margin-bottom:12px;">{result["gain"]:+.2f}</div>'
                    f'<p style="font-size:12px;margin:6px 0;"><span style="color:#28a745;">Helps:</span> {escape(", ".join(result["helps"]) or "—")}</p>'
                    f'<p style="font-size:12px;margin:6px 0;"><span style="color:#dc3545;">Hurts:</span> {escape(", ".join(result["hurts"]) or "—")}</p></div>',
                    unsafe_allow_html=True)
        if manual:
            if proposal["good"]:
                st.success("Passes the mutual-benefit and player-value checks.")
            elif not proposal["fair"]:
                st.warning("Player production values differ substantially. This trade does not pass the fairness check.")
            else:
                st.info("This trade does not provide enough benefit to both teams to be recommended.")
        st.markdown(
            f'<p style="text-align:center;font-size:11px;opacity:.6;margin:8px 0;">Player production value: '
            f'{escape(send["name"])} {send["value_score"]:.1f} · {escape(receive["name"])} {receive["value_score"]:.1f}</p>',
            unsafe_allow_html=True)
        for player in (send, receive):
            if player["injury"] not in ("ACTIVE", "NORMAL", "DAY_TO_DAY", "DTD", None):
                st.caption(f"{player['name']}: {player['injury']}")
        with st.expander("Compare players"):
            rows = []
            for player in (send, receive):
                avg = player["avg"]
                values = {cat: avg[cat] for cat in CATEGORIES if cat not in ("FG%", "FT%")}
                values["FG%"] = avg["FGM"] / avg["FGA"] if avg["FGA"] else 0.0
                values["FT%"] = avg["FTM"] / avg["FTA"] if avg["FTA"] else 0.0
                rows.append({"Player": player["name"], **values})
            frame = pd.DataFrame(rows)
            def comparison_styles(data):
                styles = pd.DataFrame("", index=data.index, columns=data.columns)
                for cat in CATEGORIES:
                    if data[cat].nunique() <= 1:
                        continue
                    best = data[cat].min() if cat == "TO" else data[cat].max()
                    styles.loc[data[cat] == best, cat] = "background-color:#d9f2df;color:#14532d;font-weight:700;"
                return styles
            styled = (frame.style.apply(comparison_styles, axis=None).hide(axis="index")
                      .format({cat: "{:.3f}" if cat in ("FG%", "FT%") else "{:.2f}" for cat in CATEGORIES}, escape="html")
                      .set_table_attributes('style="width:100%;border-collapse:collapse;"')
                      .set_table_styles([{"selector": "th, td", "props": [
                          ("text-align", "center"), ("padding", "7px 8px"),
                          ("font-size", "12px"), ("border", "1px solid #cbd5e1")]}]))
            st.markdown('<div style="overflow-x:auto;">' + styled.to_html() + '</div>', unsafe_allow_html=True)


def render_trades(model):
    st.markdown('<h2 style="text-align:center;">Trade Lab</h2>', unsafe_allow_html=True)
    st.markdown("""
<style>
[data-testid="stExpander"] summary p {text-align:center;width:100%;}
[data-testid="stExpander"] summary [data-testid="stMarkdownContainer"] {flex:1;}
</style>
""", unsafe_allow_html=True)
    if not model or "mean" not in model:
        st.info("Load / Refresh Data to analyze trades.")
        return
    teams = model["teams"]
    st.markdown("""
<style>
.st-key-trade_selectors {width:620px;max-width:100%;margin-inline:auto;margin-bottom:16px;}
.st-key-trade_selectors label {justify-content:center;width:100%;}
.st-key-trade_selectors [data-baseweb="select"] > div > div:first-child {justify-content:center;text-align:center;}
.st-key-trade_selectors [data-baseweb="value-container"] {justify-content:center;text-align:center;}
.st-key-trade_selectors [data-baseweb="value-container"] > div {text-align:center;}
</style>
""", unsafe_allow_html=True)
    with st.container(key="trade_selectors"):
        left, right = st.columns(2, gap="small")
    with left:
        yours = st.selectbox("Your team", list(teams), format_func=lambda tid: teams[tid]["name"], key="trade_yours")
    others = [tid for tid in teams if tid != yours]
    with right:
        opponent = st.selectbox("Trade partner", [None] + others,
                                format_func=lambda tid: "Entire league" if tid is None else teams[tid]["name"], key="trade_partner")
    recommended, manual = st.tabs(["Recommended trades", "Check a trade"])
    with recommended:
        proposals = recommend_trades(model, yours, opponent)
        if not proposals:
            st.info("No sufficiently balanced, mutually beneficial trades found. No filler suggestions.")
        for offset in range(0, len(proposals), 3):
            columns = st.columns(3, gap="medium")
            for column, proposal in zip(columns, proposals[offset:offset + 3]):
                with column:
                    render_proposal(model, proposal)
    with manual:
        st.markdown("""<style>
.st-key-trade_manual_layout {max-width:1500px;margin-inline:auto;}
.st-key-trade_manual_layout [class*="st-key-trade_card_"] {
    min-height:480px;display:flex;flex-direction:column;
}
.st-key-trade_manual_layout [class*="st-key-trade_card_"] > [data-testid="stElementContainer"]:has([data-testid="stExpander"]),
.st-key-trade_manual_layout [class*="st-key-trade_card_"] > [data-testid="stExpander"] {
    margin-top:auto;
}
</style>""", unsafe_allow_html=True)
        with st.container(key="trade_manual_layout"):
            check_column, offer_column = st.columns(2, gap="large")
            with check_column:
                st.markdown("#### Check a trade")
                partner_column, c1, c2 = st.columns([1, 2, 2], gap="small")
                with partner_column:
                    theirs = st.selectbox("Other team", others, format_func=lambda tid: short_name(teams[tid]["name"]), key="trade_manual_partner")
                with c1:
                    send = st.selectbox("You send", teams[yours]["ids"], format_func=lambda pid: model["players"][pid]["name"], key="trade_send")
                with c2:
                    receive = st.selectbox("You receive", teams[theirs]["ids"], format_func=lambda pid: model["players"][pid]["name"], key="trade_receive")
                render_proposal(model, evaluate_trade(model, yours, theirs, send, receive), manual=True, key_prefix="manual")

            with offer_column:
                st.markdown("#### Find offers for your player")
                offered = st.selectbox("Player you offer", teams[yours]["ids"],
                                       format_func=lambda pid: model["players"][pid]["name"], key="trade_offered_player")
                alternatives = recommend_trades(model, yours, opponent, outgoing=offered)
                if not alternatives:
                    st.info("No fair-value swaps improving your team were found for this player.")
                for proposal in alternatives[:3]:
                    if not proposal["good"]:
                        st.caption("Fair-value alternative · Does not meet the mutual-benefit threshold.")
                    render_proposal(model, proposal, key_prefix="offered_player")
