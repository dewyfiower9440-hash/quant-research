---
status: in-progress
task: powerplan
---

# powerplan P5c: E7 도구 — 현실 크기 신호 하네스, 팔별 관문, 합성 관문, C1 누출 결함 팔

## Context
사용자 결정(2026-12-18): 구현을 먼저 하고 측정은 모두 마지막에 한다. P4a(v6 코드 C1·A2·A3)는 끝났다(main `ccf9cc8`, CI run 50246564657). ADR-085 결정 3은 그 세 방법이 v6에 들어가려면 **E7**(연 SR 0.5~1의 약한 신호 여러 개를 심은 시장에서 팔별 귀무 관문, 이득 기준, 합성 관문)을 통과해야 한다고 정했다. 지금 하네스는 시장 하나에 z4 신호 하나만 심고, 공용 하네스의 팔은 funnel / F1b와 교차 구간만 표현한다. 이 계획은 E7을 **등록만 하면 돌릴 수 있는 상태**로 만든다. 신호 사양의 숫자 고정, 등록 문서, 강도 적합, 시험 실행, 본 측정은 하지 않는다.

| 순번 | 내용 | 상태 |
|---|---|---|
| P3c | E3·E2 측정 도구 | 끝 |
| P4a | v6 코드: C1, A2, A3 | 끝 |
| **P5c** | E7 도구 | **여기** |
| P4b | 데이터 확장 B1/B2, 등록 전 점검 도구, P1b, 대시보드 차단 2차 | 다음 |
| 측정 | E1 → E3 → E2 → E7 → v6 등록 → v6 캠페인 | 마지막 |

## 사용자 결정 (이 계획의 근거)
- 2026-12-17 ADR-085 결정 3(E7의 목적, 팔 구성 규칙, 신호 사양의 고정 순서, 성공 기준 (a)~(e)), 결정 4(씨앗 81~85 팔별, 86~90 합성 관문), 결정 5(사후 가설 격리), 결정 7(중단 규칙).
- 2026-12-17 ADR-083 "공통"(하네스 v2.1, 귀무별 ≤ 3/888·최종 통과 ≤ 1, 등록 sha 상수, 고정 작업 트리, 키 집합이 모두 있을 때만 판정, 여유 메모리 3,000 MB 정지).
- 2026-12-17 task:powerplan(권장안대로 끝까지), "조건을 완화하는 게 답은 아니다". 2026-12-18 "테스트는 마지막에, 구현 먼저".
- 이 승인은 작업 트리 커밋, main ff 병합, push, CI 확인을 포함한다. 등록·강도 적합·측정·`qr-data` 실행은 포함하지 않는다.

