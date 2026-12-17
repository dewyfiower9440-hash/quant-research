---
status: in-progress
task: powerplan
---

# powerplan P1a: 코드 묶음 A의 안전 항목 (질의 관문, 씨앗 거부, identity, no_cross 기록, 메모리 정지)

## Context
ADR-084 코드 묶음 A(ADR-085·ADR-084 보강 2에서 D+1~D+3)는 v6 전에 코드로 지켜야 할 규칙들이다. 지금은 사람이 손으로 지키고 있다.
- 검증기 질의는 예약 작업을 꺼 둔 것만으로 막고 있다.
- 등록 씨앗 71~90은 문서에만 있다.
- `--harness-recovery`는 identity 밖이다.

탐색 결과 묶음 A는 성격이 다른 세 덩어리로 나뉜다. 이 계획은 **첫 덩어리(P1a)**만 다룬다. 다음 실험 E1 전에 필요한 것과, 서로 독립인 안전 항목이다.

## 사용자 결정 (이 계획의 근거)
- 2026-12-17 task:powerplan: 검정력 계획을 권장안대로 끝까지 진행한다(ADR-085). 코드 묶음 A는 그 첫 코드 단계다.
- 이 승인은 작업 트리 커밋, main ff 병합, push, CI 확인을 포함한다.

## 범위를 나눈 이유 (ADR-084 일정과의 차이를 공개)

| 덩어리 | 항목 | 언제 | 이유 |
|---|---|---|---|
| **P1a(이 계획)** | A 질의 관문, B 씨앗 56~90 거부, C harness_recovery identity, E no_cross 기록, H 측정 도구 메모리 정지, J 잔차 None N 산입(테스트와 사실 기록) | 지금 | 서로 독립이고, E1·E3 실행 전에 필요하다 |
| P1b(다음 계획) | D 정보원 상수, F `direction_change` 연결(CLOSED 정의 포함) | E1 측정 중 설계, E1 뒤 게이트 날 | F는 "발동 시 무엇을 하나", "닫힌 시각", "v6 정보원 목록"의 설계 결정이 필요하다. D가 F의 선행이다 |
| P3에 포함 | G E3 keep 기록, I 오라클 실패 단계 | E3 도구를 만들 때 | 어느 도구에 넣을지가 E3 도구 설계에 달려 있다(`measure_funnel_power` 또는 F1b 형식의 새 도구) |

- 묶음 A의 모든 항목은 그것을 쓰는 단계 전에 끝난다.
- "D+1~D+3에 한 번에"라는 일정표와 다른 점은 progress에 적는다. ADR의 요구 내용은 바꾸지 않는다.

## 조사 결과 (탐색 에이전트 2명, 파일:줄은 main `55834d2` 기준)

### A. 질의 관문
- 요구: "승인 파일 없으면 exit 3, submission 0, access 0, 테스트로 고정"(decisions.md:2229). ADR-082 결정 2의 재개 조건 5는 "대기 요청이 결정한 수·순서와 일치"다.
- 승인 파일의 이름·위치·내용은 어느 문서에도 정해져 있지 않다. 설계 결정이 필요하다.
- 코드: `tools/run_validator.py`의 거부 경로는 `refuse()` :111-115다(잠금 해제, exit 3). `ValidatorStore.open`은 :130이다. 관문은 그 앞에 와야 한다. `--check-calibration`(:85-96)은 재개 조건 6이라 막으면 안 된다.
- 테스트 `tests/validator/test_run_validator_tool.py`: exit 0을 기대하는 네 테스트에 승인 파일이 필요해진다.

### B. 씨앗
- `funnel_power.py:1955`는 `REGISTERED_SEEDS = frozenset(range(56, 71))`이다. `trial_seed_problem` :1967-1977의 문구는 "56..70"이다.
- 검사가 없는 도구: `tools/run_null_pipeline.py`, `tools/run_null_v2.py`, `tools/measure_combined_null.py`.
- 예외: `tools/brain_replay.py`는 끝난 등록 측정을 재생한다. 거부하면 안 된다.
- `tools/precheck_ingredients.py:65`의 `SYNTHETIC_SEEDS = {"w1": 73, "w2": 74}`가 E2 등록 씨앗과 숫자가 겹친다. 생성기가 달라 같은 시장은 아니다.
- 테스트 `tests/validator/test_registered_seeds.py`: 범위 단언 두 곳을 바꾼다.

