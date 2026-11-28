"""Append-only paper orders and broker-verified execution observations."""
from __future__ import annotations

import logging
from collections import defaultdict
from uuid import uuid4

import store
from lib import market_sessions
from lib.mock_generations import positive_float

logger = logging.getLogger(__name__)
_PENDING = {"unknown", "submitted", "partial"}


def _collection(market: str) -> str:
    return f"{market.lower()}_mock_history"


def _number(value) -> str:
    return str(value or "").strip().lstrip("0")


def _symbol(market: str, value) -> str:
    symbol = str(value or "").strip().upper()
    return symbol.split(".", 1)[0].removeprefix("A") if market == "KR" else symbol


def order_rows(market: str, rows: list[dict] | None = None) -> list[dict]:
    rows = store.all(_collection(market)) if rows is None else rows
    orders, observations = [], {}
    for row in rows:
        kind = row.get("kind")
        if kind == "order":
            orders.append(row)
        elif kind == "order_observation":
            oid = row["order_id"]
            prev = observations.get(oid)
            if prev and (prev["status"] not in _PENDING or
                         (prev.get("filled_qty") or 0) > (row.get("filled_qty") or 0)):
                continue
            observations[oid] = row
    merged = []
    for order in orders:
        observation = observations.get(order.get("order_id"), {})
        merged.append({**order, **{k: v for k, v in observation.items() if k not in ("kind", "date")}})
    return merged


def is_pending(market: str, symbol: str) -> bool:
    return any(row.get("order_id") and row.get("status") in _PENDING and
               _symbol(market, row.get("symbol") or row.get("code")) == _symbol(market, symbol)
               for row in order_rows(market))


def begin_submission(market: str, *, order: dict, date: str, price: float | None) -> str:
    """Persist uncertainty before the POST, including if the process dies after sending it."""
    order_id = uuid4().hex
    name = "symbol" if market == "US" else "code"
    store.append(_collection(market), {"kind": "order", "order_id": order_id, "market_date": date,
                 "date": market_sessions.local_time(market).isoformat(timespec="seconds"),
                 name: order[name], "side": order["side"], "qty": order["qty"],
                 "limit_price": price, "reason": order.get("reason"), "status": "unknown",
                 "msg": "주문 응답 미기록 — 브로커 확인 필요"})
    return order_id


def record_submission(market: str, order_id: str, response: dict) -> None:
    broker_no = _number(response.get("ord_no"))
    status = ("submitted" if response.get("ok") and broker_no else
              "unknown" if response.get("unknown") or response.get("ok") else "rejected")
    store.append(_collection(market), {"kind": "order_observation", "order_id": order_id,
                 "ok": status == "submitted", "status": status, "ord_no": broker_no or None,
                 "msg": response.get("msg")})


def _us_totals(order: dict, rows: list[dict]) -> tuple[float, float, str | None, str] | None:
    side = "02" if order["side"] == "buy" else "01"
    symbol = _symbol("US", order["symbol"])
    date = order["market_date"].replace("-", "")
    rows = [r for r in rows if str(r.get("ord_dt")) == date and _symbol("US", r.get("pdno")) == symbol
            and str(r.get("sll_buy_dvsn_cd")).zfill(2) == side]
    original = [r for r in rows if _number(r.get("odno")) == order["ord_no"] and
                positive_float(r.get("ft_ord_qty")) == order["qty"]]
    if not original:
        return None
    row = max(original, key=lambda r: positive_float(r.get("ft_ccld_qty")) or 0)
    qty = positive_float(row.get("ft_ccld_qty")) or 0
    amount = positive_float(row.get("ft_ccld_amt3")) or qty * (positive_float(row.get("ft_ccld_unpr3")) or 0)
    state = str(row.get("prcs_stat_name") or "").strip()
    rejected = bool(state in ("거부", "거절", "주문거부") or str(row.get("rjct_rson_name") or "").strip())
    cancelled = state in ("취소", "취소완료", "취소확인", "만료") or any(
        _number(r.get("orgn_odno")) == order["ord_no"]
        and "취소" in str(r.get("rvse_cncl_dvsn_name") or "")
        and str(r.get("prcs_stat_name") or "").strip() in ("확인", "취소완료", "취소확인", "완료")
        and (positive_float(r.get("ft_ord_qty")) or 0) >= order["qty"] - qty for r in rows)
    return qty, amount, "cancelled" if cancelled else "rejected" if rejected and not qty else None, order["market_date"]


