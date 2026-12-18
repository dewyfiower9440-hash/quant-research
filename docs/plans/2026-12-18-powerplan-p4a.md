---
status: in-progress
task: powerplan
---

# powerplan P4a: v6 코드 — C1(교차 확인 구간 확장), A2(사전 고정 복합), A3(고정 계수 ridge)

## Context
사용자 결정(2026-12-18): 구현을 먼저 하고 측정은 모두 마지막에 한다. P3c(E3·E2 도구)는 끝났다(main `5f3e923`, CI run 50201759578). 다음은 ADR-085가 v6 후보로 둔 세 방법의 **코드**다. 세 방법 모두 E7(P5c)의 팔별 귀무 관문과 결합 관문을 통과해야 v6에 들어가므로, 이 계획은 **기본값에서는 아무것도 바뀌지 않는 스위치**로 만든다. 등록, 측정, 실제 데이터 실행은 하지 않는다.

| 순번 | 내용 | 상태 |
|---|---|---|
| P3c | E3·E2 측정 도구 | 끝 |
| **P4a** | v6 코드: C1, A2, A3 | **여기** |
| P5c | E7 도구(팔별 관문, 결합 관문, C1 누출 결함 팔) | 다음 |
| P4b | 데이터 확장 B1/B2, 등록 전 점검 도구, P1b, 대시보드 차단 2차 | 그다음 |
| 측정 | E1 → E3 → E2 → E7 → v6 등록 → v6 캠페인 | 마지막 |

## 사용자 결정 (이 계획의 근거)
- 2026-12-17 ADR-085 결정 2(A2, A3, C1의 정의와 지금 고정한 것), 결정 3(E7 관문), 결정 5(재료·가중·특징·설정은 c3 수치로 정하지 않는다).
- 2026-12-17 task:powerplan(권장안대로 끝까지), "조건을 완화하는 게 답은 아니다".
- 2026-12-18 "테스트는 마지막에, 구현 먼저 시작한다."
- 이 승인은 작업 트리 커밋, main ff 병합, push, CI 확인을 포함한다. 등록·측정·`qr-data` 실행은 포함하지 않는다.

## 조사 결과 (탐색 에이전트 2명, 파일:줄은 main `5f3e923`)
- **C1** (decisions.md:2524-2532): 선택과 자기 확인 S3는 그대로, 교차 S3의 패널만 다른 창의 평가 구간 전체로 넓힌다. 판정 단위는 명세 하나, N은 배치당 +2, 자기·교차 SR > 0, 검증기는 그대로. 새 등록이 필요하고 E7에 누출 결함 팔을 넣는다.
  - 교차 분할을 고르는 곳은 한 줄이다: `search/campaign_runner.py:947` `_selection, other_confirmation = panels(other)`. `cross_confirm`(:586-637)은 받은 패널을 그대로 평가하고 `days = len(joined)`를 돌려주므로 문턱 `expected_max_sr(n, 1/x.days)`(:967, :999)은 일수를 따라간다.
  - 평가 구간 전체 = `slice_panel(panel, sel_from, end - tf, warmup_ns=min(sel_from - first, cap))`(`split_bounds` :674-694, `split_window` :640-657). 워밍업은 창의 첫 3개월에서 나온다.
  - 정체성에서 기본값을 빼는 관례: `CampaignConfig.identity()`(:185-213, `selection_rule`·`universe`·`harness_recovery`).
  - `tools/run_campaign.py:556-561`은 보고용 `pooled_days`를 확인 분할 길이로 계산한다. C1에서는 셀의 창마다 다르다.
- **A2** (decisions.md:2510-2516): 서로 다른 정보원의 신호를 결과 전에 고정한 가중으로 합친다. 묶음 하나가 시험 하나, v6에서 2개 이하, 재료·가중을 바꾸면 새 trial, T5 경로는 바꾸지 않는다.
  - `strategy/spec.py:100-107` `Combiner.kind`는 equal / inv_vol / ridge뿐이다. **고정 가중 방식이 없다.** `search/combine.py:75` `causal_weights`, `:32` `check_combiner`.
  - 조합 spec 하나를 셀의 판정으로 돌리는 경로는 F1b가 이미 쓴다: `search/f1b.py:92` `f1b_spec`, `:182` S3 실행, `campaign_runner.py:963` `cross_confirm(spec=...)`, 한 배치 뒤 셀 은퇴 `campaign.py:393`.
  - 정보원 검사는 `search/precheck.py:173` `_source_problem`(`Source` :65)에만 있다.
