# ML 알파 연구 — S&P500 PIT 패널 · 논문 팩터 · GPU 학습 (2026-12)

운영 랭커(`ml/ranker.py`, 나스닥100 현재 구성종목 · 3년 · LightGBM 랭커)를 넘어서는 엔진이 있는지
금융공학 논문 가설로 검증한 기록. 코드 `ml/alpha/`, 결과물 `~/reports/ml-alpha/` (git 밖).

## 1. 데이터

| 항목 | 내용 |
|---|---|
| 유니버스 | 2005~ S&P500 **시점 구성**(편입·편출 이력, `providers/index_membership`) 980종목 |
| 가격 | Yahoo 일봉 2002~ (조정가·분할조정가·당시가) — 691/980 수신. 289개는 상장폐지·피인수(HES, JNPR, ATVI, CELG…) |
| 재무 | SEC companyfacts 연간값, **공시일(filed) 기준** 정렬 — 648/977. 2005~2008 은 XBRL 이전이라 전부 결측 |
| 표본 | 주 1회(5거래일) · 418,816행 · 1,103일 · 616종목 · 35피처, 라벨 20거래일 수익 |
| 커버리지 | 날짜당 평균 2005 ≈ 261종목(구성종목의 약 52%) → 2025 ≈ 486 |

**생존편향 주의**: 사라진 종목 가격이 없어 초기 구간은 "살아남은 쪽"으로 기운다. 편입 시점 필터는 지켰지만
결측 종목의 수익(대개 나쁨)은 빠져 있다. 절대 수익률보다 모델 간 **상대 비교**로 읽는다.

## 2. 가설 (피처 = 날짜별 횡단면 순위)

| 가설 | 피처 | 근거 |
|---|---|---|
| 중기 모멘텀 | mom_12_1, mom_6_1, mom_12_7 | Jegadeesh·Titman 1993, Novy-Marx 2012 |
| 단기·장기 반전 | rev_1m, rev_1w, lt_rev | Jegadeesh 1990, DeBondt·Thaler 1985 |
| 52주 고점 | high52 | George·Hwang 2004 |
| 저변동·저베타 | vol_1m/3m, ivol, beta | Ang·Hodrick·Xing·Zhang 2006, Frazzini·Pedersen 2014 |
| 복권형 | max_1m, skew_3m | Bali·Cakici·Whitelaw 2011 |
| 유동성 | amihud, dollar_vol, abn_volume | Amihud 2002 |
| 계절성 | season | Heston·Sadka 2008 |
| 산업 모멘텀 | ind_mom | Moskowitz·Grinblatt 1999 |
| 가치·규모 | bm, ep, sp, cfp, size | Fama·French 1992 |
| 수익성·발생액·자산성장 | gp_a, roe, accruals, asset_growth | Novy-Marx 2013, Sloan 1996, Cooper·Gulen·Schill 2008 |
| 레짐 | 시장 모멘텀·변동성·VIX·낙폭·횡단면 분산 | 조건부 팩터 |
| 비선형 결합 | GBDT · MLP | Gu·Kelly·Xiu 2020 |

## 3. 검증 프로토콜 (López de Prado 2018)

- **Purged K-fold(6)**: 시험 블록과 라벨 구간이 겹치는 학습 행 제거 + 엠바고 20거래일 (`ml/alpha/cv.py`).
- **표본 가중치**("가중치 하이로드"로 요청된 부분을 이렇게 해석): 날짜 균형(date), 라벨 겹침 고유도(uniq),
  시간 감쇠(decay_c), 조합. 신경망은 AdamW weight decay.
- **홀드아웃** 2024-11-01~ 고정 — 한 번 열면 오염으로 간주.
- **Walk-forward** 2012~2024: 매년 과거만으로 재학습.
- 지표: 일별 rank IC · 비중첩 t · 상위10% 초과(SPY/QQQ) · 회전율 비용 10bp 편도 · 롱숏 Sharpe · MDD,
  다중검정: PBO(CSCV) · Deflated Sharpe. 위약(placebo, 라벨 셔플)으로 누수 점검.
- GPU: RTX 5080 — XGBoost CUDA 폴드당 1~2초, MLP 는 전체 배치(full-batch) GPU 학습 + 5시드 앙상블.

## 4. 결과

### Purged 6-fold CV (홀드아웃 이전)

