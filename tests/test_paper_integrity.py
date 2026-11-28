import json
from datetime import date, datetime, timezone

from lib import market_sessions, mock_generations
from ml import intraday_axes
from ml.adaptive import Ledger, evolution
from scripts.repair_us_intraday_integrity import repair


def test_us_holiday_early_close_and_korean_delayed_open():
    utc = timezone.utc
    assert market_sessions.session_bounds("US", date(2026, 11, 26)) is None
    assert market_sessions.order_session("US", datetime(2026, 11, 27, 17, 59, tzinfo=utc))
    assert market_sessions.order_session("US", datetime(2026, 11, 27, 18, tzinfo=utc)) is None
    assert market_sessions.order_session("KR", datetime(2026, 11, 19, 0, 59, tzinfo=utc)) is None
    assert market_sessions.order_session("KR", datetime(2026, 11, 19, 1, tzinfo=utc))



def test_us_rebalance_does_not_probe_broker_on_a_holiday(monkeypatch):
    from crons import us_mock_track

    now = datetime(2026, 11, 26, 15, tzinfo=timezone.utc)
    local_time = market_sessions.local_time
    monkeypatch.setattr(market_sessions, "local_time", lambda market, **k: local_time(market, now))
    monkeypatch.setattr(us_mock_track.kis_mock, "is_enabled", lambda: True)

    def unexpected():
        raise AssertionError("US holiday must skip balance lookup and order planning")

    monkeypatch.setattr(us_mock_track.kis_mock, "get_balance", unexpected)
    assert us_mock_track.main([]) == 0

def test_legacy_holiday_nav_is_excluded_and_us_date_is_attributed():
    class History:
        def all(self, name):
            return [
                {"kind": "snapshot", "date": "2026-11-26 06:30", "at": "eod", "nav": 107725.86},
                {"kind": "snapshot", "date": "2026-11-27 00:02", "nav": 80000.0},
                {"kind": "snapshot", "date": "2026-11-27 06:30", "at": "eod", "nav": 80000.0},
                {"kind": "snapshot_failed", "date": "2026-11-28 06:30", "reason": "broker timeout"},
            ]

    roll = mock_generations.generation_rollup("us_mock_history", store_module=History())
    assert roll["current"]["nav_series"] == [107725.86]
    assert roll["current"]["end_date"] == "2026-11-25"
    assert roll["latest_failure"]["reason"] == "broker timeout"


def test_crossed_and_impossible_quotes_cannot_set_shadow_execution_price():
    assert intraday_axes.virtual_fill("sell", 2399.0, 2400.0, 5.535, "US") == (5.535, 0.02)
    assert intraday_axes.virtual_fill("sell", 10.1, 9.9, 10.0, "US") == (10.0, 0.02)
    assert intraday_axes.virtual_fill("buy", float("inf"), float("inf"), None, "US") is None
    assert intraday_axes.virtual_fill("buy", 9.99, 10.0, 10.0, "US")[0] == 10.0


def test_shadow_repair_keeps_raw_data_and_recomputes_budget_and_learning(tmp_path):
    ledger = Ledger("us_intraday", base_dir=tmp_path)
    rows = [
        ("2026-07-13:METU:093102", 27.5075, 27.27, 242, -87.04, -.6, "2026-07-13T09:32:02"),
        ("2026-07-20:CDNS:093302", 333.02, 331.60, 19, -46.68, -.5, "2026-07-20T09:34:03"),
        ("2026-08-17:AMAT:095111", 515.17, 515.12, 12, -19.63, -.55, "2026-08-17T09:58:03"),
        ("2026-08-31:CONL:095119", 5.64, 2399.0, 1172, 2800743.68, 2000, "2026-08-31T09:58:05"),
        ("2026-10-13:MRNA:093305", 204.7, 204.7, 4593, -3004.28, -.2, "2026-10-13T09:40:06"),
    ]
    for did, entry, exit_px, qty, net, r, ts in rows:
        ledger.log_decision({"id": did, "date": did[:10], "side": "단기진입", "ok": True,
                             "shadow": True, "features": {"orb": .7}})
        ledger.log_outcome({"decision_id": did, "date": did[:10], "entry_price": entry,
                            "exit_price": exit_px, "qty": qty, "net_pnl": net,
                            "realized_r": r, "fwd_excess": r, "exit_ts": ts, "success": net > 0})
    raw = {p: p.read_bytes() for p in tmp_path.glob("*.jsonl")}
    evolution.record_learning("us_intraday", {"date": "2026-11-28", "adopted": False, "n": 5}, base_dir=tmp_path)
    state_path = tmp_path / "state.json"
    state_path.write_text(json.dumps({"session_date": {"US": "2026-10-13"}, "positions": {},
                                      "counters": {"US": {"day_pnl": -3004.28, "sleeve_pnl_cum": 2797586.05}}}))
    preview = repair(ledger, str(state_path), apply=False)
    assert preview["after_pnl"] == -153.35
    assert len(ledger.training_set()) == 5
    first = repair(ledger, str(state_path), apply=True)
    assert first == preview
    assert first["gate"] != "GO" and first["wins"] == 0 and first["n"] == 3
    assert set(first["decisions"]) == {rows[3][0], rows[4][0]}
    assert repair(ledger, str(state_path), apply=True) == first
    assert all(p.read_bytes() == contents for p, contents in raw.items())
    assert len(ledger.training_set()) == 3
    assert [r["n"] for r in evolution.read_learning("us_intraday", base_dir=tmp_path)] == [3]
    counters = json.loads(state_path.read_text())["counters"]["US"]
    assert (counters["day_pnl"], counters["sleeve_pnl_cum"]) == (0.0, -153.35)