- **A3** (decisions.md:2517-2522): numpy ridge, 계수 고정 형태만, 설정 하나가 시험 하나, 등록 설정 3개 이하. 하이퍼파라미터를 선택 구간에서 고르면 고른 후보 수만큼 N에 더한다.
  - 계수는 이미 spec의 숫자다(`strategy/templates.py:388` `build_model`, `canonical.py:57-86`). 검증기는 아무것도 다시 맞추지 않는다.
  - `search/model_cells.py:33` `RIDGE_ALPHAS = (1, 10, 100)`: 세 점이 S2에서 겨루고 최선이 S3로 간다(`campaign_runner.py:743-766`). **그 선택은 N에 세지 않는다**(`_judged` :317). ADR-085와 어긋난다.
  - 특징 목록은 `templates.py:115` `CONSTITUENTS` 7개 + `:127` `AUX_TERMS` 6개로 박혀 있다.

## 설계 (세 방법 모두 기본값에서 기존 동작·기존 정체성·기존 spec 해시가 그대로다)

### C1: `CampaignConfig.cross_span`
- `cross_span: Literal["confirmation", "evaluation"] = "confirmation"`. `__post_init__`에서 검증하고, 기본값이면 `identity()`에서 뺀다(c1·c2·c3 재개가 그대로다). 값이 다르면 재개를 거부한다(기존 정체성 비교).
- `evaluation_span(panel, window, rule)`을 `split_window` 옆에 둔다(`split_bounds`의 `sel_from`·`end` 사용).
- `run_campaign` / `run_batch` / `with_cross`에 `cross_panels: Callable[[Cell], Panel] | None`을 더한다. `cross_span == "evaluation"`이면 :947-948(결측 검사 포함)에서 이것을 쓴다. `PanelProvider`의 2-튜플 계약은 그대로 둔다. `cross_span == "evaluation"`인데 `cross_panels`가 없으면 시작을 거부한다.
- 풀링 식, N 집계(+2), 분류, 검증기 제출은 손대지 않는다.
- `tools/run_campaign.py`: `--cross-span`, 다른 창의 평가 구간을 주는 공급자, 보고용 `pooled_days`·검정력을 셀의 창별로 계산.
- `validator/paired_harness.py`: `ArmSpec.cross_span`(기본 "confirmation"), `Markets`가 평가 구간 패널을 갖고 `run_arm`이 넘긴다. E3·E2의 설정 digest와 F1b·E1 고정은 변하지 않아야 한다.
- 창 경계 purge: 두 창은 23개월 떨어져 있어 필요 없다는 설계 메모의 읽기를 구현 메모에 적고, 코드는 purge를 넣지 않는다(등록 때 확정).

### A2: 고정 가중 결합과 사전 등록 묶음
- `Combiner(kind="fixed", weights: tuple[float, ...])`. `check_combiner`: 재료 수와 같은 개수, 모두 양수, 합 1(허용 오차 고정). `causal_weights`에 가지 추가. 정규형에는 값이 있을 때만 들어가므로 기존 spec 해시는 그대로다(테스트로 고정).
- 새 모듈 `search/prefixed.py`(순수):
  - `PrefixedBundle(id, components, sources, combiner, timeframe, top_m, source_doc)`. 검사: 재료 2개 이상, 정보원이 모두 다름(`precheck`의 `Source`·`_source_problem` 재사용), `source_doc`(c3 전 문서의 줄) 필수.
  - `REGISTERED_BUNDLES: tuple[PrefixedBundle, ...] = ()`. **이 계획에서는 비워 둔다.** 2개를 넘으면 import 시점에 거부한다.
  - `bundle_spec(bundle)` = `combination(..., family="t5")`.
