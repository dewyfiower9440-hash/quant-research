---
status: blocked
blocked_reason: 측정을 구현 뒤로 미룸(사용자 결정 2026-12-18); 8단계부터 다시 승인받는다
task: powerplan
---

# powerplan P2: E1(F1b + R0)의 도구, 등록, 측정

## Context
ADR-085와 ADR-083 보강 2에 따라 첫 하네스 실험은 E1이다. E1은 끝난 F1b 확인 측정(ADR-079)과 같은 짝 설계다. 달라지는 것은 판정 규칙(1단 규칙 R0)과 씨앗(신호·neutral 71, bootstrap 72)뿐이다. E1이 채택되면 v6의 선택 규칙이 F1b가 되고, 그 결과가 E7의 팔 구성을 정한다.

지금 F1b 측정 도구는 R1 판정과 씨앗 69·70에 묶여 있다. 이 계획은 다음을 한다.
1. 도구를 실험 id로 나눈다.
2. E1을 결과 전에 등록한다.
3. 측정을 돌린다(약 41시간).
4. 판정을 기록한다.

P1a 리뷰에서 남긴 낮음 1건도 함께 고친다.

## 사용자 결정 (이 계획의 근거)
- 2026-12-12 ADR-083 결정 5: E1의 설계, 씨앗 71·72, 성공 기준.
- 2026-12-13 ADR-083 보강 1: 기준 (c)는 R0 재현 점검 4/258(사후 수치 공개).
- 2026-12-17 ADR-085와 ADR-083 보강 2: E1을 먼저 한다. E1 판정은 E3까지 잠정이다.
- 2026-12-17 task:powerplan: 권장안대로 끝까지 진행한다.
- 이 승인은 작업 트리 커밋, main ff 병합, push, CI 확인, 고정 작업 트리 생성, 시험 실행(씨앗 9), 등록 커밋을 포함한다.
- **본 측정(약 41시간 노트북 점유)을 시작하기 직전에는 한 번 멈추고 사용자 확인을 받는다.**

## 조사 결과 (탐색 에이전트, 파일:줄은 main `7d30899` 기준)
- **실행 부분은 바꿀 필요가 없다.**
  - `tools/measure_f1b_confirm.py`의 `run_arm`(:369-414)은 `stage1_rule` 기본값 r0로 캠페인 배치를 돌린다.
  - `funnel_power.rule_candidates`가 r0·r1·r2 깃발을 붙인다.
  - 검증기 판정은 R1 후보에만 붙는다(`arm_row` :451).
  - R0 후보는 항상 R1 후보다(N > 110이면 bar_r1 < bar_r0). 그래서 **모든 R0 후보는 이미 검증기 판정을 갖는다.** 끝난 F1b 행에서도 "R0인데 판정 없음"은 0건이다.
- **R1에 묶인 곳은 판정과 보고다.**
  - `validator/f1b_confirm.py`: `STAGE1_RULE`(:46), `NULL_MAX_R1`(:44), `passed()`(:192-197), `null_result`(:255-268), `judgment`(:271-323)
  - 도구: `render`(:640-664)의 문구
- **F1b에 묶인 식별자**
  - `REGISTRATION_DOC`(:32), `REGISTRATION_SHA256`(도구 :102), `state_dir` "f1b-confirm"(:671)
  - provenance와 ruler 지문의 `digest_f1b()`
  - `SIGNAL_SEED` / `NULL_SEED`(:39-40, `funnel_power.F1B_SEEDS`)
- **설정 해시.** `digest_f1b()`는 `bde76410…40bb`로 고정돼 있다(`tests/validator/test_f1b_confirm.py:25,77`). 이 값은 바뀌면 안 된다.
- **고정 작업 트리.** 경로 검사는 없다. `start_problems`(도구 :182-200)가 세 가지를 강제한다: 작업 트리가 깨끗함, HEAD가 등록 문서를 마지막으로 건드린 커밋과 같음, 문서 sha256이 상수와 같음.
- **실측 시간**(F1b 행의 `seconds` 합): 신호 5.57시간, neutral 13.94시간, bootstrap 21.29시간, 합계 40.8시간.
- **E1의 기준.** decisions.md:2196-2207(결정 5), :2395-2400(보강 1), :2593-2615(보강 2), 공통 규칙 :2148-2156.

