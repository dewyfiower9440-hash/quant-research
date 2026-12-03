---
status: done
task: integ1
---

# 통합 ①: code-brain·code-d0를 저장소로 옮긴다

## 목표
저장소 밖에서 만든 두 결과물(두뇌 부품 `C:/dev/auto/code-brain`, D0 수집기 `C:/dev/auto/code-d0`)을 저장소로 옮기고, 선언 게이트와 CI를 한 번에 통과시킨 뒤 커밋한다. D0 예약 작업의 전환 명령은 준비만 한다(실행은 사용자).
비목표: 예약 작업의 등록·변경·실행·중지, D0의 실제 실행(`--once` 포함)과 네트워크 호출, `C:/dev/qr-data/d0`에 쓰기, T0 수집기(`capture/`)의 동작 변경, 검증기 규칙(ADR-042)·하드 한도(D-09)·trial 회계·holdout의 변경, 기준 숫자의 등록(두뇌의 `PROPOSED_*`는 상수로만 둔다), research.db·catalog.db 쓰기, 보정 세트 실행기와 첫 실행, `hit_ledger`의 해시 위조 대책, 선언 게이트 명령의 변경.

## 승인 근거
- 최종 보고서 `C:/dev/auto/working/2026-12-01-final-direction-report.md` §12.2(범위·필수 확인·완료 기준), §17 결정 7(D0 Upbit 종목)·결정 8(게이트 단축 시험).
- 사용자 지시(2026-12-03): 단계 0~5와 정지점 (a) 계획 승인, (b) xdist 결과, (c) 커밋 뒤 전환 안내.
- push: 사용자 지시의 5단계가 "push → CI 통과 확인 → `git fsck` → HEAD == origin/main"을 명시했다. **이 계획을 승인하면 5단계의 `git push origin main`을 허용한 것으로 기록한다.** 그 밖의 push는 없다.

## 변경 범위
- `src/quant_research/brain/**`
- `src/quant_research/d0/**`
- `src/quant_research/validator/funnel_power.py`
- `tests/brain/**`
- `tests/d0/**`
- `tests/validator/**`
- `tests/powershell/**`
- `tools/**`
- `docs/**`
- `pyproject.toml`
- `uv.lock`
- `CLAUDE.md`
- `.github/workflows/ci.yml`

## 데이터 변경 범위
- `C:/dev/audit-tmp/integ1/**` (주간 보고서 1회 실행의 출력, xdist 시간 기록)
- 읽기만: `C:/dev/auto/code-brain/**`, `C:/dev/auto/code-d0/**`, `C:/dev/qr-data/run/**`(캠페인 상태와 끝난 funnel-power 상태 파일)
- 건드리지 않음: `C:/dev/qr-data/d0`, `C:/dev/qr-data/raw`, `validator.db`, `validator-trials.db`, research.db, catalog.db, `C:/Project`, Obsidian 폴더

## 조사 결과 (2026-12-03, 읽기만)
- 두뇌: src 15개(모듈 14 + `hypotheses_seed.json`), 테스트 7개(117 passed, 저장소 밖 venv), 도구 2개, 문서 3개. 저장소의 ruff 규칙으로 돌리면 걸리는 것이 없다(테스트의 S101은 저장소 설정이 이미 무시). 억제 주석은 `replay.py:139`의 `# noqa: S311` 하나다.
- 두뇌의 복사 값은 오늘 저장소 원본과 모두 같다. `calibration_set.KNOWN_FAMILIES`(16개) == `templates.ALL_FAMILIES`(14개, `strategy/templates.py:29`) ∪ `funnel_power.MODEL_CELLS`(`validator/funnel_power.py:35`). 이것을 저장소 원본과 대조하는 테스트는 아직 없다.
- 두뇌의 두 필수 확인은 저장소 밖 테스트가 이미 있다: `cause == "candidate"` 판정(`tests/brain/test_metacognition.py:531-545`), 규칙이 비어도 runs 검사(`tests/brain/test_simulator_and_balance.py:203-212`).
- `tools/brain_replay.py`는 V0′ 방식만 재현한다(V1 예산과 `quote_volume` 인자가 없다). 이번에 고치지 않고 "남은 것"에 적는다.
- `tools/brain_weekly_report.py`는 기본 출력 경로가 없다(`--out` 필수). `--direction-share-min`(기준 숫자)도 필수 인자다.
- D0: src 5개(1,371줄), 테스트 1개 파일(58개 함수, 네트워크는 `httpx.MockTransport`, 경로는 `tmp_path`). 의존성은 httpx·structlog뿐이고 저장소에 이미 있다. 저장소는 httpx 0.28.1로 잠겨 있고 D0는 0.29.0에서 시험했다.
- D0와 `capture/`의 겹침은 어느 것도 동작이 같지 않다.
  - 상태 코드 분류: D0는 418을 두 거래소 모두 영구 정지 파일로, 429를 거래소별 쿨다운 파일로 처리한다. 저장소는 프로세스 안 재시도다(`capture/ratelimit.py:46-49`, `capture/http.py:91-93`).
  - weight: D0는 분당 120의 공유 원장과 60% 초과 시 주기 종료, 저장소는 80%에서 다음 분까지 대기.
  - 잠금: D0는 나이 기준으로 넘겨받는 파일 잠금, 저장소 `InstanceLock`은 OS 잠금이라 넘겨받기가 없다.
  - 시계: 규약(서버 − 로컬 중간값, 250ms)은 같지만 D0는 fapi 1회 측정, 저장소는 현물 3회 중 최소 RTT·정수 ms.
  - 쓰기: D0는 실행당 gzip part를 원자적으로, 저장소는 시간 단위 append.
  - 같은 것은 Upbit `Remaining-Req` 파싱 함수 하나뿐이다.
