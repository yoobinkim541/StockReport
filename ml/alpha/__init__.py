"""ml/alpha — 횡단면 알파 엔진 연구·학습 (S&P500 시점별 멤버십 패널).

panel        가격(yfinance)·재무(SEC EDGAR, 공시일 기준) 수집·캐시
factors      논문 기반 피처 + 날짜별 횡단면 순위 정규화
cv           purged k-fold·embargo·CPCV, 표본 가중치(시간 감쇠·고유도·날짜 균형)
models       XGBoost(CUDA)·LightGBM·torch MLP(풀배치)
experiment   가설별 실험 → 결과 JSON·보고서
"""