## 비교한 대안

| 안 | 내용 | 장점 | 단점 |
|---|---|---|---|
| **채택: (i) 실험 id로 매개변수화** | `f1b_confirm.py`와 도구에 `Experiment`("f1b" \| "e1")를 둔다. 씨앗, 판정 규칙, 등록 문서·sha, 상태 폴더가 여기서 나온다 | 변경이 작다(함수 약 10개). 실행 코드를 한 벌로 유지한다. E3·E7도 같은 틀을 쓴다 | 끝난 측정의 코드 경로를 건드린다. F1b 해시 고정 테스트와 판정 테스트를 그대로 통과시켜 막는다 |
| (ii) 새 도구 파일 + 새 모듈 | E1 전용 파일을 만든다 | 끝난 F1b 코드가 그대로다 | 실행 코드 약 600줄을 복사하거나 `runpy` 전역을 바꿔 끼워야 한다. 두 벌이 어긋날 위험이 크다 |
| (iii) 실행 코드를 `src/`로 옮긴 뒤 (ii) | 깨끗하다 | 리팩터 범위가 크고 E1 일정이 밀린다 | E3 도구를 만들 때 다시 검토한다 |

## 설계

### 실험 정의 (`validator/f1b_confirm.py`)
- `Experiment`(frozen dataclass): `id`, `adr`, `registration_doc`, `seeds`(signal·neutral·bootstrap), `rule`("r1" | "r0"), `null_max`(3), `null_max_pass`(1), `state_dir`, `reproduction`(E1만: 비교값 4/258).
- `F1B` = 지금 값 그대로다. `settings_f1b()`와 `digest_f1b()`는 **바이트 단위로 같아야 한다**.
- `E1`
  - adr "ADR-083"
  - 문서 `docs/measurements/2026-12-18-e1-registration.md`
  - 씨앗 71 / 71 / 72(`funnel_power.E1_SEEDS`)
  - rule "r0"
  - 상태 폴더 `run/e1-f1b-r0`, 시험은 `run/e1-f1b-r0-trial`
- `settings(exp)` / `digest(exp)`: E1의 설정 블록은 F1b와 같은 구조에 adr, rule, seeds, `null_max_r0`, 재현 점검 값을 담는다. `digest(E1)`도 테스트로 고정한다.
- `passed(arm, rule)`: 그 규칙의 후보이고 `verdict.passed`가 True다.
- `null_result(rows, exp)`: 팔 B의 그 규칙 거짓 후보와 최종 통과를 센다.
- `judgment(rows, exp)`
  - (a) 귀무 관문과 (b) 이득 ≥ 0.05·정확 McNemar 단측 p ≤ 0.05는 지금 그대로다. 규칙만 exp에서 온다.
  - (c) E1만: 팔 A의 R0 통과 수 / 258의 Wilson 95 % 구간이 4/258의 Wilson 95 % 구간과 겹쳐야 한다(`null_pipeline.wilson`). 겹치지 않으면 결과는 **"판정 보류"**다((a)·(b)와 무관, 원인 조사).
  - 결과 값: "예" / "아니오" / "구분 불가" / "판정 보류"(E1만).
  - 보고 전용(ADR-083 보강 2의 입력): "팔 B만 후보인 짝"의 C4 통과 비율, 팔 A 후보의 C4 통과 비율.
- `report_problems(rows, exp)`: 기존 검사에 "그 규칙의 후보인데 verdict가 없는 행"을 더한다. digest는 `digest(exp)`와 대조한다.

