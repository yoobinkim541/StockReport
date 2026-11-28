"""Repair audited US shadow data; default is read-only. Run under the intraday cron flock."""
import argparse
import json
import os
from pathlib import Path

from crons import intraday_mock_learn as learn, intraday_mock_track as track
from lib import intraday_integrity, market_sessions
from ml.adaptive import Ledger, evolution
import safe_io

_REVISION = "us-shadow-kis-schema-2026-08"
_CONL = "2026-08-31:CONL:095119"
_EXIT_TS = "2026-08-31T09:58"
_LAST_AUDITED_DAY = "2026-11-28"


def plan(ledger: Ledger) -> dict:
    decisions = {r["id"]: r for r in ledger.read_decisions()}
    outcomes = {r["decision_id"]: r for r in ledger.read_outcomes()}
    conl = outcomes.get(_CONL)
    if (not conl or (conl.get("entry_price"), conl.get("exit_price"), conl.get("qty")) != (5.64, 2399.0, 1172)
            or not str(conl.get("exit_ts") or "").startswith(_EXIT_TS)):
        raise ValueError("CONL 원장 지문이 운영 감사 자료와 다릅니다")
    if decisions[_CONL].get("shadow") is not True:
        raise ValueError("가상체결이 아닌 기록에는 이 복구기를 적용하지 않습니다")
    excluded = {_CONL: "invalid_exit_price"}
    # The bogus profit enters the sleeve size immediately. Every later pre-fix order
    # could have different size or never have been entered at all; it is not independent.
    for did, row in decisions.items():
        day, _, stamp = did.split(":", 2)
        if row.get("shadow") is True and (_EXIT_TS[:10], "095800") <= (day, stamp) and day <= _LAST_AUDITED_DAY:
            if did not in outcomes:
                raise ValueError(f"미청산 의존 거래: {did}")
            excluded[did] = "position_sized_from_contaminated_equity"
    return {"revision": _REVISION, "invalidated_after": "2026-08-31", "decisions": excluded}


def repair(ledger: Ledger, state_path: str, *, apply: bool) -> dict:
    incident = plan(ledger)
    state = json.loads(Path(state_path).read_text(encoding="utf-8"))
    if any(p.get("decision_id") in incident["decisions"] for p in state.get("positions", {}).values()):
        raise ValueError("오염 ID의 미청산 잔고를 먼저 대사해야 합니다")
    rows = {r["decision_id"]: r for r in ledger.read_outcomes() if r["decision_id"] not in incident["decisions"]}
    training = [{**d, **rows[d["id"]]} for d in ledger.read_decisions() if d["id"] in rows]
    totals = [float(r["net_pnl"]) for r in rows.values()]
    raw_pnl = sum(float(r["net_pnl"]) for r in ledger.read_outcomes())
    corrected_pnl = round(sum(totals), 2)
    gate = learn.gate_eval(training, "us")
    wins = sum(v > 0 for v in totals)
    record = {
        "date": market_sessions.local_time("KR").date().isoformat(),
        "adopted": False,
        "reason": f"오염 격리 후 재계산 · 표본 {len(training)}/{learn.MIN_SAMPLES}",
        "data_revision": _REVISION,
        "recovery": True,
        "gate": gate,
        "net_pnl": corrected_pnl,
        **evolution.snapshot(training),
    }
    if apply:
        intraday_integrity.save_quarantine(ledger, incident)
        if intraday_integrity.sync_counters(ledger, state, "US"):
            safe_io.atomic_write_json(state_path, state)
        path = ledger.base / "us_intraday_learning.jsonl"
        with safe_io.file_write_lock(str(path)):
            if not any(r.get("recovery") and r.get("data_revision") == _REVISION
                       for r in ledger._iter_records(path)):
                with path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(record, ensure_ascii=False) + "\n")
                    f.flush()
                    os.fsync(f.fileno())
    seed_env, seed_default = track._SEED_ENV["US"]
    initial = track._env_f(seed_env, seed_default) * track.load_cfg()["sleeve_frac"]
    return {**incident, "before_pnl": round(raw_pnl, 2), "after_pnl": corrected_pnl,
            "before_sleeve": round(initial + raw_pnl, 2), "after_sleeve": round(initial + corrected_pnl, 2),
            "n": len(training), "wins": wins, "avg_r": record.get("cum_net_excess"), "gate": gate["verdict"]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="격리 메타데이터·상태·재계산 지표만 기록")
    args = parser.parse_args()
    print(json.dumps(repair(Ledger("us_intraday"), track.STATE_PATH, apply=args.apply), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
