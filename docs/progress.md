# 진행 현황 (Phase 0~1)

> 기준: `docs/plans/2026-11-08-phase0-1-build.md`(실행 계획, 승인 2026-11-08) / 설계 v2.1
> 상태 값: TODO / IN_PROGRESS / DONE / PARTIAL / BLOCKED. DONE은 완료 조건, 선언 게이트, CI를 모두 통과했을 때만 씁니다.
> 재개 방법: 이 파일에서 첫 번째로 DONE이 아닌 작업을 찾고, 실행 계획의 같은 단계 번호를 함께 읽습니다.

## Phase 1 상태: **IMPLEMENTED / OPERATIONAL_VALIDATION_PENDING** (2026-11-09 사용자 결정)
- **의미:** 핵심 기능 구현과 단위·통합 검증(선언 게이트, CI)은 인정합니다. 운영 검증은 끝나지 않았습니다. 아래 미완료 항목은 PASS로 처리하지 않고, 운영 문서 §11의 이월 이슈(OPS-001~010)로 추적합니다.
- **구현·검증 완료**(증거: 이 파일의 각 절, `docs/test-results.md`, CI run id)
  - 원본 캡처(T0)
  - 카탈로그 스키마, 상품·유니버스
  - as_of / join_asof와 봉인
  - 컴팩션·정규화
  - 벌크 klines 다운로더와 REST 대조 100/100
  - T1 추가 벌크 다운로더(파일럿)
  - Upbit 분봉 백필(파일럿)
  - 모니터·incident·알림
  - 강제 종료 후 복구 16.2초
  - 원본·카탈로그 복원 리허설
  - 7일 검증 도구
- **운영 검증 미완료**(PASS 아님)

  | 이슈 | 내용 |
  |---|---|
  | OPS-001 | 절전으로 실시간 데이터 공백 |
  | OPS-002 | SSD 온도 감시 미등록 |
  | OPS-003 | 작업 등록 2건과 재부팅 후 복구 미검증 |
  | OPS-004 | 프로세스는 살아 있는데 수신이 멈춘 경우의 감지·복구 |
  | OPS-005 | 외부 백업 없음 |
  | OPS-006 | 벌크 다운로드 미완료(klines 진행 중, T1 추가 데이터와 Upbit 분봉은 작업 미등록) |
  | OPS-007 | 7일 검증 미완료 |

- **실행 계획 체크박스:** `2026-11-08-phase0-1-build.md`의 4·8·9·10·11단계는 운영 검증이 끝날 때까지 체크하지 않습니다.

| # | 작업 | 상태 | 마지막 갱신 |
|---|---|---|---|
| 1 | Scaffold와 저장소 | DONE | 2026-11-08 |
| 2 | Phase 0 측정 | DONE (CI run 42469337357) | 2026-11-08 |
| 3 | 원본 캡처기 최소판 | DONE (CI run 42480240871) | 2026-11-08 |
| 4 | 조기 백업과 복원 리허설 | PARTIAL (원본·카탈로그 리허설 일치. 외부 대상 미정) | 2026-11-09 |
| 5 | 카탈로그 스키마 | DONE (CI run 42531815458) | 2026-11-09 |
| 6 | as_of / join_asof API | DONE (CI run 42536249442, F-007로 재확정) | 2026-11-09 |
| 7 | 컴팩션과 정규화 | DONE (CI run 42536249442) | 2026-11-09 |
| 8 | Binance 벌크 T1 | IN_PROGRESS (klines 4종 418/632 심볼, 68%, 실패 3(재시도 대상). REST 대조 100/100 일치. funding·metrics·bookDepth·현물 klines 구현·파일럿 완료, 전체 실행 작업 등록 대기) | 2026-11-09 |
| 9 | Upbit 분봉 백필 | IN_PROGRESS (구현·파일럿·trades 대조 완료. 전체 실행 작업 등록이 자동 모드에서 거부됨: 사용자 실행 필요) | 2026-11-09 |
| 10 | 모니터와 작업 스케줄러 | PARTIAL (모니터·incident·토스트 알림, 강제 종료 복구 16.2초 실측 완료. 재부팅 후 복구 검증, SSD 감시 작업 등록 남음: 사용자 승인 필요) | 2026-11-09 |
| 11 | 7일 연속 운영 검증 | IN_PROGRESS (도구 완료, 중간 보고 1.16일. 최종 판정 2026-11-15 이후) | 2026-11-09 |

---

## 1. Scaffold와 저장소
- **완료 조건:** 게이트 통과, CI 성공(run id 기록).
- **구현 파일**
  - scaffold 산출물: `pyproject.toml`, `uv.lock`, `src/quant_research/*`, `tests/*`, `CLAUDE.md`
  - `.github/workflows/ci.yml`: Actions SHA 고정, pip-audit 단계 추가
  - `docs/*`
- **실행 명령**
  - `python -I C:/dev/tools/scaffold/new_project.py quant-research --stack python`(`C:\dev`에서 실행)
  - 게이트: `uv run ruff check . && uv run ruff format --check . && uv run pyright && uv run pytest -q --cov`
- **진행 메모:** scaffold는 빈 폴더를 요구해서 `docs/`를 `C:\dev\qr-docs-staging`으로 옮겼다가 되돌렸습니다. 작업 폴더를 지우는 `rmdir`은 안전 검사가 막았고 필요하지도 않았습니다(scaffold는 빈 폴더를 허용).
- **검증 결과:** 로컬 게이트 통과(ruff, format, pyright 0 errors, pytest 14 passed, 커버리지 93.06%). GitHub private 저장소 `dewyfiower9440-hash/quant-research`를 생성했습니다. **CI Verified: run 42468357091**(main, push, 커밋 923b1fe, job `check` 성공, pip-audit 포함).
- **미해결 문제:** Dependabot이 Actions 갱신 PR 2개(checkout 7.0.1, setup-uv 10.3.3)를 열었습니다. 의존성 갱신은 승인 범위 밖이라 병합하지 않았습니다. 사용자 결정이 필요합니다.
- **다음 작업:** 2. Phase 0 측정

## 2. Phase 0 측정
- **완료 조건:** 측정표 작성, bookTicker 수집 방식 결정을 `decisions.md`에 기록.
- **구현 파일**
  - `src/quant_research/domain/probe.py`(순수 함수: 시계 offset, 메시지율, epoch 단위, 단조 이진 탐색, 격자 정렬)
  - `tests/test_probe.py`(17개, hypothesis 포함)
  - `tools/phase0_probe.py`(얇은 I/O 셸, CI·커버리지 대상 아님)
  - `docs/measurements/phase0.md`, `decisions.md` ADR-003~005
- **실행 명령:** `uv run python tools/phase0_probe.py --ws-seconds 30` + REST bookTicker 30회(측정표 하단)
- **검증 결과**
  - 게이트 통과: 31 passed, 커버리지 95.87%, pyright 0 errors
  - 실측 결과 요약
    - 선물 WS 접속 **가능**(이전의 차단 기록은 현재 해당 없음)
    - bookTicker는 REST 1초로 결정(ADR-003)
    - Binance 시계 offset −16ms
    - 벌크 metrics에 OI와 비율 이력이 있음(5분 격자 결측 발견)
    - Upbit 1분봉은 2017-09-25까지 조회됨
    - `ask_bid` BID = 매수 주도(부분 확인)
- **변경 사항**
  - `pyproject.toml`에 ruff isort `known-first-party`를 추가했습니다. 편집기 포맷 hook과 게이트가 import 그룹을 서로 다르게 판단해 충돌했기 때문입니다(Gotcha로 기록).
  - 의존성 추가: httpx, websockets, polars, pyarrow, duckdb, numba
- **실패 이력:** F-002(Polars 컬럼명 중복, 해결)
- **미해결 문제**
  - SSD SMART 온도 미측정(관리자 권한 승인 필요)
  - `ask_bid`의 ASK 방향 미확인
  - metrics 시각이 구간 시작인지 끝인지 미확인(보수적으로 가정)
  - 저장량은 30초 외삽값이라 작업 3에서 1시간 실측
- **다음 작업:** 3. 원본 캡처기 최소판

## 3. 원본 캡처기 최소판 (DONE)
- **완료 조건(실행 계획)**
  - fixture 테스트로 파서와 레이트 리미터 검증
  - 강제 종료 후 꼬리 격리와 gap 등록
  - 2중 실행 차단
  - 실제 1시간 연속 수집과 결과 확인
- **구현 파일:** `src/quant_research/capture/`
  - `segment.py`: JSONL 세그먼트, 형식 v2, fsync, 오류 시 파일 포기
  - `recovery.py`: 꼬리 격리와 gap 기록
  - `lock.py`: 단일 인스턴스 잠금
  - `ratelimit.py`: 거래소별 418/451/429 처리
  - `clockref.py`: 서버 시각 offset
  - `http.py`: 재시도와 공유 VenueGate
  - `sinks.py`
  - `binance.py`, `upbit.py`: T0 수집원
  - `run.py`: rest/ws/supervisor, STOP 파일, heartbeat
  - 테스트: `tests/capture/` 5개 파일(97개 테스트 중 capture 66개)
- **실행 명령**
  - 상시 수집: `uv run python -m quant_research.capture.run supervisor`(`C:\dev\quant-research`)
  - 정상 종료: `C:\dev\qr-data\run\STOP` 파일 생성
- **T0 수집원(실제 동작 확인)**
  - Binance: bookTicker 1초(상위 50, REST), server_time, exchangeInfo·24hr(spot/um), OI·롱숏·taker·basis 30일 재수집(6시간 주기), forceOrder WS
  - Upbit: 호가 L1 1초(상위 20), 체결 cursor 따라잡기(30분 주기), 마켓·경보 스냅샷
  - **공지 WS는 제외**했습니다. 한국 API가 `announcement` 타입을 `INVALID_PARAM`으로 거부합니다(2026-11-08 실측).
- **검증 결과(지금까지)**
  - 게이트 통과: 97 passed, 91.49%
  - CI: run 42471093283(aaba1ac), 42471562536(19e067c, F-004), 42472784613(d57e9df, F-005)
  - 1시간 실측은 수정 전 코드(aaba1ac)로 진행 중입니다.
- **실패 이력:** F-003(테스트 오류), F-004(ws heartbeat), F-005(리뷰 11건). 모두 해결했습니다.
- **미해결 문제**
  - 1시간 실측 결과 분석
  - 수정된 코드로 상시 수집 재시작
  - 세션이 끝나도 수집이 계속되도록 작업 스케줄러 등록(작업 10의 일부를 앞당겨 할지 결정)
- **1시간 실측 결과(aaba1ac, 2026-11-08 10:05~11:05 UTC)**
  - bookTicker 3,597/3,600, Upbit 호가 3,598, forceOrder 2,998, 작업 오류 1건
  - 원본 1.45GB(Upbit 체결 7일 백필 1.1GB 포함)
  - 압축률: gzip-6 8.7~19배 → ADR-006(압축), ADR-007(지표 주기)
- **추가 결함과 수정**
  - F-005(리뷰 11건), ADR-006/007
  - supervisor가 STOP 파일을 무시하던 문제(39e5a94, 수정 전 코드로는 테스트 실패 확인)
- **완료 판정 근거**
  - fixture 테스트, 꼬리 격리, gap 등록, 2중 실행 차단 테스트: 모두 통과(107 passed)
  - 실제 1시간 연속 수집: 확인
  - 상시 수집: 39e5a94로 재가동했고, 두 프로세스의 heartbeat 정상, restart gap 기록 확인
- **운영 상태:** 상시 수집은 **현재 Claude Code 세션의 백그라운드 작업**으로 돌고 있습니다. 세션이 끝나거나 PC가 재부팅되면 멈춥니다. 영구 운영은 작업 10(작업 스케줄러)에서 처리합니다.
- **남은 미확인**
  - `ask_bid`의 ASK 방향
  - metrics 시각의 구간 기준
  - basis 오류 10개 심볼(XAUUSDT, SOXLUSDT 등 TradFi 계열로 추정)이 basis를 제공하지 않는지
- **다음 작업:** 4. 조기 백업과 복원 리허설

## 4. 조기 백업과 복원 리허설 (PARTIAL)
- **완료 조건:** 복원 후 sha256과 행 수 100% 일치. 외부 대상이 없어 "부분 완료"입니다.
- **구현 파일**
  - `src/quant_research/capture/backup.py`(증분 백업, 복원 검증)
  - `config.backup_root`
  - rest 프로세스의 `backup` 작업(1시간 주기)
  - 테스트 `tests/capture/test_backup.py`
- **실행 결과(실데이터, 2026-11-08)**
  - 백업: 72개 파일, 27.2초, 177MB
  - 복원 리허설: 72/72 일치, 29.0초
  - 재실행: 복사 0건, 변경 없음 72건
- **카탈로그 스냅샷 추가(2026-11-09, 마무리 계획 1단계)**
  - 1차 리허설에는 `meta/catalog.db`가 빠져 있었습니다.
  - 이번에 추가한 기능
    - `snapshot_catalog`: `VACUUM INTO`로 스냅샷을 만들고(다른 연결이 쓰는 중에도, WAL 포함 일관), 하루 1개씩 최근 7일을 보관하며, 스냅샷마다 sha256과 테이블별 행 수를 기록합니다.
    - `restore_catalog_and_verify`: sha256, `pragma integrity_check`, 테이블별 행 수를 확인합니다.
    - rest 백업 job이 매시간 실행합니다.
    - `tools/restore_drill.py`
  - 테이블 목록 `ROW_COUNT_SQL`이 스키마와 같은지 테스트로 묶었습니다. 마이그레이션을 추가하면 이 목록도 갱신해야 합니다.
  - **실데이터 리허설(2026-11-09 13:2xZ):** `tools/restore_drill.py --to C:/dev/qr-restore-drill --snapshot` → exit 0
    - 원본 711/711개 일치(120.8초)
    - 카탈로그 스냅샷 1/1개 일치(0.4초): bulk_file 24,308행, gap 6,538행, compacted_segment 337행 등
- **외부 백업 보류(2026-11-09 사용자 결정):** 사용자가 OneDrive 용량을 5GB로 확인했습니다. 현재 데이터 규모(원본, 레이크, 벌크 수십 GB)에 비해 부족하므로 외부 백업 구축은 보류합니다. 같은 SSD에 두는 로컬 백업(`C:\dev\qr-backup`)은 그대로 유지합니다.
- **위험(외부 백업 없음)**
  - SSD 고장, 파일 시스템 손상, 랜섬웨어, 실수로 인한 삭제가 일어나면 원본과 백업을 함께 잃습니다.
  - 특히 실시간 수집분(강제청산 WS, 호가 1초, Upbit 체결)은 거래소에서 다시 받을 수 없어 영구 손실입니다.
  - 벌크 1분봉은 data.binance.vision에서 다시 받을 수 있어 복구 가능합니다.
  - 이 SSD는 과열 이력이 있습니다(메모리 `ssd-overheat-bsod`).
  - 외부 대상(외장 디스크 또는 더 큰 클라우드 용량)이 정해지면 `QR_BACKUP_ROOT` 경로만 바꾸면 됩니다(ADR-008).

## 4b(=10 일부). 작업 스케줄러 상시 실행
- **구현 파일:** `tools/register_collector_task.ps1`(PSScriptAnalyzer 0건), `run.py --log-dir`
- **검증**
  - 세션과 무관한지: 부모 프로세스가 `svchost`(Task Scheduler)임을 확인
  - 중복 차단: exit 2 확인
  - 크래시 복구: 268초 만에 재시작(F-006 수정 후)
  - gap 기록: 정확함
- **미확인:** 재부팅 뒤 로그온했을 때 자동 재개. 사용자가 재부팅하면 `_gaps/process.rest.jsonl`과 heartbeat로 확인합니다.

## 5. 카탈로그 스키마 (DONE)
- **완료 조건:** 마이그레이션 테스트, lag 정책 하향 변경 거부 테스트
- **구현 파일**
  - `src/quant_research/catalog/migrations/0001_initial.sql`
  - `catalog/store.py`(Catalog API)
  - `catalog/bootstrap.py`(T0 데이터셋, lag 사전값, 봉인 epoch 1, gap 가져오기)
  - 테스트 `tests/catalog/test_catalog.py`(10개)
- **불변식(SQL 트리거와 Python 양쪽에서 강제)**
  - `seal_policy`와 `lag_policy` 행은 수정·삭제할 수 없음
  - lag는 늘리는 방향으로만 바꿀 수 있음
  - epoch는 연속 번호이고 경계가 뒤로 가지 않음
  - gap 원인은 정해진 값만 허용하고, 구간은 시작 ≤ 끝
  - 유니버스는 시점별로 관리하며 구간 끝은 포함하지 않음
- **실데이터:** `C:\dev\qr-data\meta\catalog.db` 초기화(데이터셋 16, lag 16, epoch 16, gap 13). 재실행해도 0건 추가(멱등)
- **결정:** ADR-011(T0 봉인 60일/30일 사전 등록)
- **다음 작업:** 6. as_of / join_asof API

## 운영 변경(2026-11-09, 결정 6) 복구 지연 단축
- 작업 스케줄러 반복 간격을 5분에서 **1분**으로 줄였습니다(`-RepeatMinutes`, 기본 1).
- **실측:** 프로세스 트리를 강제 종료한 뒤 **46초** 만에 재시작(이전 268초)
- 단일 인스턴스 보장(`IgnoreNew` + 잠금)과 데이터 경로는 바뀌지 않았습니다.
- 운영 절차와 제약은 `docs/operations.md`에 정리했습니다.

## 6. as_of / join_asof API (DONE)
- **완료 조건:** 직접 읽기 금지 아키텍처 테스트, 누수 테스트(미래 값 주입, 구간 시작 타임스탬프 주입)
- **구현 파일**
  - `src/quant_research/data/access.py`(`PointInTime`: `with_available`, `rows_visible`, `join_asof`, `SealViolationError`)
  - 테스트 `tests/data/test_access.py`(12개)
- **동작**
  - `available_ns`는 읽을 때 계산합니다(시각 의미 + lag 정책 버전).
  - 구간 데이터는 시각 의미가 미확인이면 구간 시작으로 간주합니다(+구간 길이 +lag).
  - 실시간 관측 데이터는 `received_ns`를 씁니다.
  - research 역할: 봉인 경계 이후의 결정 시각을 요청하면 `SealViolationError`, 경계 이후에 가용해지는 행은 제외합니다.
  - validator 역할만 holdout을 읽을 수 있습니다.
  - lag 버전을 고정해 같은 결과를 재현할 수 있습니다.
- **아키텍처 테스트:** `src` 안에서 `pyarrow`/`duckdb` import와 `read_parquet`/`scan_parquet` 호출은 `data/lake.py`에서만 허용합니다(작업 7에서 구현).
- **경고 처리:** Polars가 `by` 그룹에서는 정렬을 검사하지 못한다는 경고를 냈습니다. 코드가 직접 정렬하는 것을 근거로 `by`를 쓸 때만 `check_sortedness`를 끄고, 행 순서를 섞은 입력 테스트로 정확성을 검증했습니다. 경고를 오류로 바꿔 돌린 실행(`-W error::UserWarning`)도 146개 모두 통과했습니다.
- **다음 작업:** 7. 컴팩션과 정규화

**정정(F-007):** 작업 6의 첫 CI(run 42533347966)에는 `src/quant_research/data/`와 `tests/data/`가 빠져 있었습니다. `.gitignore` `data/` 패턴 때문입니다. 따라서 그 시점의 DONE 판정은 잘못이었습니다. 수정 커밋의 CI run 42536249442(169 passed)로 다시 확정했습니다.

## 7. 컴팩션과 정규화 (DONE)
- **완료 조건:** 재생 결정성, 리더가 파일을 연 상태에서 컴팩션 성공, 재수정 시 두 버전 모두 조회 가능
- **구현 파일**
  - `normalize/rows.py`(데이터셋 11개 정규화, 실제 payload 형태 기준)
  - `data/lake.py`(Parquet 입출력을 이 모듈에만 둠, 바이템포럴 리더)
  - `data/compact.py`(세그먼트 하나당 불변 Parquet 하나, catalog `compacted_segment`로 멱등성 보장, CLI)
  - migration `0002_compaction.sql`
  - rest 프로세스의 `compact` 작업(10분 주기, 온도 차단 대상)
- **테스트:** `tests/normalize/test_rows.py`(13), `tests/data/test_compact.py`(10)
- **실데이터(2026-11-09)**
  - 컴팩션: 세그먼트 188개, 21,788,866행, 실패 0, 3분 37초
  - bookTicker 2,219,400행, 52개 심볼, 12.6시간
  - OI 456,285행. 재수정 버전은 아직 0건(ADR-007 가정은 추후 재평가)
- **배포:** 운영 문서의 정지 절차로 수집기를 재배포했습니다(정상 종료 19초, 이후 정상).
- **다음 작업:** 8. Binance 벌크 T1

## 리뷰 수정 (2026-11-09, F-010, 계획 `docs/plans/2026-11-09-review-fixes.md`)
- 전체 리뷰에서 나온 결함을 수정했습니다(조회 계층의 시점 정합, 컴팩션 메모리와 실패 격리, 벌크 카탈로그 원자성). 모두 테스트를 먼저 작성했습니다.
- 커밋: 61bcaff, 1f3e6c0, 2e556c3, 7353810. CI run 42551635899 success, 215 passed.
- 수집기는 02:35Z에 STOP으로 재시작했습니다(공백 rest 19초, ws 7초, gap 기록됨). rest 작업 프로세스 메모리: 717MB → 62MB(재시작 직후) → **66MB**(03:01Z 실제 컴팩션 뒤: 세그먼트 24개, 225만 행, 실패 0). 컴팩션 자식 프로세스의 최대 메모리는 미측정입니다.

## 10a. 수신 공백 감지와 백업 경쟁 수정 (2026-11-09, F-011, ADR-016)
- **계획:** `docs/plans/2026-11-09-step10-gaps-backup.md`
- **구현:** `data/gapscan.py`, migration `0005_gapscan.sql`, `capture/run.py`(컴팩션 자식 프로세스에서 스캔), `capture/backup.py`(사라진 파일 건너뜀)
- **검증**
  - 게이트 235 passed, CI run 42585795643 success
  - 08:27Z 재시작 뒤 첫 스캔에서 소급 gap 20건을 기록했습니다(절전 190.2분, Upbit 장애 174.3분과 50.3분 포함).
- **절전 후 점검(재부팅 아님)**
  - 실시간 3개 소스에 190분 공백이 생겼고, 이는 영구 손실입니다.
  - Upbit 체결(20개 마켓, 5분 넘는 빈 곳 없음)과 Binance 지표는 깨어난 뒤 자동으로 따라잡았습니다.
  - 시계 offset은 53ms에서 70~112ms로 변했고, clock_suspect는 없었습니다.
- **10단계 나머지(이번 범위 밖):** 디스크, RAM, 시계 경보, 로그온 세션 알림, 재부팅 후 재개 검증

## 9. Upbit 분봉 백필 (구현·검증 완료, 전체 실행 대기)
- **세부 계획:** `docs/plans/2026-11-09-step9-upbit-candles.md`, ADR-015
- **구현 파일**
  - `backfill/upbit_candles.py`
  - migration `0004_backfill.sql`
  - `adapters/jobhost.py`(공유 헬퍼)
  - `tools/upbit_candles_backfill.py`, `tools/validate_upbit_candles.py`, `tools/register_upbit_backfill_task.ps1`
- **테스트:** `tests/backfill/`(9개)
  - 페이지 처리, 체결 없음 구간, 중단 후 재개 시 구간 누락·중복 없음, 완료된 마켓 건너뜀
  - 봉이 없는 마켓, 페이지가 과거로 진행하지 않는 API 오류, 원자성, 요청 속도 제한, 겹치는 실행의 중복 제거
- **파일럿(2026-11-09 03:18Z)**
  - KRW-BTC: 30페이지, 6,000봉, no_trade 구간 4개
  - KRW-USDG: 21번 요청해 전체 이력 완료, 3,874봉, no_trade 구간 2,778개(거래가 드문 마켓은 봉 1개당 약 0.7개)
  - 요청 속도 약 6회/초, private 메모리 76MB
- **대조 검증(완료 조건)**
  - T0 `upbit.trades`를 1분 OHLCV로 집계해 KRW-BTC 5,968분을 비교했습니다. 5,967분에서 OHLCV가 정확히 일치했습니다.
  - 어긋난 1분(02:35Z)은 수집기 재시작 시점으로, 그 분의 체결이 아직 컴팩션되지 않은 경계입니다.
  - 2026-11-08 17:00~22:00Z(300분)는 양쪽 모두 데이터가 없어 Upbit 측 거래 중단으로 판단했습니다. 같은 시간대에 실시간 수집기의 ConnectTimeout(17:02~20:48Z)이 있었습니다.
- **남은 일:** 전체 실행(상위 20 마켓)을 작업 스케줄러에 등록해야 합니다. 등록 명령이 자동 모드 권한 분류기에 거부되어, 사용자의 결정을 기다리고 있습니다.

## 8. Binance 벌크 T1 (IN_PROGRESS)
- **완료 조건:** 체크섬 100%, 대조 샘플이 REST와 일치
- **구현 파일**
  - `bulk/universe.py`(시점별 상위 K, 순수 함수)
  - `tools/bulk_universe.py`(유니버스와 정확한 용량 산출)
  - `bulk/klines.py`(CSV 파싱, 1분 격자 QA)
  - `bulk/download.py`(메모리 안에서 체크섬 검증, 불변 Parquet, `bulk_file` 기록, 재생성 버전)
  - migration `0003_bulk.sql`
  - `tools/bulk_download.py`(재개 가능, 온도 차단 적용)
  - catalog bootstrap(ADR-013)
- **테스트:** `tests/bulk/`(18개)
- **결과**
  - 유니버스: 632개 심볼(253초)
  - 파일럿: BTCUSDT 4종 × 3개월, 12개 파일, 519,840행, 12초, 실패 0, gap 4(2026-10 파일 불완전)
- **1차 전체 실행(2026-11-09 09:46~10:02):** 1,053개 파일, 1.06GB, 12/632 심볼, 실패 0. Claude 세션의 백그라운드 작업이 메모리 부족으로 강제 종료돼 중단됐습니다(F-009).
- **재개(2026-11-09 사용자 결정 1번, 작업 스케줄러)**
  - 실행 전 측정: RAM 15.6GB 중 가용 6.5GB, C: 여유 318GB, SSD 온도 상태 파일 없음(감시 작업 미등록)
  - 실행 방식: 작업 `qr-bulk-download`(`tools/register_bulk_task.ps1`)
    - 일반 사용자(Limited), 우선순위 7(BelowNormal 확인)
    - 30분마다 반복(7일 동안), IgnoreNew
  - 보호 장치(`tools/bulk_download.py`, `bulk/guard.py`)
    - 동시 실행 1(파일 단위 순차 처리), `POLARS_MAX_THREADS=2`
    - 단일 인스턴스 잠금 `run/bulk.lock`
    - 파일마다 확인: SSD 온도, 디스크 여유 50GB 이상, 벌크 상한 200GB(80%에서 경고), 가용 RAM 1.5GB 이상, 자기 프로세스 private 메모리 1GB 이하. 위반하면 exit 3으로 멈추고 다음 실행에서 재개합니다.
    - 진행 상태 `run/bulk.progress.json`, 로그 `logs/bulk-download-task.log`
    - 전체 완료이고 실패가 0이면 `bulk/complete-universe-20261109.json`을 기록하고, 이후 실행은 바로 종료합니다.
  - 검증
    - 2중 실행 차단: 잠금을 쥔 상태에서 실행하면 exit 2
    - 소규모 재개 테스트(0GUSDT, 1000XECUSDT): 이미 받은 41개는 건너뛰고 91개를 새로 받음(390만 행, 73.6MB), 실패 0, gap 18, exit 0. 최대 working set 195MB, private 254MB
    - 작업 시작 10:42:25: 앞의 11개 심볼(1,132개 파일)을 건너뛰고 이어서 진행
- **남은 일:** 전체 완료 후 체크섬 실패 0 확인, REST 대조 샘플 검증, 용량 실측

## Phase 1 마무리 (2026-11-09, 계획 `docs/plans/2026-11-09-phase1-completion.md`)
- **시작 시점 점검(13:06Z)**
  - 벌크 klines 345/632(57.7%), 실패 3건: MATICUSDT premium 2021-06~08. 절전에서 깨어난 직후 DNS 실패로 생겼으며, 다음 실행에서 재시도됩니다.
  - 수집기는 정상이었고 basis 400 소음이 23개 심볼에서 났습니다.
  - **두 번째 절전** 11:39:39Z~13:02:55Z(83분)를 발견했습니다.
- **1. 카탈로그 백업(4단계):** `snapshot_catalog`/`restore_catalog_and_verify`. 실데이터 리허설 결과 원본 711/711개, 카탈로그 1/1개가 일치했습니다(§4).
- **2. 모니터(10단계)**
  - 구성: `monitor/checks.py`(순수 판정), `monitor/incidents.py`(카탈로그 `incident`, 마이그레이션 0006), `monitor/observe.py`(rest job, 5분 주기), `adapters/notify.py` + `tools/notify.ps1`(로그온 세션 토스트), `run/alerts.log`
  - 점검 항목: ws 하트비트 120초, 디스크 50GB/20GB, RAM 1GB, 시계 250ms·5분, SSD 상태, 5분 이상 수신 공백
  - basis -4104 심볼은 처음 한 번만 보고하고 이후에는 건너뜁니다.
  - **실측 결과**
    - 13:35Z STOP으로 재시작하는 데 30초 걸렸습니다.
    - 13:36:32Z에 rest 작업 프로세스를 **강제 종료**하자 supervisor가 **16.2초 만에 복구**했습니다(재시작 대기 10초 포함). 10단계의 강제 종료 후 복구 완료 조건을 충족합니다.
    - 첫 모니터 실행(13:38Z)에서 `ssd_monitor` incident를 열고 토스트를 보냈습니다(SSD 감시 작업 미등록).
    - 14:03Z에 두 번째 절전(11:39Z~)의 수신 공백 incident가 열리고 알림이 갔으며, 14:08Z에 닫혔습니다.
  - **F-012:** 수집기 gap 로그(`raw/_gaps`)를 카탈로그에 넣는 작업이 수동이어서, 11-08 14:41Z 이후의 restart gap이 빠져 있었습니다. 이제 컴팩션 자식 프로세스의 스캔에서 매번 가져옵니다(멱등).
- **3. Upbit 백필 작업 등록:** 자동 모드 분류기가 "무단 지속 실행"으로 거부했습니다(2회째). 우회하지 않았으며 사용자가 직접 실행해야 합니다(아래 명령).
- **4b. 상품·유니버스(설계 §5.3·§5.4)**
  - 리허설 중 `instrument`와 `universe_membership`이 0행인 것을 발견했습니다.
  - `catalog/universe_load.py`와 `tools/load_universe_catalog.py`로 상품 1,269개(Binance 969, Upbit KRW 300)를 적재했습니다.
  - 소속 구간 1,614개를 적재했습니다.
    - `binance.um.pit_top100.v1`: 1,507
    - `binance.um.collector_top.v1`: 71
    - `upbit.collector_krw.v1`: 36
  - 다시 실행하면 0개가 추가됩니다(멱등).
  - MATIC→POL 같은 계보 연결은 출처 목록이 필요해 이번 범위에서 뺐습니다.
- **4. T1 추가 데이터(8단계)**
  - 구성: `bulk/extras.py`(파서, 월 묶음 저장), `bulk/s3.py`, `tools/bulk_extras.py`, `tools/register_bulk_extras_task.ps1`
  - 파일럿(BTCUSDT·1000SHIBUSDT, 종류마다 최근 1개월)
    - funding 2개월 186행
    - metrics 2개월 61개 파일, 1만 8천 행
    - 현물 klines(BTCUSDT, SHIBUSDT) 2개월
    - bookDepth 2개월 60개 파일, 200만 행. 비공개 메모리 530MB였습니다.
  - **F-013:** bookDepth `percentage`가 2023년 파일은 `-5`, 2026년 파일은 `5.00`이었습니다. 파일럿에서 실패해 발견했고 Float64로 고쳤습니다.
  - 전체 실행은 klines와 같은 `run/bulk.lock`을 쓰므로 klines가 끝난 뒤에 진행됩니다. 작업 등록이 필요합니다.
- **5. 벌크와 REST 대조(8단계 완료 조건):** `tools/validate_bulk_klines.py`
  - seed 20261109: 40/40개 표본, 20,000봉 일치
  - seed 7: 60/60개 표본, 29,956봉 일치
  - 첫 실행(38/40)의 두 건은 상장 전 구간에 창이 떨어져 양쪽 모두 0봉이었습니다. 빈 비교는 계속 실패로 두고, 표본 창을 실제 데이터 범위 안에서 고르도록 고쳤습니다.
- **6. 7일 검증(11단계):** `tools/validate_week.py` → `docs/measurements/validate-week.md`
  - 중간 보고(1.16일) 커버리지: bookTicker 82.3%, Upbit 호가 68.9%, 강제청산 82.3%
  - 결측은 대부분 절전 2회(190분, 83분)와 11-08 Upbit 장애(225분)입니다.
  - OI·비율 30일 재수집에서 값이 바뀐 키는 0/약 62만이었습니다.
- **커밋과 CI:** d6dcdc8(run 42624331261), e8c09bc(42626757724), 223acb1(42627623060), 3d37186(42628316477), 741e3f1(42630262427), 1d0c690(42632224371) 모두 success
- **사용자 실행이 필요한 명령(일반 사용자 작업, 관리자 권한 불필요)**
  - `! powershell -NoProfile -File C:\dev\quant-research\tools\register_upbit_backfill_task.ps1`
  - `! powershell -NoProfile -File C:\dev\quant-research\tools\register_bulk_extras_task.ps1`

---

# Phase 2: DSL·백테스트 (계획 `docs/plans/2026-11-09-phase2-dsl-backtest.md`)

## Phase 2 상태: **핵심 구현 및 로컬 검증 완료 / 비용 모델 미보정** (2026-11-10 사용자 결정)
- **CI 갱신(2026-11-10):** GitHub Actions 장애가 끝난 뒤 다시 실행했고 모두 성공했습니다. b84efb7은 run 42671077766(4번째 시도), 6de82d7은 run 42673623592(2번째 시도)입니다. 장애 중의 실패 기록은 아래와 test-results에 그대로 남겨 둡니다.
- **최신 커밋 CI 미확인:** b84efb7(문서만 바꿈) CI run 42671077766이 3차례 job 0개로 실패했습니다.
  - 원인은 GitHub Actions 장애입니다(githubstatus.com "Incident with Actions", 2026-11-09 18:12Z부터, 18:3xZ에 major_outage).
  - 코드가 마지막으로 바뀐 커밋 1a2c533까지는 CI 성공(run 42670010290)입니다.
  - 장애가 풀리면 다시 실행하고 결과를 이 절과 test-results에 적습니다.
- **비용 모델 미보정:** ADR-021 사전값 그대로입니다.
- 아래 미검증·승인 대기 항목은 PASS로 처리하지 않습니다.
- **완료 기준(계획 §10)**
  1. **기준 사례 100%:** `tests/backtest/test_engines.py`에 손계산 기준 사례 7개가 있습니다(수수료·스프레드·재조정, 펀딩 롱·숏, 결측 시 거래 금지와 최악 가정, L0, 시간 손절, ATR 손절, 청산). 모두 1e-12 안에서 일치합니다. 두 엔진이 모두 지원하는 사례는 두 엔진 모두 확인했습니다.
  2. **엔진 교차 일치**
     - hypothesis 무작위 시나리오 300개: 자산 곡선, 비용, 펀딩, 결측 손실이 1e-9 안에서 일치
     - 템플릿 5종 × 합성 패널 전체 경로: 일치
     - 실데이터 스모크 5종: 최대 상대 차이 1.4e-14
  3. **시도 회계 누락 0:** `tests/research/test_ledger.py` 불변식 테스트. 실데이터 스모크는 평가 시도 20 = 새 trial 20 = backtest_run 20입니다.
  4. **연산자 누수 테스트:** 연산자 36개 모두 미래 값 주입 테스트를 통과했습니다. 패널 단계 주입(형성 중인 봉)과 봉인 위반 거부도 확인했습니다. S0 거부 규칙 테스트를 통과했습니다.
  5. **게이트 425 passed, 커버리지 93.72%**, CI 성공: run 42637257564(계획), 42638918593(1), 42641372698(2), 42642667952(3), 42643589847(4), 42644112134(5), 42646002172(6~7), 42667971088(8). 9단계(6f420ed)와 문서 커밋의 run id는 test-results에 적습니다.
- **미검증·제한(PASS 아님)**
  - **L2 체결:** aggTrades를 수집하지 않아 거부됩니다(trial `rejected`).
  - **비용 모델:** 보정하지 않은 사전값입니다(ADR-021). 스프레드 실측 보정은 7일 검증(OPS-007)과 2024-03 이전 bookTicker 벌크(보류) 이후에 합니다. 충격 계수 k는 설계상 보정할 수 없습니다.
  - **증거금·수수료:** 실제 구간을 쓰지 않았습니다(키 필요, Phase 6).
  - **펀딩:** 벌크 funding이 등록되지 않아(OPS-003, OPS-006) 실데이터 결과는 `funding_not_modelled`로 표시됩니다. funding_basis 템플릿은 거래가 0건입니다.
  - **패널 범위:** Binance USDⓈ-M만 지원합니다. 현물과 Upbit 패널은 미구현이며 S0가 거부합니다.
  - **사전 등록 값(§16-8):** ADR-022에 제안만 했고, 사용자 승인을 기다립니다. Phase 5에서 씁니다.
- **설계상 다른 Phase(이번 범위 밖, 구현하지 않음)**
  - 특징 평가표: Phase 4 S1 제안, 사용자 확인 필요
  - 탐색: S1~S3, TPE, TS, MAP-Elites는 Phase 4
  - validator, 홀드아웃, DSR, N_eff, StepM, 귀무 파이프라인은 Phase 4~5
  - Director, 메모리, 실패 원인 코드는 Phase 3

## 구현 파일
| 단계 | 파일 | 내용 |
|---|---|---|
| 1 | `adapters/sqlite.py`, `research/store.py`, `research/ledger.py`, `research/migrations/0001_trials.sql` | research.db(experiment, trial, backtest_run). 평가 전에 trial을 기록하고, 종료 상태를 불변으로 둡니다. 실험 키는 hash(정규 Spec + 데이터·lag·봉인·엔진·비용·시드)입니다 |
| 2 | `strategy/spec.py`, `ops.py`, `canonical.py`, `s0.py` | StrategySpec v1, 연산자 36개(lookback·데이터셋 선언), 깊이 8, 노드 64, window 2000, 상수 1e6, 정규형 해시, S0(현물 숏, maker, L2 필요, 유니버스, 최소 명목가, 비용 상한) |
| 3 | `backtest/panel.py`, `data/lake.py`(`load_bulk`), `data/access.py`(`check_decisions`) | 결정 격자, as-of 봉, 체결 구간(시가·고저·mark 고저), 구성원, 일별 유동성 상위 n 선택, 펀딩 정산 목록. 심볼 단위 적재 |
| 4 | `strategy/compile.py` | 시계열은 심볼별, 횡단면은 시점별 구성원만, 국면은 확장 창 분위 |
| 5 | `backtest/costs.py` | 수수료, Corwin-Schultz·Abdi-Ranaldo, 실측 스프레드, 제곱근 충격, 펀딩, 격리 청산가 |
| 6~7 | `backtest/market.py`, `backtest/engines.py` | 공통 준비(가격·범위·펀딩 행렬, 목표 가중치), 이벤트 엔진(수량·현금, 손절·시간 손절·청산), 벡터화 엔진(가중치, 상태 없는 규칙만, 청산 가능 표시) |
| 8 | `backtest/run.py`, `strategy/templates.py` | ledger 경유 실행, backtest_run 기록(일별 손익과 결측 최악 가정 손익 압축 저장), 거부 사유, 템플릿 5종 |
| 9 | `tools/run_backtest.py` | 실데이터 스모크(연구 구간, 자원·온도 게이트, research 잠금) |

## 실데이터 스모크 (2026-11-09 17:52Z, `docs/measurements/phase2-smoke.md`)
- **조건:** 8심볼(BTC, ETH, BNB, SOL, XRP, ADA, DOGE, LINK), 2025-01~06, 1h, 템플릿 5종, 이벤트 엔진(비용 ×1, ×2, ×3), 벡터화 엔진(×1)
- **처리량:** 결정 시점 4,344개, 패널 적재 3.7초, 최대 private 메모리 763MB
  - 첫 실행은 메모리 게이트(2GB 초과)로 멈췄습니다(F-014). 심볼 단위 적재로 바꾼 뒤 통과했습니다.
- **결과:** 모든 템플릿의 총수익이 0 이하입니다(비용 ×1에서 -1.2%~-13.4%). **성과 증거로 쓰지 않습니다**(고정 템플릿, 6개월, 비용 미보정, 펀딩 미모델).
- **관찰한 모델 특성:** 매 봉 목표 가중치로 재조정하는 규칙(ADR-020) 때문에 거래 수와 비용이 큽니다(trend 20,882건, 비용 258.7). 재조정 허용 범위(no-trade band)를 두는 것은 Spec 확장에 해당하므로 Phase 4 계획에서 결정합니다.

---

# Phase 3: Research Director, 상태 기계, Memory, LLM 연동 (계획 `docs/plans/2026-11-10-phase3-director-memory.md`, 2026-11-10 승인)

## 상태: **IMPLEMENTED / 가짜 LLM 10사이클 검증 완료 / 실제 LLM(구독 CLI) 3사이클 재검증 통과(F-016 수정 후) / 유료 API 비용 측정 DEFERRED(미승인)** (2026-11-10)
- 이전 상태 "FAILED_SCHEMA"는 F-016 수정(94c5c5f)과 재실행 r2로 해소됐습니다(아래 "실제 LLM 3사이클 재검증" 절).
- 유료 API 경로(`claude-api`)는 승인되지 않아 거부합니다. 실제 LLM은 구독 CLI 경로(`claude-cli`)만 씁니다(ADR-025).
- **범위 밖(구현 완료로 선언하지 않음):** Phase 4 대규모 탐색, Phase 5 독립 통계 검증. VALIDATE 상태는 기록만 하는 스텁이며, 홀드아웃에는 접근하지 않습니다.
- **주장 금지:** 10사이클 실행은 자율 연구 능력의 증명이 아닙니다. 전략 성과의 증거도 아닙니다.

## 구현 모듈 (커밋 2485f96, ccbb0ef, dd3a297, 74f38e0, cda7ea2, 그리고 이후 커밋)
| 모듈 | 파일 | 내용 |
|---|---|---|
| Memory | `research/memory.py`, `research/migrations/0002_memory.sql` | 근거 필수 발견(supersede 1회), 원인 코드 8종 실패, 쿨다운, 데이터 대기 차단(데이터 요청이 기록된 경우만), 익명 요약, 재시작 복원 |
| 익명화 | `research/anonymize.py` | 심볼 별칭(S01..), 날짜·epoch·실명 누출 탐지, 신뢰할 수 없는 텍스트 가림 |
| Phase 4 인터페이스 | `research/features.py` | `FeatureEvaluator` Protocol, `feature_eval` 스키마(ADR-023), 근거 참조 형식 |
| 스키마 | `director/schemas.py` | 가설·계획·해석의 닫힌 어휘, 길이 상한, 추가 필드 금지 |
| LLM | `director/llm.py`, `director/claude.py` | `LLMClient` Protocol, `FakeLLM`(결정적, 오작동 시나리오), `ReplayLLM`(재현), `ClaudeLLM`(공식 SDK `anthropic==2.7.0`, 승인 필요, 도구 없음, 구조화 출력, refusal fallback) |
| 예산 | `director/budget.py` | 공식 가격표(2026-11-10 확인), 사전 추정(fallback을 고려해 가장 비싼 모델 기준)과 사후 사용량 비용을 구분, 누적 $5·사이클 $2.5·호출당 토큰 상한, 초과 예상 시 호출 차단 |
| 상태 기계 | `director/states.py` | §10 전이표와 검사 |
| 실패 분석 | `director/failures.py` | 규칙 기반 원인 8종과 근거 trial |
| 정책 | `director/policy.py` | 계열 Beta 사후분포 Thompson, uniform 스위치, 원인 코드별 머묾·이탈 |
| Director | `director/director.py` | 사이클 실행기: 전이마다 이유와 근거를 트랜잭션으로 기록, 멱등 처리기, 재개, 중복 실험 생략, 예산·자원·온도 PAUSED, 누출 차단, 쿨다운·소진·데이터 대기 계열 제외, 모두 막히면 PAUSED |
| 공통 | `research/guard.py`, `backtest/run.py`(`experiment_config`, 워밍업 평가 창), `backtest/panel.py`(`slice_panel` 워밍업) | |
| 도구 | `tools/run_director.py` | 실데이터 무인 사이클, CPU·메모리·토큰·비용 측정 보고서 |

## 실데이터 실행 기록 (가짜 LLM, 8심볼, 선별 2025-01~04, 확인 2025-05~06, 워밍업 30일)
- **실행 6회, 사이클 57개, trial: S2 46 · S3 31(모두 done), 실행 중 잔류 0, 같은 실험을 두 번 끝까지 평가한 경우 0.** LLM 호출 136건은 모두 가짜이며 청구 0입니다.
- 앞선 실행에서 결함 4건을 발견해 고쳤습니다(F-015). 테스트를 먼저 만들었습니다.
- **최종 실행 `fake-s7-on-posterior-20261109T194855` (universe n=3), `docs/measurements/phase3-fake-10cycles.md`**
  - 10/10 사이클 done, 10사이클 모두 GENERATE → SEARCH → BACKTEST까지 진행
  - trial 24건, 중복 0
  - VALIDATE 스텁 도달 3회(Phase 3 확인 구간 기준이며 검증이 아님)
  - 시간 38.0초, CPU 40.2초, 최대 private 메모리 813MB
- **Memory 재사용 증거(전이 근거)**
  - 2번째 사이클부터 직전 원인 코드를 읽었습니다(`last_causes`).
  - weak_signal·regime_dependent 뒤에는 그 계열을 쿨다운했습니다(예: 3번 사이클 `cooled_down=['volatility']`).
  - cost_erosion 뒤에는 한 번 머물렀습니다(6번 사이클 "stay in mean_reversion once").
  - funding_basis는 데이터 요청을 기록한 뒤 차단됐습니다.
  - 이미 평가한 격자 점은 계획 단계에서 제외됐습니다(`excluded_variants`).
- **관찰:** 계열 5개에 쿨다운 5사이클이면, 남은 계열이 하나뿐인 경우가 자주 생깁니다(5~7번 사이클). 고정 격자 27점은 몇 번의 실행으로 소진됩니다. 탐색 공간 확장과 쿨다운 길이 조정은 Phase 4 계획에서 실측으로 정합니다.
- **사이클별 LLM 비용**
  - 사전 최악 추정: 평가 사이클 약 $0.48, 쿨다운 사이클 약 $0.16
  - 가짜 응답 토큰을 Opus 5.5 정가로 환산하면 약 $0.007입니다. 가짜 응답이 짧아 대표성이 없습니다.
  - 실제 비용은 유료 측정 전까지 미확인입니다.

## 유료 API 경로 (2026-11-10 사용자 결정: 키 설정과 유료 호출 미승인)
- `director/claude_api.py`(`ClaudeApiLLM`)는 API 전용 경로로 남겨 둡니다. 자동 모델 fallback은 기본으로 꺼져 있습니다.
- `tools/run_director.py --llm claude-api`는 실행 전에 거부합니다(종료 코드 2). `--approve-paid-calls` 플래그는 삭제했습니다.
- 계획 9단계(유료 비용 측정)는 열린 상태로 둡니다.

## 실제 LLM 3사이클: 구독 CLI 경로 (2026-11-10, run `cli-s7-on-posterior-20261110`, `docs/measurements/phase3-cli-3cycles.md`)
- **경로:** 수정하지 않은 `claude` 2.1.321을 `-p`로 실행합니다. `auth status`에서 `authMethod=claude.ai`를 확인했고, API 과금 환경 변수는 없었습니다.
- **호출 조건:** 도구, MCP, 설정, 세션 저장을 모두 끄고, fallback 없이 실행합니다. 기록된 청구는 0건입니다.
- **결과:** 3/3 사이클이 done이지만 **trial은 0건입니다.** 가설 호출 6건(사이클당 2회 시도)이 모두 `schema_invalid`였습니다.
  - 1차 시도: `statement`가 600자를 넘었습니다(3/3).
  - 2차 시도: 길이는 고쳤지만 `required_features` 이름에 숫자가 들어가 `^[a-z_]{1,32}$` 패턴을 위반했습니다(3/3). 예: `ema_50_close`, `ret_24h`.
  - 원인: `api_schema`가 값 제약(maxLength, pattern)을 지우고 보냅니다. 그래서 모델은 그 제약을 1차 시도에서 알 수 없었습니다. 2차 재시도에서는 직전 오류만 받았습니다.
- **7개 항목**
  1. 유효한 DSL 가설: 0/6. **실패**
  2. 실패 분석이 다음 결정에 반영됨: 재시도에서 직전 오류는 고쳤습니다(길이). 사이클 사이에서는 정책이 계열을 바꿨지만(trend → mean_reversion → momentum), 스키마 원인을 학습하지는 못했습니다. **미달**
  3. Memory 사용: 백테스트 결과가 없어 발견이나 원인 근거가 쌓이지 않았습니다. **검증 불가**
  4. 중복 실험 없음: trial 0이라 자명하게 0입니다. **검증 불가**
  5. 스키마 오류 복구: 오류가 나도 중단 없이 안전하게 폐기 → REPLAN → DONE으로 갔습니다. **안전성은 통과, 복구는 실패**
  6. 사용량 한도 안전 정지: 실제 한도에 도달하지 않았습니다. 가짜 실행기 테스트로만 검증했습니다. **실제 미확인**
  7. 가짜 LLM과의 차이: 가짜 응답은 스키마를 항상 지킵니다. 실제 모델은 길고 상세한 문장을 쓰고, 숫자가 든 특징 이름을 씁니다. 가짜 LLM 테스트가 이 실패를 잡지 못했습니다.
- **측정:** 호출 6건, 평균 지연 11.8초, 출력 토큰 4,608개. 전체 시간 83초, 최대 private 메모리 793MB.
  - 정가 환산 추정 $0.97은 사전 최악 추정의 합계입니다. 구독이라 청구액이 아닙니다.
- **구독 플랜:** CLI `auth status`는 `subscriptionType=pro`, `planTier=pro`로 보고합니다. 사용자는 Max라고 확인했습니다. 차이의 원인은 **미확인**입니다(로그인 시점에 저장된 값일 가능성).
- **정책 판단 근거:** 공식 headless 문서의 인터페이스이고, 사용자 본인의 로그인이며, 수정하지 않은 바이너리를 소규모로 씁니다. 개인 자동화를 명시적으로 허용하는 문구는 없으므로 이 부분은 **미확인**으로 둡니다(ADR-025).

## 실제 LLM 3사이클 재검증: F-016 수정 후 (2026-11-10, run `cli-s7-on-posterior-20261110-r2`, `docs/measurements/phase3-cli-3cycles-r2.md`)
- **조건:** 커밋 94c5c5f(프롬프트 phase3-v2), 같은 CLI 경로·호출 조건, 사이클 3개(사용자 승인 상한). 청구 0건.
- **결과(research.db 읽기 전용 조회로 확인, 사이클 61~63)**
  - LLM 호출 9건(가설·계획·해석 × 3) 모두 1차 시도 `ok`. schema_invalid 0, 재시도 0.
  - 가설 3건: trend, momentum, volatility. `statement` 440~456자(상한 600). 특징 이름은 모두 DSL 문법 이름(예: `ema_480_close`, `ret_24`, `rolling_max_24_high`).
  - trial 9건(사이클마다 S2 2 + S3 1, 모두 done), 실험 키 중복 0, 전역 done 중복 0, running 잔류 0.
  - 실패 원인 기록: 61 missing_data·weak_signal·regime_dependent, 62 missing_data·cost_erosion, 63 missing_data·cost_erosion·overfit.
  - 시간 132.6초, CPU 21.0초, 최대 private 메모리 683MB. 호출 지연 7.4~20.8초.
- **7개 항목 재판정**
  1. 유효한 DSL 가설: 3/3. **통과**
  2. 실패 분석이 다음 결정에 반영됨: 계열이 trend → momentum → volatility로 바뀌었고, 전이 근거에 직전 원인 코드가 남았습니다. 3사이클이라 학습 효과 판단에는 표본이 부족합니다. **부분 통과**
  3. Memory 사용: 사이클마다 원인 코드와 발견 1건(3사이클 합계 3건, 예: finding 33·34, 근거 trial 참조)이 기록됐고, 다음 사이클 OBSERVE 전이 근거에 `last_causes`로 읽혔습니다. **통과(소표본)**
  4. 중복 실험 없음: 0건. **통과**
  5. 스키마 오류 복구: 이번 실행에서는 오류가 없었습니다. 복구 경로는 가짜 LLM `too_long`·`unknown_feature` 시나리오 테스트로 검증했습니다. **테스트로 통과, 실제 미발생**
  6. 사용량 한도 안전 정지: 실제 한도 미도달. **실제 미확인**
  7. 가짜 LLM과의 차이: F-016 실제 응답 6건을 회귀 고정했습니다(`tests/director/fixtures/f016_real_answers.json`).
- **관찰(원인 미확인)**
  - 3사이클 모두 `missing_data`가 기록됐습니다. 가설의 `required_data`는 모두 `["klines"]`였고, 원인 근거는 `funding_not_modelled` 표시(OPS-003/006)입니다. 즉 가설이 아니라 펀딩 미모델 상태 때문에 붙는 원인입니다. 이 원인이 매 사이클 붙는 것이 정책 신호를 흐리는지는 Phase 4에서 판단합니다.
  - `exhausted`: trend는 1사이클 뒤, momentum은 2사이클 뒤 고정 격자 소진으로 제외됐습니다(이전 실행에서 평가한 점 포함). Phase 4 계획의 "27점 격자 한계" 1번을 실데이터로 다시 확인한 것입니다.
  - CLI가 보고한 `input_tokens`는 호출당 2이고 나머지는 `cache_read_tokens`(최대 1,638)입니다. 첫 사이클은 캐시 0입니다. CLI의 입력 토큰 집계 방식은 **미확인**이라 입력 토큰 실측값으로 쓰지 않습니다.
  - 측정표 헤더의 비용 문구는 `tools/run_director.py` 문구 수정 전 코드로 생성돼 "가짜 LLM" 문구가 남아 있었습니다. 수치는 그대로 두고 헤더에 정정 메모를 달았습니다.
- **Phase 4 반영:** 탐색 자체는 LLM 없이 돕니다. Director 호출은 사이클당 3회, 지연 약 10~45초/사이클을 예산 초깃값으로 씁니다.

---

# Phase 4: 대규모 탐색 (계획 `docs/plans/2026-11-10-phase4-search.md` 1~6단계, `docs/plans/2026-11-19-phase4-7-build.md` 1~6단계)

## 상태: **IMPLEMENTED / 완료 기준 2개 충족(회계 누락 0, 비용 예측 대역 비율 0.9 = 기준 경계)** (2026-11-19, 최종 배치 r4)
- **구현 파일:** `strategy/space.py`(사전 등록 공간, ADR-027), `search/`: `s0_stage`, `s1`·`s1_stage`(ADR-028), `promotion`·`s2_stage`(5% 무작위 승격, 이벤트 엔진 자동 전환 F-018), `cost_model`, `optimizers`(Random·TPE, ADR-029), `compare`, `multiplicity`·`neff_stage`(ONC·DSR, ADR-030), `bandit`(ADR-031), `archive`(MAP-Elites, ADR-032), `pipeline`(드라이버, ADR-033); `director/director.py` `search="space"` 모드; `tools/run_search.py`.
- **실데이터 배치(8심볼 1h, 선별 2025-01~04, 확인 05~06, 계열 5 × 탐색기 2 × S1 200):** `docs/measurements/phase4-search-batch.md`. 1차(`search-s7-20261119`, S2 벡터 엔진): trial 4,173 = 단계 합(누락 0), 비용 비율 대역 안 0.8, S2 178건 중 127건이 경로 의존 거부(F-018). 최종 `search-s7-20261119-r4`(S2 이벤트 자동 전환, ONC 벡터화 뒤): 10배치 604초, 최대 private 838MB, trial 4,173 = 단계 합(누락 0, running 잔류 0), S2 178/178 done, 비용 예측/실측 비율 20개 중 18개가 [0.5, 1.5] 안(**0.9**, 밖은 funding_basis 배치의 S1 1.73·S2 2.53), 수집기 gap 수 전후 동일(9,336), heartbeat 정상.
- **판정:** 두 기준 **충족**(비용 대역 비율은 정확히 0.9로 경계값. funding_basis는 S1 점수가 전부 미정의라 승격이 무작위 7~16건으로 다른 계열과 달라 예측이 어긋났다). 비용 모델은 배치마다 재적합하며 표본이 늘면 다시 측정합니다. **성과 주장은 없습니다**(모든 S3 보상 0 = 확인 구간 SR이 귀무 E[max] 이하, 창별 최고 S3의 DSR 보수값 0.04).
- **관찰:** funding_basis는 펀딩 미적재(OPS-006)라 S1 점수가 전부 미정의 → 무작위 승격만 S2로 갔습니다. N_eff는 선별 창 14(S2+ 639), 확인 창 2(S2+ 75)이고 N_total(S1 포함)은 약 8,000~8,600이라 DSR_total이 지배합니다. S1 대 S3 순위상관은 쌍이 2~4개뿐이라 판단 불가(trend −0.4, mean_reversion −1). 합성 Random 대 TPE는 3초 예산(약 36~40 평가)에서 둘 다 회수율 0 — 예산이 너무 작아 비교가 아니라 보고일 뿐입니다.
- **결함 기록:** F-018(S2 벡터 엔진 경로 의존 거부), ONC 성능(trial 300에서 수십 분 → 벡터화·k 상한 30, 18초).

---

# Phase 5: 독립 검증 (계획 `docs/plans/2026-11-19-phase4-7-build.md` 7~12단계)

## 상태: **IMPLEMENTED(라이브러리·도구) / 종단 FWER 점추정 0.04(200회) ≤ 0.05이나 95% 상한 0.077로 미확정 / 상시 validator 프로세스 없음** (2026-11-19)
- **귀무 검증(`docs/measurements/phase5-null-pipeline.md`):** random arm 3/100(0.03, Wilson [0.010, 0.085]), tpe arm 5/100(0.05, [0.022, 0.112]), 합계 8/200(0.04, [0.020, 0.077]). 사전 등록 목표 0.05를 점추정은 넘지 않지만 반복 수가 적어 확정 불가(ADR-022 예고). α/k=0.0025 기대치보다 통과율이 한 자릿수 높은 점은 **미확인 원인**(합성 귀무가 24h 블록 내부 자기상관을 보존 → 완전 귀무 아님 가능성 / 부트스트랩 SE 과소 / 스트레스 조건 상관)으로 기록했고, 규칙을 완화하지 않고 최종 검증 단계에서 shuffle 귀무로 재측정합니다.
- **검정력(알파 주입, arm당 30회):** random 드리프트 0.0015/h → 2/30·1/30, mechanism 평균회귀 0.015 → 0/30·1/30. 귀무 통과율과 구별되지 않아 **검정력 ≈ 0**(심은 알파가 α/k 기준에 비해 너무 약함). 강도·구간을 키운 재측정이 다음 항목이며 기준값은 바꾸지 않습니다.
- **구현 파일:** `validator/store.py`+`migrations/0001`(ADR-034), `validator/verdict.py`(ADR-035), `validator/stepm.py`(ADR-035), `validator/null_pipeline.py`+`tools/run_null_pipeline.py`(ADR-036), `validator/lifecycle.py`+`migrations/0002`·`validator/prior_knowledge.py`(ADR-037), `research/migrations/0003_validation.sql`(outbox), `DirectorConfig.anonymize`.
- **테스트:** store 5(예산 k·재질의 차감·1비트 ack·해시 체인 변조 탐지·research 역할 holdout 거부), verdict 6(손계산·귀무 기각률·부트스트랩 결정성·손익분기), stepm 4(귀무 FWER ≤ α, 알파 검출, medoid), null_pipeline 4, lifecycle 6.
- **측정:** `docs/measurements/phase5-null-pipeline.md`(100회 반복, Random·TPE arm). Director(가짜 LLM) arm은 별도.
- **범위 밖:** 실제 holdout(2026-07-01~11-01 벌크)에 대한 질의는 아직 0건입니다(k=20 예산 미사용). 사전 등록 값 ADR-022는 그대로이며 확정 제안은 Phase 5 문서 단계에서 합니다.

---

# Phase 6: 모의매매 (계획 13~17단계)

## 상태: **IMPLEMENTED / 30일 운영은 사용자 작업 등록 대기 / 대상 전략 0개** (2026-11-19)
- **구현 파일:** `paper/ledger.py`+`migrations/0001_ledger.sql`(해시 체인 원장, 멱등 client_id, UNCERTAIN 조회만), `paper/engine.py`(호가 표본 체결·부분 체결·관통 규칙), `paper/feed.py`(bookTicker → 1분 mid 봉 → 패널), `paper/divergence.py`(신호·지연·스프레드·부분 체결 분해, 봉인 전 요약), `paper/monitor.py`(CUSUM·슬리피지·gap 저하 → Degraded), `paper/run.py`(프로세스), `risk/limits.py`·`risk/policy.py`(ADR-038), `tools/register_paper_task.ps1`, 모니터 `OPTIONAL_HEARTBEATS`.
- **테스트:** ledger·engine 7, divergence·monitor 3, feed·tick 2, risk 4.
- **미완료:** 30일 운영(사용자가 `register_paper_task.ps1` 실행 후 시작), 읽기 키 기반 수수료·증거금(보수값 유지, 미확인), 대상 전략이 생기려면 Phase 5 validator가 실제 holdout 판정을 내려야 합니다(현재 0건).

---

# Phase 7 준비: 노트북 쪽 코드 (계획 18~21단계)

## 상태: **코드 준비 완료 / 실행은 사용자 결정 대기** (2026-11-19)
- **구현 파일:** `live/signing.py`(ed25519, `cryptography==50.0.2`), `live/orders.py`, `live/deadman.py`, `live/testnet.py`(요청 형식, `unverified`), `docs/live-rehearsal.md`(사용자 결정 7개와 리허설 7단계). ADR-039.
- **테스트:** signing 2, orders·deadman·testnet 5.
- **하지 않은 것(설계대로):** 키·실거래 호스트·법률 확인·실주문·테스트넷 호출.

# v2.2 재구축 (`docs/plans/2026-11-20-v22-rebuild.md`)
## 상태: **IN_PROGRESS** (2026-11-20)
- **A0 (01f2f8c, CI 44622826560):** v2.2 설계 개정판(`docs/plans/2026-11-20-autonomous-quant-research-v2.2.md`), ADR-040~048 사전 등록. 2020-01~2024-11 데이터는 아직 연구 역할로 읽지 않았다.
- **A1 (모의매매 피드 메모리):** `paper/feed.py` `LakeFeed`가 lake 파일 하나씩 부분 1분봉으로 줄여 프로세스 수명 동안 캐시하고 병합한다. 원시 호가는 미체결 주문의 체결 창(가장 이른 도착 −5분 ~ 현재)만 읽는다. `tick(feed=...)`은 `MarketFeed` 프로토콜을 받는다. 실측(실제 lake, 45일 창 = 수집된 231파일 628MB, 8심볼): 최초 8.0초·캐시 재호출 0.14초, 프로세스 private 237MB(`POLARS_MAX_THREADS=2`; 기본 스레드 수는 약 1GB), 메모리에 동시에 올린 원시 행 최대 180,000(파일 1개). 종전 방식은 231파일 전체를 한 번에 concat. 예약 작업은 스레드 2개를 먼저 정하는 `python -m quant_research.paper`(`paper/__main__.py`)로 실행. 계획과의 차이: 캐시는 디스크(`paper/cache`)가 아니라 프로세스 메모리(부분 봉은 45일 8심볼 약 8만 행) — 쓰기 경로를 늘리지 않기 위해.
- **독립 리뷰(Phase 4~7 변경분, `code-reviewer`):** High 5·Medium 6·Low 9건 보고. 확인·수정은 다음 단계(리뷰 수정)에서 테스트 먼저.
- **리뷰 수정 커밋:** ac730ed(validator), 360d282(search), 2984ad9(live), edb43aa(paper, A1 포함), 71c7260(docs) — CI 44663936702 success. 리뷰 4회(F-019). 마지막 0행 세그먼트 수정은 4차 리뷰가 제시한 수정이며 5차 리뷰 없이 커밋했다(hook 1회 차단 후 재실행).
- **A2 (판정 규칙 v2):** `DecisionRule`에 사전 조건(활동일 ≥ 60, 독립 진입 ≥ 30, 평균 총노출 ≥ 5%, holdout ≥ 600일)과 PSR 병행. 미달은 `Verdict.insufficient` → `register_and_judge`가 제출을 거부하고 질의를 쓰지 않는다. 보정표 `docs/measurements/phase5-verdict-calibration.md`: v2.1(부트스트랩만, 60일) 거짓양성 0.008~0.33 → v2(600일) 밀집 0.0012·AR(0.3) 0.0036, 700일 전 귀무 ≤ 0.0027(상한 0.00375). 250일은 상한 초과(0.0055)라 최소 길이를 600일로 사전 등록(ADR-042 보강). 남은 한계: 강한 자기상관에서 상한 근접.
- **A2 커밋:** a28235a, CI 44669238136. 리뷰 반영(진입 수 기준, 하니스의 불충분 분리) 뒤 재리뷰 없이 커밋(hook 1회 차단 후 재실행).
- **A3 (종단 FWER 하니스):** 89dca8e, CI 44674612084. `replicate_epoch`(전 계열 탐색 → 확인 SR 양수 생존자를 SR 순으로 k회까지 판정, 불충분 미차감, epoch당 통과 여부), `EpochResult`(후보 0 epoch = 측정된 미통과, 전부 불충분 = 측정 불가), 합성 시장 길이 지정·귀무 3종(부트스트랩·블록 순열·블록 부호 뒤집기)·단순수익률 중심화, 알파 강도는 거래 가능한 전략(전 심볼 매수 / 직전 시간 역행)의 총 시간 z를 목표로 시뮬레이션 보정, `tools/run_null_v2.py`(epoch마다 설정 포함 jsonl). 리뷰 2회: 기본 귀무가 base 기간 drift를 심던 문제(700일 'null'에서 z≈2.9), 해석식 강도의 과대(심볼 상관 0.76), k 불일치·null 이름 오타·분모 정의 등 수정. 측정(부호 뒤집기 귀무 200 epoch) 진행 중: 이 측정은 수정 전(로그수익률 중심화) 코드로 돌고 있으며, 그 편향은 FWER를 높이는 쪽이라 상한 ≤ 0.05면 결론은 유효하다(재리뷰).
- **A4 (bandit 보상 분리):** bandit이 있으면 S1·S2는 선별 구간 앞 75%에서, 최고 S2 후보를 뒤 25%에서 다시 평가(`fold '<fold>:val'`, 별도 trial)해 그 결과로만 보상한다(`split_for_reward`, `_reward_run`, `batch_reward`). Director space 모드는 bandit을 파이프라인에 넘기고 확인 구간(S3) 결과로는 갱신하지 않는다. 테스트: S3가 있든 없든 보상이 같다.
- **A4 커밋:** 9bd3346(A3 후속: 단순수익률 중심화·귀무별 보정), 94e76b3(A4), CI 44678021445. 리뷰 반영(보상 귀무 SR 0, val trial 회계, 메모리 가드, 최소 분할) 뒤 재리뷰 없이 커밋.
- **A6·A7 (e2d22aa, 로컬):** S3 = 상위 `s3_top` + 나머지 S2 생존자의 무작위 5%(`s3_random_rate`), 배치 도구 기본 `--s3-top 5`. 비용 예측은 평가된 trial 각각의 rows·ops와 실제 S2 건수로(`SearchResult.predicted`). 실데이터 배치 재측정(순위상관 쌍 수, 대역 비율)은 귀무 측정이 끝난 뒤.
- **A8:** `tools/run_director.py --search space`(+ `--s1-count`, `--top-k`). 구독 CLI로 실데이터 3사이클: 3/3 done, 사이클당 약 31초, 청구 0(`docs/measurements/phase4-director-space-cli.md`). 측정표의 `done_duplicates 188`은 DB 전체(이전 배치들) 누적 지표이며 이 실행의 중복 생략은 0이다.
- **A9:** 모의매매가 `pit_top_liquidity`를 아예 적용하지 않던 결함(전 구성원 매매 vs 백테스트는 상위 n) 수정: `target_weights`가 `select_top_liquidity`를 쓰고, 순위 기준은 bookTicker 표본 수가 아니라 직전 완결 월의 bulk 1분봉 **거래** quote volume(`LakeFeed.liquidity`, 최대 1개월 지연). `paper/run.py` 루프·`approved_strategies` 테스트 추가. Upbit 체결 모델은 T6 데이터 뒤로 이월.
- **A10 (OPS-009):** 열린 critical incident는 6시간마다 재알림(catalog 마이그레이션 0007 `last_notified_ns`), supervisor가 자식별 연속 단기 실행 횟수를 `run/supervisor.state.json`에 쓰고 모니터가 10회 이상이면 `restart_loop:<child>` critical, `register_paper_task.ps1`이 `run/paper.expected`를 써서 등록 뒤에는 paper heartbeat가 없어도 감시.
- **A11:** `neff_groups(fold_prefix=)`로 실행별 N_total을 누적과 따로 보고(DSR은 누적 유지). S0/S1 재평가 회피는 F-019(재사용 S1)로 이미 반영.
- **A12:** ONC — 완전 상관 집단은 N_eff 1, k 상한 `onc_k_cap(n) = max(30, ⌈2√n⌉)`(≤ n−1). 배치 도구 DSR 표는 귀무 분산 `sr_variance(0, skew, kurt, T)`, 합성 Random 대 TPE 비교는 예산 60초 이상일 때만(기본 끔). 정책 HMAC 키 평문은 ADR-048에 위험 수용으로 기록됨.
- **A6~A12 리뷰 수정:** (1) 거래량 없는 심볼이 0으로 순위에 들던 문제 → `select_by_liquidity`(값이 있는 구성원만 상위 n, 동률은 이름순), 거래량 자료가 전혀 없으면 해당 전략은 결정하지 않고 포지션 유지(`no_liquidity`), (2) 다운로드 중인 월 → 심볼마다 가장 최근 완결 월, (3) 회복한 자식의 연속 재시작 횟수 초기화(실행 120초 이상) + 60초 주기 상태 갱신 + 10분 넘은 상태 무시, (4) 상태 파일 쓰기는 PermissionError 시 제자리 쓰기, 어떤 OSError도 supervisor를 멈추지 않음, (5) `s3_random_rate` 기본 0(배치 도구만 0.05), 표본 S3 시간은 bandit 보상 비용(`reward_cost_stages`)에서 제외, (6) 비용 예측은 이번 배치에서 새로 평가한 trial만, (7) paper 작업 해제 절차(operations §17), (9) ONC k 상한 최대 40(`MAX_K_CEILING`; n=400에서 30→45초). 남은 한계: 상한 40은 독립 trial이 40개를 넘어도 N_eff ≤ 40으로 둔다(누적 N_total DSR이 보수 쪽 하한).
- **B1 (S1 최소 표본):** 이벤트 또는 IC 결정 < 30이면 점수 −∞, 이상이면 t·n/(n+30)(`S1Result.score`). 충실도 표는 저장된 점수 대신 현재 규칙으로 재계산.
- **B2 (봉인 epoch 2, 코드):** 위 ADR-040 보강. 리뷰 반영: event가 holdout인 행이 available만 연구 창이면 보이던 경계 문제, 이전 백업 스냅샷(seal_window 없음) 복원 검증이 죽던 문제. 운영 catalog에는 마이그레이션 0008만 적용됨(seal_window 0행); 등록(`--apply`)은 귀무 측정 종료 뒤.
- **B2 등록 완료 (2026-11-20):** 귀무 측정(구 코드) 종료 뒤 `tools/register_seal_epoch2.py --apply` 실행, exit 0. 9개 데이터셋(spot klines, um book_depth·funding·index·klines·mark·metrics_5m·premium, upbit.candles_1m)이 epoch 2, 연구 창 2개. 재실행 dry run은 대상 0(멱등). 2차 리뷰 반영: 수신 시계가 늦어 available < event인 holdout 이벤트가 연구 창 끝에서 보이던 문제(event < 창 끝도 요구), 충실도 테스트가 `fidelity_by_family`를 직접 검사.
- **A3 부호 뒤집기 귀무(89dca8e 코드):** 200 epoch, 측정 159, 후보 0인 epoch 10, 측정 불가 41, FWER 0.000(Wilson 95% [0.000, 0.024]), 평균 질의 2.3, 불충분 비율 0.50 → 기준(상한 ≤ 0.05) 충족. `docs/measurements/phase5-null-v2-signflip.md`. bootstrap·permute 100회씩 진행 중(B2 코드).
- **B3 (패널 저장소·PIT 유니버스, D7):** `backtest/panel_store.py`. 심볼별 shard를 `load_panel`로 만들고(봉인·PIT 규칙 그대로) float32 parquet로 `qr-data/cache/panels`에 캐시한다. 키 = sha256(심볼, 창, 패널 설정, 규칙, 역할, 멤버십, 데이터셋별 시간 의미·유효/최신 lag, 봉인 창, lake 파일(경로·크기), 생성 코드 소스, polars 버전). 행은 첫 as-of 입력부터 마지막 체결 구간(+마지막 봉을 처음 보는 결정)까지 유지하고 구성원 공백 행도 남긴다(행 기반 피처). `load_universe_panel(top_m)`: 각 달의 거래 유니버스 = 월초 구성원 중 전월 거래대금(그 달 첫 결정 시점에 보이던 봉만) 상위 M, 창의 첫 달은 웜업(`evaluate_from_ns`). 측정 도구 `tools/build_panels.py`(연구 게이트로 중단 시 exit 3, 재실행이 이어받음). 리뷰 2회 반영: 공백 행 삭제로 shift/rolling이 공백을 건너던 문제, 키에 lag 누락(재보정 뒤 옛 shard 재사용 = 미래 정보), 임시 파일 충돌, 파일 목록 불일치, 월초 멤버십, `Window.months` 경계(ns-1이 float에서 다음 달로 반올림).
- **B3 실측 (2026-11-20):** 창 2(2024-12~2026-07) 1h top-100: 438심볼, 빌드 533초(최대 1.07GB), 적재 42초(최대 1.58GB), 249만 행(383MB). 창 1(2020-01~2023-01) 1h top-100: 155심볼, 빌드 470초(최대 1.52GB), 적재 24초(1.57GB), 240만 행(371MB). 캐시 합계 0.44GB. `docs/measurements/b3-w2-1h.md`, `b3-w1-1h.md`. 적재 최대가 연구 게이트 2GB에 가깝다: 1h 셀은 창별·top-M별로 한 번에 하나.
- **A3 귀무 측정 (B2 코드, 100 epoch씩):** bootstrap 판정 79·통과 0(Wilson 95% 상한 0.046), permute 판정 81·통과 0(상한 0.045), 앞서 signflip 159·0(상한 0.024). 세 귀무 모두 기준(상한 ≤ 0.05) 충족. `docs/measurements/phase5-null-v2-bootstrap-permute.md`. 검정력(z = 2·4·6, random·mechanism, 30회씩) 실행 중.
- **B4 (데이터 tier, 코드):** (1) bootstrap이 ADR-013 epoch 1에 남은 벌크 데이터셋을 즉시 epoch 2로 옮긴다(새 tier도 처음부터 H_hist 봉인; 동시 실행 경쟁은 no-op). (2) T5 `bulk/flow.py`: aggTrades 월 파일을 체크섬 검증하며 디스크로 스트리밍, 64MB 조각 단위 1분 테이커 흐름 집계(매수·매도 수량·금액, 체결 수, 10만 USDT 이상 대형 체결 금액), 원본 zip 삭제, 데이터셋 `binance.um.bulk.agg_flow_1m`. (3) `tools/bulk_extras.py`: `--kinds aggTrades`, tier 옵션 `--top N`·`--since YYYY-MM`(검증), tier 실행도 `bulk.lock` 공유. (4) T7 `bulk/external.py` + `tools/fetch_external.py`: Fear & Greed, Coin Metrics Community, Deribit DVOL(키 불필요, 조사 `docs/measurements/b4-t7-sources.md`), 문서화되지 않은 공개 시각은 보수적 lag로 등록. (5) catalog 마이그레이션 0009: dataset venue에 `external` 추가(테이블 재구성, 외래 키 검사 후 커밋; 행 내용 불변). **실제 다운로드는 미실행**: 이 세션의 백그라운드 다운로드가 권한 검사로 거부되어 사용자 실행 명령으로 넘긴다.
- **B4 리뷰 반영 (2차):** Coin Metrics 잠정(flash) flow 지표 제외(오늘 받은 확정치를 D+2에 알 수 있던 값으로 쓰는 편향), 일부만 다시 받은 달은 이전 버전과 병합(새 값 우선), 버전 이름 ns 단위·기존 이름 거부, DVOL 미확정 캔들 제외, 파서 오류를 `ExternalSourceError`로, `load_dataset`이 외부 데이터셋도 최신 버전만, bootstrap 등록 경쟁 허용(`tolerate_race`), 파일럿 전용 aggTrades 작업 폴더, `--limit-months` 검증. 운영 catalog는 이미 user_version 9(마이그레이션 0009 적용; 검정력 측정이 실데이터 기본 패널을 읽으며 catalog를 열 때 적용된 것으로 보임). 리뷰어가 읽기 전용으로 foreign_key_check 빈 결과·integrity ok·dataset 25행·trigger 11개를 확인.
- **B5 (공간 재설계, D5):** 위 ADR-046 보강 2. 엔진 리밸런스 주기·무거래 밴드(두 엔진, 기준 사례 + 일치 속성 테스트), 명세 필드(기본값이면 해시 불변), 주기 불일치 거부, 공간 v2 15개와 `space_of`(v1 조회 경로 그대로), S3 최소 노출.
- **B6 (계열 확장, D6):** 위 ADR-046 보강 3. 새 계열 6개(총 11, v2 공간 33개), 기준 사례 테스트(합성 효과 회수 t > 3, 랜덤 워크 |t| < 3). 데이터가 필요한 4계열은 보류로 기록.
- **B7 (자율 캠페인 러너, D8):** 위 ADR-047 보강. 순수 핵심과 구동기를 테스트로 확인했다(원인 분류 표, 전이, 은퇴, 큐 우선, 재시작 후 같은 결정, 중단 후 재개 시 평가 trial 중복 0, 음성 결과와 다음 tier). 실행 도구 `tools/run_campaign.py`를 추가했다.
- **B7 리뷰 반영:** ADR-047 보강의 "리뷰 반영(B7)" 12건(폐포 BFS, research 잠금, 귀무 기대 최대 SR 기준, S2-S3 짝 맞춤, bandit 척도, 배치 오류 기록, 재개 설정 고정, 시간 예산 종료 코드, 경로·run-id, 웜업 상한, 표 이스케이프, 무작위 탐색).
- **B8 (validator 프로세스):** 위 ADR-041 보강. `validator/process.py`(제출·대기 요청·판정·거부·최종 비트), 도구 2개. 테스트: S3만 1회 제출, 실제 규칙에서 짧은 holdout은 거부되고 예산을 쓰지 않음, 판정 시 1비트만 ack에 남고 holdout trial은 research.db에 없음, 접근 로그 체인 검증, 다른 규칙 요청 거부, 기원별 최종 비트 표.
- **A3 완료 (2026-11-20):** 귀무 3종 FWER 기준 충족, 검정력은 드리프트 z=6에서 61%, 메커니즘 0%(4계열 공간에 1봉 되돌림 계열 없음 → `xs_reversal` 포함 재측정이 후속). `docs/measurements/phase5-power-v2-summary.md`.
- **B11 (모의매매 인프라 점검):** `tools/paper_smoke.py`. 실제 lake의 최근 12시간을 1시간마다 13틱 돌렸다. 더미 전략은 v1 trend, 동일 가중, top-5이고, 정책 키는 일회용, 원장은 `qr-data/paper/smoke-*`의 새 원장이다. 주문 28건을 내고 lake 호가로 체결했다. 대사 불일치 0, 원장 해시 체인 정상, 남은 미체결 1건은 마지막 틱의 주문(체결 구간을 lake가 아직 덮지 않음)이다. `docs/measurements/b11-paper-smoke.md`. 예약 작업 등록(`tools/register_paper_task.ps1`)과 실제 정책 키는 사용자 항목이다.
- **B8·B11 재리뷰 반영:**
  - 재시도 요청도 예산·규칙을 먼저 검사한다. 이미 등록된 요청을 닫을 때는 `refuse`, 등록 전이면 `record_refused`를 쓴다.
  - 캠페인의 일시 예외는 MemoryError·PermissionError뿐이다. FileNotFoundError(데이터 없는 셀)는 셀 오류로 기록해 은퇴시킨다.
  - `DecisionRule.stress_version = 2`를 두어 규칙 해시가 스트레스 정의를 식별하게 했다.
  - validator 도구의 holdout 측 정보는 로그로 보낸다.
- **B9 (캠페인 1차, 2026-11-21):** `tools/run_campaign.py --run-id c1 --timeframes 4h 1d --top-m 100 --windows w2`(격자 22셀, w1 셀은 전이 규칙이 추가), 4회 실행(앞의 3회는 연구 게이트 2GB·시스템 메모리 부족으로 멈춤 → F-020 수정, `POLARS_MAX_THREADS=2`로 재개). 100배치, 셀 36개, 후보 0, 종료 사유 "no eligible cell"(모든 셀 은퇴). 원인: unstable 59, sparse 18, no_signal 17, data_missing 4(funding 셀), cost_dominated 2. 셀별 최고 S2 일간 SR(비용 후)은 0.14 이하이고 S3 기준(귀무 기대 최대 SR)을 넘은 셀이 없다. `docs/measurements/campaign-c1.md`. 성과 주장 아님. 장기 실행용 `tools/register_campaign_task.ps1`(사용자 실행, 기본 run id c2, 매시간 재개, 6시간씩, 목록 인자는 쉼표·공백 문자열로 받아 등록 때 검증)과 `run_campaign.py --polars-threads`(기본 2, 명시하면 환경변수보다 우선)·`--log-file`(예약 실행의 거부·정지·traceback 기록)을 추가했다. 리뷰 지적 4건 반영.
- **A5 (펀딩 적재, 다운로드):** `tools/bulk_extras.py --kinds fundingRate` 전 유니버스. 632심볼, 월별 파일 10,342개, 1,244,799행, 2020-01~2026-10, 실패 0. 3회에 나눠 끝났다(시스템 메모리 부족으로 세션이 한 번 중지, 한자 심볼 이름의 콘솔 출력 cp949 오류로 한 번 중지 → `Log`가 콘솔에 못 쓰는 문자를 이스케이프하도록 수정, 파일 로그는 원래 이름 유지). 남은 것: 펀딩 포함 S1·funding 셀 측정은 B10에서.
- **A6·A7 실데이터 재측정 (2026-11-22):** `tools/run_search.py --run-id a6a7`(8심볼 1h, 5계열 × tpe·random = 10배치, 1,264초, 최대 private 848MB, trial 4,249건, 회계 누락 0). `docs/measurements/v22-a6a7-search-batch.md`.
  - A6 충족: 이 실행의 5계열 모두 S1 대 S3 쌍 ≥ 10(trend 13, mean_reversion 13, momentum 13, funding_basis 11, volatility 14). 순위상관은 -0.36~0.38로 약하고 부호도 섞였다. S1이 S3를 거의 예측하지 못한다는 측정이다.
  - A7 미충족: 비용 예측 대역 [0.5, 1.5] 안의 비율 0.3(기준 0.9). S1 1.04~1.84배, S2 1.99~3.11배로 모두 과대 예측. 원인 조사(읽기 전용 probe): 이 실행만으로 맞추면 기울기가 ≈ 0(trial 비용이 rows × ops와 거의 무관한 고정비)이고, 전체 trial(c1 등 다른 패널 15,548건)을 합쳐 맞춘 기울기가 이 실행에 외삽돼 S2 2.46배가 된다. 다른 실행을 빼도 2.70배라 "합친 것"만이 원인은 아니고 모형(rows × ops 선형)이 맞지 않는다. 수정 방향(환경·패널 크기별 적합, 최근 trial 가중 등)은 설계 선택이라 계획 밖이다.

# v2.3 멈추지 않는 자율 캠페인 (`docs/plans/2026-11-22-v23-never-stop.md`)
## 상태: **IMPLEMENTED(단계 1~12, CI 녹색) / 장기 무인 실행은 사용자 예약 작업 등록 대기 / 통과 전략 0** (2026-11-23)
- 계기: c1이 100배치 만에 `exhausted`로 끝났다. 데이터 요청 큐를 소비하는 곳이 없었고, 데이터가 들어와도 은퇴한 셀이 다시 열리지 않았으며, 장기 실행 수단도 없었다(2026-11-22 분석).
- v22-rebuild 계획은 `done`으로 닫았다. 남은 A5·A7·B4·B10·B12는 이 계획으로 옮겼다.
- 사용자 결정(2026-11-22):
  - 통계 기준은 그대로 두고 검정력을 높인다.
  - 장기 실행은 사용자가 예약 작업으로 등록한다.
- 단계별 커밋과 CI run id는 `docs/test-results.md`에 있다. 요약:
  1. ADR-049 사전 등록: 라운드, 누적 S3 N, 결합 확인, 비용 모형 v2, 데이터 큐.
  2~3. 라운드
     - 데이터가 들어온 data_missing 셀을 다시 열고(본 버전과 비교), 사전 등록 격자 G1→G4를 차례로 더한다.
     - 열 셀이 없을 때만 `waiting_data`로 멈춘다.
     - 셀이 바닥나도 캠페인은 끝나지 않는다.
     - c1을 그대로 재개한다(계획 차이: c2 대신).
  4. 두 연구 창 결합 확인
     - 후보 조건: 자기 창 S3 > 0, 교차 S3 > 0, 결합 SR > 두 분할 누적 N 귀무 기준.
     - 이전의 창별 기준은 보고용으로만 남겼다.
  5. 데이터 큐 소비 도구
     - 파일럿 → 투영 → 상한 → 전체 순서로 진행한다.
     - 진척 없는 tier는 deferred, 상한에 걸리면 skipped_cap.
  6. 비용 모형 v2. **A7 기준 미충족**: 보류 대역 0.795, 기준 0.9.
  7. 패널 metrics·spot 열(요청 시), 계열별 패널 데이터셋.
  8. 새 계열 3개: oi_positioning(계약 수), taker_flow, spot_basis.
  9. 후보 → validator 자동 제출
     - validator 로그에서 트레이스백 지역변수를 제거했다(holdout 값 유출 경로 차단).
     - 접근 로그가 계열 패널 데이터셋까지 기록한다.
  10. 예약 작업 스크립트 3개와 Pester 8/8.
- 실데이터
  - funding 완료.
  - metrics 5m 다운로드 진행 중(세션 백그라운드, 1.75시간 단위로 재개).
  - spot·bookDepth·aggTrades·external은 큐 대기. 투영은 `docs/measurements/v23-data-pilot.md`.
  - c1 라운드 2 시작(측정: `docs/measurements/campaign-c1-r2.md`).
  11. 실데이터 시동
     - c1이 라운드 2로 넘어갔다. 펀딩 셀 4개가 다시 열렸고 새 계열 셀 6개가 추가됐다.
     - 결함 발견: metrics를 받는 도중(100심볼 중 약 20개)에 taker_flow 셀 2개가 돌아 1회씩 썼다.
     - 수정: 끝나지 않은 tier는 그 틱에서 쓰지 않는다(`unready_datasets`·`usable_datasets`·`visible_coverage`). 상태 파일을 읽을 수 없으면 틱을 거부한다.
- 사용자 작업(멈춤 조건): 예약 작업 3개 등록(`docs/operations.md` §18), lake 상한 상향(필요 시), 실거래 관련 결정.
  12. 최종 리뷰(전체 범위)와 수정 (ADR-049 보강 2)
     - tier 심볼: metrics·spot은 `--top` 없이 유니버스 전체를 받는다. 이전 규칙은 사후 정보로 고른 100심볼이 월간 유니버스의 41~79%만 덮었다.
     - 입력 커버리지 하한: 멤버 행의 80% 미만이면 data_missing.
     - tier 오류: 3회 이어져도 `failed`가 아니라 `deferred`가 되어 계속 재시도한다.
     - 캠페인 틱: tier 상태를 패널·라운드마다 다시 읽는다. 라운드 계산 중 읽기에 실패하면 틱을 일시 정지(gate)로 끝낸다(재확인 지적 1).
     - 예상되는 음성 결과: catalog의 metrics 첫 월은 2020-09다. w1 선택 구간(2020-02~2022-02)은 전체를 받아도 80%에 못 미칠 수 있고, 그러면 w1의 `oi_positioning`·`taker_flow` 셀은 `data_missing`으로 남는다.
     - 미확인: funding·premium의 행 단위 커버리지. 파일 단위는 0.989~1.000(catalog 실측)이다. 다음 캠페인 틱에서 기존 funding/premium 셀에 `data_missing`이 새로 생기는지 확인한다.
     - 데이터 큐: 단일 인스턴스 잠금. 다운로드 시작 전에 상태 항목을 먼저 쓴다. 전체 유니버스 tier의 투영은 1분봉 (심볼, 월) 수 기준.
- 남은 한계
  - S3 뒤에 예외로 끝난 배치의 S3는 귀무 N에서 빠진다(건당 1, 기준이 내려가는 방향).
  - 큐에 tier 밖 데이터셋(예: premium) 요청이 오면 처리되지 않고 대기한다.
  - `failed`·`skipped_cap` 알림이 없다. 상태 파일을 직접 확인해야 한다.
  - 캠페인 보고서 표에 결합 확인 열(cross·pooled)이 없다.
  - 비용 모형 v2는 캠페인에 연결되지 않았다(run_search와 측정 도구만 사용).

# v2.4 실행 가능한 공간으로 재실행 + 결합·Ridge 셀 (`docs/plans/2026-11-23-v24-feasible-rerun.md`)
## 상태: **단계 1~11 구현 / c2 무인 실행은 사용자가 예약 작업을 다시 등록해야 시작 / 통과 전략 0개** (2026-11-24)
- 배경: 사용자 설계안(설계 v2.3, 2026-11-23)을 코드·데이터와 대조했다. 전제 3개가 사실과 달랐다.
  - 펀딩 손익은 이미 구현돼 있었다. c1 때 펀딩 데이터가 없어 0이었다(S2 1,068건 중 979건).
  - 결합 확인도 이미 구현돼 있었다. c1의 100배치가 그 전에 돌았다.
  - 예약 작업 3개는 2026-11-23에 등록됐다.
- 사용자 결정(2026-11-23): 캠페인은 새 공간 전까지 정지, 기존 격자는 재실행(소급 진단 생략), lookback 상한 90일, 모델은 결합 + Ridge까지(LightGBM은 다음).
- 단계별 결과
  1. 설계 v2.3 정정본과 ADR-050~055. v2.2 §5.3 제목을 "계열 15개"로 고치고 구현 대응표를 붙였다.
  2. 라벨 v3(`below_bar`, `infeasible`)와 c1 재집계(`docs/measurements/v24-relabel.md`).
     - 103배치, S3 판정 78건. `unstable` 59건은 `unstable` 45 + `below_bar` 14로 나뉜다.
     - S3 78건 = `unstable` 59 + `no_signal` 17 + `cost_dominated` 2(F-021).
     - `sparse` 배치의 S2 점 123개 중 45개(37%)가 lookback 상한 초과다(신호 창만 센 값).
  3. S3 검정력 표. 현재 N 80에서 결합 기준은 연 SR 2.13, 참 SR 2의 통과 확률 0.44. N 300이면 2.51과 0.28, N 600이면 2.70과 0.21(iid 근사).
  4. 공간 v3(`docs/measurements/v24-space-v3.md`). 40개 공간. `trend@1d`와 `volatility@1d`는 실행 불가.
     - w2: 워밍업 3개월, 선택 11개월, 확인 5개월. w1: 3 + 23 + 10개월.
  5. 펀딩 없는 선물 셀은 판정하지 않는다(v3 캠페인). 보고서에 순수익·비용·펀딩 열.
  6. 결합 셀 M0: 구성 신호 7개(기준 창), 동일 가중과 IC 가중. fit 75%에서 추정, 검증 25%에서 비교.
  7. Ridge 셀 M1-R: 구성 신호 7개 + 보조 특징 6개, α 3개(행당 기준), purge와 엠바고.
  8. 결합 판정 단계의 거짓 후보 비율(귀무 시장): 배치 420개(순열 30회 + 부호 뒤집기 30회, 셀 7개), S3 판정 295개, 후보 0개, 오류 0건. S3 판정 기준 Wilson 95% 상한 0.013으로 기준(배치당 0.05 이하)을 충족했다(`docs/measurements/v24-combined-null.md`). 축소 예산이라 실제 비율은 더 높을 수 있고, 검정력(심은 알파 회수율)은 재지 않았다.
  9. 국면 게이트 축: BTC 60일 수익률·30일 변동성의 분위, 게이트 4개, 셀 계열 `<계열>~regime`. 마지막 라운드에서 연다.
  10. c2 첫 틱: 실데이터 첫 틱 완료(`docs/measurements/campaign-c2.md`). 배치 2개(`liquidity@1d|top100|w2`): `no_signal` 1, `below_bar` 1, 후보 0. 결합 판정 실행(자기 S3 0.061, 교차 0.097, 결합 0.085 < 기준 0.115). 펀딩이 손익에 반영됐고 `funding_not_modelled` 0건, 펀딩 커버리지로 닫힌 셀 없음(1d 상위 100, 두 창), 미완료 trial 0. 시작 N 80에서 기준 연 SR 2.19, 참 SR 2의 통과 확률 0.41. 16분 예산에 약 32분 돌았다(패널 생성 8분 + 21분, 시간 예산은 배치 사이에서만 확인). `infeasible` 거부·모델 셀·국면 셀은 아직 실데이터에서 돌지 않았다.
- 계획과 달라진 점
  - 단계 3·4, 6·7을 각각 한 커밋으로 묶었다.
  - v2 공간은 고치지 않고 v3를 별도 이름(`family@tf/v3`)으로 등록했다. c1의 점을 다시 만드는 경로가 그대로 남는다.
  - `strategy/combo.py`, `src/quant_research/model/` 대신 `strategy/templates.py`와 `search/model_cells.py`에 넣었다.
  - 국면의 추세 창을 90일에서 60일로 고쳤다(90일은 워밍업 90일에 들어가지 않는다. 첫 실행 전).
  - Ridge α의 기준을 행당으로 고쳤다(그대로는 실제 행 수에서 세 설정이 한 점이 된다. 첫 실행 전).
  - 귀무 측정 반복 수는 계획의 "200회 이상"이 아니라 60회(배치 420개)다. 반복당 계산 시간 때문이다.
  - 손익 분해는 비용 합계와 펀딩까지다. 수수료·스프레드·충격의 세부 분해는 S2 지표에 없다.
- 남은 한계
  - 누적 N이 늘수록 결합 기준이 오른다. 재실행과 새 셀이 N을 더한다.
  - 결합·Ridge의 구성 신호는 가격·프리미엄·펀딩 7개 계열뿐이다. 새 데이터 계열을 넣은 확장 셀은 없다.
  - 구성 신호 상관행렬 진단은 구현하지 않았다.
  - 국면 게이트는 BTCUSDT가 패널에 있어야 계산된다. 없으면 그 셀은 포지션이 없다.
  - 완화된 S0 복잡도 한도는 `spec.family`로 판정한다(현재 도달 경로는 등록된 모델 공간뿐).
  - 수집기 supervisor 타이밍 테스트는 시스템 부하에 민감하다(이번 범위 밖, 고치지 않음).
  - v2.3에서 넘어온 한계: tier 밖 데이터셋 요청은 대기, `skipped_cap` 알림 없음, 비용 모형 v2는 캠페인에 미연결, Pester는 게이트·CI 밖.
- 사용자 작업: `qr-campaign`을 c2로 다시 등록(`docs/operations.md` §19). 검증기 제출 전 확인, lake 상한, 실거래 결정은 그대로다.

# 데이터 확장 1차 (`docs/plans/2026-12-03-data-expansion-1.md`, task `data-x1`)
## 상태: **구현·테스트 / 실행·카탈로그 등록·D0 재설치는 사용자 대기** (2026-12-03)
- 엔드포인트 확인: `docs/measurements/2026-12-03-data-x1-endpoints.md`. USDT-M 청산 벌크는 없음(D1 제외), COIN-M 청산은 2023-06-25 ~ 2024-10-14뿐, Bybit L2 호가 경로 미확인(D13 제외), `contractType`은 `/futures/data` 통계에서 무시됨(분기물 심볼로 조회).
- Binance 벌크(`bulk/extras.py` `MARKET_KINDS`, `tools/bulk_extras.py`): COIN-M 청산·1m·펀딩, UM/CM 분기물 1h, BVOLIndex·EOHSummary, bookTicker(1분 집계). tier 8개 + 선택 tier `agg_flow_1m@top30`(기본 큐 밖).
- 외부(`bulk/external.py`, `tools/fetch_external.py`, 기본 소스는 그대로): Coinbase 1m, Deribit 체결 → 시간별 흐름, 펀딩·지수·실현 변동성, Bybit 체결 → 1분 흐름, DefiLlama, 거래소 공지. 418·429는 즉시 정지.
- Upbit 분봉 백필: 결정 7 규칙(고정 + 200일 거래대금 상위, 50개), 초당 4회 상한, D0 `upbit-sec` 잠금 중 대기(`backfill/upbit_markets.py`).
- D0: job `bithumb-wallet`(Bithumb은 전용 쿨다운만, 전역 정지·원장 없음), `binance-contract-ls`; 부재 규칙을 12시간 간격으로 보완. 작업 등록 스크립트에 작업 2개(실행 안 함).
- 카탈로그: `EXPANSION_1_DATASETS` + `bootstrap_expansion_1`(호출처 없음), ADR-063 초안.
- 사용자 작업: D0 재설치(`docs/d0.md`, 관리자 PowerShell), ADR-063 확정과 등록 실행, 다운로드 실행(순서는 계획 기준 문서 §2).

# 데이터 확장 2차 (`docs/plans/2026-12-03-data-expansion-2.md`, task `data-x2`)
## 상태: **구현·테스트 / 실행·카탈로그 등록·D0 재설치는 사용자 대기** (2026-12-04)
- 엔드포인트 확인과 D12 목록: `docs/measurements/2026-12-03-data-x2-endpoints.md`.
  - Coinalyze: 분당 40회, 종목 하나가 호출 하나다. 일간 이력은 2022-10부터다. 18종목으로 한도의 절반에 맞는다.
  - Upbit 지갑 호출: 401 `no_authorization_ip`(허용 IP 밖). 응답 형식은 미확인.
  - 분기물 롱숏 3종은 응답한다.
- 키: `d0/keys.py`(표준 라이브러리만). env 파서, `Secret`, `redact`, Upbit JWT(Node crypto로 따로 만든 테스트 벡터로 검증). 키가 없으면 그 job만 건너뛰고 종료 코드는 0이다.
- 외부: `tools/fetch_external.py --sources coinalyze`(일간 청산, 거래소별 + 합산, 3초에 1회).
- D0:
  - venue: Coinalyze·Deribit을 격리 venue로 둔다. Upbit 키 호출의 401·403·429는 `upbit-wallet`만 쿨다운한다. 키 호출은 재시도하지 않는다(nonce).
  - job: `upbit-wallet`, `deribit-rv`, `coinalyze-1m`·`coinalyze-5m`(커서는 series·종목마다 따로, 기록 뒤 저장).
  - 묶음 `ext`: `qr-d0-ext`가 `qr-d0-bithumb-wallet`을 대신하고, 작업 수는 6개 그대로다.
- data-x1 결함 2건(테스트로 먼저 재현):
  - Bybit 빠진 날: 폴더 목록 기반 일 단위 계획, 달 완료 키 `<월>/days`.
  - Upbit 백필 대기 상한: 1800초, 종료 코드 6.
- 카탈로그: 데이터셋 4개를 `EXPANSION_1_DATASETS`에 추가. ADR-063 덧붙임 1(제안).
- 리뷰: code-reviewer 단계마다. CONFIRMED medium은 모두 테스트로 재현해 고쳤다.
  - 빈 Bybit 목록이 달을 완료로 기록함
  - 옛 달 기록
  - redaction 빈틈 2건
  - 오류 본문을 자른 뒤 지움
  - 키 호출 재시도의 nonce 재사용
  - Coinalyze 5m 굶주림
  - ext·단독 실행의 잠금 분리
- 사용자 작업: D0 재설치(data-x1 + data-x2 한 번에, `docs/d0.md`), ADR-063 확정과 등록 실행, 다운로드 실행.
- (2026-12-04 조회) D0 재설치 완료: `_build_sha.txt` = `5308295`, 예약 작업 6개 마지막 결과 0.

# 연구 계획 v3.1 확정 (`docs/plans/2026-12-04-v31-confirm.md`, task `v31`)
## 상태: **확정** (사용자 승인 2026-12-04 05:56Z)
- v3.1: `docs/plans/2026-12-04-autonomous-quant-research-v3.1.md`(status `done` = 확정된 설계). v3.0 초안(`working/2026-12-01-v31-plan-draft.md`)에 8a 판정, 병목 재정의·V0′ 개선 5가지, 결정 10건, 통합 ①, data-x1·x2, 청산 재료 정정, 조합 경로(보고서 §19), 측정 원칙과 M1~M7을 넣었다.
- 서브에이전트 검토 1회: 지적 14건, CONFIRMED 12건 반영(높음 1: 불변-3과 1단 완화의 충돌), PLAUSIBLE 2건은 사용자 결정(정할-5·6)으로 반영.
- 사용자 결정(2026-12-04): 정할-1~6 모두 권장안(8b 해당 없음, 규칙 선택 기준은 ⑤, 부스팅 패키지는 M1 설계 때, M1 동안 `qr-d0-upbit-sec` 멈춤, 모델 하나 = 1 trial, D1 기한 2026-12-31).
- v2.5 계획 종료(`docs/plans/2026-11-24-v25-power-first.md` 끝의 종료 기록): 1단계 실패 기록(ADR-제안-G), 2단계는 다운로드 재개 때, 4단계는 T1에 흡수, 8b 해당 없음(F2로), 9·10단계는 v3.1과 함께 마무리.
- ADR-064(결정 10건과 v3.1, 채택), ADR-제안-G(제안).
- 함께 처리: `.gitignore`에 `*.env`·`secrets/`, `log.py` `show_locals` 기본 False(테스트 먼저), `CLAUDE.md` Gotchas 정리(옛 수집기·일회성 줄은 `docs/operations.md` 22절로).
- 다음: ④ D2 공동 달력 등록(기한 2026-12-31), ⑤ T1·D4 설계.

# D2 공동 달력 등록 (`docs/plans/2026-12-04-d2-calendar.md`, task `d2cal`)
## 상태: **등록 완료(2026-12-04 08:42Z, 1회) / D1 S4U 실행은 사용자** (2026-12-04)
- 등록: `seal_policy`·`seal_window` 42·52 → 71·742, 기존 행 해시 동일, 질의 0건(전후), 백업 sha256 `781fcf62…0bdd` (`docs/measurements/2026-12-04-d2-calendar-registration.md`).
- ADR-065(공동 달력, ADR-제안-A 채택), ADR-066(T0 블록 전용 공간, A3 채택, 구현은 이후), ADR-제안-G 채택. A2(블록 합산)는 제안 그대로.
- 코드: `catalog/calendar.py`(블록 계산, `plan_registration(catalog, datasets)`, 백업·해시·질의 확인), `tools/register_joint_calendar.py`(dry-run 기본). 벌크 epoch 3 + T0 epoch 2, 29행·690행, 600 holdout일 도달 2029-06-25.
- 테스트: 블록 표·경계, 기존 행 해시 불변, 재실행 무변화, 질의가 있으면 거부, holdout·엠바고 읽기 거부(hypothesis 속성 테스트).
- 다음 단계:
  - **T1 입력:** 검증기는 holdout을 코드 상수(`validator/process.py` `EPOCH2_WINDOWS`, `EPOCH = 2`)로 가지므로 이번 등록은 블록 예약이다. 검증기가 J 블록을 쓰려면 T1 구현에서 코드 변경이 필요하다(블록 합산은 M3 합성 보정 뒤, ADR-제안-A2).
  - **ADR-063 확정 때:** 같은 calendar 함수로 확장 데이터셋을 epoch 2 다음 epoch 3(공동 달력)까지 함께 등록한다.
  - T0 블록 전용 공간(ADR-066) 구현과 사전 등록.

# ⑤ T1·D4 설계 (`docs/plans/2026-12-04-t1d4-design.md`, task `t1d4`)
## 상태: **설계 확정** (사용자 승인 2026-12-04T09:33Z, 정할 것 T1 1~12·D4 1~9 모두 권장안)
- 설계: `docs/plans/2026-12-04-t1-design.md`, `docs/plans/2026-12-04-d4-design.md`. 실데이터 평가 없음, 계산은 `working/calc/t1_stage2_power.py`(해석 계산)뿐.
- T1 요점:
  - 1단: M1은 R0·R1·R2만 비교한다. FDR 규칙(R3·R4)은 계산상 R0보다 엄격(LORD++ z ≈ 4.3~4.5)이라 제외.
  - 귀무 888배치, 후보 ≤ 3건·최종 ≤ 1건. 선택은 small-fish §5 + 실효 회수율.
  - **R0 후보는 2단 없이 바로 질의**하고, 2단은 완화 규칙 후보에만 적용한다(ADR-064).
  - 2단: 2a 모의 1주(구현 확인) + 2b 그림자 60일(α₂ 0.30, 2회 검토, 연구 블록 날만, 1비트). 가장 빨라야 2027-06-06에 끝난다.
  - 벌크 재료 forward: D0 실시간 판 job + 지연 replay 비상 경로. klines 등 REST weight는 미확인이고, 구현 단계에서 문서로 확인해 D0 budget에 등록한다.
  - 3단: 검증기 판정 규칙 불변, J 블록은 A2 전까지 `insufficient`.
  - M1은 M1a → M1b → M1c → M2 → M3를 각각 따로 돌린다(약 4,000배치 + M2).
  - 방향 전환: 정보원(공간 버전) 3개를 연속으로 닫으면 시장·주기·자금 규모를 사람이 재검토한다(자동 진행 정지).
- D4 요점: 비용 보정은 연구 창 데이터로만 한다(T0 1초 호가 + 봉 추정기, impact는 book_depth 연구 창 몫).
  - **bookTicker 벌크는 전부 H_hist 안이라 연구에서 쓰지 않는다.**
  - maker 체결은 앞 큐 전부(보수적). L1.5는 최소 보유 5분, 워밍업 3일, +1·+2분 지연 스트레스.
  - 1m·maker 전략은 검증기 확장(사용자 승인) 전에는 제출하지 않는다.
- **다운로드 순서 변경:** D6(bookTicker 벌크)은 우선순위를 맨 뒤로 내린다(D4 정할-8: 연구에서 쓰지 않음). 이번 결정으로 기준 문서 `working/2026-12-03-data-expansion-plan.md:51`의 실행 순서(… D11 → D6 → D8 → … → D13 파일럿)를 바꿔 D6을 D13 파일럿 뒤로 옮긴다(기준 문서 자체는 고치지 않았다; D6은 아직 받지 않았고 실제 큐에도 없다).
- v2.5 이월 [필수]: N06·P15·P11·R06은 T1에서 처리, P16·P17은 해당 없음(수집기 테스트, T1 §I).
- 다음: F1·T1 구현(T1 §G) → M1-0 → M1a. D4는 M1 직후(D4 §I).

# F1·T1 구현 1차: M1 하네스까지 (`docs/plans/2026-12-04-t1impl.md`, task `t1impl`)
## 상태: **구현·CI 통과 / M1-0 직전 정지점(측정은 사용자 정지 절차 뒤)** (2026-12-04)
- 1단 규칙 스위치 R0·R1·R2(`stage1_rule`), 이월 N06·P15·R06·P11, 잔차 SR(ADR-057, 마이그레이션 0004), 측정 하네스 M1(m1a·m1b·m1c, `--m1`)·M2(`--m2`, 결함 3종, 정밀 세트 344배치), 길이 무관 시장(`prefix_stable`).
- ADR-057 보강, ADR-067(하네스), ADR-068(1단 규칙과 채택 조건). 등록 숫자의 설정 해시 `d815194d…b56e`(`tools/m1_settings.py`, 테스트로 코드와 대조).
- 커밋: `9558f80`(문서 정정), `9d7f82b`(1단 규칙·이월), `dd56157`(잔차 SR), `9b00f2c`·`2b904b2`(시장 모드·M1 함수, CI 환경 차이 수정), `11a4579`(M1 도구), `00e459c`(결함·M2), 이 ADR 커밋.
- 리뷰: 단계마다 code-reviewer. fix first 판정 6회, 모두 실패 테스트로 재현해 고친 뒤 ship.
- 남은 한계: 실제 M2 조건에서 결함 사례가 후보까지 가는지는 M1-0·M2에서 확인한다. 2단·D0 실시간 판 job·검증기 J 블록·T5/T6 결합기는 다음 작업(`t1impl2`, M1a 뒤).
- 다음: 사용자 정지 절차 → research.db 백업 → M1-0(`--m1 m1a --trial`) → M1a.

# M1a · M1b 판정 기록과 ADR-069 (`docs/measurements/2026-12-05-m1-ab-verdict.md`, task `adr069`)
## 상태: **판정 기록 완료 / M1c 대기** (2026-12-05)
- M1a(1,662배치): ADR-068 결정 2로 R1·R2 미채택, **R0 유지**(귀무 888 후보 R0 4·R1 5·R2 7, 최종 0). 검정력(R0 회수): z 2 0/258, z 3 5/258, z 4 35/258.
- M1b(1,146배치): ADR-068 결정 3 **미채택**. 귀무 R0 후보 3·최종 0(충족). z 3 회수(검증기 통과) 5 → 9/258, +0.0155, McNemar 정확 단측 p 0.0625(불충족). 오라클 대비 읽기(−0.095)도 불충족. 후보는 18 → 45였으나 등록 정의상 판정에 쓰지 않는다. result-verifier 독립 재계산 일치.
- 사전 예측(진단 §4) 대 실제: 후보 47 / 45, 통과 13 / 9, 이득 +0.03 / +0.016, 귀무 3 / 3. slow_reversion 통과를 과대 예측(5.3 / 1).
- H6(빠진 봉 → 변동성 0 종목) 기각, H5 유력: 기준 패널 0·NaN 수익 0.76%, 24일 이상 0 구간 종목 0, 변동성 0 근처 종목 0.
- ADR-069 채택: 모든 M 보고에 귀무 계열 × 비중 표, 원인 규명 전 1단 완화 재측정 금지, 규명 측정은 t1impl2 직후(판정 규칙은 측정 전 등록), 귀무 v2는 이중 보고·엄격 판정.
- 다음: M1c(`--m1 m1c`, 확인 ×1, 잔차 선택; 시험 20배치로 시간 재기) → M2 → M3. 그 뒤 t1impl2 구현(ADR-069 결정 1·3·5 포함).

# M1 하네스 보강 2 (`docs/plans/2026-12-05-harness2.md`, task `harness2`, ADR-067 보강 2)
## 상태: **구현 완료 / M1c 재실행 대기** (2026-12-05)
- 계기: 전면 검토(`working/2026-12-05-full-review.md`)의 H1·M1·L6. 사용자가 원래 SR 열 없이 돌던 M1c를 176/1,146행에서 멈췄다(부분 파일 `funnel-power-m1c.noraw-partial.jsonl`, 판정에 쓰지 않음).
- 변경: M1 행에 원래 SR 열(`*_raw`, `cause_raw`), M1 보고서에 귀무 계열·비중 표(ADR-069 결정 1), `--m1 … --report-only`, 행과 새 setup에 `code_sha`·`settings_digest`, 설정 해시가 다른 행에는 이어 쓰지 않음. 설정 해시 `d815194d…b56e` 불변.
- 확인: m1a·m1b 상태 파일로 `--report-only` 실행(배치 0, 기존 setup·보고서 불변). 판정 기록 §4 정정("S2 양수만 S3" 아님)과 §5a(H2 영향 범위) 추가.
- 다음: M1c 재실행(새 상태 파일) → M2 → D4-1. 새 ADR 묶음에 "하네스 원본 v2 — M4·귀무 원인 규명 측정 전 필수" 포함.
- 완료(2026-12-05): 커밋 `b5fad0e`, CI run 47480476803 success, fsck 이상 없음. M1c 명령 검증(배치 0): 등록 m1c 1,146배치 인식, 파일 쓰기 없음. 보강 전 부분 파일에는 이어 쓰기 거부(176행, 설정 해시 없음).

# M1c · M2 판정 기록 (`docs/measurements/2026-12-05-m1c-m2-verdict.md`, task `m2verdict`)
## 상태: **판정 기록 완료 / lag 스트레스 ADR 사용자 결정 대기** (2026-12-05)
- M1c(잔차 선택): **채택**(ADR-068 결정 3). 귀무 후보 2 · 최종 0, z 3 회수 5 → 5/258, 짝 하한 −0.009.
  - 단서: 기준 회수율이 0.019라 회수가 0이어도 통과한다. 해를 감지할 검정력이 없다.
- M2(cs-1-precise, 344배치)
  - short_holdout 6/6, overfit 3/3 탐지.
  - **lookahead 2/3 탐지**(rep 0이 검증기 통과) → `detect_regression` regression → ADR-067 결정 6에 따라 **보정 기준선으로 무효**.
- 원인(trial 재실행 2회, `working/calc/m2verdict_lookahead.py`)
  - 누출은 심어졌다: holdout SR 0.06 → 0.24. 누출을 끄면 후보 3 → 0이다.
  - 1일 봉에서 lag+1이 누출을 지운다. 그 뒤의 스트레스 판정은 부호(> 0)만 본다. 그래서 누출 없는 잔차가 양수(+0.06)인 전략은 통과한다.
  - 검증기(ADR-042) 구조의 빈틈이다. 규칙은 바꾸지 않았다(제안: working ADR 초안 ADR-076).
- result-verifier 독립 재계산 전 항목 일치.
- M2 보고서 null: 도구에 M2 렌더러가 없다. 표는 판정 기록에 직접 썼다.
- 다음: lag 스트레스 강화 ADR(사용자 결정) → ADR 묶음 등록 → t1impl2(행에 스트레스 SR, M2 렌더러, 보정 환류) → 첫 holdout 질의 전 M2 재실행.
- 2026-12-05 갱신: 사용자가 ADR-076을 첫 holdout 질의 전 필수로 채택했다. 등록은 아래 `adrreg`.

# ADR 묶음 등록 (task `adrreg`, ADR-070~078, `docs/decisions.md`)
## 상태: **등록 완료(문서) / 구현 전** (2026-12-05)
- 출처: working 초안 1~8(`working/2026-12-05-adr-bundle-draft.md`)과 D4-1 설계(`working/2026-12-05-d4-1-design.md`). 사용자 결정 2026-12-05: 핵심 4개, 정할 것 1-1~8-3 모두 권장안, c3 선택 기준 = 잔차, α 유지 + 첫 질의 전 재검토.
- 등록:
  - ADR-070 공간 스위치(S1 노출 0.05, M4b 채택 조건 4개)
  - ADR-071 하네스 원본 v2 `neutral`(하루 공통 부호, ±0.99, 두 귀무 엄격한 쪽)
  - ADR-072 c3 N 상한 1000, 소진·검정력 있는 없음, 같은 시장 반복 43 × 5
  - ADR-073 T5 사전 점검(재료 ≤ 8, 조합 ≤ 3, R0 관문)
  - ADR-074 귀무 원인 규명 재설계(탐침 4변형 × 444, TOST ±0.2; ADR-069 결정 3 대체)
  - ADR-075 검정력 의무, 첫 질의 전 α 재검토(대기 14일)
  - ADR-076 lag 스트레스 강화(안 A·B, 선택 규칙 (1)~(4), 첫 질의 전 필수)
  - ADR-077 D4-1 비용 보정(검증기 비용 = max(보정, 사전))
  - ADR-078 M1c 채택 기록 + c3 선택 기준 = 잔차
- 측정 전 고정 숫자 표와 실행 순서는 `decisions.md`의 묶음 끝 메모에 있다. 숫자의 설정 해시 고정은 t1impl2 몫이다.
- 바꾸지 않은 것: ADR-042·049·057·064~069의 판정·숫자. 코드·테스트·catalog·예약 작업·측정 변경 없음.

# ADR-063 등록 (`docs/plans/2026-12-05-adr063-registration.md`, task `adr063reg`)
## 상태: **등록 완료** (2026-12-05)
- 1회 도구 `tools/register_expansion_1.py`(커밋 `9b95ae7`, CI 47520316576 success)
  - dry-run은 운영 카탈로그를 읽기 전용으로 열고, 임시 사본에서 등록을 실제로 실행한다.
  - `--apply`는 `--downloads-stopped`가 있어야 하고, holdout 질의가 있으면 거부하며, 백업한 뒤 검사 5개를 돈다.
  - 리뷰 지적 1건(중간에 끊긴 등록의 기대 행 수)을 고치고 재리뷰를 통과했다.
- 운영 등록(2026-12-05 12:39Z, 사용자 승인, 다운로드 정지)
  - 22개 데이터셋, epoch 1 → 2 → 3(공동 달력).
  - 추가 행: dataset 22, lag 22, seal_policy 66, seal_window 660.
  - 검사 5개 참, 재실행 추가 0, H_hist 읽기 거부 확인.
  - 백업: `qr-data/backup/catalog-pre-adr063-20261205T123939Z.db`.
- ADR-063 상태: 채택 + 등록 보강. 기록: `docs/measurements/2026-12-05-adr063-registration.md`.
- 다음: 다운로드 재개(사용자) → D4-1 구현(ADR-077).
- 다음(실행 순서): ADR-063 등록 → D4-1 구현 → t1impl2(스트레스 SR·p·c·SR_in 기록 포함) → 선택 규칙 설정 해시 등록 → 원본 v2로 M2 재실행·M4 → 안 선택 → 검증기 적용 → M2 재확인(결함 탐지 100%) → T5 사전 점검 → c3 → 첫 holdout 질의.

# D4-1 비용 보정 (`docs/plans/2026-12-05-d4-1-costs.md`, task `d41impl`, ADR-077)
## 상태: **구현·첫 보정 완료 / 검증기 연결 대기** (2026-12-05)
- 구현 커밋 `d45f5e3`·`c1811dd`·`73c9e3b`(CI 47530494263 success). 보정이 없으면 실험 키와 결과가 그대로다.
- 2026-11 UM 1m klines를 사용자가 받은 뒤 운영 실행: 보정표 `cost-cal-v1:ecb38effb8f1`(`qr-data/run/cost-calibration/`). 기록 `docs/measurements/2026-12-05-cost-calibration.md`, ADR-077 보강 1.
- 판정: Corwin-Schultz 채택(ρ 0.567, 구간 하한 0.380), Abdi-Ranaldo 탈락, impact 직접 맞춤(커버리지 0.967, k 중앙값 2.80).
- 다음: `tools/run_validator.py`가 보정표를 읽도록 연결(첫 holdout 질의 전 필수) → t1impl2. 사용자: 예약 작업 `qr-bulk-download`·`qr-data-queue` 다시 켜기.

# 검증기 보정표 연결 (`docs/plans/2026-12-06-valcal.md`, task `valcal`, ADR-077 결정 6)
## 상태: **완료** (2026-12-06)
- `validator/process.py` `VALIDATOR_CALIBRATION`(`cost-cal-v1:ecb38effb8f1`)과 `load_validator_calibration`. `tools/run_validator.py`는 표를 잠금·DB보다 먼저 읽고, 못 읽으면 거부(exit 3), `--check-calibration` 추가.
- 리뷰 지적 1건(손상 파일 일부가 거부가 아니라 크래시)을 고치고 재리뷰 통과.
- 운영 확인(읽기만): `--check-calibration` → 종목 102·칸 1,435·impact k 74. validator.db 제출 0·판정 0, validator-trials.db trial 0.
- ADR-077 보강 2, `docs/operations.md` §15.
- 다음(실행 순서): t1impl2 → 선택 규칙 설정 해시 등록 → M4-0 → … → c3 → 첫 holdout 질의.

# 하네스 v2·c3 닫기 규칙 (`docs/plans/2026-12-06-t1impl2.md`, task `t1impl2`, ADR-070·071·072·074·075·076 결정 2·077 결정 8)
## 상태: **부분 완료** (2026-12-06) — 5단계의 도구 모드 셋이 남았다
- 끝난 것: 원본 v2 귀무 3모드와 강도 0(`320c2e8`), 스트레스 p 기록(`320c2e8`), S1 노출 대리값·스위치(`a16ffe7`), N 상한·영역 예산·장부 `exhausted`·검정력 도구(`cd7469a`), 하네스 v2 도구 옵션과 행 필드(`6cdd2fd`), M2 보고와 `settings_v2()` 틀. 구현 메모는 `docs/decisions.md` 끝.
- 남은 것: 도구의 `--probe low_vol`·같은 시장 반복·`--base-window` 모드(순수 함수만 있음), M2 `detect_regression` 환류, 예산 소진 때 장부 기록 연결, c3 도구 옵션.
- 리뷰에서 고친 결함: S1 대리값이 S2가 거래하지 않는 종목까지 셈, 예산 찬 영역 뒤의 대기 셀이 큐에 남음, 두 귀무 중 한쪽 행만 고름, 탐침 규칙 순서, 변동 없는 표의 반복 상관.
- 도구 시험(`--trial`, 판정 아님): 강도 0 모드 80초(slow −0.062, cross +0.050, 둘 다 유효 범위), neutral 3배치 배치당 10.7초.
- 다음: 등록 보강(ρ_rep 상한 방법, 탐침 판정 겹침, v2 비용의 S1, 탐침 점·대표 셀·cost·Tolerance) → 남은 도구 모드 → 설정 해시 등록 → M4-0.

## 덧붙임 (2026-12-06): 등록 보강 결정 반영과 설정 해시 v2 등록 — **M4-0 실행 대기**
- 사용자 결정 6개와 후속 2개(허용치는 나중에 따로 등록, 씨앗 M4 62·M2 63)를 반영했다. `docs/decisions.md` "ADR-070~077 등록 보강".
- 설정 해시 v2 `abb55d3b…0543` 등록(테스트 고정). v1 해시는 그대로.
- ρ_rep 상한(정확 F 구간)은 모의에서 포함률 0.95를 못 채워 `absent_with_power` 판정에 쓰지 않는다(`docs/measurements/2026-12-06-rho-rep-coverage.md`).
- 도구 모드 `--probe`·`--repeat`·`--base-window`, M2 환류, `tools/run_campaign.py` 옵션과 예산 소진 장부 기록을 구현했다(`8d0e0c9`, `8c11066`).
- Review-Skipped 커밋 4개 재리뷰: 깨지는 결함 없음, 누락 1건(소진 항목의 장부 diff·주간 보고 표시) 반영.
- 남은 것: M4b 짝 비교 보고, 장부 항목의 데이터 버전, `run_campaign.py`의 공간 v5 선택, M2 허용치 등록.
- 다음: 사용자가 M4-0 실행(`docs/operations.md` §24). 통과하면 M2 재실행·M4b·M4c.

## 덧붙임 2 (2026-12-06): 탐침 씨앗 교체, M4b 판정, 설정 해시 v2 교체 — **M4-0 실행 대기**
- 탐침 씨앗 61 → 64(61의 앞 3반복을 등록 전에 열람, 결과 방향과 무관한 교체). 등록 씨앗으로는 시험 실행을 하지 않는다.
- 설정 해시 v2 `5a44b345…db67`(테스트 고정). 이전 `abb55d3b…0543`은 대체됨. v1 해시는 그대로.
- M4b 채택 판정 `m4b_judgment`·보고 `render_m4b`·도구 `--m4b-report`: 규칙 셀만 258짝(z 4 × 반복 129, `--m4b-pairs`로 43~128 추가), 모델 셀 따로 보고, 키 집합이 덜 찼으면 대기, 등록 실행이 아닌 행·중복·설계 밖 배치는 거부. (a)는 "sparse이거나 S2에서 끝난 점이 0개"로 재정의(라벨 이동 방지), (d)는 끔 실행 판정 배치의 점만. 258짝에서도 진짜 차이 0의 (c) 통과 확률은 0.33~0.76이라 기각은 유해를 뜻하지 않는다.
- M2 재실행은 자기 setup(씨앗 63)의 강도 0 검사를 거친다. 대표 셀 해석(반복 = 계열 셀 탐색, 격자 중앙 = 탐침만) 승인 기록.
- c3 전 할 일(미구현): 장부 항목의 데이터 버전, `run_campaign.py --space-version 5`, 등록 v2 실행의 M1 보고(씨앗 59 검사), M2 허용치 등록.
- M4-0 명령은 그대로다(씨앗 62, 탐침 씨앗과 무관).
- 재리뷰에서 남긴 것(미구현, low): 끔·켬이 같은 setup인지는 행의 씨앗으로만 본다(setup 식별자를 행에 싣는 안), `--m4b-pairs` 실행 분기와 도구가 쓰는 실제 행을 지나는 테스트가 없다, 등록 v2 파일의 M1 보고는 연장 행(반복 43~128)도 설계 밖으로 센다.

## m4zero-diag (2026-12-06): M4-0 불합격 진단과 씨앗 65 재실행 준비 — **M4-0(씨앗 65) 실행 대기**
- 계획 `docs/plans/2026-12-06-m4zero-seed65.md`, 근거 `docs/measurements/2026-12-06-m4zero-diagnosis.md`, 결정 `docs/decisions.md` 보강 3.
- 등록 M4-0(씨앗 62) 불합격: slow_reversion −0.188 / 0.070(2 se 밖), cross +0.011 / 0.072. v2 측정은 시작하지 않았다.
- 진단 결론은 우연이다. neutral의 강도 0 평균은 slow_reversion +0.010 ± 0.004, cross −0.007 ± 0.018. "2 se" 조건의 우연 불합격은 알파당 약 4%, M4-0 한 번에 약 8~9%.
- M4 씨앗 62 → 65, 재실행 1회 한정(다시 불합격이면 원본 재검토, 씨앗 추가 교체 없음). 유효 조건 숫자는 그대로. 설정 해시 v2 `6bc34831…f971`(이전 `5a44b345…db67` 대체). 씨앗 62의 setup은 불합격 기록으로 보존.
- 리뷰 low 3건 반영: `--m4b-report`가 깨진 줄·객체가 아닌 줄·배치 키 없는 행을 파일과 줄 번호로 거부, 검정력 표의 base 0 음의 차이 칸 단언.
- **다음 하네스 버전 과제(기록만):** 유효 조건을 등가 검정(90% 구간이 ±0.2 안)과 더 많은 draws로 바꾸는 안.
- 다음: 사용자가 M4-0(씨앗 65) 실행(`docs/operations.md` §24). 통과하면 M2 재실행·M4b·M4c.

## m4zero-v21 (2026-12-06): 하네스 v2.1 유효 조건, 보정 점검, 씨앗 66 — **M4-0(씨앗 66) 실행 대기**
- 계획 `docs/plans/2026-12-06-m4zero-v21.md`, 근거 `docs/measurements/2026-12-06-m4zero-review.md`, 결정 `docs/decisions.md` 보강 4.
- M4-0 재실행(씨앗 65)도 불합격했다: slow_reversion +0.200 / 0.074, cross −0.092 / 0.071. 씨앗 62(−0.188)와 부호가 반대다.
- 재검토 결론: 원본은 정상이고 검사가 시끄럽다. 강도 0 평균 slow_reversion +0.012 ± 0.002(40만 회), cross +0.001 ± 0.002(24만 회). 옛 조건의 우연 불합격은 M4-0 한 번에 9.6%. 두 번 연속의 확률은 낮다(여덟 값 카이제곱 p ≈ 0.014)는 점을 ADR에 남겼다.
- **결과를 본 뒤의 규칙 변경**(보강 4): 유효 조건 = 4,000회 평균의 99% 구간이 ±0.2 안. 한도 0.2 불변, 편향 0.2 검출 0.84 / 0.80 → 1.000 / 0.996, 편향 0 불합격 9.6% → 0.0%, 편향 0.1은 통과(수용). M2 재실행의 자기 검사도 같은 조건.
- M4 씨앗 66, 1회 한정. 불합격이면 원본을 고친다(씨앗·조건 변경 없음). 씨앗 62·65의 setup은 불합격 기록으로 보존.
- 보정 잡음 대응: v2 실행의 보정 draws 8 → 32(실측 z의 sd 0.35~0.48 → 0.09~0.19), 보정된 강도의 실측 z를 500회로 재서 setup의 `calibration_check`에 기록(관문 아님), `--m4b-report --setup`이 목표 z와 실측 z 표를 붙인다.
- 설정 해시 v2 `e4cade98…0241`(이전 `6bc34831…f971` 대체). v1 해시는 그대로.
- 시험 실행(씨앗 9, 판정 아님): 8분 33초. 강도 0은 slow_reversion +0.003 ± 0.016, cross +0.004 ± 0.016으로 유효, 보정 점검의 차이는 −0.20 ~ +0.25였다.
- 다음: 사용자가 M4-0(씨앗 66) 실행(`docs/operations.md` §24). 통과하면 M2 재실행·M4b·M4c.

## m2v2verdict (2026-12-07): M2 재실행 판정 기록, ADR-076 안 B, M4b 끔 1차 집계 — **사용자 결정 대기(M2 유효성 규칙, 검증기 적용 계획)**
- 브랜치 `m2v2verdict`(작업트리 `C:\dev\auto\code-wt`, 기준 f61e996). M4b 켬 측정이 도는 동안 `C:\dev\auto\code`는 건드리지 않았다. main 반영은 측정이 끝난 뒤 사용자 지시로 fast-forward 한다.
- 판정 기록 `docs/measurements/2026-12-07-m2v2-verdict.md`, 결정 `docs/decisions.md` ADR-076 보강 1. 코드 변경 없음(문서만).
- M4-0(씨앗 66)과 M2 setup(씨앗 63)의 강도 0 검사는 유효. 보정 점검에서 |gap| > 0.3은 M2 setup의 cross:3 −0.46, cross:2 +0.39.
- M2 재실행(344행, 실패 0): 결함 lookahead 4/4, short_holdout 3/3, overfit은 8배치 모두 검증기 전 탈락(검증기에 이른 배치 0). 심은 알파 통과 22/240(slow_reversion 3, cross 19), 귀무 후보 0/80.
- **M2 유효성은 판정 보류.** ADR-067 결정 6의 무효 조건(결함을 못 잡음)은 성립하지 않지만 `detect_regression`은 overfit을 `undetermined`로 낸다. 결함이 검증기에 이르지 못한 경우의 규칙과 M2 허용치(`Tolerance`)가 미등록이다. 안 가·나·다는 판정 기록 §4.
- ADR-076 선택 규칙의 결과는 **안 B**(스트레스 p ≤ 0.0025). 현 규칙이 이미 누출을 모두 걸러 A·B를 가를 증거는 없고, 근거는 손실이 더 작다는 것(22건 중 2건 대 A 4건). 검증기 적용은 계획 승인 뒤.
- M4b 끔 neutral 1차 집계(판정 아님): 귀무 888 R0·R1 후보 0, R2 6. z 4 통과 32/258(ridge × slow_reversion 31/43, 규칙 셀 1/86), z 3 0/258.
- M2(slow_reversion z 4 0/30)와 M4 끔(ridge × slow_reversion 31/43)의 차이는 셀 차이로 설명된다(정밀 세트에 ridge 셀 없음, 같은 셀은 0/30 대 1/43). 같은 셀 안의 남은 차이 둘(mean_reversion sparse, cross z 4 low_vol)은 미확인으로 남겼다. 한 실행의 모든 반복이 같은 60개 탐색 점을 쓴다는 점을 기록했다.
- M4b (c): 끔 규칙 셀 회수율 실측 1/86에서는 켬 회수가 0이 되어도 258짝 통과 확률 0.998. 판정 규칙은 그대로, "(c)는 정보가 적고 채택 근거는 (a)·(b)·(d)에 달린다"를 보고에 적는다.
- 저장소 밖: 최종 방향 보고서 §21.6a에 M2 결과를 덧붙였다.
- 다음: (1) 사용자 결정 — M2 유효성 규칙과 허용치 등록, ADR-076 안 B 적용 계획 승인. (2) M4b 켬·끔 연장이 끝나면 `--m4b-report`. (3) causesim S6 결과로 §8의 미확인 둘을 닫는다.

## adr076impl (2026-12-07): ADR-076 안 B 검증기 적용, M2 재확인 준비 — **사용자 실행 대기(main 반영, epoch 2 재묶기, M2 재확인)**
- 계획 `docs/plans/2026-12-07-adr076impl.md`, 결정 `docs/decisions.md` ADR-076 보강 2, 절차 `docs/operations.md` §24. 브랜치 `m2v2verdict`(작업트리 `C:\dev\auto\code-wt`). main에는 반영하지 않았다.
- **선행 수정:** `capture/run.py` `git_sha`(와 `d0/store.py`의 사본)가 연결된 worktree(`.git`이 `gitdir:` 파일)를 읽는다. 일반 클론의 값은 그대로다(기존 테스트 불변, 실제 저장소에서 `git rev-parse HEAD`와 대조). 이 수정 뒤 worktree에서 게이트가 통과한다.
- **검증기 규칙:** lag 스트레스도 H0를 기각해야 통과(`DecisionRule.lag_stress_h0`, `STRESS_VERSION` 3, 비교 `p < α/k`). 규칙 해시 `9755de81…` → `6f442c6d…`. 비용 스트레스·α·k·c는 그대로.
- **M2 재확인 준비:** 씨앗 67, overfit 2배(`--overfit-x2`, 1회), `m2_validity`(보고서의 "M2 유효 판정" 절), 허용치 `M2_TOLERANCE` 0.10 / 0.05 / 0.10 / 0과 검정력 함수(`regression_power`, `false_rise_power`). 검증기 경로 직접 시험 셋(누출 미통과, 지연에 견디는 알파 통과, overfit spec 미통과).
- **epoch 2 재묶기 도구** `tools/rebind_validator_rule.py`(dry-run 기본, used 0 · 제출 0 · 판정 0일 때만, 변경 전 백업). 운영 DB에는 돌리지 않았다.
- **설정 해시 v2** `fa42d9e1…f657`(이전 `e4cade98…0241`). `--m4b-report`는 M4b 행을 `e4cade98…`로 대조한다(`M4B_SETTINGS_DIGEST`).
- **계획과 달라진 것:** (1) 단계마다 커밋하지 않고 리뷰를 한 번 받은 뒤 나눠 커밋했다(커밋 훅이 리뷰가 본 내용만 받는다). (2) "시험 실행 금지 범위 56~67"은 코드에 그런 검사가 없어 문서 규칙으로만 적었다. (3) 등록 경로의 시험 실행은 하지 않았다(계획대로; 첫 실제 실행은 M2 재확인의 `--strength-zero`). (4) 계획의 변경 범위를 한 줄에 한 경로로 다시 적어 재승인받았다(승인 훅이 여러 경로를 적은 줄을 범위 밖으로 셌다).
- **리뷰(code-reviewer 3회, security-auditor 1회)와 반영:** lag 실패 사유 문구에서 `H0 SR<=0`을 뺌(`brain/failure_types`가 유의성 실패로도 세던 것), d0 `git_sha`가 NUL 경로에서 예외를 내던 것, 실패한 백업 사본이 백업 이름으로 남던 것, `--apply`의 sqlite 오류가 traceback으로 끝나던 것, 빠진 거부 사례 테스트. **반영하지 않은 것:** (a) 재묶기가 DB 안에 흔적을 남기지 않는다(medium; 접근 로그 한 줄은 달력 등록의 "질의 없음" 검사를 깨서 되돌림 — 이력 테이블이나 달력 집계 예외는 사용자 결정), (b) capture `git_sha`가 읽은 값을 검증 없이 돌려준다(low; 일반 클론 동작 불변 조건과 충돌), (c) `validator/null_pipeline.py:685` 주석 "recorded, not judged"가 옛말이 됨(범위 밖 파일), (d) "미접촉" 판단에 접근 로그 행 수가 없다(low, 지금 흐름에서는 제출 수로 덮임).
- **검증:** 게이트는 측정이 도는 동안이라 `-n 2`로 돌렸다(2098 passed, 커버리지 95.31%). CI run 47744081620(커밋 2112136) 성공.
- **닫기 전 사용자 결정(2026-12-07):** (1) 재묶기 흔적은 DB 구조를 바꾸지 않고, 운영 실행 때 출력 JSON·백업 경로·SHA-256을 `docs/measurements/`에 기록해 커밋한다(절차 §24). (2) M4a·M4c는 옛 규칙(`e4cade98…`)으로 잰다. main 반영·재묶기·M2 재확인은 M4 측정이 모두 끝난 뒤 사용자가 지시하고, 재묶기는 main 반영 직후에만 한다. (3) `null_pipeline.py`의 낡은 주석("recorded, not judged")을 고쳤다. 이 작업은 여기서 닫는다.
- **허용치의 한계(보강 2에 표):** n 30에서 0.10 하락은 잡히지 않고(0.18~0.26), 기준 회수율 0.10 이하 사례는 회귀가 될 수 없다. 큰 회귀만 거르는 선별이다.
- 다음(사용자): M4 측정(M4a·M4b·M4c)이 모두 끝난 뒤 사용자 지시로 main 반영 → 그 직후 `tools/rebind_validator_rule.py`(dry-run → `--apply`, 기록은 `docs/measurements/`) → M2 재확인(씨앗 67, `funnel-power-m2-v3.jsonl`).

### 열린 문제: 한 실행의 모든 반복이 같은 탐색 점 60개를 쓴다 (2026-12-07 발견, 고치지 않음)
- **사실.** 규칙 셀의 탐색 씨앗은 `batch_seed(seed, cell, pull)`(`search/campaign_runner.py`)이고 하네스는 반복마다 새 상태(pull 0)로 같은 셀을 돈다(`tools/measure_funnel_power.py`의 `CampaignState.new(..., max_pulls=1)`). 그래서 한 실행(씨앗)의 한 셀은 모든 반복에서 같은 60개 점을 탐색한다. 행으로도 확인했다: S2에 간 서로 다른 점이 mean_reversion에서 M2 재실행 44개(160배치), M4b 끔 50개(308배치), low_vol에서 59개·60개(판정 기록 `2026-12-07-m2v2-verdict.md` §8, result-verifier 확인).
- **회수율 구간에 주는 영향.** 사례·셀의 회수율에 붙인 Wilson 구간은 **시장(반복) 변동만** 담는다. "그 씨앗이 뽑은 60점"이라는 탐색 변동은 실행 안에서 상수라 구간에 들어 있지 않고, 반복을 늘려도 줄지 않는다. 구간은 "이 60점으로 탐색했을 때의 회수율"의 구간이지 "이 셀의 회수율"의 구간이 아니다. 실제 구간은 더 넓다(얼마나 넓은지는 미측정).
- **셀 간·실행 간 비교에 주는 영향.** 씨앗이 다른 두 실행의 같은 셀(예: M2 재실행 대 M4b 끔의 mean_reversion, low_vol)을 견줄 때 차이에는 실행 단위 탐색 효과가 섞인다. 정확 검정의 p는 이 효과를 무시한 값이다. 같은 실행 안의 끔/켬 짝 비교(M4b)는 두 팔이 같은 60점을 쓰므로 이 효과가 상쇄되지만, 결론은 "그 60점에서의 차이"에 한정된다. M2 기준선 대비 회귀 판정(`detect_regression`)도 기준선과 다음 M2의 씨앗이 같으면 같은 점을, 다르면 다른 점을 쓴다는 점을 읽을 때 적는다.
- **이미 있는 장치.** ADR-072 결정 5의 같은 시장 반복(43시장 × 5씨앗, `--repeat`)이 재는 것이 이 효과(ρ_rep)다. 그 측정 결과가 탐색 변동의 크기를 준다.
- **이번에 하지 않은 것.** 반복마다 탐색 씨앗을 달리하는 변경(등록 설계와 설정 해시를 바꾸는 일), 구간 보정. 다음 하네스 버전의 과제로 남긴다. 그때까지 M2·M4의 셀 회수율은 (셀, 실측 z, 씨앗)과 함께 적는다.

## m4close (2026-12-07): M4b 조기 종료, M4c 결정, main 반영 준비 — **사용자 실행 대기(main 반영, 재묶기, M2 재확인, 탐침)**
- 계획 `docs/plans/2026-12-07-m4close.md`, 결정 `docs/decisions.md` ADR-070·072·074 보강(2026-12-07), 절차 `docs/operations.md` §24. 브랜치 `m2v2verdict`(작업트리 `C:\dev\auto\code-wt`). 코드 변경 없음(문서만).
- **상태 확인(읽기만).** `funnel-power-m4b-on.jsonl`은 548행(지시문의 544가 아니라 반복 하나가 더 끝난 548: 귀무 4계열 × 반복 0~136), 마지막 줄 온전, 깨진 줄 0, 전부 귀무·오류 0, 출처 f61e996 / `e4cade98…`. 측정 프로세스 없음(수집기 supervisor와 언어 서버뿐). 파일은 고치지 않았다.
- **M4b 조기 종료(사용자 결정).** 스위치 S1 노출 미채택, 기본 꺼짐 유지. `m4b_judgment` 판정이 아니라 사용자 중단 결정이다. 사유 셋과 단서((a)의 켬 값은 미확인), 보존 파일의 행 수·SHA-256, 재개 조건(f61e996에서만)은 ADR-070 보강에 있다.
- **M4a.** M4b 끔 실행(1,404행)이 v2 원본의 M1a 회수 측정을 겸한다(사용자 결정). 저장소에 M4a의 내용을 정한 문장은 없었고 반대 근거도 없었다. z 2는 재지 않았다.
- **M4c 판단표와 결정.**

  | | 같은 시장 반복 (`--repeat`, ADR-072 결정 5) | 탐침 (`--probe low_vol`, 씨앗 64, ADR-074) |
  |---|---|---|
  | 재는 것 | z 4 규칙 2셀의 회수(검증기 통과)의 같은 시장 내 상관 ρ_rep | low_vol 격자 중앙 spec의 자기 z, 귀무 4변형 × 444(판정 없음) |
  | c3와의 연결 | ρ_rep 상한은 `absent_with_power`에만 쓰이고 그 판정은 닫혀 있다(`RHO_UPPER_COVERAGE_OK = False`, `tools/run_campaign.py`는 ρ 없이 `exhausted`만 기록). 이 측정 없이 c3 등록 가능 | c3 규칙·N 상한과 무관. H5면 low_vol·`equal_capped` 실데이터 후보에 β·잔차 경고 |
  | 지금 얻을 정보 | 대표 셀 회수 1/43·0/43이라 추정이 안 나오거나 구간이 매우 넓다[추론] | v2 귀무 0/888(켬 0/548)은 neutral 원본까지만 답한다. bootstrap 원본의 치우침 구조는 남는다 |
  | 검증기 규칙 의존 | 의존(회수 = `validated`) | 의존하지 않음(`probe_z`는 판정 경로를 타지 않음) |
  | main 반영 뒤 실행 | 해시 `fa42d9e1…`, 씨앗 66, 새 상태 파일, `--setup M4`는 읽기만(코드 읽기로 확인, 실행은 미확인). 뜻이 "새 규칙의 ρ_rep"로 바뀐다 | 해시만 `fa42d9e1…`로 바뀌고 의미는 같다. 씨앗 64, 새 상태 파일 |
  | **사용자 결정** | **c3 전 보류**(ADR-072 보강). `absent_with_power`를 열 때 새 규칙으로 잰다 | **main 반영 뒤 실행, c3 등록 전에 끝냄**(ADR-074 보강) |

- **열린 항목.** v2 비용에서 bootstrap 귀무는 아직 한 번도 돌지 않았다. 이후 R1·선택 규칙 확인 측정의 사전 등록에 bootstrap 귀무를 포함한다(ADR-071 결정 4, ADR-070 보강에 기록).
- **지난 결정 미반영분.** 없다. 재묶기 기록 절차와 "재묶기는 main 반영 직후에만"(§24), `null_pipeline.py`의 주석은 adr076impl에서 이미 반영됐다(커밋 4b71a6e, 2112136).
- **main 반영 준비.** `C:\dev\auto\code`는 main = origin/main = f61e996이고 미커밋은 `docs/plans/2026-12-07-causesim.md`(추적 안 됨, causesim 세션 소유) 하나다. 이 브랜치에는 그 경로가 없어 fast-forward와 충돌하지 않는다.
- **사용자 실행 순서(`C:/dev/auto/code`에서).**
  1. `git status --short`(causesim 계획 파일만 보여야 한다) → `git merge --ff-only m2v2verdict`
  2. 게이트 `uv run ruff check . && uv run ruff format --check . && uv run pyright && uv run pytest -q --cov -n 4` → `git push` → CI 확인
  3. `uv run python tools/run_validator.py --check-calibration`, 대기 검증 요청 수 확인 → `uv run python tools/rebind_validator_rule.py`(dry-run)
  4. `uv run python tools/rebind_validator_rule.py --apply` → 백업 파일의 SHA-256
  5. `docs/measurements/2026-12-07-validator-rule-rebind.md` 작성·커밋(§24의 다섯 항목)
  6. M2 재확인(씨앗 67): `--strength-zero` 먼저, `valid: true`면 본 실행(§24)
  7. 탐침(씨앗 64, 약 41분): `uv run python tools/measure_funnel_power.py --m1 m1a --probe low_vol --cost cost-cal-v1:ecb38effb8f1 --seed 64 --z 4 --state C:/dev/qr-data/run/funnel-power-m4c-probe.jsonl`

## v31amend1 (2026-12-07): v3.1 개정 1 반영
- `docs/plans/2026-12-04-autonomous-quant-research-v3.1.md` 끝에 "개정 1 (2026-12-07)"을 붙였다(초안 `working/2026-12-07-v31-amendment-1.md`, 계획 `docs/plans/2026-12-07-v31amend1.md`). 기준 숫자는 등록하지 않았고 "등록 필요" 항목은 열린 채로 뒀다. 초안의 숫자를 저장소 근거와 대조해 10곳을 고쳤다(목록은 개정 끝). §24 재묶기 절차에 대기 검증 요청 확인 명령(읽기 전용, `(0, 0)`이어야 진행)을 적었다. 코드 변경 없음, 로컬 게이트는 돌리지 않았다(문서만, 사용자 지시).

## rebindrec (2026-12-07): 검증기 epoch 2 규칙 재묶기 기록
- 사용자가 2026-12-07 05:39Z에 main `679d322`에서 운영 재묶기를 실행했다(대기 요청 0, used 0·제출 0·판정 0, 규칙 해시 `9755de81…` → `6f442c6d…`). 출력 JSON·백업 경로·SHA-256은 `docs/measurements/2026-12-07-validator-rule-rebind.md`. 백업의 SHA-256은 기록 시점에 다시 계산해 일치했다. 코드 변경 없음, 로컬 게이트는 돌리지 않았다(문서만, 사용자 지시). 다음: M2 재확인(씨앗 67) → 탐침(씨앗 64).

## t5impl (2026-12-07): ADR-073 구현(T5 재료 사전 점검 경로와 조합 제출 관문) — **구현 끝, 브랜치 `t5impl`(main 반영은 사용자 지시 대기)** (정정 2026-12-10 c3prep, 감사 §1c-5: main 병합 완료)
- 계획 `docs/plans/2026-12-07-t5impl.md`(작업 트리 `C:/dev/auto/code-t5`). 결정과 위험은 `docs/decisions.md` 끝의 "ADR-073 구현 메모", 실행 절차는 `docs/operations.md` §25.
- 한 것: 결합기 3개(`search/combine.py`), 조합을 하나의 `StrategySpec`으로(계열 `t5`, `components`·`combiner`), 복합 평가(`backtest/composite.py`, `run.py`의 `simulate`), 검증기 holdout 데이터셋의 spec 기준 선택, 이웃 계산(`strategy/space.py`), 사전 점검 본체와 보고(`search/precheck.py`), 도구(`tools/precheck_ingredients.py`), 실패 유형 4개, 장부의 `combination` 범위, 사전 점검 trial의 prior N 합산(`campaign_runner.pooled_n`, `tools/run_campaign.py`), 예시 목록(`docs/examples/`).
- 하지 않은 것: 재료 목록 등록, 사전 점검 실행(실데이터), 검증기 제출. 등록 숫자를 새로 만들지 않았다.
- 계획과 달라진 점: ridge 식(구현 메모에 적음, 다시 올린 계획에서 승인). 승인 hook이 상대 경로 범위를 세션 폴더 기준으로 풀어 5번째 파일에서 멈춰, 범위를 절대 경로로 바꿔 다시 승인받았다.
- 열린 것(사용자 결정·다음 과제): 실제 재료 목록과 예측의 등록(ADR-073 보강), 조합 영역의 닫기 숫자, 조합 제출 명령, 다른 주기 재료의 조합, 실데이터 경로의 첫 확인(등록 뒤 작은 목록으로).
- 커밋(브랜치 `t5impl`, main `679d322` 기준): `7f9124a` 결합기, `b450178` 복합 spec·이웃, `514d49b` 복합 평가·검증기 경로, `ba79a01` 사전 점검·도구·실패 유형·prior N, `2f76a35` 문서.
- 검증: 로컬 게이트 `-n 2`(같은 PC에서 M2 재확인 측정 실행 중, 사용자 지시) 2206 passed in 401.26s, 95.34%. CI run 47773293046(push, `2f76a35`) success: 선언 게이트 `-n 4` 2206 passed in 118.03s, 95.23%. 선언된 `-n 4` 게이트는 로컬에서 돌리지 않았다.
- 리뷰: code-reviewer 3회(전체, 수정 부분, 마지막 수정), security-auditor 1회. 고친 것은 구현 메모의 "리뷰 뒤 고친 것". 고치지 않고 남긴 낮은 등급 1건: `run_registered`가 기록 확인과 이전 N 계산을 `research.lock`을 잡기 전에 한다(다른 연구 프로세스가 그 사이에 끝나면 낡은 상태로 진행). 등록 목록을 처음 넣는 과제에서 잠금을 앞으로 옮긴다. 도구 docstring의 exit 3 목록에 "기록이 이미 있음"이 빠져 있다.
- main이 이 브랜치를 만든 뒤 두 커밋 앞서갔고(`dc65da8`, `c18d0aa`: 재묶기 기록), 2026-12-07에 main을 이 브랜치에 병합했다. `docs/progress.md` 끝의 덧붙임이 충돌해(`dc65da8`의 rebindrec 항목과 이 항목) 두 항목을 시간순으로 모두 남겼다. 앞서 적은 "겹치는 파일은 없다"는 틀렸다.

## adr076c4 (2026-12-07): ADR-076 lag 스트레스를 C4(0.25)로, 감사 권고 정정 보강 — **구현 중, 브랜치 `adr076c4`(t5impl 위, main 반영은 사용자 지시 대기)** (정정 2026-12-10 c3prep, 감사 §1c-5: 구현 끝, main 병합 완료)
- 계획 `docs/plans/2026-12-07-adr076c4.md`(작업 트리 `C:/dev/auto/code-v76`). 결정은 `docs/decisions.md` ADR-076 보강 3과 "ADR-070~078 정정 보강 (2026-12-07)", 기록은 `docs/measurements/2026-12-07-adr076c4-selection.md`, 실행 절차는 `docs/operations.md` §24 끝.
- 한 것: `DecisionRule`의 `lag_stress_h0`를 `lag_stress_alpha` 0.05와 `lag_retention` 0.25로 대체, `STRESS_VERSION` 4, 규칙 해시 `6f442c6d…` → `cd87ba40…`. M2 씨앗 68(이력 63·67), 설정 해시 v2 `fa42d9e1…` → `a1ce2b48…`. M2 보고서에 "ADR-076 lag 규칙별 생존"(OLD·B·C4) 절. 재묶기 도구의 기대 옛 해시를 `6f442c6d…`로. 감사 권고 1·4·5·6·7·9의 정정 표시와 정정 보강, v3.1 개정 1 정정.
- 결과를 본 뒤의 변경이다(사전 고정 절차의 결과는 C3(0.25), 사용자가 더 엄격한 C4(0.25)를 고름). 귀무로는 가를 수 없었고 확인 자료에 ridge 셀이 없다.
- 리뷰(2026-12-07): code-reviewer "fix first"(코드 결함 없음; §24의 `--ff-only t5impl`이 main 기준으로 실패, test-results 테스트 수, 이름표 하드코딩), security-auditor PASS(low 3: `store.rebind_rule` docstring, 보고서 이름표, §24에 재묶기 전 검증기 거부 안내). 모두 고쳤다. 범위 확대(사용자 결정): `validator/store.py` docstring, `lag_option_pass`의 B 비교를 `p < α/k`로(2,000회에서 수치 같음, 테스트).
- 병합 계획(사용자 결정 (가), 2026-12-07): 사용자가 "main에 t5impl 반영 완료"를 알리면 main을 이 브랜치에 병합(progress.md는 양쪽 다 살림) → 게이트 → 커밋 → push. 그 뒤 사용자는 `git merge --ff-only adr076c4` 한 번으로 반영한다.
- 병합(2026-12-07): main `8afdb5f`(t5impl 반영, 재묶기 기록 `dc65da8`·`c18d0aa` 포함)를 이 브랜치에 병합했다. `docs/progress.md` 충돌은 t5impl 항목의 마지막 줄(main 쪽이 고친 문장)을 main 것으로 두고 이 항목을 그 뒤에 남겼다.
- 반영과 재묶기(2026-12-07): 사용자가 main을 `1272166`으로 fast-forward(게이트 2211 passed·95.35%, push; CI run 47821368510 success). 운영 epoch 2 예산을 B(`6f442c6d…`)에서 C4(`cd87ba40…`)로 다시 묶음(12:47Z, 대기 요청 (0, 0), 기록 `docs/measurements/2026-12-07-validator-rule-rebind-2.md`). 탐침은 이미 끝나(not_reproduced) 다시 돌리지 않는다(§24 정정). 남은 것: M2 재확인(씨앗 68).
- M2 재확인 판정(2026-12-08, task `m2v4verdict`, 문서만): 씨앗 68·C4 규칙의 M2가 `valid`(lookahead 8/8, overfit 1/1, short_holdout 5/5, 귀무 후보 0/80, 심은 신호 통과 27/240; lag 규칙별 생존 OLD 28 / B 21 / C4 27). 기록 `docs/measurements/2026-12-08-m2v4-verdict.md`, ADR-076 보강 3 끝 "씨앗 68 확인 결과", ADR-076 상태 = 적용·검증 완료. result-verifier 재계산 결과는 기록 §8. 코드 변경이 없어 로컬 게이트는 돌리지 않았다(사용자 지시; CI로 확인). 다음: T5 사전 점검 → c3.

## t5fix1 (2026-12-08): T5 실데이터 사전 점검 전 필수 수정과 flow 재료 템플릿 — **구현, 브랜치 `t5fix1`(main 반영은 사용자 명령)** (정정 2026-12-10 c3prep, 감사 §1c-5: main 병합 완료)
- 계획 `docs/plans/2026-12-08-t5fix1.md`(작업 트리 `C:/dev/auto/code-t5fix`). 결정은 `docs/decisions.md` "ADR-073 구현 메모 보강 (2026-12-08)"과 "ADR-074 결과 보강 (2026-12-08)"이다.
- 한 것:
  - 판정되지 않은 결합기는 `reference`로 두고, 판정된 조합만 S3로 다시 평가한다.
  - `run_registered`는 기록과 prior N을 잠금 안에서 읽고, 모든 종료에서 잠금을 푼다.
  - 입력 규칙 미달은 `no_data` 실행과 `ingredient_no_data`로 기록하고 계속 간다.
  - flow 계열 `taker_share@1d/v5`를 v5 1d에만 추가했다. 방향은 추종(사용자 결정)이고, 정보원 검사는 열 단위다.
  - 탐침 기록(`docs/measurements/2026-12-07-probe-low-vol.md`, `not_reproduced`)과 커버리지 기록(`docs/measurements/2026-12-08-taker-share-coverage.md`, null 0)을 남겼다.
- 남은 것:
  - 실데이터 경로는 아직 돌지 않았다.
  - 패널 캐시는 main 반영 뒤 전부 다시 만들어진다.
  - 456일과 2026-12-07 정정 표의 454일 차이는 **미확인**이다. (정정 2026-12-10 c3prep, 감사 §1c-11: t5-r1 실행 기록으로 판정 일수 454일 확정, 456은 달력 일수)

## t5reg (2026-12-08): T5 사전 점검 재료 목록 `t5-r1` 등록 — **등록, 실행 전, 브랜치 `t5reg`(main 반영은 사용자 명령)** (정정 2026-12-10 c3prep, 감사 §1c-5: main 병합 완료)
- 1단계(working 폴더): 3재료 확정안과 예측. 문서를 `docs/measurements/2026-12-08-t5-r1-ingredients.md`로 복사했다.
- 2단계(계획 `docs/plans/2026-12-08-t5reg.md`):
  - 목록 `docs/precheck-lists/2026-12-08-t5-r1.json`(sha256 `22fc6b17…dfb2b`)을 `REGISTERED_LISTS`에 넣었다. 테스트가 파일 바이트, 순서, 축, 점 해시를 고정한다.
  - 결정은 `docs/decisions.md` "ADR-073 보강: 재료 목록 `t5-r1` 등록"이다. 가설 셀(ADR-063 결정 5 겸함), 예측과 귀무 기준선, trial 회계(계획 15, 판정 N 481)를 적었다.
  - 466과 468, 장부 대조(완료 S3 646행 대 판정 466, 차이 180 = 배치 안 여러 S3 145 + 판정 SR 없는 fold 35)도 적었다.
- 남은 것:
  - 사전 점검 실행은 사용자 몫이다.
  - 장부 대조의 (나) fold 35개의 원인은 **미확인**이다.
- t5verdict (2026-12-08): T5 사전 점검 `t5-r1` 판정 기록 `docs/measurements/2026-12-08-t5-r1-verdict.md`. 재료 3개 모두 자격 없음 → 조합 없음. spec 13, 판정 N 466 → 479. 측정기는 단일 spec 경로 정상, 복합 spec 경로 [미확인]. 역추적 `C:\dev\auto\working\2026-12-08-t5-r1-backtrace.md`.
- f1bimpl (2026-12-09): F1b 선택 규칙 구현과 확인 측정 사전 등록(ADR-079). 구현 커밋 `f1af430`, 등록 커밋 `3ca43de`(등록 문서 `docs/measurements/2026-12-09-f1b-confirm-registration.md`, sha256 `6cc6ddce79f66fa28a008d5469bcc00ad8869e96a3b473a0f92ad14a95e73cc7`), 설정 digest `bde76410…40bb`, CI run 48241816076 성공. 고정 작업 트리 `C:/dev/auto/code-f1bconfirm`(3ca43de, 시작 확인 통과). 확인 측정(약 67시간 상한)은 실행하지 않았다: 사용자 몫(`docs/operations.md` §26). `run_campaign.py`의 `--stage1-rule` / `--selection-rule` / `--space-version 5`는 c3prep에 남는다.

## c3prep (2026-12-10): c3 준비 항목 구현 — 감사 H1·H3(코드·검사)·D0 버그 2건·보정 곡선·기록 누락 (계획 `docs/plans/2026-12-10-c3prep.md`)
- **결정 기록**: `docs/decisions.md` 끝 "c3 준비 보강"(ADR-072·075·078 보강, ADR-079 연결, 정정 보강 5 (7), ADR-073 결과, 정정 표시).
- **H1**: `tools/run_campaign.py`에 다음을 넣었다.
  - `--space-version 5`, v5 회차 그룹 버그 수정
  - `--selection-sr`(기본 residual), `--stage1-rule`, `--selection-rule`
  - 장부 항목에 영역별 데이터 버전, 데이터 변경 때 재개
  - `tools/precheck_ingredients.py`도 데이터 버전을 적는다.
  - M1 보고는 등록 씨앗으로 검사한다.
  - 시험 실행은 등록 씨앗 56~70을 거부하고, `--seed` 기본값을 없앴다.
- **H3**: `tools/funding_scan.py`와 `bulk.extras.missing_settlements`를 추가했다.
  - dry run: 받은 달 안의 결측 112건, 범위 밖 365건, 경계 156건.
  - 2026-06-24 04:00 UTC는 원본 결측이다(측정 `docs/measurements/2026-12-10-funding-0624.md`, F-026).
  - catalog 기록(`--write`)과 경계 행 규칙은 사용자 결정이다.
- **D0**: basis `endTime`(F-024), 재부팅 전 lock 넘겨받기(F-025)를 고쳤다. 운영 반영은 `qr-d0-env` 재설치(사용자)다. 공백 기록(3-c)은 고르지 않아 구현하지 않았다.
- **보정 곡선**: `brain.calibration_curve.points_of_precheck`를 넣고, 주간 보고서에 곡선 절을 붙였다. t5-r1은 4점이고 판정은 `undetermined`다.
- **기록**: failures F-023 ~ F-026, operations OPS-010과 §24 c3 전 할 일 표시, 위 정정 표시(§1c-5, §1c-11).
- **열린 후속 과제 등록(감사 §2d-7, 담당은 사용자 지정 전)**:
  - t5-r1 판정 §7: (a) 자격 재료 0개면 상관 행렬을 계산하지 않음, (b) 기록에 `data_version` 없음, (d) 자격 규칙의 검출력(연 2.1 ~ 2.4), (e) 펀딩 결함(이번에 원인 확정과 검사 추가; 경계 행 규칙만 남음).
  - 역추적 데이터 3: w1의 8시간이 아닌 간격 177행 [미확인].
  - A6-c 엔진 대 단순 구현 비교.
  - selrule §8: 선택 표본 SR 잘라 계산 [미확인], 다른 sizing 미비교, 자 시장 오차 0.014, 달력 일수 차이.
- **남은 것**: 게이트·리뷰·CI 상태는 커밋 뒤 이 줄 아래에 적는다.
- **상태(2026-12-10 fundfix 기록)**: main `8a91f94`에 병합, push, CI 48467573681 success. 계획은 fundfix 13단계에서 닫는다.

## fundfix (2026-12-10): 펀딩 정산 mark 조인 결함 수정(F-027, ADR-080)과 c3prep 후속 (계획 `docs/plans/2026-12-10-fundfix.md`)
- **결함**: 밀리초가 붙은 펀딩 정산이 mark를 받지 못해 현금 흐름에서 빠졌다. 5종목 기준 45.8 %, 고친 뒤 0.26 %(mark 1분봉 결측분)이다.
- **수정**:
  - 분 단위 mark를 붙인다.
  - 같은 분 두 행은 둘 다 정산한다(원천 대조, 사용자 결정).
  - 실험 키에 `funding_rule: 2`를 넣는다.
  - 정산 수(in / applied)를 기록하고 `funding_dropped` flag를 단다.
  - 보강 1(2026-12-11, 병합 전 사용자 결정): mark 없는 정산은 같은 분 index → 선물 시가로 정산하고(다른 분 미사용), 출처별 건수를 지표에 남긴다. 실데이터 판정은 출처 열로 하며, 하나도 지급하지 않은 실데이터 패널에도 flag를 단다(리뷰 지적). S1 키에는 `funding_rule`을 넣지 않는다(S1에 펀딩 현금 흐름 없음). 재평가 범위를 확정했다.
  - 리뷰 지적 수정(2026-12-11): c3(v5) 예약 등록은 `-SelectionSr`를 꼭 지정해야 한다. D0 실패 경로도 시도 시각을 남기고, 그 전의 오프라인 구간을 판정한다. Pester 1건(한국어 문구)은 F-028로 기록했다.
- **진행 중인 F1b 측정**: 영향 없음(합성 패널, 펀딩 현금 흐름 0).
- **영향 범위**: 백테스트 4,362건(c1 · c2 · t5-r1, 날짜 기준)이다. N은 불변이고 검증기 제출은 0건이다. 재평가 정책 초안은 ADR-080(채택 전)에 있다.
- **후속 과제**:
  - 합성 하네스는 펀딩 현금 흐름이 0이라 이런 결함을 못 잡는다.
  - 주식·ETF 토큰 무기한 선물을 유니버스에 넣을지를 H5 결정 항목에 추가했다.
  - paper 피드에 펀딩이 없다.
  - 6건의 실제 이중 정산 여부는 [미확인]이다.
- **상태(2026-12-11)**: 완료. c3prep 후속 5건, 보강 1, 리뷰 지적 수정을 마쳤다.
  - main에 ff 병합했다(`8b9b39e`, 사용자 승인). main 게이트 2371 passed.
  - CI 48714719668: 첫 시도는 불안정 테스트 1건으로 실패했고(F-029, fundfix와 무관), `--failed` 재실행(시도 2)이 success다.
  - fsck 정상, HEAD는 origin/main과 같다.
  - 병합 전 확인: catalog의 `binance.um.bulk.index_klines_1m`은 시각 의미, lag(60초), seal epoch 1~3, seal 창 30개가 mark와 같다.
- **result-verifier 재집계(2026-12-11)**: 다섯 항목이 모두 일치했다.
  - 펀딩 행 1,244,799, 그중 분 경계 672,117.
  - 5종목 정산 36,155, 옛 조인 누락 16,558, 분 내림 뒤 남은 미정산 93.
  - 같은 분 쌍 18(둘 다 0이 아닌 것 6).
  - 영향 백테스트 4,362, 검증기 제출 0.
  - c1·c2 S3 판정 행 79 / 347.
  - 새로 센 값: 남은 93건은 보강 규칙으로 index 45, 선물 시가 48로 정산되고, 미정산은 0이다.
- **T0**: 의도적 재시작은 하지 않았다(사용자 결정). 다음 자연 재시작 때 확인할 명령은 `docs/operations.md` §3 "main 병합과 T0"에 있다.

## c3fix1 (2026-12-11): CI 불안정 테스트(F-029), 부재 장부의 평가 규칙 버전, 재평가는 t5-r1만(ADR-080 보강 2) (계획 `docs/plans/2026-12-11-c3fix1.md`)
- **불안정 테스트**: 부팅 시간에 의존하던 테스트 호출에 고정 `uptime_ns`를 넘긴다. 재현 테스트(부팅 30초 / 0초 / 0.5초)는 고치기 전에 실패했고 고친 뒤 통과한다. 운영 코드는 바꾸지 않았다.
- **부재 장부**: `Versions.rules`(`backtest.run.evaluation_rules()`, `"funding_rule=2"`)를 더했다. 규칙이 바뀌면 항목이 다시 열리고, 옛 항목은 `""`로 읽는다. 캠페인·사전 점검 도구가 이 값을 넣는다.
- **재평가 결정**: (a)만이다. t5-r1을 `--rerun-as t5-r1b`(`REGISTERED_RERUNS`)로 같은 목록·예측으로 다시 돌린다. 실행은 사용자가 한다(operations §25).
  - (b) c1·c2 S3 재평가는 하지 않는다. c3는 c1·c2 상태를 넘겨받지 않고, (b)를 하면 N이 약 945가 된다.
  - N 479에서 아무것도 빼지 않는다.
- **후속(범위 밖)**: 보정 곡선이 t5-r1과 t5-r1b의 같은 예측을 두 번 셀 수 있다(`tools/brain_weekly_report.py:52`). c3fix2에서 해결했다.

## c3fix2 (2026-12-11): 재실행이 원 기록을 대체한다 — 보정 곡선과 영역 근거의 이중 집계 (계획 `docs/plans/2026-12-11-c3fix2.md`)
- **대체 규칙**: `rerun_of`가 있는 기록이 원 기록을 대체한다. 원 기록은 `funding_rule` 이전 버그 코드의 평가라 재실행만 유효하다.
  - 규칙은 `search.precheck.superseded_by`에 있고, brain에는 같은 규칙의 순수 구현이 있다(테스트로 일치를 고정).
  - 기록 파일은 고치지 않고, 원 기록의 trial은 N에 남는다.
- **보정 곡선**: `brain.calibration_curve.points_of_prechecks`. 주간 보고는 대체된 기록을 빼고 `superseded_by` 줄을 표시한다.
- **영역 근거**: `tools/precheck_ingredients.py` `area_states`.
- **상태**: 작업 트리 `C:\dev\auto\code-c3fix2`(브랜치 `c3fix2`)에서 게이트 통과 뒤 멈춘다. main 병합은 t5-r1b가 끝나고 사용자가 지시한 뒤에 한다.
- **t5-r1b 결과(2026-12-11)**: t5-r1 결론이 유지됐다. 자격 있는 재료 0개, 조합 없음, N 479 → 492. 펀딩 캐리 일 SR이 w1 +0.020, w2 +0.027 올랐지만 0 이하다(`docs/measurements/2026-12-11-t5-r1b-verdict.md`, ADR-080 보강 3).

## c3reg (2026-12-11): c3 등록 준비 — F1b 판정 기록, 유니버스 v2, c3 옵션 전달, H4·H6·H7 (계획 `docs/plans/2026-12-11-c3reg.md`)
- **F1b 확인 측정 판정: 아니오.**
  - 관문 (a): bootstrap 귀무에서 팔 B R1이 6/888로 기준 ≤ 3을 넘었다.
  - 관문 (b): 충족. 통과 A 14 / B 72, 이득 +0.2248.
  - 기록: `docs/measurements/2026-12-11-f1b-confirm-verdict.md`, ADR-079 보강 2.
  - c3 기본값은 A(funnel + r0 + residual)다(사용자 결정 2026-12-11).
- **유니버스 v2(ADR-081)**
  - `binance.um.pit_top100.v2` = v1 구성원에서 비크립토를 뺀 것이다. 제외 대상은 TradFi·지수 기초자산, PAXG·XAUT·USDC·FOOTBALL이다.
  - 고정 목록은 263건이다(sha `404ddc63…`). v1 구성에 걸리는 종목은 44개이고, v1 1,507행이 v2 1,454행이 된다.
  - 캠페인(`--universe`), 검증기(v2, 낡으면 exit 3, `validator.universe` 로그), 실험 키(`universe: v2`)에 연결했다.
  - catalog에는 아직 쓰지 않았다. k1에서 쓴다.
- **예약 스크립트**: `register_campaign_task.ps1`이 c3 옵션을 넘긴다. Pester 50 passed.
- **H4**: 상관 점검 88건 모두 통과했다(평가 구간에서 상관 추정이 없는 봉 0).
  - 상위 30이 30 미만인 달: w1 2020-04~06(v1 자체), 2022-06(ANC·DODO·LUNA 상장폐지). 사용자가 받아들였다.
  - 기록: `docs/measurements/2026-12-12-adr059-warmup-check.md`.
- **H6·H7**
  - `tools/backup_research_db.py`.
  - 주간 복기 예약: 백업 다음 복기. 백업 현황과 50 GB 경고를 표시하고, `--direction-share-min 0.3`(등록값)을 쓴다.
- **c3 등록 문서**: `docs/measurements/2026-12-12-c3-registration.md`(사용자 확정 2026-12-12), ADR-081, operations §27.
- **P14 = B**(e3단계, 사용자 결정 2026-12-12, ADR-081 보강 1)
  - 검증기는 셀의 top_m을 따른다. 상위 30 셀은 holdout 상위 30(`top_m_by_month`)으로, 상위 100 셀과 사전 점검은 v2 전체로 판정한다.
  - 요청 종류는 research 마이그레이션 0005의 `validation_request.kind`로 명시한다.
  - 다음 경우에는 exit 3으로 멈춘다.
    - fold가 셀을 가리키지 않거나 종류가 없을 때
    - kind 열이 없을 때
    - 고정 목록 파일이 없거나 sha가 다를 때
  - rule hash와 validator.db 스키마는 테스트로 고정했다.
  - 운영 research.db 마이그레이션은 k2에서 한다.
- **다른 계획 셋의 상태 정리**(c3reg 브랜치에서 `status: done`, 병합으로 반영)
  - `2026-12-07-adr076c4.md`: 8단계 모두 체크돼 있고 끝났다.
  - `2026-12-07-causesim.md`: 결과 문서 `working/2026-12-07-funnel-cause-sim.md`가 있고 v3.1 개정 1이 인용한다. 실질적으로 끝났다.
  - `2026-12-08-f1bdesign.md`: 결과 문서 `working/2026-12-08-f1b-design.md`가 있고, ADR-079 등록과 측정이 끝났다. 실질적으로 끝났다.
  - 뒤의 둘은 main에서 추적되지 않던 파일이다. 브랜치에 들어가므로 k3 병합 전에 main 사본을 지운다.
- **운영 반영과 시작(k·l·m, 2026-12-12)**
  - k1~k3·k6: catalog v2 1,454행(백업 후), research 백업과 마이그레이션 0005, main ff 병합 11ea743·d22c69e, 고정 트리 `C:/dev/auto/code-c3`(11ea743). 상세는 등록 문서의 sha 칸과 operations §27.1.
  - k4: D0 재배포(사용자). `C:/dev/qr-d0-env/_build_sha.txt` = 11ea743 확인.
  - k5: Windows Update 일시 중지(최대 기간, 사용자). 16:07 읽기 확인에서 `PauseUpdatesExpiryTime`은 `HKLM:/SOFTWARE/Microsoft/WindowsUpdate` 아래 어디에도 없고 `PausedQualityStatus` 0이다. 일시 중지가 실제로 걸렸는지는 [미확인](설정 앱에서 확인).
  - l: 첫 틱(사용자 실행, 13:06 종료): status budget, 셀 `liquidity@1d|top100|w2`, unstable, S3 trial 85776. settings(v5, residual, n_cap 957, family_budget 1.5, universe v2, cost id, s1_calibrated), trial 지표(funding_rule 2, universe v2, 정산 122,337/122,337, 제외 종목 0/263), 장부 기록 없음(exhausted 없음) 모두 통과. 예상: 남은 패널 빌드 17개(약 2.6~5시간), c3 완료 약 6.5~6.6일, G4 도달 약 4.6~4.7일.
  - m: 사용자가 `qr-campaign`(c3, `code-c3` pythonw, 매시간)과 `qr-weekly-review`(월 09:00, 백업 → 복기, `-DirectionShareMin 0.3`, `-Out C:/dev/qr-data/run/weekly-review`)를 등록했다. 예약 인자는 첫 틱 argv에서 `--max-batches 1`만 뺀 것과 같다(`campaign-c3.log`의 두 start 줄 대조). 첫 정기 틱은 16:04:27에 시작했다.
  - c3 시작 점검 보고서: `C:/dev/auto/working/2026-12-12-c3-start-audit.md`(치명 0, 높음 3, 중간 9, 낮음 15).
- **후속 과제(기록만, 구현하지 않음)**
  - harness_recovery를 `CampaignConfig.identity()`에 넣는다. 지금은 예약 인자로만 지켜진다(`run_campaign.py:288,377,572`). c3 identity가 바뀌므로 c3 뒤 새 run부터 한다.
  - T5 2회차 도구에 pooled N ≤ 1000 검사(ADR-072, c3 N cap 957 + T5 몫 43)를 넣는다. `precheck_ingredients.py`에는 없고 `search/precheck.py:229-236`은 목록의 n_cap만 본다. T5 2회차 계획의 첫 단계다.
  - StepM(ADR-035, `validator/stepm.py`) 연결 여부를 첫 holdout 질의 전에 정한다. 지금은 운영 경로에서 쓰지 않는다(테스트에서만).
  - 외부 백업(OPS-005): research.db·catalog·백업이 모두 같은 C: SSD에 있다. 외부 대상은 사용자 결정이다.
  - 정리 대상(c3 종료 뒤): 병합된 worktree 10개(`code-c3fix1`, `code-c3fix2`, `code-c3prep`, `code-fundfix`, `code-t5`, `code-t5fix`, `code-t5reg`, `code-v76`, `code-wt`, `code-m2v4`), `code-t5v`(계획 사본 2개 보존 여부 먼저), `code-d0deploy`·`code-d0deploy2`, `code-c3reg`, `code-f1bimpl`, `code-brain`(대시보드 경로 먼저), `qr-d0-env-5308295`, `qr-d0-env-8a91f94`(새 env 정상 확인 뒤), `ilorest_logs/`. 보류: `code-f1bconfirm`, `code-d0`. 근거는 점검 보고서의 정리 대상 표.

## prequeryreg (2026-12-12): 결과 전 고정 — c3 해석 기준, α 재검토 절차, StepM 범위, N 1000 이후 원칙 (ADR-082, 문서만)
- 초안 `working/2026-12-12-prequery.md`를 사용자 수정 5건과 함께 확정했다. 반영처는 ADR-082와 operations §27.4다(검증기 보류 절차, c3 매일 확인 명령, 중간 보고 양식 pooled N 726). `qr-validator`는 α 결정과 재개 조건 7개를 채울 때까지 Disabled다(사용자). ADR-072 4(b)·(c)는 코드에서 호출되지 않아 사람이 매일 확인한다. 후속(기록만): 질의 관문 코드화, `direction_change` 연결, StepM 보고 코드, epoch 3 검증기 설계.
- **sourcedef (2026-12-12, ADR-082 보강 1, 문서만)**
  - ADR-072 4(b)의 정보원을 결과 전에 4묶음으로 정했다: 가격·거래량 / 무기한–현물 괴리 / 포지셔닝 / 주문 흐름.
  - 닫힘에는 "끝남(예산 미소진)"을 넣었고, R0 후보가 나오면 연속 집계를 0으로 되돌린다.
  - 매일 확인은 저장소 밖 `working/c3watch/c3watch.py`(code-c3 venv, 읽기 전용)로 하고, operations §27.4에 반영했다.
  - 후속: c3 뒤 `tools/`로 옮기고 테스트를 붙인다.
- **spotmiss (2026-12-12, ADR-082 보강 2, 문서만)**
  - c3 배치 24 spot_basis w2 data_missing의 원인: w2 구성원 상당수에 Binance 현물 페어가 없어 spot_close 커버리지가 0.8 미만이었다.
  - 결과 전 입력 커버리지 표로 계열을 분류했다: 시험 가능 11 / 일부만 1(oi_positioning, w2 셀만) / 구조적 불가 2(spot_basis, taker_flow 잠정).
  - 정보원 ②는 3계열로 판정하고, ④는 연속 집계에서 뺀다. 그래서 "연속 3개"는 ①②③이 모두 닫힌 것과 같다.
  - c3는 계속한다(낭비 N 최대 약 60은 기록만). c3watch를 갱신했고, w1 metrics 캐시가 생기면 taker_flow 정확값을 계산한다.
  - 후속: 시작 점검 커버리지 표, v6 spot_basis·taker_flow ADR, no_cross 표시, 1000SATS 매핑.
- **harnessplan (2026-12-12, ADR-083, 문서만)**
  - c3 뒤 하네스 실험 셋을 결과 전에 등록했다. 순서는 E3 → E2 → E1이다.
    - E3: 비용만 사전값으로 바꾼 짝 측정. 원인 분해용이다.
    - E2: 유효 N 문턱(M-ρ). ρ̄는 등록 시점의 직전 캠페인 S3로 고정한다.
    - E1: F1b + R0. 결과를 본 뒤 고른 설계라는 점을 공개한다.
  - 성공 기준·해석 규칙·씨앗 71~76 예약을 정했다. 코드 거부 목록에는 E3 도구 구현 때 넣는다.
  - E1·E2를 채택하면 데이터 확장 뒤 v6 등록에만 적용한다. 그래서 ADR-082 결정 4의 예외가 필요 없다.
  - c3 후보가 0이면 데이터 확장과 병행해 실행한다(operations §27.4).
- **v6prep (2026-12-13, ADR-084, 문서만)**
  - v6 시작 조건을 결과 전에 등록했다.
    - 능력 하한: 의심 8, 기억 8, 메타인지 7, 판단력 6, 자기복기 6, 찾는 눈 4.
    - 찾는 눈 4의 조건: 같은 문턱 오라클 대비 z4 회수 ≥ 0.12, 시험 가능한 정보원 ≥ 4.
    - ADR-083 완료와 keep 손실 분해 완료.
  - ④ klines 테이커는 새 정보원이 아니다(`taker_share`, t5-r1 `fl-taker-share`로 시험됨). 초안의 ④ 인정은 철회했다.
  - 4번째 정보원은 ⑤ 스테이블코인(시장 수준)이다. 하네스 회수 하한 (a) 오라클 대비 ≥ 0.12, (b) Wilson 하한 > 0.01, (c) 오라클 ≥ 0.30, 두 귀무 관문을 넘을 때만 센다. 씨앗은 79·80.
  - keep 분해는 E3 실행에 기록을 붙여 한다. 불가하면 E5(씨앗 77·78)로 한다.
  - 분해 결과 갈래: 최대 몫이 손실의 40 % 이상일 때 표현 → E6, 비용 → 저회전·메이커 새 공간, S3 잡음 → E1, 잔차 → 잔차 대 원래 SR 비교.
  - 실패 경로: E2·E1이 모두 실패하거나 ⑤가 하한 미달이면 지금 공간으로 v6를 시작하지 않는다. 최대 몫에 맞춘 새 공간의 하네스 회수를 v6 조건으로 삼는다.
  - 등록 전 점검 C1~C7(도구는 c3 뒤)과 재채점 절차를 정했다.
  - 일정: c3 종료 D 기준, v6 등록 가능 약 D+28(12-15 종료면 약 01-12~13). c3가 늦어지면 같은 간격으로 밀린다.
  - 씨앗 71~80은 코드 묶음 A에서 거부 목록에 넣는다.
  - 저장소 밖 초안: `working/2026-12-13-v6prep.md`, `working/2026-12-13-ability8.md`. dataexpand 보고서의 ④ 항목은 철회로 갱신했다.
- **fix1213 (2026-12-13, ADR-082 보강 3 · ADR-083 보강 1 · ADR-084 보강 1, 문서만)**
  - 이중 검토(`working/2026-12-13-review1213.md`)의 문서 항목을 c3 결과 전에 정리했다. 후보 수는 0이다.
  - ADR-082 보강 3
    - 50 %를 ADR-072 4(c)의 재해석이라고 명시했다.
    - 4(b)는 c3에서 사실상 n_cap과 겹친다. v6에서 ⑤를 포함해 다시 정의한다.
    - 커버리지 정의를 명시했다(워밍업 포함 member 행, `missing_inputs` 기준).
    - taker_flow 확정값 0.530 / 0.526, oi w1 선택 0.146 / 0.175를 기록했다.
    - 시험 불완전 계열의 data_missing·no_cross는 10 % 예외에서 뺀다.
    - 묶음 A는 후보 정보를 보지 않은 새 세션이 만든다.
  - ADR-083 보강 1
    - E1 (c)를 R0 재현 점검(4/258, 사후 수치 공개)으로 바꿨다.
    - E2는 ρ̄ 출처 차이를 공개하고 ±0.1 민감도를 보고한다.
    - E3는 분모가 0 이하이면 판정 불가로 하고 혼합으로 기록한다.
  - ADR-084 보강 1
    - H5 (가): v6 주 검증은 H_hist라 01-07 무관. J forward를 원하면 v6 후보를 03-08 전에 고정한다. (나) 기각, (다) 보류.
    - 의심 귀무는 채택된 규칙으로 판정하고, 미채택이면 기존 기록으로 판정한다.
    - 0.12의 도출을 옮기고, 점추정 + 재계수로 판정한다.
    - v6에서 spot_basis·taker_flow는 제외한다.
    - C2는 data_missing·no_cross·infeasible만 출력한다.
    - T5 2회차는 v6 뒤로 미룬다(목록은 v6 등록 때).
  - operations §27.4 매일 확인에 qr-validator Disabled 확인, run_validator 수동 실행 금지, c3 중 재등록 금지, 로그 candidate 줄 금지를 더했다.
  - 저장소 밖 c3watch 라벨을 "provisional approx 0.77"에서 확정값(0.530 / 0.526, 워밍업 포함)으로 고쳤다.
- **c3 정지 기록 (2026-12-14, 사실만)**
  - 정지 상태: `qr-data/run/STOP-campaign`이 있고, `qr-campaign`은 Disabled다.
  - 정지 시점: 12-14 09:12 전후.
  - 정지 시점의 c3 진행: 50 % 점검(pooled N 726 근처), R0 후보 0이다. 근거는 `working/2026-12-14-c3decide.md`이며, 이 문서는 SR을 쓰지 않는다.
  - 정지 사유와 고른 선택지(c3decide의 A/B/C)는 사용자 진술을 기다린다. 기록 전까지 이 칸은 비워 둔다(백로그 #1).
- **docsweep2 (2026-12-14, 백로그 정리 확정분의 문서 정리, 문서만)**
  - 정리안 확정판: `working/2026-12-14-backlog-triage.md` / `.csv`. 판정 수는 KEEP 70, MERGE 37, PARK 110, CLOSE-ONLY 27, SUPERSEDED 16, DONE 15이고, 새 항목 #274·#275를 포함한다.
  - decisions.md: ADR 원문 15곳의 줄 끝에 `[표시 2026-12-14: …]`를 붙였다. 결정 문장은 바꾸지 않았다.
    - :106 T0_START
    - :442 불충분 상한
    - :744·:788 방향성 셀
    - :817·:818 ADR-063 등록 완료
    - :966 씨앗 62
    - :1104 t5-r1 교차 거래소
    - :1117 자격 확률
    - :1384 direction_change 미연결
    - :1703 1h·4h 기준 크기
    - :1920·:1970 T5 2회차는 v6 뒤
    - :2165·:2166 씨앗 56~80, 코드 묶음 A
  - CLAUDE.md: ADR-063 등록됨, 씨앗 코드 목록은 코드 묶음 A, phase0-1 계획은 blocked, OPS-001..010.
  - progress 머리말: OPS-001~010.
  - operations:
    - §27 T5 2회차 줄에 ADR-084 보강 1 표시를 붙였다.
    - §23에 8번(12-14 적용 기록: S4U, 덮개, w32tm·qr-timesync, 덤프, SSD 감시, Windows Update)을 더했다.
  - d0.md: 확장 1 데이터셋 등록 완료(2026-12-05).
  - v3.1 계획: D1 상태 표시.
  - 손대지 않은 것과 이유:
    - 계획 status는 바꾸지 않았다. 남은 단계가 KEEP·PARK이고, 전부 SUPERSEDED·DONE인 추적 계획이 없다.
    - ADR-073 결정 2(e) 문구(모순 12): 결정 변경이라 손대지 않았다.
    - D:1734 사유(모순 11): 사용자 진술이 필요하다.
    - `catalog/bootstrap.py` 주석(모순 7): 코드라 손대지 않았다.
    - PARK·SUPERSEDED 범위의 정정 17건: KEEP 범위가 아니다.
  - pytest는 생략했다(문서만, 사용자 지시).
- **c3readout (2026-12-17, ADR-082 보강 4, 문서만)**
  - c3는 2026-12-17 15:21 사용자 정지로 끝났다(등록 밖 정지). 212배치, pooled N 738(다음 배치 기준 740, 사용률 0.53), R0 후보 0, error 0.
  - 같은 날 사용자 결정으로 c3 성과 수치의 정보 차단을 분석용으로 풀었다. 정지는 그 검토 뒤의 결정이다.
  - 종료 보고: `docs/measurements/2026-12-17-c3readout.md`.
    - 원인: unstable 84, below_bar 75(sign_mismatch 34, pooled_below 33, no_cross 8), no_signal 20, sparse 18, data_missing 15.
    - 결합 SR 최댓값은 연 +1.60, 문턱은 2.73~2.83이다.
    - 전 계열 미소진이고 부재 장부는 없다. 상위 30(G6)과 레짐 게이트(G7~G10)는 시험하지 않았다.
  - ADR-082 보강 4: 차단 해제 공개, 등록 밖 정지 공개, 사후 가설 취급, D = 2026-12-17.
  - 위 12-14 "c3 정지 기록"의 사유 칸은 보강 4 (c)로 닫는다(사유 미기록).
  - `qr-campaign`은 Disabled, STOP-campaign은 그대로 둔다. c3는 재개하지 않는다.
  - 수치는 result-verifier가 상태 파일에서 독립 재계수했다. pytest는 생략했다(문서만).
- **powerplan P0 (2026-12-17, ADR-085 · ADR-083 보강 2 · ADR-084 보강 2, 문서만)**
  - 사용자 지시: 검정력 계획(`working/2026-12-17-power-plan.md`)을 권장안대로 끝까지 진행한다. 최종 목적은 다음 캠페인 v6에서 거짓 통제를 지킨 후보를 얻는 것이다. c3는 재개하지 않는다.
  - **반대 검토(새 세션 에이전트, 초안 단계): 지적 20건(높음 7, 중간 9, 낮음 4)을 모두 반영했다.** 초안에서 바뀐 것은 다음과 같다.
    - 제목과 원칙(H1)
      - "문턱을 낮추지 않는다"는 SR 단위로 사실이 아니었다. C1(확인 일수)과 C2(ρ)는 R0 수치를 내린다.
      - 제목을 "1단 규칙 완화 없이"로 바꿨다.
      - 그대로 두는 것(R0 식의 형태, pooled N 누적, 자기·교차 SR > 0, 검증기 α/k)과 바뀌는 것을 따로 적었다.
    - C3 가설 계층·α 배분(H2): 채택 후보에서 뺐다. 검증기 α는 ADR-075·082 절차로만 바꾼다. 연구 쪽 N 분리는 ADR-082 결정 4에서 기각됐다.
    - 방안 선택의 다중성(H3)
      - E7에 합성 관문을 넣었다. v6 구성 전체를 새 씨앗의 귀무에서 다시 잰다.
      - 팔별 거짓 후보 합계 상한을 넣었다.
      - 관문 통과 확률표를 등록 문서의 의무로 넣었다.
    - 사후 가설(H4·H5)
      - 문헌 근거가 있어도, c3readout에 방향이 드러난 계열·셀·국면은 사후 가설이다.
      - c3 수치로 정하면 안 되는 설계 선택 목록을 적었다.
      - v6의 pooled N은 738에서 이어 센다.
      - A5(국면 조건부)는 v6에 넣지 않는다.
    - A2·A3(H6)
      - combo·ridge 셀이 c3에서 이미 돈 사실을 공개했다.
      - A3는 계수 고정 형태만 쓴다. 걷기 앞 재적합은 검증기 재현 ADR 뒤에만 쓴다.
      - A2는 묶음 2개 이하이고 서로 다른 정보원만 쓴다.
    - 중단 규칙(H7): ADR-084의 하한과 실패 경로를 그대로 적용한다. "목표를 낮춰 공개"는 지웠다.
    - 중간·낮음 지적
      - A1 = F1b로 한정했다.
      - C1의 purge·N 회계·판정 단위를 고정했다.
      - E7 신호 사양은 팔의 시험 실행 전에 커밋으로 고정한다.
      - 이득 하한은 0.05, 다중성은 Bonferroni로 정했다.
      - E1 판정은 E3까지 잠정이다. 철회 기준을 고정했다.
      - 순서 변경의 이유를 일정으로 고쳤다.
      - 옛 순서가 적힌 다섯 곳에 표시를 달았다.
      - 사실 진술의 출처를 바로잡았다.
      - 씨앗 81~90과 ADR-084 실패 경로의 씨앗(91 이상)을 정리했다.
      - 일정표에서 하네스와 게이트가 같은 날 겹치지 않게 고쳤다.
  - 설계 노트(저장소 밖 초안, 등록 문서 아님)
    - `working/2026-12-17-design-crossfit.md`: 폭을 맞바꿔 이어 붙이는 방식은 거짓 양성을 늘릴 수 있다[추론]. C1의 기본안을 "창 사이 확장, 명세 단위 판정"으로 바꿨다.
    - `working/2026-12-17-design-e7.md`: 지금 하네스는 시장 하나에 알파 하나만 심는다. E7 실행 시간은 약 178시간으로 추정했고, 일정표에 반영했다.
    - `working/2026-12-17-design-model.md`
  - ADR-083 보강 2: 실행 순서는 E1 → E3 → E2다. 설계·씨앗·기준은 그대로다.
  - ADR-084 보강 2: 일정표를 D = 2026-12-17 기준으로 갱신했다. v6 등록은 약 D+33~35다.
  - 단계 틀(각 단계는 자기 계획을 따로 승인받는다)
    - P1: 코드 묶음 A
    - P2: E1
    - P3: E3 → E2, keep 분해
    - P4: B1·B2, C1·A2·A3 코드, 대시보드 dashblock2
    - P5: E7(팔별 → 합성 관문)
    - P6: 재채점, v6 등록
    - P7: v6 캠페인 → 후보 → α 재검토 → 검증기
- **powerplan P1a (2026-12-17, ADR-084 코드 묶음 A의 첫 부분)**
  - 구현: 질의 관문, 등록 씨앗 56~90 거부, harness_recovery identity, no_cross 하위 사유 기록, 측정 도구 메모리 정지, 잔차 SR None의 N 규칙 테스트. 내용은 decisions.md 끝의 "ADR-084 구현 메모".
  - 분배: 구현 에이전트 2명(검증기 쪽 / 캠페인 쪽, 파일 분리), 메인 세션이 통합·문서·게이트.
  - 리뷰: `code-reviewer`와 `security-auditor`가 관문의 같은 결함을 각각 재현했다. 관문 확인과 판정 사이에 들어온 요청이 승인 없이 판정되는 결함이다. 커밋 전에 고치고 재리뷰를 받았다.
  - **사고 1건(기록).** 구현 에이전트가 "실패 먼저" 확인 중, 거부가 생기기 전의 `tools/run_null_pipeline.py --seed 56`을 실행해 실제 데이터 루트에서 측정이 시작됐다. 약 2분 뒤 중단했다.
    - 읽은 것: 연구 창 klines·mark와 catalog.db.
    - 쓴 것: 임시 폴더뿐이고 지웠다. holdout과 validator.db는 건드리지 않았다.
    - 결과는 출력도 저장도 되지 않았다.
    - 이 도구의 시장 씨앗은 `seed × 10,000 + i`라서 등록 측정의 시장(`seed_of`, crc32)과 생성 방식이 다르다(리뷰어가 코드로 확인).
    - 재발 방지: 도구 main을 부르는 테스트는 `DATA_ROOT`를 빈 임시 폴더로 둔다(Gotcha 추가).
    - failures.md의 F 번호 등록은 사용자 결정으로 남긴다.
  - 범위를 나눈 것: 묶음 A의 정보원 상수·`direction_change` 연결은 P1b, E3 keep 기록·오라클 실패 단계는 E3 도구와 함께 한다. ADR-084 보강 2의 "D+1~D+3에 한 번에"와 다르다.
  - 사용자 결정으로 남긴 것: 잔차 SR None인 S3를 N에 셀지(c1에 1건, 세면 738 → 739), 사고의 F 번호.

## powerplan P2 (2026-12-18): E1(F1b + R0)의 도구와 등록 (계획 `docs/plans/2026-12-18-powerplan-p2.md`, ADR-083 보강 3)
- **도구.** `validator/f1b_confirm.py`에 `Experiment`(F1B, E1)를 두고 `tools/measure_f1b_confirm.py`가 `--experiment`를 받는다. E1은 R0에서 판정하고 씨앗 71 / 71 / 72, 재현 점검 (c), 잠정 규칙의 두 비율을 갖는다. 커밋 `0b78115`.
  - F1b는 그대로다: digest `bde76410…`과 보고서 글자를 테스트로 고정했고, 끝난 2,034행을 새 코드로 다시 판정해 기록과 같음을 확인했다(아니오, bootstrap 6/888).
- **P1a 잔여.** 판정 도중 승인 불일치로 멈춰도 앞서 판정된 요청의 ack 줄을 찍는다. 커밋 `d19cff3`.
- **시험 실행(씨앗 9).** 신호 10짝, 귀무 12배치. 오류와 메모리 정지 없음. 시간과 메모리만 읽었다.
  - F1b 실측의 2.4~2.6배 느렸다(신호 짝 226초·165초, 귀무 배치 약 150초·97초). 원인 미확인. 당시 CPU는 최대 주파수의 약 53 %였다.
  - 본 측정 예상 시간은 약 95~100시간이다.
- **등록.** 문서 `docs/measurements/2026-12-18-e1-registration.md`. 새 세션의 반대 검토 13건을 모두 반영했다(ADR-083 보강 3에 목록). 설정 파일 sha256도 도구가 확인한다(`SETUP_SHA256`).
- **사용자 확인 대기.** 본 측정 시작(약 4일 노트북 점유), 그리고 반대 검토로 등록 문서에 더 고정한 규칙(판정 보류의 뜻, 잠정 규칙의 빈칸).
- **남은 것.** 본 측정, 판정 문서, ADR-083 보강 4(잠정 판정).
- **등록 커밋** `3fab4ffc3c0f1567a275bd71e8255c99e349d04e` (등록 문서 sha256 `897eca7d…`). 커밋 전 리뷰(`code-reviewer`) 판정 ship. 리뷰가 남긴 낮음 1건은 고치지 않았다: 도구 `--help`의 시작 확인 문단이 설정 파일 sha256 확인을 말하지 않는다(거부 문구와 운영 문서 §28에는 있다. 도구를 고치면 고정 작업 트리에 반영되지 않는다).
- **보류(2026-12-18).** 사용자 결정 "테스트는 마지막에, 구현 먼저"로 본 측정을 구현 뒤로 미뤘다. 계획은 `blocked`이고 측정을 시작할 때 다시 승인받는다. 등록 커밋과 고정 작업 트리는 그대로다.

## powerplan P3c (2026-12-18): E3·E2 측정 도구 (계획 `docs/plans/2026-12-18-powerplan-p3c.md`, ADR-083 구현 메모)
- **범위.** 도구와 테스트만. 등록 문서, 실제 데이터 시험 실행, 본 측정은 하지 않았다. `qr-data`에 쓴 것이 없다.
- **공용 하네스** `validator/paired_harness.py`: 등록 도구(`tools/measure_f1b_confirm.py`)는 고치지 않았다. 같은 씨앗에서 등록 도구의 팔 A 행과 판정 필드가 같음을 테스트로 묶었다.
- **E3** `validator/e3_decompose.py`, `tools/measure_e3.py`, `funnel_power.oracle_stage`: 팔 C / P, keep 기록(다섯 t, 네 몫, 배치 블록 부트스트랩), 비용 몫 S, 오라클 실패 단계. 기록을 켠 행과 끈 행의 판정 필드가 같다(테스트).
- **E2** `validator/e2_effective_n.py`, `tools/measure_e2.py`, `tools/compute_rho_bar.py`: M-ρ 문턱, 판정 범위(ρ̄ + 0.1까지), 기준 (a)(b)(c), 민감도 보고, 읽기 전용 ρ̄ 계산.
- **비등록 거부.** 두 도구 모두 등록 sha·설정 sha·후보_v1 / ρ̄가 비어 있어 시험 아닌 호출은 exit 3이다.
- **구현 중 있었던 일.**
  - 메인 세션의 `sed` 실수로 `funnel_power.py`가 2줄로 덮였다(커밋 전, `git checkout`으로 복구, 다른 변경 없음).
  - 구현 에이전트 하나가 지시("Edit/Write만")와 달리 heredoc과 치환 스크립트로 파일을 썼고 `git stash`를 한 번 썼다. 결과 파일은 LF이고 ruff·pyright·테스트를 통과한다.
- **등록 때 정할 것과 해석한 것**은 ADR-083 구현 메모에 있다.
- **리뷰와 검증.** `code-reviewer` 두 건: 하네스 + E3는 차단 결함 없음(낮음 2건은 구현 메모에 기록), E2는 차단 1건(ρ̄ 도구가 `tools/run_campaign.py`의 상태 파일 형식을 읽지 못함)을 테스트 먼저 고치고 재리뷰 ship. 재리뷰의 낮음 1건은 고치지 않았다: `compute_rho_bar.E2_RHO_MAX`가 `e2_effective_n.RHO_MAX`의 복사본이고 둘을 묶는 테스트가 없다. 게이트 2,747 passed, 커버리지 95.43 %. 커밋 `5728d5d`(하네스), `5add062`(E3), `30c00e6`(E2), `ae76814`(문서). CI run 50200998974 success.
- **후속.** E1 측정 뒤 등록 도구를 공용 하네스 위로 옮긴다. ADR-084 보강 2의 일정표를 다시 잡는다.

## powerplan P4a (2026-12-18): v6 코드 — C1, A2, A3 (계획 `docs/plans/2026-12-18-powerplan-p4a.md`, ADR-085 구현 메모)
- **범위.** 코드와 테스트만. 등록, 측정, 실제 데이터 실행은 하지 않았다. `qr-data`를 읽거나 쓴 것이 없다. 세 방법 모두 기본값에서는 정체성·spec 해시·N·문턱이 그대로다.
- **C1** (`0c2966e`): `CampaignConfig.cross_span`, `evaluation_span`, `cross_panels` 공급자, `run_campaign.py --cross-span`, 공용 하네스의 `ArmSpec.cross_span`.
- **A2** (`6261fb1`): `Combiner(kind="fixed", weights)`, `search/prefixed.py`(등록 묶음 없음), 셀 계열 `a2.<id>`(묶음 하나 = 한 창의 셀 하나 = 한 배치), `CampaignConfig.prefixed`. 도구에는 연결하지 않았다.
- **A3** (`0376243`): `CampaignConfig.ridge_alphas` / `model_terms` / `model_choice_n`, `BatchSummary.choice_n`, N 상한이 ridge 배치 자신의 비교 점을 센다, `run_campaign.py --ridge-alphas --model-terms --model-choice-n`.
- **리뷰.** 방법마다 `code-reviewer`가 커밋 전 diff를 보았다. C1: 차단 결함 없음. A2: "fix first"(묶음에 창이 없어 한 묶음이 두 창에서 두 번 시험될 수 있었다) → 창 필드와 전이 차단, N 문구, 빠진 테스트를 고치고 재리뷰 ship. A3: "fix first"(`n_cap`이 ridge 배치 자신의 비교 점을 보지 못했다) → 고치고 재리뷰 ship. 고치지 않은 낮음은 ADR-085 구현 메모에 있다.
- **구현 중 있었던 일.** A2의 첫 테스트들은 구현 전에 실패를 확인하지 않았다. A3는 사용량 한도로 한 번 끊겼다가 이어서 끝냈다. A3 수정 지시에 범위 밖 파일(`tools/compute_rho_bar.py`의 주석)을 잘못 넣었다가 바로 취소했다(파일은 바뀌지 않았다).
- **검증.** `code-p4`에서 게이트: C1 뒤 2,761 passed, A2 뒤 2,787 passed, A3 뒤 2,809 passed(커버리지 95.51 %). `uv run pyright tools/run_campaign.py` 오류 0. main 트리 게이트 2,809 passed.
- **CI.** 첫 push(`e36f0d6`)는 run 50239743862에서 실패했다(2 failed): `test_ridge_settings.py`의 두 테스트가 백테스트의 풀링 SR을 16자리까지 `==`로 고정했고 Linux에서 끝자리가 달랐다(상대 차이 약 1.8e-13). SR 고정을 `pytest.approx(rel=1e-12)`로 바꾸고(`1e40691`, 리뷰 ship, 닫힌 식 문턱은 정확 비교 그대로) 다시 push해 run 50244225577 success. Gotcha 한 줄 추가.
- **후속.** P5c(E7 도구: 팔별 관문, 결합 관문, C1의 누출 결함 팔), P4b(데이터 확장, 등록 전 점검 도구, P1b, 대시보드), 그 뒤 측정(E1 → E3 → E2 → E7). `tools/compute_rho_bar.py`의 낡은 주석 한 줄.

## powerplan P5c (2026-12-19): E7 도구 — 현실 크기 신호 하네스 (계획 `docs/plans/2026-12-18-powerplan-p5c.md`, ADR-085 구현 메모: E7 도구)
- **범위.** 코드와 테스트, 문서만. 등록, 신호 사양의 숫자 고정, 강도 적합, 시험 실행, 본 측정은 하지 않았다. `qr-data`를 읽거나 쓴 것이 없다. `plants`가 비면 기존 시장이 바이트 단위로 같고 설정 v2 해시와 F1b·E1·E3·E2 digest가 그대로다. 시험이 아닌 호출은 모두 exit 3이다.
- **신호 심기** (`74c9c0f`, `d54ac70`): `null_pipeline`의 `Plant`, `SyntheticSpec.plants` / `plant_corr`, 모양 6개, 심는 순서, 신호별·결합 오라클, `calibrate_plant` / `calibrate_plants_scale` / `plant_zero` / `planted_check`. `d54ac70`은 한 평가 안에서 기울기를 한 번만 계산한다.
- **하네스 팔** (`42dbc00`): `ArmSpec`의 ridge 설정·`prefixed`·`cross_defect`, `run_arm(..., bundles=)`, `cross_panels_of`, `arm_family_problem`, plants 시장의 `holdout` / `judge`.
- **E7 모듈과 도구** (`e9ae93c`): `validator/e7_realistic.py`(사양 틀, 설계 키, digest, 판정 (a)~(e), 결함 규칙, z4 대조, 합성 관문), `tools/measure_e7.py`, `funnel_power.E7_ARM_SEEDS` / `E7_COMBINED_SEEDS`.
- **리뷰.** 덩어리마다 `code-reviewer`가 커밋 전 diff를 보았다. 단계 2(심기): fix first → 고치고 재리뷰 ship. 단계 3(하네스): ship, should-fix 1건은 단계 4에 넣었다. 단계 4(E7): fix first(차단 1건: 합성 관문에 E2 채택분(M-ρ)이 빠져 있었다; should-fix 3건) → 고치고 재리뷰 ship. 단계 4 재리뷰의 low 4건(테스트 전제 assert, 낡은 f1b 경우, z4 행의 bar_days 대조, 라운드 n 자신의 행 sha 검사) 수정, 문서 리뷰 fix first → 런북 순서 수정.
- **고치지 않은 낮음.** ADR-085 구현 메모(E7 도구)의 "등록 전에 남은 것"과 "인접 발견"(`tools/measure_e3.py`의 오라클 문턱 일수)에 있다. 해석 11건은 등록 때 사용자 확정이 필요하다.
- **검증.** `code-p5`에서 게이트: `74c9c0f` 내용 2,852 passed(커버리지 95.55 %), `d54ac70` + `42dbc00` 내용 2,864 passed(95.58 %), `e9ae93c` 내용 2,915 passed(95.55 %), 재리뷰 low 4건 수정 뒤 2,917 passed(95.54 %).
- **병합.** main ff `87e1f60`, main 트리 게이트 2,917 passed(95.54 %), CI run 50379516941 success. 계획 닫음.

## powerplan P4b-1 (2026-12-19): 등록 전 점검 도구, 주간 복기 지표, 정보원 상수, direction_change (계획 `docs/plans/2026-12-19-powerplan-p4b1.md`)
- **사용자 결정(2026-12-19).** P4b를 나눠 B1 + 정보원 상수를 먼저(B2는 P4b-2, dashblock2는 v6 등록 전 dashboard 저장소에서). `direction_change`는 ADR-082 보강 1(자동 정지 없이 사람 재검토). 등록 점검 커버리지는 캐시 shard만, 없으면 보류.
- **범위.** 코드와 테스트, 문서만. 도구를 `qr-data`에 돌리지 않았고 등록·측정은 없다. 캠페인 identity, 설정 해시, `validator/`, `campaign_runner.py`, 측정 도구는 바뀌지 않았다.
- **코드.** `brain/sources.py`(새), `brain/decisions.py`(닫힘 네 상태, `review`), `tools/run_campaign.py`(틱 끝 방향 전환), `search/preregistration.py`(새) + `tools/preregistration_check.py`(새), `tools/brain_weekly_report.py`(사용률, 정보원 닫힘, 원인 대조), 예시 `docs/examples/preregistration.example.json`. 기록: decisions.md "ADR-072 보강"과 "ADR-084 구현 메모: 등록 전 점검 도구와 정보원 상수", operations.md §32.
- **리뷰.** `code-reviewer` fix first(should-fix 2: C3가 `cross_span="evaluation"`을 무시, A3가 캠페인 ridge 설정을 대조하지 않음; low 3) → 고침(N 상한 지적 1건은 리뷰어가 철회: `pooled_n`에 +2가 이미 있음) → 재리뷰 fix first(새 회귀: 닫힌 시각 질의가 교차 fold `:x`를 버림) → 고침(실패 먼저 확인) → ship. 문서 리뷰 ship(문구 3건 반영: 등록 점검 출력 범위, 주간 복기 출력, 종료 코드 1).
- **검증.** `code-p4b` 게이트: 리뷰 수정 전 내용 exit 0(수 미기록), 최종 내용 2,995 passed(커버리지 95.59 %).
- **병합.** main ff `d3a055c`, main 트리 게이트 2,995 passed(95.59 %), CI run 50428857347 success. 계획 닫음.

## powerplan P4b-2 (2026-12-19): 코드 묶음 B2 — 시장 수준 열 장치, ⑤ 계열, 하네스 시장 신호, ⑤ 측정 도구 (계획 `docs/plans/2026-12-19-powerplan-p4b2.md`)
- **사용자 결정(2026-12-19).**
  - 결함 유형 코드는 따로 P4b-3으로 한다.
  - 개정 1: ⑤ 격자를 "z 60, 베타 30/60 (권장)"으로 정했다. 처음 계획의 z 90·베타 60/90은 v5 워밍업 한도 때문에 S0에서 전부 거부됐다. 실데이터를 보기 전의 결정이다. z는 55로 맞췄다(k 30 + 60 = 90이 경계에 걸림).
  - 개정 1에서 `strategy/spec.py`를 범위에 넣었다.
  - 구현 중 코디네이터 결정: 평활 축을 {0, 3}으로 줄였다(`low_vol`의 6·12가 워밍업 한도를 넘음). 승인된 계획의 "격자의 모든 점이 S0 통과"를 지키기 위해서다.
- **범위.** 코드, 테스트, 문서만이다. `qr-data`를 읽지도 쓰지도 않았고, 등록·측정은 없다. `validator/process.py`·`verdict.py`·`store.py`, `campaign_runner.py`, `brain/`, 씨앗 목록은 바뀌지 않았다.
- **코드.**
  - `backtest/panel.py`: `MARKET_DATASETS`, `_join_market`, 7일 앞선 달부터 읽기.
  - `backtest/panel_store.py`: 같은 달 목록을 쓴다.
  - `search/pipeline.py`: `stablecoin_supply`.
  - `strategy/`: `xs_mean`, `beta`, `stable_beta@1d/v5`.
  - `validator/null_pipeline.py`: `market_inputs`, 모양 `stable_beta`.
  - `validator/paired_harness.py`: `Harness(market_inputs=)`, `long_closes`.
  - 새 파일: `validator/source5_recovery.py`, `tools/measure_source5.py`.
  - 기록: decisions.md "ADR-084 구현 메모: 시장 수준 열 장치와 ⑤ 계열", operations.md §33.
- **고정값.** E7의 심기 상수 digest 테스트 고정값을 갱신했다. 이 digest는 등록 전 값이다. 기존 spec 해시, v5 키 87개, 시장 입력 없는 하네스 시장, 시장 데이터셋 없는 패널 키(source hash 고정)는 그대로다.
- **리뷰.**
  - 2~3단계 `code-reviewer`: ship, 낮은 심각도 2건을 반영했다(7일 앞선 달부터 읽기, 테스트 보강).
  - 4~5단계 `code-reviewer`: ship, 결함 0건.
    - 독립으로 재계산한 것: 오라클 정렬 `stable[2:]`(이동 2에서만 0행 차이), 시장 입력 없는 하네스 고정값(main 소스로 재현), E7 고정값이 `stable_beta` 때문에만 움직였음, 판정 문턱.
    - 미확인 1건: 패널 키 고정값 `KEY_BEFORE`를 main에서 재현하지 못했다. 대신 `read_months`가 시장 데이터셋이 아니면 예전 식과 같다는 것을 코드로 확인했다.
- **CI 실패와 수정.**
  - 첫 push(`dc7f2c0`)의 CI run 50459404086이 실패했다. 실패한 테스트는 `test_the_shard_key_of_a_panel_without_market_data_is_unchanged` 하나다.
  - 원인: Windows에서 잡은 키 digest(`KEY_BEFORE`)는 테스트가 쓴 parquet 파일 크기를 해시에 넣는다. 그 크기가 플랫폼마다 달랐을 것으로 본다. 경로와 다른 입력은 플랫폼과 무관해 보이기 때문이다. 크기 차이 자체와 그 원인(fixture의 float 비트인지, parquet 인코딩인지)은 미확인이다.
  - 수정: 같은 실행 안에서 장치를 끈 키(`MARKET_DATASETS = {}`)와 켠 키를 비교하게 바꿨다. 고정 digest는 없앴다.
  - 한계: 이 비교가 못 잡는 회귀가 있다.
    - 7일 앞선 달을 시장 데이터셋이 아닌 경우에도 읽는 회귀(예전 고정값도 못 잡았다: fixture에 앞선 달 파일이 없음).
    - 시장 데이터셋이 아닌 `bulk_source` 매핑의 변경.
    - 키 identity에 필드가 추가되는 변경.
    - 첫째는 리뷰어가 main과 비교해 코드로 확인했다(7일 앞당김은 `MARKET_DATASETS`의 데이터셋에만 적용된다). 둘째는 현재 코드만 읽었고 main과 비교하지 않았다(미확인). 수정 리뷰는 ship.
- **실패 먼저.** 측정 모듈 `source5_recovery.py`는 테스트보다 먼저 써서 실패 먼저 기록이 없다. 리뷰 수정 2(음수 베타·한쪽 null 베타)는 기존 코드에서 바로 통과했다. 이 테스트들은 이미 맞는 동작을 고정한다.
- **검증.** `code-p4b2` 게이트: 3,071 passed, 커버리지 95.61 %.
- **병합.**
  - main ff `dc7f2c0`, main 트리 게이트 3,071 passed. CI run 50459404086은 실패했다(위 CI 실패).
  - 수정 `b1e28ab`: 작업 트리 게이트와 main 트리 게이트 모두 3,071 passed(95.61 %), CI run 50464681433 success.
  - 수정 뒤 게이트 한 번을 `tail`로 잘라 돌리는 실수가 있었다. 그 실행은 검증으로 세지 않았고, 포그라운드에서 그대로 다시 돌렸다.
  - 계획을 닫았다.

## powerplan P4b-3 (2026-12-19): 비용 과소 결함 팔과 측정 도구, 씨앗 91
- 계획: `docs/plans/2026-12-19-powerplan-p4b3.md`(개정 1 포함). 작업 트리는 `code-p4b3`다.
- **결정(사용자).** 결함은 비용 과소만 만들고, 펀딩 누락은 미룬다. 측정 씨앗은 91로 예약하고 코드 목록도 늘린다.
- **코드.**
  - `scaled` 표, `ArmSpec.cost_defect` / `cost_scale`, `validator/defect_cost.py`, `tools/measure_cost_defect.py`를 추가했다.
  - `REGISTERED_SEEDS`는 56..91이 됐다.
  - 등록 전 점검의 테스트와 예시 씨앗을 `[92, 93]`으로 바꿨다(개정 1).
  - 기록: `docs/decisions.md`의 "ADR-084 보강: 비용 과소 결함과 씨앗 91"과 구현 메모, `docs/operations.md` §34.
- **실패 먼저.**
  - 2단계: `cannot import name 'scaled'`가 났다.
  - 3·4단계: `cannot import name 'defect_cost'`와 `'DEFECT_COST_SEED'`가 났다. 등록 씨앗 도구 테스트 15건이 실패했다("56..90" 메시지, 91 미거부).
- **확인.**
  - 새 테스트와 바꾼 테스트: 107 passed.
  - 기존 고정 묶음(e1 / e2 / e3 / e7 / f1b / source5 / paired_harness / funnel_power / backtest cost): 409 passed. 설정과 digest 테스트는 손대지 않았다.
  - 등록 전 점검 테스트: 36 passed.
- **한계.**
  - 수수료는 줄지 않는다.
  - 등록 도구의 help에는 "56..90" 문구가 남았다.
  - `Source5Spec`과 E7 spec은 결함 팔을 막지 않는다(등록 때 확인).
  - 등록, 측정, 실데이터 실행은 하지 않았다.
- **리뷰.** `code-reviewer` ship이었다. 문서 지적 2건을 고쳤고 재리뷰도 ship이었다. 고친 것은 다음 두 곳이다.
  - 도달 정의: R0일 때와 M-rho일 때를 나눠 적었다.
  - CLAUDE.md 실패 경로 씨앗 문구: 92 이상으로 바꿨다.
- **병합.**
  - 작업 트리 게이트와 main 게이트 모두 3,135 passed, 커버리지 95.62 %였다.
  - main ff `12fa665`, CI run 50473040390 success.
  - 작업 트리 게이트 한 번은 메시지 때문에 백그라운드로 넘어가 검증으로 세지 않았다. 포그라운드에서 다시 돌렸다.
  - 계획을 닫았다.

## migrate M1 (2026-12-20): 리눅스로 이전, E1 재시작 준비 (계획 `docs/plans/2026-12-20-migrate-linux.md`)
- **대상.** `csh@192.168.200.145`, Fedora 45. 리눅스 쪽 경로는 `/home/csh/dev`다. Docker나 쿠버네티스는 쓰지 않고 uv로 직접 설치한다.
- **옮긴 것.**
  - 저장소(`.git` 포함): code, dashboard, vault, tools, memo-board, `_wt/claude-config`.
  - `~/.claude` 보관본: `~/dev/_migrate/claude-home`. 켜는 것은 M3에서 한다.
  - 보관 tar.gz 10개: `~/dev/archive`.
  - qr-data와 qr-backup: 3,230개 단위, 실패 0, 약 8.7시간. Wi-Fi끼리라 3.5~5 MB/s였다.
- **버린 것(옮기지 않음, 이 PC에서는 지우지 않음).**
  - 작업 트리 23개. 모두 main 안에 있고 수정이 없었다.
  - 가상환경과 수집기 환경 4개.
  - 캐시와 시험 잔여물.
- **확인.**
  - 저장소마다 HEAD와 fsck가 같았다. Windows `autocrlf`로 CRLF였던 파일은 LF로 다시 체크아웃했고, 내용 차이는 없었다.
  - 파일 목록을 비교했다. 복사 시작 전 파일 173,807개 가운데 빠지거나 크기가 다른 것은 0개였다. 차이는 모두 복사 뒤 수집기가 쓰거나 정리한 파일이다(D0 `_parts`, raw, lake 최신 파일). 이 차이분은 M2 전환 때 맞춘다.
  - sha256이 같았다: research.db, validator.db, validator-trials.db, `run/funnel-power-m4v21.setup.json`(`70a0df42…`). catalog.db는 복사 뒤 11:03에 Windows에서 바뀌었다.
  - 리눅스의 catalog.db와 research.db는 `integrity_check` ok였다.
  - 리눅스 게이트: 3,135 passed, 커버리지 95.53 %, 4분 58초. 출력은 `tail`로 줄여 봤다.
  - 고정 트리 `code-e1`: `3fab4ff`, 변경 없음, 등록 문서 sha `897eca7d…`.
- **결과 전 기록.** ADR-083 보강 5(E1 실행 환경 변경), operations §28 리눅스 명령, environment ENV-2026.12.20-linux.
- **고친 환경.** 리눅스 시계가 RTC를 지역 시간으로 읽고 NTP가 꺼져 9시간 틀려 있었다. 사용자가 `timedatectl`로 고쳤다.

## migrate M2 (2026-12-20): 수집기와 Windows 전용 코드를 리눅스로 (계획 `docs/plans/2026-12-20-migrate-m2.md`)
- **코드** (`527b8e7`, CI 50594993446):
  - `paths.py`의 기본 경로가 `DATA_ROOT`와 `QR_SECRETS_DIR`을 따른다.
  - 리눅스 `memory_sample`은 `/proc`를 읽는다.
  - 부팅 이후 시간은 `CLOCK_BOOTTIME`을 쓴다.
  - `lower_priority`는 `nice 10`이다.
  - Windows 분기는 그대로 두었다.
- **배포** (`fc9d13a`, CI 50600075204):
  - `deploy/systemd/`의 유닛 10개
  - `tools/build_runtime_env.sh`
  - `tools/install_systemd_units.sh`
  - `tools/collection_gap.py`
  - 리뷰는 3회 했다. low 3건은 후속 과제로 남겼다: PID 재사용, 다른 사용자 PID의 EPERM, 검사 중 잠금 파일이 사라지는 경우.
- **가동:**
  - linger를 켰다.
  - 실행 환경 2개를 `fc9d13a`에서 빌드했다.
  - 시험 가동(컷오버 18:48:30 KST): D0 6종이 모두 성공했고, supervisor는 10분 동안 재시작 0회, 경고 0건이었다.
  - 상시 가동은 19:04에 시작했다. 1시간 점검(20:04)에서 실패 유닛 0개, 재시작 0회, D0 로그는 info 195줄이고 경고는 없었다. raw와 D0 모두 계속 쌓이고 있다.
  - 1d 작업의 TONUSDT `constituents_failed` 경고는 Windows에서도 12-18부터 나던 것이다.
- **공백:** `docs/measurements/2026-12-20-m2-collection-gap.md`. T0 실시간은 약 9.9~10.2 h, D0와 시간 단위 데이터셋은 15.8~17.5 h다. Windows 중지 시각은 받지 못했다.
- **환경:** root PATH에 `uv`, `ruff`, `python` 링크를 두었다(`/root/.local/bin`). 세 저장소의 게이트를 선언된 그대로 돌리기 위해서다.

## powerplan P2c (2026-12-20~): E1 리눅스 재등록과 측정 (계획 `docs/plans/2026-12-20-powerplan-p2c.md`, ADR-083 보강 6)
- **재등록 전 점검:**
  - `785142e`에서 `digest(E1)`은 `753d2b78…`이고, 설정 파일 sha는 `70a0df42…`다. 둘 다 등록 문서와 같다.
  - 여유 메모리는 수집기가 함께 도는 상태에서 4,032 MB였다.
- **데이터 정리(csh, 읽지 않음):**
  - `3fab4ff`로 실패한 출력 → `run/e1-f1b-r0-linux-3fab4ff/`
  - Windows 시험 → `run/e1-f1b-r0-trial-win/`
- **리눅스 시험**(씨앗 9, 키 2개씩):
  - 네 부분 모두 exit 0이었다.
  - 키당 시간은 19~48초였다. Windows 시험의 1/4~1/7이다.
  - 최대 439 MB, 여유 메모리 최소 3,783 MB였다.
  - 예상은 25시간, 멈춤 기준은 38시간이다.
- **재등록:** 등록 문서 8절과 `REGISTRATION_SHA256["e1"]`(`e8e70675…`, 옛 `897eca7d…`).
- **본 측정**(2026-12-20 23:57 ~ 12-21 15:34 KST, 유닛 `qr-e1-measure`):
  - 신호 258 / neutral 888 / bootstrap 888행, 설계 키 2,034개가 다 찼다.
  - 벽시계 56,215초(약 15.6시간). 프로세스 최대 444 MB, 여유 메모리 최소 3,077 MB. 메모리 정지는 없었다.
- **판정**(`--report`, 12-21): **아니오**(잠정, E3까지). (a) 불충족(bootstrap 팔 B R0 8/888, 한도 3), (b) 충족(A 10 / B 45, 이득 +0.1357), (c) 충족.
  - 기록: `docs/measurements/2026-12-21-e1-verdict.md`, ADR-083 보강 4.
  - F1b(A1)는 채택하지 않고 E7의 A1 팔을 뺀다. 다음은 E3다.
  - `result-verifier` 재계수: 모든 수치와 판정이 일치했다(불일치 0건).
- **계획 닫음**(2026-12-21): P2(`2026-12-18-powerplan-p2.md`)는 7~11단계를 P2c가 수행했고, P2b(`2026-12-19-powerplan-p2b.md`)는 P2c의 리눅스 재등록이 대신했다. 둘 다 `done`으로 닫았고, P2c도 닫았다.

## ssdremove (2026-12-21): SSD 온도 감시 장치 제거 (계획 `docs/plans/2026-12-21-ssdremove.md`, ADR-012 폐지)
- **제거:** `capture/thermal.py`, 수집기·연구·도구의 온도 관문, 모니터의 `ssd_monitor`·`ssd_temp` 점검, Windows 감시 스크립트 2개, `tests/capture/test_thermal.py`.
- **테스트:** 모니터와 연구 관문 테스트를 새 동작으로 바꿨다(SSD 상태 파일이 있어도 막지 않고, 없어도 경보가 없다). `test_klines_download`의 정지 테스트는 지우지 않고 일반 관문 정지 테스트로 이름과 사유 문자열만 바꿨다(계획은 삭제였으나 정지 경로의 검증을 남기려고).
- **문서:** operations OPS-002 폐지 표시, decisions "ADR-012 폐지".
- **수집기 재시작**(2026-12-21 18:10:15~18:10:25 KST, 사용자 승인): `qr-collector-supervisor`를 재시작해 새 모니터 코드를 실었다. 실시간 수집 공백은 약 10초다. 첫 모니터 점검(18:11:56)에서 `ssd_monitor` incident가 닫혔고, 열린 incident는 0건이다. 계획을 닫았다.

## e3reg (2026-12-21): E3 등록과 측정 (계획 `docs/plans/2026-12-21-e3reg.md`, ADR-083 보강 7)
- **등록 전 점검:** main `4933802` 깨끗함, 설정 파일 sha `70a0df42…`(E1과 같음), 기존 E3 행 없음, 여유 메모리 3,296 MB.
- **시험 실행**(씨앗 9, 18:31~18:33 KST): 신호 짝 19.1 / 20.1 / 22.6 / 32.3초, 귀무 배치 12.2 / 14.7초, 최대 메모리 422 MB, 여유 메모리 최소 3,091 MB, 확인 구간 450일. 예상 약 5~10시간.
- **등록:** 후보_v1 = 50, 등록 문서 `docs/measurements/2026-12-21-e3-registration.md`, 설정 digest `11eb1d51…`, 고정 트리 `/home/csh/dev/auto/code-e3`.
- **정밀도 진술:** 팔 C 후보가 45 근처이면 S는 구간을 가르지 못한다. 비용 몫의 본 기록은 keep 분해다.
- **코드 리뷰(등록 diff) 지적 3건을 고쳤다:** (1) keep 시간 기준을 재지 않고 "넘지 않았다"고 적은 것 → 씨앗 9로 켠 20짝·끈 20짝을 실제로 쟀다(합 +44 %, slow_reversion +56 %, cross +36 %). (2) "E1 뒤에 정한 것 다섯 가지"에 읽는 순위(S 참고, keep 본 기록)가 빠진 것 → 여섯째로 넣고, S 구간의 결정 3 귀결은 keep과 무관하게 적용한다고 3절에 고정했다. (3) 5절 "경계에서 반반"을 후보_C 35 이하로 한정했다. 등록 문서 sha는 `d181f70c…`다.
- **측정**(2026-12-21 19:47 ~ 2026-12-22 01:01 KST, 약 5시간 14분): 신호 258짝 평균 25.0초, 귀무 888배치 평균 13.5초, 최대 메모리 437 MB, 여유 메모리 최소 3,461 MB, 메모리 정지 0회. 00:17:57에 비정상 재부팅(원인 미확인, 커널 7.2.11 → 7.3.9)으로 귀무 714 / 888에서 끊겼고 00:19:46에 같은 명령으로 재개했다. 끊기기 전 행은 온전했다.
- **결과**(기록 `docs/measurements/2026-12-22-e3-record.md`, ADR-083 보강 8): R0 후보 팔 C 51 / 팔 P 51, 후보_v1 50이라 비용 몫 S는 판정 불가(혼합으로 기록). keep 분해의 L 대비 몫은 S3 잡음 선택 0.70, 표현 0.29, 비용 0.09, 잔차 선택 −0.08. 귀무 R0 거짓 후보 0 / 0. E1의 "잠정"이 풀려 판정은 "아니오"다.
- **검증:** `result-verifier` 독립 재계수 불일치 0. 1,146행 모두 `code_sha` `850e0c6`, 등록 sha·digest 등록값, 설정 파일 sha와 고정 트리 그대로.
- **측정 뒤 알게 된 것:** 측정 도구의 `POLARS_MAX_THREADS` 설정이 Polars 로드 뒤라 효과가 없었다(8스레드로 돌았다). 시험 3짝에서 2스레드와 8스레드의 행은 시간·메모리 말고 같았다. 수정은 별도 계획으로 한다.
- **게이트의 간헐 실패:** `tests/test_jobhost.py::test_memory_sample_private_grows_with_an_allocation`이 2026-12-21~22에 세 번 떨어졌다(증가 31.6 / 41.8 MB, 기준 48 MB; 단독 실행은 매번 64.0 MB). 원인 미확인, 별도 계획에서 고친다.
- **닫음(2026-12-22):** 기록 커밋 `6f9b8fe`. 재리뷰의 낮음 2건(등록 문서 인용의 글자와 위치, E1의 8스레드는 잰 값이 아님)을 고치고 계획을 닫았다. 다음은 E2 등록이다.

## perf1 (2026-12-22): 중복 계산 제거, 스레드 제한 실효화, 전후 실측 (계획 `docs/plans/2026-12-22-perf1.md`)
- **한 것:** `prepare`의 피벗·가격 이월·정산 구간 찾기를 값과 배열 배치가 같은 빠른 형태로 바꿨다. `select_top_liquidity`를 틀 객체마다 한 번만 계산한다. `limit_polars_threads`를 만들어 아직 쓰지 않은 측정 도구 네 개(`measure_e2`, `measure_e7`, `measure_source5`, `measure_cost_defect`)에 넣었다.
- **실측**(`docs/measurements/2026-12-22-perf1-before-after.md`): 시험 12행(씨앗 9)에서 E3가 돈 방식(8스레드) 대비 앞으로의 방식(2스레드)이 벽시계 −32 %, CPU −71 %, 에너지 −50 %. 같은 스레드끼리는 벽시계 −40~44 %. 스레드 제한만으로는 에너지 −5 %였다. 최고 온도는 의미 있게 낮아지지 않았다(회별 최고 전 99~100 °C, 후 95~99 °C).
- **리뷰 뒤 고침:** 선택 캐시가 틀을 약한 참조로만 잡는다(캠페인의 "패널은 한 번에 하나"를 깨지 않게). 시각이 빈 정산은 예외로 멈춘다(예전의 행 루프도 멈췄다). 스레드 테스트의 기대값은 CPU 친화도 기준이다.
- **검증:** 전후 여덟 번의 12행이 시간·메모리·`code_sha` 말고 같다. 첫 사후 실측은 SR 끝자리가 달라 버렸다(배열 배치 차이, 고친 뒤 다시 쟀다).
- **F-030:** 게이트에서 간헐 실패하던 메모리 테스트의 원인을 찾아 고쳤다(`docs/failures.md`).
- **계획과 달라진 것:** 스레드 결함이 있는 도구는 열 개가 아니라 여섯 개였다(도구마다 확인). 그래서 고친 도구는 여덟 개가 아니라 네 개다. 도구가 풀 크기를 로그에 남기는 줄은 넣지 않았다(표준 출력 형식을 건드리지 않으려고). `backtest/run.py`는 바꿀 필요가 없었다.
- **하지 않은 것:** `measure_e3.py`·`measure_f1b_confirm.py`와 고정 트리. 엔진 벡터화, 프로세스 병렬, 팔 사이 S1 재사용. 1h 패널 실측.
- **닫음(2026-12-22):** 커밋 `e9531c3`, `e59a941`, `867bf6e`, `559c483`. 재리뷰의 낮음 1건(캐시 해제 테스트가 앞선 테스트의 잔여 항목에 흔들릴 수 있음)을 고치고 계획을 닫았다. 남긴 것: 1h 패널에서의 효과와 메모리 실측, Gotchas 정리(58줄).

## e2reg (2026-12-22)
- **Gotchas 정리:** 58줄 중 21줄을 `docs/operations.md` §36으로 글자 그대로 옮겼다(커밋 `9fca948`, CI run 50979955559).
- **ρ̄ 계산(한 번):** 0.09191609165990049. S3 466개, 54,092쌍, 제외 0. research.db는 읽기 전용으로 한 번 열었고 sha256이 전후 같다.
- **등록 전 진단:** 기존 행(m4b-off, m2-v4)을 M-ρ로 다시 셌다(독립 재계수, 공개만). 새 후보가 적다(86배치에서 5 → 8).
- **리눅스 시험(씨앗 9):** 배치당 3.7~8.6초, 최대 메모리 334~354 MB, 여유 4,099 MB 이상, Polars 2스레드 확인. 예상 약 3~5시간.
- **등록:** `docs/measurements/2026-12-22-e2-registration.md`, ADR-083 보강 9. 도구 상수 세 개(`RHO_BAR`, 두 sha256)와 테스트를 맞췄다(테스트가 먼저 실패한 뒤 통과).
- 본 측정: 2026-12-22 15:21~18:10 KST(169분), 고정 트리 `/home/csh/dev/auto/code-e2`(`22f3908`), 키 2,034개, 네 호출 exit 0, 여유 메모리 최저 4,041 MB.
- 판정 **구분 불가**(이득 0, 통과 21 / 21; 귀무 거짓 후보 2 / 2): raw N 유지, C2는 v6에 넣지 않는다. 독립 재계수 일치. 기록 `docs/measurements/2026-12-22-e2-verdict.md`, ADR-083 보강 10. 다음은 E7.

## fwdledger (2026-12-22)
- 사용자 결정: 가지를 함께 둔다(줄기 A + 전방 장부), 오류 예산은 기존 20회에서 자리 배정, 고정은 2027-03-08 전에 한 번, 모의 가지는 열지 않는다.
- 조사로 바로잡은 것: 내가 먼저 낸 검정력 표(5 %를 가지 수로만 나눔)는 현행 규칙(α/k 0.0025, 600일)과 맞지 않았다. 현행 규칙으로는 참 SR 2에서 약 0.40이다(`docs/measurements/2026-12-22-fwdledger-power.md`).
- ADR-086을 **제안**으로 적었다(코드 변경 없음). 사용자 판단이 필요한 세 가지가 남아 있다: 장부의 모든 자리가 R0를 거치지 않고 질의를 받는다는 점(리뷰가 바로잡음: 초안은 유망 후보 자리만의 문제로 적었다)과 그 범위, 문헌 항목의 SR_in, 사후 표시 항목과 자리 수.
- E2 리뷰가 남긴 문장 세 건을 고쳤다(ADR-083 보강 10의 민감도 문장, CLAUDE.md의 E7 `SPEC` 문구, operations §33·§34).

## fwdadopt (2026-12-22)
- 사용자가 ADR-086의 세 판단을 정했다(권장안을 물은 뒤 그대로 확정): 문헌 근거 조합 2자리만, SR_in은 연구 창의 한 번 실행(N에 센다), 사후 표시 가설은 올리지 않는다.
- ADR-086 보강 1로 채택과 범위를 적었다. 제안 본문은 남기고, 대체된 문장(자리 수 4, v6 유망 후보 자리와 그 순위 규칙, 사후 항목)을 보강에서 짚었다. 코드 변경 없음.
- 남는 예외를 그대로 적었다: 두 자리도 R0를 거치지 않고 질의를 받는다, 벌크 전략의 전방 단독 판정.
- 열린 것: 문헌 조합의 선정과 등록(기한 2027-03-08), 블록당 행 수 확인(여유 0일), J 블록 검증기 경로.

## e7spec (2026-12-22)
- E7 사양을 고정했다(`e7_realistic.SPEC`, digest `11dd7e49…`; "ADR-085 보강: E7 사양 고정"). 신호 4개(연 SR 0.75), 팔 5개(baseline / c1 / c1_defect / a2 / a3), 하네스 전용 묶음 `mf`, ridge alpha 10.0, 씨앗 81..85.
- 코드로 확인한 것: 묶음과 두 후보 팔을 하네스가 받아들인다(`bundle_problems` 없음, `arm_family_problem` 없음), 하네스 setup 파일의 sha256이 `70a0df42…`다.
- 등록은 하지 않았다(`REGISTRATION_SHA256`·`SETUP_SHA256` 빈 값). 다음은 시험 setup과 실행 시간 시험이다.
- 사양 커밋 `d3b5bf2`(CI run 51068805906). 시험 setup 19분 30초 / 834 MB, 실행 시간 시험 1분 45초 / 346 MB(20행). 팔 단계 추정 16~19시간.
- **시험 setup의 적합이 사양의 뜻과 어긋났다**: 함께 심은 시장에서 `xs_momentum` 오라클이 음수(weak-c0 연 SR -4.74), 나머지는 1.3~3.6. 이 사양(digest `11dd7e49…`)으로는 등록하지 않는다. 기록 `docs/measurements/2026-12-22-e7-timing-trial.md`. 다음 계획: 신호 구성과 setup 허용 폭 → 새 `SPEC` → 새 시험.
- 계획과 다른 점: 9단계와 10단계(계획 닫기)를 한 커밋으로 묶었다.

## e7fit (2026-12-23)
- 지난 기록 보충(리뷰 low 2건): `docs/measurements/2026-12-22-e7-timing-trial.md`에 표본의 출처와 확인 표본의 신호별 값, 강도 0 한계의 설명.
- `null_pipeline.calibrate_plants_each`(신호마다 자기 목표에 맞춘다; 닿지 못하거나 수렴하지 않으면 오류), `E7Spec`의 `fit` / `fit_tolerance` / `ratio_tolerance` / `zero_tolerance`, `e7_realistic.setup_fit_problems`, `tools/measure_e7.py`의 setup 거부(파일에 `problems`, exit 3)와 읽을 때의 재계산.
- `SPEC` digest `c1ff5404…`(앞의 `11dd7e49…` 대체), 예제 digest `e61e3e83…`. F1b·E3·E2의 digest 고정 테스트는 그대로 통과.
- 계획과 다른 점: 필드가 셋이 아니라 넷이다(`fit_tolerance` 0.05 추가). 첫 시험 수치로는 문제 "네 건"이 아니라 여덟 건(두 조건 x 네 신호)이 잡힌다.
- 리뷰("fix first") 반영: 걸음의 감쇠(`PLANT_EACH_DAMP` 0.5; 감쇠 없이는 반전과 모멘텀이 서로 넘겨 끝없이 진동), 사양의 걸음 상한 `fit_steps` 80(사용자 선택 A), 실패의 궤적(`PlantFitError.trace`, setup 파일의 `trace`), setup이 `PlantFitError`만 "맞출 수 없다"로 보고, 등록 호출이 고정된 setup 파일의 허용 폭도 다시 검사. 허용 폭 0.25의 근거 문장을 고쳤다(여유는 약 2.3~3 표준편차, 잡음만으로 걸릴 확률 대략 1~9 %; 사용자에게 알렸고 다른 지시가 없어 유지).
- 커밋 `c2857dc`(CI run 51167832309), 재리뷰 "ok to commit". 옛 시험 폴더는 `qr-data/run/e7-realistic-trial-11dd7e49/`로 옮겼다.
- **두 번째 시험 setup은 적합을 만들지 못해 exit 3으로 끝났다**(7분 17초, 835 MB, 아무 파일도 쓰지 않음): `funding_tilt`는 자기 강도를 시작값의 약 0.02배로 내려도 평균 z가 목표의 1.56배다. 나머지 셋은 목표의 0.05 안(`xs_momentum`은 혼자 맞춘 강도의 3.43배). 허용 폭 판정과 실행 시간 시험(10단계)은 하지 못했다. 기록 `docs/measurements/2026-12-23-e7-timing-trial-2.md`. 허용 폭·`fit_steps`·신호 구성은 바꾸지 않았다. 이 사양(digest `c1ff5404…`)으로는 등록하지 않는다. 다음: 신호 구성의 재결정(새 계획; 어느 신호가 `funding_tilt`의 오라클을 움직이는지는 미확인).
- 시험 기록 커밋 `b92559c`(CI run 51177158253). 수치는 `result-verifier`가 원자료와 대조(불일치 0), 문서 리뷰의 지적 네 건(추론 표시, 멈춤 조건, 진동 표현, 선택지 이름) 반영. 10단계(실행 시간 시험)는 setup 파일이 없어 돌리지 않았다. 계획을 닫는다.

## e7diag (2026-12-23)
- **정정.** 두 번째 시험 setup이 실패한 조건은 상관 0이 아니라 **상관 0.5**(`weak-c0.5`)다. `weak-c0`는 5걸음에 수렴한다. 실패 문구에 조건 이름이 없었고, 코드의 조건 순서만 보고 첫 조건이라고 추론했다(작성자·리뷰 둘·재검산 모두 같은 추론). 같은 입력으로 다시 재서 알았다. 커밋 `b92559c`의 메시지("at correlation 0")도 틀렸다(push된 커밋이라 고치지 않는다). 고친 곳: `docs/measurements/2026-12-23-e7-timing-trial-2.md`, `docs/decisions.md`(정정 항목 추가), `CLAUDE.md`, `docs/operations.md` §31.
- **도구.** `tools/measure_e7.py` `fit_setup`이 실패한 적합에 조건 이름과 `plant_corr`를 붙인다(문구만; 수치·setup 파일·digest는 그대로). 테스트 `test_a_failed_fit_names_its_condition`.
- **진단.** 탐침(오라클 적합만, 팔 없음; 스크립트와 출력은 `qr-data/run/e7-trial-logs/diag/`): 상관 0에서는 다른 신호가 `funding_tilt`의 오라클을 움직이지 않고, 상관 0.5에서는 섞인 기울기를 통해 움직인다. 기록 `docs/measurements/2026-12-23-e7-fit-diagnosis.md`.
- 계획 Context의 수치(+1.93 / +1.02 / +1.44 / -0.85, 모멘텀 -2.2~-2.3)는 128 시장의 앞선 탐침 값이다. 256 시장으로 다시 돌린 값(+2.09 / +0.95 / +1.55 / -0.93, 모멘텀 -2.33 / -2.41)은 다르지만 실패한 조건과 방향이 같아 멈춤 조건("Context의 수치와 어긋난다")에 해당하지 않는다고 봤다. 기록은 256 시장의 값만 적는다.
- 수치는 `result-verifier`가 탐침 출력과 대조(숫자 불일치 0; "네 기울기" 두 곳은 세 기울기로 고침: `slow_reversion`은 섞이지 않는다). 리뷰 지적 넷 반영(그 둘, 결론 2의 추론 표시, 앞 기록의 "미확인"과 선택지 "진단"에 후속 표시, 이 줄 위의 수치 차이).
- 커밋 `2efcc2a`(CI run 51203538301), 재리뷰 "ok to commit". 계획을 닫는다. 다음: 신호 구성의 결정(새 계획; 선택지는 진단 기록 4절).

## e7mix (2026-12-23)
- 계획 `docs/plans/2026-12-23-e7mix.md`(승인 2026-12-23): 신호 구성의 후보 다섯과 참고 하나를 오라클 적합으로 쟀다. 팔은 돌리지 않았다. 기준은 재기 전에 계획에 고정했다.
- 탐침 `qr-e7-mix`: exit 0, 44분 53초, 991,292 kB. K0의 걸음 23줄은 진단 탐침의 출력과 문자 단위로 같다.
- 결과(`docs/measurements/2026-12-23-e7-mix-probe.md`): 적합 가능 K1(slow_reversion, cross, funding_tilt), K2(cross, xs_momentum, funding_tilt), K3(slow_reversion, cross, premium_tilt, funding_tilt); 적합 불가 K0(지금 사양), K4(xs_short_reversal로 바꿈), R(K0에 상관 0.25).
- 기준 밖의 관찰(판정을 바꾸지 않았다): 상관 0.5에서 통과한 셋 모두 `funding_tilt`의 자기 강도가 혼자 맞춘 값의 0.03~0.09배다(실패 바닥 1/64 바로 위인 것은 K3의 0.027뿐; K1 0.063, K2 0.089). 섞인 시장에서는 펀딩 순위가 다른 기울기의 공통 부분으로도 들어가므로 "펀딩 신호가 없다"는 뜻이 아니다. `funding_tilt`의 확인 비율은 어디서나 1.17~1.19로 상한 1.25에 가깝다.
- 구성은 고르지 않았다(사용자 결정, 다음 계획).
- 재검산(`result-verifier`): 숫자 불일치 0, 표현 셋(K0 대조는 접두를 뗀 비교, `CLAUDE.md`의 "every fit"을 수렴한 셋으로 한정, 바닥 1/64의 근거는 코드). 리뷰(`code-reviewer`): "fix first" 다섯. 가장 큰 것은 첫 판의 "그 신호 자신은 거의 심기지 않았다"가 잰 것이 아니고 코드와 어긋난다는 것(틀린 해석, 사용자 보고에도 적었다가 정정). 그 밖: K4를 반례로 적기, 기준을 계획 문장 그대로 인용, 팔 표에 K4와 c1 / c1_defect / a3, 이 절의 "바닥 바로 위"를 K3로 한정. 모두 반영.
- 커밋 `873d6ea`(CI run 51248488881), 재리뷰 "ok to commit". 계획을 닫는다. 다음: 구성의 결정(새 계획). 고르기 전에 섞이지 않은 순위를 드는 오라클이 K1 / K2의 상관 0.5 시장에서 얼마를 버는지 재 볼 것을 권했다(재지 않았다).

## e7unmixed (2026-12-23)
- 계획 `docs/plans/2026-12-23-e7unmixed.md`(승인 2026-12-23): K1 / K2의 두 조건 시장에서 섞이지 않은 자기 기울기를 드는 오라클의 z를 쟀다. 팔은 돌리지 않았다. 읽는 법은 재기 전에 계획에 고정했고 합격 기준은 없다.
- 탐침 `qr-e7-unmixed`: exit 0, 16분 3초, 849,092 kB. 대조 셋 모두 맞다: 적합 줄과 섞인 확인 줄이 `mix.stdout`과 같고, 상관 0에서 두 오라클이 같다.
- 결과(`docs/measurements/2026-12-23-e7-unmixed-oracle.md`, 평균 z / 목표 z): 상관 0.5에서 섞이지 않은 funding_tilt는 K1 0.80, K2 0.67; K2의 xs_momentum 0.67, cross 0.97; K1의 cross 1.06, slow_reversion 0.94. K1에서 심지 않은 xs_momentum의 오라클은 -2.21(상관 0) / -2.03(상관 0.5)이고 묶음 "mf"의 기준은 -1.24 / -1.27이다. K2에서 심지 않은 slow_reversion은 -0.03 / 0.01이다.
- 구성은 고르지 않았다(사용자 결정, 다음 계획).
- 재검산(`result-verifier`): 숫자 불일치 0. 리뷰(`code-reviewer`): 방법과 측정에 결함 없음, "fix first" 문구 넷(구성 탐침 후속 줄의 "보다 나쁘다"에 추론 표시, 구성 탐침 5절의 틀린 인용, 묶음의 가중은 `equal`, K3를 뺀 이유에 a3 미확인). 모두 반영.
- 커밋 `7cdef48`(CI run 51295352014), 재리뷰 "ok to commit". 계획을 닫는다. 다음: 구성의 결정(새 계획). K2를 권했다(K1은 A2 묶음의 momentum 재료가 음의 신호를 읽을 수 있다: 추론).

## e7k2 (2026-12-23)
- 계획 `docs/plans/2026-12-23-e7k2.md`(승인 2026-12-23): E7 사양의 신호 구성을 K2(cross, xs_momentum, funding_tilt, 각 연 SR 0.75)로 바꿨다. 사후 선택이다(E7의 오라클 기록을 본 뒤; 팔의 결과는 보지 않았다). 결정 기록 "ADR-085 보강: E7 신호 구성 K2".
- `SPEC` digest `9b7c9201…`(앞의 `c1ff5404…` 대체). 팔·묶음·씨앗·허용 폭·판정 기준은 그대로다. 고정 사양 테스트를 먼저 고쳐 실패를 본 뒤 사양을 바꿨다. 첫 시험 setup을 다루는 테스트 셋은 그때의 네 신호 사양(`_first_spec`)으로 뜻을 지켰다.
- 대가(결정 기록에 적음): 약한 신호 조건에서 기준 팔 셋의 mean_reversion 배치는 읽을 신호가 없어 a2·a3 대 baseline의 이득이 커 보일 수 있다. 읽는 법은 등록 계획이 정한다.
- 리뷰(`code-reviewer`): 코드와 테스트는 문제 없음(네 신호를 전제하는 코드 없음, digest와 12,750 키 확인), "fix first" 문서 셋. 가장 큰 것: 대가 1이 절반만 적혀 있었다. 이득은 합친 516짝에서 재므로 c1의 이득은 low_vol 258짝에서만 날 수 있어 같은 기준 0.05가 그만큼 엄격해진다(추론). 결정 기록의 대가 1과 열린 항목에 추가. 그 밖: 본 기록의 수는 다섯, K2의 slow_reversion 값은 -0.033 / 0.015.
- 사양 커밋 `68a45b5`(CI run 51315473709), 재리뷰 "ok to commit".
- 시험 setup(`qr-e7-k2-setup`, 씨앗 9, 커밋 `68a45b5`의 깨끗한 트리): exit 0, 17분 5초, `problems` 빈 목록. weak-c0 2걸음, weak-c0.5 36걸음에 수렴. 확인 표본의 비율은 여섯 모두 1.25 안(가장 큰 것 funding_tilt 1.179 / 1.177), 강도 0 확인은 셋 모두 한계 0.156 안(가장 큰 것 0.046). 강도는 `unmixed.stdout`의 K2 값과 글자 단위로 같다(대조). 허용 폭이 사양에 든 뒤의 시험 setup 둘 가운데 처음으로 그 안에서 끝났다.
- 실행 시간 시험(`qr-e7-k2-trial`, 조건마다 20행): exit 0 둘, 벽시계 1:28.65(weak-c0) / 1:27.85(weak-c0.5), 행의 초 합 68.1 / 67.6. 팔 단계 약 12~16시간[추정]. 기록 `docs/measurements/2026-12-23-e7-timing-trial-3.md`.
- 정정: 사용자에게 먼저 보고한 두 실행 시간 시험의 벽시계와 최대 메모리가 서로 뒤바뀌어 있었다. 기록 문서의 값이 맞다(`time -v` 파일).
- 재검산(`result-verifier`): 원자료와 대조해 숫자 불일치 둘(c1과 baseline의 차이는 0.3초가 아니라 0.4초 안; funding_tilt의 표준오차를 한 번 더 나눈 식, 바른 값은 한계까지 거리가 표준오차의 1.24 / 1.31배), 표현 넷(시험 setup "셋 가운데 처음"은 허용 폭이 있는 둘 가운데 처음, stderr의 줄 수, 확인 표본 씨앗의 출처, 시간 폭이 담지 않는 것). 리뷰(`code-reviewer`): "ok to commit", 같은 둘과 시간 추정의 표현(시장 생성은 시장당이라 12시간은 하한 쪽). 모두 반영.
- 커밋 `5e6bbcd`(CI run 51341618837). 계획을 닫는다. 다음: E7 등록 계획(이득을 읽는 법의 결정, 등록 문서, sha 상수, 등록 씨앗의 setup, 고정 트리). 등록 씨앗의 setup에서 funding_tilt의 확인 비율이 1.25를 넘으면 멈춘다(폭을 넓히지 않는다).

## e7reg (2026-12-24)
- 계획 `docs/plans/2026-12-24-e7reg.md`(승인 2026-12-24): E7을 등록하고 팔 단계와 합성 관문을 재어 판정한다. 사용자 결정: 이득은 두 읽기(합친 516짝, 기준 팔이 low_vol인 258짝) 모두 통과해야 채택. 사후 결정이다(오라클 기록 여섯을 본 뒤; 팔의 결과는 보지 않았다). 결정 기록 "ADR-085 보강: E7의 이득 읽기".
- `E7Spec.gain_families`(고정 사양 `("low_vol",)`), `SPEC` digest `baea3c8f…`(앞의 `9b7c9201…` 대체). 테스트를 먼저 써서 실패를 본 뒤 구현했다. 도구의 등록 호출은 고정한 setup의 `spec_digest`와 `trial`을 확인하고, 보고서는 두 읽기를 모두 찍는다.
- 테스트를 쓰다 본 것: 작은 표본(2짝)에서는 둘째 읽기가 p 한계에 닿지 못해 미채택이다(McNemar 2 / 0은 p 0.25). 등록 크기(258짝)에서의 검정력은 등록 문서에 적는다.
- 리뷰(`code-reviewer`): "ok to commit", 막는 결함 없음(짝 거르기, "더 느슨하지 않다", 결합이라 p를 더 나누지 않는다는 서술, 새 시험이 필요 없다는 서술을 코드에서 확인). 낮은 지적 둘 반영: `power_table`의 설명에 "첫째 읽기만"을 적었고(등록 문서의 검정력은 두 읽기를 구분해 적는다), 조건을 따로 판정하는 설정과 둘째 읽기를 함께 쓰는 테스트를 더했다.
- 커밋 `f373ac4`(CI run 51396685551), 재리뷰 "ok to commit".
- 등록 setup(`qr-e7-reg-setup`, 커밋 `f373ac4`의 깨끗한 트리, 한 번): exit 0, 15분 57초, `problems` 빈 목록. weak-c0 2걸음, weak-c0.5 23걸음. 확인 표본의 비율은 여섯 모두 1.25 안(가장 먼 것 cross 1.135; funding_tilt는 1.106 / 1.037), 강도 0 확인은 셋 모두 한계 0.156 안(가장 큰 것 xs_momentum 0.088). 눈에 띄는 값: xs_momentum의 강도 0 평균이 -0.047로 표준오차의 3.0배만큼 음이다(허용 폭 안; 폭은 고치지 않았고 등록 문서에 공개). 파일 sha256 `e3795d678ad11d7d…`.
- 검정력(가정에서 계산, `run/e7-reg-logs/power.py`): c1 꼴은 low_vol 짝의 진짜 이득 0.10에서 채택 확률 0.52, 0.15에서 0.99(ADR-075의 잣대 0.8에 못 미친다: 선별 수준의 판정). a2·a3 꼴은 0.05에서 0.40~0.54, 0.075에서 0.88~0.95(가정에 따라). 80 % 최소 검출 효과는 c1 꼴 0.12, a2·a3 꼴 0.065. 귀무 관문의 통과 확률(진짜 율 0.002 / 0.0045 / 0.0099): 팔·귀무 하나 0.895 / 0.434 / 0.024, 세 팔의 합은 귀무 하나에서 0.559 / 0.020 / 0.000, 두 귀무 모두에서 0.312 / 0.0004 / 0.000. 신호 없는 절반에서만 통과가 나는 경우 첫째 읽기만이면 0.51~0.99로 채택되지만 둘 다 요구하면 0이다.
- 등록: 문서 `docs/measurements/2026-12-24-e7-registration.md`, `REGISTRATION_SHA256`, `SETUP_SHA256`, 등록 상태를 고정하는 테스트(먼저 실패를 봄). 등록 전 상태를 전제하던 테스트 둘은 그 상태를 스스로 만든다(`_unregister`).
- 등록 커밋 전 리뷰·재검산(2026-12-24): `code-reviewer` "do not commit"(등록 문서에 ADR-085 결정 3 (e)의 관문 통과 확률표와 ADR-075의 80 % 최소 검출 효과가 없었다), `result-verifier` 불일치 2건(4절의 "다른 가정에서도 0.03 안쪽" 문장이 거짓, "a2·a3는 0.05면 절반"은 기준 통과율 0에서 0.40). setup 수치와 규칙·표본 수는 모두 일치. 문서 4절·0절·3절 (d)를 고치고 표를 넣었다(`run/e7-reg-logs/power2.py`), 낡은 주석 셋과 테스트의 import 위치도 고쳤다. 기준·표본·사양은 그대로다.
- 재리뷰(2026-12-24) "do not commit": 합 관문의 문장이 귀무 하나의 값(0.02, 0.56)을 관문 전체처럼 적었다(규칙은 두 귀무 모두: 0.0004, 0.31). 0절·4절과 표(다섯째 열)를 바로잡고, ADR-075 결정 2의 문구와 "비열등 해당 없음" 한 줄을 넣었다. 기준은 그대로다.
- 등록 커밋 `4cfc2b5`(CI run 51413792088), 셋째 리뷰 "ok to commit". 고정 작업 트리 `/home/csh/dev/auto/code-e7`(`--check-only` rc 0, 깨끗함).
- 팔 단계(csh 유닛 `qr-e7-measure`, 2026-12-24 04:06:50 ~ 17:15:14 KST, 788분): 12,750행, 다섯 호출 exit 0, 재시도 0, 여유 메모리 최저 3,737 MB. 측정 중에는 줄 수와 행의 `key`·`seconds`·`peak_mb`·`free_mb`만 읽었다.
- `--report`(exit 0): **채택 없음.** (a) c1 bootstrap 거짓 후보 5 / 888(한도 3), 세 팔의 합 neutral 1 / bootstrap 6(한도 5); (b) 약한 조건 516짝에서 기준 팔과 세 후보 팔 모두 C4 통과 0, 두 읽기 모두 이득 0; 결함 팔 최종 통과 0 / 0; z 4 통과 baseline 25, c1 41, c1_defect 35, a2 0, a3 27. 합성 라운드는 규칙대로 돌리지 않았다(계획 12단계: 실행 없음).
- 재검산(`result-verifier`, 행에서 독립적으로): 보고서의 모든 수와 일치, 불일치 없음. setup 파일 sha는 따로 확인(`e3795d67…`).
- 판정 문서 `docs/measurements/2026-12-24-e7-verdict.md`, 결정 기록 "ADR-085 보강: E7 판정 — 채택 없음". C1·A2·A3는 이 측정으로는 v6에 들어가지 않는다. 다음(ADR-084 보강 2): ⑤ 하네스 측정과 비용 과소 결함 측정, 재채점과 v6 시작 조건 판정(찾는 눈 (i) 0.12; 못 채우면 실패 경로), 등록 전 점검, v6 등록; E7의 결과가 v6 설계에 뜻하는 바는 사용자 결정(새 계획).
- 판정 커밋 전 리뷰(`code-reviewer`, 2026-12-24) "fix first": 수치는 모두 일치. 해석 문장 셋을 고쳤다. (1) "바닥 효과, 이득 없음의 증거가 아니다"를 결과 전에 고정된 읽기처럼 적었으나 등록 문서에 없는 사후 해석이었고 a2·a3에는 등록 문서와 반대였다(선별 수준은 c1뿐; 등록 검정력은 기준 통과율 0을 포함하므로 a2·a3의 0 / 516은 이득 0.075 이상과 맞지 않는다): 고정된 것과 사후 해석을 나눠 적었다. (2) "다음" 줄에 비용 과소 결함 측정과 v6 시작 조건 판정(찾는 눈 (i), 실패 경로)을 넣었다. (3) "v6의 A2 묶음은 판정 대상이 아니다"를 "v6에 A2 묶음은 두지 않는다"로 바로잡았다(ADR-085 결정 3·7). (4) operations §31에 "남은 순서"와 "등록 전"이 판정 전의 서술임을 적었다. 판정과 기준은 그대로다.
- 재리뷰 "ok to commit". 판정 커밋 `83d6e0b`(CI run 51547889197). 재리뷰의 선택 지적 둘(등록 전 점검의 출처는 ADR-084 결정 6, 위 줄의 (4))을 넣고 계획을 닫는다. 합성 라운드는 실행 없음, E7은 다시 재지 않는다.

## findfloor (2026-12-24)

- 계획 `docs/plans/2026-12-24-findfloor.md`(문서만, 새 측정 없음). ADR-084 결정 1의 찾는 눈 (i)(z4 회수 ÷ 같은 문턱 오라클 ≥ 0.12)을 기존 E 행으로 계산했다.
- 조사: 현행 규칙(funnel + R0 + 잔차 선택, 보정 비용)의 z4 행 가운데 같은 배치의 오라클 기록이 있는 것은 E3 팔 C뿐이다(`c.keep.oracle_stage`). E2 팔과 E7 기준 팔은 현행 규칙이지만 오라클이 없고, E1 팔 A는 선택 SR이 raw다.
- 사용자 결정(사후 결정, 값들을 본 뒤): E3 팔 C로 판정, 나머지는 민감도로만 적는다.
- 계산(스크래치패드의 읽기 전용 스크립트): 258행 258키, 설정 값 하나씩, 회수 16, 오라클 pass 107, 비율 16 / 107 = 0.1495 → **충족**. E3 기록의 숫자와 같다. 한계까지 통과 3건.
- 민감도(판정 아님): E2 21 → 0.196, E7 기준 팔 25 → 0.234, E1 팔 A(현행 아님) 10 → 0.093.
- 재계수(`result-verifier`, 행에서 독립적으로): 판정 수·무결성·민감도의 통과 수 모두 일치, 불일치 0. 짚은 것: 회수 16 중 오라클 pass 배치는 9(그 읽기로는 9 / 107 = 0.084), 2 / 60·33 / 60의 출처를 m1a 파일에서 재현하지 못함(미확인), 끝점 범위 0.081 ~ 0.276. 셋 다 기록에 넣었다.
- 기록 `docs/measurements/2026-12-24-finding-floor.md`, 결정 기록 "ADR-084 보강: 찾는 눈 (i) 판정". 읽는 법: 글자는 충족, 개선의 근거는 아님. `docs/decisions.md`의 결정 3 커버리지 표 줄의 "(결정 5)" 오기에 표시를 넣었다.
- 리뷰(`code-reviewer`): 숫자는 모두 일치, 판정 충족은 그대로. "fix first" 네 곳을 고쳤다: 결정 5 원문의 두 절을 모두 인용(앞 절은 일어났고 뒤 절은 아님; 미채택만으로 실패 경로가 아니라는 근거 = 결정 1 (i), ADR-085 결정 7), "통과 3건"의 뜻(13 / 107 충족, 12 / 107 미충족), "유리한 읽기를 고른 것이 아니다" → 세 표본 중 가장 낮은 값, 이 기록이 시작 조건 전체의 판정이 아니라는 문장.
- 재리뷰(`code-reviewer`): "ok to commit". 커밋 `5f17ca5`, CI run 51642479207 성공. 선택 지적 5건(low, 문장 다듬기)은 반영하지 않았다. 계획을 닫는다.

## s5spec (2026-12-25)
- 계획 `docs/plans/2026-12-25-s5spec.md`(승인 2026-12-25). ⑤ 스테이블코인 정보원 측정의 사양 고정과 시험, 등록 전.
- 사양: `source5_recovery.SPEC` = 현행 규칙 한 팔(funnel / residual / calibrated, R0), digest `be83734c…`. `HARNESS_SETUP_SHA256` = `70a0df42…`(파일 sha256 대조). 테스트 먼저: `SPEC is None` 고정 테스트를 사양 값과 digest 고정으로 바꿔 실패를 본 뒤 채웠다.
- 문서: "ADR-084 보강: ⑤ 사양 고정", `docs/operations.md` §33, `CLAUDE.md`.
- 리뷰(`code-reviewer`): 사양 값·sha·테스트는 맞음, "fix first". 고친 것: "팔 이름은 digest에 들어간다"는 오기(들어가지 않는다; 코드 주석과 결정 기록 정정. 계획 본문의 같은 문장은 승인 때문에 그대로 두고 여기에 오기로 남긴다), 고정된 상수에서 시험 아닌 `setup`이 빈 루트에서 exit 3이고 아무것도 쓰지 않는다는 테스트 추가. 시험 아닌 `setup`의 코드 장벽이 파일 검사 하나로 줄었다는 것을 결정 기록에 적었다(상수 고정은 계획대로 유지; 4단계에서 `--trial`을 실행 전에 확인한다).
- 재리뷰 "ok to commit", 사양 커밋 `ae19261`, CI run 51656548043 성공. 재리뷰의 선택 지적(low) 3건은 반영하지 않았다: 새 테스트가 거절 사유까지 고정하지 않음, 계획 102행("팔 이름·상수를 … digest가 바뀐다")의 이름 부분도 같은 오기, `tools/measure_source5.py` 상수 위 주석이 docstring과 어긋남.
- 시험(씨앗 9, csh, 커밋 `ae19261`): setup exit 0, 486초, 강도 z4 0.005147 / z6 0.007811, 강도 0 평균 +0.0133(se 0.0157, 4,000회; 99 % 구간 −0.027 ~ +0.054로 ±0.2 안) → 확인 기준 둘 다 충족. z4 20행 배치당 8.6초, neutral 20행 7.9초, 프로세스 최대 359 MB, 여유 최소 4,725 MB. 등록 설계 1,969배치는 약 4.4시간[추정]. 읽은 것은 setup의 적합 값과 행의 키·초·메모리뿐이다.
- 기록 `docs/measurements/2026-12-25-source5-timing-trial.md`. 다음은 등록 계획 `s5reg`.
- 시험 기록 커밋 `bacd3cb`, CI run 51661952645 성공. 리뷰(`code-reviewer`)는 숫자를 파일과 대조해 모두 일치, "ok to commit". 그 뒤 정정 두 건: 시험 기록의 `peak_mb` 설명(RssAnon + VmSwap이 아니라 VmHWM), `CLAUDE.md` 요약에 "씨앗 9의 적합이고 등록용 setup은 씨앗 79로 다시 적합한다"는 한정. 계획을 닫는다. 다음은 등록 계획 `s5reg`.

## s5reg (2026-12-25~)
- 계획 `docs/plans/2026-12-25-s5reg.md` 승인(ExitPlanMode). 목표: ⑤ 측정을 등록하고 1,969배치를 재어 판정한다. 설계 숫자는 건드리지 않는다.
- 2~4단계: `source5_recovery.setup_fit_problems`(강도 양수·z6 > z4, 강도 0은 4,000회에 99 % 구간 ±0.2 안; 새 숫자 없음, digest `be83734c…` 그대로), 도구의 `--registered-setup` 가드, setup의 `problems` 기록과 등록 setup의 exit 3, `pinned_setup_problems`(digest·trial·씨앗 79·problems), `read_strengths`의 재계산. 테스트는 먼저 실패를 봤다(`AttributeError`, 도구 13건). 기록: "ADR-084 보강: ⑤ setup 확인과 등록 setup 가드".
- 커밋 `d7c949b`(1~4단계), CI run 51699641190 성공. 리뷰(`code-reviewer`) "ok to commit", 가벼운 지적 둘을 고쳤다: 등록 setup이 `--zero-draws 4000`이 아니면 적합 전에 exit 3(오타 하나가 한 번뿐인 등록 적합을 쓰지 않게; 테스트 먼저 실패 확인), 시험 setup 테스트가 실제 적합의 출력에 강도 타입 문제가 없음을 본다.
- 커밋 `984237f`(리뷰 지적 수정), CI run 51705068649 성공, 재리뷰 "ok to commit".
- 5단계: 등록 setup을 한 번 돌렸다(2026-12-25 11:00~11:08 KST, 커밋 `984237f`, csh, exit 0, `problems` 빈 목록). 강도 z4 0.005033 / z6 0.007690, 강도 0 평균 +0.0036(se 0.0159). 파일 sha256 `a6d08ff9…`. stdout·stderr·종료 코드는 `qr-data/run/source5-reg-logs/`.
- 6단계: 검정력 진술을 가정에서 계산했다(스크래치패드의 스크립트, `source5_recovery`의 판정 함수 사용; 독립 이항).
- 7단계: 등록 문서 `docs/measurements/2026-12-25-source5-registration.md`, `REGISTRATION_DOC`, `REGISTRATION_SHA256`, `SETUP_SHA256`, 그것을 고정하는 테스트, "ADR-084 보강: ⑤ 측정 등록".
- 등록 커밋 전 검토: `result-verifier`가 등록 문서 3·4·5절의 수치와 두 sha256을 독립적으로 다시 계산해 모두 일치(불일치 0). `code-reviewer`는 "fix first": 코드·상수·테스트·digest는 옳고, 등록 문서 0절의 공개 누락 둘(P4b-2가 정한 것, 등록 setup을 본 것과 시험의 필드 이름 목록), 요약의 수치 표기("기대 2건이면 0.80"은 p 0.002·기대 1.78건의 값), 함수 이름 귀속을 지적했다. 모두 고쳤고 s5spec 결정 기록의 같은 오류에 정정 표시를 달았다. 문서가 바뀌어 `REGISTRATION_SHA256`을 다시 고정했다.
- 재리뷰 "ok to commit". 남은 선택 지적 하나(등록 문서 0절: s5spec이 정한 적합 설정은 시험의 값이고, 등록 setup에 같은 값을 쓰는 것은 s5reg 계획이 시험 뒤에 적었다)를 커밋 전에 고치고 `REGISTRATION_SHA256`을 다시 고정했다.
- 등록 커밋 `a0de27d`, CI run 51730614682 성공, 재리뷰 "ok to commit"(지적 없음).
- 8단계: 고정 작업 트리 `/home/csh/dev/auto/code-s5`(`a0de27d`, csh, `uv sync --frozen`), `--check-only` exit 0, 트리 깨끗함.
- 9단계: 측정. csh 유닛 `qr-s5-measure`, 2026-12-25 14:25~18:53 KST(268분), 네 호출 모두 exit 0, 1,969행. 첫 시작 명령은 `systemd-run --collect=no`가 틀린 옵션이라 아무것도 시작하지 않았고, 옵션을 빼고 시작했다.
- 10단계: `--report` exit 0, "testable source: yes". `result-verifier`의 독립 재계수가 모든 수치와 일치.
- 11단계: 판정 문서 `docs/measurements/2026-12-25-source5-verdict.md`, "ADR-084 보강: ⑤ 측정 판정"(찾는 눈 (ii) 충족), runbook §33, `CLAUDE.md`. 다음은 비용 과소 결함 측정의 등록 계획(미작성).
- 판정 기록 커밋 `b390f0a`, CI run 51868386050 성공, 리뷰(`code-reviewer`, 행에서 수치를 다시 셈) "ok to commit"(지적 없음). 12단계: 사용자에게 보고하고 계획을 닫는다.

## cdspec (2026-12-26~)
- 계획 `docs/plans/2026-12-26-cdspec.md` 승인(ExitPlanMode). 목표: 비용 과소 결함 측정의 사양을 탐침으로 정하고 씨앗 9로 시험한다(등록 전).
- 2단계(탐침 전에 적는 방법): 스크립트 `/home/csh/dev/cd-probe.py`(저장소 밖, csh). `paired_harness.load_inputs` + `Harness`(등록 길이 `REGISTERED_SHAPES`)로 시장을 만든다. 후보 둘: `mean_reversion@1d/v5` × `slow_reversion`, `low_vol@1d/v5` × `cross`(`e2_effective_n.CELL_FAMILY`의 짝). 강도 = setup의 `<alpha>:4` × {0.25, 0.5, 0.75, 1.0}, 심기는 도구와 같이 `Plant(shape, strength)`(단일 plant가 같은 강도의 단일 alpha와 같은 시장을 주는지 먼저 대조한다; 다르면 멈춘다). 시장 20개: 하위 씨앗 `seed_of(9, "probe", shape, k)`, k = 0..19(강도가 달라도 같은 귀무 추첨). 기준 사양 = `signal_grid(space)`의 첫 점(`reference_struct` 구조; mean_reversion은 threshold 1.0 / window 12, low_vol은 quantile 0.6 / window 24)을 `build_point`로 만든 것 하나. 평가 구간 = 두 창(w2, w1)의 확인 구간(149일, 305일). 비용 둘: 연구 `stage_config("event", 1, ArmSpec(..., cost_defect="under").table(h))`, 검증기 `validator_run_config(1, h.table)`. 읽는 값: `sr_annualised`, `costs`, `turnover`, `trades`. (P1)(P2)의 "평균 연 SR" = 시장 20 × 창 2 = 40개 값의 평균. 비용 비 = 연구 `costs` 합 ÷ 검증기 `costs` 합. 하네스는 다른 측정과 같이 lake의 기준 일봉을 읽는다(합성 시장의 재료).
- 3단계: 탐침을 돌렸다(csh, 커밋 `673216f`의 코드, 640회 백테스트 모두 `done`, 약 4분). 단일 plant = 단일 alpha 시장(두 모양 모두 종가 일치). **(P1)을 채우는 후보가 없다**: 검증기 비용 SR의 평균이 가장 약한 강도에서도 양수(mean_reversion 0.111, low_vol 0.210)이고, 결함(스프레드·충격 1/4)이 만드는 SR 차가 연 0.11~0.15뿐이다(비용 비 0.63~0.66: 수수료와 사전값은 줄지 않는다). 계획의 멈춤 조건이라 사양 커밋과 시험은 하지 않았다. 기록 `docs/measurements/2026-12-26-cost-defect-probe.md`. 다음은 사용자 결정.
- 기록의 검토: `result-verifier`의 독립 재계수가 판정과 표의 수치를 확인했고 두 곳을 바로잡았다(백테스트 횟수 320 → 640, low_vol × 0.25의 SR 차 0.111 → 0.112). `code-reviewer`는 "ok to commit"(스크립트가 기록대로 동작함을 코드로 대조), 낮은 지적 둘(탐침은 holdout이 아니라 확인 구간에서 쟀다는 한계, 귀무 도달이 0만은 아니었다는 것)을 기록에 넣었다. 회전 열이 연구 쪽 값임도 적었다.
- 계획을 `blocked`로 세웠다(2026-12-26, 커밋 `4092d98` 뒤): 탐침의 멈춤 조건에서 멈췄고 4~6단계(사양 커밋, 시험, 배치 수 확정)는 하지 않았다. `SPEC`은 None 그대로이고 씨앗 91은 쓰지 않았다. "의심 ≥ 8"의 실데이터형 결함 요건은 **미충족인 채 열려 있다**. 결함 정의를 다시 정하는 일은 이 계획이 아니라 사용자 결정 뒤의 새 계획이다(기준·격자·`cost_scale`은 이 계획 안에서 바꾸지 않았다).

## dataval (2026-12-27~)
- 계획 `docs/plans/2026-12-27-dataval.md` 승인(ExitPlanMode). 사용자 요청: v6 전에 데이터를 자세히 검토하고 보완과 값 검토를 둘 다 한다(이 계획은 값 감사, 다음 계획 `datafix`가 보완). 계획 전의 메타데이터 검토(카탈로그·파일 이름만, 스크립트는 저장소 밖): 유니버스 v2 구성원-월 7,210 가운데 1분봉 13 / 펀딩 16이 없다, bulk 다운로드는 12월 초 이후 멈춰 있다, 등록만 되고 파일이 없는 외부 자료가 여럿이다, 백업은 같은 디스크의 12-05 / 12-21 것이 마지막이다.
- 2단계: `data/value_audit.py`(순수 건수 함수), `tools/audit_values.py`(키 = 종목-달 `bars`, 종목-창 `funding`, 창 `panel`; 상태 `run/value-audit/rows.jsonl`), 테스트 27개. 값은 읽지 않았다(연구 달 파일 일곱 개의 스키마만). 계획의 건수 목록에서 값을 보기 전에 정한 것 셋: premium 지수는 가격이 아니라 비율이라 null만 "나쁜 가격"으로 세고 급변·OHLC 순서는 세지 않는다; 펀딩의 넓은 간격에서 그 행의 `funding_interval_hours`와 같은 간격(4h → 8h 전환)은 뺀다; 패널 대조는 종가와 함께 분 수도 센다. 이탈: 검사 함수의 테스트는 먼저 썼지만(모듈이 없어 실패 확인) 도구는 테스트보다 먼저 썼다.
- 실행 전 리뷰(`code-reviewer`, 판정 "fix first")의 지적 여섯을 테스트 먼저로 고쳤다(새 테스트 7개가 먼저 실패): (1) 패널 캐시는 float32로 저장되므로 종가 대조를 float32 정밀도로 한다(그대로였으면 거의 전 행이 불일치로 세어졌다); (2) 패널 대조는 구성원 행만(1분봉은 구성원 달만 읽는다); (3) 도구는 패널 조각을 **만들지 않는다**: 캐시에 없는 조각이 하나라도 있으면 거부한다(`cached_only`). 조각을 만들면 `load_panel`이 창 다음 달(2023-01, 2026-07 = holdout 달)의 파일을 연다; (4) 펀딩 파일이 없는 구성원 달을 `missing_months`로 적는다; (5) 깨진 파일·없는 열은 키를 붙여 exit 3; (6) 정산 주기 전환으로 뺀 간격의 수(`exempt_steps`)를 따로 센다.
- 재리뷰("fix first", 남은 것 셋)를 테스트 먼저로 고쳤다: 조각은 `PanelStore.shard`를 거치지 않고 한 번 계산한 키의 메타 파일로만 읽는다(`read_cached`; 확인과 읽기 사이에 lake가 바뀌어도 조각을 만들지 않는다), 그 함수의 테스트(임시 캐시에서 재사용, lake 파일이 추가되면 만들지 않고 거부), 구성원 행이 0인 조각은 `load_universe_panel`처럼 뺀다. 그대로 둔 것: 창 다음 달에만 1분봉이 있는 종목이 있으면 실행이 거부된다(안전한 쪽).
- 커밋 `9051da6`(CI run 52073113947 성공; 세 번째 리뷰 "실행 가능", 낮은 지적 둘은 커밋 메시지에). 3단계 첫 실행(csh): 키 5,207(`bars` 4,629, `funding` 576, `panel` 2) 가운데 w1의 키를 쓰고 w2의 첫 키 `bars|0GUSDT|2025-10`에서 exit 3으로 멈췄다. 도구의 버그다: 가격 열이 없는 `metrics_5m` 프레임에서 빈 목록으로 `pl.any_horizontal`을 만들었다(5분 격자 테스트가 가격 열이 있는 프레임을 썼다). 실패하는 테스트를 먼저 쓰고 고쳤다. 상태 파일의 w1 행은 그대로 쓴다(고친 곳은 가격 열이 없는 프레임의 경로뿐이라 w1 행의 건수는 같다).
- 커밋 `ce15d89`(CI run 52075079377 성공, 고친 부분 리뷰 "지적 없음"). 실행 재개: 나머지 2,281키, 모두 5,207키. `--report` exit 0.
- 4단계: `docs/measurements/2026-12-27-value-audit.md`. 시각·가격·OHLC·거래량·펀딩 중복은 0건. **치명 후보 F1**: 상장폐지된 종목이 거래량 0·가격 고정인 봉으로 구성원에 남고 거래 가능 조건(`backtest/market.py:226`)이 이를 거르지 않는다(종일 거래량 0인 구성원-날 w1 122, w2 328, 22개 종목-달; 등록된 건수 밖의 사후 계수, 스크립트는 저장소 밖 scratch). 보통: F2(조각을 만들 때 holdout 달 파일을 연다; 값이 새는 경로는 찾지 못했다). 높음: F3(그날 1분봉이 없는데 종가가 있는 패널 행 187; 허용 간격 없는 as-of 결합), F4(폐지 종목 마지막 달의 파일 없음: 선물 8, 펀딩 10). 계획의 멈춤 조건(치명 후보)에 해당해 사용자에게 보고했고, 사용자가 기록을 마치라고 했다. 자료와 연구 경로는 고치지 않았다.
- 독립 재계산과 두 검토(2026-12-27): `result-verifier`의 스크립트(저장소 밖, 메인 세션이 읽고 csh로 실행)가 선물 1분봉의 건수, F1의 122 / 328 / 22, 괴리 167,400 / 409,759, 파일 없는 구성원-월 8 / 10, 펀딩률 초과 0 / 4를 같게 냈다. 첫 판의 "448개 4,123분"은 틀려서 450개 4,465분으로 고쳤다. `code-reviewer`(F1~F3의 코드 추적)와 `docs-drift`의 지적 열 곳도 반영했다: F1의 사이징별 차이, F2 등급(높음 → 보통), F3의 원인, 펀딩 "다섯" → "여섯", 분모 셋의 설명, 펀딩 읽기 범위, 운영 §38의 종료 동작.
- **범위 밖에서 찾은 것(이 계획에서 고치지 않는다, 감사 기록에 올린다)**: `backtest/panel.py` `load_panel`의 달 목록은 `months_between(first_bar, last_bar + timeframe + 1일)`이라 연구 창의 패널 조각을 만들 때 창 다음 달의 lake 파일을 읽는다(행은 `rows_visible`이 걸러 낸다는 것이 리뷰어의 확인; 메인 세션은 따로 검증하지 않았다). 오늘 fcal의 실행이 조각 576개를 새로 만들 때도 해당한다.

## fcal (2026-12-27~)
- 계획 `docs/plans/2026-12-27-fcal.md` 승인(ExitPlanMode). 재는 양(모양별 하루 횡단면 기울기, 월 블록 평균)과 `c`를 정하는 규칙(두 연구 창 모두 양수·t ≥ 2, 작은 쪽, 유효숫자 둘 내림, 배수로 키우지 않음)은 실데이터를 읽기 전에 계획의 글로 고정됐다.
- 2단계(실데이터를 읽지 않음): `validator/funding_coupling.py`(`matrices`, `daily_tilts`, `daily_slopes`, `window_estimate`, `round_down`, `grounded`, `fixed_c`), `tools/measure_funding_coupling.py`(dry run 기본, `--write`는 `run/funding-coupling/`에 새 파일만, 연구 창 밖은 읽기 전에 거부), 테스트 31개. 합성 시장에서 연동한 모양의 기울기는 심은 `c`의 0.97~0.99배로 돌아온다(위로 넘지 않는다: 심은 기울기는 귀무 수익을, 추정기는 심은 뒤의 가격을 읽는다). 다른 모양에는 |0.4| 이하가 묻어난다(세 모양의 순위가 서로 상관돼 있다). `null_pipeline.py`는 손대지 않았다.
- fimpl이 남긴 두 파일을 고쳤다: `docs/examples/preregistration.example.json`의 `reserved_seeds` [93, 94](예시가 등록 씨앗을 쓰지 않는다는 테스트 추가), `search/preregistration.py`의 주석 "56..92".
- 리뷰(`code-reviewer`, 실데이터를 읽기 전): 정렬·인과·읽기 범위에는 결함 없음(구간 배정은 `backtest/market.py`의 지연 0 규칙과 같다). 지적 넷을 고쳤다. (1) 추정기가 단순 수익으로 순위를 매겼다: 합성 시장의 기울기는 로그 수익을 읽고 계획은 "같은 식"이라 했으므로 로그 수익으로 고쳤다(단순·로그의 순위가 갈리는 행렬로 테스트가 먼저 실패). (2) 일봉 자료가 없어 빠진 구성원의 목록을 창별 `missing`으로 결과에 남긴다. (3) 봉인의 거부(`AppError`)와 파일 오류도 exit 3 "refused"로 끝난다. (4) 되찾는 비율의 하한을 0.93 → 0.96으로 올렸다(하루 어긋난 변이가 한 모양에서 통과했다). 기록할 한계: 유효 종목이 20개 미만인 날이 많은 달도 한 달의 가중을 받는다(계획의 규칙 그대로; 측정 문서에 달 수와 일수를 적는다). 계획의 "일봉 종가"는 실제로는 체결가(`exec_open`: 결정 시각의 1분봉 시가)다: 포지션이 실제로 버는 수익이라 코드가 맞고, 계획의 낱말이 느슨했다. 도구의 docstring은 dry run을 먼저 보이지만 계획 3단계의 실행은 `--write` 한 번이다.
- 2단계 커밋 `bead402`(게이트 3,437 passed, 95.57 %; 재리뷰 "새 결함 없음"), CI run 52057716717 success. 규칙과 추정기가 실데이터를 읽기 전에 git에 들어갔다.
- 3단계: 한 번 실행했다(csh, `--write`, 2026-12-27 04:52 UTC; 패널 조각 576개를 새로 만들어 약 7분). 결과 `qr-data/run/funding-coupling/funding-coupling-20261227T045227Z.json`. **근거 있는 모양이 없다**(w1 t 1.48 / −0.18 / 0.41; w2는 `cross` +11.2bp t 5.32, `xs_momentum` −6.0bp t −3.60, `xs_short_reversal` +3.7bp t 3.07): 계획의 멈춤 조건이다. `c`를 고정하지 않았고 규칙을 고치지 않았다.
- 재계산: `result-verifier`는 `runuser`가 가드에 거부되어 직접 실행하지 못했다(계산 스크립트만 썼다). 사용자 확인("진행") 뒤 메인 세션이 그 스크립트를 읽고 csh로 한 번 실행했고, 여섯 칸의 값·표준오차·t·달·날이 모두 같았다. 서브에이전트가 직접 돌린 재계산은 아니다.
- 4단계: 측정 문서 `docs/measurements/2026-12-27-funding-coupling.md`, ADR 보강 "펀딩 연동 계수 `c`의 근거 측정 — 근거 없음", `docs/operations.md` §34.1, `CLAUDE.md`. 남은 것: "의심 ≥ 8" 결함 요건의 처리(사용자 결정). 실행 뒤 추정기·규칙·도구는 바꾸지 않았다.
- 순서에서 벗어난 것(공개): 추정기 모듈을 테스트보다 먼저 썼다(테스트가 먼저 실패하는 것을 보지 않았다). 색인 정렬은 합성 연동을 되찾는 테스트가 고정한다.

## fimpl (2026-12-27~)
- 계획 `docs/plans/2026-12-27-fimpl.md` 승인(ExitPlanMode). 사용자 결정(세 탐침의 결과를 본 뒤): 펀딩 누락 결함의 초안을 채택한다, 씨앗 92를 새로 예약한다(91은 그대로 두고 쓰지 않는다), 연동 계수 `c`는 연구 창 안의 실제 펀딩률에서 탐침 전에 고정한다(다음 계획), 하네스 버전은 올리지 않는다.
- 계획 전의 코드 조사(`Explore`, 읽기 전용)에서 초안에 없던 것 셋: 사전값 비용 팔과 교차 S3는 단계 설정을 따로 만든다, 씨앗 92의 예약은 "92는 자유"를 단언하는 테스트 둘과 "56..91" 문구를 바꾼다, 심은 기울기는 `_planted`의 지역 변수다. 계획이 각각 다룬다(펀딩 결함은 보정 비용 funnel 팔만, 교차 S3에도 스위치, 기울기는 가격에 쓰인 값을 그대로).
- 2단계: 씨앗 92를 예약했다. 테스트 먼저(`DEFECT_FUNDING_SEED` import 실패로 실패 확인) → `funnel_power.DEFECT_FUNDING_SEED = 92`, `REGISTERED_SEEDS` 56..92, 거부 문구 "56..92", 두 도구의 docstring. 결정 5 실패 경로의 씨앗은 93 이상이 된다. 채택 보강을 `docs/decisions.md` 끝에 적었다("ADR-084 보강: 펀딩 현금흐름 누락 결함(채택)과 씨앗 92").
- 3단계: 합성 시장의 정산(`SyntheticSpec.settle_funding`)과 연동(`funding_coupling`), 연구 쪽 스위치(`RunConfig.funding`, `prepare(settle_funding=)`). 테스트 `tests/validator/test_funding_settled_market.py`(19개), `tests/backtest/test_run.py`(3개 추가). 기존 고정 테스트(합성 패널 해시, 실험 키)는 손대지 않고 통과했다. 지연 스트레스에서 기울기 보유자가 내는 연동분은 지연 없는 때의 0.904배(lag+1), 0.844배(lagx2)로 쟀다(맞추지 않음). 계획에 없던 것 하나: 실데이터 정산(가격 출처 열)에서 "omit"을 `run_backtest`가 trial 전에 거부한다(`funding_mode_problem`; 범위 안의 파일, 리스크 항목 "결함 스위치가 실데이터 경로에 새어 들어간다"의 대응).
- 4단계: 캠페인(`stage_config(funding=)`, `funding_problem`, 교차 S3까지), 하네스(`Harness(settle_funding=, funding_coupling=)`), 팔(`ArmSpec.funding_defect`), 설계(`DefectSpec.kind` / `coupling`, 씨앗 92, `run/funding-defect`), 도구. 테스트 `tests/validator/test_funding_defect_arm.py`(11개), `test_defect_cost.py`·`test_cost_defect_tool.py`·`tests/search/test_campaign_runner.py`에 추가. 비용 결함 표본 사양의 digest를 변경 전 커밋 `2796229`에서 구한 `bb5c3915…`로 고정했고 그대로다. 문서: 구현 메모(`docs/decisions.md` 끝), `docs/operations.md` §34.1, `CLAUDE.md`.
- 게이트 1회차 실패 1건: `tests/search/test_preregistration.py`의 등록 문서 픽스처가 92·93을 "새 씨앗"으로 썼다(92 예약의 직접 결과; 계획의 조사에서 놓친 곳). 픽스처를 93·94로 옮기고 92·93이 거부되는 단언을 더했다. 같은 값을 쓰는 예시 `docs/examples/preregistration.example.json`(`reserved_seeds: [92, 93]`)은 계획 범위 밖이라 고치지 않았다: 지금 그대로 점검하면 C6에서 실패한다(남은 일).
- 리뷰(2~4단계 전체를 한 번에): `code-reviewer`는 high·medium 없음(기본값 동작 변경 없음, 색인 대응 인과적, 결함의 부분 적용·실데이터 누출 없음), low 2건. `docs-drift`는 문서 7건. 반영한 것: 캠페인 수준의 사전 고정 묶음 거부 테스트 두 사례(`funding_problem`의 `prefixed` 분기, `run_batch`의 `a2.<id>` 셀), 이 파일에서 내가 지운 `## fdesign` 제목 복구, `CLAUDE.md` 두 문장(fundfix·P4b-3 항목), `docs/operations.md`의 "56..90" 두 곳, 도구 docstring의 `run:` 단락. 반영하지 않은 것: (가) 범위 밖 파일 둘(`docs/examples/preregistration.example.json`의 `reserved_seeds: [92, 93]`, `search/preregistration.py` 159행 주석 "56..90")은 사용자 결정 전이라 그대로다. (나) 펀딩 사양도 등록 문서 자리표시자가 비용 결함의 이름(`defect_cost.REGISTRATION_DOC`)이다: `SPEC`이 None이라 지금은 영향이 없고, 등록 계획이 종류별 문서 이름을 정해야 한다(남은 일).
- 순서에서 벗어난 것(공개): 3·4단계는 구현을 먼저 쓰고 테스트를 뒤에 썼다(2단계만 테스트 먼저). 단계마다 게이트·리뷰·커밋을 하지 않고 2~4단계의 편집을 마친 뒤 한 번에 돌렸다(리뷰 보고가 편집 승인을 끊기 때문). `SPEC`은 None 그대로이고 씨앗 91·92로는 아무것도 돌리지 않았다. qr-data에 쓴 것은 없다.

## fdesign (2026-12-27~)
- 계획 `docs/plans/2026-12-27-fdesign.md` 승인(ExitPlanMode). 사용자 결정(세 탐침의 결과를 본 뒤): 결정 1이 원래 허용한 다른 종류인 펀딩 현금흐름 누락 결함을 설계한다. 문서를 다시 읽어 확인한 것: ADR-084 결정 5의 실패 경로는 찾는 눈 (i)·(ii)만 다루고 결함 요건의 미충족에는 미리 정한 경로가 없다(`cdmatch` 보고의 권고 "결정 5의 실패 경로를 따른다"는 근거가 틀렸다).
- 2단계: 세 번째 탐침 기록의 낮은 등급 오류 셋을 고쳤다(회전 비교를 같은 열로: 183 → 131, 다2의 띠 약 -0.04~0, 보간 강도 × 0.84~0.87, "어떤 강도로도 불가능"을 잰 범위로 한정). 결론은 그대로다. 기록 §7에 두 검토의 결과와 정정을 적었다.
- 3~4단계: 코드를 읽기만 해 조사했고(합성 시장은 정산 가격이 없어 어느 쪽도 펀딩을 정산하지 않는다; 연구 쪽만 끄는 스위치는 없다; 지금의 `funding_tilt`는 방향이 반대다; 실제 펀딩률의 크기는 저장소 문서에 없어 미확인), 설계 초안을 `docs/decisions.md` 끝에 "ADR-084 보강(초안, 미채택): 펀딩 현금흐름 누락 결함의 설계"로 적었다. 권고안: 기존 가격 기울기(`low_vol` × `cross`)에 비례하는 항을 펀딩률에 더하고 합성 시장이 정산하게 한 뒤, 연구 쪽만 정산을 생략한다. 코드는 바꾸지 않았고 아무것도 재지 않았으며 등록한 값이 없다. 열어 둔 결정: 초안의 채택, 씨앗(91 또는 92), 연동 계수 `c`의 근거.
- 5단계: `code-reviewer`가 초안의 사실 주장을 코드와 대조했다(틀린 주장 없음: 양쪽 미정산, 손익 부호와 양쪽 다리의 지급, 합성 펀딩률 0.83bp, `funding_carry` 기각 사유, SR 차 산술의 자릿수 0.97, 탐침 기록 정정 수치의 재계수). 중간 지적 둘을 초안에 넣었다: 12-19 보강의 "새 하네스 버전"과의 관계를 열어 둔 결정에 더했고, 구현이 고정해야 할 것 셋(연동항이 펀딩 입력 열에 드러난다, 정산 구간이 지연에 따라 한 봉 움직이고 식의 색인이 정의되지 않는다, 생략 플래그에 "not_modelled"를 쓰지 않는다)을 적었다. 낮은 지적(줄 번호와 `ArmSpec.table` 이름, 산술의 가정 둘, 탐침 기록 §5의 범위 밖 이유)도 고쳤다. 고친 뒤의 문서는 커밋 전에 `code-reviewer`가 다시 봤다(모두 적용, 새 오류 없음; 이 문장은 2026-12-27 `fimpl`에서 바로잡았다).
- 6단계: 계획을 닫았다(`done`). 다음은 초안의 채택 여부와 열어 둔 결정(씨앗, `c`의 근거, 하네스 버전)에 대한 사용자 결정, 그 뒤 구현 계획이다.

## cdmatch (2026-12-26~)
- 계획 `docs/plans/2026-12-26-cdmatch.md` 승인(ExitPlanMode). 사용자 결정(두 탐침의 결과를 본 뒤): 심은 신호와 창이 맞는 사양으로 한 번 더 잰다. `cdredo` 계획은 멈춤 조건에서 `blocked`로 세웠다(4~6단계는 하지 않았다).
- 1단계(탐침 전에 적는 방법): 대리 사양의 규칙은 "계열의 `signal_grid` 가운데 창 축 값이 심은 창과 가장 가까운 점(동률이면 작은 창), 나머지 신호 축과 구조는 기준 사양 그대로"다. 심은 창은 `xs_short_reversal` 3봉, `xs_momentum` 20봉, `funding_tilt` 3결정, `premium_tilt` 1결정이고, 1d v5 격자의 창 축은 `xs_reversal` lookback 1..48, `momentum` 24 / 48 / 72, `funding_carry` 8..88, `premium_basis` 4..88이다. 그래서 규칙이 기준 사양과 다른 점을 주는 계열은 `xs_reversal`뿐이다(lookback 1 → 3). 나머지 셋은 기준 사양이 이미 최근접이라 다시 재지 않는다(격자의 최소 창이 심은 창보다 길다: 사양 선택이 아니라 격자의 한계). 스크립트 `/home/csh/dev/cd-probe3.py`(저장소 밖, csh; `cd-probe2.py`의 구조), 강도는 두 번째 탐침의 z4 값 0.003708 × {0.25, 0.5, 0.75, 1.0, 1.5, 2.0}(다시 적합하지 않는다), 씨앗 9의 같은 시장 20개 × 창 2, 단계 가 → 나 → 다1 → 다2, 기준 (P1)(P2)(P3) 그대로. 결과를 본 뒤의 세 번째 탐침이고 대상은 두 번째 탐침에서 (P3)에 가장 가까웠던 계열이다. 이 뒤에 대리 사양을 더 바꾸지 않는다.
- 2단계: 탐침을 돌렸다(csh, 커밋 `32f1bd8`의 코드, 120행, 백테스트 1,200회 모두 `done`, 약 4분; 격자점 lookback 3 / quantile 0.6 확인). **네 단계 어디에도 (P1)(P2)(P3)을 모두 채우는 강도가 없다.** 가장 가까운 것은 다2 × 0.75(연구 0.880 / 검증기 -0.155, (P3)에 0.120 모자람)이고, × 1.0은 연구 1.207이지만 검증기 +0.165다. 창이 맞으면 대리 사양은 신호를 읽는다(× 1.0의 검증기 SR -1.254 → +0.165). 후보가 없는 이유는 비용 차의 크기다(다2 − 검증기 1.02~1.08, 다1 0.86~0.91, 가·나 0.41~0.48). 계획의 멈춤 조건이라 사양 커밋과 시험은 하지 않았다(`SPEC` None, 씨앗 91 미사용). 기록 `docs/measurements/2026-12-26-cost-defect-probe-3.md`. 계획은 `blocked`로 세웠다(3~5단계는 하지 않았다). 요건은 미충족인 채 열려 있고 다음은 요건 처리의 사용자 결정이다.

## cdredo (2026-12-26~)
- 계획 `docs/plans/2026-12-26-cdredo.md` 승인(ExitPlanMode). 사용자 결정(첫 탐침 결과를 본 뒤): 비용 과소 결함의 시장을 다시 설계한다. 비용 차를 키우는 길은 가(정의 그대로, 회전 큰 계열) → 나(`cost_scale` 0.05) → 다1(수수료도 × 0.25) → 다2(둘 다 × 0.05) 순서로 고정, 약한 쪽이 먼저다. 판정 규칙·씨앗 91·검증기 쪽 비용은 그대로다.
- 2단계(탐침 전에 적는 방법): 스크립트 `/home/csh/dev/cd-probe2.py`(저장소 밖, csh; `cd-probe.py`의 구조). 짝 여섯: `xs_reversal` × `xs_short_reversal`, `funding_carry` × `funding_tilt`, `premium_basis` × `premium_tilt`, `momentum` × `xs_momentum`(새), `mean_reversion` × `slow_reversion`, `low_vol` × `cross`(옛). 강도: 옛 짝은 setup의 `<alpha>:4`, 새 짝은 `null_pipeline.calibrate_plant(shape, annual_sr_of(4, holdout_days), ...)`(⑤ setup과 같은 호출: neutral, `BLOCK_DAYS`, prefix-stable, `DAY_NS`, draws 256, iters 20, 씨앗 `seed_of(9, "calibration", shape)`)로 한 번 맞춘 값; 둘 다 × {0.25, 0.5, 0.75, 1.0, 1.5, 2.0}. 적합이 예외로 끝나는 짝은 "적합 불가"로 뺀다. 시장 20개 `seed_of(9, "probe", shape, k)`(첫 탐침과 같은 하위 씨앗), 심기 `h.markets("none", 0.0, seed, plants=(Plant(shape, strength),))`. 기준 사양 = `signal_grid(space)[0]`을 `build_point`로 만든 것, 두 창의 확인 구간. 검증기 비용 `validator_run_config(1, h.table)` 한 번, 연구 비용 넷: `stage_config("event", 1, scaled(h.table, s))`에 수수료 `CostModel().fee × f`를 `dataclasses.replace`로 넣은 것, (s, f) = 가 (0.25, 1), 나 (0.05, 1), 다1 (0.25, 0.25), 다2 (0.05, 0.05). 가는 새 짝 넷만 후보다(옛 짝의 가 = 첫 탐침의 기록; 같은 값이 다시 나오는지 대조용으로는 잰다). "평균 연 SR" = 시장 20 × 창 2 = 40개 값의 평균. 읽는 값: `sr_annualised`, `costs`, `turnover`, `trades`.
- 3단계: 탐침을 돌렸다(csh, 커밋 `6209229`의 코드, 720행, 백테스트 7,200회 모두 `done`, 약 28분; 새 짝 넷 모두 z4 적합). **네 단계 어디에도 (P1)(P2)(P3)을 모두 채우는 후보가 없다.** 가장 가까운 것은 다2의 `xs_reversal` × 2.0(연구 0.827 / 검증기 -0.758, (P3)에 0.173 모자람). 계획의 멈춤 조건이라 사양 커밋과 시험은 하지 않았다(`SPEC` None, 씨앗 91 미사용). 기록 `docs/measurements/2026-12-26-cost-defect-probe-2.md`. `result-verifier`의 독립 재계수는 불일치 없음, `code-reviewer`는 스크립트를 코드와 대조해 "ok to commit"이고 한계(새 짝의 기준 사양이 심은 신호를 약하게 읽는다; `xs_reversal`은 원래 비용에 지는 계열이다)를 기록에 넣었다. 탐침이 20분 제한을 넘겨 백그라운드로 넘어갔고 그 완료 알림으로 승인이 끊겨, 기록은 `task:cdredo`로 이어 썼다. 다음은 사용자 결정(요건의 처리).

## btfix (2026-12-27~): 죽은 봉·변동성 0·묵은 봉의 백테스트 규칙 (계획 `docs/plans/2026-12-27-btfix.md`)
- 배경: 값 감사(dataval)의 F1·F3과 그 형제(`vol_target`의 0 나눗셈, 거래량 0의 충격 비용 0). 사용자 지시(2026-12-27): 조건 완화 없이 매매까지 간다; 수정은 앞으로만 적용하고 수정 전후의 영향은 결과 전에 고정한 표본으로 잰다(research.db는 열지 않는다). 같은 날 네 갈래 조사(ADR 전체, 계획·운영 문서, 검증 통과에서 실주문까지의 코드, 탐색 공간과 자료)의 결론으로 작업 순서를 정했다: btfix → `datafix` → 매매 경로 연결 → 새 정보원 → 미시험 축과 경량 모델 → v6 등록.
- 2단계: ADR-087을 `docs/decisions.md` 끝에 등록(규칙 1~5와 영향 측정의 표본·세는 것). 구현과 측정보다 먼저 커밋한다. 이 커밋은 문서뿐이라 리뷰를 건너뛰었다(`Review-Skipped`); ADR의 문구는 3단계의 리뷰가 함께 본다.
- 2단계 커밋 `e3d5dc5`(CI run 52082964721 성공). 3단계: `tools/measure_dead_exposure.py`와 테스트. 벗어난 점 둘: 도구를 테스트 직후에 쓰면서 테스트가 먼저 실패하는 것을 실행으로 확인하지 않았다; 게이트를 한 번 `| tail`을 붙여 돌려 다시 돌렸다. 첫 리뷰 "fix first": (1) 캐시 조각은 종목별로 잘려 있어 실제 프레임이 완전 격자가 아닌데 `flags`가 완전 격자만 받아 48점이 모두 "건너뜀"으로 삼켜졌을 것이다(리뷰어가 합성 패널로 재현) → 격자에 left join, 건너뜀은 입력 열이 없을 때(`MissingInput`)뿐이고 나머지 오류는 실행을 멈춘다; 실패하는 테스트 넷을 먼저 썼다(잘린 프레임, 격자 밖·중복 행, 종단 `measure`, 삼키지 않는 `run`). (2) 세 계열 12점은 캐시 조각에 입력 열이 없어 잴 수 없다 → ADR-087 보강 1에 공개. (3) ADR의 모호한 곳 넷 → 보강 1로 측정 전에 고정(묵은 봉은 죽은 봉이 아니다, 강제 정리의 경로와 비용, "실제 패널"의 판별, `vol_target`은 표본 밖). 재리뷰 "fix first"(작은 것 둘): 도구의 죽은 칸이 보강 1의 정의보다 넓었다(이어받은 0 거래대금 봉과 봉 없는 칸을 함께 셌다) → 죽은 봉 / 묵은 봉 / 봉 없음으로 나눠 센다; 읽은 패널에 유니버스 표시가 없어 구현 뒤 확인이 성립하지 않았다 → 도구가 규칙 v2를 붙인다. 둘 다 실패하는 테스트를 먼저 썼다(7개 실패 확인).
- 3단계 커밋 `89901c5`(CI run 52090835217 성공, 세 번째 리뷰 "발견 사항 없음"). 측정을 csh로 한 번 실행(exit 0, 72점 측정 / 24점 건너뜀): 죽은 봉에 실린 몫의 최대 w1 0.163 % / w2 0.679 %, 묵은 봉 0.258 % / 0, 변동성 0 0.020 % / 0.050 %. 독립 재계산(verifier의 스크립트를 메인 세션이 읽고 csh로 실행) 72행 일치. 기록 `docs/measurements/2026-12-27-dead-exposure.md`.
- 4·5단계 구현(테스트 먼저, 실패 확인): 엔진의 강제 정리(`forced_exit_rate`, `EngineResult.forced_exits`, 두 엔진 일치를 hypothesis 300건으로), `prepare(dead_bars=)`와 `Market.dead`, 변동성 조건(세 사이징), `backtest.run` `TRADABLE_RULE` 2 / `real_panel` / 키 / `evaluation_rules()` / 지표 `forced_exits`(실제 패널에서만), `assemble(mark_stale=)`와 `bar_stale`, `STORE_VERSION` 3. 합성 시장의 고정 테스트는 그대로 통과. 계획과 달라진 것 둘, 둘 다 사용자 결정: (1) 결정 3이 모의매매 테스트 픽스처 하나를 주문 0건으로 만들어 `tests/paper/test_feed_run.py`의 변동성 창을 48로(범위 밖 편집 1건); (2) 결정 4를 "비우지 않고 표시만"으로 교체(ADR-087 보강 2: 구성원 묵은 봉 188행이 w1의 5일에 몰려 있어 null로 비우면 유니버스의 약 38 %가 1~2달 빠진다). 옛 키·규칙 문자열을 기술하던 테스트 넷을 새 규칙에 맞게 고쳤다(`test_run.py` 셋, `test_run_campaign_tool.py` 하나)와 패널 열 목록(`test_market_columns.py`).
- 6단계의 "수정 뒤 확인"은 손 패널 테스트로만 했다. 실제 w1 / w2 패널에서는 하지 못했다(미완료): 패널 코드가 바뀌어 캐시 조각 키가 모두 달라졌고 도구는 조각을 만들지 않으며, 계획의 데이터 범위도 조각 재생성을 금한다(재생성은 F2로 holdout 달 파일을 연다). `datafix`에서 F2를 고친 뒤 확인한다.
- 4·5단계 리뷰(`code-reviewer`): 커밋을 막는 결함 없음, low 4건. 반영: 조합 실행 기록의 `forced_exits` 합(테스트 먼저, `KeyError`로 실패 확인), 엔진 일치 테스트에 `entries` / `trades` 비교, ADR-087 보강 2의 리뷰 뒤 덧붙임(합성 시장 문구의 범위, 모의매매 조건, 1h / 4h 미확인), 측정 문서. 범위 밖이라 고치지 않은 것: `search/s1.py` `expected_weight`의 변동성 조건 불일치. 계획은 범위 밖 편집 1건 때문에 갱신본으로 다시 승인받았다(변경 범위에 `tests/paper/test_feed_run.py`). 기록: `docs/failures.md` F-031, `docs/operations.md` §39.
- 재리뷰(`code-reviewer`, 반영분): 막는 결함 없음, low 2건 반영(모의매매 조건 "길거나 같으면", 조합 테스트의 전제를 모든 재료로). `docs-drift`: 6건 가운데 범위 안 4건(`engines.py`·`market.py` 설명, CLAUDE.md 값 감사 항목, 도구 docstring)과 덧붙임 2건(`assemble` docstring, 운영 §38 → §39)을 반영. 범위 밖이라 남긴 2건: `brain/absence_ledger.py:45` 주석의 규칙 문자열 예시, `search/s1.py` `expected_weight` docstring(코드를 맞출지 문구만 고칠지 결정 필요). 둘은 `datafix` 범위에 넣는다.
- 4~6단계 커밋 `70adbd8`(push, CI run 52101705233 success). 마지막 수정분 재리뷰: 지적 없음. 계획 `btfix`를 닫는다. 넘긴 것(`datafix`): F2 수정 뒤 조각 재생성과 실제 자료에서의 수정 뒤 확인, 1h / 4h 죽은 봉 건수, 파일이 끝난 폐지 종목, `search/s1.py` `expected_weight`와 `brain/absence_ledger.py:45` 주석. 매매 경로 계획으로 넘긴 것: 모의매매의 죽은 봉 규칙과 변동성 창 검사.

## datafix (2026-12-27, 계획 `docs/plans/2026-12-27-datafix.md`)
- 2·3단계 구현. 달 거르기: `data/access.py` `months_in_windows`(순수 함수; 계획은 `backtest/panel.py`에 둔다고 했으나 `panel`이 `access`를 불러 순환이 되어 `access`에 뒀다)와 `PointInTime.readable_months`, `load_panel`의 읽기 넷과 `PanelStore.key`가 그것을 지난다. 테스트 셋을 먼저 써서 실패를 확인했다(holdout 달 파일이 목록·키에 들어감). 읽을 달이 하나도 없는 span은 전처럼 `SealViolationError`로 거부된다(기존 테스트가 `FileNotFoundError`로 바뀌는 것을 보고 `check_span`을 앞에 뒀다). 도구: `--build`(`build_panels`, `outside_months`). 도구 쪽 테스트 셋은 구현과 함께 썼다(먼저 실패시키지 않음). 설명 두 곳(`search/s1.py`, `brain/absence_ledger.py`).
- 2·3단계 리뷰(`code-reviewer`, 판정 "먼저 고칠 것") 반영. (1) medium: 달을 먼저 거르면서 자료별 봉인 검사가 빠지는 경우가 생겼다(그 자료의 연구 창이 구간과 겹치지 않으면 파일 0개 → 검사 없음 → 열이 전부 null). 회귀 테스트를 먼저 써서 "거부되지 않음"을 본 뒤, `load_panel`의 `readable`이 거른 달에 파일이 있으면(열지 않고 목록만) `check_span`을 부르게 했다: 거부 조건은 거르기 전과 같다. (2) 도구의 달 검사를 도구 자신의 창으로도 한 번 더 한다(카탈로그 창이 계획의 읽기 범위보다 넓어도 잡힌다), `WINDOWS`가 `run_campaign.py`·`audit_values.py`와 같음을 테스트로 묶었다. (3) "거르기 전과 값이 같다"를 직접 보는 테스트(네 자료와 index 가격 경로, 5m / 1h; 거르지 않는 `PointInTime` 하위 클래스와 프레임·정산이 같다)를 더했다.
- 재리뷰(판정 ship, low 1건) 반영: index 가격 경로에 같은 잔여가 있었다(index의 연구 창이 구간을 벗어나면 파일 목록이 비어 봉인 검사에 닿지 않고 정산가가 선물 시가로 대체됨). 회귀 테스트를 먼저 써서 "거부되지 않음"을 본 뒤, 정산에 index가 필요하면 파일 목록이 비어도 `readable(INDEX, ...)`을 지나게 했다. 조각을 만들기 전에 넣었다(패널 코드가 바뀌면 조각 키가 바뀐다).
- 3단계 커밋 `98637f2`(세 번째 재리뷰 ship, CI run 52112929734 success). 4단계: csh로 `--build --write` 한 번(exit 0, 약 9분), 조각 w1 153 / w2 423 생성, 72행 모두 죽은 봉 몫 0·거래 가능한 죽은 칸 0·변동성 0 몫 0, 창 밖 달 0. `result-verifier`의 재계산 스크립트(`/tmp/claude-0/s/696960800938/scratchpad/recount/recount_dead_exposure.py`)를 메인 세션이 읽고 csh로 실행: `MATCH`. 5단계: 기록(측정 문서, 값 감사 F2, F-032, ADR-087 보강 3, 운영 §38·§39, CLAUDE.md).
- `docs-drift` 6건 가운데 범위 안 5건 반영(운영 §38의 모순된 괄호, §39 제목·사용법, CLAUDE.md의 F2 시제와 보강 번호, 측정 문서의 담당 계획과 확인 실행 위치, 보강 3의 "남은 것"에 한 구절). 범위 밖 1건은 그대로 둠: `tools/audit_values.py` `cached_only` docstring이 조각을 만들지 않는 이유를 옛 동작(창 다음 달을 읽는다)으로 적는다(거부 동작은 맞다) → 계획 `datafill`의 범위에 넣는다. 6단계: 계획 닫음. 계획과 달라진 것: `months_in_windows`의 위치(`data/access.py`), 도구 쪽 첫 테스트 셋은 구현과 함께 씀, 5단계와 6단계의 편집을 한 번의 게이트로 검증하고 커밋만 둘로 나눔.

## datafill (2026-12-27, 계획 `docs/plans/2026-12-27-datafill.md`)
- 정정(`datafix`의 마지막 줄): "커밋만 둘로 나눔"은 틀렸다. 5단계와 6단계는 한 커밋 `15adefb`(CI run 52118262006)다. 그 커밋은 `Review-Skipped` 트레일러로 올렸고 뒤에 `code-reviewer`가 봤다(ship, low 4건: 이 계획 2단계에서 반영).
- 계획 전 조사: F4의 "빠진 마지막 달" 가운데 LUNA·ANC 2022-06, DODO 2022-06, KEEP 2022-03은 원천(data.binance.vision S3 목록)에도 월별·일별 파일이 없다(LUNA·ANC 일별 마지막 2022-05-13, DODO 2022-05-27, KEEP 월별 마지막 2022-02). 다운로드 누락이 아니라 구성원 자격이 폐지 뒤의 달까지 이어진 것으로 본다(나머지는 5단계에서 대조).
- 2단계: 기록 정정 4건(이 줄, 측정 문서의 덧붙임 둘, F-032 증상의 근거 표현), `tools/audit_values.py` `cached_only` docstring, 재계산 스크립트를 `qr-data/run/dead-exposure/recount_dead_exposure.py`로 보존(sha256 `422fcff1…`).
- 3·4단계 구현. `data/missing_months.py`(순수: `member_months`, `source_periods`, `classify`, `source_summary`; 테스트를 먼저 써서 모듈 없음으로 실패를 봤다), `tools/reconcile_missing_months.py`(lake는 파일 이름만, 원천은 S3 목록만; 목록 실패는 exit 3), `data/value_audit.py` `dead_bar_counts`(테스트 먼저, 함수 없음으로 실패 확인), `tools/count_dead_bars.py`(상태 `run/dead-bars/rows.jsonl`, 완료는 계획의 키로 판정). 두 도구의 테스트는 도구와 같은 호출에서 썼다(먼저 실패시키지 않음). 계획과 달라진 것: `dead_bar_counts`는 봉의 시작 시각 목록과 마지막 거래 봉을 돌려주고, "살아 있는 종목의 빈 봉 / 폐지 꼬리"는 도구의 요약이 종목 전체를 보고 가른다; 거래대금 값이 없는 봉은 죽은 봉으로 세지 않고 따로 센다(`unknown_bars`).
- 리뷰 1(`code-reviewer`, fix first, 치명·높음 없음) 반영. 테스트 8개를 먼저 추가해 실패를 봤다. (1) 죽은 봉 요약의 마지막 거래 봉을 (종목, 창) 단위로(다른 창에서 같은 이름이 다시 거래돼도 꼬리는 꼬리). (2) `source_absent` 행에 이유 `absent`(`after_last` / `before_first` / `gap_inside` / `no_listing`)와 `source_first_month`, 요약 `absent_counts`; lake에 파일이 있는 종목의 목록이 비면 거부. (3) 상태 파일의 잘린 마지막 줄은 버리고 다시 읽는다(`whole_lines`, `drop_cut_line`). (4) 대조 결과는 저장에 실패해도 출력한다(exit 3). 그 밖에 `--limit` 1 미만 거부, 상태 행에 읽은 파일 이름, 빠졌던 테스트(창 거부 둘, 잠금 exit 2, `unknown_bars`). 고치지 않은 것(범위 밖): `bulk/s3.py:30`은 .zip이 없는 잘린 목록 페이지에서 IndexError가 날 수 있다.
- 리뷰 2(수정분 재리뷰, fix first, 중간 2·낮음 2) 반영. 테스트 먼저(6개 실패 확인). (1) `after_last`는 그 자료의 목록 끝 이후일 뿐이므로, 행에 `contract_last`(선물 1분봉의 월별·일별 목록이 닿는 마지막 달)와 `after_contract`를 싣고 요약 `contract_counts`(`after_contract` / `contract_listed` / `unknown`)를 낸다: "계약이 없던 달"은 `after_contract`일 때만 쓴다. 목록 요청은 prefix당 한 번(캐시). (2) lake에 파일이 있는 종목의 빈 목록은 예외가 아니라 분류 `listing_contradiction`으로 기록하고 끝까지 돈 뒤 출력하고 exit 3(저장하지 않음). (3) 상태 파일은 바이트에서 마지막 줄바꿈까지 자른 뒤 디코드(여러 바이트 문자 중간에서 잘린 줄). (4) 행의 `source_first` / `source_last`는 분류가 쓴 범위(월별 + 일별의 달) 그대로(`covered_span`). 저장 없는 사전 실행(2026-12-27, 수정 (1)~(4) 전의 코드): 빠진 구성원-월 41(선물 8, 펀딩 10, mark 7, index 7, premium 9), `monthly_available` 0, `daily_only` 0.
- 리뷰 3(ship, 낮음 3) 뒤 커밋 `520eb15`(CI run 52151756093 success). 낮은 지적 3건은 그 뒤에 반영(테스트 먼저, 2개 실패 확인): `contract_listed`는 선물 목록의 처음과 끝 사이일 때만(행에 `contract_first`), 선물 목록이 참조로만 읽힐 때의 빈 목록도 모순으로 기록, `unknown` 분기의 단언.
- 5단계(csh): 대조 `--write` 두 번(첫 저장본 `reconcile-20261227T182808Z.json`, 행 필드를 더한 뒤 `reconcile-20261227T185158Z.json`; 분류는 같다), **받을 파일 0건이라 내려받기와 조각 재생성은 하지 않았다**(계획의 그 두 동작은 할 일이 없었다), 죽은 봉 세기 38초. 독립 재계산(`result-verifier`가 스크립트만 씀, 메인 세션이 읽고 csh로 실행) 76칸 일치. 계획 전 조사와 어긋난 점: "폐지 다음 달" 한 가지가 아니라 세 묶음(15 / 5 / 21)이었다.
- 6단계: 기록 `docs/measurements/2026-12-27-datafill.md`, 값 감사 F4의 고친 서술, F-033, ADR-087 보강 4(선택지만), 운영 문서 §40, CLAUDE.md.
- 마지막 검토 둘 반영. `code-reviewer`(ship, 코드 결함 없음, 문서 낮음 5): F-033의 원인 문구(5건 = 펀딩 4 + premium 1, 일별 목록 유무가 아니라 그 자료의 목록이 선물 목록보다 먼저 끝난 것), 저장본을 쓴 코드의 출처, "v6 등록 전에 정한다"를 제안으로 낮춤(시작 조건이 아니다), 손익 문장을 추론으로 한정, "몫이 같다"를 "거의 같다"로. `docs-drift` 9건: 운영 §40의 `bulk_extras.py`에 빠진 `--universe`(그대로는 실행되지 않았다), CLAUDE.md의 btfix·dataval 항목, 죽은 봉 측정 문서 두 곳과 F-031 "남은 것"의 덧붙임, 두 도구의 docstring, 운영 §38, 보강 4 구현 메모. 테스트 한 줄(`refused`가 없음을 단언). 계획 파일의 사실 차이(본문은 고정): 받은 파일 0건, 조각 재생성 없음, 죽은 봉 세기는 7분이 아니라 38초.
- 닫음(2026-12-28). 6단계의 내용은 커밋 `5cdd7bf`(CI run 52158945960 통과; 재리뷰 지적 없음). 계획과 달라진 것: 받은 파일 0건, 조각 재생성 없음. 남긴 결정: 구성원 자격의 선택지 (가)/(나)/(다)(ADR-087 보강 4), 벌크 수집의 상시 재개, `bulk/s3.py` `listing`의 IndexError. 다음은 매매 경로 연결 계획.

## tradepath1 (2026-12-28, 계획 `docs/plans/2026-12-28-tradepath1.md`; 매매 경로 네 계획 중 첫째)
- 계획 전 조사(Explore + 코드 확인): validator 통과와 모의매매 사이에 빠진 것 11가지. 사용자 결정 "전체를 지금", 네 계획(`tradepath1`~`4`)으로 나눔.
- 2~5단계 구현(테스트 먼저, 실패 확인): 통과의 lifecycle 기록과 대조, `paper/support.py`와 `tradable`, `tools/paper_policy.py`, `qr-paper.service`와 환경 종류 `paper`, `--expect-paper`.
- **계획과 다른 점.** (1) 계획 Context의 "조합 전략이 자리표시 신호로 거래된다"는 틀렸다(주문 0건, 조용한 `Paper` 승격이 실제 결함: F-034). 테스트 이름과 이유 문구는 사실대로 썼다. (2) 열 판정은 `search.precheck.data_columns`를 재사용하지 않고 같은 식을 `paper/support.py`에 뒀다(모의매매 프로세스가 탐색 패키지를 불러오지 않게). (3) `reconcile_passes`는 `process_pending`의 시작이 아니라 게이트 검사·예산 확인 뒤에서 부른다(검사 통과 전에는 아무것도 쓰지 않는다는 성질을 지킨다).
- 리뷰 둘(`code-reviewer` fix first: 중간 1·낮음 2; `security-auditor` 수정 후 통과: 중간 1·낮음 5) 반영. 테스트 12개를 먼저 추가해 실패를 봤다. 내용은 F-034 "수정 중에 만든 결함". `Restart=on-failure`에서 SIGINT가 정상 종료인 것은 이 서버의 `systemd.service` 매뉴얼로 확인했다. 넘긴 것: `Limits`의 유한값 검사(범위 밖 파일), 재시작 뒤의 정책 롤백 → `tradepath4`.
- 6단계: ADR-088, 운영 문서 §41, F-034, CLAUDE.md.
- 재리뷰(`code-reviewer`, ship, 코드 결함 없음)와 `docs-drift`(8건) 반영. **정정:** "4일 피드에서 71봉 주문, 72봉부터 0건"은 틀린 측정이었다(한 ledger에서 창을 이어 돌렸다). 창마다 새 ledger로 다시 재니 72봉까지 주문, 73봉부터 0건이다. 검사 조건은 그대로 두었다(1봉 보수적, `portfolio_vol_target`의 정확한 경계는 **미확인**; 허용된 창이 주문 0건인 경우는 재리뷰가 50~99에서 찾지 못했다). 정확한 경계 맞춤은 `tradepath2`에서 피드 길이를 다룰 때 본다. 정책 도구의 `sign` / `show`도 소유자 밖 권한 비트가 있는 키를 거부한다(테스트 먼저). 뒤처진 문서: 운영 §16 / §35 / §39, CLAUDE.md 두 곳, `build_runtime_env.sh` 헤더, `paper/run.py` 모듈 설명.
- 닫음(2026-12-28). 2~6단계는 커밋 `c2a9cac`(CI run 52181585569 통과; `code-reviewer` 3회 마지막 ship, `security-auditor`, `docs-drift`). 마지막 재리뷰의 낮은 지적 2건은 닫는 커밋에서 고쳤다: 운영 §16(약한 키·비유한 한도는 tick 요약이 아니라 tick 실패로 기록된다), `portfolio_vol_target` 경계는 미확인으로. 넘긴 것: `Limits`의 유한값 검사와 재시작 뒤 정책 롤백(`tradepath4`), vol 창 경계의 정확한 맞춤(`tradepath2`), 기존 수집기·D0 유닛의 `PYTHONSAFEPATH`(보고만). 유닛 설치·키 생성·실제 DB 열기는 하지 않았다. 다음은 `tradepath2`.

## tradepath2a (2026-12-28, 계획 `docs/plans/2026-12-28-tradepath2a.md`; 매매 경로 둘째 계획의 앞 절반: 자료)
- 계획 전 조사(Explore 둘 + 코드 확인)와 사용자 결정 셋: T0 상위 100, D0 1분봉 수집, 신호는 1분봉·체결은 호가. 둘째 계획을 `2a`(자료)와 `2b`(모의매매)로 나눔.
- 1단계: 끝점·예산 기록 `docs/measurements/2026-12-28-tradepath2a-endpoints.md`. **계획과 다른 점:** `researcher` 대신 Context7을 주 세션에서 직접 조회했다. `/fapi/v1/klines`의 가중치 표는 같은 계열 끝점의 문서에서 읽었다(배포에서 헤더로 확인). metrics는 상위 50으로 둔다(계획의 조건에 해당).
- 2~5단계 구현(테스트 먼저): 종목 내보내기 도구, D0 작업 둘과 타이머, T0 종목 규칙과 일별 갱신. **계획과 다른 점:** (1) 매시 작업은 정시가 아니라 hh:01:20에 돈다(hh:00에는 `1m`과 `upbit-sec`이 이미 만난다). (2) 가중치가 limit에 따라 달라 끝점 이름을 둘로 나눴다. (3) 종목 파일은 150종목에서 자른다(01~04분의 몫 199 안에서 밀린 구간을 따라잡을 여유). (4) `catalog/bootstrap.py`는 고치지 않았다(등록된 설명 문구는 등록 때의 기록). (5) `d0/store.py`도 고칠 일이 없었다. (6) 기존 테스트 `test_loop_catches_up_slots_missed_during_a_long_run`의 기대 목록에 새 작업의 슬롯이 들어갔다(일정이 바뀐 것이고 단언을 약하게 하지 않았다).
- 리뷰(2026-12-28: `code-reviewer` fix first, `security-auditor` 수정 후 통과, `docs-drift` 9건)와 반영. 계획을 다시 제시해 승인받았다(리뷰 반영 절과 범위 두 파일 추가). **내가 만든 결함(높음, 리뷰가 재현):** 새 작업이 호출당 한 번만 자기 몫에서 뺐는데 Fetcher는 5xx에서 시도마다 다시 예약하므로, klines만 503일 때 소급 혼자 분당 장부를 120까지 채워 `1m`·`1d`·`binance-contract-ls`를 건너뛰게 했다. 또 몫 표는 다른 작업이 제 분에만 돈다고 가정했다(`Persistent=true`의 따라잡기 실행, 느린 실행에서 깨진다). 고침: 호출 전마다 (1) `1h`·`1d`·`binance-contract-ls`의 잠금이 살아 있으면 묻지 않음, (2) 그 분의 공유 장부가 100을 넘게 되면 묻지 않음, (3) 재시도까지 실제로 보낸 가중치를 몫에 반영, (4) 연속 실패 3회면 실행 종료. 두 작업은 `--loop` 일정에서 빼고 타이머 전용으로 했다(늘렸던 `test_loop_catches_up_...` 기대값은 원래대로 돌렸다). 보안 low 5건: sqlite URI를 `as_uri()`로, 임시 파일을 `mkstemp`로, 커서 이름 접두사 `u_`와 이름 60바이트 상한, 종목 파일 1 MB·1,000개 상한과 `RecursionError` 처리(D0와 T0 양쪽). 60 % 초과 응답 경로의 테스트 추가. 범위에 더한 두 파일은 주석 한 줄씩만(`paper/feed.py`, `catalog/universe_load.py`).
- 재리뷰(같은 날, fix first)와 반영, 계획 두 번째 재제시. **고치면서 내가 만든 결함(중간, 재리뷰가 재현):** "연속 실패 3회면 종료"가 종목 고유의 4xx까지 세어, 이웃한 세 종목이 400이면 뒤 종목이 매시간 조회되지 않았다. `CallFailedError.transient`(재시도를 다 쓴 5xx·전송 오류만 참)를 두고 그것만 센다. 잠금 판정에 부팅 시각 조건 추가. 문서의 과장("어느 분에 돌든")을 남는 틈 그대로 고쳤다. 범위에 `d0/net.py` 추가.
- 커밋 `89af4b3`(CI run 52196878660 통과; `code-reviewer` 3회 마지막 ship, `security-auditor`, `docs-drift`). 7단계 배포(2026-12-28 10:00~10:02 KST)와 실측: 기록 `docs/measurements/2026-12-28-tradepath2a-deploy.md`. **계획과 다른 점:** T0가 도는 `qr-collector-env`가 계획의 데이터 범위에 없었다(배포 중 발견, 사용자에게 묻고 재빌드); 매시 타이머를 hh:01:20 뒤에 켜서 첫 실행이 한 시간 늦었다; 종목 파일은 64종목(2026-11, `stale`). 매시 작업 세 번 모두 64종목·가중치 65·약 44초(hh:02:05 도착), 소급은 시간당 약 1,374쪽(끝까지 약 20시간, 약 553 MB 추정), 기존 D0 작업 공백 없음, 429·418 없음, T0 127종목·RSS 약 290 MB·호가 하루 약 156~203 MB(추정). 독립 재계산 일치(내 오류 둘 정정: 소급 저장량의 창, "12:56 시작분" 표현). **미확인:** `X-MBX-USED-WEIGHT-1M`의 값(D0가 기록하지 않는다: 서버 쪽 klines 가중치도 확인되지 않았다).
- 닫음(2026-12-28). 7단계 기록은 커밋 `ae76433`(CI run 52225085423 통과). 남긴 것: `X-MBX-USED-WEIGHT-1M`의 값을 D0가 기록하지 않아 서버 쪽 klines 가중치가 미확인이다(`tradepath2b`에서 실행 요약에 그 분의 마지막 헤더 값을 싣는 것을 제안한다); 소급의 완료(2026-12-29 07시쯤 추정)와 총 저장량, T0의 온전한 하루 저장량은 `tradepath2b`의 조사에서 다시 읽는다; 종목 파일이 묵었다(64종목, 2026-11: 벌크 유니버스 이식은 자기 계획); 08:00:27의 `1d`·`1h` 건너뜀(122 / 120, 배포 전 환경)의 원인은 보지 않았다(보고만). Gotchas는 40줄이라 더하지 않았다(정리를 제안한다; 이번에 배운 것: D0의 분당 장부 파일은 약 11분만 남으므로 가중치는 돌고 있는 동안 읽어야 한다). 다음은 `tradepath2b`.

## tradepath2b (2026-12-28~29, 계획 `docs/plans/2026-12-28-tradepath2b.md`; 매매 경로 둘째 계획의 뒤 절반 중 자료 일치)
- 계획 전 조사(Explore + 코드 확인): 모의매매와 백테스트·validator 사이의 차이 15가지. 사용자 결정: `2b`(자료 일치와 명시적 거부)와 `2c`(실행 규칙)로 나눔.
- 1단계: 조사 보고의 핵심 주장을 코드에서 다시 확인(`Market.tradable[-1]`은 항상 거짓, `assemble`의 `members` / `mark_stale`, `top_m_by_month`의 입력, D0 일별 파일의 여러 헤더).
- 2~6단계 구현(테스트 먼저, 실패 확인): `paper/klines.py`, 피드와 주기별 패널, tick의 결정·유니버스·상위 M·죽은 봉·묵은 봉, 지원 판정(손절·주기·열·신호 창·유니버스), D0 요약의 IP 사용량. 동등성 테스트 11가지 경우(계열 × 주기 × 사이징)가 모두 3종목을 보유한 상태에서 `prepare`와 일치.
- **계획과 다른 점.** (1) 읽기 모듈은 `d0.store.read_records`를 쓰지 않고 직접 줄 단위로 읽는다(조각 단위 읽기와 줄 길이 검사 때문). (2) 읽기 모듈은 주기별 봉이 아니라 **시간 봉**을 캐시하고 주기별 봉은 그것에서 만든다. (3) `no_data`는 "그 종목이 선택 대상에 든 전략"이 아니라 모든 전략의 결정을 건너뛴다(순위를 모르는 종목이 어느 전략의 선택 대상인지 알 수 없다); 승인이 끝난 전략의 청산은 계속한다. (4) 분이 빠진 시간은 묵은 것으로 치지 않고 세기만 한다(Binance가 거래 없는 분에도 봉을 주는지 미확인). (5) EMA 계열의 패널 길이 차이는 재지 않았다(ADR-090 남은 차이 2). (6) `d0/jobs.py`는 고칠 일이 없었다. (7) 7단계의 문서를 6단계의 재리뷰 전에 썼다(리뷰 보고가 승인을 끊기 때문).
- 동등성 테스트를 쓰며 고친 것: 평균회귀의 진입 문턱 ±1.5는 마지막 행에서 거의 충족되지 않아 11가지 가운데 4가지만 비중이 있었다 → 주기에 맞춰 창을 줄이고 문턱을 ±0.2로 해서 11가지 모두 비어 있지 않게 했다(빈 결과끼리의 일치는 증거가 아니다).
- 리뷰 둘(2026-12-28~29: `code-reviewer` fix first, 높음 1·중간 3·낮음 4; `security-auditor` 수정 후 통과, 중간 1·낮음 4)과 반영. 테스트 20여 개를 먼저 써서 실패를 봤다(`tests/paper/test_tick_review.py`, `test_klines.py`의 뒤 절반, `test_support.py`, `test_parity.py`). 내용은 F-035 "수정 중에 만든 결함" 열 가지. 읽기 메모리: 100만 봉 한 파일에서 최대 RSS 증가 544 MB(리뷰 실측) → 123 MB(고친 뒤, 임시 파일, 파일 크기와 무관). 반영하지 않은 것: 감사의 정보 수준 지적(음수·0 가격과 `high < low`인 봉을 받아들임, 캐시 키가 (경로, 크기), `run.py`의 research.db URI가 `as_posix()`: 기존 코드) → 보고만; 파일 전체의 행 수 상한은 두지 않았다(조각 읽기와 줄 길이 상한으로 메모리가 묶인다).
- 게이트의 `ResourceWarning: unclosed database`(테스트 이름은 실행마다 다르고 손대지 않은 `tests/catalog/test_universe_v2.py`에도 붙는다): 원인을 찾지 않았다(보고만).
- 재리뷰(2026-12-29, `code-reviewer`: 지적 3건 → 반영 → ok to commit)와 `docs-drift` 반영 뒤 커밋 `c10a0ee`(게이트 3,765 통과, 커버리지 95.66 %; CI run 52402165269 통과). 재리뷰가 찾아 고친 것: 건강 점검의 종목(`health_symbols`), `held_without_price`, 읽기 모듈의 재생 한계 문서화. 낮은 지적으로 남긴 것: `loop`가 `health_symbols`를 부르는 배선에 테스트가 없다(2c에서 건강 점검 블록을 함수로 떼는 것을 제안); `held_without_price`는 일찍 끝나는 tick에는 실리지 않는다; 열린 매수 주문만 있는 종목도 그 이름에 실린다.
- 8단계(2026-12-29 07:52 KST): D0 재빌드(타이머 정지 31초, 빠진 실행 없음; 첫 빌드는 `qr-d0-env.old`의 root 소유 `__pycache__` 59개 때문에 실패 → 그 폴더를 csh로 chown 뒤 성공)와 실측 `docs/measurements/2026-12-28-tradepath2b-d0-check.md`: `ip_used_1m` 15 / 최대 61(한도 2,400의 2.5 %), 429·418 없음, 소급 완료(2026-12-28T22:49Z, 약 547 MB), 새 읽기 모듈로 파일 1,521개·64종목·12,902,464분·215,104시간, 읽지 못한 파일·버린 행·중복 0, 빠진 시간 0, 처음 읽기 89.5초·그 뒤 호출 4.5초·최대 RSS 283 MB. `result-verifier` 재계산 일치(시간·메모리, 창 밖 행, OHLC 값은 다시 세지 않음). 일별 파일은 아직 없어 그 경로는 실제 자료로 확인되지 않았다.
- 닫음(2026-12-29). 2~7단계는 커밋 `c10a0ee`(CI run 52402165269 통과), 8단계 기록은 커밋 `223c219`(CI run 52416252934 통과). 넘긴 것(`tradepath2c`): 재조정 주기, 거래 밴드, 시간 손절·ATR 손절, 자기자본 기준 비중, 수수료·보정 비용, 죽은 봉의 강제 청산 비용; 제안: 유니버스를 떠난 보유 종목의 자동 청산(지금은 `held_without_price`로 이름만 싣는다), `loop`의 건강 점검 블록을 함수로 떼어 테스트, 쓰지 않는 `LakeFeed.liquidity` / `select_by_liquidity` / `panel_from_bars` / `panel_from_quotes` 제거, 캐시가 있어도 호출마다 약 4.5초인 `hours()`의 비용. 남긴 것: EMA 계열의 패널 길이 차이 미측정, REST 봉과 벌크 봉 대조 없음(겹치는 달이 holdout), 거래 없는 분의 봉 여부 미확인, 실제 일별 파일로는 읽기 미확인, 감사의 정보 수준 지적 미반영, `ResourceWarning: unclosed database` 원인 미조사, `deploy/systemd/qr-paper.service`의 주석이 뒤처짐(범위 밖, 보고만), catalog 유니버스가 묵음(64종목, 2026-11: 벌크 유니버스 이식이 모의매매 유닛 시작 전의 조건). Gotchas는 40줄이라 더하지 않았다(정리를 제안한다; 이번에 배운 것: csh의 실행 환경 안에서 root로 python을 돌리면 root 소유 `__pycache__`가 남아 다음 `build_runtime_env.sh`가 실패한다 → 그 환경을 csh로 chown). 유닛 설치·키 생성·실제 DB 열기는 하지 않았다. 다음은 `tradepath2c`.

## tradepath2c (2026-12-29, 계획 `docs/plans/2026-12-29-tradepath2c.md`; 모의매매의 실행 규칙)
- 계획 전 조사(Explore + 코드 확인)와 사용자 결정 둘: 손절은 `tradepath2d`로 분리; 강제 청산의 표시는 열 추가 마이그레이션(첫 승인 뒤 1단계에서 `fill.liquidity`의 check 제약 때문에 멈춤 조건에 걸려 계획을 다시 제시했다).
- 2단계 `paper/rules.py`(테스트 31개: 주기는 엔진의 `rebalance_schedule`과, 밴드는 엔진 조건식과 대조). 3단계 tick(주기·자기자본·밴드·수수료; 테스트 7개가 구현 전에 5개 실패). 4단계 강제 청산과 마이그레이션 0002(테스트 7개가 구현 전에 6개 실패). 5단계 지원 판정의 두 거부 삭제, `run_health_check` 추출(테스트 2개), 안 쓰는 함수 정리.
- **계획과 다른 점.** (1) `mid_minute_bars`와 `plan_portfolio`는 지우지 않았다(앞의 것은 테스트 픽스처가, 뒤의 것은 리뷰 지적을 지키는 테스트가 쓴다). (2) 강제 청산은 "그 tick에 호가가 있는가"를 보지 않고 "닫는 주문이 체결 없이 취소됐는가"를 장부에서 읽는다(피드가 한 시간 늦어 결정 시점에는 호가의 유무를 알 수 없다): 그래서 엔진보다 한 결정 이상 늦다. (3) 승인이 끝난 전략의 보유분도 같은 강제 청산 규칙을 탄다(계획은 죽은 봉과 떠난 종목만 적었다). (4) 2단계의 테스트는 모듈이 없는 상태에서 돌려 보지 않았다(ImportError였을 것이다; 3·4단계는 실패를 확인했다).
- 지운 테스트 둘(`LakeFeed.liquidity` 전용)과 뜻이 바뀐 테스트 넷: ADR-091 구현 메모에 목록.
- 리뷰(`code-reviewer`: 먼저 고칠 것 1건; `docs-drift`: 문서 7건)와 반영. (높음) 강제 청산이 "가장 새 주문이 reduce-only이고 체결 없이 취소됨"만 봐서, 오래전에 취소된 부분 축소 주문이 있으면 호가를 건너뛰고 곧바로 장부에서 닫혔다(리뷰어가 임시 장부에서 재현) → 전량의 닫는 주문이고 지금 결정이나 바로 앞 결정의 것일 때만(`LastOrder`). (중간) 주기 밖 전략은 새 봉이 남은 떠난 종목을, `equity_unknown` 전략은 죽은 봉과 떠난 종목을 닫지 않았다 → 두 분기 모두 닫는다. (중간) 전략 수가 바뀌면 자기자본이 뛰거나 소진으로 판정된다 → 고치지 않고 ADR-091의 차이 (9)에 결과를 적고 요약 `capital_each`를 더했다(고정은 `tradepath2d`). (낮음) 한 결정 안의 재평가는 차이 (10)으로 적었다. 테스트 `tests/paper/test_forced_exit_review.py` 8개(고치기 전 5개 실패, 3개는 빈 곳을 메우는 것: 승인이 끝난 전략의 강제 청산, 주기 밖의 죽은 봉, 결정하지 않는 tick). 문서 7건 반영.
- 커밋 `b303496`(CI run 52431966233 성공). 재리뷰(`code-reviewer`, 고친 부분만): 커밋 가능, 낮음 3건과 테스트 보강 1건. 반영: 요약 `must_close_pending`(호수가 한 결정 넘게 늦거나 잔량이 최소 주문 금액 미만이라 강제 청산이 일어나지 않는 포지션이 말없이 남지 않게), ADR-091 차이 (12), 테스트 3개(운영과 같은 65분 지연에서 다음 결정에 취소가 보여도 강제 청산됨; 110분 지연에서는 안 되고 이름이 실림; 최소 주문 금액 미만). **하지 않은 것:** 강제 청산의 허용 폭(한 결정)은 넓히지 않았다(실제 지연을 재고 정한다); 4h / 1d 전략의 강제 청산 테스트는 넣지 않았다(픽스처가 103시간뿐이다); 범위 밖 지적(일별 건강 점검은 자본을 전체 전략 수로, tick은 지원되는 전략 수로 나눈다)은 고치지 않았다(`tradepath2d`의 시작 자본 고정에서 함께 본다).
- 닫음(2026-12-29). 계획과 다른 점과 지운 테스트는 위와 ADR-091 구현 메모에 있다. 남은 것: 손절(시간·ATR)과 재진입 차단, 전략별 시작 자본의 고정, 강제 청산 허용 폭의 실측 근거 = `tradepath2d`; 포지션 경로 전체의 동등성은 증명하지 않았다(`tradepath4`의 괴리 기록). 유닛 설치·키 생성·실제 DB 열기는 하지 않았다. 마지막 변경(`must_close_pending`)의 리뷰에서 지적이 나오면 `tradepath2d`의 첫 항목으로 다룬다.

## tradepath2d (2026-12-29, 계획 `docs/plans/2026-12-29-tradepath2d.md`; 모의매매의 손절과 재진입 차단)

- 1단계: 계획 저장 뒤 코드 재확인에서 `journal.kind`의 check 제약을 발견(새 kind는 저널 표를 다시 만들어야 한다) → 멈춤 조건대로 계획을 다시 제시해 `note` kind로 승인받음. `targets.desire` / `market.atr`의 행은 `market.decisions`와 같음. 추가로 확인한 것: 모의매매 패널의 `exec_*` / `tradable`은 백테스트의 것이 아니므로(시간 봉 입력) 손절 판정에 쓰지 않고 특징 봉의 고저와 `bar_stale` / 죽은 봉으로 "엔진이 행동했을 행"을 정한다.
- 2단계: `paper/rules.py`에 `Entry` / `entries` / `unblock` / `time_stop_due` / `stop_price` / `atr_stop_hit`. `tests/paper/test_stop_rules.py` 185개: 무작위 시장 160개(손절 조합 4 x 씨앗 40)에서 규칙 함수의 재생이 `run_event`의 `stops` / `entries`와 같음.
- 3단계: 마이그레이션 0003, `StopState`, `stop_states`, `set_stop_state(s)`(한 트랜잭션, `evaluated_ns`만 바뀌면 저널 없음), `entry_fills`. `tests/paper/test_stop_state.py` 3개.
- 4단계: `paper/run.py` `stop_step` / `stop_weights`와 tick 연결, 요약 `stops` / `blocked` / `stop_pending` / `stop_unplaced`. `tests/paper/test_tick_stops.py` 18개(순수 단계 14, tick 4). **순서가 계획과 다르다:** tick 테스트를 구현 뒤에 썼다. 연결부를 지운 변이 두 가지(`closing`을 `keep`에서 뺌; `closing`과 `stop_weights`를 끔)에서 tick 테스트 2개 / 3개가 실패함을 확인하고 되돌렸다.
- 5단계: `support.py`의 손절 거부 삭제(테스트 2곳 갱신), 4h / 1d 강제 청산 테스트 3개(`tests/paper/test_forced_exit_timeframes.py`), `tools/paper_smoke.py`는 바꿀 것이 없었다(pyright 0). **고치지 않은 것:** 건강 점검의 자본 분모는 이미 tick과 같았다(`loop`가 `tradable(...)`의 지원 전략만 넘긴다): 2c 기록의 그 지적은 틀렸다.
- 6단계: ADR-092, `docs/operations.md` §45와 §44의 보탬, `CLAUDE.md` 항목.
- 7단계 리뷰(`code-reviewer`: 먼저 고칠 것, 중간 2 / 낮음 3; `docs-drift`: 문서 9건)와 반영. (중간 1) ATR 손절이 건 차단에 손절을 본 결정의 desire가 적용되지 않음 → 결정을 순서대로 걷는다(봉의 ATR 판정 → 그 결정의 desire). (중간 2) 늦게 온 봉이 손절·차단 판정에서 영영 빠짐 → 평가 위치는 읽은 행까지만 전진. (낮음) 진입 주문의 뒤 체결이 진입가·손절가를 옮김; 판정하지 못한 보유 종목을 `stop_unevaluated`에; `stop_step` 자체를 `run_event`와 대조하는 테스트(160 시장, 손절·진입·보유 구간 수). 실패하는 테스트를 먼저 썼다(166개 실패 확인 뒤 구현). `tests/paper/test_tick_stops.py` 184개(늦은 봉의 tick 테스트 포함). 문서 9건 반영(§41·§43·§44의 옛 "손절 거부", `stop_unplaced`는 처음 본 tick에만, `stop_pending`의 뜻, CLAUDE.md 두 항목, ADR-092 보강의 이월 기록). **하지 않은 것:** 전략별 시작 자본 고정과 강제 청산 허용 폭 실측은 2c 기록이 2d에서 한다고 했으나 이 계획의 비목표였다 → `tradepath4`. 4h / 1d 손절 tick과 여러 전략 상태 분리의 tick 테스트는 없다.
- 커밋 `4015fa8`(CI run 52472583511 성공). 재리뷰(`code-reviewer`, 고친 부분만): 커밋 가능, 코드 결함 없음; (중간, 테스트) 엔진 대조의 신호 생성기가 순서 변이를 잡지 못함 → 봉마다 새로 뽑는 경우를 더함(`tests/paper/test_tick_stops.py` 344개; 순서를 뒤집은 변이에서 42개 실패 확인 뒤 원복); (낮음) 진입 주문의 체결이 다음 결정을 넘기는 경우 → ADR-092 남는 차이 (10).
- 닫음(2026-12-29). 남은 것: 엔진의 청산(마크 봉 수집과 함께), 펀딩 현금흐름, 추가 열, 조합 = `tradepath3`; 전략별 시작 자본의 고정, 괴리·슬리피지 기록, 강제 청산 허용 폭의 실측, 보류 일 가드, shadow = `tradepath4`; 4h / 1d 손절 tick과 여러 전략 상태 분리의 tick 테스트 없음; 포지션 경로 전체의 동등성은 증명하지 않았다. 유닛 설치·키 생성·실제 DB 열기는 하지 않았다. 통과한 전략은 없다.

## tradepath3a (2026-12-29, 계획 `docs/plans/2026-12-29-tradepath3a.md`; 모의매매의 청산과 펀딩 현금흐름, 마크 1분봉·정산 수집)
- 계획 전 조사(Explore, 공식 문서 조회)와 사용자 결정: `tradepath3`를 나눈다(3a = 청산 + 펀딩, 3b = 추가 열, 3c = 조합).
- 1단계: 계획 저장. 엔드포인트 시험 호출 4회(`docs/measurements/2026-12-29-tradepath3a-endpoints.md`): 마크 봉은 체결 봉과 같은 12칸, `fundingRate`는 가중치 헤더가 없고 `fundingTime`이 격자에서 0~1 ms 뒤. `symbol` 없는 호출이 전 종목을 주는 것을 보았으나(문서에 없는 동작) 쓰지 않는다. 분 배정: 마크 hh:05·06·09·10, 정산 hh:11~13. (c)(d)의 코드 확인은 4·7단계에서 테스트로 묶는다.
- 2단계: D0 작업 `binance-mark-klines-1m`(정방향 체결봉 작업을 `_forward_bars`로 일반화) / `binance-funding-settled`, 타이머 유닛 둘, `docs/d0.md` 절. `tests/d0/test_mark_funding.py` 10개(먼저 작성). 기존 테스트 한 곳의 시각을 바꿨다(소급 실행의 시험 시각 hh:06 → hh:16: hh:06이 마크 작업의 분이 됐다).
- 2단계 리뷰(`code-reviewer`: 커밋 가능, low 3건) 반영: 정산 작업의 재시도를 시도 횟수로 자기 몫에 센다(가중치 0이라 세지 않던 것), `funding_rows(..., until_ms=)`가 거래소 시계보다 60초 넘게 앞선 정산을 버린다(커서가 미래로 가면 뒤 정산이 버려진다), `_FORWARD`가 `KLINE_FIRST_SPAN`을 쓴다. 테스트 4개 추가(미래 시각 2, 가득 찬 페이지 잇기, 재시도의 몫). 커밋 `1324d39`(CI 52489401087 성공)는 반영 전 내용이다.
- 2단계 리뷰 반영 커밋 `608a72d`(CI 52495035393 성공)는 `Review-Skipped`로 나갔다(리뷰어 자신의 low 3건 반영): 8단계 리뷰가 함께 본다.
- 3단계: 배포(csh로): D0 타이머를 멈추고 `qr-d0-env` 재빌드(`608a72d`), 유닛 15개 설치, 타이머 열 개 19:09:01 KST 재시작. 첫 실행(정산 19:11 / 20:11, 마크 20:05)은 오류 없이 끝났고 `ip_used_1m_max` 최대 62(측정 문서 "첫 실행"). 파일 이름·줄 수·로그의 실행 필드만 보았다.
- 4단계: `paper/rules.py`의 `liq_price` / `liquidated` / `liquidation_fee` / `funding_cash`(엔진의 `costs` 함수를 가져다 씀), `strategy_equity(..., funding=)`. `tests/paper/test_liq_funding_rules.py`(먼저 작성): 무작위 시장 400개의 재생이 `run_event`의 청산·손절·진입·보유 구간 수와 펀딩 합계에 같다. 변이(판정식)에서 152개 실패 확인.
- 5단계: 마이그레이션 0004와 장부의 읽기·쓰기(`StopState.liq_*`, `FundingPayment`, `book_funding`, `funding_total`, `funding_booked`, `liquidations`, `fill(..., liquidated=)`, `realized_since`에 펀딩). 테스트 6개.
- 6단계: `paper/klines.py` `MinuteStore`(마크 분, 정산 기록), `MarketFeed.mark_minutes` / `settlements`. 테스트 7개. 계획과 달리 정산 읽기도 `klines.py`에 두었다.
- 7단계: `paper/run.py`: `Decision.weight`, `stop_step`이 모든 전략에서 청산가를 둠(`liq_unplaced`), `liquidate_positions`, `book_funding_payments`, 자기자본에 펀딩, 요약 필드 여섯. `tests/paper/test_tick_liq_funding.py`(먼저 작성, 수집 단계에서 실패 확인): tick 8개, `stop_step`을 청산과 함께 엔진과 걷기 320개 + 비어 있지 않음 1개, 청산가 배치 2개. 기존 테스트 하나의 뜻을 바꿨다(손절 없는 전략은 상태가 없다 → 상태는 있고 손절은 없다: ADR-093 결정 3). 변이 셋: 비중 행(2개 실패), 청산 뒤 차단(1개 실패), 진입 전 분 읽기(실패 없음: 피드 창이 같은 분을 이미 걸러 동작이 같은 변이). `tests/paper` 1,515개 통과.
- 8단계(진행 중): ADR-093, `docs/operations.md` §46과 타이머 수 정정, `CLAUDE.md` 항목.
- 3단계 마무리: 둘째 주기(마크 21:05, 정산 21:11)도 오류 없이 끝남(`ip_used_1m_max` 최대 62). 측정 문서에 더했다.
- 8단계 리뷰(`code-reviewer`: 먼저 고칠 것; `docs-drift`: 문서 6건) 반영("ADR-093 보강"): 정산은 그 전에 결정된 열린 주문이 있으면 기다린다(`funding_waiting`), 청산의 취소·주문·체결·상태를 한 트랜잭션에, 빈 고저의 마크 분은 판정하지 않음. 테스트 6개 추가(리뷰어가 잡히지 않는다고 본 변이 다섯 포함 변이 여덟에서 실패 확인). 커밋 `608a72d`는 리뷰어가 결함 없음으로 보았다. 문서 6건과 남는 차이 (11)~(15).
- 8단계 재리뷰(커밋 가능; medium 1, low 1) 반영: `funding_lapsing`(창 끝에 가까운 대기·무가격 정산을 알림), 테스트 4개(변이 다섯에서 실패 확인). `docs-drift` 반영 중 `paper/support.py`의 설명 한 줄을 고쳤다가 변경 범위 밖이라 되돌렸다(그 문장은 `tradepath3b`에서). 한 번은 게이트를 옵션·파이프를 붙여 돌려 다시 돌렸다. 사용자의 `task:tradepath2b` 줄은 닫힌 계획이라 승인이 되지 않았고 `task:tradepath3a` 줄로 이어갔다.
- 8단계 커밋 `f05ac83`(CI 52530306291 성공). 세 번째 리뷰(바뀐 부분만; 커밋 가능, medium 1: 체결 없는 진입 주문 뒤의 정산이 알림에서 빠짐)는 커밋 메시지에 알려진 틈으로 적고 다음 커밋에서 고쳤다(`oldest_open_decisions`, 테스트 1개).
- 커밋 `62e4bd7`(CI 52535305494 성공; 네 번째 리뷰: 커밋 가능, low 1). 그 low(체결이 전혀 없는 전략의 보류 정산은 테스트가 묶지 않음)에 테스트 1개를 더했다(`hashes`에서 열린 주문 쪽을 뺀 변이에서 실패 확인).
- 9단계: 계획 닫음. 이월: `paper/support.py` 모듈 설명의 옛 문장(`tradepath3b`), 모니터·건강 점검의 펀딩과 경로 전체의 동등성(`tradepath4`), 테스트의 `ResourceWarning: unclosed database`(조사하지 않음), 모의매매 유닛은 설치·시작하지 않음. 다음 계획은 사용자 지시(2026-12-29)에 따라 자율 정보원 루프 설계와 새 정보원 조사다.

## srcloop1 (2026-12-29, 계획 `docs/plans/2026-12-30-srcloop1.md`)
- 1단계: 계획 저장. 코드 확인: 시장 수준 결합은 `backtest/panel.py` `_join_market`(데이터셋당 lake 종목 하나), 종목별은
  `assemble`의 `_join_metrics` / `_join_spot` 경로, shard 키와 읽는 월은 `read_months` / `readable_months`, 연구 창은
  `Catalog.research_windows(dataset)`에서 온다. 후보 자료의 lake 스키마는 `bulk/external.py`의 parse 함수와
  `bulk/flow.py` `aggregate_minutes`에 있다. 조사와 어긋난 점 없음.
- 2단계: 대장 `data/source_inventory.py`(순수) + `tools/source_inventory.py`(파일 이름과 카탈로그만). csh로 한 번
  실행해 `run/source-inventory/rows.jsonl` 51행. 기록 `docs/measurements/2026-12-30-source-inventory.md`.
  테스트는 구현과 같은 편집에서 썼다(실패를 먼저 보이지 않았다).
- **발견**: 공포탐욕지수, CoinMetrics, Deribit(DVOL·펀딩·지수·체결 흐름), Coinbase, Bybit 흐름, 공지는 카탈로그에
  등록만 되어 있고 lake에 폴더가 없다. `run/external-fetched.json`도 없다. 계획의 조사("받아 둔 자료")가 틀렸다.
- 3단계: **멈춤 조건**("목록이 조사와 크게 다르다"). 결합 코드(4~6단계) 앞에 공개 자료 받기가 와야 하며, 받기는 이
  계획의 비목표였으므로 계획을 고쳐 다시 승인받는다.
- 2단계 검증: `result-verifier` 재집계 일치(커버리지·지연·"연구가 여는 월"은 재집계하지 않음). `code-reviewer`: 먼저 고칠 것
  (medium 2, low 1) → 반영: 기록 문서의 "연구가 여는 월" 설명(남는 달은 2026-11 / 2026-12의 전방 창; T0 자료도 2),
  출력 표에 `folder` / `days` / `unplaced` 열, 종목 없는 달은 창별 종목 수에 세지 않음. 테스트 2개 추가.
- 2단계 커밋 `2de8307`(CI 52548644059 성공; 재리뷰: 커밋 가능). 3단계의 멈춤 조건으로 `srcloop1`을 닫았다(1·2단계 완료,
  3~8단계는 `srcloop1b`가 이어받음).

## srcloop1b (2026-12-30, 계획 `docs/plans/2026-12-30-srcloop1b.md`)
- 1단계: `srcloop1` 닫음, 계획 저장. 받기 도구 확인: 자료 경로는 `load_settings().data_root`(`DATA_ROOT`를 따른다),
  이어받기 `run/external-fetched.json`, 418 / 429는 전체 멈춤. `User-Agent`에 프로젝트 이름이 들어 있어
  `external-fetch`로 바꿨다(`tools/fetch_external.py`). 같은 꼴의 머리말이 `tools/bulk_download.py`, `bulk_extras.py`,
  `bulk_universe.py`, `upbit_candles_backfill.py`, `validate_bulk_klines.py`, `phase0_probe.py`에도 있다(범위 밖: 그대로 둠).
- 2단계: 1차 받기 exit 0(`fng` 3,250행, `coinmetrics` 5,108행, `dvol` 101,116행, `deribit-funding` 122,618행).
- 3단계: 2차 받기 시작(csh 사용자 유닛 `qr-srcloop-fetch`, 스크립트 `/home/csh/dev/srcloop-fetch.sh`, 2026-12-29 15:24 UTC).
  Coinbase만 17~21시간으로 추정. 받는 동안 `bulk/external.py`는 고치지 않는다(소스마다 새 프로세스가 뜬다).
- 4단계: 대장 도구가 `rows-<UTC>.jsonl`로 저장(테스트가 먼저 실패함을 확인). 1차 뒤 대장: 다섯 데이터셋 모두 w1 / w2에
  걸친다. 기록 `docs/measurements/2026-12-30-source-fetch.md`.
- 5단계: 붙일 열 목록 고정(`docs/measurements/2026-12-30-source-columns.md`): 시장 수준 15열(받은 것 11, 받는 중 4),
  종목별 8열(있는 것 5, 받는 중 3), 붙이지 않는 것과 이유. 값은 읽지 않고 스키마·달 수·지연으로만 정했다.
- 4단계 마무리(커밋 `0d14c46`, CI 52558462944 성공): 재집계(`result-verifier`, 파일 이름만) 다섯 데이터셋의 달 수·처음·끝·
  종목·w1 / w2 / 사이 / 뒤 모두 일치(연구가 여는 월과 지연은 카탈로그가 필요해 재집계하지 않음). 리뷰 "ship", 낮은 지적
  1건(열 목록 문서가 `bulk_source`를 이미 넓힌 것처럼 씀)은 6단계에서 문장을 고쳤다.
- 6단계: 시장 수준 열. `backtest/panel.py` `MarketSource.more` / `series`(한 데이터셋의 lake 종목 여러 개), `MARKET_DATASETS`
  6개 데이터셋 16열(표 1 그대로), `lake_symbols`(로더와 shard 키가 같은 파일을 든다), `_join_market`이 lake 종목마다 따로
  붙인다; `panel_store.py` `key`; `strategy/ops.py` 데이터셋 이름 5개. 테스트 `tests/backtest/test_market_sources.py` 13개
  (먼저 실패한 것은 import 단계 하나뿐이다: 동작별 실패는 따로 보이지 않았다). 요청하지 않는 패널과 stablecoin 패널의
  파일 목록과 키의 나머지 항목은 같은 실행 안의 비교로 그대로다. 다만 shard 키는 `panel.py` · `panel_store.py`의 바이트 해시(`_source_hash`)를 담으므로 이 커밋으로 기존 shard는 모두 다시 만들어진다(1d 576개 포함; 값과 실험 키의 `data_version`은 그대로; 사용자 수락 2026-12-30). `deribit.trades_flow_1h`의 4열은 받는 중이라 파일이 없다(null 열).
- 6단계 마무리: 커밋 `b87e166`, CI 52569123260 성공. 리뷰 "ship"(코드 결함 없음), 지적 2건 반영 뒤 재리뷰 "ship".
- 7단계: 종목별 열. `backtest/panel.py` `SymbolSource` / `SYMBOL_DATASETS`(4개 데이터셋 8열, 표 2 그대로),
  `_join_symbol_sources`(1분 행을 **그 결정의 봉**으로 모은다: 종가는 마지막 분, 흐름은 합; 봉에 분이 없거나 마지막 분이
  결정 시각에 아직 알려지지 않았으면 null이고 앞 봉의 값을 끌어오지 않는다), `bulk_source`가 COIN-M(`{base}USD_PERP`)과
  Coinbase(`{base}-USD`)의 이름과 가격 배수를 정한다; `assemble(..., extras=)`; `strategy/ops.py` 데이터셋 이름 4개.
  테스트 `tests/backtest/test_symbol_sources.py` 13개(먼저 실패한 것은 import 단계다). 이름 맞춤은 기초자산 글자만 본다:
  같은 글자의 다른 자산(이름이 바뀐 계약)은 구분하지 못한다(받은 10개 페어에는 해당 없음으로 보이나 미확인).
  이 커밋으로도 shard 키는 모두 바뀐다(`panel.py` 바이트 해시). Coinbase / Bybit 열은 받는 중인 자료다.
- 7단계 마무리: 커밋 `aefb88e`, CI 52577130853 성공. 리뷰 "ship", 낮은 지적 3건. 반영: 두 동작(합이 모두 null인 봉은 null, 봉의 알려진 시각은 가장 늦게 알려진 분)은 `aefb88e`의 코드에 이미 있었고 테스트가 묶지 않았을 뿐이다; 8단계 커밋에는 그 테스트와 4h / 1d 봉의 테스트가 함께 간다(테스트 4개 추가, `tests/backtest/test_symbol_sources.py` 17개); 열 목록 문서의 "뒤로 as-of" 문장과 "일 단위 합은 연산자의 일" 문장 정정; 드문 종가의 신선도 조건은 `srcloop2`의 물음으로 적음(코드는 그대로).
- 8단계: 전략이 읽는 길. `strategy/ops.py` 데이터 연산자 23개(두 등록부의 열 이름 그대로, `stable_usd`는 이미 있음), `search/pipeline.py` `DATA_COLUMNS`에 같은 이름의 자료 요구 23개. `strategy/templates.py` `REQUIRED_DATA`는 고치지 않았다(계열별 표라 계열 없이는 넣을 것이 없다: 계획의 "자료 이름만"은 `DATA_COLUMNS`가 맡는다). 테스트 `tests/strategy/test_source_columns.py` 54개(매개변수 포함; 구현 전 52개가 동작으로 실패함을 확인): 등록부와 연산자·요구의 일치, 기존 14개 계열의 spec 해시와 데이터셋 목록이 새 연산자를 뺀 등록부에서와 같음(같은 실행 안의 비교), 새 열을 읽는 spec의 S0·평가·백테스트 1회(실험 설정에 두 데이터셋의 지연 버전), 입력 규칙 0.8(4종목 중 3종목 = 0.75는 미달), 모의매매는 `unsupported`. `tests/strategy/test_compile.py`의 누출 테스트가 새 연산자 23개를 함께 돈다. Director의 특징 이름 문법(`director/schemas.py`)은 `OPS`에서 만들어지므로 새 열 이름도 받는다(의도하지 않은 넓힘이지만 계열이 없어 쓰이지 않는다).
- 9단계: 2차 받기는 끝나지 않았다(2026-12-29 22:09 UTC: Coinbase 4번째 페어, 259 MB, 디스크 여유 63 GB; Bybit·Deribit 체결은 시작 전). 상태와 남은 양을 `docs/measurements/2026-12-30-source-fetch.md` "2차 결과"에 적었다. 그 열 7개(`coinbase_close`, `bybit_*` 2, `deribit_opt_*` 4)는 "받은 뒤 확인"으로 남는다.
- 10단계: ADR-094 **초안(미채택)**을 `docs/decisions.md` 끝에, 운영 절 `docs/operations.md` §47, `CLAUDE.md` Project map 항목. Gotchas는 40줄이라 더하지 않았다(정리 제안은 보고에).
- 8~10단계 리뷰(2026-12-30): `code-reviewer` "ship", 낮은 지적 1건(새 열을 읽는 spec의 패널 데이터셋은 계열의 `REQUIRED_DATA`로만 정해진다: 기존 계열 이름으로 새 열을 읽는 spec은 그 열이 없는 패널을 받는다; 지금 깨지는 것은 없고 `DATA_COLUMNS` 주석에 적었다, 연결은 `srcloop2`에서 계열과 함께). `docs-drift` 2건 반영(이 기록의 7단계 문장, 열 목록 문서의 "지금의" 두 곳). 리뷰가 확인한 것: 연산자 이름의 부분 문자열 충돌·중복 키·import 순환 없음; `.max()`를 `.last()`로, null 가드를 빼는 변이에 해당 테스트만 실패. 정정: 해시 불변 테스트가 실제로 묶는 것은 **데이터셋 목록**이다(spec 해시는 데이터 연산자에 의존하지 않아 구조상 같다; 계열마다 격자의 첫 점만 본다). Director의 특징 이름 규칙 문구가 새 이름 23개만큼 길어져 그 LLM 호출의 프롬프트 해시가 달라진다(재생용 LLM은 순서 기반). 고치지 않고 남긴 것: `backtest/panel.py` `_join_symbol_sources`의 docstring "its last stored minute is known"은 코드(가장 늦게 알려진 분)와 다르다: `panel.py`를 고치면 shard 키가 다시 모두 바뀌므로 `srcloop2`에서 `panel.py`를 고칠 때 함께 바로잡는다.
- 11단계: 계획 닫음. 남긴 것(다음 계획): 2차 받기의 끝 확인과 대장 재집계, 그 열 7개의 확정 또는 삭제, 드문 종가의 신선도 조건, 새 열을 읽는 계열의 `REQUIRED_DATA` 연결, 정보원 카드·계열 틀·하네스 모양(`srcloop2`), ADR-094의 대안 결정(사용자). Gotchas는 40줄이라 더하지 않았다: 후보는 "카탈로그 등록 ≠ lake의 파일 → 대장부터", "다른 명령 뒤에 이어 붙인 게이트는 인정되지 않는다", "`panel.py` 등 네 파일을 고치면 shard 키가 모두 바뀐다", "`CatalogError`는 `catalog/store.py`, `SealViolationError`는 `data/access.py`".

## srcloop2 (2026-12-30, 계획 `docs/plans/2026-12-30-srcloop2.md`)
- 1단계: 계획 저장. ADR-094 보강 1(채택: 고정 순서·하네스 바닥 + 조건 ①~⑦ 안의 적응 배분, 씨앗 101..112 예약)을 `docs/decisions.md` 끝에. 사용자 답: 순서·예산 "1번과 4번의 하이브리드", 카드 범위 "시장 수준 4개 + 종목별(COIN-M, 체결 흐름)".
- 1단계 마무리: 커밋 `a2344e6`(게이트 5,273 passed).
- 3단계(시장 수준 틀; 2단계의 카드 코드와 함께 진행): `strategy/templates.py` `MarketBeta` / `MARKET_BETA` / `_market_beta`(열, 변환 `delta` | `level`, 방향 +1 / -1 / None = 격자의 `direction`), `stable_beta`는 그 한 호출(해시 4점 불변: `a2344e6`에서 잡은 값), 새 계열 `fng_beta`(변화, 방향은 격자의 두 점), `dfund_beta`(Deribit BTC 펀딩의 평균 수준, 방향 -1), `onchain_beta`(BTC 활성 주소 수의 변화, 방향 +1); `strategy/spec.py` `Family` 셋 추가; `strategy/space.py` `_market_beta_space`(v5 1d, `stable_beta`의 구조, `ALL_FAMILIES` 밖); `REQUIRED_DATA`에 열 이름의 요구(패널이 그 데이터셋을 싣는다: `srcloop1b` 리뷰의 낮은 지적을 닫음). 방향 -1은 g를 부정하지 않고 **롱·숏 조건을 맞바꾼다**(처음에는 `neg`로 감쌌다가 S0의 깊이 8을 넘어 전 공간 검사에서 실패: 테스트가 잡았다). 테스트 `tests/strategy/test_market_beta.py` 15개(구현 전 import 단계에서 실패). 기존 고정 테스트 넷(`test_stable_beta`, `test_taker_share`, `test_space_v5`, `test_source_columns`)은 `stable_beta`를 빼던 자리에서 새 계열도 빼도록 고쳤다: 고정 다이제스트와 줄 수(804, 87)는 그대로다.
- 3단계의 결정(값을 보지 않고): **DVOL은 계열을 만들지 않았다.** w1에 36개월 중 22개월뿐(2021-03부터)이라 w1 칸에서 입력 규칙 0.8에 못 미친다(달 수로 0.61; 구성원 행 기준 실측은 아님). 카드는 `blocked`로 적는다. 열 선택: Deribit 펀딩과 온체인은 BTC 계열만 읽는다(ETH를 축으로 두면 N이 두 배). CoinMetrics는 활성 주소 수만(MVRV는 90일 상한 안에서 볼 수 없는 느린 값, 거래 수는 주소 수와 겹친다).
- 2단계(진행 중): `search/source_cards.py`(`SourceCard`, `CardList`, `parse` / `load`, `problems`: 열 ↔ 데이터 연산자, 계열 ↔ 공간·`REQUIRED_DATA`·`MARKET_BETA`, 씨앗 101..112, blocked 카드의 이유). 테스트 `tests/search/test_source_cards.py` 22개(**구현을 먼저 썼다**: 실패 먼저 확인은 하지 않았다). 실제 카드 파일은 문헌 조사 뒤에 쓴다(부호의 근거를 기억으로 적지 않는다).
- 문헌 조사(`researcher`)와 리뷰(`code-reviewer`: fix first, 중간 2건) 반영: (1) `source_cards.problems`가 카드의 열을 계열의 자료 **요구 이름**과 견줘 올바른 `stable_beta` 카드를 거부했다 → 요구를 `DATA_COLUMNS`로 열 이름으로 바꿔 견준다; (2) 열린 `symbol_tilt` 카드는 아무것도 코드와 대조되지 않았다 → 종목별 계열 등록부가 생길 때까지 거부한다. 둘 다 테스트가 먼저 실패했다. (3) `onchain_beta`의 방향을 +1 고정에서 "고정 안 함(격자의 두 점)"으로: 문헌은 동시적 노출만 말한다(내 초안의 +1은 근거가 없었다; 값·결과를 보기 전의 변경). 카드 목록 `docs/source-cards/2026-12-30-cards-r1.json`(fng, dfund, onchain 열림; dvol 막힘)과 설명 문서. 종목별 카드 둘은 4단계에서 더한다. 리뷰어가 말한 "trend / volatility 8줄 차이"는 함수 repr의 주소라는 그의 설명 그대로이고, 기존 고정 다이제스트 테스트(804줄, 87키)가 통과한다.
- 2~3단계 커밋 `50a7356`(게이트 5,313 passed, 재리뷰 ship, CI 52678179226 성공).
- 4단계(종목별 틀): **계열을 만들지 않고 닫는다.** 코드 확인: 구성원을 줄일 자리는 `pipeline.missing_inputs`의 분모뿐이다(엔진과 `rank_xs`는 null을 순위에 넣지 않으므로 고칠 것이 없고, validator·캠페인 칸 수정도 필요 없다). 그러나 파일 이름으로 센 결과 (가) COIN-M: 그 50개 계약 자신의 달 수가 w1 평균 15.4 / 36(29개월 이상 6개, 0개월 4개), w2 평균 15.3 / 19라 줄인 구성원에서도 w1이 0.8에 못 미친다; (나) 체결 흐름: 5개 계약 중 두 창에 다 있는 것은 4개(ETHUSDT w1 22 / 36, w2 0 / 19)이고, 분모를 그 4종목으로 바꾸는 것은 ADR-049 보강 2가 막은 일을 이름만 바꿔 하는 것이다. 분모를 바꾸지 않았다. 카드 `cm_basis`, `um_flow`를 `blocked`로 목록에 더했다(씨앗 109..112, 종목 목록은 파일 이름에서). 계획의 "4단계가 막히면 종목별 틀을 빼고 닫는다"에 따른다. 열린 카드는 셋(fng, dfund, onchain).
- 5단계(하네스): `null_pipeline` `MarketFrame`(변환, 방향)·`DEFAULT_MARKET_FRAME`·`DEFAULT_MARKET_COLUMN`, `SyntheticSpec.market_column` / `market_frame`, `PlantInputs.frame`, `_stable_beta_tilt(..., frame)`(수준 = STABLE_DELTA_BARS 행의 평균, 방향 -1 = g의 부호를 뒤집음), `null_plant_inputs` / `calibrate_plant` / `plant_zero`의 `market_frame`, 패널의 열 이름 바꾸기와 태그 `:mc[열]`, `:mf[변환,방향]`; `paired_harness.Harness(market_column=, market_frame=)`. **새 심는 모양을 더하지 않았다**: `TILT_SHAPES` / `PLANT_WARMUP` / `PLANT_ORDER`는 E7의 등록 다이제스트에 들어 있어 모양을 더하면 그 값이 바뀐다(확인 후 방향을 바꿨다). 기본값이면 예전 시장·태그와 같다(기존 하네스 테스트 155개 그대로 통과). 종목별 입력 모양과 적은 종목 수의 시장은 4단계가 닫혀 만들지 않았다.
- 6단계(측정 모듈과 도구): `validator/source_recovery.py`(`CardSpec`, `draft_spec`, `SPECS` = 모두 None, `settings` / `digest`, `oracle_tail`, 판정은 ⑤의 함수 그대로), `tools/measure_source.py --card <id> --trial {setup,signal,null}`, `funnel_power.CARD_SEEDS` 101..112를 `REGISTERED_SEEDS`에(거부 문구 "56..92, 101..112"). **계획과 다른 점**: 도구에 등록 경로(등록 문서·setup sha 고정, 고정 작업 폴더, `--report`의 판정 출력)를 넣지 않았다. `--trial` 없는 호출은 모두 exit 3이라 계획의 "등록 전에는 시험만"은 지켜지지만, 등록 경로의 코드는 `srcloop2b`가 써야 한다. 테스트 `tests/validator/test_source_recovery.py` 16개, `test_source_tool.py` 24개(**구현을 먼저 썼다**: 실패 먼저 확인은 하지 않았다). `uv run pyright tools/measure_source.py` 0 errors. 게이트 5,353 passed, 커버리지 95.83 %.
- 7단계(시험 실행, seed 9, csh, 카드 하나씩): 기록 `docs/measurements/2026-12-30-source-cards-trials.md`. 세 카드 모두 setup 적합(문제 없음), z4 신호 10묶음 평균 8.4~9.4초, 중립 null 5묶음 7.8~7.9초, 메모리 약 350 MB, setup 8분. `fng`와 `onchain`의 setup 숫자는 서로, 그리고 ⑤의 seed 9 시험과 같다(같은 틀을 같은 씨앗으로 심는다): 하네스는 이 카드들을 ⑤와 구별하지 못한다. 후보·판정 필드는 읽지 않았다.
- 8단계(기록): `docs/operations.md` §48, `CLAUDE.md` Project map 항목.
- 2단계 잔여(대장 다시 내기, 파일 이름만): `qr-data/run/source-inventory/rows-20261230T091532Z.jsonl`. 열린 카드의 데이터셋은 두 창을 모두 덮는다(w1 / w2에 파일이 있는 달): `alternative.fng_1d` 36 / 19, `deribit.funding_1h` 36 / 19, `coinmetrics.asset_1d` 36 / 19. 막힌 카드: `deribit.dvol_1h` 22 / 19, `binance.cm.bulk.klines` 29 / 19(창 안 종목 46), `binance.um.bulk.agg_flow_1m` 36 / 19(종목 5 / 4, 커버리지 0.059 / 0.041). 2차 받기: `coinbase.candles_1m`은 10쌍 모두 lake에 있다(36 / 19), `bybit.trading_flow_1m`과 `deribit.trades_flow_1h`는 아직 폴더가 없다(유닛 `qr-srcloop-fetch` 가동 중, 디스크 62 GB).
- 8단계 리뷰 반영(`code-reviewer` ship, 지적 3; `docs-drift` 5; `result-verifier` 재집계 일치): (1) 계열이 기본이 아닌 틀로 심은 신호를 찾는지의 테스트가 없었다 → `test_the_family_of_a_card_earns_on_the_frame_the_harness_plants_and_loses_on_its_mirror`(`dfund_beta`가 (수준, -1) 시장에서 벌고 거울 시장에서 잃는다); (2) 틀 값이 검증되지 않았다 → `null_pipeline.market_frame_problem`(`SyntheticSpec`, `_stable_beta_tilt`), 입력의 틀이 사양의 틀과 다르면 `_planted_tilts`가 거부, 빈 `market_column` 거부; (3) `--small` setup의 강도를 전체 보류 구간의 시험이 쓸 수 있었다 → `read_strengths`가 적합 일수를 확인. (1)(2)는 테스트가 먼저 실패했고 (3)의 테스트는 고친 뒤에 썼다. 문서: 등록 씨앗 범위 "56..92"만 적힌 주석 넷과 운영 문서 한 줄, `null_pipeline` docstring, `CLAUDE.md`(실패 경로 93..100, 대장 다시 낸 결과, 소요 추정 4.3시간), 측정 문서의 재집계 절. 고치지 않은 것: 등록된 도구 `tools/measure_source5.py`와 `tools/measure_cost_defect.py`의 "never 56..92" 문구(등록 도구는 손대지 않는다; 거부 자체는 `trial_seed_problem`이 101..112도 한다).
- 재집계(7단계와 카드의 파일 이름 집계): `result-verifier`가 쓴 스크립트를 주 세션이 csh로 실행, 모두 일치. 소요 추정만 4.4~5.2시간 → 약 4.3시간으로 고쳤다.
- 9단계 닫기: 리뷰 반영 뒤 게이트 5,360 passed, 커버리지 95.83 %. 4단계는 계열을 만들지 않고 닫았다(위 4단계 기록: 두 카드 `blocked`). 계획과 다른 점: 계열 넷 → 셋(DVOL 카드 막힘), 종목별 틀과 종목별 하네스 모양 없음, 도구의 등록 경로 없음(`srcloop2b`), 5·6단계는 단계별 커밋 대신 한 커밋. 계획을 닫은 뒤의 재리뷰에서 지적이 나오면 새 승인으로 고친다.

## srcloop2b (2026-12-30 시작; 계획 `docs/plans/2026-12-31-srcloop2b.md`)
- 1단계: `srcloop2` 재리뷰의 남은 지적 둘. `test_the_level_gate_is_the_seven_row_mean_against_its_last_fifty_five`(기울기의 코드 없이 쓴 기준과 행마다 같고, 창이 한 칸 다른 네 변형은 모두 어딘가 다르다), `search/preregistration.py`의 씨앗 범위 주석.
- 2·3단계(한 번에 구현, 계획은 두 번의 게이트·리뷰로 적었다): `tools/measure_source.py`의 등록 경로 — 등록 문서 한 장(`REGISTRATION_DOC`, `REGISTRATION_SHA256`), 카드별 `SETUP_SHA256`, `registered_call_problems`, `pinned_setup_problems`, `setup --registered-setup`(카드의 씨앗으로 한 번, 문제가 있으면 기록으로 남기고 exit 3), `--check-only`, `--max-hours`, `--report`(`render`; 판정은 ⑤의 함수). `source_recovery.SPECS`에 세 카드의 사양(= 카드 목록과 코드가 주는 것; digest fng `0aa4241a…`, dfund `96ee771b…`, onchain `a26d0f61…`를 테스트로 핀). 핀이 None이라 지금은 비시험 호출이 모두 exit 3이다. 등록 경로의 테스트는 구현 뒤에 썼다.
- 2·3단계 리뷰(`code-reviewer`: 한 건 고치면 ship): (중간) 실제 시작 점검을 보는 테스트가 "이 작업 트리는 등록 커밋이 아니다"에 기대어, 등록 커밋 자체에서는 CI가 실패했을 것이다 → 커밋·트리 단언을 뺐다(그 점검은 `start_problems` 자신의 테스트가 본다). (낮음) `source_recovery.py`와 도구의 낡은 설명 둘. 세션이 끊겼다 재개된 뒤 게이트의 전면 실행이 두 번 exit 1이었고(출력 끝이 잘려 테스트 이름 미확인), 같은 내용의 다른 여섯 번은 통과했다: 원인 미확인.
- 4단계(등록 setup, 2026-12-30 21:47~22:11 KST, 커밋 `4ebc859`의 깨끗한 트리, csh, 셋 다 exit 0, 문제 없음): `fng` 씨앗 101 강도 0.005153 / 0.007707, 강도 0 구간 −0.032~+0.051; `dfund` 103, 0.004876 / 0.007619, −0.034~+0.048; `onchain` 105, 0.005150 / 0.007772, −0.047~+0.034. 읽은 것은 적합 기록뿐이다.
- 5단계(등록): 등록 문서 `docs/measurements/2026-12-31-source-cards-registration.md`, 도구의 핀(문서와 setup 셋의 sha256), ADR-094 보강 2, 운영 문서 §49. 재리뷰가 찾은 시험 테스트 한 줄("등록 문서가 없다"에 기댐)을 같이 고쳤다. 검정력 표는 독립 가정의 계산이다(카드 하나의 값은 ⑤의 등록 문서와 같은 계산).
- 5단계의 리뷰(2026-12-30): `code-reviewer` 결함 없음(ship), `result-verifier`가 검정력 표 45개 값과 건수 기준(회수 4건, 오라클 39건)을 정의에서 다시 계산해 모두 일치, `docs-drift` 실제 모순 없음(보강 4건 가운데 셋 반영; 카드 목록 설명 문서 `docs/source-cards/2026-12-30-cards-r1.md`는 이 계획의 변경 범위 밖이라 그대로 둔다: "등록이 아니다"는 그 목록 자체에 대해 여전히 참이다).
- **게이트의 간헐 실패의 원인을 찾았다**: `tests/validator/test_source_tool.py`의 모듈 범위 픽스처가 `setup_problems`를 "문제 없음"으로 바꿔 둔 채 유지해서, 실제 점검에 기대는 테스트 둘이 같은 워커에서 그 뒤에 돌면 실패했다(xdist의 배분에 따라 갈림). 두 테스트가 실제 함수를 명시해 되돌리게 고쳤다. 2~3단계에서 "미확인"으로 남긴 두 번의 실패도 같은 것이었을 가능성이 높다(그때의 출력은 남지 않아 확정하지 못한다).
- 6단계(등록 측정, 2026-12-30 23:26 ~ 2026-12-31 13:07 KST, csh 유닛 `qr-src-measure`, 고정 트리 `cbbdc1d`): 첫 시작은 유닛의 PATH에 `uv`가 없어 exit 127(행 0개), `--setenv=PATH=...`으로 다시 시작. 2026-12-31 02:00쯤 기계가 재부팅됐다(원인 미확인): `fng`의 네 행 파일(129 / 64 / 888 / 20)이 온전함(깨진 줄·중복 키·NUL 0), setup sha와 트리 그대로, `--check-only` 통과를 확인하고 사용자 지시로 02:12에 같은 `SRC_START`로 다시 시작했다. 그 뒤 hook의 세션 추적 파일이 사라져 Stop hook이 턴마다 "미확인"을 알렸다(측정 중이라 게이트를 돌리지 않았다). 13:07 "DONE: all three cards complete", 5,907행.
- 6단계(판정, 2026-12-31): 세 카드가 모두 끝난 뒤 `--report`를 카드마다 한 번. **셋 다 "시험 가능한 정보원: 예"**: `fng` 13 / 129(오라클 70) (a) 0.1857, `dfund` 26 / 129(오라클 53) (a) 0.4906, `onchain` 13 / 129(오라클 68) (a) 0.1912; 귀무의 R0 거짓 후보는 `onchain`만 1 / 888씩, 최종 통과는 모두 0.
- 7단계(기록): 판정 문서 `docs/measurements/2026-12-31-source-cards-verdict.md`, ADR-094 보강 3, `docs/operations.md` §49(시작 명령에 `--setenv=PATH=...`, 재부팅 뒤 절차, 끝남), `CLAUDE.md` Project map 항목. 등록 문서는 고치지 않았다(sha256 `4d42b4fb…ddb8` 그대로).
- 7단계의 재집계와 점검(2026-12-31): `result-verifier`가 쓴 스크립트(표준 라이브러리만, 판정 코드 없이)를 주 세션이 읽고 csh로 실행해 판정 숫자·키·메타 필드·초 합이 모두 일치. `docs-drift`는 실제 모순 없음, 낮은 표현 지적 5건을 모두 반영(판정 문서의 `--report` 시각 13:14, 보강 2의 상태 줄에 보강 3 안내, §49의 "끊기면" 문장과 제목, `CLAUDE.md`의 재부팅 시각과 "Next"의 근거: 2026-12-31 사용자의 지시이고 아직 계획·ADR이 아니다). 게이트 5,383 passed.
- 8단계 닫기(2026-12-31): 7단계와 한 커밋으로 닫는다(계획은 두 커밋으로 적었다; 문서만의 변경이고 지적을 모두 반영한 뒤다). 남긴 것: `docs/source-cards/2026-12-30-cards-r1.md`에 판정으로 가는 안내가 없다(이 계획의 변경 범위 밖); `tests/validator/test_source_tool.py`의 여유 메모리 순서 의존 한 곳; 재부팅의 원인 미확인; Gotchas는 40줄이라 더하지 않았다(후보: "`systemd-run` 유닛은 `--setenv=PATH=...` 없이는 `uv`를 못 찾고 재부팅하면 사라진다"). 다음 계획은 계획서의 `srcloop3`가 아니라 데이터 작업(벌크 이식부터)이다: 2026-12-31 사용자의 지시(데이터 작업을 v6 등록 전에 모두 끝낸다).

## bulkport (2026-12-31 시작; 계획 `docs/plans/2026-12-31-bulkport.md`, 데이터 계획 1 / 6)
- 1단계(읽기 전용 측정): 기록 `docs/measurements/2026-12-31-bulkport.md` 1절. 여유 64.6 GB, 가드(50 GB) 위의 폭 14.6 GB, 수집기의 하루 증가 약 0.6 GB(위로 치우친 어림값), 남은 받기 약 5 GB 안팎(어림): 멈춤 조건이 아니라 진행. **그 어림값이면 3~4주 뒤 벌크가 가드에서 멈춘다**(공간은 사용자 결정, 정확한 증가량은 계획 ⑥).
- 2단계: `bulk/s3.py` `listing` — 테스트 5개가 먼저 실패(IndexError, 끝없는 재요청)한 뒤 수정. **계획과 다른 점**: marker는 `NextMarker` → 그 쪽에 .zip이 있으면 마지막 .zip 키(예전 그대로) → 없으면 그 쪽의 마지막 키. 계획은 "마지막 키"만 적었지만 그러면 범위 밖의 기존 테스트(`tests/bulk/test_extras.py`의 marker 단언)를 고쳐야 해서 예전 동작을 남겼다(S3는 marker 뒤의 키를 주므로 빠지는 키는 없다). 잘렸는데 키가 없거나 marker가 그대로면 `httpx.HTTPError`.
- 3단계: `tools/bulk_universe.py` — `--root`(없으면 `default_data_root()`), `main(argv, client=, sleep=)`와 `write_universe`, 자체 `list_s3`도 같은 규칙. 테스트 `tests/tools/test_bulk_universe.py` 5개가 먼저 실패했다(그 가운데 하나는 내 기대값이 틀려서 한 번 더 실패: 구성원은 **앞 달**의 거래대금 순위라 첫 달은 비어 있다; 코드는 그대로이고 기대값을 고쳤다). 계산은 바꾸지 않았다. pyright 0.
- 4단계: 유닛 여덟 파일(`qr-bulk-universe`, `qr-bulk-download`, `qr-data-queue`, `qr-external-fetch`의 서비스와 타이머), 테스트 `tests/deploy/test_bulk_units.py`(**유닛을 먼저 썼다**: 실패 먼저 확인은 하지 않았다), 운영 문서 §50. `install_systemd_units.sh`는 고칠 것이 없었다. 외부 받기의 원천 목록에 `defillama`를 넣었다(⑤의 자료가 계속 갱신돼야 한다); `deribit-rv`·`announcements`·`coinalyze`는 넣지 않았다(등록만 된 데이터셋은 계획 ④, Coinalyze는 키).
- 4단계 리뷰(`code-reviewer`: ship, 지적 3건 모두 반영; systemd의 종료 코드 규칙은 `man systemd.service`로 확인): (1) 작업 트리 조건이 저장소 전체를 봐서 문서만 고쳐도 건너뛰었고, 월 1회 유닛은 그러면 한 달을 조용히 놓친다 → 조건을 `src tools pyproject.toml uv.lock`으로 좁히고, 월 유닛은 3~7일에 매일 시도하되 이번 달 파일이 있으면 건너뛴다(둘째 `ExecCondition`); (2) git의 오류 종료(128 등)도 1..254라 "건너뜀"으로 읽혔다 → 0·1 이외는 255(실패); (3) `bulk_universe.py` `list_s3`의 이어가기 줄에 테스트가 없었다 → 2쪽 테스트(`NextMarker` 있음 / 없음). 조건 스크립트는 유닛 파일에서 꺼내 임시 저장소에서 실제로 실행하는 테스트로 묶었다(코드 수정 → 1, 문서만 수정 → 0, 저장소 아님 → 255, 이번 달 파일 → 1). 새 `# noqa: S603` 둘(임시 폴더의 git과 sh; 기존 `tests/deploy/test_systemd_units.py`와 같은 방식, 이유 적음).
- 재리뷰(`code-reviewer`: ship, 낮은 지적 2건 반영): 월 유닛의 재시도를 3~28일로 넓혔다(달 조건이 중복 실행을 막으므로 비용이 없다; 며칠씩 코드가 미커밋인 때가 있다), 테스트의 `shell_of`가 이스케이프되지 않은 `%`·`$`를 거부한다. 범위 밖으로 남긴 것(미확인): `bulk_download.py`의 완료 표시가 3일에 원천이 아직 올리지 않은 전월 파일을 다음 유니버스 파일까지 놓칠 수 있다, `bulk_universe.py`의 `write_text`가 원자적이지 않다(둘 다 기존 코드, 계획 ④에 제안). 1~4단계의 커밋은 `7c7e369`(CI run 52908666917 성공)이고, 이 재리뷰의 두 반영은 그 다음 커밋에 들어 있다.
- 5단계(가동, 기록 문서 2절): 유니버스 파일 `universe-20261231.json`(합집합 642), 유닛 23개 설치, 타이머 넷 enable. `qr-bulk-download` 첫 회차 exit 0(408개만 새로 받음, 실패 0). `agg_flow_1m`은 ETHUSDT 2021-11부터 이어짐(15분 동안 최대 상주 895 MB). **새로 찾은 것: 외부 받기가 Bybit 하루 파일에서 최대 4,463 MB를 썼다(RAM 7.7 GB, 시스템 여유가 한때 1,526 MB)** → 그 유닛을 멈추고 `OOMScoreAdjust=500`·`MemoryMax=5G`·`MemorySwapMax=0`을 넣었다(계획에 없던 줄, 범위 안의 파일; 도구를 나눠 읽게 고치는 것은 범위 밖).
- 6단계: 가드 숫자는 고치지 않았다(규칙에 해당하지 않음: 다시 멈추지 않았다).
- 7단계 앞부분(2026-12-31 저녁, 기록 문서 3절): `agg_flow_1m`이 두 회차로 끝났다(exit 0, 가드로 멈춘 적 없음, 로그의 프로세스 메모리 최대 489 MB: 가드 숫자 확정 유지). 운영 문서의 남은 두 줄(원천 순서, 되돌리기의 `qr-bulk-universe.service`)을 고쳤다. **새 결함 F-036**: 매일 받는 DefiLlama가 연구 창 달(`ALL`: w1 2개, w2 12개 달)에 새 판을 썼다 → 유닛을 멈추고 원천 목록에서 `defillama`를 뺐다(새 판은 지우지 않음; 읽을 판의 고정과 다시 쓰지 않는 규칙은 계획 ③ / ④에 제안). Deribit 체결과 Bybit의 두 회차 진행은 아직 없다: 2027-01-01 06:20 회차 뒤에 확인하고 닫는다.
- 7단계 보강(2026-12-31 19:05): 리뷰 지적대로 전체 이력을 다시 받는 `fng`·`coinmetrics`·`dvol`·`deribit-funding`도 유닛에서 뺐다(남은 원천 `coinbase deribit-trades bybit`; 다섯의 새 달은 판 고정 규칙이 생길 때까지 쌓이지 않는다). 커밋 `6618c2d`(CI 52940671650)가 DefiLlama 제외와 기록.
- 7단계 끝(2027-01-01 오전, 기록 문서 4절): **새 결함 F-037**: 외부 받기의 첫 회차가 13시간 51분 뒤 Bybit BTCUSDT 2025-01의 하루 파일에서 `MemoryMax=5G`에 닿아 죽었다(`Result=oom-kill`; 수집기와 다른 유닛은 영향 없음). 죽은 달은 처음부터 다시 받으므로 그대로 두면 매일 반복된다 → 유닛에서 `bybit`을 뺐다(남은 원천 `coinbase deribit-trades`, 한도는 올리지 않음). 둘째 회차(09:16, 손으로 시작)는 끝난 달을 건너뛰고 Deribit BTC 선물 2025-10을 잇고 있다(최대 751 MB). 타이머 넷 enable, 실패 유닛 0, 대장 다시 냄. **닫는 조건 중 Bybit은 채우지 못했다**(BTCUSDT 2024-12까지, ETHUSDT 없음; 도구 수정은 범위 밖이라 계획 ④로 넘긴다). Deribit 체결은 진행 중이고 타이머가 깨운 회차의 이어받기는 아직 보지 못했다. 운영 문서 §47(손 받기는 `--sources`를 반드시 적는다)·§50을 고쳤다.
- 7a·7b(2027-01-01 낮, 계획 개정과 재승인: 사용자 지시 "Bybit 메모리 문제는 넘기지 말고 나눠 받게 고친다"): **F-037의 원인을 다시 쟀고 앞의 설명이 틀렸다.** 하루 파일 하나는 최대 0.8~1.6 GB였고, 받은 압축 파일이 전체 GC 때까지 남아 날마다 하나씩 쌓인 것이 원인이다(같은 날 40번: 날마다 +90 MB → 33번째에 3 GB). Bybit은 받으면서 나눠 읽게(`bybit_flow_from_stream`, `fetch_bybit_day`의 스트림), Deribit은 받으면서 시간 단위로 줄이게(`fetch_deribit_hours`) 고쳤다: 고친 뒤 같은 날 40번이 167~185 MB로 평평하다. 옛 경로와 같은 결과를 내는 테스트 16개를 더했다. 유닛에 `bybit`을 되돌렸다(한도 5 GB는 안전망으로 유지). 7a의 게이트는 7b의 게이트와 한 번에 돌렸다(5,448 passed). 기록 문서 5절, F-037 다시 씀, 운영 문서 §50 정정.
- 7b 리뷰 반영(2027-01-01 13:20, 커밋 `8a0f343` 뒤; `code-reviewer`: ship, 낮은 지적 3건): (1) gzip 멤버 뒤의 0 바이트 패딩을 옛 읽기처럼 건너뛴다(테스트가 옛 읽기와 견준다; 실제 파일에 패딩이 있는지는 미확인), (2) 기록 문서 5절의 "비트까지 같다"를 "같은 조각 크기에서"로 고쳤다(조각 크기가 64 → 8 MiB로 바뀌어 고치기 전에 받은 값과는 합의 끝자리가 다를 수 있다), (3) 유닛 주석의 Deribit 2.96 GB가 둘째 회차의 값임을 바로 적었다. 유닛의 원천 순서를 `coinbase bybit deribit-trades`로 바꿨다: Deribit 체결이 한 달에 한 시간쯤이라 그 뒤에 두면 Bybit이 며칠 뒤에야 시작한다. 고친 코드의 첫 가동(12:53~): 19분 동안 유닛 최대 메모리 176 MB(고치기 전 같은 구간은 수백 MB에서 2.96 GB까지 늘었다).
- 7c(2027-01-01 오후, 기록 문서 6절): 고친 코드의 가동에서 Bybit이 죽었던 2025-01을 지나 2025-03까지(유닛 최대 224 MB), Deribit이 BTC 선물 2025-12 한 달을 썼다: 닫는 조건 (가)(나) 충족, (다) 타이머 회차의 이어받기는 아직. **새 결함 F-038**: Bybit 파일에 2025-04-16부터 `RPI` 열이 붙어 그 뒤의 모든 날이 거부됐다(메모리 수정과 무관, 옛 코드도 같다) → `parse_bybit_chunk`가 10열·11열을 받고 머리줄을 아는 두 가지로만 받게 고쳤다. `RPI` 뒤의 체결 집합이 같은 정의인지는 미확인(계획 ③ / ④). 승인 방식: 사용자 지시로 `CLAUDE_LOST_APPROVAL=notify`를 켰다(설정 저장소의 게이트는 그동안 실패로 나온다: 최종 목표 뒤에 되돌린다).
- 7d(2027-01-01 17:00): F-038 수정(`0d1d93e`, CI 53105539011) 뒤 유닛을 다시 시작해 Bybit이 2025-04를 넘어 2025-09까지 썼다(유닛 최대 236 MB). 운영 문서 §50에 "원천의 파일 형식이 바뀌면" 절차를 더했고, 리뷰의 낮은 지적(10열 뒤 11열 거부, CRLF 머리줄)을 테스트로 고정했다. 사용자 지시로 `CLAUDE_MAX_FILES_WITHOUT_PLAN`도 임시로 풀었다(최종 목표 뒤 되돌림). 남은 것: 닫는 조건 (다) 타이머 회차의 이어받기(2027-01-02 06:20 이후).
- bulkport 닫음(2027-01-01 17:25): 닫는 조건 (가)(나) 충족, (다) 타이머 회차의 이어받기는 계획 `univ3` 1단계로 넘김(승인된 변경). 다음: `docs/plans/2027-01-01-univ3.md`(유니버스 v3, 데이터 계획 2 / 6의 앞부분).
- univ3 1단계(2027-01-01 17:37): 시작 전 측정에서 **멈춤 조건에 해당**: 새 유니버스 파일에서 만든 v2 구간이 카탈로그의 v2 행과 과거 달에서 다르다(F-039: 원천에서 ANTUSDT·NUUSDT의 이력이 사라져 그 달들의 100위 자리가 바뀜; 같음 554, 끝만 다름 26, 다름 9, 카탈로그에만 2). v3의 바탕을 "카탈로그에 얼어 있는 v2 행 + 그 뒤 달만 새 파일"로 바꾸는 개정 계획을 다시 제시한다. 타이머 회차의 이어받기는 2027-01-02 06:20 뒤에 본다.
- univ3 2 ~ 4단계(2027-01-01 밤, `813e181`, CI 53120517562): `catalog/universe_v3.py`, `load_universe_v3`, `tools/universe_v3.py`. 리뷰 세 번: 첫 리뷰의 결함 다섯(월말 적재 뒤 이탈이 과거 변경으로 거부됨, 전날에 봉이 없어도 복귀, 갱신이 새 구간의 전날을 받지 않음, 미게시 날을 영구히 "봉 없음"으로 기록, 일별 목록의 429), 둘째의 하나(하루 간격 갱신의 미게시 판별)를 테스트로 재현해 고쳤고 셋째는 지적 없음.
- univ3 5단계(`4f5e9d1`, CI 53130502554): `--universe v3`, `v3_catalog_problem`, 자료 도구 여섯의 `--rule v2|v3`(하위 에이전트 작성, 메인이 검토). 리뷰 지적: v3 캠페인의 후보가 v2 구성원으로 판정될 수 있다 → `validator_hold`로 제출을 막음. **남김(범위 밖)**: `tools/submit_candidates.py`는 유니버스를 보지 않는다 → ②b의 첫 항목.
- univ3 6단계(`ac1885b`, CI 53137178295, 리뷰 생략 `Review-Skipped`: 상수·목록·테스트): 제외 목록 v3 고정(263 + 18). 실행(csh): `daily --as-of 2026-12-31`(요청 11,061) → `spans` → 카탈로그 복사 → `load-catalog --apply`(1,466행). 멈춤 조건에 닿은 두 숫자(꼬리 첫 달 교체 28 / 18, w1 222일 대 F1의 122일)는 원인을 확인한 뒤 진행: 월별 교체는 평소 22 ~ 39, 차이는 0인 날 뒤에 파일이 끝난 LUNA·LEND의 봉 없는 날 104일. `result-verifier`의 스크립트를 메인이 읽고 csh로 실행: 전부 일치. 기록 `docs/measurements/2027-01-01-universe-v3.md`.
- univ3 7단계: ADR-095, `docs/operations.md` §51, `CLAUDE.md`. 계획과 달라진 점: 실행 순서는 `exclusions → daily → spans`(`daily`가 목록을 읽는다); 종목 행 추가는 0개였다; `validator_hold`는 리뷰가 찾아 더한 것이다. 남은 것: 1단계의 타이머 회차 이어받기 확인(2027-01-02 06:20 뒤).
- univ3 F-040(2027-01-02 09:00): v3의 날짜 파일을 `bulk/`에 쓴 탓에 05:10의 `qr-bulk-download` 회차가 그 파일을 유니버스 파일로 집어 실패했다(내 결함). 날짜 파일을 `run/universe-v3/`로 옮기고(코드·실제 파일) 테스트로 고정. 벌크 받기 한 회차를 놓쳤고 자료 손상은 없다.
- univ3 1단계(2027-01-02 09:30): 06:20의 타이머는 앞 회차(2027-01-01 16:22 시작)가 아직 돌고 있어 새 회차를 시작하지 않았다. 계획대로 돌던 회차를 09:21에 한 번 멈추고 같은 유닛을 다시 시작해 확인했다: 상태 파일의 항목 5,910개 중 끝난 5,905개는 그대로이고 새로 받은 것은 마지막 달(2026-12)의 Coinbase 5개뿐이다(이름과 시각만 읽었다). 타이머가 직접 깨운 회차는 보지 못했다(타이머는 같은 유닛을 시작할 뿐이다).
- univ3 닫음(2027-01-02). 다음: ②b(validator·모의매매의 v3 전환; 첫 항목 = `tools/submit_candidates.py`의 유니버스 확인).
- univ3 닫은 뒤의 전체 범위 리뷰(2027-01-02, 판정 ship, 지적 셋): (1) `--as-of`가 유니버스 파일의 마지막 달을 넘어도 막지 않아 다음 달 갱신이 영구히 거부될 수 있었다 → `as_of_problem`으로 `daily`와 `compute`가 거부(테스트 먼저; 옛 코드에서 실패 확인). (2) 적재와 기록 쓰기 사이의 중단, (3) 끝내 게시되지 않는 기준일: 코드는 그대로, `docs/operations.md` §51 10 / 11번에 절차로 적음((3)은 ⑥에서 규칙 결정). 이미 올린 v3 행은 기준일 2026-12-31(마지막 달 말일)이라 해당 없음.
- univ3b 1~5단계(2027-01-02, `9a849fd`, CI 53239862756): validator·제출·모의매매·종목 내보내기의 v3 전환. 게이트 5,606 passed, 95.89 %. 리뷰 `code-reviewer` 3회 + `security-auditor` 1회, 지적은 테스트 먼저 쓰고 고침: 유니버스 보류 중에도 손절·죽은 봉·이탈 청산은 돈다(`hold_only`), `process_pending`의 `universe` 필수, 종목의 `venue` 검사, 홀드아웃 패널마다 재검사와 `UniverseMoved`, 작은 JSON 읽기 상한, 판정된 실험의 요청만 읽기. 계획과 달라진 점: 조기 게이트(`gate_universe_problems`)와 `universe_invalid`를 더했다; `tests/d0`·`tests/capture`는 고칠 것이 없었다.
- univ3b 6단계(2027-01-02 12:17 KST): `--check-universe` 종료 코드 0; 종목 파일 v2 사본 → v3 내보내기(64 → 54종목, +18 / −28; 빠진 것에는 12월 순위에서 밀린 살아 있는 종목도 있다: 계획의 가정보다 넓다); D0의 다음 회차 한도 안(최대 62 / 120), 오류 0, 실패 유닛 0; 독립 재계산 일치(스크립트는 검증 에이전트, 실행은 메인 세션이 csh로). 기록 `docs/measurements/2027-01-02-univ3b.md`.
- univ3b 7단계: ADR-096, `docs/operations.md` §52와 §27.4 / §42 / §43 / §51의 해당 줄, `docs/d0.md`, `CLAUDE.md`; `docs-drift` 지적 11건 반영(요약 키 이름, 오류 문구, docstring 셋). 남긴 것(③ 이후): 데이터 큐의 `external` 항목이 `fetch_external.py`를 기본 소스(fng·coinmetrics·dvol)로 부르는 경로(지금 상태는 `done`이라 돌지 않는다; F-036의 둘째 경로), 승격 시점(tradepath4), J 블록의 고정 지점.
- vintage(2027-01-02, `ffe4749` CI 53257070222, `3741466` CI 53258879271, ADR-097, 기록 `docs/measurements/2027-01-02-vintage.md`): 연구가 읽는 외부 자료의 판을 달마다 고정. 첫 설계(기준 시각)는 리뷰에서 버리고 다시 승인받음. 게이트 5,636 passed, 95.92 %; 리뷰 3회(마지막 ship), 유닛 커밋은 `Review-Skipped`. 실제 루트: 다섯 소스를 손으로 두 번 받음(각 약 6분, 최고 143 MB), 2,672개 달 고정 / 376 대기, 패널이 읽는 w1 / w2의 고정 안 된 파일 0, 두 번째 수집 뒤 기록 그대로, 독립 재계산 일치. 편차: 게이트를 단계마다가 아니라 묶어서 돌림; 유닛이 돌고 있어 유닛을 통하지 않고 손으로 받음(유닛 회차의 `ExecStartPost`는 미확인); 실패 확인 중 테스트가 수집 도구를 한 번 실제로 실행(임시 루트, 실제 루트에 쓴 것 0). 남은 것: ADR-097 한계 (iv)(v)(vi), ③b.
- srcaudit 1~4, 6단계(2027-01-02, `ff358d0`, `c8e6a91` CI 53269965001): 외부 열의 값 감사. 실제 루트 4,526개 키, 독립 재계산 19개 점검 불일치 0. 열린 카드의 네 열은 깨끗하다(패널 null 최대 0.36 %). DefiLlama가 31일 넘은 날도 고쳐(서로 다른 426일 중 372일, 1e-3 이하) 계획의 멈춤 조건에 닿았고, 사용자 결정으로 7일 유지 + 뜻 정정(ADR-097 보강 1). 실제 보고를 본 뒤 고친 결함 하나: 보고서의 `longest_run`이 달들의 합이었다. 발견 S-1(거래가 끝난 COIN-M 계약 여덟의 거래량 0 봉)은 ④로. 남은 것: 5단계(Deribit 체결의 w1 공백; 수집 유닛이 그 소스를 끝낸 뒤).
- srcaudit 5단계(2027-01-02): Deribit 체결의 w1 공백은 원천의 변경이다(2026-12-10부터 공개 이력 2년, 공지 원문 확인; 요청 하나는 0건). `deribit_opt_*` 네 열을 패널·연산자·자료 요구에서 뺐다(테스트 먼저; 모든 shard 키가 바뀐다, 값과 spec 해시는 그대로). F-041(빈 달을 받음으로 적음)은 ④로. 편차: 유닛이 도는 중에 요청을 보냄(사용자 승인), 보류 구간인 2024-11 파일의 시각 열을 읽음(행 수와 첫 시각만).