- 지금의 `qr-d0-*` 4개: `C:/dev/auto/code-d0/.venv/Scripts/python.exe -m d0.cli --once <job>`, 작업 폴더 code-d0, S4U, RunLevel Limited, IgnoreNew, 실행 제한 2시간, StartWhenAvailable, 배터리에서도 시작. 저장소의 기존 등록 스크립트는 Interactive·`pythonw.exe`라 형식이 다르다.
- `_state`에는 초봉 커서가 16종목 있다(상위 10이 날마다 바뀌어 누적됐다). `upbit-top.json`은 `{"markets": [...], "at_ns": int}`이고 `1d` 작업만 갱신한다.
- `tools/measure_funnel_power.py:372`가 설정 파일을 조건 없이 쓴다. 도구의 `main`을 도는 테스트는 없다.
- CI는 `uv sync --locked` 뒤 `pytest -q --cov`를 그대로 돈다. xdist를 dev 의존성에 넣어도 CI 명령은 바뀌지 않는다(`uv.lock`은 맞아야 한다).

## 가정
- 저장소는 `e6000a8`, 작업 트리 깨끗, 측정·캠페인이 돌지 않는다(보고서 §16.1).
- 브랜치를 따로 만들지 않고 `main`에서 작업한다(저장소의 단독 작업 방식). 커밋은 5단계에서만 한다. 그 전까지 변경은 작업 트리에만 있다.
- D0의 종목 규칙 변경은 저장소 코드에만 들어간다. 지금 도는 code-d0는 옛 규칙으로 계속 돈다(사용자가 전환할 때까지).
- 진행 중인 계획 `2026-11-24-v25-power-first.md`는 남은 단계가 보고서 §12로 넘어갔다. 한 저장소에 진행 중 계획은 하나여야 하므로, 이 계획을 `in-progress`로 저장하기 전에 그 계획을 `blocked`(사유: 최종 보고서 §12로 대체)로 둔다. 사용자가 다른 처리를 원하면 승인 메모로 알려 준다.

## 선택한 접근
**D0는 독립 패키지 `quant_research.d0`로 옮기고 `capture/`를 import하지 않는다.** 겹치는 부품의 동작이 하나도 같지 않고(위 조사), T0와 코드를 나누면 한쪽의 수정이 다른 쪽의 동작을 바꿀 수 있다. 수집기 최우선 원칙(D0 결함이 T0를 멈추면 안 된다)에는 "코드도 프로세스도 따로"가 가장 단순하다.
- 기각 A: `capture/d0_*.py`로 넣고 `Fetcher`·`ClockReference`·`InstanceLock`을 쓴다(code-d0 README의 옛 안). 418·429·weight·잠금 동작이 달라지고 기록 형식의 연속성이 흔들린다.
- 기각 B: `Remaining-Req` 파싱만 `capture.ratelimit`에서 가져온다. 동작은 같지만 T0 모듈에 대한 의존이 생긴다. 얻는 것은 7줄이다.
- `git_sha`만은 저장소의 기존 함수(`capture.run.git_sha`)를 쓰는 것을 구현 때 확인한다. import가 `capture.run` 전체를 끌어와 시작 시간이나 부작용이 생기면 D0 안에 같은 동작의 작은 함수를 두고 두 값을 대조하는 테스트로 묶는다.

두뇌는 같은 경로로 옮긴다. 복사 값 가운데 계열 이름(`KNOWN_FAMILIES`)과 실패 원인(`FAILED_CAUSES`)은 저장소 원본을 import하도록 바꾼다(`brain` → `strategy.templates`, `validator.funnel_power`). import가 순환이나 무거운 의존을 만들면 복사 값을 두고 대조 테스트로 묶는다. 도구의 상수 복사(`brain_replay.py`)는 그대로 두고 대조 테스트로 묶는다.

## 파일 대응표
| 원본 | 저장소 경로 | 비고 |
|---|---|---|
| `code-brain/src/quant_research/brain/*.py` (14개), `hypotheses_seed.json` | `src/quant_research/brain/` | 같은 이름. `calibration_set.py`만 import 변경 |
| `code-brain/tests/brain/test_*.py` (7개) | `tests/brain/` | `__init__.py` 추가(저장소 관례) |
| (신규) | `tests/brain/test_repo_alignment.py` | 필수 확인 (a), 도구 상수 대조 |
| `code-brain/tools/brain_replay.py`, `brain_weekly_report.py` | `tools/` | 같은 이름 |
| `code-brain/docs-brain/*.md` (3개) | `docs/brain/` | `README-integration.md`에는 통합 결과를 덧붙인다 |
| `code-d0/src/d0/{__init__,budget,net,store,jobs,cli}.py` | `src/quant_research/d0/` | import를 `quant_research.d0`로, `collector_version` 올림, `git_sha` 채움 |
| `code-d0/tests/test_d0.py` | `tests/d0/test_d0.py` (+ `__init__.py`) | import만 바꾼다. 테스트를 지우거나 완화하지 않는다 |
| (신규) | `tests/d0/test_root_guard.py`, `tests/d0/test_upbit_markets.py`, `tests/d0/test_cli.py` | Open items와 cli의 종료 코드 |
| `code-d0/README.md` | `docs/d0.md` | 명령·경로를 저장소 기준으로, 전환·되돌림 절차 포함 |
| (신규) | `tools/register_d0_task.ps1` | 실행하지 않는다. `-WhatIf`로만 확인 |
| (신규) | `tests/powershell/RegisterTasks.Tests.ps1`에 Describe 추가 | 게이트·CI 밖(기존 관례) |
| (수정) | `tools/measure_funnel_power.py`, `src/quant_research/validator/funnel_power.py`, `tests/validator/test_funnel_setup_write.py` | 3단계 |
| (수정) | `pyproject.toml`, `uv.lock` | `pytest-xdist` dev 의존성 |
| (수정) | `CLAUDE.md`, `docs/test-results.md`, `docs/progress.md` | 프로젝트 지도, CI 행, Gotchas |

