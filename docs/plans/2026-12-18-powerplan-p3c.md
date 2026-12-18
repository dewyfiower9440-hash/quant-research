---
status: in-progress
task: powerplan
---

# powerplan P3c: E3·E2 측정 도구 구현 (측정은 하지 않는다)

## Context
사용자 결정(2026-12-18): **구현을 먼저 하고, 측정(테스트)은 모두 마지막에 한다.** E1은 등록까지 끝났고(커밋 `3fab4ff`, 고정 작업 트리 `C:/dev/auto/code-e1`) 본 측정만 남았다. 그 측정은 뒤로 미룬다.

남은 구현을 다음 순서로 나눈다. 단계마다 계획 승인을 따로 받는다.

| 순번 | 내용 | 이 계획 |
|---|---|---|
| P3c | E3(비용 분해 + keep 분해)·E2(유효 N 문턱) 측정 도구 | **여기** |
| P4a | v6 코드: C1(교차 확인 구간 확장), A2(사전 고정 복합), A3(고정 계수 ridge) | 다음 |
| P5c | E7 도구(현실 크기 신호, 팔별 관문과 결합 관문; 팔은 켜고 끄는 형태) | 그다음 |
| P4b | 데이터 확장 B1/B2, 등록 전 점검 도구, P1b(정보원 상수·`direction_change`), 대시보드 차단 2차 | 그다음 |
| 측정 | E1 → E3 → E2 → E7 → v6 등록 → v6 캠페인 | 마지막 |

이 계획은 E3와 E2를 **등록만 하면 돌릴 수 있는 상태**까지 만든다. 등록 문서, 실제 데이터 시험 실행, 본 측정은 하지 않는다.

## 사용자 결정 (이 계획의 근거)
- 2026-12-12 ADR-083 결정 3(E3)·결정 4(E2), 2026-12-13 보강 1, 2026-12-17 보강 2.
- 2026-12-13 ADR-084 결정 2(keep 분해: E3의 팔 C에 기록을 넣는다)·결정 4.
- 2026-12-17 ADR-085(C2 = E2 그대로), task:powerplan(권장안대로 끝까지).
- 2026-12-18 "테스트는 마지막에, 구현 먼저 시작한다."
- 이 승인은 작업 트리 커밋, main ff 병합, push, CI 확인을 포함한다. 측정·등록·`qr-data`의 실제 데이터 실행은 포함하지 않는다.