- 캠페인 연결: `selection_rule`에 `"prefixed"`를 더하지 않고, 셀 계열 `a2.<id>`를 둔다. 그 셀의 배치는 F1b 가지와 같은 모양으로 묶음 spec 하나를 S3(자기) + 교차로 돌리고 N +2, 한 배치 뒤 은퇴한다. 자격 단계·상관 관문·결합 방식 고르기는 없다. 밴딧 보상용 추가 실행은 하지 않는다.
- `CampaignConfig.prefixed: tuple[str, ...] = ()`(묶음 id, 기본값이면 정체성에서 뺀다). 등록되지 않은 id는 거부한다.
- R0를 넘은 뒤의 질의는 ADR-073 결정 5 그대로다(기존 `submit_candidate(kind="precheck")` 경로, 이 계획에서 제출 도구는 만들지 않는다).

### A3: ridge 설정의 사전 고정과 N 집계
- `CampaignConfig.ridge_alphas: tuple[float, ...] = (1.0, 10.0, 100.0)`(기본값이면 정체성에서 뺀다).
- `CampaignConfig.model_choice_n: Literal["s3", "candidates"] = "s3"`. "candidates"이면 ridge 배치에서 겨룬 점이 2개 이상일 때 그 수를 N에 더한다(`BatchSummary.choice_n`, `_judged`·`pooled_n`이 읽는다). 점이 하나면 더하지 않는다.
- `CampaignConfig.model_terms: tuple[str, ...] | None = None`: ridge 셀의 특징 부분집합(`CONSTITUENTS`·`AUX_TERMS`의 이름만 허용). None이면 지금의 13개.
- 등록 설정 3개 이하라는 한도는 등록 문서와 등록 전 점검 도구(P4b)가 본다. 이 계획은 한 캠페인 설정이 한 ridge 설정을 갖게 할 뿐이다.
- 적합, spec 인코딩, 검증기 경로는 그대로다. 새 의존성 없음.

### 해석이 들어간 곳 (구현 메모에 적고 등록 때 사용자가 확정)
- A3의 "고른 후보 수만큼 더한다"를 **겨룬 점의 수 전부**로 읽는다(예: α 3개면 +3). "후보 수 − 1"보다 엄격한 쪽이다.
- A2 묶음을 캠페인 셀로 돌린다(별도 도구가 아니다). 묶음의 창·시간틀은 묶음 정의가 갖는다.
- C1에서 F1b의 희석 판정과 잔차 β는 지금 식 그대로 둔다(교차 구간이 길어지면 β가 달라진다는 사실만 적는다).