## 조사 결과 (탐색 에이전트, 파일:줄은 main `ccf9cc8`)
- **신호 심기.** `validator/null_pipeline.py:68-108` `SyntheticSpec`은 `alpha` 하나와 `strength` 하나다. `synthetic_returns`(:310-322)는 if / elif 사슬이라 한 시장에 한 종류만 심는다. 데이터 정체성 꼬리표(:585)도 한 쌍이고 이것이 S1 결과 재사용의 열쇠다.
- **입력.** `synthetic_panel`(:517-592)은 프리미엄·펀딩을 가격 **뒤에** 독립 잡음으로 뽑는다(`null_inputs` :450-503, 난수 흐름 `[seed, 1]`). 신호는 가격에만 살 수 있다. 테이커 열은 없다.
- **강도.** `calibrate_strength(alpha, z, ...)`(:221-267)는 700일 오라클의 비용 전 z를 이분법으로 맞춘다. 연 SR 목표와 여러 신호는 지원하지 않는다. 강도 0 유효 조건은 평균 |z| 0.2 이내(:374-384)로, 목표 z 0.69~1.38에는 넓다.
- **오라클.** `oracle_pnl`(:202-218), `funnel_power.oracle_tail`(:773-785), `oracle_stage`(:397-415). 모두 알파 하나를 받는다.
- **공용 하네스** `validator/paired_harness.py`: `ArmSpec`(:414-448)은 `selection_rule`·`selection_sr`·`cost`·`cross_span`만 갖는다. `campaign_config`(:468-484)는 ridge 설정과 `prefixed`를 넘기지 않고, `run_arm`(:487-551)은 교차 공급자가 고정이며 `bundles=`를 넘기지 않는다. `Harness.holdout`(:304-308)과 `judge`(:572-591)는 알파 하나를 받는다.
- **틀.** `validator/e2_effective_n.py` + `tools/measure_e2.py`(설계 키, `settings` / `digest`, 등록 sha 거부 exit 3, `--trial` 씨앗 9, `--check-only`, `--report`, `report_problems`), 정확 McNemar `funnel_power.mcnemar_p`(:943-949), 빠른 시장 fixture(`tests/validator/test_paired_harness.py:65-89`, `SMALL_SHAPES`).
- **씨앗.** `funnel_power.py:1971-1976`: 81..90은 이미 거부 목록에 있다. `E7_SEEDS` 상수는 없다.
- **실행 시간.** 설계 노트의 약 178시간은 F1b 속도 기준이다. E1 시험은 그 2.4~2.6배였다(`docs/measurements/2026-12-18-e1-registration.md:168-178`). 같은 비율이면 약 430시간이다(재지 않은 추정).
- 설계 노트 `C:/dev/auto/working/2026-12-17-design-e7.md`(저장소 밖, c3 결과를 본 뒤 작성): 신호 6개 안, 심는 순서, 강도 환산(연 SR 0.5 / 0.75 / 1.0 = 700일 z 0.69 / 1.04 / 1.38), 적합 512시장 이상.

## 설계

### 1. 여러 신호 심기 (`validator/null_pipeline.py`)
- `Plant(shape, strength)`와 `SyntheticSpec.plants: tuple[Plant, ...] = ()`. **비어 있으면 지금 경로 그대로다**: 같은 씨앗의 수익률·패널·꼬리표가 바이트 단위로 같다(테스트로 고정, 기존 등록 시장과 F1b·E1·E3·E2 digest 불변).
- 모양 6개(이름은 코드 상수, 표현 계열은 주석): 기존 `slow_reversion`, `cross`와 새 `xs_momentum`, `xs_short_reversal`, `funding_tilt`, `premium_tilt`. 창 길이는 상수로 두고 등록 사양이 고른다.
- 심는 순서를 고정한다: 횡단면 기울기는 모두 신호를 심기 전의 귀무 수익률(과 입력)에서 계산해 한 번에 더하고, 자기회귀형(`slow_reversion`)을 마지막에 적용한다. 나열 순서를 바꿔도 같은 시장이다(테스트).
- 입력에 묶인 신호: `plants`에 입력 모양이 있을 때만 입력을 가격보다 먼저 뽑아 수익률에 넘긴다. 입력의 난수 흐름 `[seed, 1]`은 그대로라 같은 씨앗의 입력 값은 바뀌지 않는다(테스트). 합성 시장은 펀딩 현금 흐름을 정산하지 않으므로 `funding_tilt`는 가격 기울기로만 돈이 된다.
- 꼬리표는 `plants`가 있을 때만 심은 목록 전체(정렬)를 싣는다.
- 신호 사이 상관 두 수준(0과 0.5): `SyntheticSpec.plant_corr`(기본 0). 0.5는 횡단면 기울기에 공통 성분을 섞어 만든다. 실제 오라클 손익 상관은 재서 등록 문서에 적는 값이고, 코드는 목표 수준을 받는 손잡이만 둔다.
- 오라클: `plant_oracle_pnl(shape, ...)`(신호별, 지금 `oracle_pnl` 형식)과 `combined_oracle_pnl(plants, weights)`(사전 고정 가중 합).
- 강도 적합: `calibrate_plant(shape, annual_sr, ..., draws)` = 목표 연 SR을 700일 z로 환산(`multiplicity`의 365일 관례)해 지금 이분법을 쓴다. `plant_zero`(강도 0의 평균 z와 구간)와 `planted_check`(모두 심은 시장에서 신호별 z, 결합 z, 쌍별 상관)를 둔다. 한도 숫자(적합 시장 수, 강도 0 한도)는 인자이고 기본값이 없다.

