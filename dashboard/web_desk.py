"""Owner-only terminal views. Project the existing providers, not raw account or broker payloads."""

from __future__ import annotations

import math
from numbers import Real

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from dashboard.web_chart import _symbol


def _cell(value):
    if isinstance(value, Real):
        return float(value) if math.isfinite(value) else None
    return str(value) if value is not None else None


def _table(title, records, columns, symbol_key="ticker"):
    return {
        "title": title,
        "columns": list(columns.values()),
        "rows": [
            {"symbol": item.get(symbol_key), "cells": [_cell(item.get(key)) for key in columns]} for item in records
        ],
    }


def market_view():
    from dashboard import views

    return {
        "tables": [
            _table(
                "주요 지수와 환율",
                views.market_tape(),
                {"label": "지수", "value": "현재값", "chg": "등락", "pct": "등락률 %"},
            ),
            _table("경제 일정", views.econ_events(), {"date_str": "일시", "title": "발표", "importance": "중요도"}),
        ],
        "stats": {},
        "note": "",
    }


def kr_etf_view(symbol):
    from dashboard import views

    if not symbol or not symbol.endswith((".KS", ".KQ")):
        symbol = "069500.KS"
    fund = views.etf_overview(symbol)
    if not (fund.get("is_etf") and fund.get("market_type") == "kr"):
        return {"tables": [], "stats": {}, "note": "국내 ETF 데이터를 찾지 못했습니다. 다른 종목을 선택해 주세요."}
    return {
        "stats": {
            k: _cell(v)
            for k, v in {
                "가격 ₩": fund.get("price"),
                "순자산가치 ₩": fund.get("nav"),
                "괴리율 %": fund.get("premium_pct"),
            }.items()
        },
        "note": " · ".join(
            str(x) for x in (fund.get("name"), symbol, fund.get("family"), fund.get("benchmark")) if x
        ),
        "tables": [
            _table("주요 편입 종목", fund.get("top_holdings") or [], {"name": "종목", "pct": "비중 %"}, "symbol")
        ],
    }


def ticker_market_view(symbol):
    import ticker_names
    from dashboard.web_chart import _series

    series = _series(symbol, "1d")
    stats = {}
    if series:
        values = series[2][-252:]
        stats = {
            "최근 252봉 최고": _cell(values[:, 1].max()),
            "최근 252봉 최저": _cell(values[:, 2].min()),
            "종가": _cell(values[-1, 3]),
        }
    return {"tables": [], "stats": stats, "note": ticker_names.label(symbol, allow_net=False)}


def research_view():
    from dashboard import views

    result = views.screener_last() or {}
    return {
        "stats": {},
        "note": "나스닥 100 · 정보용 순위 · " + (result.get("asof") or "저장된 분석이 없습니다."),
        "tables": [
            _table(
                "종목 스크리너",
                result.get("rows") or [],
                {
                    "rank": "순위",
                    "name": "종목",
                    "score": "점수",
                    "price": "가격",
                    "rsi_14": "RSI",
                    "tech_rating": "기술등급",
                    "reason": "판단 근거",
                },
            )
        ],
    }


