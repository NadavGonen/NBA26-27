"""Light basketball pattern drawn as a small, repeating SVG tile."""
from urllib.parse import quote
import streamlit as st


def apply_background():
    tile = """<svg xmlns="http://www.w3.org/2000/svg" width="720" height="600" viewBox="0 0 720 600">
<g fill="none" stroke="#64748b" stroke-width="1.5" opacity="0.15" stroke-linecap="round" stroke-linejoin="round">
<g transform="translate(58 58) rotate(-18)">
<circle r="22"/><path d="M-22 0h44M0-22v44M-16-15C5-8 5 8-16 15M16-15C-5-8-5 8 16 15"/>
</g>
<g transform="translate(245 87) rotate(10)">
<rect x="-29" y="-24" width="58" height="36" rx="3"/><path d="M-10 2v-13h20V2"/>
<ellipse cy="7" rx="17" ry="5"/><path d="M-16 9l5 23h22l5-23M-10 12l8 20M10 12L2 32M-13 21h26"/>
</g>
<g transform="translate(150 226) rotate(24)">
<circle r="18"/><path d="M-18 0h36M0-18v36M-13-12C4-6 4 6-13 12M13-12C-4-6-4 6 13 12"/>
</g>
<g transform="translate(290 219) rotate(-8)" fill="#64748b" stroke="none">
<circle cx="3" cy="-14" r="4.5"/>
<circle cx="22" cy="-42" r="6"/>
<path d="M0-9C3-12 7-11 9-8L13 2 8 11-2 10-5 1Z"/>
<path d="M6-9L12-22 18-36 22-35 18-20 11-4Z"/>
<path d="M0-8L-11-1-26-6-28-2-12 5 4-2Z"/>
<path d="M-1 8L-17 21-31 29-29 33-12 26 6 16 20 27 33 31 35 27 23 21 10 8Z"/>
</g>
<!-- Court -->
<g transform="translate(445 67) rotate(-12)">
<rect x="-34" y="-22" width="68" height="44" rx="2"/>
<path d="M0-22v44M-34-9h12v18h-12M34-9H22v18h12"/>
<circle r="8"/><path d="M-34-18a22 22 0 0 1 0 36M34-18a22 22 0 0 0 0 36"/>
</g>
<!-- Trophy -->
<g transform="translate(625 106) rotate(8)">
<path d="M-15-24h30v12C15 1 7 9 0 9S-15 1-15-12ZM-15-18h-10v8C-25 0-19 3-11 3M15-18h10v8C25 0 19 3 11 3M0 9v15M-12 29h24v-5h-24Z"/>
</g>
<!-- Jersey -->
<g transform="translate(458 252) rotate(10)">
<path d="M-10-25C-10-13 10-13 10-25L23-20 31-4 19 2 16-4v31h-32V-4l-3 6-12-6 8-16Z"/>
<path d="M-7 2h13L-3 19M-8 25H8"/>
</g>
<!-- Basketball shoe -->
<g transform="translate(625 294) rotate(-14)">
<path d="M-29-19h19L-7-5 9 4 27 9Q34 12 32 21h-63v-18ZM-30 15h62M-7-3l-7 7M0 1l-7 7M8 5l-7 7"/>
<path d="M-25-11h10v11h-10Z"/>
</g>
<!-- Scoreboard -->
<g transform="translate(87 432) rotate(7)">
<rect x="-33" y="-23" width="66" height="46" rx="4"/>
<path d="M-33-9h66M0-9v32M-21-16h12M9-16h12M-23 0h13v6h-13v8h13M10 0h13v14H10ZM-26 29h52"/>
</g>
<!-- Referee whistle -->
<g transform="translate(307 463) rotate(-20)">
<path d="M-4-15h34v13H10A19 19 0 1 1-4-15Z"/>
<circle cx="-7" cy="3" r="8"/><path d="M21-15v13M-23-6l-8-5"/>
<circle cx="-35" cy="-13" r="5"/>
</g>
<!-- Shooting hand and ball -->
<g transform="translate(539 476) rotate(12)">
<circle cx="11" cy="-30" r="14"/>
<path d="M-3-30h28M11-44v28M1-40C13-36 13-24 1-20M21-40C9-36 9-24 21-20"/>
<path d="M-20 31-14 5-18-6Q-20-12-16-13L-8-3-5-13Q-4-19 0-17L0-5 5-14Q9-17 10-13L6 2 13-3Q18-5 17 0L5 13 1 31M-21 24H2"/>
</g>
</g></svg>"""
    url = "data:image/svg+xml," + quote(tile, safe="")
    st.markdown(f"""
<style>
[data-testid="stAppViewContainer"] {{background-color:#f7f8fa;background-image:url("{url}");background-repeat:repeat;background-size:720px 600px;}}
[data-testid="stHeader"] {{background:transparent;}}
[data-testid="stVerticalBlockBorderWrapper"] > div,
[data-testid="stVerticalBlock"][data-border="true"] {{background-color:#f7f8fa;border-radius:14px;}}
[class*="st-key-trade_card_"], [class*="st-key-win_card_"] {{background:#f7f8fa !important;border-radius:14px;}}
[data-testid="stPlotlyChart"], [data-testid="stVegaLiteChart"] {{background:#f7f8fa;border-radius:14px;}}
.record-card,.record-card.gold,.daily-player,.matchup-breakdowns section {{background:#f7f8fa !important;}}
.matchup-breakdown th,.matchup-breakdown td {{background:#f7f8fa;}}
[data-testid="stMarkdownContainer"] table,
[data-testid="stMarkdownContainer"] table th,
[data-testid="stMarkdownContainer"] table td,
[data-testid="stTable"],
[data-testid="stDataFrame"] {{background-color:#f7f8fa;}}
[data-testid="stMarkdownContainer"] :is(h1,h2,h3,h4,h5,h6,p),
[data-testid="stWidgetLabel"] p {{
    background-color:#f7f8fa;
    box-shadow:0 0 0 6px #f7f8fa;
    border-radius:6px;
    box-decoration-break:clone;
    -webkit-box-decoration-break:clone;
}}
[data-testid="stMarkdownContainer"] :is(h1,h2,h3,h4,h5,h6) {{
    background-clip:content-box;
}}
button [data-testid="stMarkdownContainer"] p,
[role="tab"] [data-testid="stMarkdownContainer"] p,
[data-baseweb="tab"] p {{
    background:transparent !important;
    box-shadow:none !important;
    border-radius:0;
}}
</style>
""", unsafe_allow_html=True)
