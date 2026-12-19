---
status: in-progress
task: powerplan
---

# powerplan P4b-3: 실데이터형 결함 "비용 과소"를 하네스 결함 세트에 추가 (ADR-084 의심 ≥ 8)

## Context
P4b-2가 끝났다(main `24945c1`, CI run 50465212175). ADR-084 결정 1의 v6 시작 조건 "의심 ≥ 8"(`docs/decisions.md:2228-2231`)은 셋을 요구한다:
- 하네스 결함 세트에 **실데이터형 결함 1종 이상**(펀딩 현금흐름 누락 또는 비용 과소)이 있다.
- **검증기에 도달한 것을 전부 잡는다.**
- 귀무 관문을 지킨다.

지금 결함 세트(M2, `brain/calibration_set.py:365-388`)에는 미래 정보·과적합·짧은 holdout만 있다. 그래서 이 조건을 채울 수 없고, v6 후보 탐색이 막힌다. 이 계획은 구현만 한다. 등록, 측정, 실데이터 실행은 하지 않는다.

사용자 결정(2026-12-19):
- [1/2] **비용 과소만**(권장). 펀딩 누락은 기록만 하고 뒤로 미룬다.
  - 이유: 합성 시장은 지금 펀딩을 양쪽 모두 정산하지 않고, 펀딩률 평균이 0이다(`null_pipeline.py:1462`, `market.py:264-265`).
  - 그래서 펀딩 누락을 의미 있게 만들려면 새 하네스 버전이 필요하다.
- [2/2] **씨앗 91 예약, 코드 목록 확장**(권장). 실패 경로의 씨앗은 92 이상으로 밀린다.
- 이전 결정 그대로: "테스트(측정)는 마지막", "조건 완화 없음".

이 승인에 포함되는 것: 작업 트리 커밋, main ff 병합, push, CI 확인.

| 순번 | 내용 | 상태 |
|---|---|---|
| P4b-2 | 시장 수준 열 장치, ⑤ 계열, 하네스 시장 신호, ⑤ 도구 | 끝 |
| **P4b-3** | 결함 유형 코드: 비용 과소 결함 팔과 측정 도구, 씨앗 91 | **여기** |
| dashblock2 | dashboard 저장소 | v6 등록 전 |
| 측정 | E1 → E3 → E2 → E7 → ⑤(79/80) → 결함(91) → 재채점 → v6 등록 | 마지막 |

## 조사 결과 (main `24945c1`)

**하네스 검증기는 이미 자기 비용으로 다시 잰다**
- `paired_harness.judge`는 언제나 `calibration=h.table`을 쓴다(`paired_harness.py:755`).
- `validator_run_config`는 `prior_floor=True`를 건다. 그래서 비용은 max(보정, 사전)다(`null_pipeline.py:1524-1530`, `costs.py:67-70`).
- 비용 ×2/×3 스트레스도 있다(`verdict.py:41`, `:244`).
- 연구 쪽에서 검증기로 넘어가는 값은 `in_sample_sr` 하나다(`paired_harness.py:752`). 이 값은 축소 하한 c·SR_in에 쓰인다.
- 결론: 연구 쪽 비용만 낮추면 "비용 과소" 결함이 된다. 검증기 코드는 바꾸지 않는다.

**연구 쪽 비용 경로**
- `ArmSpec.table(h)`가 보정표를 주거나 None을 준다(`paired_harness.py:542-544`).
- 캠페인은 그 표로 `CostModel(calibration=id)`를 만든다. 바닥값은 없다(`campaign_runner.py:717-724`).
- S1은 `s1_round_trips`를 쓴다(`:727-731`).

**결함 팔의 선례: E7 `cross_defect="own_span"`**
- `CrossDefect` Literal을 쓰고, 설정할 때만 `ArmSpec.settings`에 들어간다(`paired_harness.py:86-88`, `:495`, `:510-529`).
- 결함은 하네스 안에서만 만든다. 캠페인 코드는 그대로다.
- 판정은 `defect_rule`이다(`e7_realistic.py:854-860`).

**기존 결함 판정 정의**
- `calibration_set.outcome_of`, `_detected`, `summarize`: "도달 = 1단 후보", 도달한 것만 센다, 도달 0이면 미판정.
- `m2_validity`는 "도달했는데 놓친 것"이 있으면 무효로 본다.

**씨앗**
- `REGISTERED_SEEDS = range(56, 91)`이다(`funnel_power.py:1979`). 결함 측정용 씨앗은 없다.
- 이 목록은 digest에 들어가지 않는다. 시험 거부와 테스트에만 쓰인다.

## 설계

