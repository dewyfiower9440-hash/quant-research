---
status: in-progress
task: powerplan
---

# powerplan P4b-1: 등록 전 점검 도구(B1), 주간 복기 지표, 정보원 상수, direction_change 배선(ADR-082 보강 1)

## Context
P5c(E7 도구)가 끝났다(main `a4c7c1c`, CI run 50408700317). 남은 구현 묶음 P4b를 조사해 보니 성격이 다른 넷이었고, 사용자가 2026-12-19에 다음과 같이 정했다:
- [1/3] **B1 + 정보원 상수 먼저**(이 계획). B2(시장 수준 열 장치, ⑤ 계열, 하네스 시장 수준 신호)는 다음 계획 P4b-2. dashblock2는 v6 등록 전에 dashboard 저장소에서 따로.
- [2/3] `direction_change`는 **ADR-082 보강 1**대로: 닫힘 = exhausted · absent_with_power · undetermined · 끝남(예산 남김, 셀 전부 은퇴), 정보원 3개 연속 닫힘 → **자동 정지 없이 사람 재검토 표시**, R0 후보가 나오면 연속 집계 0. N 상한 정지(ADR-072 4(a))는 그대로.
- [3/3] 등록 전 점검의 커버리지(C1)는 **이미 있는 패널 캐시 shard만** 읽고, 캐시가 없는 칸은 "보류(exit 3)". ADR-084 결정 6(읽기 전용, 쓰기 0, research.lock 없음, 빌드 없음) 그대로.

이 계획이 끝나면 v6 등록 문서를 도구로 점검할 수 있고, v6 캠페인 틱이 정보원 닫힘을 스스로 계산해 재검토 신호를 낸다. 측정·등록·실데이터 실행은 하지 않는다.

| 순번 | 내용 | 상태 |
|---|---|---|
| P5c | E7 도구 | 끝 |
| **P4b-1** | 등록 전 점검 도구, 주간 복기 지표, 정보원 상수, direction_change | **여기** |
| P4b-2 | B2: 시장 수준 열 장치, ⑤ 계열·공간, 하네스 시장 수준 신호(씨앗 79/80), 결함 유형 코드(편입 여부 그때 질문) | 다음 |
| dashblock2 | dashboard 저장소, v6 새 run 기본 차단 | v6 등록 전 |
| 측정 | E1 → E3 → E2 → E7 → ⑤ → v6 등록 → v6 캠페인 | 마지막 |

## 사용자 결정 (근거)
- 2026-12-17 task:powerplan(권장안대로 끝까지), "조건을 완화하는 게 답은 아니다", 2026-12-18 "테스트는 마지막에, 구현 먼저".
- 2026-12-19 위 [1/3]~[3/3].
- ADR-084 결정 6(C1~C7, decisions.md:2316-2324)과 보강 1(:2426-2433 C2 출력 제한, spot_basis·taker_flow 제외), ADR-082 보강 1 결정 1·3·4(:2047-2071), 보강 2(:2118-2120 시험 불완전), 보강 3(:2374 사용률 분모, :2380-2383 v6 정보원·워밍업 포함 커버리지), ADR-085 A2 ≤ 2 묶음(:2513), A3 등록 설정 ≤ 3(:2521, 구현 메모 :2743).
- 이 승인은 작업 트리 커밋, main ff 병합, push, CI 확인을 포함한다. 실데이터 실행(도구를 `qr-data`에 돌리는 것), 등록, 측정은 포함하지 않는다.

