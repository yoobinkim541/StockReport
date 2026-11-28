"""Exclude invalid evidence without deleting immutable paper decisions and fills."""
from pathlib import Path
import json
import math

import safe_io


def quarantine_path(ledger) -> Path:
    return ledger.base / f"{ledger.surface}_quarantine.json"


def quarantine(ledger) -> dict:
    try:
        return json.loads(quarantine_path(ledger).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def quarantined(ledger) -> set[str]:
    return set(quarantine(ledger).get("decisions", {}))


def effective_outcomes(ledger):
    excluded = quarantined(ledger)
    return [row for row in ledger.read_outcomes() if row.get("decision_id") not in excluded]


def sync_counters(ledger, state: dict, market: str) -> bool:
    """Rebuild accounting once per quarantine revision, including realized legs of open trades."""
    incident = quarantine(ledger)
    revision = incident.get("revision")
    if not revision:
        return False
    revisions = state.setdefault("ledger_revisions", {})
    if revisions.get(market) == revision:
        return False
    excluded = incident["decisions"]
    positions = [p for k, p in state.get("positions", {}).items() if k.startswith(market + ":")]
    if any(p.get("decision_id") in excluded for p in positions):
        raise ValueError("오염 ID에 열린 포지션이 있어 자동 복구할 수 없음")
    rows = [r for r in ledger.read_outcomes() if r.get("decision_id") not in excluded]
    session = state.get("session_date", {}).get(market)
    counter = state.setdefault("counters", {}).setdefault(market, {})
    cumulative = [float(r["net_pnl"]) for r in rows]
    daily = []
    for r in rows:
        if r.get("exit_legs"):
            daily.extend(float(leg["net_pnl"]) for leg in r["exit_legs"] if str(leg.get("ts", ""))[:10] == session)
        elif r.get("date") == session:
            daily.append(float(r["net_pnl"]))
    for p in positions:
        for leg in p.get("exit_legs", []):
            net = float(leg["net_pnl"])
            cumulative.append(net)
            if str(leg.get("ts", ""))[:10] == session:
                daily.append(net)
    counter.update(sleeve_pnl_cum=round(math.fsum(cumulative), 2),
                   day_pnl=round(math.fsum(daily), 2),
                   trades=sum(d.get("date") == session and d.get("id") not in excluded and
                              d.get("side") == "단기진입" and d.get("ok") is not False
                              for d in ledger.read_decisions()))
    revisions[market] = revision
    return True


def save_quarantine(ledger, incident: dict) -> None:
    path = quarantine_path(ledger)
    with safe_io.file_write_lock(str(path)):
        previous = quarantine(ledger)
        if previous and previous != incident:
            raise ValueError("기존 격리 기록과 다름 — 합치기 전에 감사 이력을 확인해야 함")
        if not previous:
            safe_io.atomic_write_json(str(path), incident)
