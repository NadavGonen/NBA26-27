"""Player impact measured against the same fixed league baseline as roster power."""
from html import escape
import math
import pandas as pd
import streamlit as st
from projections import averages, COUNTS
from power import CATEGORIES, calculate_roster_power


def team_values(values):
    totals = {key: sum(v[key] for v in values) for key in COUNTS}
    result = {cat: totals[cat] / len(values) for cat in CATEGORIES if cat not in ("FG%", "FT%")}
    for cat, made, attempts in (("FG%", "FGM", "FGA"), ("FT%", "FTM", "FTA")):
        result[cat] = totals[made] / totals[attempts] if totals[attempts] else 0.0
    return result


def analyze_rosters(teams, year):
    power = calculate_roster_power(teams, year)
    if power.empty:
        return {}
    mean = {cat: power[f"{cat}_value"].mean() for cat in CATEGORIES}
    std = {cat: power[f"{cat}_value"].std(ddof=0) for cat in CATEGORIES}

    def zvalues(values):
        return {cat: ((values[cat] - mean[cat]) / std[cat] if std[cat] > 1e-10 else 0.0)
                * (-1 if cat == "TO" else 1) for cat in CATEGORIES}

    def score(z):
        return 50 * (1 + math.erf(sum(z.values()) / len(CATEGORIES) / math.sqrt(2)))

    results = {}
    for team in teams:
        name = team.team_name.strip()
        ranked = power[power.team_name == name]
        if ranked.empty:
            continue
        usable, excluded = [], []
        for player in team.roster:
            avg, source = averages(player, year)
            if getattr(player, "lineupSlot", "") in ("IR", "IL", "IL+"):
                excluded.append(f"{player.name} (IR)")
            elif "Missing" in source:
                excluded.append(f"{player.name} (missing averages)")
            else:
                usable.append((player, avg, source))
        if len(usable) < 2:
            results[name] = {"players": [], "excluded": excluded, "strong": []}
            continue
        baseline = team_values([avg for _, avg, _ in usable])
        baseline_z = zvalues(baseline)
        strong = [cat for cat in CATEGORIES if ranked.iloc[0][f"{cat}_rank"] <= 2]
        if not strong:
            strong = sorted(CATEGORIES, key=lambda cat: baseline_z[cat], reverse=True)[:3]
        players = []
        for player, _, source in usable:
            without = team_values([avg for p, avg, _ in usable if p.playerId != player.playerId])
            without_z = zvalues(without)
            impact = {cat: baseline_z[cat] - without_z[cat] for cat in CATEGORIES}
            helpful = sorted([cat for cat in CATEGORIES if impact[cat] > .001], key=lambda cat: impact[cat], reverse=True)
            harmful = sorted([cat for cat in CATEGORIES if impact[cat] < -.001], key=lambda cat: impact[cat])
            fit = sum(impact[cat] for cat in strong) / len(strong)
            overall = score(baseline_z) - score(without_z)
            details = [{"Category": cat, "With player": baseline[cat], "Without player": without[cat],
                        "Contribution (standardized)": impact[cat]} for cat in CATEGORIES]
            players.append({"Player": player.name, "Power impact": round(overall, 2),
                            "Overall contribution": "High" if overall >= 1 else ("Positive" if overall > .05 else ("Neutral" if overall >= -.05 else "Below roster average")),
                            "Helps": ", ".join(helpful[:3]) or "—", "Hurts": ", ".join(harmful[:3]) or "—",
                            "Strengths supported": ", ".join(cat for cat in helpful if cat in strong) or "—",
                            "Roster fit": "High" if fit > .02 else ("Low" if fit < -.02 else "Neutral"),
                            "fit_value": fit, "details": details, "source": source})
        results[name] = {"players": players, "excluded": excluded, "strong": strong}
    return results


def render_roster_analysis(data):
    if not data or not data.get("players"):
        st.info("Refresh data to analyze player contributions. At least two eligible players are required.")
        return
    st.divider()
    st.markdown('<h3 style="text-align:center;">Player impact &amp; roster fit</h3>', unsafe_allow_html=True)
    players = data["players"]
    anchor = max(players, key=lambda p: p["Power impact"])
    best_fit = max(players, key=lambda p: p["fit_value"])
    least_fit = min(players, key=lambda p: p["fit_value"])
    columns = st.columns(3)
    for col, title, player, detail, color in (
        (columns[0], "Most impactful", anchor, f"{anchor['Power impact']:+.2f} power points", "#28a745"),
        (columns[1], "Best fit for your strengths", best_fit, best_fit["Strengths supported"], "#3b82f6"),
        (columns[2], "Least aligned with your strengths", least_fit, "Hurts: " + least_fit["Hurts"], "#b68a44")):
        with col:
            st.markdown(f'<div style="border:1px solid #80808030;border-top:3px solid {color};border-radius:14px;'
                        f'padding:22px 14px;text-align:center;min-height:165px;margin:12px 0 20px;background:#f7f8fa;">'
                        f'<div style="font-size:12px;opacity:.65;">{escape(title)}</div>'
                        f'<div style="font-size:22px;font-weight:750;margin:12px 0;">{escape(player["Player"])}</div>'
                        f'<div style="font-size:13px;opacity:.75;">{escape(detail)}</div></div>', unsafe_allow_html=True)
    table = pd.DataFrame(players).sort_values("Power impact", ascending=False)
    columns = ["Player", "Overall contribution", "Power impact", "Helps", "Hurts", "Strengths supported", "Roster fit"]
    st.dataframe(table[columns].style.set_properties(**{"background-color": "#f7f8fa"}), hide_index=True, use_container_width=True,
                 column_config={"Power impact": st.column_config.NumberColumn(format="%+.2f")})
