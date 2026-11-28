from lib import mock_fills, mock_generations, trade_events


def test_us_ack_partial_and_final_status_use_broker_price_not_limit(monkeypatch, tmp_path):
    import kis_mock
    import store

    monkeypatch.setenv("STOCK_REPORT_DB", str(tmp_path / "orders.db"))
    day = "2026-11-27"
    oid = mock_fills.begin_submission("US", date=day, price=101.23,
                                     order={"symbol": "MSFT", "side": "buy", "qty": 3})
    mock_fills.record_submission("US", oid, {"ok": True, "ord_no": "000021"})
    assert mock_fills.order_rows("US")[0]["status"] == "submitted"
    assert trade_events.trades_for_ticker("MSFT") == []
    assert mock_fills.is_pending("US", "MSFT")

    broker = {"ord_dt": "20261127", "odno": "000021", "pdno": "MSFT", "sll_buy_dvsn_cd": "02",
              "ft_ord_qty": "3", "ft_ccld_qty": "1", "ft_ccld_amt3": "99.5"}
    queried = []
    monkeypatch.setattr(kis_mock, "order_history", lambda day: queried.append(day) or [broker])
    assert mock_fills.reconcile("US") == 1
    assert mock_fills.reconcile("US") == 0
    row = mock_fills.order_rows("US")[0]
    assert (row["status"], row["filled_qty"], row["fill_price"]) == ("partial", 1, 99.5)
    assert mock_fills.is_pending("US", "MSFT")

    broker.update(ft_ccld_qty="3", ft_ccld_amt3="300.00")
    assert mock_fills.reconcile("US") == 1
    assert not mock_fills.is_pending("US", "MSFT")
    assert mock_fills.reconcile("US") == 0
    assert queried == [day, day, day]
    assert [(r["qty"], r["price"]) for r in trade_events.trades_for_ticker("MSFT")] == [(3, 100)]
    assert [r["notional"] for r in mock_generations.verified_costs(store.all("us_mock_history"))] == [300]


def test_kr_partial_fills_are_deduped_and_cancelled_remainder_is_terminal(monkeypatch, tmp_path):
    import kiwoom_mock

    monkeypatch.setenv("STOCK_REPORT_DB", str(tmp_path / "orders.db"))
    oid = mock_fills.begin_submission("KR", date="2026-11-27", price=None,
                                     order={"code": "105560", "side": "sell", "qty": 5})
    mock_fills.record_submission("KR", oid, {"ok": True, "ord_no": "0024"})
    order = {"ord_no": "0000024", "ord_qty": "0000000005", "stk_cd": "A105560", "io_tp_nm": "현금매도"}
    fill = {**order, "cntr_no": "0000002", "cntr_qty": "2", "cntr_uv": "100000", "cntr_tm": "09:15:00"}
    fill2 = {**order, "cntr_no": "0000003", "cntr_qty": "1", "cntr_uv": "100300", "cntr_tm": "09:16:00"}
    cancel = {**order, "ord_no": "0000025", "orig_ord_no": "0000024", "cnfm_qty": "2", "mdfy_cncl_tp": "취소주문"}
    monkeypatch.setattr(kiwoom_mock, "order_history", lambda day: [order, fill, fill, fill2, cancel])
    assert mock_fills.reconcile("KR") == 1
    row = mock_fills.order_rows("KR")[0]
    assert (row["status"], row["filled_qty"], row["fill_price"]) == ("cancelled", 3, 100100)
    assert not mock_fills.is_pending("KR", "105560")


def test_ambiguous_new_order_blocks_duplicate_without_claiming_legacy_ack(monkeypatch, tmp_path):
    import store

    monkeypatch.setenv("STOCK_REPORT_DB", str(tmp_path / "orders.db"))
    store.append("kr_mock_history", {"kind": "order", "code": "000660", "ok": True, "qty": 1})
    assert not mock_fills.is_pending("KR", "000660")
    oid = mock_fills.begin_submission("KR", date="2026-11-27", price=None,
                                     order={"code": "000660", "side": "buy", "qty": 1})
    assert mock_fills.is_pending("KR", "000660")
    mock_fills.record_submission("KR", oid, {"ok": False, "unknown": True})
    assert mock_fills.reconcile("KR") == 0
    assert mock_fills.is_pending("KR", "000660")
    assert trade_events.trades_for_ticker("000660.KS") == []