### 1. 결함 팔 `cost_defect` (`validator/paired_harness.py`, 필요하면 `backtest/cost_calibration.py`)
- `CostDefect = Literal["under"]`, `ArmSpec.cost_defect: CostDefect | None = None`, `ArmSpec.cost_scale: float = 0.25`.
  - 두 필드는 설정할 때만 `settings()`에 들어간다. 그래서 기존 팔의 설정과 digest는 바이트 단위로 같다(테스트로 고정).
- 연구 쪽 표: `ArmSpec.table(h)`가 결함 팔에서는 보정표의 모든 비용 값을 `cost_scale`배 한 **새 id의 표**를 준다(`CostCalibration`의 기존 생성·id 규칙 재사용).
  - S1 왕복 비용이 같은 표에서 나오는지 구현 첫 단계에서 확인한다. 같은 표가 아니면 멈추고 보고한다(캠페인 코드 변경은 범위 밖).
- 검증기 쪽: `judge`와 `holdout_evaluation`은 그대로다(`h.table` + 바닥값).
- 결함 팔은 보정 비용 팔에서만 허용한다. 사전 비용 팔(`table` None)에 쓰면 거부한다.
- `cost_scale`은 (0, 1) 범위만 받는다.

### 2. 결함 측정 (`validator/defect_cost.py` + `tools/measure_cost_defect.py`)
- E7·⑤ 도구와 같은 틀이다.
  - `DefectSpec | None = None`이면 모든 호출이 exit 3이다.
  - 등록 sha 상수가 비어 있으면 시험이 아닌 호출이 exit 3이다.
  - `--trial`은 씨앗 9로 20행이고, 등록 씨앗 56..91을 거부한다.
  - 상태 폴더는 `run/cost-defect`다.
  - stdout에는 키와 초만 낸다.
  - 완료는 등록 키 집합으로 판정한다.
- `DefectSpec`이 정하는 것: 계열·셀, 시장(심기 모양과 강도 규칙), 배치 수, `cost_scale`, 깔때기 팔. 등록 전 시험 실행 뒤 등록 문서와 함께 채운다.
  - 시장 설계의 목표: 연구 쪽(낮은 비용)에서는 1단 후보가 충분히 나오고, 참 비용으로는 순이익이 없다.
  - 예: 회전이 큰 계열 + 약한 심기 신호. 값은 등록 때 정한다.
- 판정 `defect_judgment(rows)`는 ADR-084 문구를 그대로 옮긴다.
  - 도달 = 1단 후보 배치이고, 잡음 = 검증기 판정 불통과다. **도달한 배치를 전부 잡아야 "잡음"이다.**
  - 도달이 0이면 "미판정"이다. 통과로 치지 않는다.
  - 표에는 도달 수, 잡은 수, 놓친 수를 낸다. 함께 판정을 가른 이유별 수(기본 판정 / 비용 스트레스 / 축소 하한)를 행의 `verdict_detail`에서 센다. 판정 근거가 무엇이었는지 공개하려는 것이다.
- 씨앗: `funnel_power.DEFECT_COST_SEED = 91`. `REGISTERED_SEEDS`를 `range(56, 92)`로 늘린다.

### 3. 문서
- `docs/decisions.md`: "ADR-084 보강: 비용 과소 결함과 씨앗 91". 다음을 적는다.
  - 사용자 결정
  - 펀딩 누락을 미룬 이유와 그 전제(합성 시장의 펀딩 정산)
  - 실패 경로 씨앗을 92 이상으로 옮긴 것
  - 판정 정의
- 구현 메모. `docs/operations.md` §34(측정 순서 뼈대). `CLAUDE.md` 지도. `docs/progress.md`.
- 씨앗 범위 문구 "56..90"을 "56..91"로 바꾼다. 해당 위치는 `CLAUDE.md` 지도, `funnel_power.py` 주석, `tests/validator/test_registered_seeds.py`다.

## 개정 1 (2026-12-19, 2~4단계 구현 뒤)
- 발견: 씨앗 91을 등록 목록에 넣자, 범위 밖 테스트 하나가 실패한다(`tests/search/test_preregistration.py:46`).
  - 원인: 등록 전 점검(ADR-084 C6)의 테스트 기본값이 `reserved_seeds: [91, 92]`이다. 이제 91은 등록된 씨앗이므로 "새 씨앗" 검사가 실패하는 것이 맞다. 고칠 것은 코드가 아니라 테스트의 예시 값이다.
  - 같은 예시가 `docs/examples/preregistration.example.json:30`에도 있다.
- 변경: 두 곳의 예시 씨앗을 `[92, 93]`으로 바꾼다. 실패 경로 씨앗이 92 이상으로 밀린 사용자 결정과 같다.
  - 같은 파일의 실패 사례 `[90, 91]`과 `[91, 91]`은 그대로 둔다. 둘 다 여전히 실패해야 맞다.