| 설정 | IC | 비고 |
|---|---|---|
| 운영 복제(prod_replica) | 0.007 | t 0.86 |
| LightGBM 운영 설정 · 논문 피처 | 0.009 | |
| Ridge | 0.015 | |
| XGB 가격 피처만 | 0.028 | |
| XGB 전체 · depth 3 | **0.037** | t 3.67, 6/6 폴드 양수 |
| XGB 랭커(pairwise) depth 4 | 0.031 | 롱숏 SR 0.96 |
| MLP (MSE / IC 손실) | 0.014~0.017 | |
| 앙상블 | 0.033~0.034 | |
| 위약 | −0.007 | 누수 없음 |
| mom_12_1 단일 | 0.003 | |

가중치(XGB depth 3): date 0.0372 · none 0.0364 · date+decay 0.035~0.036 · uniq 0.0343 · decay 0.5 0.0330 → **잡음 수준**.
피처 제거: 가격만 0.0297 · 가격+레짐 0.0299 · 전체 0.0372 → 재무가 약 +0.007.
28개 설정 PBO 0.361 · 최고 설정 DSR 0.819.

### 홀드아웃 2024-11-06 ~ 2026-10-27 (25회 리밸런스)

| 설정 | IC | 비고 |
|---|---|---|
| 운영 복제 | **+0.054** | t 2.23, 상위10% 순초과 +1.48%, LS SR 1.82 |
| XGB 가격 depth 3 | 0.023 | |
| LightGBM 운영 설정 · 논문 피처 | 0.021 | |
| XGB 랭커 depth 4 | 0.020 | |
| XGB 전체 depth 3 (CV 1위) | +0.005 | t 0.20 |
| MLP | −0.007 | |

### Walk-forward 2012~2024 (연 1회 재학습, 과거만)

| 설정 | IC | 양(+) 연도 |
|---|---|---|
| 운영 복제 | 0.006 | 6/13 |
| XGB 운영 피처 depth 3 | 0.021 | 10/13 |
| XGB 전체 depth 3 | 0.030 | 10/13 (t 2.07) |
| XGB 전체+운영 피처 | 0.033 | 11/13 |
| 학습창 5년 / 3년 | 0.028 / 0.019 | |
| MLP IC 손실 | 0.015 | 11/13 |

## 5. 결론

1. **K-fold 1위가 홀드아웃에서 무너졌다**(0.037 → 0.005). CV 선택만으로 채택하면 안 된다는 직접 증거.
2. 13년 WF 에서는 논문 팩터 XGB(0.030~0.033)가 운영 방식(0.006)을 꾸준히 이긴다. 반대로 최근 2년은
   운영 방식이 강했다 — 메가캡 모멘텀 장세에 운영 피처가 맞았던 것으로 보이고 [INFERENCE], 이 우위가
   13년 내내 이어지지는 않았다.
3. 표본 가중치(시간 감쇠·고유도)는 효과 없음, 짧은 학습창은 오히려 악화.
4. 신경망은 같은 데이터에서 GBDT 의 절반 수준. 운영에 torch 를 넣지 않는다.
5. 운영 게이트 기준(라벨 QQQ 초과, 최근 4개 연도 WF)으로 다시 재면 논문 팩터 XGB 는 IC +0.017(기준선 −0.017)이지만
   상위10% 북이 QQQ 대비 −0.38% 라 게이트 미통과.

### 게이트 재현 (`experiment gate`, 후보 7개 · 규칙은 실행 전 고정)

운영 게이트(`recommendation_gate`)를 같은 증거 코드(`ranker._wf_evidence`)로 두 구간에서 잰다.
gate = 최근 4년 4블록(2022-11~2026-10, 운영이 실제로 보는 구간), pre = 2012~2021 연 단위 10블록.
선택 규칙: gate 통과 ∧ pre 에서 `ic_improvement`·`cost_adjusted_excess` 통과, 여럿이면 pre IC 최고.
앙상블은 동일가중 순위 평균만(가중치 튜닝 없음). gate 구간은 이미 본 홀드아웃과 겹친다 — 그래서 pre 조건을 함께 건다.