### 2. 공용 하네스의 팔 (`validator/paired_harness.py`)
- `ArmSpec`에 `ridge_alphas`, `model_terms`, `model_choice_n`, `prefixed`, `cross_defect`를 더한다. 모두 기본값이면 `settings()`에 들어가지 않는다(E3·E2 digest 고정 테스트 그대로).
- `campaign_config`가 그 값을 `CampaignConfig`에 넘기고, `run_arm`이 `bundles=`(묶음 레지스트리)와 교차 공급자를 받는다.
- `Harness`가 `plants` 시장을 만들 수 있게 한다(`spec`, `markets`, `holdout`). 기본 호출은 지금과 같은 시장이다.
- **누출 결함 팔**(`cross_defect = "own_span"`): 교차 S3를 다른 창이 아니라 **자기 창의 평가 구간**(선택 구간을 포함)에서 돌린다. 선택에 쓴 데이터로 교차 확인을 하는 결함이다. 하네스 안에서만 쓰는 값이고 `CampaignConfig`에는 들어가지 않는다(러너는 받은 패널을 돌릴 뿐이다).
- 묶음 팔: E7 모듈이 **하네스 전용 묶음**(합성 시장의 신호에 맞춘 재료)을 등록 사양으로 갖고 `bundles=`로 주입한다. `search/prefixed.py`의 `REGISTERED_BUNDLES`는 비어 있는 그대로다.

### 3. E7 모듈과 도구 (`validator/e7_realistic.py`, `tools/measure_e7.py`)
- **사양 틀** `E7Spec`(신호 목록과 강도, 상관 수준, 팔 목록, 팔별 씨앗, 묶음, ridge 설정). 코드 상수 `SPEC: E7Spec | None = None`과 `REGISTRATION_SHA256 = ""`, `SETUP_SHA256 = ""`: 등록 커밋이 채우기 전에는 시험이 아닌 호출이 모두 exit 3이다(E3·E2와 같다).
- **조건**: 약한 신호 조건(상관 0, 0.5)과 z4 단일 신호 대조 조건(지금 하네스의 두 알파).
- **팔**: 기준(funnel), 선택적으로 F1b(E1 결과에 따라 사양이 정한다), A2, A3, C1, C1 누출 결함. 팔 목록은 사양의 값이다.
- **설계 키와 상태**: `signal|<조건>|<팔>|k`, `null|<귀무>|<팔>|<계열>|k`. 상태 폴더 `run/e7-realistic`(팔별 측정)과 `run/e7-combined-<n>`(합성 관문 n차). JSON 행, 끊기면 이어서, 키 집합이 모두 있을 때만 `--report`.
- **판정 함수**(순수, 테스트로 고정):
  - (a) 팔별 귀무 관문: 두 귀무 각각 R0 거짓 후보 ≤ 3/888, 최종 통과 ≤ 1, 기준이 아닌 팔 m개의 합계 ≤ 3 + (m − 1).
  - (b) 이득: 같은 시장 짝에서 기준 대비 C4 통과율 이득 ≥ 0.05(분수 비교), 정확 McNemar 단측 p ≤ 0.05 / m.
  - 누출 결함 팔: 결함으로 생긴 후보가 최종 통과로 하나도 가지 않아야 C1이 산다(아래 "해석").
  - z4 대조: 기준보다 나빠진 팔을 기록에 적는다(판정에는 쓰지 않는다).
  - (c) 합성 관문: 통과한 방안을 모두 켠 구성 하나를 새 씨앗의 두 귀무 888에서 다시 잰다. 실패하면 C1 → A3 → A2 순으로 하나씩 빼고 다음 씨앗으로 다시 잰다(도구의 `combined --round n --arms ...`, 순서와 씨앗 86~90은 코드가 강제한다).
  - (d) 찾는 눈: 합성 실행의 z4 조건에서 회수율 ÷ 같은 문턱 오라클 회수율 ≥ 0.12(`funnel_power.oracle_rates` 재사용).
  - (e) 관문 통과 확률표(진짜 거짓 후보율 0.002 / 0.0045 / 0.0099)와 검정력 표를 만드는 함수(등록 문서용, `brain.power_statement` 재사용).