- 남겨 두는 것(문구만 낡음, 동작은 맞음):
  - 등록된 측정 도구들의 help·주석에 있는 "56..90"과 `search/preregistration.py:159`의 docstring.
  - 실제 거부는 `funnel_power.REGISTERED_SEEDS`(56..91)로 하므로 동작은 맞다.
  - 등록 도구는 범위 밖이라 고치지 않고, 구현 메모와 보고에 낡은 문구로 적는다.
- 남겨 두는 것(가드 없음): `Source5Spec`과 E7 spec은 `cost_defect` 팔을 막지 않는다.
  - 두 spec은 모두 등록 전이고 `SPEC = None`이다.
  - 구현 메모에 "등록 때 확인할 것"으로 적는다.
- 구현 결과(에이전트 보고, 메인 세션이 판정 정의를 `defect_cost.py:286`에서 확인):
  - 수수료 5bp는 표에 없어서 줄지 않는다. 표에 추정이 없는 심볼은 사전값을 쓴다.
  - 이유 버킷은 `judge`의 `reasons`로 센다. `paired_harness` 행에는 `verdict_detail`이 없어서, 계획 문구와 다른 출처다. 버킷은 precondition / base / shrink_floor / cost_stress / lag_stress / other이다.
  - insufficient는 "잡음"으로 세고, precondition 버킷으로 따로 공개한다. 기존 `calibration_set._detected`와 같은 방식이다.