### C. harness_recovery
- `campaign_runner.py:118-201`의 `CampaignConfig`에 필드가 없다. `identity()`는 기본값 필드를 빼는 방식이다.
- `tools/run_campaign.py`: `campaign_config` :135-162, 재개 거부 :397-416(exit 1), `resume_hint` :117-124.
- c3가 저장한 identity에는 recovery가 없다. recovery를 넣으면 c3 재개가 거부된다. c3는 이미 닫혔다(ADR-082 보강 4 (d)).
- 테스트 `tests/search/test_run_campaign_tool.py::test_c2_settings_still_resume`이 c2 재개를 고정한다.

### E. no_cross
- `campaign.py`: `_combined_gap` :169-179가 하위 사유를 그때그때 계산한다. history 항목(:354)에는 저장하지 않는다. `negative_report` :618-637은 원인만 센다.
- no_cross의 기원은 `campaign_runner.with_cross` :929-951에서 넷이다. 그중 "다른 창 데이터 없음"(:936-937)이 구조적 "시험 불완전"이다. 지금 history로는 구분할 수 없다.
- history 항목에 키를 더해도 `from_json`(:413)은 그대로 읽는다. 재개 비교(`resumable`)는 history를 보지 않는다.
- 새 `CauseCode`를 만들면 `classify`·전이·N 회계가 바뀐다. 하위 사유를 원인 옆에 기록하는 쪽이 판정을 바꾸지 않는다.

### H. 메모리 정지
- 요구: "여유 메모리 3,000 MB 미만이면 멈춘다"(ADR-083 공통).
- `tools/measure_funnel_power.py:1064`는 `gate=lambda: (True, "")`다. 캠페인 gate로 막으면 :1073에서 exit 1이 되고 반복 하나를 버린다.
- 본보기: `tools/measure_f1b_confirm.py`의 `free_mb` :127-130, `guard` :542-546(exit 3), `f1b_confirm.MIN_FREE_MB` = 3,000.

### J. 잔차 SR None
- `_judged`(`campaign_runner.py:305-316`)는 `s3_sr is not None`으로 센다. S3가 돌았어도 판정 SR이 None이면 N에 들어가지 않는다.
- 상태 파일 재계수(2026-12-17, 읽기 전용): "S3 trial은 있는데 판정 SR이 None"인 배치는 c1에 1건, c2·c3에 0건이다. 교차 쪽은 모두 0건이다.
- 규칙을 "trial이 있으면 센다"로 바꾸면 이어 세는 N이 738에서 739로 바뀐다. ADR-085가 738로 적었으므로 **이 계획에서는 규칙을 바꾸지 않는다.**

## 설계 결정 (권장안)

### A. 승인 파일
- 위치: `qr-data/run/validator-approval.json`. 사용자가 쓴다. 도구는 만들지도 지우지도 않는다.
- 내용: `{"rule_hash": "<전체 해시>", "request_ids": [..], "decision": "<근거 ADR·문서>", "approved_by": "user", "approved_at": "<ISO 시각>"}`
- 규칙(순수 함수 `validator.process.approval_problem(approval, pending_ids, rule_hash) -> str | None`)
  - 대기 요청이 0건이면 승인 없이 지금처럼 진행한다(exit 0, 판정 없음).
  - 대기 요청이 1건 이상이면 승인 파일이 있어야 한다. 그리고 `rule_hash`가 현재 `DecisionRule` 해시와 같아야 하고, `request_ids`가 대기 요청 id 목록과 **정확히 같아야** 한다(제출 순).
  - 하나라도 어긋나면 `refuse()`로 exit 3이다. validator.db는 열지 않는다.
  - 승인은 요청 id에 묶인다. 그래서 판정이 끝나면 같은 파일로는 새 요청을 판정할 수 없다(자동 소진).
- 보조: `--approval-template`은 대기 요청 id와 현재 rule hash를 JSON으로 stdout에 찍기만 한다. 파일을 쓰지 않고, holdout 정보도 없다.
- StepM은 부르지 않는다(ADR-082 결정 3: 질의 관문이 아니다).

비교한 대안

| 안 | 장점 | 단점 |
|---|---|---|
| **채택: 요청 id + rule hash에 묶인 파일** | 재개 조건 5(수·순서 일치)를 코드로 강제한다. 승인 남발에 강하다 | 요청이 하나 늘면 파일을 다시 써야 한다 |
| 존재만 확인하는 빈 파일 | 단순하다 | 한번 두면 이후 모든 요청이 통과한다(ability8의 우려) |
| 환경 변수·CLI 플래그 | 파일이 필요 없다 | 예약 작업 인자에 한번 넣으면 계속 통과한다 |