## D0 모듈 배치안
- 패키지: `quant_research.d0` (`budget`, `net`, `store`, `jobs`, `cli`). 실행은 `python -m quant_research.d0.cli --once <job>`. `[project.scripts]`에는 넣지 않는다(예약 작업은 인터프리터를 직접 부른다).
- 기록 형식은 그대로다: 헤더 키(`format` 2, `source`, `collector_version`, `git_sha`, `created_ns`, `pid`, `part_id`, `job`), 레코드 키, part 경로 `<root>/<source>/_parts/<일>/<ns>-<pid>.jsonl.gz`, gzip 수준과 일 합치기. 바뀌는 값은 둘이다: `collector_version` `d0-0.1.0` → `d0-0.2.0`, `git_sha` null → 저장소의 커밋 해시(읽지 못하면 null).
- 그대로 두는 보호 장치: 418 정지 파일(`_state/STOP-418.json`, 실패 시 `STOP-418.flag`와 즉시 종료), 분당 120의 공유 weight 원장, 429 쿨다운 파일, used-weight 60% 초과 시 주기 종료, Upbit candle 그룹 제한(초당 5회 이하, `sec` 5 미만이면 다음 초까지 대기), 5xx 재시도 2회. 기본 루트 `C:/dev/qr-data/d0`, 종료 코드 0·2·3·4.
- `--root` 거부: 지금의 `raw` 거부에 더해, 루트나 그 조상 폴더에 `.git`이 있으면 거부한다(저장소 `C:/dev/auto/code`와 그 아래 전부가 여기에 걸린다). 거부는 추적 출력 없이 종료 코드 2와 한 줄 메시지로 끝낸다(지금은 잡히지 않는 예외로 1). 테스트: 저장소 루트, 저장소 하위 폴더, `.git`이 있는 임시 폴더, 정상 폴더.
- 로그 이름(`d0`), User-Agent, 경보 키는 그대로 둔다(기존 로그와 이어진다).

## 결정 7: Upbit 고정 종목 (제안)
규칙(코드): 대상 = 고정 목록 + 덧붙임 목록, 합쳐서 10개 이하(지금 예산 `UPBIT_TOP_N = 10` 그대로).
- **고정 목록(제안 6개):** `KRW-BTC`, `KRW-ETH`, `KRW-XRP`, `KRW-SOL`, `KRW-USDT`, `KRW-DOGE`. 순위와 무관하게 항상 받는다. `/v1/market/all`에 없는 종목은 그 실행에서만 건너뛴다(목록에서 지우지 않는다).
- **덧붙임(4자리):** `1d` 작업이 24시간 거래대금 순위를 낼 때, 고정 목록에 없는 종목을 빈자리에 넣는다. **한 번 들어간 종목은 빠지지 않는다.** 자리가 다 차면 더 넣지 않는다. 상장 폐지로 `/v1/market/all`에서 사라진 종목만 자리를 비운다(기록은 남긴다).
- **"장기 거래대금 상위"의 구현:** 하루 순위는 흔들린다(이틀에 16종목이 지나갔다). 그래서 빈자리는 하루 1위가 아니라 **최근 7번의 `1d` 순위에서 상위 10에 든 횟수가 가장 많은 종목**(동률이면 최근 순위)으로 채운다. 횟수는 상태 파일에 쌓는다. 네트워크 호출은 지금과 같다.
- **첫 전환 때의 씨앗:** 전환 시점의 `upbit-top.json`에 있는 종목 가운데 고정 목록에 없는 앞의 4개를 덧붙임 자리에 넣는다. 지금까지 한 번이라도 들어갔던 16종목 전부를 유지하면 예산 10을 넘으므로 "유지"는 새 규칙이 시작된 뒤부터 적용한다. 빠지는 종목의 커서 파일과 받은 데이터는 그대로 둔다(지우지 않는다. 증분만 멈춘다).
- **상태 호환:** `_state/upbit-top.json`은 `markets`(대상 전체, 지금과 같은 뜻)와 `at_ns`를 그대로 두고, `fixed`·`sticky`·`seen`(종목별 최근 7회 기록) 키를 더한다. 옛 코드(code-d0)는 `markets`만 읽으므로 되돌려도 돈다. 새 키가 없는 옛 파일을 읽으면 위 씨앗 규칙을 적용한다.
- 테스트: 고정 종목이 순위 밖이어도 포함, 덧붙임은 한 번 들어가면 유지, 합이 10을 넘지 않음, 옛 형식 파일에서 시작, 사라진 종목 처리, 동률 규칙, 상태 파일 왕복.

## 단계
한 턴에 파일 5개 이내로 나눈다. 중간 턴에서는 그 파일의 `ruff`와 해당 `pytest`만 돌린다. 전체 게이트는 5단계에서 한 번이다.