## 변경 범위
- C:/dev/auto/code-p4b3/tests/search/test_preregistration.py
- C:/dev/auto/code-p4b3/docs/examples/preregistration.example.json
- C:/dev/auto/code/tests/search/test_preregistration.py
- C:/dev/auto/code/docs/examples/preregistration.example.json
- C:/dev/auto/code-p4b3/src/quant_research/validator/paired_harness.py
- C:/dev/auto/code-p4b3/src/quant_research/validator/defect_cost.py
- C:/dev/auto/code-p4b3/src/quant_research/validator/funnel_power.py
- C:/dev/auto/code-p4b3/src/quant_research/backtest/cost_calibration.py
- C:/dev/auto/code-p4b3/tools/measure_cost_defect.py
- C:/dev/auto/code-p4b3/tests/validator/*.py
- C:/dev/auto/code-p4b3/tests/tools/*.py
- C:/dev/auto/code-p4b3/tests/backtest/*.py
- C:/dev/auto/code-p4b3/docs/decisions.md
- C:/dev/auto/code-p4b3/docs/operations.md
- C:/dev/auto/code-p4b3/docs/progress.md
- C:/dev/auto/code-p4b3/CLAUDE.md
- C:/dev/auto/code-p4b3/docs/plans/2026-12-19-powerplan-p4b3.md
- C:/dev/auto/code/docs/plans/2026-12-19-powerplan-p4b3.md
- C:/dev/auto/code/src/quant_research/validator/paired_harness.py
- C:/dev/auto/code/src/quant_research/validator/defect_cost.py
- C:/dev/auto/code/src/quant_research/validator/funnel_power.py
- C:/dev/auto/code/src/quant_research/backtest/cost_calibration.py
- C:/dev/auto/code/tools/measure_cost_defect.py
- C:/dev/auto/code/tests/validator/*.py
- C:/dev/auto/code/tests/tools/*.py
- C:/dev/auto/code/tests/backtest/*.py
- C:/dev/auto/code/docs/decisions.md
- C:/dev/auto/code/docs/operations.md
- C:/dev/auto/code/docs/progress.md
- C:/dev/auto/code/CLAUDE.md

main 경로는 ff 병합으로 들어오는 자리다. 다음은 범위 밖이다:
- `validator/process.py`·`verdict.py`·`store.py`·`null_pipeline.py`
- `search/campaign_runner.py`
- `brain/calibration_set.py`(M2 등록 세트 `PRECISE_SET`은 그대로)
- 등록된 측정 도구들
- `C:/dev/auto/code-c3`, `code-e1`, `code-f1bconfirm`, `C:/dev/auto/working`, `C:/dev/auto/dashboard`

## 데이터 변경 범위
- 없음. `C:/dev/qr-data`는 읽지도 쓰지도 않는다. 테스트는 임시 폴더만 쓴다(`DATA_ROOT`를 빈 임시 폴더로 먼저 둔다).

## 분배
- 구현 에이전트 한 명이 작업 트리 `code-p4b3`에서 1 → 2 순서로 진행한다.
  - 테스트를 먼저 쓰고, 구현 전에 실패하는 것을 확인해 보고한다. 측정 모듈도 테스트를 먼저 쓴다.
  - 소스 수정은 Edit/Write만 쓴다(heredoc·스크립트·`git stash`/`checkout`/`add`/`commit` 금지).
- 리뷰 보고가 승인을 끊을 수 있다. 그래서 구현과 문서를 다 끝낸 뒤 `code-reviewer`를 한 번 돌리고, 지적은 한 번에 반영한다.
- 메인 세션이 직접 읽는 곳:
  - 기존 팔 설정·digest 불변 테스트
  - 판정 정의(도달 0 = 미판정)
  - 씨앗 목록
- 게이트는 혼자, 포그라운드로, 그대로 돌린다. 파이프·백그라운드 금지.

## 단계
- [x] 1. `git worktree add C:/dev/auto/code-p4b3 -b p4b3 main`, `uv sync`, 계획을 두 곳에 저장한다.
- [x] 2. 결함 팔(테스트 먼저):
  - 기존 팔의 `settings()`·E7/E3/E2 digest 불변
  - 결함 팔 연구 쪽 표가 ×0.25이고 id가 다름
  - S1 왕복 비용도 낮아짐
  - 검증기 쪽 표는 원래 표 + 바닥값
  - 사전 비용 팔·범위 밖 scale 거부
  - 합성 시장 한 배치에서 연구 쪽 비용 합 < 검증기 비용 합
- [x] 3. 결함 측정 도구(테스트 먼저):
  - `DefectSpec` None → exit 3
  - sha 없으면 exit 3
  - 등록 씨앗 시험 거부(91 포함)
  - 판정: 도달 0 → 미판정, 전부 잡음 → 잡음, 하나 놓침 → 놓침
  - 이유별 수
  - 키 집합 완료
  - stdout 키 제한
  - `uv run pyright tools/measure_cost_defect.py`
- [x] 4. 씨앗 91: `REGISTERED_SEEDS` 56..91, `DEFECT_COST_SEED`, 관련 테스트와 주석. (개정 1: 등록 전 점검 테스트·예시의 씨앗 `[91, 92]` → `[92, 93]`)
- [x] 5. 문서: decisions 보강·구현 메모, operations §34, CLAUDE.md 지도, progress.
- [ ] 6. 리뷰 1회(코드 + 문서) → 지적 반영 → 재리뷰 → 게이트(그대로, 혼자) → 논리 단위 커밋.
- [ ] 7. main ff 병합 → main 게이트 → push → CI. 계획은 마지막에 닫는다.

## 해석이 들어간 곳 (구현 메모에 적는다)
- "검증기에 도달" = 1단 후보 배치다. 기존 `calibration_set.outcome_of`와 같은 정의다.
- "잡는다" = 검증기 판정 불통과다. 이유는 묻지 않지만 이유별 수를 공개한다.
- 도달 0은 미판정이다. 조건을 채운 것으로 치지 않는다.
- `cost_scale` 기본값 0.25. 확정은 등록 문서가 한다.
- 결함 팔은 보정 비용 팔에만 둔다. 사전 비용 팔은 이미 바닥값 쪽이라 "과소"의 뜻이 약하다.

## 멈춤 조건
- S1 왕복 비용이 `ArmSpec.table`의 표에서 나오지 않아 `campaign_runner` 변경이 필요하다.
- 기존 팔 설정이나 등록 digest(E1/F1b/E3/E2/E7/⑤ 설정 해시)가 변한다.
- 같은 게이트가 2회 실패한다.
- 계획에 없는 설계 결정이 필요하다(예: 결함 세트를 M2 등록 세트에 넣어야 함).

## 리스크
- 합성 시장 설계(회전·강도)가 맞지 않으면 도달이 0이 되어 미판정으로 끝날 수 있다. 그래서 등록 전 시험 실행에서 도달률을 보고 `DefectSpec`을 정한다.
- "잡음"이 대부분 비용 스트레스나 축소 하한에서 나올 수 있다. 이유별 수로 공개한다.
- 펀딩 누락 결함은 미뤘다. ADR-084 조건은 "1종 이상"이라 충족 가능하지만, 실데이터에서 펀딩이 문제였던 이력(F-027)이 있다는 점은 기록한다.

## 검증
- 게이트(선언 그대로), CI run id.
- `git diff main -- src/quant_research/validator/process.py src/quant_research/validator/verdict.py src/quant_research/validator/null_pipeline.py src/quant_research/search/campaign_runner.py src/quant_research/brain` 이 비어 있다.
- `uv run python tools/measure_cost_defect.py --help`가 동작하고, `DefectSpec` None일 때 exit 3이다(테스트).