- **도구 명령**: `--check-only`, `setup`(강도 적합과 확인값을 E7 자신의 setup 파일에 쓴다. 기존 `funnel-power-m4v21.setup.json`은 읽기만), `signal`, `null`, `combined`, `--report`, `--trial`(씨앗 9, 20배치, 상태 폴더 `...-trial`, **통과율을 출력하지 않는다**: 키와 시간만).
- 씨앗: `funnel_power.E7_SEEDS`(팔별 81~85, 합성 86~90의 틀. 세부 배정은 사양이 갖는다). 시험은 등록·예약 씨앗 56..90을 거부한다.
- 실행 중 표준 출력은 키와 시간만 찍는다(정보 차단).

### 해석이 들어간 곳 (구현 메모에 적고 등록 때 사용자가 확정)
- 누출 결함 팔의 정의(자기 창의 평가 구간에서 교차)와 "전부 잡는다" = 그 팔의 최종 통과가 두 귀무에서 0. 후보 수는 보고만 한다.
- 상관 0.5를 만드는 방법(공통 성분 혼합)과 목표 대비 실측의 허용 폭은 등록 문서가 정한다.
- 이득의 분모 = 같은 시장 짝(조건별 신호 시장), 통과 = C4 최종 통과. 약한 신호 조건 두 수준을 합쳐서 판정할지 따로 할지는 사양의 값으로 두고 기본은 "합쳐서 한 번"(Bonferroni의 m이 늘지 않는 쪽).
- 하네스 전용 묶음과 ridge 설정은 합성 시장용 대역이다. v6의 실제 묶음·특징과 같아야 한다는 조건은 등록 문서가 본다.