- [x] 1. **두뇌 이식.** (1-1) `brain/`의 5개: `__init__`, `utility`, `decisions`, `hypotheses`, `hypotheses_seed.json`. (1-2) 5개: `hit_ledger`, `failure_types`, `replay`, `review_report`, `power_statement`. (1-3) 5개: `calibration_curve`, `calibration_set`(import 변경), `absence_ledger`, `balance`, `simulator`. (1-4) 테스트 4개 + `__init__`. (1-5) 테스트 3개 + `test_repo_alignment.py`. (1-6) 도구 2개 + `docs/brain/` 3개. 끝에 `tools/brain_weekly_report.py`를 `--run C:/dev/qr-data/run --out C:/dev/audit-tmp/integ1/weekly`로 1회 실행한다(끝난 상태 파일만 `--complete`로 지정. 행 수·오류·시간만 읽는 도구다). — 테스트: 옮긴 117개, (a) `KNOWN_FAMILIES` == `ALL_FAMILIES` ∪ `MODEL_CELLS`, (b) `cause == "candidate"` 판정과 빈 규칙의 runs 검사(이미 있는 두 테스트가 저장소 안에서 도는 것을 확인하고, 없는 경계가 있으면 더한다), `brain_replay.py`의 복사 상수와 `measure_funnel_power.py`의 값 대조, `PROPOSED_*`가 어떤 함수의 기본값도 아님(이미 있는 테스트 확인) — 검증: `uv run ruff check src/quant_research/brain tests/brain tools/brain_replay.py tools/brain_weekly_report.py`, `uv run pytest -q tests/brain`, `uv run pyright tools/brain_replay.py tools/brain_weekly_report.py`
- [x] 2. **D0 이식.** (2-1) `d0/`의 6개 파일(import, 버전, `git_sha`). (2-2) `tests/d0/test_d0.py`와 `__init__`(import만 변경), 58개가 그대로 통과하는지 확인. (2-3) `--root` 거부 + `test_root_guard.py` + `test_cli.py`. (2-4) Upbit 종목 규칙(`jobs.py`) + `test_upbit_markets.py`. (2-5) `tools/register_d0_task.ps1` + Pester Describe + `docs/d0.md`. — 테스트: 위 "D0 모듈 배치안"과 "결정 7"의 목록, 헤더 키와 part 경로가 옛 값과 같음(고정 기대값), `collector_version`과 `git_sha` — 검증: `uv run ruff check src/quant_research/d0 tests/d0`, `uv run pytest -q tests/d0`, PSScriptAnalyzer와 `Invoke-Pester -Path tests/powershell`(스크립트는 `-WhatIf`로만)
- [x] 3. **하네스 `--setup` 수정.** 쓸지 말지를 정하는 순수 함수를 `validator/funnel_power.py`에 둔다(입력: 읽은 설정, 실행 뒤의 설정, 실행 종류. 출력: 쓴다/안 쓴다). 규칙: 읽은 내용과 같으면 쓰지 않는다, `--funnel v1`은 쓰지 않는다. 도구는 그 함수의 답대로만 쓴다. 측정 로직과 행 필드는 바꾸지 않는다. — 테스트(`tests/validator/test_funnel_setup_write.py`): 같은 설정이면 쓰지 않음, 새 키(강도·거래대금·시작 N)가 생기면 씀, v1은 어떤 경우에도 쓰지 않음, 그리고 도구가 쓰는 저장 경로를 같은 설정으로 두 번 지나도 파일의 바이트와 수정 시각이 그대로임 — 검증: `uv run pytest -q tests/validator`, `uv run pyright tools/measure_funnel_power.py`
- [x] 4. **게이트 단축 시험(결정 8, M7). ⏸ 결과 보고 뒤 멈춘다.** `uv add --dev pytest-xdist`로 `pyproject.toml`과 `uv.lock`을 갱신한다. 같은 PC에서 `uv run pytest -q` 직렬 1회, `-n auto` 3회, `-n 4` 1회, `--cov`를 붙인 `-n auto` 1회를 돌려 시간·실패·불안정 테스트를 표로 보고한다(사용자 메모 2026-12-03). 선언 게이트 명령은 바꾸지 않는다. 직렬 실행이 20분 도구 제한에 걸리면 멈추고 사용자가 돌릴 명령을 준다. — 검증: 표와 원출력(`C:/dev/audit-tmp/integ1/xdist/`)
- [x] 5. **게이트·리뷰·커밋.** 선언 게이트 1회(20분 제한에 걸리면 사용자에게 명령을 주고 결과를 받는다) → `code-reviewer` 1회(CONFIRMED high·medium만 테스트로 재현해 고치고, 고친 부분만 재리뷰) → 고쳤으면 게이트 다시 → 커밋 4개(brain / d0 / harness setup / xdist·docs) → push → CI → `docs/test-results.md`에 CI 행을 넣는 커밋 → 매 커밋 뒤 `git fsck --no-dangling`과 `git rev-parse HEAD` == `git rev-parse origin/main` 확인. ⏸ 끝에 전환 안내(사용자가 실행할 PowerShell 순서와 되돌림)를 보고하고 멈춘다. — 검증: 게이트 exit 0, CI run id, fsck, 해시 일치
- [x] 6. **게이트를 `-n 4`로 전환(사용자 결정 2026-12-03, 범위 추가: `.github/workflows/ci.yml`).** 한 커밋에 담는다. (6-1) 재리뷰 low 3건: 같은 UTC 날에는 부재 횟수를 올리지 않는다(`d0/jobs.py`, 상태 키 `absent_day`), 이름 필터가 버린 개수를 경고 로그로 남긴다(`d0.upbit_names_dropped`, 이름은 넣지 않는다), `_build_sha.txt`의 UTF-8 BOM을 수집기(`d0/store.py`)와 `tools/register_d0_task.ps1`이 똑같이 떼고 판정한다(스크립트는 바이트로 읽어 파일 전체가 40자 16진수인지 본다. UTF-16은 양쪽 모두 "커밋 id 아님"). (6-2) `CLAUDE.md`의 `gate:` 줄과 `.github/workflows/ci.yml`의 pytest 줄을 `uv run pytest -q --cov -n 4`로 바꾼다. ci.yml에서 바꾸는 것은 그 한 줄뿐이다(액션 고정, 권한, 감사 단계는 그대로). (6-3) 새 게이트를 1회 통과시킨다 → 고친 부분만 `code-reviewer` 재리뷰 → 커밋 → push → CI → `git fsck --no-dangling`과 HEAD == origin/main → `docs/test-results.md`에 run id 기록. ⏸ 전환 안내에서 멈춘다. — 테스트: 같은 날 두 번의 순위는 부재 1회, 버린 이름의 개수 로그, BOM·UTF-16·두 줄 파일의 판정이 수집기와 스크립트에서 같음(pytest와 Pester) — 검증: `uv run ruff check . && uv run ruff format --check . && uv run pyright && uv run pytest -q --cov -n 4` exit 0, CI run id(push 이벤트, 워크플로 ci, 같은 SHA), fsck, 해시 일치