### B. 씨앗
- `REGISTERED_SEEDS = frozenset(range(56, 91))`. 문구는 "56..90"으로 고친다.
- 새 도우미 `registered_seed_problem(seed) -> str | None`은 trial 여부와 무관하게 쓴다. 세 귀무 도구는 등록 실행 모드가 없으므로 56~90을 항상 거부한다(`ap.error`, exit 2).
- `brain_replay.py`는 그대로 둔다. 이유를 주석과 테스트로 고정한다.
- `precheck_ingredients.SYNTHETIC_SEEDS`를 `{"w1": 1073, "w2": 1074}`로 바꾼다. `--trial --synthetic` 전용이고 등록 실행과 무관하다.
- "tools/ 아래에서 56~90을 리터럴 기본값으로 쓰는 씨앗 인자가 없다"를 테스트 하나로 고정한다.

### C. identity
- `CampaignConfig.harness_recovery: tuple[int, int] | None = None`. None이면 `identity()`에서 뺀다(c1·c2 재개 불변).
- `__post_init__`에서 0 < found ≤ planted를 검사한다.
- `campaign_config(a)`가 값을 넘긴다.
- `resume_hint`: 저장된 identity에 recovery가 없는데 인자에는 있으면 "이 run은 harness_recovery가 identity에 들어가기 전에 시작했다. c3는 닫혔다(ADR-082 보강 4). 새 run id로 등록한다"를 낸다.
- PowerShell 등록 스크립트는 바꾸지 않는다.

### E. no_cross
- `CampaignState.record`가 below_bar 배치의 history 항목에 `"below_bar_reason"`을 저장한다. 옛 항목은 읽을 때 `below_bar_reason(summary)`로 채운다.
- `BatchSummary.cross_missing: tuple[str, ...] = ()`를 둔다. 다른 창의 입력 커버리지가 모자라 교차를 못 돌렸을 때의 데이터 이름이다.
  - `_summary_json`은 값이 있을 때만 쓴다(옛 파일 모양 유지).
  - 원인 판정에는 쓰지 않는다.
- `negative_report`에 `below_bar_reasons`(하위 사유별 수)와 `no_cross_structural`(cross_missing이 있는 no_cross 수)을 더한다.
- `tools/run_campaign.py` 보고서의 배치 표 원인 칸에 `below_bar(no_cross)`처럼 표시한다.
- `tools/brain_weekly_report.py`는 원인 분포에서 no_cross를 따로 낸다.
- **`classify`, `CauseCode`, N 회계는 바꾸지 않는다.** 기존 history의 원인은 그대로다.

### H. 메모리 정지
- `tools/measure_funnel_power.py`의 반복 시작 지점 네 곳(일반·M2·repeat·probe)에서 `guard()`를 부른다. 여유 메모리가 `MIN_FREE_MB`(3,000) 미만이면 STOP을 찍고 exit 3이다. 그때까지 쓴 행은 남는다(키 단위 재개).
- 설정 digest에는 넣지 않는다. 등록된 v2 해시를 바꾸지 않기 위해서다.
- `free_mb` 도우미는 `measure_f1b_confirm.py`의 것과 같은 구현을 `adapters/jobhost`의 `memory_sample`로 쓴다.

### J. 잔차 None
- 규칙은 바꾸지 않는다.
- 테스트 하나로 현재 동작을 고정한다: "S3가 돌았어도 판정 SR이 None이면 pooled N에 들어가지 않는다"(`s3_trial_id`가 있고 `s3_sr`이 None인 history).
- c1의 1건과 "trial 기준으로 세면 N이 1 는다"는 사실을 progress에 적는다. 규칙 변경은 v6 등록 때 사용자 결정 사항으로 넘긴다.