## 조사 결과 (main `a4c7c1c`)
- `brain/decisions.py:158-181` `direction_change`·`CLOSED`(exhausted, absent_with_power), 호출처는 `tests/brain/test_decisions.py:98`뿐. `area_state`(:134-155), `AreaState` Literal.
- `tools/run_campaign.py:787-856` 틱 끝: `area_use(state, prior_s3, config)`(`search/campaign_runner.py:588`)로 `AreaEvidence`를 만들어 부재 장부에 쓴다. 이 자리에 방향 전환을 붙인다. research.db 연결(`research`)이 이미 열려 있다.
- 원형: 저장소 밖 `C:/dev/auto/working/c3watch/c3watch.py:36-59`(`SOURCES` 4묶음, `INCOMPLETE`, `PARTIAL`), :96-106(`last_finished_ns`: fold `<run>:<cell>:%`의 `max(finished_ns)`), :164-181(계열 상태, `ended_budget_left`), :134(사용률 (N − 시작 N)/(상한 − 시작 N)).
- 재사용: `search/pipeline.py:185` `missing_inputs`·`MIN_INPUT_COVERAGE`, `backtest/panel_store.py` `PanelStore.key`, `search/campaign.py:708` `negative_report`·`CauseCode`, `search/multiplicity.py:75` `expected_max_sr`, `brain/power_statement.py`, `campaign_runner.CampaignConfig.identity`, `funnel_power.registered_seed_problem`, `search/prefixed.py:37,137` 묶음 검증, `paired_harness.sha256_file`.
- 정보원 분류는 ADR-073 `Source`(`search/precheck.py:65`, T5·A2 재료용)와 다르다. 이름이 겹치지 않게 `InfoSource`로 둔다.
- `tools/brain_weekly_report.py`: 원인 라벨(:87, no_cross 분리는 P1a), 사용률·정보원 닫힘·직전 캠페인 대조는 없다.

## 설계

### 1. 정보원 상수 (`brain/sources.py`, 새 모듈, 순수)
- `InfoSourceSet`(frozen): `groups: Mapping[str, tuple[str, ...]]`, `incomplete: Mapping[str, str]`, `partial: Mapping[str, str]`, `source_doc`. `source_of(family)`, `digest()`(정렬 JSON sha256, C4 대조용).
- `C3_SOURCES`: ADR-082 보강 1·2의 값(c3watch 원형 그대로, 기록용·테스트 고정). `V6_SOURCES: InfoSourceSet | None = None` — ⑤ 측정과 등록 문서가 채운다(P4b-2 뒤). ADR-084 C4의 "①~③ + ⑤"와 보강 1의 v6 제외(spot_basis·taker_flow)는 그때 반영한다.
- 공간의 모든 계열이 정확히 한 정보원에 속하는지 검사하는 `coverage_problems(families)`.

### 2. direction_change (ADR-082 보강 1)
- `brain/decisions.py`: `SourceState = Literal[...AreaState, "ended"]`, `CLOSED`에 undetermined·ended 추가. 계열 → 정보원 상태 `source_state(family_states, set)`: 시험 불완전 계열은 빼고, 남은 계열이 모두 닫힘이면 닫힘, 남은 계열이 없으면 "제외". `closing_order(sources, closed_at_ns)`.
- `direction_change(...)`의 반환을 `"continue" | "interim_report" | "review" | "stop"`으로: `stop`은 N 상한만, 3개 연속 닫힘은 `review`. 연속 집계는 **마지막 R0 후보 이후에 닫힌 정보원만** 센다(`last_candidate_ns`). 사용률 = (N − 시작 N)/(상한 − 시작 N), 시작 N = 그 캠페인의 prior 합(c3의 494와 같은 정의). 기존 테스트는 바뀐 행동에 맞춰 고친다(ADR-072 4(b)를 대체한다는 기록과 함께).
- `tools/run_campaign.py` 틱 끝(부재 장부 블록 뒤, 같은 "never fatal" 처리): `area_use`로 계열 상태, 모든 사전 등록 그룹이 열렸고 셀이 전부 은퇴했으면 `ended`, 닫힌 시각 = research.db `trial.finished_ns` 최댓값(fold 접두 `<run>:<cell>:`, 이미 열린 연결로 읽기만), 정보원 집합은 `CampaignConfig`에 없으므로 **도구 상수 `SOURCES_BY_SPACE`**(v5 → `C3_SOURCES`, v6 → `V6_SOURCES`, None이면 방향 판정 생략하고 `"direction": "no_source_set"` 출력). 결과는 JSON 한 줄(`direction`, 이유, 닫힌 정보원 목록)과 보고서 한 절. **정보 차단(ADR-082)**: R0 후보가 하나라도 있으면 계열별 표를 내지 않고 "연속 집계 0"만 쓴다.
- 캠페인 identity·설정 해시·N은 바뀌지 않는다(테스트).