## 조사 결과 (탐색 에이전트 2명, 파일:줄은 main `292023a`)
- **등록된 도구는 건드리지 않는 편이 안전하다.** `tools/measure_f1b_confirm.py`는 F1b(끝남)와 E1(등록됨)의 도구다. 팔이 "funnel"/"f1b"로, 비용이 보정표로 박혀 있다(:425-426, :611-612, :657-658). E3·E2는 팔 구성과 판정이 달라 거의 모든 실험별 함수가 맞지 않는다.
- **E3에 필요한데 지금 없는 것.**
  - 사전 비용 팔: 러너는 `run_campaign(..., calibration=None, s1_calibrated=False)`로 사전 비용을 지원한다(`search/campaign_runner.py:1021-1022`). 도구에 스위치가 없을 뿐이다.
  - keep 분해(ADR-084 결정 2, decisions.md:2253-2274): 확인 구간(454일)의 t = SR × √일수 다섯 개(t_O, t_G*, t_N(p*), t_S(raw), t_S)가 필요하다. 지금 도구는 하나도 기록하지 않는다. 재료는 있다: `funnel_power.oracle_tail`(:759-771), 총손익 평가 `CostModel(stress=0.0)`(`tools/measure_funnel_power.py:1139-1147`), S2 점 수집 `funnel_columns`(:1713-1752).
  - 오라클 실패 단계: 오라클 자신이 어디서 떨어졌는가(기준선 / holdout)다(백로그 #220). `funnel_power.oracle_passes`(:401-408)는 bool만 돌려준다.
  - "현행" 규칙은 잔차 SR 선택이다(decisions.md:1357, :1874). F1b·E1 도구는 raw로 돈다. ADR-084 결정 2는 t_S(raw)와 t_S(잔차 선택)를 구분하므로 **E3의 팔은 잔차 선택으로 돌린다.**
- **E2에 필요한데 지금 없는 것.**
  - `expected_max_sr`는 이미 `rho`를 받는다(`search/multiplicity.py:75-85`, [0, 1) 밖이면 예외).
  - 하네스 배치의 N은 일정하다(481). M-ρ 문턱 = `expected_max_sr(N, 1/pooled_days, rho=ρ̄)`이고 요약의 `pooled_sr`·`pooled_days`·`cross_sr`로 계산된다. 러너를 바꿀 필요가 없다.
  - **판정 범위 구멍:** 짝 도구는 R1 후보만 검증기 판정을 한다(:478). ρ̄ > 약 0.29면 M-ρ 문턱이 R1 문턱보다 낮아져, 그 사이 배치는 판정이 없다. ADR-083 결정 4는 "낮은 문턱을 넘은 배치는 모두 판정"을 요구한다. ADR-084는 ρ̄를 0.3~0.7로 예상한다.
  - ρ̄ 계산: research.db `backtest_run.pnl_daily`(zlib float64, `backtest.run.unblob`), fold `"{run_id}:{cell}:{pull}"`(교차는 `":x"`), 판정된 S3 목록은 캠페인 상태 파일의 이력이다. 날짜 색인이 저장돼 있지 않아 `window_from_ns`에서 일 단위로 다시 맞춰야 한다. 기존 `neff_stage.load_pnl_matrix`는 위치 정렬이라 맞지 않는다. 읽기 전용 열기 패턴은 `tools/calibrate_costs.py:304`.
- **P1b는 이 계획에 넣지 않는다.** `direction_change`의 닫힘 정의와 발동 시 동작이 ADR끼리 어긋나고(ADR-072 결정 4 대 ADR-082 보강 1 결정 3·4), v6 정보원 목록은 데이터 확장 뒤에 정해진다. P4b에서 질문과 함께 다룬다.

## 비교한 대안

| 안 | 내용 | 판단 |
|---|---|---|
| **채택: 공용 하네스 모듈을 새로 두고, 등록된 도구는 그대로 둔다** | `src/quant_research/validator/paired_harness.py`에 시장 만들기·세션·팔 실행·검증기 판정·행 입출력·시작 확인을 매개변수 형태로 둔다. E3·E2(뒤에 E7)가 이것을 쓴다. `measure_f1b_confirm.py`는 한 글자도 고치지 않는다 | 등록된 F1b·E1 경로에 위험이 없다. 중복(약 300줄)이 생기지만, 두 구현이 같은 행을 내는지 테스트로 묶는다 |
| 기존 도구의 `Experiment`를 넓힌다 | 팔 정의·귀무 집합·판정 종류를 `Experiment`에 넣는다 | 등록된 도구의 실행 경로(run_arm, signal_run, null_run)를 고쳐야 한다. E1 측정 전에 그 위험을 질 이유가 없다 |
| 기존 도구를 `src/`로 옮기고 얇게 만든다 | 중복이 없다 | E1 등록 커밋과 main의 도구가 크게 달라진다. E1 측정이 끝난 뒤에 할 일이다(이 계획 끝에 후속으로 기록) |

## 설계

### 공용 하네스 `validator/paired_harness.py`
- 기존 도구에서 옮겨 오는 것(동작 동일): `seed_of`, 시장 모양과 합성 시장 만들기, 임시 세션(카탈로그 + 연구 장부, 끝나면 삭제), `judge`(검증기 C4, `prior_floor`), 행 읽기·쓰기(잘린 마지막 줄 버림), 여유 메모리 정지, `start_problems`·`setup_problems`, provenance.
- `ArmSpec`(frozen): `name`, `selection_rule`("funnel" | "f1b"), `selection_sr`("raw" | "residual"), `cost`("calibrated" | "prior").
- `run_arm(harness, markets, family, arm, seed, record=None)`: 한 팔의 캠페인 배치 하나. `record`는 세션이 열려 있는 동안 불리는 기록 훅이다(keep 기록용). 훅은 **별도 세션**에서 평가해 팔의 trial·pooled N을 건드리지 않는다.
- `judge_at(flags, names)`: 주어진 깃발 중 하나라도 켜지면 검증기 판정을 한다(E2의 판정 범위).
- **동등성 테스트:** 같은 씨앗·작은 시장에서 `ArmSpec("a", "funnel", "raw", "calibrated")`의 행 판정 필드가 기존 도구의 팔 A 행과 같다.

### E3 `validator/e3_decompose.py`, `tools/measure_e3.py`
- 팔 C = funnel + 잔차 선택 + 보정 비용(S1 보정). 팔 P = funnel + 잔차 선택 + 사전 비용(S1 사전). 검증기 판정과 holdout은 두 팔 모두 max(보정, 사전)이다(ADR-077).
- 키: 신호 258(씨앗 75) + 귀무 neutral 888(씨앗 76). bootstrap 귀무 없음. `funnel_power.E3_SEEDS = {"signal": 75, "null_neutral": 76}`.
- 행 필드(신호, 팔 C): `keep = {t_o, t_g_star, t_n_pstar, t_s_raw, t_s, days, s2_points, oracle_stage}`. 팔 P는 후보·판정 필드와 `t_s`만.
- `funnel_power.oracle_stage(...) -> "pass" | "bar" | "holdout_h0" | "holdout_psr"`: `oracle_passes`의 검사를 순서대로 밟아 처음 실패한 곳을 돌려준다. `oracle_passes`는 `oracle_stage(...) == "pass"`로 다시 쓰고 값이 같음을 기존 테스트로 지킨다.
- 분해(판정 아님): 비용 몫 S = (후보_P − 후보_C) / (후보_v1 − 후보_C). 후보_v1은 설정에 든 등록 상수이고 **이 계획에서는 값을 정하지 않는다**(등록 때 정한다; 미정이면 도구가 비등록 실행을 거부). 분모 ≤ 0이면 "판정 불가"(보강 1). keep의 네 몫과 배치 블록 부트스트랩 95 % 구간, 오라클 단계 표, 팔 P의 귀무 거짓 후보 증가, 팔별 단계 생존.
- **기록이 판정을 바꾸지 않음을 테스트로 고정한다:** 같은 씨앗에서 기록을 켠 행과 끈 행의 판정 필드가 같다(ADR-084 결정 2). 기록 끄기는 테스트 전용 인자다.
- 설정 digest에 팔 정의, 씨앗, S 규칙, keep 필드 목록, 오라클 단계 정의, 부트스트랩 설정이 들어간다.

### E2 `validator/e2_effective_n.py`, `tools/measure_e2.py`, `tools/compute_rho_bar.py`
- 팔 하나(funnel + 잔차 선택 + 보정 비용; "현행"). 한 배치를 두 문턱에서 판정한다: 현행 R0, 그리고 M-ρ = `expected_max_sr(N, 1/pooled_days, rho=ρ̄)`.
- M-ρ 후보 = R0·R1과 같은 도달 조건(cause가 candidate 또는 below_bar, `cross_sr > 0`, 셀 최선)이고 `pooled_sr`가 M-ρ 문턱을 넘음.
- **검증기 판정 범위:** R1 깃발, 또는 `pooled_sr`가 ρ̄ + 0.1(상한 0.95)의 M-ρ 문턱을 넘은 도달 배치. 이로써 낮은 문턱을 넘은 배치와 민감도 보고(ρ̄ ± 0.1, 보강 1)에 필요한 배치가 모두 판정을 갖는다. 판정 없는 M-ρ 후보가 있으면 보고를 거부한다.
- 키: 신호 258(씨앗 73) + neutral 888(73) + bootstrap 888(74). `funnel_power.E2_SEEDS`.
- 판정(ADR-083 결정 4): (a) 두 귀무 각각 M-ρ 거짓 후보 ≤ 3/888·최종 통과 ≤ 1, (b) 통과율 이득(M-ρ − 현행) ≥ 0.03·정확 McNemar 단측 p ≤ 0.05, (c) 두 귀무에서 M-ρ 거짓 후보 ≤ 3 × 현행 + 2. 결과 "예" / "아니오" / "구분 불가"(F1b와 같은 표기 규칙). 민감도(ρ̄ ± 0.1)는 보고만 한다.
- ρ̄는 설정의 등록 상수다. **이 계획에서는 값을 정하지 않는다**(미정이면 비등록 실행을 거부).
- `tools/compute_rho_bar.py`(읽기 전용, 등록 때 사용자 승인 아래 실행): research.db를 `mode=ro`로 열고, 캠페인 상태 파일의 이력에서 판정된 S3(자기·교차)를 고르고, 일 단위로 다시 맞추고, **같은 확인 분할에서 판정된 실행끼리** 겹치는 날 ≥ 60인 쌍의 상관을 평균한다. 함께 출력: 분할별 값, 쌍 수, 제외한 쌍 수, 자기 실행만의 값, `resid_daily` 기준 값. 잠금을 잡지 않고 아무것도 쓰지 않는다. **이 계획에서는 실제 research.db에 돌리지 않는다.**

## 변경 범위
- C:/dev/auto/code-p3/src/quant_research/validator/paired_harness.py
- C:/dev/auto/code-p3/src/quant_research/validator/e3_decompose.py
- C:/dev/auto/code-p3/src/quant_research/validator/e2_effective_n.py
- C:/dev/auto/code-p3/src/quant_research/validator/funnel_power.py
- C:/dev/auto/code-p3/tools/measure_e3.py
- C:/dev/auto/code-p3/tools/measure_e2.py
- C:/dev/auto/code-p3/tools/compute_rho_bar.py
- C:/dev/auto/code-p3/tests/validator/*.py
- C:/dev/auto/code-p3/tests/tools/*.py
- C:/dev/auto/code-p3/docs/decisions.md
- C:/dev/auto/code-p3/docs/operations.md
- C:/dev/auto/code-p3/docs/progress.md
- C:/dev/auto/code-p3/CLAUDE.md
- C:/dev/auto/code-p3/docs/plans/2026-12-18-powerplan-p3c.md
- C:/dev/auto/code-p3/docs/plans/2026-12-18-powerplan-p2.md
- C:/dev/auto/code/docs/plans/2026-12-18-powerplan-p3c.md
- C:/dev/auto/code/docs/plans/2026-12-18-powerplan-p2.md
- C:/dev/auto/code/src/quant_research/validator/paired_harness.py
- C:/dev/auto/code/src/quant_research/validator/e3_decompose.py
- C:/dev/auto/code/src/quant_research/validator/e2_effective_n.py
- C:/dev/auto/code/src/quant_research/validator/funnel_power.py
- C:/dev/auto/code/tools/measure_e3.py
- C:/dev/auto/code/tools/measure_e2.py
- C:/dev/auto/code/tools/compute_rho_bar.py
- C:/dev/auto/code/tests/validator/*.py
- C:/dev/auto/code/tests/tools/*.py
- C:/dev/auto/code/docs/decisions.md
- C:/dev/auto/code/docs/operations.md
- C:/dev/auto/code/docs/progress.md
- C:/dev/auto/code/CLAUDE.md

(main 트리 경로는 ff 병합으로 같은 파일이 들어오는 자리다. `tools/measure_f1b_confirm.py`, `validator/f1b_confirm.py`, 등록 문서, `C:/dev/auto/code-e1`은 범위 밖이고 고치지 않는다.)

## 데이터 변경 범위
- 없음. `C:/dev/qr-data`에는 아무것도 쓰지 않는다. 도구 테스트는 임시 폴더(`--root tmp_path`)만 쓴다.

## 분배
- 구현 에이전트 A: 공용 하네스 + E3(모듈, 도구, 테스트). 먼저 시작한다.
- 구현 에이전트 B: E2(모듈, 도구, ρ̄ 도구, 테스트). 하네스 모듈이 들어온 뒤 시작한다(파일이 겹치지 않는다. `funnel_power.py`의 씨앗 상수 두 줄은 메인 세션이 넣는다).
- `code-reviewer`: 묶음마다 커밋 전 diff. 분해·판정 수식은 메인 세션이 직접 읽는다.
- 동시에 도는 에이전트는 2명 이하. 게이트는 혼자 돌린다.

## 단계
- [x] 1. P2 계획을 보류로 표시한다(`status: blocked`, `blocked_reason: 측정을 구현 뒤로 미룸(사용자 결정 2026-12-18); 8단계부터 다시 승인받는다`). 작업 트리 `git worktree add C:/dev/auto/code-p3 -b p3 main`, `uv sync`. 이 계획을 두 곳에 저장한다.
- [x] 2. 공용 하네스(테스트 먼저).
  - `test_the_shared_harness_row_equals_the_registered_tool_s_arm_a_row`: 작은 시장·씨앗 9에서 판정 필드 동일.
  - `test_a_prior_cost_arm_runs_without_the_calibration_table`: 사전 비용 팔의 S1·S2·S3가 보정표 없이 돈다. 검증기 판정은 보정표를 쓴다.
  - `test_a_residual_selection_arm_selects_by_residual_sr`
  - `test_the_record_hook_does_not_change_the_arm_s_trials_or_n`
  - 행 입출력·메모리 정지·시작 확인의 경계 테스트(기존 도구 테스트와 같은 경우).
- [x] 3. E3(테스트 먼저).
  - `test_e3_seeds_are_75_and_76`, 키 집합 258 + 888, digest 고정.
  - `test_oracle_stage_names_the_first_failed_check`(pass / bar / holdout_h0 / holdout_psr 각 한 건), `test_oracle_passes_is_unchanged`.
  - `test_the_keep_record_leaves_the_decision_fields_unchanged`(기록 켬 대 끔).
  - `test_keep_shares_telescope_to_the_total_loss`: 네 몫의 합 = 1 − t_S / t_O(손계산 예).
  - `test_cost_share_is_undefined_when_the_denominator_is_not_positive`, S의 경계(0.2, 0.5).
  - `test_block_bootstrap_interval_is_deterministic_for_a_seed`.
  - `test_an_unregistered_e3_run_is_refused`(등록 sha 없음, 후보_v1 미정), 시험 씨앗 거부, 부분 설계 보고 거부, 작은 종단 시험과 재개.
- [x] 4. E2(테스트 먼저).
  - `test_e2_seeds_are_73_73_74`, 키 집합, digest 고정(ρ̄가 digest에 든다).
  - `test_the_m_rho_bar_is_expected_max_sr_with_rho`: ρ̄ 0이면 R0 문턱과 같고, ρ̄가 크면 √(1 − ρ̄)배.
  - `test_every_batch_over_the_lower_bar_has_a_verdict`: ρ̄ 0.5에서 R1 문턱 아래·M-ρ 위 배치가 판정을 갖는다. 판정 없는 M-ρ 후보는 보고 거부.
  - 판정 경계: (a) 4/888, 통과 2; (b) 이득 0.03 경계와 McNemar; (c) 3 × 현행 + 2의 경계(현행 0이면 2, 3이면 거부).
  - `test_sensitivity_is_reported_not_judged`.
  - ρ̄ 도구: 합성 research.db(임시)에서 일 단위 정렬, 겹침 59일 쌍 제외·60일 포함, 분할이 다른 쌍 제외, 교차 실행 포함, `mode=ro`로 열고 파일이 바뀌지 않음, 음수 평균은 0으로 자르고 그 사실을 출력.
  - `test_an_unregistered_e2_run_is_refused`(ρ̄ 미정), 시험 씨앗 거부, 부분 설계 보고 거부, 작은 종단 시험과 재개.
- [ ] 5. 묶음마다 `code-reviewer` 리뷰와 반영. 게이트를 그대로 혼자 돌린다. 논리 단위 커밋(하네스 / E3 / E2 / 문서).
- [x] 6. 문서: decisions.md "ADR-083 구현 메모: E3·E2 도구"(해석한 것과 등록 때 정할 것 목록), operations.md(두 도구의 실행 절차 뼈대), CLAUDE.md 지도, progress.
- [ ] 7. main ff 병합 → push → CI 확인. **마지막에** 계획을 닫는다.

## 등록 때 정할 것 (이 계획 밖, 기록만 한다)
- E3: 후보_v1의 값과 환산법(m1a 전 셀 r0 50/258인지, 표현 가능 셀만인지), S에 쓰는 "후보"의 규칙(R0), 자 시장(진짜 SR)을 넣을지, 시험 실행의 시간 증가가 +50 %를 넘으면 E5로 넘기는 판단.
- E2: ρ̄의 값(`compute_rho_bar.py`를 c1·c2에 돌린 결과)과 그 정의의 고정, c1·c2가 유니버스 v1·옛 펀딩 규칙이라는 공개, 등록 전 진단(m4b-off, m2-v4 재계수).
- 공통: 등록 문서, sha 상수, 고정 작업 트리, 실제 데이터 시험 실행(씨앗 9).

## 멈춤 조건
- 동등성 테스트가 통과하지 않음(공용 하네스가 등록된 도구와 다른 행을 냄).
- keep 기록이 판정 필드를 바꿈(ADR-084 결정 2의 전제가 깨짐 → E5 경로를 사용자에게 보고).
- F1b·E1의 digest나 보고서 고정 테스트가 깨짐.
- 같은 게이트 2회 실패. 계획에 없는 설계 결정이 필요함.

## 리스크
- **중복 코드.** 공용 하네스와 등록된 도구가 같은 일을 두 벌로 한다. 동등성 테스트로 묶고, E1 측정이 끝난 뒤 기존 도구를 공용 하네스 위로 옮기는 일을 후속으로 기록한다.
- **잔차 선택 팔의 하네스 동작.** 잔차 SR은 시장 요인 회귀가 필요하다. 합성 시장에서 M1c가 이미 썼던 경로지만(`CampaignConfig.selection_sr`), 짝 도구에서는 처음이다. 2단계 테스트로 먼저 확인한다.
- **keep 기록의 시간.** ADR-084는 +15~25 %를 예상하고 +50 %를 넘으면 E5로 넘긴다. 실제 시간은 등록 전 시험 실행에서만 알 수 있다(이 계획 밖). 작은 시장 테스트에서 평가 횟수만 센다.
- **해석이 들어간 곳.** E3의 팔을 잔차 선택으로 둔 것, E2의 판정 범위를 ρ̄ + 0.1까지 넓힌 것, ρ̄의 "같은 확인 분할" 읽기. 모두 구현 메모에 적고 등록 때 사용자가 확정한다. 도구는 이 값들을 설정 digest에 넣으므로 바꾸면 digest가 바뀐다.
- **일정.** 측정을 모두 뒤로 미뤘으므로 ADR-084 보강 2의 일정표(D+33~35에 v6 등록)는 다시 잡아야 한다. 구현이 끝난 뒤 측정 순서와 함께 ADR 보강으로 고친다.

## 검증
- 게이트 결과(선언된 게이트 그대로)와 CI run id.
- F1b·E1 고정 테스트(digest `bde76410…`, `753d2b78…`, 보고서 글자) 통과, `git diff main -- tools/measure_f1b_confirm.py src/quant_research/validator/f1b_confirm.py`가 비어 있음.
- 두 도구의 `--help`, 작은 종단 시험(임시 폴더), 비등록 실행 거부를 실제로 불러 확인한다.
