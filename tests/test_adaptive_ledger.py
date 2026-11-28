"""ml/adaptive/ledger — 교차 프로세스 멱등성(확인→append 락)."""

def test_log_decision_idempotent_under_concurrent_writers(tmp_path):
    """여러 스레드(프로세스 대역)가 같은 id 를 동시에 기록해도 원장에는 1줄만 남는다."""
    import threading
    from ml.adaptive.ledger import Ledger

    led = Ledger("t", base_dir=tmp_path)
    barrier = threading.Barrier(8)

    def w():
        barrier.wait()
        led.log_decision({"date": "2026-01-01", "ticker": "AAPL", "x": 1})
        led.log_outcome({"decision_id": "2026-01-01:AAPL", "r": 0.1})

    ts = [threading.Thread(target=w) for _ in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert len(led.read_decisions()) == 1
    assert len(led.read_outcomes()) == 1


def test_log_decisions_batches_overlapping_writers_without_rewriting_history(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from ml.adaptive.ledger import Ledger

    ledger = Ledger("t", base_dir=tmp_path)
    original = '{"id":"old","x":1}\nnot-json\n'
    ledger.decisions_path.write_text(original, encoding="utf-8")
    barrier = Barrier(4)

    def append_batch(i):
        barrier.wait()
        return ledger.log_decisions([
            {"id": "old", "x": 2},
            {"id": "shared"},
            {"date": "2026-01-01", "ticker": f"T{i}", "x": 1},
            {"date": "2026-01-01", "ticker": f"T{i}", "x": 2},
        ])

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sorted(pool.map(append_batch, range(4))) == [1, 1, 1, 2]
    assert ledger.decisions_path.read_text(encoding="utf-8").startswith(original)
    rows = ledger.read_decisions()
    assert len(rows) == 6
    assert {row["id"]: row.get("x") for row in rows} == {
        "old": 1, "shared": None, **{f"2026-01-01:T{i}": 1 for i in range(4)},
    }


def test_log_outcomes_batches_keep_legacy_row_and_dedupe_revisions(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from ml.adaptive.ledger import Ledger

    ledger = Ledger("entry_signals", base_dir=tmp_path)
    legacy = {"decision_id": "a:h60d", "exit_date": "2026-02-02"}
    revised = {"decision_id": "a:h60d@v2", "exit_date": "2026-04-02"}
    ledger.log_outcome(legacy)
    prefix = ledger.outcomes_path.read_bytes()
    barrier = Barrier(2)

    def batch(ticker):
        barrier.wait()
        return ledger.log_outcomes([legacy, revised, {"decision_id": ticker}, revised])

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(batch, ("b:h60d@v2", "c:h60d@v2"))) == [1, 2]
    assert ledger.outcomes_path.read_bytes().startswith(prefix)
    assert [r for r in ledger.read_outcomes() if r["decision_id"].startswith("a:")] == [legacy, revised]
