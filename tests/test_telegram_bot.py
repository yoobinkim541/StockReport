import fcntl
import sys
from pathlib import Path

import pytest

sys.path.insert(0, ".")

from ml.entry_analyzer import EntryScore


def _score(ticker: str, score: float) -> EntryScore:
    return EntryScore(
        ticker=ticker, category="stock", underlying=ticker,
        current_drawdown=-0.08, current_rsi=42.0, current_vix=18.0,
        current_mom_20d=0.02, current_mom_60d=0.04, current_price=100.0,
        n_similar=30, win_prob_20d=0.7, win_prob_60d=0.72,
        expected_ret_20d=0.05, expected_ret_60d=0.08,
        downside_p25_20d=-0.03, upside_p75_20d=0.08,
        score=score, signal="enter", timestamp="2026-08-31 09:30 KST",
    )


def test_entry_worker_groups_alerts_and_keeps_price_registration(monkeypatch):
    import ml.entry_analyzer as analyzer
    import ml.entry_feedback as feedback
    import telegram_bot

    sent = []
    registered = []
    recorded = []
    alerts = [_score("NVDA", 0.91), _score("MSFT", 0.81)]
    monkeypatch.setattr(telegram_bot, "ALLOWED_CHAT_ID", "chat-1")
    monkeypatch.setattr(telegram_bot, "send", lambda chat_id, text: sent.append((chat_id, text)))
    monkeypatch.setattr(analyzer, "analyze_all_entries", lambda **_: alerts)
    monkeypatch.setattr(analyzer, "check_alert_signals", lambda scores: alerts)
    monkeypatch.setattr(feedback, "record_entry_scores", lambda *args, **kwargs: recorded.append((args, kwargs)))
    monkeypatch.setattr(telegram_bot, "_register_trade_level_alerts", lambda score: registered.append(score.ticker))

    telegram_bot._deliver_entry_signals()

    assert len(sent) == 1
    assert "NVDA" in sent[0][1] and "MSFT" in sent[0][1]
    assert any(item[1].get("evaluation_profile") == "short" for item in recorded)
    assert registered == ["NVDA", "MSFT"]


def test_entry_worker_does_not_send_empty_digest(monkeypatch):
    import ml.entry_analyzer as analyzer
    import telegram_bot

    sent = []
    monkeypatch.setattr(telegram_bot, "send", lambda *args: sent.append(args))
    monkeypatch.setattr(analyzer, "analyze_all_entries", lambda **_: [])
    monkeypatch.setattr(analyzer, "check_alert_signals", lambda scores: [])

    telegram_bot._deliver_entry_signals()

    assert sent == []


def test_entry_worker_skips_if_a_previous_bot_worker_is_running(tmp_path, monkeypatch, capfd):
    import telegram_bot

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.setattr(telegram_bot, "PID_FILE", telegram_bot._pid_file_path())
    monkeypatch.setattr(telegram_bot, "ENTRY_WORKER_TIMEOUT", 10)
    with Path(telegram_bot.PID_FILE).with_suffix(".entry.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        telegram_bot.notify_entry_signals()
    assert "이전 워커 실행 중" in capfd.readouterr().err

    delivered = []
    monkeypatch.setattr(telegram_bot, "_deliver_entry_signals", lambda: delivered.append(True))
    assert telegram_bot._run_entry_worker() == 0
    assert delivered == [True]


@pytest.mark.parametrize("previous_phase,drawdown,emergency_count", [(5, -32, 0), (1, -32, 3), (1, -12, 0)])
def test_phase_monitor_only_loads_holdings_on_emergency(tmp_path, monkeypatch, previous_phase, drawdown,
                                                     emergency_count):
    import telegram_bot as bot

    monkeypatch.setattr(bot, "_PHASE_LOCK_FILE", str(tmp_path / "phase.lock"))
    monkeypatch.setattr(bot, "load_phase_state", lambda: {"market_type": "bear", "phase_key": str(previous_phase)})
    monkeypatch.setattr(bot, "fetch_qqq_data",
                        lambda: {"current": 100 + drawdown, "high_52w": 100, "drawdown_pct": drawdown})
    monkeypatch.setattr(bot, "fetch_rsi", lambda _: 35)
    monkeypatch.setattr(bot, "fetch_vix", lambda: 42)
    sent, saved, emergency, loads = [], [], [], []
    portfolio = {"sgov_usd": 50}
    monkeypatch.setattr(bot, "fetch_exchange_rate", lambda: loads.append("fx") or 1400)
    monkeypatch.setattr(bot, "fetch_portfolio_value", lambda: loads.append("portfolio") or portfolio)
    monkeypatch.setattr(bot, "send_phase5_emergency", lambda *args: emergency.append(args))
    monkeypatch.setattr(bot, "save_phase_state", lambda *args: saved.append(args))
    monkeypatch.setattr(bot, "send", lambda _, text: sent.append(text))
    monkeypatch.setattr(bot.time, "sleep", lambda _: None)

    bot.notify_phase_change()

    assert emergency == [(drawdown, 1400, portfolio)] * emergency_count
    assert loads == (["fx", "portfolio"] if emergency_count else [])
    if previous_phase == 5:
        assert sent == saved == []
    elif emergency_count:
        assert sent == [] and saved == [("bear", 5, drawdown)]
    else:
        assert len(sent) == 1 and f"QQQ {drawdown:+.2f}%" in sent[0]
        assert saved == [("bear", 2, drawdown)]