### 도구 (`tools/measure_f1b_confirm.py`)
- `--experiment f1b|e1`(기본 f1b: 기존 명령과 테스트가 그대로 돈다).
- 씨앗, 등록 문서, `REGISTRATION_SHA256`(실험별 dict), 상태 폴더, provenance digest, ruler 지문이 exp에서 온다.
- `arm_row`의 verdict 조건은 그대로 둔다(R1 후보에 판정. R0 ⊆ R1이라 E1에 충분하고 실행 경로가 F1b와 같다).
- `render`: 실험별 머리말(ADR, 규칙 이름), (c) 줄, 보강 2의 두 비율.
- `start_problems(repo, doc, sha, git)`: 문서 경로를 인자로 받는다.

### P1a 잔여 (낮음 1건)
- `validator/process.py`: `ApprovalMismatch`가 그때까지의 outcomes를 싣는다.
- `tools/run_validator.py`: 그 outcomes의 ack 줄을 먼저 찍는다. 거부 문구에는 "앞선 n건은 판정됨"을 넣는다.
- 테스트 1개.

### 등록 문서 (`docs/measurements/2026-12-18-e1-registration.md`)
F1b 등록 문서의 7절 구조를 따른다. 고정할 것은 다음과 같다.
- 비교: 팔 A(funnel) 대 팔 B(F1b), 1단 규칙 R0, 선택 SR raw, 공간 v5, 셀 `<family>@1d|top100|w2`, 교차 창 w1.
- 표본과 씨앗: 신호 258짝(씨앗 71), neutral 888(71), bootstrap 888(72). ruler는 71에서 파생한다. 등록 씨앗 범위는 56~90이다.
- 판정: (a)(b)(c)와 결과 넷. 이득 0.05, p 0.05, 귀무 ≤ 3/888·통과 ≤ 1.
- **공개 문구**
  - ADR-083 결정 5의 문구: R1 결과를 본 뒤의 설계다.
  - 4/258은 사후 수치다.
  - ADR-085의 공개: c3 결과를 본 뒤 순서를 바꿨다.
  - 판정은 E3까지 잠정이다. 보류 기준은 ADR-083 보강 2다.
- 검정력 표(ADR-075 결정 1): 시험 실행이 아니라 F1b 측정의 통과율 가정으로 계산한다. 관문 통과 확률표(진짜 거짓 후보율 0.002 / 0.0045 / 0.0099)를 함께 싣는다.
- 실행 규칙: 고정 작업 트리 `C:/dev/auto/code-e1`, 여유 메모리 3,000 MB 정지, 상태 경로. 예상 시간은 F1b 실측 40.8시간과 시험 실행 실측에서 잡는다.
- 바꾸지 않는 것: 하네스 v2.1 neutral, 비용표, 검증기 C4 rule hash.