### 3. 등록 전 점검 도구 (`search/preregistration.py` 순수 + `tools/preregistration_check.py`)
- 입력: 등록 사양 JSON(`--registration <file>`; 캠페인 인자, 씨앗, 정보원 집합 digest, A2 묶음 id와 내용 해시, ridge 설정 목록, 검정력 진술 값). 예시 파일 `docs/examples/preregistration.example.json`.
- 점검: C1 커버리지 표(계열 × 창 × 분할 × top × 주기, 워밍업 포함, 문턱 0.8; 캐시 shard만 mode=ro로 읽고 없으면 그 칸 "보류"), C2 직전 캠페인 원인 대조(**data_missing·no_cross·infeasible만 출력**, 테스트로 고정), C3 시험 불가 셀 사전 제외(교차 창 conf < 0.8 포함, 부분 시험 표시), C4 정보원 digest = 코드 상수, C5 검정력 진술 필드가 모두 있음(값의 계산은 측정 뒤; 없으면 보류), C6 identity·씨앗(`registered_seed_problem`의 등록 범위와 사양 씨앗 대조)·예약 인자, A2 묶음 ≤ 2와 묶음 내용 해시, A3 ridge 설정 ≤ 3, C7 출력에 SR·후보 셀 키가 없음(출력 키 화이트리스트 테스트).
- 결과: 모두 통과 exit 0, 하나라도 보류/실패 exit 3. 쓰기 0, research.lock 없음, 빌드 없음, catalog/research는 `mode=ro`.
- 테스트는 임시 폴더의 가짜 캐시 shard와 가짜 db만 쓴다(`DATA_ROOT`를 빈 임시 폴더로 먼저).

### 4. 주간 복기 지표 (`tools/brain_weekly_report.py`)
- ADR-084 자기복기(:2244-2246): 사용률(시작 N 기준), 정보원 닫힘 표(2의 함수 재사용, 같은 정보 차단), 시험 불완전 계열 목록, 직전 캠페인 원인 대조(2의 C2 출력 제한과 같은 세 원인만).