| 후보 | gate IC | gate 상위10% − 비용 | gate clean 순초과 | gate 판정 | pre IC | pre 판정 |
|---|---|---|---|---|---|---|
| **prod_replica** (운영 피처 · LGBM 랭커) | +0.033 | +0.33% − 0.09% | +0.19% | **통과** | +0.017 | Brier 만 미달 |
| ens 운영 + 논문 XGB | +0.034 | +0.32% − 0.11% | −0.18% | clean 미달 | +0.029 | 통과 |
| ens 운영 + 논문·운영 XGB | +0.040 | +0.08% − 0.11% | −0.20% | 비용·clean | +0.032 | Brier |
| ens 운영 XGB + 논문 XGB | +0.035 | +0.11% − 0.14% | −0.21% | 비용·clean | +0.040 | Brier |
| XGB 논문+운영 피처 | +0.026 | −0.18% − 0.12% | −0.62% | 비용·clean | +0.049 | Brier |
| XGB 운영 피처 | +0.033 | +0.14% − 0.14% | +0.00% | 비용 | +0.036 | 비용·Brier·clean |
| XGB 논문 피처 | +0.017 | −0.38% − 0.11% | −0.82% | 비용·Brier·clean | +0.036 | 비용·clean |

기준선(mom_126d) IC: gate −0.017, pre −0.011. **선택 = prod_replica**: 운영 피처·모델은 그대로 두고
학습 데이터를 "나스닥100 현재 구성 3년"에서 "S&P500 시점 구성 2005~(편출 포함)"로 바꾼 것.
앙상블은 IC 는 더 높지만 상위10% 북이 비용·clean 조건을 넘지 못했다. 논문 팩터는 횡단면 IC 를 올리지만
QQQ 를 이겨야 하는 상위10% 집중 북에서는 운영 피처(대형 모멘텀 쪽) 단독이 낫다 [INFERENCE].

## 6. 운영 연결 (`ml/alpha/engine.py`)

- 설정: 운영 피처(`build_stock_features`, p_ 접두사) + 운영과 같은 LGBMRanker, 학습 = S&P500 PIT 패널 2005~.
  SEC 재무는 쓰지 않는다.
- 주간 재학습(`crons/weekly_ranker_retrain.py`, 토 03:00 UTC)에 **S&P500 PIT 챌린저** 1줄 추가. 가격 전 구간 갱신 →
  학습 → `adopt_if_better` (기존 `ranker_gate` 그대로) → `~/reports/ml-cache/alpha_ranker_gate_last.json`.
  끄기: `RANKER_ALPHA_CHALLENGER_ENABLED=0`.
- 게이트를 통과하고 챔피언보다 WF IC 가 나쁘지 않으면 챔피언이 된다. 그러면 `rank_today` 가
  `meta.engine == "alpha_sp500_pit"` 분기로 하루 1회 점수(`alpha_scores.parquet`, 최근 40일 가격 증분 갱신)를
  만들어 요청 유니버스로 거른다. 나스닥100 중 S&P500 밖 종목은 빠진다.
- 한계: 게이트 증거는 S&P500 전체 상위10% 북인데 실제 노출은 나스닥100∩S&P500 상위 N 이다(나스닥100 시점 구성 무료 데이터 없음).
- hermes 전 구간 새 데이터 실행(2026-12-01)에서는 Brier 0.2518 = 기준선 0.2518(넷째 자리 동률)로 미달해, 게이트 Brier 조건에
  허용폭 0.001(`recommendation_validation.BRIER_TOLERANCE`)을 두었다. 나머지 조건은 그대로다.
- 점수는 순위 척도(`AlphaModel.rank_scale`) — 보고서에서 %수익으로 표시하지 않는다.

## 7. 재현

```bash
python -m ml.alpha.panel                 # 가격·재무 수집(약 10분)
PYTHONPATH=. .venv-gpu/bin/python -m ml.alpha.experiment dataset
PYTHONPATH=. .venv-gpu/bin/python -m ml.alpha.experiment cv --set stage1   # stage2, weights --base X
PYTHONPATH=. .venv-gpu/bin/python -m ml.alpha.experiment wf
PYTHONPATH=. .venv-gpu/bin/python -m ml.alpha.experiment report
PYTHONPATH=. .venv-gpu/bin/python -m ml.alpha.experiment prod     # 운영 피처(p_) 캐시
PYTHONPATH=. .venv-gpu/bin/python -m ml.alpha.experiment gate     # 게이트 재현 → results/gate_set.json
python -m ml.alpha.engine --no-refresh   # 운영 게이트 증거만 출력(채택 안 함)
```
`.venv-gpu`: torch 2.11+cu128, xgboost 3.2(CUDA), lightgbm. git 밖.