## 변경 범위
- C:/dev/auto/code-p1/src/quant_research/validator/process.py
- C:/dev/auto/code-p1/src/quant_research/validator/funnel_power.py
- C:/dev/auto/code-p1/src/quant_research/search/campaign.py
- C:/dev/auto/code-p1/src/quant_research/search/campaign_runner.py
- C:/dev/auto/code-p1/tools/run_validator.py
- C:/dev/auto/code-p1/tools/run_null_pipeline.py
- C:/dev/auto/code-p1/tools/run_null_v2.py
- C:/dev/auto/code-p1/tools/measure_combined_null.py
- C:/dev/auto/code-p1/tools/measure_funnel_power.py
- C:/dev/auto/code-p1/tools/measure_f1b_confirm.py
- C:/dev/auto/code-p1/tools/precheck_ingredients.py
- C:/dev/auto/code-p1/tools/run_campaign.py
- C:/dev/auto/code-p1/tools/brain_weekly_report.py
- C:/dev/auto/code-p1/tests/validator/*.py
- C:/dev/auto/code-p1/tests/search/*.py
- C:/dev/auto/code-p1/tests/tools/*.py
- C:/dev/auto/code-p1/tests/brain/*.py
- C:/dev/auto/code-p1/docs/operations.md
- C:/dev/auto/code-p1/docs/progress.md
- C:/dev/auto/code-p1/docs/decisions.md
- C:/dev/auto/code-p1/CLAUDE.md
- C:/dev/auto/code-p1/docs/plans/2026-12-17-powerplan-p1a.md
- C:/dev/auto/code/docs/plans/2026-12-17-powerplan-p1a.md

## 분배 (동시에 에이전트 2명 이하, 파일이 겹치지 않게)

| 누가 | 항목 | 파일 |
|---|---|---|
| 구현 에이전트 X | A, B, H | `validator/process.py`, `validator/funnel_power.py`, `tools/run_validator.py`, 귀무 도구 3개, `measure_funnel_power.py`, `measure_f1b_confirm.py`(문구), `precheck_ingredients.py`(씨앗 상수), `tests/validator/*`, `tests/tools/*`(해당분) |
| 구현 에이전트 Y | C, E, J | `search/campaign.py`, `search/campaign_runner.py`, `tools/run_campaign.py`, `tools/brain_weekly_report.py`, `tests/search/*`, `tests/brain/*`(해당분) |
| 메인 세션 | 설계 고정(위), 통합, 문서, 게이트, 커밋 | docs, CLAUDE.md |
| `code-reviewer` | 커밋 전 전체 diff. 지적을 고친 부분은 재리뷰 | — |

- 각 에이전트는 테스트를 먼저 쓰고(실패 확인), 구현하고, **자기 테스트 파일만** 돌린다. 전체 게이트는 메인 세션이 혼자 돌린다.
- 에이전트는 커밋하지 않는다.

## 단계
- [x] 1. 작업 트리 `git worktree add C:/dev/auto/code-p1 -b p1a main` 뒤 `uv sync`. 이 계획을 두 곳에 저장한다.
- [x] 2. 에이전트 X와 Y를 병렬로 돌린다(위 분배, 테스트 먼저). 테스트 목록:
  - A
    - `test_pending_requests_without_an_approval_file_are_refused_before_validator_db`: exit 3, validator.db 없음, 잠금 해제.
    - `test_an_approval_naming_other_request_ids_is_refused`: 수가 다름, 순서가 다름, id가 다름.
    - `test_an_approval_with_another_rule_hash_is_refused`
    - `test_an_empty_outbox_needs_no_approval`
    - `test_check_calibration_needs_no_approval`
    - `test_the_approval_template_prints_pending_ids_and_the_rule_hash_and_writes_nothing`
    - `test_a_matching_approval_lets_the_run_judge`
    - 순수 함수 `approval_problem`의 경계값 테스트.
    - 기존 exit 0 테스트 네 개는 승인 파일을 받도록 고친다.
  - B
    - `test_registered_seeds_are_56_to_90`
    - `test_a_trial_may_not_use_any_registered_seed`: 71, 80, 81, 90은 거부, 91은 허용.
    - 세 귀무 도구 각각 `test_<tool>_refuses_a_registered_seed`: exit 2.
    - `test_brain_replay_accepts_a_registered_seed`
    - `test_no_tool_defaults_to_a_registered_seed`
    - `test_precheck_synthetic_seeds_are_outside_the_registered_range`
  - H
    - `test_measure_funnel_power_stops_with_exit_3_below_the_free_memory_floor`: `free_mb`를 monkeypatch한다. 행 파일은 그대로다.
    - `test_the_memory_stop_keeps_finished_rows`
  - C
    - `test_harness_recovery_is_in_the_identity_only_when_set`
    - `test_c2_settings_still_resume`: 기존 테스트를 유지한다.
    - `test_a_run_saved_without_recovery_refuses_a_resume_with_it_and_names_the_reason`: c3 저장 identity 모양.
    - `test_a_resume_with_another_recovery_is_refused`
    - `test_recovery_must_be_found_over_planted`
  - E
    - `test_a_below_bar_batch_records_its_sub_reason_in_the_history`
    - `test_old_histories_without_the_key_still_report_sub_reasons`
    - `test_a_cross_blocked_by_missing_data_is_recorded_as_structural`
    - `test_the_cause_of_a_batch_is_unchanged_by_the_new_fields`: 기존 원인표 전체 대조.
    - `test_a_summary_with_cross_missing_round_trips_and_old_files_keep_their_shape`
    - `test_the_report_and_the_weekly_review_show_no_cross_apart`
  - J
    - `test_a_finished_s3_without_a_judged_sr_is_not_in_the_pooled_n`: 현재 규칙 고정.
- [x] 3. 메인 세션이 두 결과를 읽고 통합한다. `uv run pyright tools/<바꾼 도구>.py`를 도구마다 돌린다.
- [x] 4. 문서
  - operations: §18·§27.4의 "질의 관문은 아직 코드에 없어"를 승인 파일 절차로 고친다. 씨앗 범위와 identity 문구도 고친다.
  - CLAUDE.md: Project map 한 항목, 씨앗 문구, Gotcha 한 줄(c3 재개 거부).
  - progress: 범위를 나눈 사실, J의 c1 1건, 남은 P1b·G·I.
  - decisions: "ADR-084 구현 메모 (P1a)" 짧은 절(승인 파일 형식, no_cross 기록 형식). 결정은 바꾸지 않는다.
- [x] 5. `code-reviewer`로 전체 diff를 리뷰한다. 지적을 반영하고 그 부분을 재리뷰한다. 승인 파일 관문은 `security-auditor`도 본다(검증기·승인 경로).
- [x] 6. 게이트: `uv run ruff check . && uv run ruff format --check . && uv run pyright && uv run pytest -q --cov -n 4`. 작업 트리에서, 다른 작업 없이 혼자 돌린다.
- [ ] 7. `/commit`(논리 단위로 나눔: 관문 / 씨앗 / identity / no_cross / 메모리 정지 / 문서) → `git fsck` → main 계획 사본 삭제 → ff 병합 → push → CI 확인. 계획 닫기.

## 리스크
- **관문이 예약 실행을 빨갛게 만들 수 있다.**
  - 대기 0건이면 exit 0이라 평소에는 영향이 없다.
  - `qr-validator`는 지금 Disabled다. 켜는 것은 사용자가 한다.
- **main 병합은 T0 수집기에도 들어간다**(편집 설치). 바꾸는 모듈이 수집기 import 경로(capture, data, normalize, monitor, adapters, catalog/store)와 겹치지 않는지 병합 전에 확인한다. 겹치면 멈춘다.
- **씨앗 상수 변경이 등록된 설정 해시를 바꿀 수 있다.**
  - `REGISTERED_SEEDS`가 digest에 들어가는지 먼저 확인한다.
  - 들어가면 멈추고 보고한다. `m1_settings`·`digest_v2`·`digest_f1b`의 고정 테스트가 알려 준다.
- **identity 변경으로 c3 재개가 막힌다.** 의도한 결과다(c3 종료). 테스트와 안내 문구로 명시한다.
- **no_cross 필드가 옛 상태 파일 읽기를 깨뜨릴 수 있다.** 왕복 테스트와 실제 c1·c2·c3 상태 파일 읽기(읽기 전용, 수치 미출력)로 확인한다.
- **에이전트 병렬로 세션 상태 잠금이 다시 실패할 수 있다.** 2명으로 제한한다. 실패가 반복되면 순차로 바꾼다.

## 검증
- 위 테스트가 모두 통과해야 한다. 게이트 결과(통과 수, 커버리지)와 CI run id를 보고한다.
- 실제 상태 파일 세 개(`campaign-c1/c2/c3.json`)를 새 코드의 `CampaignState.from_json`으로 읽는다. 배치 수와 원인 분포가 이전과 같은지 본다.
- `run_validator.py --check-calibration`과 `--approval-template`을 실제 환경에서 한 번 돌린다(읽기만, 대기 0건 예상).
