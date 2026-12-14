"""차트 풀뷰 — 전체화면 풀사이즈 차트 (종목분석과 동일 컨트롤·컴포넌트 공용).

봉·기간·차트 종류·지표·비교는 `ticker._price_chart`와 공유한다.
풀뷰에서는 종목을 바로 전환할 수 있고 차트가 창의 남은 높이를 채운다.
"""
from __future__ import annotations

import os
import sys
from html import escape

import streamlit as st

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import ticker_names
from dashboard import cached, chart_workspace_ui, data, theme, ui_actions
from dashboard.pages import ticker as ticker_pg


def _active_ticker() -> str:
    raw = st.session_state.get("ticker", "MSFT")
    norm = ticker_names.normalize_input(str(raw or "")) or str(raw or "MSFT")
    if norm != raw:
        st.session_state["ticker"] = norm
    return norm


def _fmt_header_price(ticker: str, price: float | None) -> str:
    if price is None:
        return "—"
    if ticker_names.is_macro(ticker):
        unit = ticker_names.macro_unit(ticker)
        if unit in {"₩", "$"}:
            return f"{unit}{price:,.2f}"
        if unit == "%":
            return f"{price:,.2f}%"
        return f"{price:,.2f}{(' ' + unit) if unit else ''}"
    if str(ticker).upper().endswith((".KS", ".KQ")):
        return f"₩{price:,.0f}"
    return f"${price:,.2f}"


def _is_flat(delta: float | None, prev: float | None) -> bool:
    """반올림해 0.00% 인 등락 — '-$0.00 (-0.00%)' 처럼 방향을 지어내지 않는다."""
    return delta is not None and bool(prev) and round(delta / prev * 100, 2) == 0 and round(delta, 2) == 0


def _fmt_header_delta(ticker: str, delta: float | None, prev: float | None) -> str:
    if delta is None or not prev:
        return "—"
    if _is_flat(delta, prev):
        return "보합 0.00%"
    pct = f"{delta / prev * 100:+.2f}%"
    sign = "+" if delta >= 0 else "-"
    mag = abs(delta)
    if ticker_names.is_macro(ticker):
        unit = ticker_names.macro_unit(ticker)
        if unit == "₩":
            return f"{sign}₩{mag:,.0f} ({pct})"
        if unit == "$":
            return f"{sign}${mag:,.2f} ({pct})"
        if unit == "%":
            return f"{delta:+,.2f} ({pct})"
        return f"{delta:+,.2f}{(' ' + unit) if unit else ''} ({pct})"
    if str(ticker).upper().endswith((".KS", ".KQ")):
        return f"{sign}₩{mag:,.0f} ({pct})"
    return f"{sign}${mag:,.2f} ({pct})"


def _switch_symbol() -> None:
    query = st.session_state["_chart_search"].strip()
    if not query:
        return
    symbol = ticker_names.normalize_input(query)
    if not symbol:
        st.toast("종목명이나 종목 코드를 확인해 주세요.")
        return
    if symbol != st.session_state.get("ticker"):
        st.session_state["ticker"] = symbol
        st.session_state["_chart_replay_playing"] = False
    st.session_state["_chart_search"] = ""