## 변경 범위
- C:/dev/auto/code-p4/src/quant_research/search/campaign.py
- C:/dev/auto/code-p4/src/quant_research/search/campaign_runner.py
- C:/dev/auto/code-p4/src/quant_research/search/prefixed.py
- C:/dev/auto/code-p4/src/quant_research/search/combine.py
- C:/dev/auto/code-p4/src/quant_research/search/model_cells.py
- C:/dev/auto/code-p4/src/quant_research/strategy/spec.py
- C:/dev/auto/code-p4/src/quant_research/strategy/s0.py
- C:/dev/auto/code-p4/src/quant_research/strategy/canonical.py
- C:/dev/auto/code-p4/src/quant_research/strategy/templates.py
- C:/dev/auto/code-p4/src/quant_research/strategy/space.py
- C:/dev/auto/code-p4/src/quant_research/backtest/composite.py
- C:/dev/auto/code-p4/src/quant_research/validator/paired_harness.py
- C:/dev/auto/code-p4/tools/run_campaign.py
- C:/dev/auto/code-p4/tests/search/*.py
- C:/dev/auto/code-p4/tests/strategy/*.py
- C:/dev/auto/code-p4/tests/backtest/*.py
- C:/dev/auto/code-p4/tests/validator/*.py
- C:/dev/auto/code-p4/docs/decisions.md
- C:/dev/auto/code-p4/docs/operations.md
- C:/dev/auto/code-p4/docs/progress.md
- C:/dev/auto/code-p4/CLAUDE.md
- C:/dev/auto/code-p4/docs/plans/2026-12-18-powerplan-p4a.md
- C:/dev/auto/code/docs/plans/2026-12-18-powerplan-p4a.md
- C:/dev/auto/code/src/quant_research/search/campaign.py
- C:/dev/auto/code/src/quant_research/search/campaign_runner.py
- C:/dev/auto/code/src/quant_research/search/prefixed.py
- C:/dev/auto/code/src/quant_research/search/combine.py
- C:/dev/auto/code/src/quant_research/search/model_cells.py
- C:/dev/auto/code/src/quant_research/strategy/spec.py
- C:/dev/auto/code/src/quant_research/strategy/s0.py
- C:/dev/auto/code/src/quant_research/strategy/canonical.py
- C:/dev/auto/code/src/quant_research/strategy/templates.py
- C:/dev/auto/code/src/quant_research/strategy/space.py
- C:/dev/auto/code/src/quant_research/backtest/composite.py
- C:/dev/auto/code/src/quant_research/validator/paired_harness.py
- C:/dev/auto/code/tools/run_campaign.py
- C:/dev/auto/code/tests/search/*.py
- C:/dev/auto/code/tests/strategy/*.py
- C:/dev/auto/code/tests/backtest/*.py
- C:/dev/auto/code/tests/validator/*.py
- C:/dev/auto/code/docs/decisions.md
- C:/dev/auto/code/docs/operations.md
- C:/dev/auto/code/docs/progress.md
- C:/dev/auto/code/CLAUDE.md

(main 트리 경로는 ff 병합으로 같은 파일이 들어오는 자리다. `tools/measure_f1b_confirm.py`, `validator/f1b_confirm.py`, `validator/e3_decompose.py`, `validator/e2_effective_n.py`, 등록 문서, `C:/dev/auto/code-e1`, `C:/dev/auto/code-c3`은 범위 밖이고 고치지 않는다.)

## 데이터 변경 범위
- 없음. `C:/dev/qr-data`에는 아무것도 쓰지 않고 읽지도 않는다. 테스트는 합성 패널과 임시 폴더만 쓴다.

## 분배
- 세 방법이 모두 `campaign_runner.py`·`campaign.py`를 고치므로 **한 작업 트리에서 차례로** 한다: C1 → A2 → A3. 구현 에이전트 한 명이 이어서 하고, 방법마다 `code-reviewer`가 커밋 전 diff를 본다.
- 정체성·N 집계·문턱 식이 바뀌지 않았는지는 메인 세션이 직접 읽는다.
- 소스 수정은 Edit/Write 도구만 쓴다(에이전트에게 다시 명시하고, heredoc·치환 스크립트·`git stash`를 금지한다).
- 게이트는 혼자 돌린다.

## 단계
- [x] 1. 작업 트리 `git worktree add C:/dev/auto/code-p4 -b p4 main`, `uv sync`. 이 계획을 두 곳에 저장한다.
- [x] 2. C1(테스트 먼저).
  - `test_cross_span_is_in_the_identity_only_when_set`, `test_a_resume_with_another_cross_span_is_refused`.
  - `test_evaluation_span_runs_from_the_selection_start_to_the_window_end`(경계와 워밍업).
  - `test_the_cross_s3_covers_the_other_windows_evaluation_span`: 교차 trial의 구간, `pooled_days`가 늘어남, 문턱이 `expected_max_sr(n, 1/days)`와 같음.
  - `test_n_is_still_two_per_batch_under_the_evaluation_span`, 자기 S3·선택·검증기 제출이 변하지 않음.
  - `test_the_evaluation_span_without_a_cross_provider_is_refused`, 교차 결측이 넓어진 구간에서 `cross_missing`으로 기록됨.
  - 도구: `--cross-span` 전달, 창별 `pooled_days` 보고.
  - 하네스: `ArmSpec.cross_span` 기본값에서 E3·E2 digest와 동등성 테스트가 그대로.
- [x] 3. A2(테스트 먼저).
  - `test_a_fixed_combiner_needs_one_positive_weight_per_component_summing_to_one`(개수 불일치, 0·음수, 합 ≠ 1).
  - `test_fixed_weights_are_applied_every_day`, `test_existing_spec_hashes_are_unchanged`(equal / inv_vol / ridge / 일반 spec).
  - `test_a_bundle_needs_different_sources_and_a_source_line`, `test_more_than_two_registered_bundles_are_refused`, `test_no_bundle_is_registered`.
  - `test_a_prefixed_cell_runs_one_spec_as_own_and_cross_s3_and_retires`: N +2, 자격·상관 단계 없음, 추가 실행 없음.
  - `test_an_unregistered_bundle_id_is_refused`, `test_prefixed_is_in_the_identity_only_when_set`.
  - 검증기: 고정 가중 조합이 outbox 경로로 holdout에서 다시 돈다(`tests/validator/test_composite_process.py`의 형태).
- [x] 4. A3(테스트 먼저).
  - `test_ridge_alphas_default_keeps_the_identity_and_the_three_points`.
  - `test_a_single_alpha_runs_one_point_and_adds_nothing_to_n`.
  - `test_candidates_rule_adds_the_number_of_compared_points_to_n`(α 3개 → +3, 문턱이 그 N으로 계산됨), `test_the_s3_rule_counts_as_before`.
  - `test_model_terms_restricts_the_features_and_rejects_unknown_names`, None이면 기존 13개와 같은 spec.
  - 정체성: 세 필드 모두 기본값이면 빠지고 값이 있으면 들어간다.
- [x] 5. 방법마다 `code-reviewer` 리뷰와 반영. 게이트를 그대로 혼자 돌린다. 논리 단위 커밋(C1 / A2 / A3 / 문서).
- [x] 6. 문서: decisions.md "ADR-085 구현 메모: C1·A2·A3"(해석한 것, 등록 때 정할 것), operations.md(`run_campaign.py`의 새 옵션), CLAUDE.md 지도, progress.
- [ ] 7. main ff 병합 → push → CI 확인. **마지막에** 계획을 닫는다.

## 등록 때 정할 것 (이 계획 밖, 기록만 한다)
- C1: 창 경계 purge가 필요 없다는 읽기의 확정, 1h 셀의 워밍업 상한(1,200봉 < 90일), 캠페인 메모리(교차 패널이 w1에서 약 3배), E2의 M-ρ가 창별 일수 두 가지를 다루는 법, 누출 결함 팔의 정의(P5c).
- A2: 묶음 2개 이하의 재료·정보원·가중·창·시간틀과 각 선택의 c3 전 문서 근거.
- A3: 특징 목록, α(하나로 고정할지 세 개를 두고 N을 낼지), 등록 설정 3개 이하의 구성.
- 공통: E1 결과에 따라 비교 기준이 funnel인지 F1b인지.

## 멈춤 조건
- 기본값에서 기존 캠페인 정체성, 기존 spec 해시, F1b·E1·E3·E2 digest 고정 테스트 중 하나라도 변함.
- C1이 풀링 식·N 집계·분류를 고치지 않고는 구현되지 않음.
- A2 셀 계열이 `Cell` 형식이나 기존 그룹 정의를 바꾸지 않고는 들어가지 않음(→ 대안을 사용자에게 보고).
- 같은 게이트 2회 실패. 계획에 없는 설계 결정이 필요함.

## 리스크
- **세 방법이 같은 파일을 고친다.** 차례로 하고 방법마다 리뷰·커밋한다.
- **하네스 변경이 등록 전 도구(E3·E2)에 닿는다.** digest 고정 테스트와 동등성 테스트로 지킨다. 등록된 F1b·E1 도구는 공용 하네스를 쓰지 않으므로 닿지 않는다.
- **C1의 실제 일수(793 / 1,155)와 메모리**는 실제 패널에서만 알 수 있다(이 계획 밖). 합성 패널에서는 비율만 확인한다.
- **A3의 N 읽기**가 엄격한 쪽이라 α 3개 설정의 문턱이 올라간다. 등록 때 α 하나로 고정하면 영향이 없다.
- **일정.** ADR-084 보강 2의 일정표는 구현이 끝난 뒤 다시 잡는다.

## 검증
- 게이트 결과(선언된 게이트 그대로)와 CI run id.
- `git diff main -- tools/measure_f1b_confirm.py src/quant_research/validator/f1b_confirm.py src/quant_research/validator/e3_decompose.py src/quant_research/validator/e2_effective_n.py`가 비어 있음.
- 기본 설정의 `CampaignConfig.identity()`가 main과 같은 값임을 테스트로 고정.
- `uv run pyright tools/run_campaign.py`, `tools/run_campaign.py --help`에 새 옵션이 보임.
