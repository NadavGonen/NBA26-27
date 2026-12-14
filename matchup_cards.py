"""Week navigation and selectable scores for the Matchup tab."""
import streamlit as st
from records_view import short_name


def choose_game(key, pair):
    st.session_state[key] = pair


def week_picker(current):
    st.html("""
<style>
.st-key-matchup_controls {width:155px;max-width:100%;margin-inline:auto;}
.st-key-matchup_controls [data-baseweb="select"] > div {border-radius:12px;background:#f7f8fa;}
.st-key-matchup_controls [data-baseweb="select"] [data-baseweb="value-container"] {justify-content:center;font-weight:700;}
.st-key-matchup_cards {max-width:1150px;margin:0 auto 12px;}
.st-key-matchup_cards [data-testid="stHorizontalBlock"] {
    display:grid;grid-template-columns:repeat(var(--game-count),minmax(0,1fr));gap:10px;}
.st-key-matchup_cards [data-testid="stColumn"] {width:100%!important;min-width:0!important;}
.st-key-matchup_cards button {
    background:#f7f8fa;color:#26364b;border:1px solid #80808045;border-radius:12px;
    padding:8px 4px;min-height:92px;width:100%;transition:background .15s,border-color .15s;}
.st-key-matchup_cards button:hover {border-color:#657d9b;background:#eef3fa;}
.st-key-matchup_cards button p {font-size:15px;font-weight:700;line-height:1.2;text-align:center;margin:0;}
.st-key-matchup_cards button p::first-line {font-size:18px;}
.st-key-matchup_cards button em {font-style:normal;font-weight:400;}
.st-key-matchup_cards button strong {font-size:23px;font-weight:700;}
.st-key-matchup_cards button strong:nth-of-type(odd) {margin-right:5px;}
.st-key-matchup_cards button strong:nth-of-type(even) {margin-left:5px;}
.st-key-matchup_cards button strong:nth-of-type(odd) {color:var(--home-color);}
.st-key-matchup_cards button strong:nth-of-type(even) {color:var(--away-color);}
.st-key-matchup_cards button strong:is(:nth-of-type(3),:nth-of-type(4)) {font-size:29px;line-height:1.2;}
.st-key-matchup_cards button strong:nth-of-type(n+5) {font-size:18px;line-height:1.1;}
.st-key-matchup_cards button[kind="primary"] {
    border:2px solid transparent;padding:7px 3px;color:#26364b;box-shadow:none;
    background:linear-gradient(#f7f8fa,#f7f8fa) padding-box,
               linear-gradient(to right,var(--home-color) 50%,var(--away-color) 50%) border-box;}
.st-key-matchup_cards button[kind="primary"] p {color:inherit;}
@media(max-width:850px) {
    .st-key-matchup_cards [data-testid="stHorizontalBlock"] {grid-template-columns:repeat(2,minmax(0,1fr));}
    .st-key-matchup_cards button p::first-line {font-size:16px;}
    .st-key-matchup_cards button strong {font-size:18px;}
}
</style>""")
    with st.container(key="matchup_controls"):
        return st.selectbox("Select week", list(range(current, 0, -1)),
                            format_func=lambda w: f"Week {w}", key="matchup_week",
                            label_visibility="collapsed")


def matchup_cards(games, week, current, results):
    preferred = st.session_state.get("user_team_id")
    key = f"matchup_choice_{week}_{preferred}"
    default = next((pair for pair in games if preferred in pair), next(iter(games)))
    selected = st.session_state.get(key)
    if selected not in games:
        selected = default
    st.html(f"<style>.st-key-matchup_cards{{--game-count:{len(games)};}}</style>")
    colors = st.session_state.get("TEAM_COLORS", {})
    styles = []
    with st.container(key="matchup_cards"):
        for column, (pair, box) in zip(st.columns(len(games)), games.items()):
            home, away = box.home_team.team_name.strip(), box.away_team.team_name.strip()
            card_key = f"game_card_{week}_{pair[0]}_{pair[1]}"
            styles.append(f".st-key-{card_key}{{--home-color:{colors.get(home, '#1f77b4')};"
                          f"--away-color:{colors.get(away, '#e377c2')};}}")
            title = f"**{short_name(home)}** vs **{short_name(away)}**"
            score = f"**{box.home_wins}** – **{box.away_wins}**"
            if week == current:
                projected = results.get((week, *pair), {}).get("score")
                forecast = f"**{projected[0]}** – **{projected[1]}**" if projected else "—"
                detail = f"*Projected*  \n({forecast})"
            else:
                detail = "Final"
            column.button("  \n".join((title, score, detail)), width="stretch",
                          key=card_key,
                          type="primary" if selected == pair else "secondary",
                          on_click=choose_game, args=(key, pair))
    st.html("<style>" + "".join(styles) + "</style>")
    return selected