## `tools/register_d0_task.ps1` (실행하지 않는다)
- 기존 4개와 같은 이름(`qr-d0-1m`, `-1h`, `-1d`, `-upbit-sec`), 같은 시작 시각과 주기, S4U, RunLevel Limited, IgnoreNew, 실행 제한 2시간, StartWhenAvailable, 배터리 허용. 바뀌는 것은 실행 파일(`<EnvDir>/Scripts/python.exe`), 인자(`-m quant_research.d0.cli --once <job>`), 작업 폴더(`<Project>`)다.
- 순서: (1) 기존 4개를 Disable, (2) 실행 중인 인스턴스가 끝날 때까지 기다림(제한 시간 뒤에는 멈추고 알림. 강제 종료하지 않는다), (3) `-Force`로 같은 이름에 다시 등록(같은 이름이라 두 벌이 함께 있을 수 없다), (4) 상태 출력.
- `-WhatIf` 지원, `-Rollback` 스위치(같은 순서로 code-d0 경로를 다시 등록), 인터프리터가 없으면 등록 전에 실패.
- 인터프리터(사용자 메모 2026-12-03): `-EnvDir`의 기본값은 D0 전용 고정 환경 `C:/dev/qr-d0-env`다(`<EnvDir>/Scripts/python.exe`). T0의 `C:/dev/qr-collector-env`와 공유하지 않고, 저장소의 개발용 `.venv`도 쓰지 않는다(`uv sync`·`uv add`가 도는 동안 실행이 깨지는 것을 피한다. T0가 2026-11-09에 겪은 종류). 환경을 만드는 명령은 `docs/d0.md`의 전환 절차에만 쓴다. 이 작업에서 환경을 만들지 않는다. 환경이 없으면 스크립트는 등록 전에 실패한다.

## 확정된 결정 (사용자 메모 2026-12-03)
1. Upbit 고정 목록: 6종목(BTC, ETH, XRP, SOL, USDT, DOGE) + 덧붙임 4자리.
2. "장기 거래대금"의 창: 최근 7번의 `1d` 순위.
3. D0 예약 작업의 인터프리터: D0 전용 고정 환경 `C:/dev/qr-d0-env`(위).
4. 주간 보고서 1회 실행의 `--direction-share-min`: 두뇌 설계 문서의 제안값을 "시험 실행용, 등록 아님"으로 표시해 쓴다.
5. 옛 계획 `v25-power-first`: `blocked`(사유: 최종 보고서 §12로 대체).
6. `qr-campaign`은 사용자가 Disable했다(결정 9). 이 작업은 예약 작업의 상태를 바꾸지 않는다.

## 턴 시작마다 하는 확인 (하나라도 아니면 멈추고 보고한다)
- `git rev-parse HEAD`가 읽히고 `git status`가 지난 턴에 남긴 변경과 같다.
- `qr-campaign`의 State가 Disabled다(읽기만).
- 측정 프로세스가 없다(`measure_funnel_power`, `run_campaign`을 명령줄에 가진 프로세스 0개. 읽기만).

## 리스크와 대응
- **작업 트리에 여러 턴의 미커밋 변경이 쌓인다.** 노트북이 비정상 종료돼도 파일은 디스크에 남지만 git 참조가 깨질 수 있다. 턴 시작마다 `git status`와 `git rev-parse HEAD`를 확인한다. 깨졌으면 고치지 않고 보고한다.
- **옮긴 뒤에도 code-d0가 옛 코드로 계속 돈다.** 저장소의 D0는 전환 전까지 실행되지 않는다. 두 벌이 함께 도는 일은 등록 스크립트의 순서(Disable → 대기 → 같은 이름 재등록)로 막는다.
- **httpx 버전 차이(저장소 0.28.1, D0 시험 0.29.0).** 테스트 58개가 저장소 환경에서 통과하는지로 확인한다. 실패하면 멈추고 보고한다(의존성 올리기는 이 계획 밖).
- **xdist에서만 실패하는 테스트.** 표에 그대로 적는다. 테스트를 고치거나 빼지 않는다. 채택은 사용자 결정이다.
- **4단계의 `uv add`가 저장소 `.venv`를 바꾼다.** D0 작업은 지금 code-d0의 `.venv`로, 전환 뒤에는 전용 환경으로 돌므로 영향이 없다.
- **두뇌가 저장소 모듈을 import하면서 생기는 순환·무게.** 생기면 복사 값을 유지하고 대조 테스트로 묶는다.
- **게이트가 20분을 넘는다.** 사용자가 별도 PowerShell에서 돌리고 결과를 알려 준다(보고서 §13.2).
- **되돌림.** 커밋 전: 새 파일을 지우고 수정 파일 4개(`tools/measure_funnel_power.py`, `validator/funnel_power.py`, `pyproject.toml`, `uv.lock`)를 되돌린다. 커밋 뒤: 커밋 단위 `git revert`(강제 push 없음). 예약 작업: `register_d0_task.ps1 -Rollback`. D0 데이터와 상태 파일은 새 키가 더해질 뿐이라 옛 코드가 그대로 읽는다.

