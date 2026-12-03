---
status: design (draft, 2026-12-01) — numbers are proposals, registration after the V1 verdict (ADR)
topic: B1 메타인지 — 보정 세트, 보정 곡선, 검정력이 붙은 결론, 없음의 근거 장부, 판정 불가 상태
base: v3.1 초안 §7·§18·원칙-1·원칙-7(working/2026-11-27-v3.1-final-prompt-draft.md), 두뇌 검토 §2.6(working/2026-11-27-research-brain-review.md)
---

# B1 메타인지 설계

## 1. 문제
깔때기 검정력 하네스(심은 알파 회수율, 오라클 상한, 귀무 거짓양성)는 있지만 연구 결론에 쓰이지 않는다.
"후보 0개"가 "알파 없음"인지 "못 찾음"인지를 시스템이 스스로 말하지 못하고, 코드·공간이 바뀌어 회수율이 떨어져도 경보가 없다.

## 2. 부품과 흐름
```
코드·공간·규칙·데이터 변경
  → calibration_set.minimal_set(change)          변경 종류별 최소 세트
  → Runner 콜백(측정 뒤 작성, funnel_power 감쌈)   행 = funnel_power.row_of 모양
  → outcome_of(행 파싱) → summarize → detect_regression(기준선, 이번, Tolerance)
       pass / regression / undetermined
  → registration_flags → decisions.may_register   (원칙-7: 보정 통과 전 자율 없음, 거짓 후보 증가 시 비상 정지)
  → power_statement.state(범위, found, DetectionPoint들, power)
       found / absent_with_power("z ≥ X였다면 Y% 이상 확률로 잡았을 것") / undetermined
  → absence_ledger.entry_from_statement           absent_with_power만 기록
  → reopen(현재 버전)                              데이터·하네스·공간이 바뀌면 재개
  → calibration_curve.calibrate(예측 p_pass, 실제)  ECE %p → balance 메타인지 약함 쪽
  → balance.undetermined_share(판정들)            → 메타인지 셈 쪽(깔때기·두뇌 중 큰 값)
  → review_report: 첫 표 균형표 + 없음의 근거 변경분
```

## 3. 설계 결정
| 결정 | 이유 |
|---|---|
| 실행기는 콜백, 측정 코드 import 없음 | 측정 중 병렬 작업 규칙. 통합 때 실행기만 붙이면 됨. 행 필드는 `funnel_power.row_of`(111~161행)와 같은 이름: `cause`, `stages.candidate`, `validated`, `insufficient`, `lag_stress_failed` |
| 실패 배치(`error`·`data_missing`·`infeasible`)는 측정에서 빼고, 비율이 높으면 판정 불가 | 실패를 "못 찾음"이나 "통과"로 읽지 않는다 |
| 회귀 = 허용폭 초과 **그리고** 잡음 밖(Wilson) | 반복 8회 세트에서 7/8 같은 잡음으로 자율이 멈추지 않게. 대신 작은 회귀는 정밀 세트가 잡는다 |
| 심은 결함은 하나만 놓쳐도 회귀 | §18 "심은 결함 회귀 탐지 100%" |
| 최소 검출 z는 "그보다 센 시험 강도도 모두 하한 이상"일 때만 인정 | 약한 강도에서 운 좋게 맞은 점이 검정력을 부풀리지 못하게 |
| 검정력은 Wilson **하한** | 작은 하네스가 검정력을 과장하지 못하게 |
| undetermined 결론은 장부에 기록하지 않고 닫기에 쓰지 않음 | 두뇌 검토 §2.6 4번 "모름 상태" |
| 장부는 줄지 않음(재개는 상태 변경) | 없음의 근거가 바뀐 이력이 남아야 복기가 됨. `diff`가 사라진 항목을 따로 보고 |
| ECE는 전체·조밀 구간 둘 다, 판정은 조밀 구간으로 | 표본 부족 구간이 오차를 숨기거나 만들지 못하게 |
| 판정 불가 비율은 깔때기와 두뇌 중 큰 값 | 한쪽만 좋아 보이는 것을 막음(원칙-1) |
| 제안 숫자는 `PROPOSED_*` 상수, 기본값 금지 | 숫자 등록은 정지점 (a). 테스트가 기본값 없음을 확인 |

## 4. 제안 보정 세트 `cs-0-proposal`
계열 이름은 저장소의 실제 이름(`templates.ALL_FAMILIES`, `space.SPACES`)이고, `funnel_power.conditions()`가 `PAIRS`의 첫 계열을 expressible로 돌리는 것을 따른다.

