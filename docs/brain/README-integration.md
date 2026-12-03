---
status: ready for integration (after the V0'/V1 verdict)
made: 2026-12-01, outside the repository (C:\dev\auto\code-brain), no git operations
updated: 2026-12-01 (B1 metacognition + B3~B5 links, task par1201-brain)
---

# 두뇌 병렬 작업 결과와 통합 안내

## 무엇을 만들었나
| 능력 | 모듈 | 내용 |
|---|---|---|
| 자기복기 | `brain/failure_types.py` | 배치 하나를 세분 실패 유형 22종으로 나눔(근거 포함). 캠페인 원인 9종·Director 원인 8종과 대응표 |
| 자기복기 | `brain/replay.py`, `tools/brain_replay.py` | 반사실 재생: 배치를 임시 DB에서 재현하고 S1 풀을 확인 구간에서 재평가(풀 최고 vs 고른 spec, 순위 상관, 선택 효율) |
| 자기복기 | `brain/review_report.py`, `tools/brain_weekly_report.py` | 주간 복기 보고서(markdown) → Obsidian 읽기 전용 사본 폴더. **첫 표 = §18 균형표**(값 없으면 "미측정"), 이어서 실패 재발 장부 → 반사실 재생 요약(선택 효율 중앙값) → 없음의 근거 장부 변경분 → 캠페인 → 측정. 끝나지 않은 측정은 배치·실패·시간만 |
| 사고력 | `brain/hypotheses.py`, `brain/hypotheses_seed.json` | 구조적 가설 라이브러리 스키마(메커니즘·반증 조건 필수, LLM 기원은 H_fwd 조건 표시 필수) + 초기 7개(H-001만 ready, 나머지는 데이터 대기) |
| 사고력 | `brain/hit_ledger.py` | 가설 적중률 장부, 무작위 기준선 대비 정확 이항 검정, 반증된 가설 목록. **신규:** `register`(결과 전에 반증 조건·메커니즘·적중 단계를 고정하고 sha256), `record`(관찰이 등록보다 뒤인지, 등록 뒤 변경 없는지, 반증 번호가 맞는지, 관찰된 메커니즘 기록이 있는지 확인 → `Attempt.mechanism_seen`) |
| 사고력 | `docs-brain/director-campaign-design.md` | Director ↔ 캠페인 연결 경로와 능력 비교 실험 설계(코드 연결 안 함) |
| 결단력 | `brain/utility.py` | 명시적 효용 함수, 손익분기 확률 |
| 결단력 | `brain/decisions.py` | 검증 제출 정책, 닫기 규칙(없음의 근거), 시간 상한, 자율 등록 범위(AI 가능 5종 / 사람 5종 / 불가 4종, 보정 세트 전에는 자율 없음, 비상 정지) |
| 결단력 | `brain/simulator.py` | 결정 규칙 시뮬레이터(검증기 검정력 모형: 일 SR 0.106·700일에서 약 50% 통과). **신규:** 닫기 규칙 비교(`compare_closing`, 계열 합성 시장, 공통 난수) + `recommend_closing`(잃은 알파 비율 상한 안에서 배치당 발견 최대), 예산 배분 비교(`compare_allocations`, 최대 잔여 분할) + `recommend_allocation`. **권장 후보만** 내고 등록하지 않음 |
| 균형 | `brain/balance.py` | 여섯 능력의 양쪽 지표 표. 끝나지 않은 측정은 읽기를 거부(IncompleteRun). **신규:** 메타인지 셈 쪽 = 판정 불가 비율(깔때기·두뇌 중 큰 값), `undetermined_share(verdicts)`, `PROPOSED_LIMITS`(§18 제안값, 넘길 때만 적용) |
| 메타인지 | `brain/power_statement.py` | **신규.** 검정력이 붙은 결론: Wilson 구간, 최소 검출 z(그보다 센 모든 강도가 하한 이상), z → 일 SR, 결론 3종(found / absent_with_power / undetermined) |
| 메타인지 | `brain/calibration_curve.py` | **신규.** 예측 통과 확률 vs 실제 통과율: 등폭 구간, Wilson 구간, 표본 부족 표시, ECE(%p, 전체·조밀 구간), 판정 3종 |
| 메타인지 | `brain/calibration_set.py` | **신규.** 보정 세트 명세(알파 유형·z·역할·계열, 심은 결함 3종과 기대 탐지 필드), 변경 종류별 최소 세트, 실행 예산, 행 파싱, 회귀 판정(회수율 하락·귀무 거짓 후보 증가·결함 놓침·판정 불가), `registration_flags` → `decisions.may_register`. 실행기는 콜백 |
| 메타인지 | `brain/absence_ledger.py` | **신규.** 없음의 근거 장부(범위·시험 범위·검정력·최소 검출 효과·날짜·데이터/하네스/공간 버전), JSON 저장·조회, 버전 변경 시 재개, 변경분 |

설계와 제안 숫자: `docs-brain/b1-metacognition-design.md`.

## 검증 상태
- 2026-12-01 이번 작업(Windows, 저장소 밖 격리 venv: Python 3.13, `uv.lock`과 같은 numpy 2.5.4·pytest 9.2.0·ruff 0.17.4·pyright 1.1.414, 저장소의 ruff 규칙 복사):
  `ruff check` 통과, `ruff format --check` 통과(21파일), `pyright --pythonversion 3.13` strict 0 errors, `pytest tests/brain` **117 passed**(기존 32 + 신규 85).
- code-reviewer 리뷰(읽기만) 반영: 결함 케이스는 후보가 된 배치만 판정(하네스가 결함 표시를 후보에만 채움, `measure_funnel_power.py:476-492`)하고 후보 도달 비율이 낮으면 판정 불가, ECE(%p) → 균형표 비율 변환(`balance.calibration_error_fraction`), 같은 z 점 합산, Wilson 잡음 방어 조건의 반례 테스트. 이어서 낮은 지적도 반영: 시뮬레이터 비교 3종(`simulate_closing`, `compare_closing`, `compare_allocations`)은 `runs < 1`을 거부, 권장 함수의 동점 처리(배치 수 → 이름 순, 할당은 이름 순) 테스트, `write_copy`는 `week`가 비었거나 `..`·`/`·`\`·`:`를 담으면 폴더를 만들기 전에 거부.
- 재리뷰(고친 부분만) 반영:
  - **"검증기까지 갔다"는 `cause == "candidate"`로 판정**(`calibration_set.outcome_of`). 근거: 하네스는 `cause == "candidate"`일 때만 holdout 판정을 돌려 `validated`·`insufficient`·lag stress 사유를 채운다(`tools/measure_funnel_power.py:473-492`, `row_of` 호출 503-515). `stages.candidate`는 앞 단계 누적값(`validator/funnel_power.py:87-107`)이라 이론상 다를 수 있어 `stage_candidate`로 기록만 한다.
  - **어긋남 실측(2026-12-01, 완료된 측정 `C:\dev\qr-data\run\funnel-power-2.jsonl`, 읽기만):** 1,809행 중 `stages.candidate`와 `cause == "candidate"`가 다른 행 **0**(둘 다 참 123, 둘 다 거짓 1,686). 최상위 `validated`와 `stages.validated`가 다른 행 0. 후보가 아닌 배치에 `validated`·`insufficient`·`lag_stress_failed`가 채워진 행 0. → 지금 하네스에서는 두 기준이 같은 결과를 내고, 통일은 앞으로의 어긋남에 대비한 것. 진행 중인 측정(`funnel-power-3-*`)은 열지 않았다.
  - `Tolerance`의 네 값은 [0, 1] 밖(NaN 포함)이면 생성 시 거부.
  - 판정 불가 곡선은 조밀 구간 값이 있어도 `calibration_error_fraction`이 None(테스트 추가), 닫기 규칙이 0개여도 `compare_closing`이 `runs`를 검사(테스트 추가).
  - `write_copy`의 `week`는 허용 목록(ASCII 영숫자·`.`·`_`·`-`, `..` 금지)으로 바꿔 Windows 금지 문자(`< > " | ? *`, 제어 문자)와 비ASCII도 폴더 생성 전에 거부. `tools/brain_weekly_report.py`의 `YYYY-Www` 형식은 통과.
- **남은 지적(통합 때 결정):** `hit_ledger.record`의 해시 검사는 `Registration`의 mechanism·falsifiers·digest 세 필드를 함께 바꾸는 위조는 막지 못한다(해시가 등록 값 자신에게서만 계산됨). 등록 해시를 결과 전에 저장소 밖 기록(예: research.db의 사전 등록 표)에 남기고 `record`가 그 기록과 대조하는 방식이 권장안. 데이터가 frozen dataclass라 같은 프로세스 안의 실수로 바뀔 위험은 낮다.
- **저장소 전체 게이트와 CI는 아직이다.** 통합 때 Windows에서 선언 게이트를 그대로 돌린다.
- `tools/brain_weekly_report.py`: 바뀐 `build_report`와 호환(`--help`, pyright 0 errors). 실제 run 폴더로 다시 돌리지는 않았다(측정 중 상태 파일을 열지 않기 위해). 출력 첫 표가 이제 균형표("미측정")다.
- 기존 모듈은 하위 호환으로만 바뀌었다(필드·인자 추가는 모두 기본값 있음, 기존 테스트 수정 없음).

## 지킨 것
- 측정과 겹치는 파일(`campaign_runner`, `funnel_power`, `null_pipeline`, `measure_funnel_power`, `space`, `market`, `spec`)은 수정하지 않음. `funnel_power`·`space`·`templates`는 행 필드와 계열 이름을 맞추려고 **읽기만** 했고 import하지 않음(값은 복사 + 출처 줄 번호 주석).
- 기준 숫자는 정하지 않음: 모든 임계값은 기본값 없는 인자. 제안값은 `PROPOSED_*` 상수로만 있고 기본값으로 쓰이지 않음(테스트로 확인). V1 판정 뒤 ADR로 등록.
- holdout·T0 원본·research.db·catalog.db에 쓰지도 읽지도 않음. 반사실 재생은 임시 DB만.
- 측정 결과 미리 보기 금지: 보고서·균형표 모두 끝나지 않은 측정의 통과 수를 읽지 않음.
- 보정 세트는 **실행하지 않았다**(무거운 작업, 측정 뒤).

## 통합 절차 (V0′·V1 판정 뒤, Claude Code에서)
1. 브랜치 `brain-parallel`을 main에서 만든다.
2. 이 폴더의 `src/quant_research/brain/`, `tests/brain/`, `tools/brain_replay.py`, `tools/brain_weekly_report.py`를 같은 경로로 복사한다. `docs-brain/*.md`는 `docs/brain/`로.
3. 선언 게이트를 그대로 돌리고, code-reviewer 리뷰 → CONFIRMED는 테스트로 재현해 수정.
4. **계열 이름 대조:** `calibration_set.KNOWN_FAMILIES`를 `strategy.templates.ALL_FAMILIES` + `funnel_power.MODEL_CELLS`와 비교하는 테스트를 저장소 안에서 추가(저장소 밖에서는 import 금지라 복사본).
5. **보정 세트 실행기 작성**(`tools/run_calibration_set.py` 제안): `funnel_power`의 조건 실행을 `Runner` 콜백으로 감싸고, 심은 결함 3종(lookahead·overfit·short_holdout)을 심는 경로를 만든다. 결함 경로는 하네스 코드 변경이라 별도 ADR.
6. **첫 보정 세트 실행**(기준선, 아래 예산) → 그 결과를 기준선으로 등록 → 회귀 판정은 그다음 실행부터.
7. ADR 초안: 실패 유형 세분, 가설 라이브러리·등록 규칙, 자율 등록 범위(D-34), 결정 규칙 시뮬레이터로 기준 숫자 고르는 절차, **메타인지 숫자(아래 "측정 뒤 정할 것")**.
8. 숫자 등록(V1 결과 근거): 방향 의존 비율, 제출 정책(min_p_pass 등), 닫기 규칙(시뮬레이터 권장 후보 → 사람 결정), 자율 등록 상한, 균형표 상·하한, 보정 세트 허용폭.
9. 연결(별도 단계): 캠페인 요약에 origin·hypothesis_id, 주간 보고서 예약 실행, 대시보드 균형표, 캠페인 보고서 첫 표를 균형표로.

## 보정 세트 실행 예산 추정
배치당 시간 근거: 8a 진단 14초(`working/2026-11-25-v25-8a-diagnosis.md`), V0′ 약 20초, V1 약 41~46초(394배치 4.5~5시간, `working/2026-12-01-parallel-work-split.md`). V1 채택 여부에 따라 배치당 시간이 달라지므로 첫 실행에서 실측한다.

| 세트 | 경우 × 반복 | 배치 | 14초 | 20초 | 45초 |
|---|---|---|---|---|---|
| 공간 변경 최소(`minimal_set(.., "space")`) | 5 × 8 | 40 | 9분 | 13분 | 30분 |
| 빠른 세트(`PROPOSED_SET` 전체) | 5 × 8 + 결함 3 × 4 | 52 | 12분 | 17분 | 39분 |
| 정밀 세트(반복 43 = `funnel_power.REPS`) | 8 × 43 | 344 | 1.3시간 | 1.9시간 | 4.3시간 |

- 권장: 코드·규칙·공간 변경마다 빠른 세트, 주 1회(또는 캠페인 재검토 시점) 정밀 세트. 빠른 세트(반복 8)는 Wilson 폭이 넓어 **큰 회귀만** 잡는다(8/8의 하한 약 0.68).
- 무거운 작업 줄(바꾸지 않는 것 8번)에 넣는다. 측정과 겹치지 않게.

## 통합 결과 (2026-12-03, 저장소 안, 계획 `docs/plans/2026-12-03-integration-brain-d0.md` 1단계)
- 옮긴 곳: `src/quant_research/brain/`(모듈 14개 + `hypotheses_seed.json`), `tests/brain/`, `tools/brain_replay.py`, `tools/brain_weekly_report.py`, 이 폴더(`docs/brain/`). 브랜치는 만들지 않고 `main`에서 옮겼다. 위 "통합 절차" 1~4에 해당한다. 5번부터는 하지 않았다.
- 원본과 다른 곳은 둘이다. `calibration_set.py`의 주석 2곳(복사 값의 출처 설명), `tools/brain_replay.py:125`의 타입 표시 한 줄(저장소 환경의 pyright가 `json.loads` 결과를 미상으로 봤다. 동작은 같다).
- **복사 값은 import로 바꾸지 않았다.** `validator.funnel_power`를 import하면 polars·optuna까지 올라오고 약 2초가 걸린다. 두뇌 모듈은 표준 라이브러리와 numpy만 쓰는 채로 두고, `tests/brain/test_repo_alignment.py`가 복사 값을 원본에 묶는다: `KNOWN_FAMILIES` == `templates.ALL_FAMILIES` ∪ `funnel_power.MODEL_CELLS`, `FAILED_CAUSES`, 세분 실패 유형이 가리키는 캠페인·메모리 원인 코드, `PROPOSED_SET`의 계열, `brain_replay.py`의 하네스 상수(`DAY_NS`·`WARMUP_DAYS`·`SHAPES`·`BLOCK_DAYS`·`seed_of`·예산·환경 id).
- 되돌림 실패 확인: "검증기까지 갔다"는 `cause == "candidate"`로 읽는다(`test_metacognition.py`의 기존 테스트와 대조 테스트), 닫기 규칙이 비어도 `runs`를 검사한다(`test_simulator_and_balance.py`의 기존 테스트).
- 저장소 환경의 결과: `pytest tests/brain` 124 passed(옮긴 117 + 대조 7), ruff·pyright strict 통과.
- `tools/brain_weekly_report.py`를 끝난 run 폴더(`C:/dev/qr-data/run`, 측정 파일 5개 모두 완료 지정)로 1회 실행했다. 출력은 저장소 밖 임시 폴더다. 균형표는 여섯 능력 모두 "미측정 / 미등록"으로 나온다. `--direction-share-min 0.3`은 시험 실행용 값이고 등록이 아니다(도구 docstring의 예시 값).
- 남은 것: `hit_ledger.record`의 해시 위조 대책(위 "남은 지적"), `brain_replay.py`가 V1 예산과 `quote_volume`을 재현하지 못함, `balance.funnel_facts`(누적 단계값)와 `outcome_of`(`cause`)의 셈 기준 차이, 보정 세트 실행기와 첫 실행, 숫자의 ADR 등록, 캠페인 연결.