## 영향 범위
- 새 패키지 2개(`quant_research.brain`, `quant_research.d0`), 도구 3개, 문서 `docs/brain/`·`docs/d0.md`, dev 의존성 1개(`pytest-xdist`).
- 바뀌는 기존 동작은 하나다: 측정 도구가 설정 파일을 바뀔 때만 쓴다(v1은 쓰지 않는다).
- `capture/`, 검증기, 캠페인, 판정 규칙은 변경 없음. CI 명령 변경 없음.

## 남은 것 (이 계획에서 하지 않는다)
- `hit_ledger.record`의 해시 검사는 등록 값 세 필드를 함께 바꾸는 위조를 막지 못한다(등록 해시를 결과 전에 저장소 밖 기록에 남기는 방식이 권장안).
- `tools/brain_replay.py`는 V1 예산과 `quote_volume`을 재현하지 못한다.
- `balance.funnel_facts`는 누적 `stages.candidate`로 세고 `calibration_set.outcome_of`는 `cause`로 센다(지금 하네스에서는 같은 값).
- 보정 세트 실행기와 첫 실행, 두뇌 숫자의 ADR 등록, 캠페인 연결.
- D0: insuranceBalance·옵션 OI의 weight 재측정, `to` 인자 형식의 수동 확인, 지연 정책과 `seal_window` 등록(그 전에는 연구가 D0 데이터를 읽지 않는다).
- `docs/test-results.md`의 `e6000a8` 행(run 46765913307)은 5단계의 문서 커밋에 함께 넣는다.

## 검증
- 중간: 단계별 명령(위).
- 끝: `uv run ruff check . && uv run ruff format --check . && uv run pyright && uv run pytest -q --cov`를 저장소 루트에서 단독으로, 포그라운드로 → 커밋 → push → CI(push 이벤트, 워크플로 ci, 같은 SHA) → `git fsck --no-dangling` → HEAD == origin/main.
- D0의 실제 동작 확인(`--once` 1회, 로그, T0 heartbeat)은 사용자가 전환할 때 한다.