def render():
    # 진짜 전체화면 — 사이드바·하단 마퀴·상단 헤더 숨김 + 여백 최소화. 머리줄은 한 줄
    # (복귀·종목/가격·워크스페이스·자동 갱신)로 묶고, 차트 iframe 이 창 남은 높이를 채운다
    # (frame_fit). 사이드바를 숨기므로 복귀 버튼은 가격 데이터 유무와 관계없이 항상 둔다.
    st.markdown("""<style>
      [data-testid="stSidebar"], [data-testid="stSidebarCollapsedControl"],
      [data-testid="stHeader"] { display: none !important; }
      [data-testid="stMain"] { scrollbar-width:none; scrollbar-gutter:auto; }
      [data-testid="stMain"]::-webkit-scrollbar { display:none; }
      .stMainBlockContainer { padding: 0.25rem 0.5rem 0 !important; max-width: 100% !important; }
      .stMainBlockContainer [data-testid="stVerticalBlock"] { gap: 0.5rem; }
      .tn-tape { display: none !important; }
      .st-key-price_header [data-testid=stHorizontalBlock] {
        display:grid; grid-template-columns:max-content minmax(0,1fr) minmax(145px,15%) max-content;
        align-items:center; gap:12px;
      }
      .st-key-price_header [data-testid=stColumn] {width:100%!important; min-width:0!important}
      .st-key-price_header div:has(> .tn-chart-quote) {margin-bottom:0!important}
      .tn-chart-quote {display:flex; align-items:baseline; gap:6px 12px; flex-wrap:wrap;
        font-variant-numeric:tabular-nums; line-height:1.3}
      .tn-chart-quote b {font-size:1.06rem}
      .tn-chart-quote strong {font-size:1.18rem}
      .tn-chart-quote small {font-size:.78rem; opacity:.7}
      @media(max-width:850px) and (min-height:501px), (max-width:620px) {
        .st-key-price_header [data-testid=stHorizontalBlock] {grid-template-columns:auto 1fr auto; gap:6px}
        .st-key-price_header [data-testid=stColumn]:nth-child(2) {grid-row:2; grid-column:1/-1}
        .tn-chart-quote {gap:4px 8px}
        .tn-chart-quote b, .tn-chart-quote strong {font-size:.97rem}
      }
      @media(min-width:560px) and (max-height:500px) {
        .stMainBlockContainer [data-testid=stVerticalBlock] {gap:4px}
        .st-key-price_header [data-testid=stHorizontalBlock] {grid-template-columns:auto 1fr 122px auto; gap:6px}
        .st-key-price_header [data-testid=stColumn]:nth-child(2) {grid-area:auto}
        .tn-chart-quote {flex-wrap:nowrap; gap:6px; font-size:.8rem}
        .tn-chart-quote b {overflow:hidden; text-overflow:ellipsis; white-space:nowrap; font-size:.9rem}
        .tn-chart-quote strong {font-size:1rem}
        .tn-chart-quote span, .tn-chart-quote small {white-space:nowrap}
        .stMainBlockContainer .st-key-price_controls [data-testid=stHorizontalBlock]:has(> [data-testid=stColumn]) {
          grid-template-columns:max-content minmax(96px,1fr) 82px 70px max-content 88px;
          gap:5px; overflow-x:auto; scrollbar-width:none;
        }
        .stMainBlockContainer .st-key-price_controls [data-testid=stColumn]:nth-child(n) {grid-area:auto}
        .stMainBlockContainer .st-key-price_controls [data-testid=stButtonGroup] button {padding-inline:4px}
      }
    </style>""", unsafe_allow_html=True)
    t = _active_ticker()
    with st.container(key="price_header"):
        cback, ctitle, csearch, cview = st.columns(4, vertical_alignment="center")
    if cback.button("종목 분석", icon=":material/arrow_back:", key="_chart_page_back"):
        ui_actions.open_ticker(t)
    csearch.text_input("종목 전환", placeholder="종목명 또는 코드", key="_chart_search",
                       disabled=st.session_state.get("_chart_workspace_mode", False),
                       label_visibility="collapsed", on_change=_switch_symbol, icon=":material/search:")
    with cview.popover("보기", icon=":material/tune:"):
        workspace_mode = st.toggle("워크스페이스", key="_chart_workspace_mode",
                                   help="저장한 멀티차트 작업공간으로 보기")
        live = st.toggle("자동 갱신", key="_chart_live", disabled=workspace_mode,
                         help="8초마다 마지막 봉과 현재가를 갱신합니다. 차트 위치와 그림은 유지됩니다.")
    if workspace_mode:
        chart_workspace_ui.render_chart_workspace(st.session_state.get("_cw_workspace"))
        return

    hist = cached.ohlc(t, period="max")
    if hist is None or getattr(hist, "empty", True):
        st.info("가격 데이터가 없습니다. 시세 출처가 비어 있거나 종목 코드를 확인하세요.")
        return
    cl = hist["Close"].dropna()
    yf_price = float(cl.iloc[-1]) if len(cl) else None
    prev = float(cl.iloc[-2]) if len(cl) > 1 else yf_price
    rq = cached.realtime_quote(t)
    price = (rq.get("price") if rq else None) or yf_price
    chg = (price - prev) if (price is not None and prev) else None
    col = theme.MUTED if _is_flat(chg, prev) else (theme.UP if (chg or 0) >= 0 else theme.DOWN)
    ctitle.markdown(
        f'<div class="tn-chart-quote"><b>{escape(ticker_names.label(t))}</b>'
        f'<strong>{_fmt_header_price(t, price)}</strong>'
        f'<span style="color:{col};font-size:0.88rem">'
        f'{_fmt_header_delta(t, chg, prev)}</span>'
        f'<small>{"실시간" if rq and rq.get("price") else "지연 종가"}'
        f'{" · 자동 갱신" if live else ""}</small></div>',
        unsafe_allow_html=True)
    pos = data.holding_position(t)
    _chart = (ticker_pg._price_chart_replay if st.session_state.get("_chart_replay_playing")
              else (ticker_pg._price_chart_live if live else ticker_pg._price_chart_frag))
    _chart(t, hist, pos.get("avg_price_usd") if pos else None,
           data.trade_events(t), fullscreen=True)


if __name__ == "__main__":   # 재기동 직후 딥링크가 MPA v1 로 이 파일을 직접 실행할 때
    from dashboard.pages import leave_mpa_v1
    leave_mpa_v1()
