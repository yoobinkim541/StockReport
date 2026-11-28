"""
ledger.py — 불변(append-only) 의사결정/결과 원장 + 사람용 MD 저널.

★ 유빈님 핵심 요청: **매일의 성공/실패 데이터를 절대 삭제하지 말고 영구 누적.**

설계 = 이벤트 소싱(두 개의 불변 로그):
  - <surface>_decisions.jsonl : 결정 시점 1건(피처는 point-in-time → 룩어헤드 없음).
  - <surface>_outcomes.jsonl  : 보상 성숙 시 1건(decision_id 로 결정과 조인).
두 로그 모두 **오직 append** — 기존 줄을 수정/삭제하지 않는다(감사·학습 무결성).
백필은 결정 줄을 고치는 게 아니라 outcomes 에 *새 줄 추가*로만 한다.

학습셋 = decisions ⋈ outcomes (decision_id). 사람용 = kr_journal/YYYY-MM.md 누적.

위치: ~/reports/ml-data/  (모델 캐시 ml-cache 와 분리 — 영구 데이터 원천).
JSONL append 관례 출처: crons/fundamental_snapshot.py.
"""
from __future__ import annotations

import json
import logging
import os
from collections.abc import Iterable, Iterator
from pathlib import Path

import safe_io
from ml.recommendation_contracts import sanitize_record

logger = logging.getLogger(__name__)

_DATA_DIR = Path(os.path.expanduser("~/reports/ml-data"))


class Ledger:
    """표면별 불변 원장. decision_id = f"{date}:{ticker}" (일·종목당 1결정 가정)."""

    def __init__(self, surface: str, base_dir: Path | None = None):
        self.surface = surface
        self.base = Path(base_dir) if base_dir else _DATA_DIR
        self.decisions_path = self.base / f"{surface}_decisions.jsonl"
        self.outcomes_path = self.base / f"{surface}_outcomes.jsonl"
        self.journal_dir = self.base / f"{surface}_journal"

    # ── 내부 ──────────────────────────────────────────────────────────────────
    def _append_lines(self, path: Path, records: Iterable[dict]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:   # append-only
            for rec in records:
                f.write(json.dumps(sanitize_record(rec), ensure_ascii=False) + "\n")

    @staticmethod
    def _iter_records(path: Path) -> Iterator[dict]:
        try:
            stream = path.open(encoding="utf-8")
        except FileNotFoundError:
            return
        with stream:
            for line in stream:
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue   # 손상 줄 건너뛰기(원장은 보존 — 삭제 안 함)
                if isinstance(row, dict):
                    yield row

    @staticmethod
    def make_id(date: str, ticker: str) -> str:
        return f"{date}:{ticker}"

    # ── 결정 로그 ─────────────────────────────────────────────────────────────
    def log_decision(self, rec: dict) -> str:
        """결정 1건을 멱등하게 저장하고 그 결정의 ID를 반환한다."""
        did = rec.get("id")
        if not did:
            did = self.make_id(rec.get("date", ""), rec.get("ticker", ""))
            rec = {**rec, "id": did}
        self.log_decisions((rec,))
        return did

    def log_decisions(self, records: Iterable[dict]) -> int:
        """한 락으로 기존 ID를 확인하고 신규 결정만 순서대로 한 번에 추가."""
        pending = {}
        for rec in records:
            did = rec.get("id")
            if not did:
                did = self.make_id(rec.get("date", ""), rec.get("ticker", ""))
                rec = {**rec, "id": did}
            pending.setdefault(did, rec)
        if not pending:
            return 0
        with safe_io.file_write_lock(str(self.decisions_path)):
            for row in self._iter_records(self.decisions_path):
                pending.pop(row.get("id"), None)
                if not pending:
                    return 0
            self._append_lines(self.decisions_path, pending.values())
        return len(pending)

    # ── 결과 로그 ─────────────────────────────────────────────────────────────
    def log_outcome(self, rec: dict) -> None:
        """결과 1건을 멱등하게 추가한다."""
        self.log_outcomes((rec,))

    def log_outcomes(self, records: Iterable[dict]) -> int:
        """한 락으로 기존 결과 ID를 확인하고 신규 결과만 일괄 추가한다."""
        pending = {}
        for rec in records:
            did = rec.get("decision_id")
            if not did:
                raise ValueError("outcome 에 decision_id 필수")
            pending.setdefault(did, rec)
        if not pending:
            return 0
        with safe_io.file_write_lock(str(self.outcomes_path)):
            for row in self.iter_outcomes():
                pending.pop(row.get("decision_id"), None)
                if not pending:
                    return 0
            self._append_lines(self.outcomes_path, pending.values())
        return len(pending)

    # ── 조회 ──────────────────────────────────────────────────────────────────
    def iter_decisions(self) -> Iterator[dict]:
        return self._iter_records(self.decisions_path)

    def iter_outcomes(self) -> Iterator[dict]:
        return self._iter_records(self.outcomes_path)

    def read_decisions(self) -> list[dict]:
        return list(self._iter_records(self.decisions_path))

    def read_outcomes(self) -> list[dict]:
        return list(self._iter_records(self.outcomes_path))

    def pending(self) -> list[dict]:
        """결과가 아직 없는 결정(보상 백필 대상)."""
        done = {o.get("decision_id") for o in self.read_outcomes()}
        return [d for d in self.read_decisions() if d.get("id") not in done]

    def training_set(self) -> list[dict]:
        """결정 ⋈ 결과 (보상 성숙분만). 각 행 = {**decision, **outcome}."""
        if self.surface.endswith("_intraday"):
            from lib.intraday_integrity import effective_outcomes

            records = effective_outcomes(self)
        else:
            records = self.read_outcomes()
        outcomes = {o["decision_id"]: o for o in records if o.get("decision_id")}
        rows = []
        for d in self.read_decisions():
            o = outcomes.get(d.get("id"))
            if o is not None:
                rows.append({**d, **o})
        return rows

    # ── 사람용 MD 저널 ────────────────────────────────────────────────────────
    def append_journal(self, date: str, line: str) -> None:
        """kr_journal/YYYY-MM.md 에 한 줄 누적(append-only). date='YYYY-MM-DD'."""
        ym = date[:7] if len(date) >= 7 else "unknown"
        self.journal_dir.mkdir(parents=True, exist_ok=True)
        path = self.journal_dir / f"{ym}.md"
        header_needed = not path.exists()
        with open(path, "a", encoding="utf-8") as f:
            if header_needed:
                f.write(f"# {self.surface} 저널 {ym}\n\n")
            f.write(line.rstrip("\n") + "\n")