## 변경 범위
- C:/dev/auto/code-p5/src/quant_research/validator/null_pipeline.py
- C:/dev/auto/code-p5/src/quant_research/validator/funnel_power.py
- C:/dev/auto/code-p5/src/quant_research/validator/paired_harness.py
- C:/dev/auto/code-p5/src/quant_research/validator/e7_realistic.py
- C:/dev/auto/code-p5/tools/measure_e7.py
- C:/dev/auto/code-p5/tests/validator/*.py
- C:/dev/auto/code-p5/tests/tools/*.py
- C:/dev/auto/code-p5/docs/decisions.md
- C:/dev/auto/code-p5/docs/operations.md
- C:/dev/auto/code-p5/docs/progress.md
- C:/dev/auto/code-p5/CLAUDE.md
- C:/dev/auto/code-p5/docs/plans/2026-12-18-powerplan-p5c.md
- C:/dev/auto/code/docs/plans/2026-12-18-powerplan-p5c.md
- C:/dev/auto/code/src/quant_research/validator/null_pipeline.py
- C:/dev/auto/code/src/quant_research/validator/funnel_power.py
- C:/dev/auto/code/src/quant_research/validator/paired_harness.py
- C:/dev/auto/code/src/quant_research/validator/e7_realistic.py
- C:/dev/auto/code/tools/measure_e7.py
- C:/dev/auto/code/tests/validator/*.py
- C:/dev/auto/code/tests/tools/*.py
- C:/dev/auto/code/docs/decisions.md
- C:/dev/auto/code/docs/operations.md
- C:/dev/auto/code/docs/progress.md
- C:/dev/auto/code/CLAUDE.md

(main 트리 경로는 ff 병합으로 같은 파일이 들어오는 자리다. `tools/measure_f1b_confirm.py`, `tools/measure_funnel_power.py`, `tools/measure_e3.py`, `tools/measure_e2.py`, `validator/f1b_confirm.py`, `validator/e3_decompose.py`, `validator/e2_effective_n.py`, `search/`, `tools/compute_rho_bar.py`, 등록 문서, `C:/dev/auto/code-e1`, `C:/dev/auto/code-c3`은 범위 밖이고 고치지 않는다.)

## 데이터 변경 범위
- 없음. `C:/dev/qr-data`에는 아무것도 쓰지 않고 읽지도 않는다. 테스트는 합성 시장과 임시 폴더만 쓰고, 도구의 `main`을 부르는 테스트는 `DATA_ROOT`를 빈 임시 폴더로 먼저 바꾼다(프로젝트 Gotcha).

## 분배
- 세 덩어리가 순서대로 의존한다: 신호 심기 → 하네스 팔 → E7 모듈·도구. 구현 에이전트 한 명이 한 작업 트리에서 차례로 하고, 덩어리마다 `code-reviewer`가 커밋 전 diff를 본다.
- 기존 시장의 바이트 불변, digest 고정, 판정 함수의 경계값은 메인 세션이 직접 읽는다.
- 소스 수정은 Edit/Write 도구만 쓴다(heredoc, 치환 스크립트, `git stash` / `git checkout` 금지를 에이전트에게 명시). 테스트를 먼저 쓰고 구현 전에 실패를 확인해 보고하게 한다.
- 게이트는 혼자 돌린다. Windows와 Linux에서 끝자리가 다를 수 있는 실수 고정은 `pytest.approx(rel=1e-12)`로 쓴다(P4a의 CI 실패).

## 단계
- [x] 1. 작업 트리 `git worktree add C:/dev/auto/code-p5 -b p5 main`, `uv sync`. 이 계획을 두 곳에 저장한다.
- [x] 2. 신호 심기(테스트 먼저).
  - `test_an_empty_plants_market_is_byte_identical_to_the_single_alpha_market`(수익률, 패널, 꼬리표; 기존 두 알파와 none).
  - `test_the_planting_order_does_not_depend_on_the_listing_order`, `test_the_data_tag_lists_every_plant`.
  - 모양별: 심은 시장에서 신호별 오라클의 평균 z가 강도와 함께 커지고 강도 0에서는 0 근처다. 횡단면 기울기의 한 봉 합은 0이다.
  - `test_an_input_plant_keeps_the_inputs_of_the_same_seed`(입력 값 불변), 입력 모양이 없으면 입력 순서도 그대로.
  - `test_calibrate_plant_hits_the_target_annual_sr`(작은 시장, 넓은 허용 폭), z ≤ 0·괄호 실패 거부, `plant_zero`, `planted_check`(쌍별 상관이 `plant_corr`와 함께 커진다).
  - 기존 digest·설정 해시 고정 테스트가 손대지 않고 통과한다.
- [x] 3. 하네스 팔(테스트 먼저).
  - `ArmSpec`의 새 필드가 기본값이면 `settings()`에 없고 E3·E2 digest가 그대로다. 값이 있으면 들어간다.
  - ridge 설정 팔(`model_choice_n="candidates"`의 N이 행에 실린다), 묶음 팔(주입 레지스트리, trial 2건), 결함 팔(교차 trial의 행 수가 자기 창 평가 구간의 것이다), plants 시장의 `holdout` / `judge`.
  - 등록 도구와의 팔 A 동등성 테스트가 그대로 통과한다.
- [x] 4. E7 모듈과 도구(테스트 먼저).
  - 설계 키·`registered_keys`·`settings` / `digest`(틀의 digest 고정), `report_problems`(시험 행, 중복·누락·여분 키, 섞인 출처, 판정 없는 후보).
  - 판정 함수의 경계: 3/888과 4/888, 최종 통과 1과 2, 합계 3 + (m − 1)의 양쪽, 이득 정확히 0.05, p = 0.05 / m의 양쪽, 결함 팔 통과 0과 1, 찾는 눈 정확히 0.12, 합성 관문의 빼는 순서와 씨앗 소진.
  - 도구: 등록 상수가 비면 exit 3, `--trial`은 씨앗 9만(56..90 거부), 시험 출력에 통과율·원인이 없다, 끊긴 뒤 이어 돌리면 끝난 키를 건너뛴다, 여유 메모리 정지, `--check-only`.
  - `uv run pyright tools/measure_e7.py`.
- [x] 5. 덩어리마다 `code-reviewer` 리뷰와 반영. 게이트를 그대로 혼자 돌린다. 논리 단위 커밋(심기 / 하네스 / E7 / 문서).
- [x] 6. 문서: decisions.md "ADR-085 구현 메모: E7 도구"(해석한 것, 등록 때 정할 것), operations.md(절차의 뼈대), CLAUDE.md 지도, progress.
- [ ] 7. main ff 병합 → main 트리 게이트 → push → CI 확인. **마지막에** 계획을 닫는다.

## 등록 때 정할 것 (이 계획 밖, 기록만 한다)
- 신호 사양: 개수(설계 노트 권장 6), 모양별 창, 강도 격자(연 SR 0.5 / 0.75 / 1.0의 배분), 상관 두 수준의 실측값, 적합 시장 수(512 이상 권장)와 강도 0 한도, 신호별 순 SR 공개.
- 팔 구성(E1·E3 결과 뒤), 팔별 씨앗 배정, 하네스 전용 묶음과 ridge 설정, 누출 결함 팔의 정의 확정.
- 실행 시간: 사양 고정 뒤 씨앗 9로 20배치 한 번. 설계 노트의 178시간은 E1 시험 속도로 보면 약 430시간일 수 있다. 팔·조건 수를 줄일지는 그 측정 뒤에 정한다.
- 관문 통과 확률표와 검정력 표를 등록 문서에 넣는다(없으면 등록하지 않는다).

## 멈춤 조건
- `plants`가 비었을 때 기존 시장의 수익률·패널·꼬리표, 설정 v2 해시, F1b·E1·E3·E2 digest 고정 테스트 중 하나라도 변함.
- 입력 모양을 심으려면 같은 씨앗의 입력 값이 바뀌어야 함(→ 입력 모양을 빼는 안을 사용자에게 보고).
- 하네스 팔을 넣으려면 `search/`의 러너나 `CampaignConfig`를 고쳐야 함(범위 밖).
- 같은 게이트 2회 실패. 계획에 없는 설계 결정이 필요함.

## 리스크
- **`null_pipeline.py`는 등록된 모든 측정의 바탕이다.** 빈 `plants`의 바이트 불변을 첫 테스트로 고정하고, 새 경로는 별도 가지로 둔다.
- **약한 신호의 적합 정밀도.** z 0.69는 시장 간 표준편차 약 1.0에 비해 작다. 코드는 시장 수를 인자로 받을 뿐이고, 정밀도는 등록 때 재서 적는다.
- **상관 0.5의 구현**이 목표와 다를 수 있다. 실측값을 등록 문서에 적는 구조로 둔다.
- **실행 시간**이 길다(수백 시간 규모의 추정). 이 계획은 재지 않는다.
- **모든 설계 선택은 c3 결과를 본 뒤의 것**이다(ADR-085와 같다). 신호 크기는 c3 사후 관찰에서 잡은 값이라는 점을 구현 메모에 다시 적는다.

## 검증
- 게이트 결과(선언된 게이트 그대로)와 CI run id.
- `git diff main -- tools/measure_f1b_confirm.py tools/measure_funnel_power.py tools/measure_e3.py tools/measure_e2.py src/quant_research/validator/f1b_confirm.py src/quant_research/validator/e3_decompose.py src/quant_research/validator/e2_effective_n.py src/quant_research/search`가 비어 있음.
- 빈 `plants` 시장의 바이트 불변 테스트, digest 고정 테스트가 수정 없이 통과.
- `uv run pyright tools/measure_e7.py`, `uv run python tools/measure_e7.py --check-only`가 등록 전이라 exit 3.