def desk(request: Request):
    from dashboard import data, views

    screen = request.path_params["screen"]
    symbol = _symbol(request.query_params)
    if screen in ("market", "kr-etf", "research"):
        view = (
            kr_etf_view(symbol) if screen == "kr-etf" else market_view() if screen == "market" else research_view()
        )
        return JSONResponse({**view, "canEdit": screen in request.state.write_screens})
    tables, stats = [], {}
    note = ""
    if screen in ("home", "portfolio"):
        holdings = data.load_holdings()
        kr = data.load_kr_holdings()
        if holdings or kr:
            us = data.with_live_holdings(data.portfolio_summary(), holdings)
            stats = {
                "해외 자산 $": us.get("total_usd"),
                "해외 예수금 $": us.get("cash_usd"),
                "해외 평가손익 $": us.get("pnl_usd"),
                "해외 수익률 %": us.get("return_pct"),
                "국내 자산 ₩": kr.get("total_with_cash"),
                "국내 예수금 ₩": kr.get("cash"),
            }
        for row in holdings:
            row["pnl"] = row["value"] - row["cost"]
            row["avg"] = row["cost"] / row["shares"] if row["shares"] else None
        columns = {
            "name": "종목",
            "shares": "수량",
            "avg": "평단",
            "value": "평가액",
            "pnl": "평가손익",
            "ret": "수익률 %",
        }
        tables.append(_table("해외 보유 · USD", holdings, {**columns, "weight": "비중 %"}))
        tables.append(_table("국내 보유 · KRW", kr.get("rows", []), columns))
        if screen == "portfolio":
            stats["달러 환율 ₩"] = views.fx_now()
            note = "원화·달러 자산은 각각의 통화로 표시합니다."
        else:
            tables.insert(
                0,
                _table(
                    "시장 동향",
                    views.market_tape(allow_live=False),
                    {"label": "지수", "value": "현재값", "chg": "등락", "pct": "등락률 %"},
                ),
            )
    elif screen == "watchlist":
        items = data.load_watchlist()
        prices = views.watchlist_quotes([item["ticker"] for item in items]) if items else {}
        folders = {}
        for item in items:
            folders.setdefault(item["folder"], []).append({**item, **prices.get(item["ticker"], {})})
        for name, rows in folders.items():
            tables.append(
                _table(
                    name,
                    rows,
                    {
                        "name": "종목",
                        "price": "현재가",
                        "currency": "통화",
                        "chg_pct": "등락률 %",
                        "note": "메모",
                        "added_at": "추가일",
                    },
                )
            )
        if not items:
            note = "등록한 관심종목이 없습니다."
    elif screen == "ticker" and symbol:
        item = data.holding_position(symbol) or {}
        view = ticker_market_view(symbol)
        note, stats = view["note"], view["stats"]
        if item:
            stats.update({"보유 수량": item.get("shares"), "평가액": item.get("value"), "수익률 %": item.get("ret")})
        tables.append(
            _table(
                "거래 내역",
                data.trade_events(symbol)[:50],
                {"timestamp": "거래일", "account": "계좌", "side": "구분", "price": "가격", "qty": "수량"},
            )
        )
    elif screen == "paper":
        market = "us_mock" if request.query_params.get("market") == "us" else "kr_mock"
        summary = views.paper_summary(market)
        note = (
            ("모의 계좌 잔고" if summary["balance_ok"] else "실시간 잔고 미확인 · 저장된 결산 기준")
            + " · "
            + summary["currency"]
        )
        stats = {
            "순자산": summary["nav"],
            "예수금": summary["cash"],
            "누적 수익률 %": summary["cum_ret"],
            "최대 낙폭 %": summary["strat_mdd"],
            "벤치마크 %": summary.get("bench_ret"),
        }
        tables.append(
            _table(
                "모의 보유",
                summary["positions"],
                {
                    "name": "종목",
                    "value": "평가액",
                    "ret": "수익률 %",
                    "shares": "수량",
                    "cur": "현재가",
                    "avg": "평단",
                },
                "symbol",
            )
        )
        tables.append(
            _table(
                "최근 모의 주문",
                summary["order_history"][:30],
                {
                    "date": "시각",
                    "code": "코드",
                    "side": "방향",
                    "qty": "주문량",
                    "filled_qty": "체결량",
                    "fill_price": "체결가",
                    "status": "상태",
                },
                "code",
            )
        )
    elif screen == "agent":
        from agent_console import storage

        messages = storage.list_conversation(limit=30, context_surface="market")
        return JSONResponse(
            {
                "messages": [{"role": m["role"], "text": m["message"]} for m in reversed(messages)],
                "canEdit": screen in request.state.write_screens,
            }
        )
    else:
        return JSONResponse({"error": "화면 또는 종목을 확인하세요."}, 404)
    return JSONResponse(
        {
            "tables": tables,
            "stats": {k: _cell(v) for k, v in stats.items()},
            "note": note,
            "canEdit": screen in request.state.write_screens,
        }
    )


def _action(screen, body):
    if screen == "agent":
        from agent_console import agent

        question = str(body.get("question") or "").strip()
        if not 0 < len(question) <= 4000:
            return JSONResponse({"error": "질문은 1~4,000자로 입력하세요."}, 400)
        result = agent.answer(question, "market", async_postprocess=True)
        if result.get("ok"):
            return JSONResponse({"answer": result["answer"]})
    if screen == "research":
        from dashboard import views

        if views.screener(20).get("rows"):
            return JSONResponse({"ok": True})
    if screen == "watchlist":
        from dashboard import data

        symbol = _symbol(body)
        if not symbol:
            return JSONResponse({"error": "종목을 확인하세요."}, 400)
        if body.get("action") == "remove" and body.get("confirmed") is True:
            ok = data.remove_watchlist_ticker(symbol)
        elif body.get("action") == "add":
            ok, _ = data.add_watchlist_ticker(symbol, folder=str(body.get("folder") or "미분류")[:40])
        else:
            ok = False
        if ok:
            return JSONResponse({"ok": True})
    return JSONResponse({"error": "처리하지 못했습니다. 원본 화면에서 상태를 확인하세요."}, 502)


async def action(request: Request):
    screen = request.path_params["screen"]
    if screen not in request.state.write_screens:
        return JSONResponse({"error": "읽기 전용입니다."}, 403)
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict) or not isinstance(body.get("symbol", ""), str):
        return JSONResponse({"error": "잘못된 요청입니다."}, 400)
    return await run_in_threadpool(_action, screen, body)


routes = [Route("/api/v1/desk/{screen}", desk), Route("/api/v1/desk/{screen}", action, methods=["POST"])]