def _kr_totals(order: dict, rows: list[dict]) -> tuple[float, float, str | None, str] | None:
    symbol = _symbol("KR", order["code"])
    side = "매수" if order["side"] == "buy" else "매도"
    rows = [r for r in rows if _symbol("KR", r.get("stk_cd")) == symbol]
    original = [r for r in rows if _number(r.get("ord_no")) == order["ord_no"]
                and positive_float(r.get("ord_qty")) == order["qty"] and side in str(r.get("io_tp_nm") or "")]
    if not original:
        return None
    legs = {}
    for r in original:
        number, qty, price = (_number(r.get("cntr_no")), positive_float(r.get("cntr_qty")),
                              positive_float(r.get("cntr_uv")))
        if number and qty and price:
            legs[number] = (qty, price, str(r.get("cntr_tm") or ""))
    qty = sum(leg[0] for leg in legs.values())
    amount = sum(leg[0] * leg[1] for leg in legs.values())
    latest = max((leg[2] for leg in legs.values()), default="")
    timestamp = f"{order['market_date']}T{latest}+09:00" if len(latest) == 8 else order["market_date"]
    cancelled = any(_number(r.get("orig_ord_no")) == order["ord_no"] and r.get("mdfy_cncl_tp") == "취소주문"
                    and (positive_float(r.get("cnfm_qty")) or 0) >= order["qty"] - qty for r in rows)
    rejected = any("거부" in str(r.get("acpt_tp") or "") for r in original)
    return qty, amount, "cancelled" if cancelled else "rejected" if rejected and not qty else None, timestamp


def reconcile(market: str) -> int:
    """Read one broker order ledger per outstanding market date. No submissions or guessed identifiers."""
    from ml.adaptive.costs import order_cost

    waiting = defaultdict(list)
    for order in order_rows(market):
        if order.get("order_id") and order.get("ord_no") and order.get("status") in _PENDING:
            waiting[order["market_date"]].append(order)
    if not waiting:
        return 0
    if market == "US":
        from kis_mock import order_history
        totals = _us_totals
    else:
        from kiwoom_mock import order_history
        totals = _kr_totals
    changes = []
    for day, orders in waiting.items():
        rows = order_history(day)
        if rows is None:
            continue
        for order in orders:
            result = totals(order, rows)
            if result is None:
                continue
            qty, amount, terminal, ts = result
            if qty < (order.get("filled_qty") or 0) or qty > order["qty"] or (qty and not positive_float(amount)):
                logger.warning("%s broker fill totals inconsistent for %s", market, order["ord_no"])
                continue
            status = "filled" if qty == order["qty"] else terminal or ("partial" if qty else "submitted")
            price = amount / qty if qty else None
            if (status, qty, price) == (order["status"], order.get("filled_qty") or 0, order.get("fill_price")):
                continue
            changes.append({"kind": "order_observation", "order_id": order["order_id"],
                            "ord_no": order["ord_no"], "ok": True, "status": status,
                            "filled_qty": qty, "fill_price": price, "fill_ts": ts,
                            "basis": "broker_fill" if qty else None, "notional": amount,
                            "cost": order_cost(amount, order["side"], market), "msg": order.get("msg")})
    for observation in changes:
        store.append(_collection(market), observation)
    return len(changes)


def chart_fills(market: str, ticker: str) -> list[dict]:
    """Project the latest verified cumulative fill per order, never an ACK or an estimated limit."""
    from lib.trade_events import normalize_trade

    return [normalize_trade(ticker=ticker, side=r["side"], qty=r["filled_qty"], price=r["fill_price"],
                            account=f"{market.lower()}_mock", source="mock_broker_fill", market=market,
                            timestamp=r["fill_ts"], broker_order_id=r["ord_no"],
                            event_id=f"broker-fill:{r['order_id']}")
            for r in order_rows(market) if r.get("basis") == "broker_fill" and
            _symbol(market, r.get("code") or r.get("symbol")) == _symbol(market, ticker)]