## 진행 기록
- 2026-12-03 단계 5·6 완료: 커밋 `feed94f`(brain), `ae32754`(d0), `4395806`(harness setup), `a107ec4`(xdist·docs), `1c7ed1d`(게이트 `-n 4` + D0 후속 3건). 다섯 커밋 모두 push, CI 통과(run 47037840010, 47037848576, 47037881599, 47037891539, 47042918315), 커밋마다 `git fsck --no-dangling` 통과와 HEAD == origin/main 확인. `1c7ed1d`의 게이트는 선언이 바뀐 커밋이라 새 명령(1560 passed in 442.37s)과 옛 명령(1560 passed in 894.65s)을 같은 내용에서 모두 세션 안 포그라운드로 돌렸다(커버리지 95.09%). CI의 `-n 4`는 1560 passed in 65.14s. 재리뷰(판정 ship)의 low 4건: (F1) 부재를 UTC 날 문자열로 세므로, 놓친 `1d`를 00:00 UTC 전에 따라잡은 실행과 곧 이어지는 정시 실행은 서로 다른 날로 세어진다 — 고치지 않고 `docs/d0.md`의 문구와 Open items에 적었다(시각 간격으로 세는 안은 사용자 결정). (F2) CI의 `-n 4`에서 `tests/capture/test_run_orchestration.py`의 벽시계 한도가 흔들릴 수 있다 — 첫 CI에서는 통과, Open items에 기록. (F3) `CLAUDE.md`의 "four workers about 3"은 커버리지 없는 값이었다 — "about 7 with coverage and about 3 without"로 고쳤다. (F4) 커밋 id 뒤의 제어 문자 한 바이트를 Python은 떼고 스크립트는 떼지 않는다(스크립트가 더 엄격한 쪽) — 고치지 않았다. 예약 작업은 건드리지 않았다(`qr-d0-*` 4개는 여전히 code-d0를 실행한다). 남은 것은 사용자가 하는 전환(`docs/d0.md`의 "Switch the tasks")과 위 "남은 것" 절이다.
- 2026-12-03 범위 추가와 재승인 요청: 단계 1~4는 끝났고 단계 5의 커밋 4개(`feed94f`, `ae32754`, `4395806`, `a107ec4`)는 push와 CI까지 통과했다(run 47037840010, 47037848576, 47037881599, 47037891539. 커밋마다 fsck 통과, HEAD == origin/main). 사용자 결정(2026-12-03: "xdist 채택, `-n 4`. ci.yml 변경을 이 계획의 범위에 추가하는 것을 승인한다", "전환 커밋에 재리뷰 low 3건을 함께 넣는다")에 따라 `## 변경 범위`에 `.github/workflows/ci.yml`을, `## 단계`에 6번을 더했다. 그 밖의 본문은 그대로다. 이미 한 일(미커밋): 6-1의 세 수정과 테스트(`pytest tests/d0 -n 4` 149 passed, Pester 18 passed, 실제 `qr-d0-*` 정의 그대로), `docs/d0.md` 갱신, `CLAUDE.md`의 gate 줄. 남은 일: `ci.yml`의 pytest 한 줄, 새 게이트 1회, 재리뷰, 커밋·push·CI·fsck, `docs/test-results.md`.
- 2026-12-03 단계 5(게이트와 커밋): 재리뷰(low 4건의 수정)는 네 항목 모두 resolved, 판정 ship, 새 low 3건(같은 날 두 번의 순위가 부재 2회로 세어짐, 이름 필터가 버린 개수가 로그에 없음, BOM이 붙은 `_build_sha.txt`를 스크립트와 수집기가 다르게 봄). 사용자가 별도 PowerShell에서 선언 게이트를 돌렸다: ruff·format(388파일)·pyright 통과, 1548 passed in 574.49s, 커버리지 95.08%. 커밋 4개(brain / d0 / harness setup / xdist·docs)로 나눠 커밋마다 push, `git fsck --no-dangling`, HEAD == origin/main을 확인한다. 사용자 결정(2026-12-03): 그 뒤 게이트를 `-n 4`로 바꾸는 커밋에 위 low 3건을 함께 넣고(같은 UTC 날에는 부재 횟수를 올리지 않음, 버린 이름의 개수를 경고 로그로, BOM은 스크립트와 수집기 모두 제거), 그 커밋의 게이트는 `-n 4`로 한 번 통과시킨 뒤 CI까지 확인하고 전환 안내에서 멈춘다.
- 2026-12-03 단계 5(리뷰의 low 4건, 사용자 지시로 게이트 전에 수정): (1) `tests/d0/test_cli_main.py`의 `time.time` 모의를 읽을 때마다 1초씩 가는 시계로 바꿨다(호출 순서가 달라져도 무한 루프가 되지 않는다). (2) `tests/d0/test_cli.py`의 저장소 루트 비교는 `d0-out`이 없음과 "새로 생긴 것 가운데 `.coverage*`가 아닌 것이 없음"으로 바꿨다. (3) `tools/register_d0_task.ps1`은 `_build_sha.txt`가 비었거나 40자 16진수가 아니어도 경고만 하고 계속한다. (4) Upbit 종목 이름은 `^KRW-[A-Z0-9]+$`만 받는다(거래소 응답과 상태 파일 모두, ticker 응답은 물어본 종목만). 덧붙임 자리는 `/v1/market/all`에 연속 2번의 `1d` 순위 동안 없을 때만 비운다: 1번 부재는 상태의 `absent`에 횟수만 적고 그 실행의 요청에서만 빠지며, 돌아오면 0부터 다시 센다. 상태의 `sticky` 중복도 한 자리로 센다. 계획의 "결정 7"에서 "사라진 종목만 자리를 비운다"가 "연속 2회 부재"로 바뀌었다(사용자 결정 2026-12-03). 1번 부재의 기록 위치는 `seen`(일일 상위 목록)이 아니라 새 키 `absent`다(뜻이 다른 값을 섞지 않기 위해). `pytest tests/d0` 137 passed(직렬, 그리고 `-n 4 --cov`), Pester 13 passed, PSScriptAnalyzer 0.
- 2026-12-03 단계 5(리뷰): `code-reviewer`(판정 ship: high 0, medium 1, low 8)와 `security-auditor`(커밋 가능: critical·high 0, medium 1, low 4, info 5)를 1회씩 돌렸다. 사용자 지시대로 medium 2건만 고쳤다. (M1, 리뷰) `tools/register_d0_task.ps1`: 재등록이 중간에 실패하면 네 작업이 Disabled인 채 안내 없이 끝났다 → try/catch로 "등록된 것 / 아직 DISABLED인 것 / 되돌리는 명령"을 오류에 넣고 끝에 상태를 출력한다. 재현 테스트는 Pester에서 작업 cmdlet을 모의로 바꿔 넣었고(실제 작업에 닿지 않게 `-TaskPrefix` 인자를 더해 테스트는 다른 접두어를 쓴다), Pester 9 passed, 실행 전후 `qr-d0-*` 정의 동일. (M2, 보안 + 사용자 메모) `docs/d0.md`의 기본 설치를 잠금 기준으로 바꿨다: `uv export --frozen --no-dev --no-hashes --no-emit-project` → requirements 설치 → 프로젝트 `--no-deps` 복사 설치 → `_build_sha.txt`. 범위 기준 설치는 대안으로 내렸다. `--no-emit-project`는 사용자 메모에 없었지만 넣었다(없으면 export 첫 줄이 `-e .`이라 editable 설치가 된다. 출력으로 확인). 고치지 않고 남긴 low: 빈 `_build_sha.txt`에서 스크립트가 예외로 끝남, `test_cli_main.py`의 `time.time` 모의가 어긋나면 무한 루프, `test_cli.py`의 저장소 루트 목록 비교가 `-n 4 --cov`에서 흔들릴 수 있음, Upbit 종목 이름이 검증 없이 상태 파일 이름이 됨, 부분 목록 응답 한 번에 덧붙임 자리가 바뀜, `sticky` 중복, 빈 순위가 7회 창에 들어감, 작업 폴더가 저장소라 저장소 루트가 import 경로 앞에 옴, 새 환경 폴더가 `C:/dev`의 ACL을 상속함, `-EnvDir` 상대 경로·공백 미검증, `Retry-After` 상한 없음.
- 2026-12-03 단계 2 보강(사용자 결정 2026-12-03): D0 전용 환경은 editable이 아니라 복사 설치로 한다(작업 트리의 미커밋 변경이 1분마다 실행되는 것을 막는다). 그래서 헤더의 `git_sha`는 `<sys.prefix>/_build_sha.txt`를 먼저 읽고, 없거나 형식이 틀리면 `.git`, 둘 다 없으면 null이다(40자 16진수만, 소문자로 정규화. 환경변수는 쓰지 않는다). `.git`에서 읽은 값에도 같은 검사를 적용했다(NUL로 덮인 ref는 null). `tools/register_d0_task.ps1`은 빌드 파일이 없으면 경고만 한다. `docs/d0.md`의 전환 절차를 복사 설치와 빌드 파일 기록으로 바꾸고 "코드를 고치면 다시 설치해야 반영된다"를 적었다. `pytest tests/d0` 130 passed, Pester 7 passed. 앞 기록의 (5)(editable 설치)는 이 결정으로 대체된다.
- 2026-12-03 단계 4: `pytest-xdist` 3.8.0(+ `execnet` 2.1.2)을 dev 의존성에 추가. 시간(1,516개, 논리 코어 16, 원출력 `C:/dev/audit-tmp/integ1/xdist/`): 직렬 11분 32초, `-n auto` 2분 35초·3분 3초·2분 56초, `-n 4` 3분 13초, `-n auto --cov` 5분 41초(94.70%). 실패 0, 불안정 0. 사용자 결정(2026-12-03): 채택하되 `-n 4`, 이번 5단계는 지금 선언 게이트 그대로 커밋하고 그 뒤 별도 커밋으로 `CLAUDE.md`의 gate 줄과 `.github/workflows/ci.yml`의 pytest를 `uv run pytest -q --cov -n 4`로 바꾼다(ci.yml은 범위 추가, 그때 다시 승인 절차). 테스트 수 확인: `e6000a8`의 노드 1,268개가 지금 1,516개 안에 전부 있고(누락 0, 중복 0), 새 노드는 두뇌 124 + D0 105 + 설정 쓰기 19 = 248이다(앞 보고의 "22건"과 "1,519 기대"는 세는 실수였다). 사용자 승인으로 `tests/d0/test_cli_main.py`(9건: `main`의 `--once`·`--probe`·`--loop`, `probe`, `configure_logging`, 모의 거래소와 `tmp_path`)를 더해 `d0/cli.py` 커버리지 54% → 96%, `pytest tests/d0` 114 passed.
- 2026-12-03 단계 3: 하네스 설정 파일 쓰기(`validator/funnel_power.py`의 `setup_changed`·`save_setup`, `tools/measure_funnel_power.py`가 그 하나로만 씀, `tests/validator/test_funnel_setup_write.py` 19건). `pytest tests/validator` 167 passed, ruff·pyright(도구 포함) 통과. 미커밋. — 계획과 다른 점: (1) 쓸지 정하는 규칙과 파일 쓰기를 한 함수(`save_setup`)에 뒀다(둘을 함께 테스트하기 위해). (2) V1이 설정을 바꾸게 되는 경우는 조용히 안 쓰는 대신 거부한다(V0′가 고정하지 않은 값으로 재는 것을 막는다. 등록된 V1 실행에서는 일어나지 않는 경로다). (3) 도구의 `main`은 여전히 단위 테스트가 없어, 도구가 `save_setup` 한 곳으로만 쓰는지를 소스 파싱 테스트로 묶었다.
- 2026-12-03 단계 2: D0 이식(`src/quant_research/d0/` 6개, `tests/d0/` 5개, `tools/register_d0_task.ps1`, Pester Describe, `docs/d0.md`). `pytest tests/d0` 105 passed(옮긴 67은 본문 수정 없이 통과, 신규 38), ruff·pyright 통과, PSScriptAnalyzer 지적 0, Pester 5 passed(`-WhatIf`만. 실행 전후 `qr-d0-*` 4개의 정의가 같음을 확인). D0를 실행하지 않았고 네트워크 호출도 없다. 미커밋. — 계획과 다른 점: (1) `git_sha`는 `capture.run`을 import하지 않고 D0 안에 같은 읽기를 뒀다(그 모듈은 T0 수집기 전체다). 읽지 못하면 None. 대조 테스트 있음. (2) `markets`의 순서는 오늘 거래대금 순이다(옮긴 테스트의 기대값이 그대로 통과한다). (3) 거래소가 KRW 종목을 하나도 주지 않으면 상태를 바꾸지 않는다(전에는 빈 목록이 저장됐다). (4) 상태에 `delisted` 키를 더했다. (5) 환경은 T0와 같은 editable 설치라 `src/quant_research/d0`의 커밋이 다음 틱부터 적용된다(`docs/d0.md`에 적음).
- 2026-12-03 단계 1: 두뇌 이식(모듈 15, 테스트 7 + 대조 테스트 1, 도구 2, 문서 3). `pytest tests/brain` 124 passed, ruff·pyright 통과, 주간 보고서 1회 실행(종료 코드 0, 출력은 `C:/dev/audit-tmp/integ1/weekly/`). 미커밋(커밋은 5단계). — 계획과 다른 점: (1) `KNOWN_FAMILIES`·`FAILED_CAUSES`를 import로 바꾸지 않았다(`funnel_power` import가 polars·optuna를 올리고 약 2초가 걸린다. 계획의 예외 조건). 대조 테스트로 묶었다. (2) `tools/brain_replay.py:125`에 타입 표시 한 줄(저장소 pyright 3 errors). (3) `--direction-share-min`은 설계 문서에 제안값이 없어 도구 docstring의 예시 0.3을 시험 실행용으로 썼다.
- 2026-12-03 사용자 메모 4건 반영: 턴 시작 확인에 `qr-campaign` Disabled와 측정 프로세스 없음 추가, 4단계 실행 횟수 축소, `-EnvDir` 기본값 `C:/dev/qr-d0-env`, 정할 것 1·2·4·5는 권장안.
- 2026-12-03 계획 작성(조사: 저장소와 두 폴더를 읽기만 함). 승인되면 이 글을 그대로 `docs/plans/2026-12-03-integration-brain-d0.md`에 저장하고(`status`만 `in-progress`) 1단계를 시작한다.