## 변경 범위
- C:/dev/auto/code-p2/src/quant_research/validator/f1b_confirm.py
- C:/dev/auto/code-p2/src/quant_research/validator/funnel_power.py
- C:/dev/auto/code-p2/src/quant_research/validator/process.py
- C:/dev/auto/code-p2/tools/measure_f1b_confirm.py
- C:/dev/auto/code-p2/tools/run_validator.py
- C:/dev/auto/code-p2/tests/validator/*.py
- C:/dev/auto/code-p2/docs/measurements/2026-12-18-e1-registration.md
- C:/dev/auto/code-p2/docs/measurements/2026-12-20-e1-verdict.md
- C:/dev/auto/code-p2/docs/decisions.md
- C:/dev/auto/code-p2/docs/operations.md
- C:/dev/auto/code-p2/docs/progress.md
- C:/dev/auto/code-p2/CLAUDE.md
- C:/dev/auto/code-p2/docs/plans/2026-12-18-powerplan-p2.md
- C:/dev/auto/code/docs/plans/2026-12-18-powerplan-p2.md
- C:/dev/auto/code/src/quant_research/validator/f1b_confirm.py
- C:/dev/auto/code/src/quant_research/validator/funnel_power.py
- C:/dev/auto/code/src/quant_research/validator/process.py
- C:/dev/auto/code/tools/measure_f1b_confirm.py
- C:/dev/auto/code/tools/run_validator.py
- C:/dev/auto/code/tests/validator/*.py
- C:/dev/auto/code/docs/measurements/2026-12-18-e1-registration.md
- C:/dev/auto/code/docs/measurements/2026-12-20-e1-verdict.md
- C:/dev/auto/code/docs/decisions.md
- C:/dev/auto/code/docs/operations.md
- C:/dev/auto/code/docs/progress.md
- C:/dev/auto/code/CLAUDE.md

(main 트리 경로는 ff 병합으로 같은 파일이 들어오는 자리다.)

## 데이터 변경 범위
- C:/dev/qr-data/run/e1-f1b-r0-trial/
- C:/dev/qr-data/run/e1-f1b-r0/
- C:/dev/auto/code-e1/

(시험 실행의 행, 본 측정의 행과 보고서, 고정 작업 트리. 기존 `run/f1b-confirm/`은 읽지도 쓰지도 않는다.)

## 분배
- 구현 에이전트 1명: 실험 매개변수화와 테스트(판정 코드는 메인 세션이 설계를 고정하고 결과를 직접 읽는다). P1a 잔여도 함께 맡는다.
- `code-reviewer`: 커밋 전 diff. `result-verifier`: 판정 수치를 원자료에서 재계수.
- 새 세션 반대 검토: 등록 문서(거짓을 늘리는 경로, 결과 전 고정 누락).
- 동시에 도는 에이전트는 2명 이하. 측정 중에는 무거운 일을 겹치지 않는다.

## 단계
- [x] 1. 작업 트리 `git worktree add C:/dev/auto/code-p2 -b p2 main` 뒤 `uv sync`. 이 계획을 두 곳에 저장한다.
- [x] 2. 구현(테스트 먼저). 테스트 목록:
  - `test_the_f1b_settings_digest_is_unchanged`: `bde76410…` 그대로. 기존 F1b 판정 테스트는 전부 수정 없이 통과해야 한다.
  - `test_the_e1_settings_digest_is_pinned`
  - `test_e1_seeds_are_71_71_72`: `funnel_power.E1_SEEDS`가 `REGISTERED_SEEDS` 안에 있다.
  - `test_e1_counts_a_pass_at_r0_not_r1`: R1 후보이고 통과했지만 R0가 아닌 행은 E1에서 통과가 아니다.
  - `test_e1_null_gate_counts_arm_b_r0`: 4/888이면 아니오, 3/888이고 통과 2면 아니오, 3/888이고 통과 1이면 관문 충족.
  - `test_e1_reproduction_check_holds_the_verdict_when_arm_a_does_not_overlap_4_of_258`: 겹침과 겹치지 않음의 경계값.
  - `test_e1_reports_the_b_only_and_arm_a_pass_shares`
  - `test_a_candidate_without_a_verdict_is_a_report_problem`
  - `test_a_trial_may_not_use_71_or_72`: exit 2.
  - `test_the_e1_state_folder_and_provenance_digest`: 작은 시험 실행 end-to-end, `--experiment e1`.
  - `test_the_e1_report_refuses_a_partial_design`
  - `test_start_problems_checks_the_experiment_s_own_document`
  - P1a 잔여: `test_a_mismatch_midway_still_prints_the_acks_of_the_requests_already_judged`
- [x] 3. `code-reviewer` 리뷰와 반영(재리뷰 포함). 게이트는 그대로 혼자 돌린다. 논리 단위로 커밋한다(매개변수화 / P1a 잔여 / 문서).
- [x] 4. main ff 병합 → push → CI 확인. 계획 파일은 닫지 않는다.
- [x] 5. 시험 실행(씨앗 9, `--trial`, `--experiment e1`): 신호 10짝 + 귀무 10배치. 목적은 실행 시간과 메모리 실측, 도구 동작 확인이다. **통과율은 보지 않는다**(행의 `seconds`·`peak_mb`·`free_mb`만 읽는다). 여유 메모리 3,000 MB 이상에서 포그라운드로 돌린다.
- [x] 6. 등록 문서 작성 → 새 세션 반대 검토 → 지적 반영.
  - 문서 sha256을 도구 상수 `REGISTRATION_SHA256["e1"]`에 넣고, **문서와 상수를 한 커밋으로** 등록한다(등록 커밋).
  - decisions.md에 "ADR-083 보강 3: E1 등록"(커밋 해시는 다음 커밋에서 기록).
  - 게이트 → 병합 → push → CI.
- [ ] 7. 고정 작업 트리: `git worktree add --detach C:/dev/auto/code-e1 <등록 커밋>`, `uv sync`, `--experiment e1 --check-only`가 exit 0인지 확인.
- [ ] 8. **멈춤(사용자 확인).** 등록 문서, 시험 실측 시간, 예상 종료 시각, 측정 중 지킬 것(게이트·다른 측정 금지, 여유 메모리)을 보고하고 시작 여부를 묻는다.
- [ ] 9. 본 측정(고정 트리에서 신호 → neutral → bootstrap).
  - `--max-hours`로 나눠 백그라운드로 돌리고, 끝날 때마다 깨어나 이어 돌린다(`/watch-job`). 키 단위로 재개한다.
  - 세션이 끊겨도 같은 명령으로 이어 돌 수 있게 명령을 operations에 적는다.
  - 측정 중에는 결과 행의 판정 필드를 읽지 않는다(진행 수와 시간만).
- [ ] 10. 판정.
  - `--experiment e1 --report` → `report.md`.
  - `result-verifier`가 세 jsonl에서 독립 재계수한다.
  - `docs/measurements/2026-12-20-e1-verdict.md`를 쓴다(판정 원문, 잠정 표시, 보강 2의 두 비율, 관문 검정력 주의, 사후 재계수 절은 따로).
  - decisions.md에 "ADR-083 보강 4: E1 잠정 판정".
  - progress, CLAUDE.md.
- [ ] 11. 게이트(문서만이면 승인대로 생략 가능) → 커밋 → 병합 → push → CI 확인. **마지막에** 계획을 닫는다.

## 멈춤 조건
- F1b digest가 바뀜.
- 같은 게이트 2회 실패.
- 시험 실행에서 오류, 또는 메모리 정지.
- `--check-only` 실패.
- 본 측정 중 키 누락·중복·digest 불일치(`report_problems`).
- (c) 불일치("판정 보류")가 나오면 원인 조사 계획을 따로 제시한다.

## 리스크
- **끝난 F1b 측정의 코드 경로를 건드린다.** digest 고정 테스트, 기존 판정 테스트 전부, 기존 jsonl에 `judgment(rows, F1B)`를 다시 돌린 결과가 판정 문서와 같은지(아니오, 6/888)로 확인한다.
- **등록 커밋 뒤 F1b의 `--check-only`는 실패하게 된다**(HEAD가 F1b 문서의 마지막 커밋이 아님). F1b 측정은 끝났고 고정 트리 `code-f1bconfirm`은 그대로 남는다. 도구 테스트는 실험을 명시한다.
- **41시간 측정이 중간에 끊길 수 있다.** 키 단위 재개와 `--max-hours` 분할로 대응한다. 수집기와 D0는 계속 돈다(여유 메모리 정지가 보호한다).
- **E1이 실패할 수 있다**(귀무 관문 (a)의 검정력이 낮다: 진짜 율 0.0045에서 통과 확률 0.43). 실패하면 ADR-083 결정 5의 기록 규칙을 따르고, E7에서 A1 팔을 뺀다(ADR-085). 기준은 고치지 않는다.
- **판정 뒤 사후 분석의 유혹.** 판정 문서는 등록 규칙의 결과만 판정으로 적는다. 다시 센 수치는 "[사후] 판정 아님" 절에 둔다.

## 검증
- 게이트 결과와 CI run id(3·6·11단계).
- F1b: digest 불변, 기존 행의 판정 재현.
- E1: `--check-only` exit 0, 키 집합 2,034개 완결, `result-verifier` 재계수 일치.
- 측정 뒤 `git -C C:/dev/auto/code-e1 status`가 깨끗하고 HEAD가 등록 커밋이다.