## 변경 범위
- C:/dev/auto/code-p4b/src/quant_research/brain/sources.py
- C:/dev/auto/code-p4b/src/quant_research/brain/decisions.py
- C:/dev/auto/code-p4b/src/quant_research/search/preregistration.py
- C:/dev/auto/code-p4b/tools/preregistration_check.py
- C:/dev/auto/code-p4b/tools/run_campaign.py
- C:/dev/auto/code-p4b/tools/brain_weekly_report.py
- C:/dev/auto/code-p4b/tests/brain/*.py
- C:/dev/auto/code-p4b/tests/search/*.py
- C:/dev/auto/code-p4b/tests/tools/*.py
- C:/dev/auto/code-p4b/docs/examples/preregistration.example.json
- C:/dev/auto/code-p4b/docs/decisions.md
- C:/dev/auto/code-p4b/docs/operations.md
- C:/dev/auto/code-p4b/docs/progress.md
- C:/dev/auto/code-p4b/CLAUDE.md
- C:/dev/auto/code-p4b/docs/plans/2026-12-19-powerplan-p4b1.md
- C:/dev/auto/code/docs/plans/2026-12-19-powerplan-p4b1.md
- C:/dev/auto/code/src/quant_research/brain/sources.py
- C:/dev/auto/code/src/quant_research/brain/decisions.py
- C:/dev/auto/code/src/quant_research/search/preregistration.py
- C:/dev/auto/code/tools/preregistration_check.py
- C:/dev/auto/code/tools/run_campaign.py
- C:/dev/auto/code/tools/brain_weekly_report.py
- C:/dev/auto/code/tests/brain/*.py
- C:/dev/auto/code/tests/search/*.py
- C:/dev/auto/code/tests/tools/*.py
- C:/dev/auto/code/docs/examples/preregistration.example.json
- C:/dev/auto/code/docs/decisions.md
- C:/dev/auto/code/docs/operations.md
- C:/dev/auto/code/docs/progress.md
- C:/dev/auto/code/CLAUDE.md

(main 경로는 ff 병합으로 들어오는 자리. `validator/`, 등록 도구들, `search/campaign_runner.py`의 identity, `C:/dev/auto/code-c3`, `code-e1`, `code-f1bconfirm`, `C:/dev/auto/working`, `C:/dev/auto/dashboard`는 범위 밖.)

## 데이터 변경 범위
- 없음. `C:/dev/qr-data`를 읽지도 쓰지도 않는다(도구를 실데이터에 돌리지 않는다). 테스트는 임시 폴더만.

## 분배
- 구현 에이전트 한 명이 작업 트리 `code-p4b`에서 1 → 2 → 3 → 4 순서로, 테스트 먼저(구현 전 실패 확인 보고). 덩어리마다 `code-reviewer`. 소스 수정은 Edit/Write만(heredoc·치환 스크립트·`git stash`/`checkout`/`commit`/`add` 금지).
- `direction_change` 의미 변경과 C2·C7 출력 제한은 메인 세션이 직접 읽는다. 게이트는 혼자, 포그라운드로.

## 단계
- [x] 1. `git worktree add C:/dev/auto/code-p4b -b p4b main`, `uv sync`. 계획을 두 곳에 저장.
- [x] 2. 정보원 상수(테스트 먼저): c3 값 고정, `source_of`, digest 안정성, `coverage_problems`(c3 v5 공간 계열이 모두 한 정보원에 속함), `V6_SOURCES is None`.
- [x] 3. direction_change(테스트 먼저): 닫힘 네 상태 각각, 시험 불완전 제외·전부 불완전인 정보원 제외, 3개 연속 → `review`(정지 아님), N 상한 → `stop`, 후보 뒤 리셋, 사용률 경계(정확히 50 %), 틱 배선(가짜 상태·db로 JSON 줄, 후보 있으면 계열 표 없음, 정보원 집합 없음 → `no_source_set`, 오류가 틱을 죽이지 않음), identity 불변.
- [x] 4. 등록 전 점검 도구(테스트 먼저): C1 캐시 있음/없음(보류)·워밍업 포함·0.8 경계, C2 성과형 원인 미출력, C3, C4 digest 불일치, C5 필드 누락 → 보류, C6 씨앗·identity, A2 3묶음·해시 불일치, A3 4설정, C7 출력 키, 쓰기 0(임시 폴더 파일 목록 불변), exit 0/3. `uv run pyright tools/preregistration_check.py`.
- [x] 5. 주간 복기 지표(테스트 먼저). `uv run pyright tools/brain_weekly_report.py tools/run_campaign.py`.
- [x] 6. 덩어리마다 리뷰·반영, 게이트(그대로, 혼자), 논리 단위 커밋.
- [x] 7. 문서: decisions.md(ADR-082 보강 1 채택으로 ADR-072 4(b) 대체 기록 — 2026-12-19 사용자 결정, c3 결과를 본 뒤; ADR-084 결정 6 구현 메모와 해석), operations.md(도구 사용법, 방향 전환 신호를 받았을 때의 절차), CLAUDE.md 지도, progress.
- [ ] 8. main ff 병합 → main 게이트 → push → CI. 계획은 마지막에 닫는다.

## 해석이 들어간 곳 (구현 메모에 적는다)
- "끝남"을 `AreaState`가 아닌 정보원 단계의 상태로 둔다(부재 장부의 상태 집합은 그대로).
- 시작 N = 캠페인 prior 합. v6 상한·중간 보고 비율은 등록 사양 값.
- 정보원 집합을 identity에 넣지 않고 도구 상수로 둔다(c3 재개 거부를 만들지 않기 위해). 등록 점검 C4가 대조한다.
- C5는 "필드가 있음"만 본다. 숫자의 옳음은 측정 결과와 등록 리뷰가 본다.

## 멈춤 조건
- 배선에 `CampaignConfig.identity`나 러너 판정 변경이 필요함. 기존 등록 digest·설정 해시 테스트가 변함.
- 캐시 shard 키를 도구가 재현할 수 없음(→ 보고 후 질문).
- 같은 게이트 2회 실패. 계획에 없는 설계 결정.

## 리스크
- `direction_change` 의미 변경은 c3 고정 트리에는 영향이 없다(그 트리는 고치지 않음). main의 c3 재개는 없다(c3 종료).
- C1 캐시 shard 재현이 어긋나면 커버리지가 전부 "보류"가 된다 — 그 경우 측정은 사용자 승인 실행으로 넘긴다.
- 이 결정들은 c3 결과를 본 뒤의 것이다(공개 기록).

## 검증
- 게이트(선언 그대로), CI run id.
- `git diff main -- src/quant_research/validator src/quant_research/search/campaign_runner.py tools/measure_*.py` 비어 있음.
- `uv run python tools/preregistration_check.py --help`, 예시 사양을 임시 DATA_ROOT로 돌리면 캐시 없음 → exit 3(테스트로).
