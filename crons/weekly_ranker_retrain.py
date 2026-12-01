#!/usr/bin/env python3
"""weekly_ranker_retrain.py — 랭커 주간 재학습 (Purged WF 검증 포함)

daily_ranking은 캐시 모델만 로드하므로 정기 재학습 경로가 없으면 모델이 노화된다.
매주 purged walk-forward 로 게이트 증거(IC·비용 차감 상위10%·MDD·보정·clean·기준선)를 만들고
라벨이 확정된 전 구간으로 실전 모델을 적합한다. 게이트를 통과할 때만 채택, 결과는 텔레그램 보고.

크론 (토요일 03:00 UTC = 12:00 KST — 주말, 시장 휴장):
    0 3 * * 6 uv run python crons/weekly_ranker_retrain.py >> /tmp/weekly_ranker.log 2>&1
"""
from __future__ import annotations

import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from lib.cron_common import send_cron_telegram

from dotenv import load_dotenv
load_dotenv()

import warnings
warnings.filterwarnings("ignore")

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)


def main() -> int:
    logger.info("=== weekly_ranker_retrain 시작 ===")
    try:
        from ml.data_pipeline import build_ml_dataset
        from ml.ranker import (
            MODEL_CACHE,
            adopt_if_better,
            champion_status,
            evaluate_ranker_backend,
            format_adopt_line,
            format_backend_evaluation,
            format_validation_lines,
            save_gate_diagnostics,
            train_ranker,
        )

        ds = build_ml_dataset(mode="nasdaq100", days=756, forward_days=20)
        result = train_ranker(ds, n_folds=4)
        before_champ = champion_status(MODEL_CACHE)
        adopted, _champ_ic = adopt_if_better(result)
        after_champ = champion_status(MODEL_CACHE) if adopted else before_champ
        save_gate_diagnostics(result, MODEL_CACHE, adopted=adopted, champ_status=after_champ)
        mean_ic = result.meta["validation_metrics"].get("mean_ic")
        xgb_line = ""
        if os.getenv("RANKER_XGB_CHALLENGER_ENABLED", "1").lower() not in {"0", "false", "no", "off"}:
            xgb_eval = evaluate_ranker_backend(ds, backend="xgboost", use_ranker=False, n_folds=3)
            xgb_line = format_backend_evaluation(xgb_eval, champion_wf_ic=mean_ic)

        # S&P500 시점 구성 패널 챌린저(docs/ML_ALPHA_RESEARCH.md) — 같은 게이트·같은 챔피언 경로로만 채택
        alpha_lines: list[str] = []
        if os.getenv("RANKER_ALPHA_CHALLENGER_ENABLED", "1").lower() not in {"0", "false", "no", "off"}:
            try:
                from ml.alpha import engine as alpha_engine
                alpha = alpha_engine.train()
                champ_before = champion_status(MODEL_CACHE)
                alpha_adopted, _ = adopt_if_better(alpha)
                champ_after = champion_status(MODEL_CACHE) if alpha_adopted else champ_before
                save_gate_diagnostics(alpha, alpha_engine.DIAG_PATH, adopted=alpha_adopted,
                                      champ_status=champ_after)
                alpha_lines = ["", "🧪 S&P500 PIT 챌린저 (운영 피처 · LightGBM 랭커 · 2005~ 편출 포함)",
                               f"→ {format_adopt_line(alpha_adopted, champ_after)}",
                               *format_validation_lines(alpha)]
            except Exception as exc:
                logger.exception("알파 챌린저 실패")
                alpha_lines = ["", f"🧪 알파 챌린저 실패: {type(exc).__name__}: {exc}"]

        try:
            from ml.adaptive.ledger import Ledger
            from ml.recommendation_contracts import is_current_entry_outcome
            from reports.recommendation_health import collect, format_report
            outcomes = [o for o in Ledger("entry_signals").iter_outcomes() if is_current_entry_outcome(o)]
            recommendation_health = format_report(collect(outcomes=outcomes))
        except Exception as exc:
            recommendation_health = f"Recommendation health: unavailable ({type(exc).__name__})"

        adopt_str = format_adopt_line(adopted, after_champ)
        msg = "\n".join(x for x in [
            "🔄 랭커 주간 재학습 (Purged WF · 챔피언/챌린저)",
            "━━━━━━━━━━━━━━",
            f"→ {adopt_str}",
            *format_validation_lines(result),
            xgb_line,
            *alpha_lines,
            recommendation_health,
            "⚠️ WF IC < 0.02 지속 시 DCA 틸트 비중 축소 검토",
        ] if x)
        logger.info(msg)
        send_cron_telegram(msg)
        logger.info("재학습·보고 완료 (WF mean IC=%s)", mean_ic)
        return 0
    except Exception as e:
        logger.exception("주간 재학습 실패")
        send_cron_telegram(f"❌ 랭커 주간 재학습 실패: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