| 경우 | 알파 | z | 계열 | 역할 | 반복 | 필요한 변경 | 기대 |
|---|---|---|---|---|---|---|---|
| slow_rev-z6 | slow_reversion | 6 | mean_reversion | expressible | 8 | 전부 | 회수율 유지 |
| cross-z6 | cross | 6 | low_vol | expressible | 8 | 전부 | 회수율 유지 |
| slow_rev-z4 | slow_reversion | 4 | mean_reversion | expressible | 8 | 전부 | 회수율 유지 |
| null-mean_reversion | none | 0 | mean_reversion | null | 8 | 전부 | 거짓 후보 증가 없음 |
| null-low_vol | none | 0 | low_vol | null | 8 | 전부 | 거짓 후보 증가 없음 |
| defect-lookahead | cross | 6 | low_vol | expressible | 4 | 코드·규칙 | `lag_stress_failed` |
| defect-overfit | none(표본 안 급등) | 0 | mean_reversion | null | 4 | 코드·규칙 | `validated` 아님 |
| defect-short-holdout | cross | 6 | low_vol | expressible | 4 | 코드·규칙·데이터 | `insufficient` |

심은 결함 3종은 하네스가 아직 심지 못한다. 실행기와 함께 결함 주입 경로를 만들어야 한다(하네스 코드 변경 → 별도 ADR).

## 5. 제안 숫자 (측정 뒤 정할 것)
| 숫자 | 제안값 | 어디서 | 정하는 근거 |
|---|---|---|---|
| 보정 오차 상한 | ECE ≤ 10%p (조밀 구간) | `calibration_curve.PROPOSED_MAX_ECE_PP`, `balance.PROPOSED_LIMITS["메타인지.weak"]=0.9` | §18. V1 뒤 예측 p_pass의 출처(제출 정책 입력)가 정해진 뒤 첫 곡선 |
| 구간 수 / 구간 최소 표본 / 조밀 구간 비율 하한 | 10 / 10 / 0.5 | `calibrate` 인자 | 예측 수가 수십 개 수준이면 구간 5개가 나을 수 있음 |
| 판정 불가 비율 상한 | ≤ 20% | `PROPOSED_LIMITS["메타인지.strong"]` | §18. V1의 `insufficient` 비율 실측 |
| 결론 검정력 | 0.8 (Wilson 하한) | `power_statement.PROPOSED_POWER` | 정밀 세트 43회에서 43/43의 하한 0.918, 40/43의 하한 약 0.81 → 0.8은 "거의 다 잡는" 강도만 인정 |
| 회귀 허용폭 | 회수율 하락 0.2, 거짓 후보 증가 0.1, 실패 배치 비율 0.25 | `Tolerance` 인자 | 첫 기준선 실행 두 번의 차이(재현 잡음)를 보고 정함 |
| 결함 탐지 | 100% | 코드(규칙) | §18 |
| 세트 반복 수 | 빠른 8 / 정밀 43 | `PROPOSED_SET` | 실행 예산(README 표)과 Wilson 폭의 절충 |
| 정밀 세트 주기 | 주 1회 또는 캠페인 재검토 시점 | 운영 | 원칙-6 |
| 닫기 규칙 | 시뮬레이터 `recommend_closing`의 권장 후보, 잃은 알파 비율 상한 제안 10% | `simulator`, `decisions.CloseRule` | 보정 세트가 준 `detectable_sr`·`power`로 합성 시장을 돌린 뒤 사람 결정 |
| 예산 배분 | 시뮬레이터 `recommend_allocation` 권장 후보(가설 40%는 D-30으로 이미 정해짐) | `simulator` | 가설 적중률 장부가 30개 이상 쌓인 뒤 |

## 6. 아직 없는 것
- 보정 세트 실행기와 결함 주입(측정 뒤, 하네스 변경).
- 예측 p_pass의 출처: 지금 깔때기는 통과 확률을 말하지 않는다. 후보(축소 추정 SR → `simulator.validator_pass_prob`)를 예측값으로 쓰는 안을 권장. 결정은 F1(V4·축소 추정 선택) 뒤.
- 효율 지표(오라클 대비 회수율, 선택 효율)의 캠페인 보고서 기본 지표화: 균형표에는 칸이 있고, 값을 채우는 연결은 통합 단계.
- 메타인지 약함 쪽은 보정 오차만 본다. 결함 탐지율(`OtherFacts.regression_detect`)은 균형표 칸이 없다 → 통합 때 행을 나눌지 결정(권장: 결함 탐지 < 100%면 회귀 판정이 이미 자율을 멈추므로 표에는 보조 표시만).
