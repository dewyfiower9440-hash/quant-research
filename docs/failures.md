# 장애·실패 이력

형식: 번호, 날짜, 작업 번호, 증상(원문 오류 메시지), 재현 방법, 원인 가설, 분석, 수정, 재검증, 시도 횟수, 상태(해결/BLOCKED).
같은 방식이 두 번 실패하면 BLOCKED로 표시하고, 서브에이전트로 독립 분석한 결과를 함께 적습니다.

## F-001 (2026-11-08, 작업 1) 작업 폴더 삭제 명령 차단
- **증상:** `rmdir /c/dev/quant-research`가 Claude Code 내장 안전 검사에서 거부됐습니다(작업 디렉터리 삭제로 분류).
- **원인:** 안전 검사가 작업 공간 디렉터리 삭제를 사람의 승인 없이 막습니다. 의도된 동작입니다.
- **분석:** 삭제는 필요하지 않았습니다. scaffold의 검사 조건은 `root.exists() and any(root.iterdir())`라서 빈 폴더를 허용합니다(`C:\dev\tools\scaffold\new_project.py:591`).
- **수정:** `docs/`만 옮기고 빈 폴더에 생성했습니다. 우회 시도는 하지 않았습니다.
- **재검증:** scaffold 정상 생성, `docs/` 복원 확인
- **시도 횟수:** 1
- **상태:** 해결

## F-002 (2026-11-08, 작업 2) Phase 0 측정 스크립트 Polars 집계 오류
- **증상:** `polars.exceptions.DuplicateError: column with name 'px' has more than one occurrence`. 발생 위치는 `tools/phase0_probe.py`의 `probe_compute`입니다.
- **재현:** `uv run python tools/phase0_probe.py --ws-seconds 30`
- **원인:** `agg(pl.col("px").mean(), pl.col("px").std())`의 두 결과 컬럼 이름이 모두 `px`라서 중복됐습니다. 제 코드 실수입니다.
- **수정:** 각각 `.alias("px_mean")`, `.alias("px_std")`를 붙였습니다.
- **재검증:** 같은 명령을 다시 실행합니다(결과는 `test-results.md`).
- **교훈:** Polars에서 같은 컬럼에 여러 집계를 걸 때는 alias가 필수입니다.

## F-003 (2026-11-08, 작업 3) 테스트 작성 오류: fsync 횟수 기대값
- **증상:** `test_segment_fsyncs_every_n_lines_and_on_close`가 `assert (2 - 0) == 1`로, `..._when_time_interval_elapses`도 비슷하게 실패했습니다.
- **원인:** 테스트 쪽 실수입니다. 세그먼트는 첫 쓰기 때 열리고(lazy open), 그때 헤더를 쓰면서 fsync를 1회 합니다. 그런데 테스트는 이 호출을 기준선(base)에 넣어 빼려고 했고, 열기 전에 기준선을 쟀기 때문에 셈이 틀렸습니다. 구현은 설계대로 동작했습니다.
- **수정:** 기준을 완화하지 않았습니다. 대신 헤더, N줄, 시간 창, close 각각의 fsync를 **총 호출 횟수로 정확히** 확인하도록 고쳤습니다.
- **재검증:** 10 passed
- **상태:** 해결

## F-004 (2026-11-08, 작업 3) ws 프로세스 heartbeat가 메시지가 많을 때 기록되지 않음
- **증상:** 1시간 실측을 시작하고 30초 뒤 `C:\dev\qr-data\run\`에 `rest.heartbeat.json`은 있었지만 `ws.heartbeat.json`은 없었습니다.
- **원인:** `ws_main`이 `health.write()`를 수신 타임아웃(10초 동안 메시지 없음)일 때만 호출했습니다. 청산 메시지가 계속 들어오면 heartbeat가 영원히 기록되지 않습니다. 이대로면 모니터(작업 10)가 정상 프로세스를 죽은 것으로 판단합니다.
- **수정:** 마지막 기록 후 `heartbeat_s`(10초)가 지나면 메시지가 계속 오더라도 heartbeat를 씁니다. 회귀 테스트 `test_ws_main_writes_heartbeat_while_messages_keep_arriving`(수정 전에는 실패 확인)를 추가했습니다.
- **재검증:** 게이트 통과, CI run 42471562536 성공(커밋 19e067c)
- **상태:** 해결

## F-005 (2026-11-08, 작업 3) 독립 코드 리뷰에서 발견된 원본 캡처 결함 11건
- **출처:** `code-reviewer` 서브에이전트(커밋 aaba1ac 대상). 메인 세션이 다음을 직접 재확인했습니다.
  - 1번: 실데이터 `binance.um.force_order` 첫 레코드가 `"offset_ms":null`
  - 3번: `time.sleep(min(delay, poll_s))` 코드
  - 5번: `_open`이 `_last_sync_ns = t`로 설정된 뒤 첫 레코드가 시간 기준 fsync 대상에서 빠지는 논리
- **결함과 수정**

| # | 심각도 | 결함 | 수정 | 회귀 테스트 |
|---|---|---|---|---|
| 1 | high | ws 프로세스가 시계를 측정하지 않아 청산 데이터 offset이 전부 null | ws가 자체 `measure_clock`을 60초 주기로 실행 | `test_ws_main_measures_its_own_clock_reconnects_and_records_the_gap` |
| 2 | high | Upbit 418이나 451이 rest 프로세스 전체를 영구 정지(Binance T0까지 멈춤). Binance 418은 rest만 멈추고 ws는 계속 동작. WS 핸드셰이크 418은 무한 재연결 | `classify_status`를 거래소별로 처리: Upbit 418은 재시도, 451은 해당 작업만 실패. Binance 418은 exit 3 → supervisor가 **전체 정지**. WS 핸드셰이크 418도 ban으로 처리 | `test_classify_status_upbit_418_...`, `test_ws_main_handshake_418_is_a_ban`, `test_supervisor_stops_everything_...` |
| 3 | high | supervisor 재시작 backoff가 `min(delay, poll_s)`라 사실상 무력(약 10초마다 재시작) | 재시작 예정 시각 방식(non-blocking) | `test_supervisor_restarts_crashing_child_with_backoff_...`(16초 동안 정확히 1회) |
| 4 | medium | gap이 "소스별 첫 쓰기"에 등록되어, 드문 소스는 최대 24시간 넘는 가짜 gap이 생김. 공유 소스(incidents)에서 상대 프로세스 파일을 torn tail로 오인 | gap을 **프로세스 단위**로 등록(이전 heartbeat부터). incidents를 프로세스별로 분리(`collector.incidents.rest/ws`). ws 재연결과 23시간 갱신 구간도 gap으로 기록 | `test_rest_main_..._records_its_restart_gap`, ws 재연결 gap 테스트 |
| 5 | medium | 드문 소스의 마지막 줄이 다음 쓰기(수 시간 뒤)까지 fsync되지 않음 | `sync_if_due` + 2초 주기 fsync 작업 | `test_sparse_source_is_synced_by_the_timer_without_another_write` |
| 6 | medium | 쓰기가 실패한 뒤에도 같은 파일에 이어 써서, 이후 유효 레코드까지 무효가 됨 | 쓰기 오류가 나면 파일을 포기하고 새 파일로 이동. quarantine에 `valid_bytes` 기록 | `test_write_failure_abandons_the_file_...`, `test_quarantine_tail_...` |
| 7 | medium | 429 대기를 응답받은 코루틴만 지키고 다른 폴러는 계속 요청 → 418 위험 | 거래소(IP)별 공유 `VenueGate` | `test_rate_limit_wait_seen_by_one_fetcher_blocks_the_other_...` |
| 8 | medium | 장기 작업(metrics 약 5,400회, 첫 Upbit 페이징)이 stop을 무시. 한 심볼 오류로 나머지 전체를 6시간 건너뜀. `now`가 실행 도중 오래된 값이 됨 | 페이지마다 stop 확인, 심볼 단위로 예외 격리(`on_error` → incident), 심볼마다 now 재계산 | `test_metrics_refetch_isolates_...`, `test_metrics_refetch_stops_promptly_and_bans_propagate` |
| 9 | low | cursor가 진행하지 않으면 무한 루프 가능. 7일 넘게 중단되면 누락이 조용히 지나감 | cursor 비진행 시 오류. 7일 창을 넘은 구간은 gap 기록. 중단된 패스는 cursor를 저장하지 않음 | `test_upbit_cursor_that_does_not_advance_...`, `..._interrupted_pass_keeps_the_old_cursor`, `..._outage_longer_than_the_api_window_...` |
| 10 | low | suspect일 때 offset 값 자체를 버림 | offset은 항상 기록하고 `clock_suspect` 플래그를 별도로 둠(세그먼트 형식 v2) | `test_offset_is_kept_even_when_the_clock_is_suspect` |
| 11 | low | supervisor 종료 시 자식을 강제 종료해 최종 fsync와 heartbeat가 생략됨 | STOP 파일로 정상 종료를 요청하고 grace 시간 뒤에만 terminate | `test_supervisor_stops_everything_...`(STOP 파일로 정상 종료 확인), `test_rest_main_stops_when_the_stop_file_appears` |

- **수정 중 생긴 테스트 오류 1건:** supervisor 테스트에서 첫 backoff를 5초로 잘못 계산했습니다(실제는 10초). 실행 시간을 16초로 늘리고 "정확히 1회 재시작"으로 **더 엄격하게** 고쳤습니다.
- **재검증:** 선언 게이트 통과(97 passed, 커버리지 91.49%, pyright 0 errors). CI는 커밋 후 기록합니다.
- **영향받은 데이터:** 수정 전 코드로 수집한 첫 1시간 실측분(헤더 git SHA aaba1ac)은 다음 상태입니다. 원본은 보존하며, 정규화 단계에서 SHA로 구분합니다.
  - force_order의 `offset_ms`가 null입니다. 같은 시간대 `binance.server_time` 기록으로 복원할 수 있습니다.
  - gap 기록은 v1 의미(소스별)로 남아 있습니다.
- **상태:** 해결(CI 확인 후 확정)
- **시도 횟수:** 1
- **상태:** 해결(재실행 결과 확인 후 확정)

## F-006 (2026-11-08, 작업 4b) 작업 스케줄러가 크래시 후 재시작하지 않음
- **증상:** 22:41:53에 수집 프로세스 트리를 강제 종료했는데, 7분 동안 재시작되지 않았습니다.
  - `Get-ScheduledTaskInfo`: `LastTaskResult 4294967295`, `NextRunTime` 비어 있음
- **재현:** 로그온 트리거에 5분 반복(`Repetition PT5M`)을 붙여 등록 → `Start-ScheduledTask` → 프로세스 강제 종료
- **원인:** 로그온 트리거에 붙인 반복은 **로그온 이벤트가 실제로 발생한 뒤에만** 활성화됩니다. 이미 로그온한 상태에서 등록하면 반복이 시작되지 않습니다(`NextRunTime`이 비어 있음). `RestartCount`도 강제 종료된 경우에는 재시작하지 않았습니다.
- **수정:** 트리거를 두 개로 둡니다(`tools/register_collector_task.ps1`).
  - (1) 로그온 트리거: 로그인 직후 즉시 시작
  - (2) 시간 트리거: 등록 1분 뒤부터 5분마다 무기한 반복
  - `MultipleInstances IgnoreNew`와 인스턴스 잠금으로 중복 실행을 막습니다.
- **재검증**
  - 22:51:42에 강제 종료 → **22:56:10 자동 재시작**(268초)
  - restart gap 기록: 22:51:40~22:56:10, 271초
  - 중복 실행 시도 → exit 2(supervisor, rest 모두)
- **영향:** 22:41:50~22:49:18(449초) 수집 공백이 생겼고 gap으로 기록했습니다. 그 사이 수동으로 재가동했습니다.
- **상태:** 해결. **재부팅 후 재개는 미확인**(사용자가 재부팅할 때 확인)

## F-007 (2026-11-09, 작업 6·7) `.gitignore`의 `data/`가 `src/quant_research/data/`와 `tests/data/`를 무시함
- **증상:** CI run 42534955542가 실패했습니다. pyright 메시지: `Import "quant_research.data.compact" could not be resolved`. 로컬 게이트는 통과했습니다.
- **원인:** scaffold가 만든 `.gitignore` 19행의 `data/`는 저장소 루트의 데이터 폴더를 막으려던 것입니다. 그런데 슬래시 없는 패턴이라 **모든 경로의 `data/`**에 걸렸고, `src/quant_research/data/`(access, lake, compact)와 `tests/data/`가 커밋되지 않았습니다(`git ls-files` 0건).
- **영향**
  - **작업 6의 CI 성공(run 42533347966)은 해당 코드와 테스트를 포함하지 않았습니다.** 작업 6의 "DONE" 판정은 잘못이었고, 이번 수정 커밋의 CI로 다시 확정합니다.
  - 로컬 게이트는 작업 트리 기준이라 통과했습니다. 반면 CI는 저장소 기준이라 이 차이가 드러났습니다.
- **수정:** `data/`를 `/data/`(루트 전용)로 바꾸고, 누락된 파일 9개를 커밋합니다.
- **재발 방지**
  - 프로젝트 Gotcha를 추가합니다.
  - dev-tools scaffold 템플릿의 같은 패턴은 공유 도구라 범위 밖입니다. 사용자에게 보고하고 수정을 제안합니다.
  - 다음부터 단계를 완료할 때 `git status --porcelain --ignored`로 무시된 소스 파일이 있는지 확인합니다.
- **재검증:** 수정 커밋의 CI run(아래 test-results)
- **상태:** 해결(CI run 42536249442, 169 passed)

## F-008 (2026-11-09, 작업 8) 벌크 CSV 타입 추론 실패로 전체 다운로드 중단
- **증상:** 전체 다운로드가 14초 만에 중단됐습니다(파일 25개 처리 후). 오류: `polars.exceptions.ComputeError: could not parse '0.00000000' as dtype 'i64' at column 'quote_volume'`
- **원인**
  - (1) Polars가 앞쪽 100행만 보고 열 타입을 추론합니다. mark·index 파일은 `quote_volume` 열이 앞쪽에서 `0`이라 정수로 추론됐고, 뒤에서 `0.00000000`이 나와 실패했습니다.
  - (2) `PolarsError`가 파일 단위 예외 처리(`httpx.HTTPError`, `ValueError`, `BadZipFile`) 범위 밖이라, 파일 하나의 실패가 실행 전체를 멈췄습니다.
- **재현 과정**
  - 처음 쓴 테스트는 4행짜리라 추론 범위 안에 실수 값이 있었고, 그래서 재현되지 않았습니다.
  - 150행으로 바꾼 테스트에서 운영 환경과 같은 오류를 재현했습니다.
- **추가로 발견한 결함:** 헤더만 있고 행이 0개인 월간 파일이 "다운로드 성공 + 한 달 전체 gap"으로 기록됐습니다.
- **수정**
  - 12개 열에 명시적 스키마를 적용합니다.
  - `PolarsError`는 파일 단위로 격리해 실패로 기록하고, 다음 실행에서 다시 시도합니다.
  - 행이 0개인 파일은 실패로 처리합니다.
- **회귀 테스트:** `test_parse_does_not_infer_integer_columns_from_early_rows`, `test_a_corrupt_csv_fails_only_its_own_file`(잘못된 행, 헤더만 있는 파일, 정상 파일)
- **재검증:** 게이트 통과(189 passed). 다운로드를 다시 실행해 이어서 받습니다.
- **상태:** 해결(전체 실행 결과는 progress에 기록)

## F-009 (2026-11-09, 작업 8) 벌크 전체 실행이 메모리 부족 회수로 중단
- **증상:** 1,053개 파일(12/632 심볼)을 처리한 뒤 프로세스가 사라졌습니다. 실패 기록과 오류 로그는 없었습니다. 로그의 마지막 줄은 `[10/632] 1000SHIBUSDT`(10:02)였습니다.
- **원인(확인한 범위)**
  - 다운로드는 Claude Code 세션의 백그라운드 작업으로 실행 중이었고, 시스템 메모리가 부족해지자 세션이 백그라운드 작업을 회수했습니다. 같은 날 관리자 조회 작업도 같은 방식으로 회수됐습니다.
  - 실행 방식(세션 종속)이 직접 원인입니다.
  - 다운로드 프로세스의 실제 최대 메모리는 당시 측정하지 않았습니다(미확인).
  - 재개 테스트에서는 파일을 하나씩 순차 처리했고, 최대 working set은 195MB, private 메모리는 254MB였습니다. 따라서 다운로드 프로세스 혼자 메모리를 고갈시켰을 가능성은 낮습니다.
  - **함께 발견한 사항:** 실시간 수집기 rest 작업 프로세스의 private 메모리가 783MB(working set 30MB)로, 계획 상한 300MB를 넘습니다. 시스템 메모리 압박에 기여했을 수 있습니다. 원인 분석은 별도 과제입니다.
- **수정**
  - 작업 스케줄러 작업(`qr-bulk-download`)으로 옮겨 세션과 분리했습니다. 우선순위는 BelowNormal입니다.
  - `POLARS_MAX_THREADS=2`로 제한하고, 동시 실행은 1로 둡니다.
  - 파일마다 자원 확인을 추가했습니다(`bulk/guard.py`): 가용 RAM 1.5GB 이상, 자기 프로세스 private 메모리 1GB 이하, 디스크 여유 50GB 이상, 벌크 상한 200GB, SSD 온도. 위반하면 재개 가능한 상태로 exit 3 합니다.
  - 단일 인스턴스 잠금을 추가하고, pythonw 환경의 예외 traceback을 로그에 남기도록 했습니다.
- **구현 중 오류:** `K32GetProcessMemoryInfo`가 실패했습니다(Errno 0). `GetCurrentProcess`의 의사 핸들 -1을 ctypes가 32비트 int로 넘겼기 때문입니다. `restype`과 `argtypes`를 명시해 해결했고, 재실행해 확인했습니다.
- **테스트:** `tests/bulk/test_guard.py`(한도별 차단, 경계값, 결합 규칙)
- **실측 검증:** 2중 실행 차단(exit 2), 소규모 재개 테스트(exit 0, 실패 0)
- **상태:** 해결. 전체 실행 결과는 progress에 기록합니다.

## F-010 (2026-11-09, 리뷰) 전체 코드 리뷰로 찾은 데이터 정확성·메모리 결함
- **발견 경위:** 사용자가 지시한 "상세 확인" 단계에서 code-reviewer 서브에이전트로 전체 리뷰를 했고, 핵심 항목은 직접 재현했습니다.
- **#3 (높음, 재현됨) 시점 정합 조회 오류**
  - 증상: 옛 5분 구간의 수정본(나중에 받은 값)이 더 새로운 구간 대신 "최신 값"으로 반환됐습니다. 같은 시각에 받은 행들은 입력 순서에 따라 결과가 달라졌습니다.
  - 재현: 결정 시점 5,000초의 조회 결과가 event 3,000초가 아니라 event 0(v=9)이었습니다.
  - 원인: `access.py`가 `available_ns`만으로 정렬했습니다.
  - 수정: 사용 가능한 행 중 `event_ns`가 가장 큰 행을 반환합니다. 옛 구간의 수정본은 데이터에 남지만 as-of 결과에서는 빠집니다.
- **#4 (중간, 재현됨) lag 우회:** 연구 역할에서 옛(더 작은) lag 버전을 고정할 수 있었습니다. 이제 거부하며, 재현용 `reproduce_archived_run=True`를 명시할 때만 허용합니다.
- **#5 (중간):** float 또는 Datetime 타입의 `decision_ns`가 봉인 검사를 건너뛰었습니다. 이제 정수 타입만 허용합니다.
- **#1 (높음) rest 작업 프로세스 메모리 783MB**
  - 원인: 컴팩션이 세그먼트 전체를 Python 객체로 올렸습니다(원본 바이트, 압축 해제본, payload dict, 행 dict, 프레임이 동시에 메모리에 있음). Polars 스레드 수도 제한하지 않았습니다.
  - 수정
    - 한 줄씩 스트리밍으로 읽고, 10만 행 단위로 묶어 열 형식으로 변환합니다.
    - 컴팩션을 매 실행 짧게 살다 종료하는 spawn 자식 프로세스에서 돌립니다. 수집기 프로세스는 Polars를 import하지 않습니다(정적 import 그래프 테스트로 확인).
    - `POLARS_MAX_THREADS`를 2로 제한합니다.
- **#2 (높음):** 읽을 수 없는 세그먼트 하나가 이후 모든 세그먼트의 컴팩션을 막았습니다. 이제 세그먼트별로 실패를 격리합니다. 압축 작업이 `.gz`로 바꿔 사라진 파일은 실패가 아니라 `vanished`로 집계합니다.
- **#6 (중간):** 벌크 다운로드의 gap 행과 `bulk_file` 행이 서로 다른 트랜잭션이었습니다. `Catalog.transaction()`(`begin immediate`)으로 묶었습니다.
- **수정분 재리뷰에서 나온 결함 4건(모두 수정)**
  - (a) 고아 컴팩션 프로세스와 같은 임시 파일 이름을 공유하는 문제 → 임시 파일 이름에 프로세스 번호(pid)를 붙입니다.
  - (b) `AttributeError`가 격리되지 않던 문제
  - (c) `event_ns`가 null인 행이 사라지던 문제
  - (d) commit 실패 뒤 트랜잭션이 열린 채 남던 문제
- **구현 중 실수 1건:** 패치 스크립트를 heredoc으로 작성했습니다(`\n` 포함). 규칙 위반이며, diff와 ast로 손상이 없음을 확인했습니다.
- **회귀 테스트(먼저 실패를 확인함)**
  - `tests/data/test_access.py`: 수정본, 동시 사용 가능, 종목별, lag 고정, 타입, null event
  - `tests/data/test_compact.py`: 배치 동등성, null 열 타입, 실패 격리, 사라진 파일, 스트림 동등성, 임시 파일 충돌, 예상 밖 예외
  - `tests/capture/test_compaction_process.py`
  - `tests/bulk/test_klines_download.py`(원자성)
  - `tests/catalog/test_catalog.py`(commit 실패)
- **적용(사용자 승인 "A+B+C 수정, 짧게 재시작")**
  - 02:35:28Z에 STOP 파일로 정상 종료했고, 02:35:42Z에 작업 스케줄러가 재시작했습니다.
  - restart gap이 자동으로 기록됐습니다(rest 19.1초, ws 7.1초).
  - rest 작업 프로세스 private 메모리: 717MB(재시작 직전) → 62MB(재시작 직후, 첫 컴팩션 실행 뒤)
- **보류:** #7 카탈로그 DB 백업, #8~#11(잘못된 세그먼트 격리, gz 꼬리, basis 400 소음, 시작 시 꼬리 읽기) → 10단계와 4단계에서 처리합니다.
- **상태:** 해결. 정시가 지난 뒤 실제 컴팩션에서 메모리를 실측한 결과는 progress에 기록합니다.

## F-011 (2026-11-09, 운영) 절전·장애 중 공백이 기록되지 않음, 백업 경쟁 실패
- **증상 1: 기록되지 않은 공백**
  - 노트북이 03:36:10Z~06:45:45Z에 Modern Standby(절전) 상태였습니다(이벤트 506/507). 재부팅은 아니었습니다.
  - 그동안 bookTicker, Upbit 호가, 강제청산 WS에 190분 공백이 생겼지만 gap 기록이 없었습니다.
  - 2026-11-08 17:02~20:48Z Upbit ConnectTimeout 구간도 기록이 없었습니다.
- **원인 1:** gap 기록은 프로세스 재시작(restart)과 API 범위 초과만 다룹니다. 절전 중 프로세스는 죽지 않고 멈췄다가 그대로 이어서 실행되고, 요청이 계속 실패할 때는 아무것도 기록하지 않습니다.
- **증상 2: 백업 실패:** 06:46:26Z에 백업이 `FileNotFoundError`로 실패했습니다.
- **원인 2:** 백업 목록을 만든 뒤 압축 작업이 원본 `.jsonl`을 `.gz`로 바꿨습니다. 컴팩션에서 F-010 #2로 고친 것과 같은 유형입니다.
- **수정**
  - `data/gapscan.py` 추가
    - 1초 주기 소스의 닫힌 세그먼트에서 수신 간격이 30초를 넘는 구간을 gap으로 기록합니다(cause `unknown`, detail `receive_gap`).
    - 세그먼트 경계를 넘는 공백도 잡습니다(마이그레이션 0005 `gapscan_segment`).
    - 컴팩션 자식 프로세스에서 컴팩션 직후 실행합니다.
  - 백업은 사라진 파일을 `vanished`로 건너뜁니다.
- **테스트**
  - `tests/data/test_gapscan.py`(6개): 지터는 공백이 아님, 세그먼트 안 공백, 경계를 넘는 공백, 증분·멱등, 열린 세그먼트와 이벤트성 소스는 스캔하지 않음, 사라진 파일
  - `tests/capture/test_backup.py`(경쟁 상황)
  - `tests/capture/test_compaction_process.py`(자식 프로세스 스캔)
- **적용**
  - 08:26:49Z에 STOP으로 정지했고, 08:27:42Z에 재시작했습니다(공백 53초, restart gap 기록).
  - 08:33Z 첫 스캔: 세그먼트 55개, 소급 gap 20건
    - 절전 190.2분(두 소스 모두)
    - Upbit 장애 174.3분과 50.3분(Upbit 호가만)
    - 11-08 개발 중 재시작과 시험 구간 0.5~7.5분
- **한계**
  - 강제청산 WS는 이벤트성이라 수신 간격으로 판단하지 않습니다. 같은 시간대의 1초 소스 gap으로 판단해야 합니다.
  - 원인(절전, 네트워크, 정지)을 구분하지 못합니다.
  - 임계값 30초는 초깃값이며, 기록된 gap 분포를 보고 다시 조정합니다.
- **상태:** 해결

## F-012 (2026-11-09, 운영) 수집기 restart gap이 카탈로그에 들어가지 않음
- **증상:** 11-08 14:41Z 이후의 `process.rest`·`process.ws` restart gap이 카탈로그 `gap`에 없었습니다. `raw/_gaps/*.jsonl`에만 있었습니다.
- **원인:** 카탈로그로 가져오는 `Catalog.import_gaps`를 bootstrap CLI로만 실행했고, 자동으로 실행하는 곳이 없었습니다.
- **수정:** 컴팩션 자식 프로세스의 `scan_once`가 매 주기 `import_gaps`를 실행합니다. gap identity 인덱스 덕분에 멱등입니다.
  - 테스트: `tests/data/test_gapscan.py::test_scan_once_also_imports_the_collectors_gap_logs_idempotently`
- **적용:** 자식 프로세스는 매번 새로 생성되므로 수집기를 다시 시작하지 않아도 반영됩니다. 이후 restart gap 12건과 10건이 들어온 것을 확인했습니다(`docs/measurements/validate-week.md` §2).
- **상태:** 해결

## F-013 (2026-11-09, 작업 8) bookDepth `percentage` 형식 변화
- **증상:** 파일럿에서 2026-10 bookDepth 파일이 `could not parse '5.00' as dtype i64`로 실패했습니다.
- **원인:** 2023년 파일은 `-5`, 2026년 파일은 `5.00`으로 씁니다.
- **수정:** Float64로 읽고, 두 형식을 모두 담은 테스트를 추가했습니다. 다시 실행한 파일럿은 2개월, 60개 파일이 통과했습니다.
- **상태:** 해결

## F-014 (2026-11-09, Phase 2 9단계) 실데이터 스모크가 메모리 게이트로 중지
- **증상:** 첫 실행이 `PAUSED at trend event x1.0: process memory 2200 MB > 2048 MB`로 중지됐습니다(exit 3).
- **원인:** `load_panel`이 8심볼 × 7개월 × 4개 데이터셋의 1분봉을 한꺼번에 읽었습니다(premium 포함, 템플릿은 premium을 쓰지 않음).
- **수정:** 심볼 단위로 읽고 조립해 메모리에는 한 심볼의 1분봉만 둡니다. 쓰지 않는 데이터셋을 빼는 `datasets` 인자를 추가했습니다. 자원 게이트(연구 작업자 2GB, 계획 §8)는 그대로 둡니다.
- **결과:** 최대 private 메모리 763MB로 통과했습니다. 기존 패널 테스트는 회귀 없이 통과합니다.
- **상태:** 해결

## F-015 (2026-11-10, Phase 3) 실데이터 Director 실행에서 발견한 정책·가짜 LLM 결함
1. **가짜 LLM 계획 계열 오류**
   - 증상: 계획 요청이 `template` 필드로 계열을 보내는데, 가짜 LLM은 `required_family`만 읽어 trend를 반환했습니다. 그래서 trend가 아닌 계열의 계획이 폐기됐습니다.
   - 10사이클 테스트가 이를 잡지 못했습니다(계획 수와 스키마 실패 수를 검사하지 않음).
   - 수정: 가짜 LLM을 고치고, 테스트에 "계획 ≥ 7, 실패 응답 0"을 추가했습니다.
2. **실행 단서를 계열 차단으로 처리**
   - 증상: funding 미모델 표시만으로 거의 모든 계열이 데이터 대기로 차단됐습니다. 모두 차단되자 정책이 전체 허용으로 되돌아가 funding_basis를 다시 골랐습니다.
   - 수정: 데이터 요청이 기록된 실패만 차단하도록 바꿨습니다.
3. **쿨다운·소진 계열을 정책이 계속 선택**
   - 증상: 첫 실행의 6, 8~10번 사이클이 "새 가설 없음"으로 끝났습니다. 재실행에서는 소진된 trend를 계속 골랐습니다.
   - 수정: 쿨다운·소진 계열을 제외하고, 모두 막히면 PAUSED로 갑니다.
4. **쿨다운 해제가 전달되지 않음**
   - 증상: OBSERVE에서 해제한 쿨다운을 HYPOTHESIZE 검사가 모른 채 다시 막았습니다.
   - 수정: 해제 근거를 HYPOTHESIZE에서 확인합니다.
- **테스트(먼저 실패를 확인함):** `test_only_recorded_data_requests_block_a_family_not_modelling_caveats`, `test_the_policy_skips_families_in_cooldown_so_cycles_stay_productive`, `test_a_family_whose_fixed_grid_is_fully_evaluated_is_skipped_as_exhausted`, `test_when_every_family_is_exhausted_or_blocked_the_run_pauses_instead_of_spending_llm_calls`, `test_when_only_cooldowns_block_every_family_the_oldest_cooldown_is_released`
- **상태:** 해결. 최종 실데이터 실행에서 10/10 사이클이 평가까지 진행됐습니다.

## F-016 (2026-11-10, Phase 3 실제 LLM) 실제 모델의 가설 6/6이 스키마 검증 실패
- **증상:** run `cli-s7-on-posterior-20261110`(구독 CLI, 3사이클)에서 가설 호출 6건이 모두 `schema_invalid`였습니다. 3사이클 모두 REPLAN → DONE으로 끝났고 trial은 0건입니다.
  - 1차 시도(3/3): `statement`가 600자를 넘었습니다(701, 849, 609자).
  - 2차 시도(3/3): 특징 이름이 `^[a-z_]{1,32}$` 규칙을 위반했습니다(예: `ret_24h`, `ema_50_close`, `realized_vol_60d`).
- **재현:** `tests/director/fixtures/f016_real_answers.json`(실제 응답 원문 6건). `tests/director/test_schema_contract.py`가 이 6건을 고정합니다.
- **근본 원인(스키마 계약 불일치)**
  1. `api_schema`가 값 제약(maxLength, pattern 등)과 description을 지우고 보냈습니다. 그래서 모델은 1차 시도에서 그 제약을 알 수 없었습니다.
  2. 특징 이름 규칙이 숫자를 허용하지 않았고, 허용 어휘(DSL 연산자)를 알려 주지 않았습니다. 모델은 자유 형식 이름을 썼습니다.
  3. 재시도 피드백은 pydantic 오류 문자열을 300자에서 자른 것이었습니다. 첫 오류만 전달됐고 규칙은 전달되지 않았습니다.
  4. 가짜 LLM은 스키마를 항상 지켰기 때문에, 가짜 LLM 테스트는 이 계약 결함을 잡을 수 없었습니다.
- **수정(커밋 94c5c5f)**
  - 특징 이름은 `^[a-z][a-z0-9_]{0,31}$` 형식과 DSL 문법을 모두 만족해야 합니다. 문법: `<column> | <operator> | <op>_<window>[_<column>] | <xs·regime op>_<column>`(창은 1~2000봉).
    - 저장된 기존 이름은 모두 `[]`이므로 호환됩니다. 기존 테스트 이름 `ema`도 그대로 유효합니다.
    - `_`로 시작하는 이름은 이제 거부됩니다(저장된 사례 0건).
  - 전송 스키마에서 지운 제약은 각 속성의 `description` 문장으로 다시 적습니다. 시스템 프롬프트에는 `constraint_notes`로 모든 필드의 타입, 허용값, 한도를 넣습니다(프롬프트 버전 phase3-v2).
  - 재시도 피드백은 `[{"field", "problem"}]` 목록입니다. 답변 원문은 되돌려 보내지 않고, 익명화 redact를 적용합니다.
  - 로컬 pydantic 검증이 최종 권위입니다. 자르거나 값을 바꿔 통과시키는 처리는 없습니다.
- **테스트(먼저 실패를 확인함):** 실제 응답 6건 회귀, 600/601자 경계, 숫자가 든 DSL 이름 수락, 존재하지 않는 이름과 패턴 위반 거부, 전송 스키마의 제약 설명, 제약 안내 내용, 피드백 후 재생성 성공(가짜 LLM `too_long`, `unknown_feature` 시나리오).
- **상태:** 해결(2026-11-10). 실제 LLM 재검증 run `cli-s7-on-posterior-20261110-r2`에서 LLM 호출 9/9가 1차 시도에 스키마를 통과했고, 3/3 사이클이 BACKTEST까지 진행했습니다(trial 9건, 중복 0). `docs/measurements/phase3-cli-3cycles-r2.md`.

## F-017 (2026-11-19, 운영) WS 수집기가 7일 동안 크래시 루프: 0바이트 heartbeat 파일을 시작 시 파싱 실패
- **증상:** `supervisor.log`에 `ws` child_exited code=1이 2026-11-12 173회, 11-13~11-18 매일 283회(약 5분 주기 재시작), 11-19 85회. `ws.log` 마지막 traceback: `run.py:92 previous_beat_ns` → `json.loads("")` → `JSONDecodeError: Expecting value`. catalog `incident`에 `heartbeat:ws` critical이 2026-11-12 09:42Z부터 열려 있고, 모니터 토스트는 그때 1회만 갔습니다(`run/alerts.log`).
- **발견:** 2026-11-19 세션 시작 점검(`ws.heartbeat.json` 수정 시각 11-12 18:30 KST, 크기 0바이트).
- **재현:** `tests/capture/test_collectors.py::test_previous_beat_tolerates_an_empty_or_corrupt_heartbeat_file`(빈 파일, 잘린 JSON, 객체가 아닌 JSON, 정수가 아닌 at_ns). 수정 전 코드로 3/4 실패(JSONDecodeError 2, AttributeError 1)를 확인했습니다.
- **근본 원인**
  1. `Health.write`가 `write_text`로 제자리 덮어쓰기를 했습니다. 11-12 그 순간 프로세스가 죽거나 전원이 끊겨 0바이트 파일이 남았습니다(같은 시각에 book_ticker 3,407분 공백·clock offset 642ms 경보가 있어 PC 정지로 추정, **미확인**). 설계 §3.1의 "임시 파일에 쓴 뒤 교체" 원칙이 heartbeat에는 적용되지 않았습니다.
  2. `Health.previous_beat_ns`가 손상 파일을 예외로 두어, supervisor가 재시작할 때마다 같은 자리에서 다시 죽었습니다. 모니터(`monitor/checks.py`)는 잘린 heartbeat를 허용하지만 수집기 쪽은 허용하지 않았습니다.
  3. 모니터는 열린 critical incident를 재경보하지 않아 7일 동안 사람이 알지 못했습니다(OPS-004와 같은 부류, 별도 결정).
- **수정(이 커밋):** `previous_beat_ns`는 빈·손상·비객체 파일을 `heartbeat.unreadable` 경고와 함께 `None`으로 처리합니다(첫 실행과 같이 시작 미상 restart gap 기록). `write`는 `.tmp`에 쓰고 `os.replace`로 교체하며, Windows에서 읽는 쪽(모니터)이 잠깐 열어 PermissionError가 나면 그 1회만 제자리 쓰기로 대체합니다.
- **영향:** 강제청산 WS(`binance.um.force_order`, 공개 이력 없음)는 2026-11-12 09:42Z부터 재가동 시각까지 **영구 손실**입니다. REST 수집기(bookTicker, Upbit 호가·체결, 지표)는 같은 기간 동작했습니다(heartbeat `ok` 카운터 기준, 커버리지 수치 대조는 미실시).
- **상태:** 코드 수정 완료(테스트 먼저). 운영 재가동은 저장소 이동 계획 단계 5(예약 작업 재등록, 사용자 실행) 뒤에 확인합니다. 재경보 주기는 OPS-004 해결 계획에 묶어 별도 결정합니다.
- **재가동(2026-11-19 17:05 KST):** 사용자가 `register_collector_task.ps1`을 실행해 새 경로로 등록, Start 후 ws가 `heartbeat.unreadable` 경고 1회 뒤 정상 기동(PID 6724, `force_order` 수신). 해결.
- **정정(2026-11-24, 감사 v2.5):** 위 두 문장은 원자료와 다릅니다. (1) 11-09 19:14Z~11-12의 3,407분 공백은 "PC 정지"가 아닙니다. 프로세스는 살아 있었고 모든 요청이 `AttributeError: module 'sniffio' has no attribute 'current_async_library'`로 실패했습니다(`rest.log` 285행~, 11-12 00:12Z까지). F-022로 따로 기록합니다. (2) "REST 수집기는 같은 기간 동작했다"도 틀립니다. Upbit 호가는 11-16 06:00Z~11-19 07:00Z에 HTTP 404로 262,487회 실패했습니다(4,445분 공백). `ok` 카운터가 아니라 `gap` 테이블과 대조했어야 합니다.

## F-018 (2026-11-19, Phase 4 단계 10) 실데이터 S2의 71%가 "벡터 엔진은 경로 의존 손절을 지원하지 않음"으로 거부
- **증상:** 1차 실데이터 배치(`search-s7-20261119`, 계열 5 × 탐색기 2, S1 200씩)에서 S2 trial 178건 중 127건이 `rejected`, 사유 "vector engine: time stop / ATR stop are path dependent (use the event engine)". 회계는 정확했지만(trial 4,173 = 단계 합) S2 통과율이 의미를 잃었다.
- **원인:** 탐색 공간의 구조 축 `time_stop`(0/24/72/168)이 후보 3/4를 경로 의존 spec으로 만드는데, S2 단계는 선별 구간용으로 벡터 엔진을 고정했다(ADR-020의 벡터 엔진 규칙은 상태 없는 규칙만 지원).
- **수정:** `search/s2_stage.run_s2`가 spec에 시간 손절·ATR 손절이 있으면 이벤트 엔진으로 자동 전환하고 `engine_used`를 metrics에 남긴다. 테스트 `test_stateful_specs_are_evaluated_by_the_event_engine_at_s2`(수정 전 코드로는 거부 사유에 "path dependent"가 남아 실패).
- **영향:** S2 비용이 늘었다(이벤트 엔진). 2차 배치(`search-s7-20261119-r2`)로 측정표를 다시 만들었다. 1차 배치의 trial은 그대로 남아 N_total에 포함된다(재평가는 새 trial, §9-2).
- **상태:** 해결(2026-11-19).

## F-019 (2026-11-20, 독립 리뷰) Phase 4~7 변경분 리뷰에서 확인된 결함 (`code-reviewer` 2회: 3bc2950..1345643, A1 diff)
- **증상과 원인(모두 코드 추적 또는 실행으로 확인, 테스트로 재현 후 수정):**
  1. 모의매매 루프가 매 tick 같은 policy.json을 다시 적용 → 두 번째부터 "rollback refused", tick 미실행. 원인: 이미 적용된 정책을 건너뛰지 않음.
  2. holdout lag 스트레스가 config만 바꾸고 base latency로 조립된 frame을 재사용 → lag+1·lagx2 SR이 항상 base와 같음(6 spec 실측). 원인: 체결 가격은 조립 시점에 계산된다.
  3. 같은 fold로 재시작하면 S0가 모든 제안을 duplicate로 거부 → S1·S2 0건, best_s2 None. 기존 resume 테스트는 trial 수만 보고 반환값을 버려 통과했다.
  4. 여러 전략이 심볼별 포지션 하나를 공유 → 반대 방향 전략이 서로 되돌림, 빠진 전략의 포지션을 남이 청산.
  5. 한 tick의 주문을 모두 tick 시작 노출로 검사(8×4,000이 gross 20,000 통과), 미체결 주문 미포함, 주문 속도 한도 0 고정, 손실 창이 누적 실현 손익 하나.
  6. 체결 도착 시각 = 결정 시각 + 지연 → 10:05 주문이 09:01 호가로 체결(약 1시간 과거 체결).
  7. client id의 seq가 필터를 통과한 순번 → 다른 심볼이 빠지면 id가 바뀜.
  8. validator 예산 k가 판정 규칙과 묶이지 않음(k=1 규칙으로 k=20 예산 사용 가능).
  9. 낮음: 정책 키 없을 때 빈 HMAC 키(fail-open), 월 단위 LLM cutoff를 그 달 1일로 해석, lifecycle 상태 확인이 쓰기 잠금 밖, ack의 venue id 갱신이 트랜잭션 밖, S2 resume 조회가 이벤트 엔진 전환을 무시, live PENDING_SUBMIT가 크래시 후 재제출 가능, 서명 패키지 kind·미래 발행 시각 미검사.
  10. A1 리뷰: 새 체결 창 테스트와 기존 tick 테스트가 주문이 0건이라 핵심 단언이 실행되지 않음(데이터 60시간 < 48시간 z-score 웜업 + 결정 창 1일).
- **수정:** 1 `load_policy`가 적용 중인 정책과 같으면 건너뜀, 키 없으면 `RefuseAllVerifier`. 2 `synthetic_splits`·`holdout_evaluation(panel_at_latency=)`로 지연별 재조립, 없으면 거부. 3 `S0Outcome.duplicate_of` + `reuse_s1`(같은 fold·data_version·S1 설정의 done trial 재사용), 테스트가 재시작 best_s2 = 1회차를 단언. 4 `ledger.strategy_positions`·`plan_portfolio`(전략별 포지션, 승인 해제 전략은 자기 해시로 청산, 전략당 자본 균등). 5 `risk.limits.approve_in_order`(누적 노출), `account_exposure`(미체결 포함, 최근 1분 주문 수, 실현+미실현 손실 창). 6 도착 = max(제출, 결정) + 지연. 7 심볼별 seq 0 고정. 8 마이그레이션 0003: `query_budget.rule_hash`, register·judge가 규칙 해시 대조. 9 각 항목 수정(월 말일, `begin immediate` 안에서 상태 확인, `_move(also=)`, `s2_engine_config` 공용, `send_attempted`, `expected_kind`·시계 오차 60초). 10 테스트 데이터 100시간·평균회귀·equal sizing으로 주문이 실제로 생기게 하고 전제를 단언. 추가로 lifecycle 연결(Validated→Paper, 일 1회 `paper_health`로 CUSUM 저하 판정, 기대치는 제출 실험의 S3 일수익률).
- **이월(계획 단계로):** holdout 접근 로그 강제·1비트 격리(별도 ack 파일)·해시 체인 꼬리 절단 앵커 → B8(validator 프로세스). 단일 질의 FWER 측정(복제당 질의 1회는 종단 FWER가 아님) → A3. ONC 범위(k≥2, ≤30) 보고서 명시 → A12. 전략별 슬리피지·gap 비율 기록 → B11.
- **상태:** 수정(2026-11-20), 각 영역 테스트 통과. 게이트·CI는 커밋 시 기록.
- **2차 리뷰(수정 diff 전체, 2026-11-20) 추가 확인·수정:** (a) lake 지연(시간 세그먼트, 시간 종료 1분 뒤부터 압축, 10분 주기 → 61~71분) 때문에 벽시계 기준 취소가 모든 모의 주문을 체결 전에 취소 → `MarketFeed.coverage_ns()`가 체결 창 전체를 덮을 때 한 번만 체결 시뮬레이션하고 남은 수량 취소(같은 호가를 tick마다 다시 쓰던 문제도 해소), (b) `daily_returns_from_fills`가 창 이전 체결을 버리고(부호 반전) 결측 종가로 이동분을 잃음 → 첫날은 기준일(보유만 쌓음), 마지막 종가 승계, (c) 미체결 주문을 다시 계획해 노출 이중 계산 → 계획에 미체결 잔량 포함, 이미 있는 client id는 위험 검사에서 제외, (d) 빈 패널 가드가 발동 불가(심볼 × 결정 cross join) → 결정 시각까지 오는 봉이 없는 심볼은 가격 제외, 전부 묵으면 결정 안 함, (e) health·승격·자본이 매매 대상(시간봉)과 다른 목록 → 같은 목록, (f) 미완료 holdout verdict에 rule_hash 없음 → `incomplete_verdict`, (g) S1 재사용 키에 slice 창·합성 spec 없음 → metrics `window`, 합성 패널 파일 식별자에 spec, (h) rule NULL 예산 행 재등록 경로 없음 → 사용 0일 때 1회 바인딩. 테스트 가짜 피드는 tick 시각 이후 호가를 볼 수 없게(`visible_until`) 고쳤다.
- **3·4차 리뷰(2026-11-20) 추가 수정:** (a) 최신 lake 파일만으로 체결 창 커버를 판단하면, 압축이 실패한 앞 시간 세그먼트를 건너뛴 경우 호가 0건으로 거짓 취소 → `LakeFeed.covers(window)`: 창과 겹치는 모든 raw 세그먼트가 lake 파일(같은 stem) 또는 catalog `compacted_segment` 기록을 가져야 함(0행 세그먼트는 lake 파일 없이 기록만 남는다: 수집기 재시작의 헤더만 있는 세그먼트), (b) `reuse_s1`이 가장 오래된 trial만 비교 → 창이 일치하는 첫 trial, (c) `reduce_only`를 미체결 포함 수량으로 판단 → 체결 수량으로, (d) 일일 health가 lake 지연으로 잘린 전날로 실행될 수 있음 → `health_due`가 전날 마지막 시간 커버를 확인, (e) `judge`가 제출 규칙과 epoch 규칙을 대조. 3차 수정은 테스트를 수정과 함께 추가해 실패 확인을 따로 하지 않았고, 4차(0행 세그먼트)는 실패를 먼저 확인했다.

## F-020 (2026-11-21) 캠페인 c1이 연구 게이트(프로세스 메모리 2GB)에 두 번 멈춤
- **증상:** 49배치 뒤 2,260MB, 재개 3배치 뒤 2,332MB로 `status: gate`.
- **재현·측정(프로브):** 같은 셀을 임시 DB로 돌리면 900MB다. `low_vol@1d|top100|w1` 한 배치에서 +1GB가 늘었고, 그 안에서 `select_top_liquidity`만으로 654MB → 4,454MB가 됐다.
- **근본 원인:** 직전 30일 거래대금을 (심볼, 날짜) × (심볼, 모든 봉 날짜) 조인 후 필터로 구했다. 날짜 수의 제곱이 된다(155심볼 × 1,100일² ≈ 1.9억 행). 6개월 창에서는 드러나지 않았고, 36개월 1d 창에서 드러났다.
- **수정:** 누적합의 차(as-of 조인 2회)로 구한다. 구식 구현을 참조로 둔 동일성 테스트(무작위 6개, 정수 거래대금)를 통과한다. 같은 프로브에서 +147MB다.
- **부수 효과:** panel.py가 패널 저장소 키의 소스 해시에 들어 있어 캐시가 다시 만들어진다(창당 약 10분).
- **리뷰 반영:** NaN·inf 거래대금은 0으로 센다. 누적합에서는 비유한 값 하나가 그 심볼의 이후 모든 날을 오염시켜 매일 선택됐다. 회귀 테스트를 넣었고 수정 전 코드에서 실패했다. 참조 비교 테스트에 선택 행 수 > 0 검사를 추가했다.

## F-021 (2026-11-23, v2.4 단계 2) 캠페인 보고서의 "S3 판정 78"과 "unstable 59"가 맞지 않음
- **증상:** c1 보고서에서 확인 구간 판정은 78건인데 확인 단계 라벨(`unstable`)은 59건이었다. 확인 SR이 양수인 18건을 가리키는 라벨도 없었다.
- **원인(코드 경로):** S3는 선택 구간 SR의 부호와 무관하게 노출 조건을 넘은 최선 1개에 대해 돈다(`search/pipeline.py`의 `s3_top`). 라벨은 `classify`가 앞 단계 사유부터 붙인다(`search/campaign.py`). 그래서 S3가 돈 배치 중 19건이 `no_signal`(17)·`cost_dominated`(2)로 기록됐다. 78 = 59 + 17 + 2.
- **두 번째 원인:** 확인 SR > 0인데 후보가 아닌 배치가 확인 SR ≤ 0과 같은 `unstable`로 기록됐다.
- **수정(ADR-050):** `below_bar`(확인 SR > 0, 결합 확인 미충족, 하위 사유 3개)를 더했다. `unstable`은 확인 SR ≤ 0만 뜻한다. `relabel`이 저장된 요약에 현재 규칙을 다시 적용한다(평가 재실행 없음).
- **재집계(`docs/measurements/v24-relabel.md`):** 103배치. `unstable` 59 → `unstable` 45 + `below_bar` 14(모두 `no_cross`: 교차 측정이 생기기 전 배치). 확인 SR 양수 18 = `below_bar` 14 + `no_signal`로 기록된 4.
- **함께 측정:** `sparse` 배치의 S2 점 123개 중 45개(37%)가 ADR-051 lookback 상한을 넘는다. `low_vol@1d|top100|w2`는 8개 전부다.
- **남은 것:** 앞 단계 사유로 끝난 배치의 S3는 계속 누적 N에 들어간다(의도된 동작, ADR-050 결정 4).

## F-022 (2026-11-24, 운영, 감사 v2.5 N01) 수집기가 "살아 있지만 실패"하는 상태로 53시간·74시간 동안 데이터를 잃음
- **증상:** 실시간 수집 15.9일 중 5분 이상 공백이 Upbit 호가 8,746분(38%), Binance bookTicker 4,141분(18%). 가장 긴 두 구간이 대부분이다.
  1. 2026-11-09 19:14Z ~ 11-12 00:12Z(3,407분, 모든 소스): `AttributeError: module 'sniffio' has no attribute 'current_async_library'`. 프로세스와 heartbeat는 살아 있었다.
  2. 2026-11-16 06:00Z ~ 11-19 07:00Z(4,445분, Upbit 호가만): `GET /v1/orderbook -> HTTP 404 Code not found` 262,487회.
- **발견:** v2.5 감사의 반박 서브에이전트가 `rest.log`에서 찾았고, 메인이 로그의 첫·마지막 줄과 코드로 확인했다. 그 전까지 F-017은 1번을 "PC 정지 추정"으로 적고 있었다.
- **재현:** `tests/capture/test_stale_recovery.py`(목록에 없는 코드가 섞이면 404, 실패만 하는 작업), `tests/monitor/test_monitor.py`의 `stale_job` 테스트 3개. 수정 전 코드에는 해당 함수가 없어 전부 실패한다.
- **근본 원인**
  1. 수집기가 개발용 `.venv`에서 돌았다. 같은 시각 커밋 74f38e0(11-09 19:24Z)이 `anthropic==2.7.0`을 더했고 그 의존성(httpx·anyio·sniffio 계열)이 도는 프로세스 밑에서 바뀌었다. 설치 행위 자체의 기록은 없다(**미확인**, 시각 일치와 오류 내용으로 판단).
  2. Upbit 시장 목록을 시작할 때 한 번만 정했다(`capture/run.py`의 `top_krw_markets` 1회 호출). 호가 요청은 목록 전체를 한 요청에 묶으므로 상장폐지된 코드 하나가 전체를 404로 만든다.
  3. 실패하는 작업이 있어도 프로세스는 계속 돌고 heartbeat는 갱신됐다. 모니터는 heartbeat와 사후 gap만 봤다(gap은 warn이었다).
- **수정(이 커밋)**
  - `upbit.orderbook_refreshing`: 404면 목록을 다시 받아 한 번 더 요청한다. 목록은 하루 한 번도 갱신한다(`upbit_universe` 작업).
  - `periodic(restart_after_s=300)`: 1초 작업(bookTicker, Upbit 호가)이 5분 동안 성공 없이 실패만 하면 `StaleJobError`로 프로세스를 끝낸다(exit 5). supervisor가 새 프로세스를 띄운다. 거래소가 정말 내려간 경우에 5분마다 재시작하지 않도록 작업당 6시간에 한 번만 허용한다(`run/<role>.stale.json`).
  - 모니터: heartbeat의 `last_ok_ns`로 `stale_job:<작업>` critical을 낸다(5분).
  - 수집기 전용 실행 환경 `C:\dev\qr-collector-env`(`tools/build_collector_env.ps1`). 등록 스크립트는 그 환경의 `pythonw.exe`를 쓴다.
- **영향:** 해당 구간의 bookTicker·Upbit 호가·강제청산은 영구 손실이다(공개 이력 없음).
- **리뷰에서 고친 것(같은 커밋, 각각 테스트로 재현):** (1) Upbit가 내려가 있을 때 재시작된 프로세스가 시작 단계의 목록 조회에서 죽어 Binance 수집까지 멈추던 경로 → Upbit 목록 없이 시작하고, 거래소가 응답하지 않는 실패는 재시작 사유로 세지 않는다. (2) 목록 갱신의 간격 제한 예외가 404를 덮어 재시작 조건이 영영 차지 않던 문제 → 404를 그대로 다시 던진다. (3) 재시작이 거절되면 다시 묻지 않던 문제. (4) 절전 앞뒤의 실패 두 번이 5분 실패로 계산되던 문제 → 연속 30회도 함께 요구한다(모니터도 같다). (5) 재시작이 일어나면 경보 없이 지나가던 문제 → `stale_restart` critical. (6) 환경 바꿔 끼우기 실패 때 이전 환경이 사라지던 문제.
- **남은 한계:** 시작 격리는 Upbit 쪽만이다. Binance가 응답하지 않을 때 다른 이유로 재시작되면 Upbit 수집도 Binance가 돌아올 때까지 시작하지 못한다(`measure_clock`·`top_symbols`가 시작 단계에 있다). 깨진 의존성이 전송 오류 모양으로 나타나면(예: 인증서 묶음 손상) 재시작 대상에서 빠지고 `stale_job` 경보만 난다.
- **남은 것:** 프로젝트 소스는 여전히 저장소에서 읽는다(편집 가능한 설치). 수집기 코드를 고치면 재시작해야 반영되고, 도는 동안 아직 import하지 않은 모듈을 고치면 같은 종류의 문제가 생길 수 있다. Binance 종목 목록도 시작 때 한 번 정하지만 bookTicker는 전체를 받아 걸러 쓰므로 상장폐지로 실패하지 않는다(새 상위 종목이 빠질 뿐이다).

## F-023 (2026-12-03 ~ 12-08, 운영, 감사 2026-12-09 §5a-4·§5f; 기록 2026-12-10 c3prep) agg_flow 벌크가 프로세스 메모리 상한으로 48회 멈추고 데이터 큐 예약 작업을 껐음
- **증상:** `binance.um.bulk.agg_flow_1m`(top10)이 `exit 3 process memory 1120 MB > 1024 MB`(상한 `bulk/guard.py:22`)로 멈췄다. `data-queue.log`에 같은 중단이 48회 있다(2026-12-03 08:02Z ~ 12-08 10:01Z). 10종목 중 5번째(ETHUSDT)에서 멈춰 있다. catalog 기준 진행은 ADA·BCH·BTC 83개월, BNB 82, ETH 23, 나머지 5종목 0이다(2026-12-09 조회).
- **조치:** 2026-12-08 사용자 허용으로 이전 세션이 `qr-data-queue`를 껐다(Disabled, LastRun 12-08 18:58:51, 결과 0x0). `agg_flow_1m@top30`은 큐에 없다.
- **원인:** 큰 종목 한 달치 집계가 1 GB 상한을 넘는다. 상한을 올릴지, 월을 나눌지는 정하지 않았다. 1066 MB(역추적 시점)와 1120 MB(감사 시점)의 차이는 시점 차이로 본다 [미확인].
- **남은 것(사용자 결정):** 다시 켜기 `Enable-ScheduledTask -TaskName 'qr-data-queue'`, 메모리 상한 또는 분할 방식.

## F-024 (2026-12-04 ~ , D0, 감사 §5b·§5f; 수정 2026-12-10 c3prep, 배포 전) D0 `basis`가 첫 실행부터 매번 HTTP 400 -1102 'endtime'으로 실패, 한 번도 저장되지 않음
- **증상:** `d0.contract_failed`, `basis: binance HTTP 400 ... -1102 "Mandatory parameter 'endtime' was not sent, was empty/null, or malformed."`. 첫 실패는 `d0-2026-12-04.log` 05:37:20Z(job 추가 `ae6d79c` 뒤 첫 예약 실행)다. 하루 76 / 96 / 92 / 96 / 78 / 96건(12-04 ~ 12-09), 12-10에도 계속된다. `_state`에 basis 커서가 없어 basis는 한 번도 저장되지 않았다. 다른 16계열은 정상이다.
- **원인:** `d0/jobs.py` `job_binance_contract_ls`가 `startTime`만 보내고 `endTime`을 보내지 않았다. `/futures/data/basis`만 그것을 거부한다. T0 `capture/binance.py`는 `endTime`을 보내 정상이다. Binance 문서의 규칙 자체는 [미확인]이고, 근거는 서버 응답 문구와 T0의 정상 호출이다.
- **재현:** `tests/d0/test_d0.py::test_basis_is_asked_with_an_end_time_and_its_rows_are_stored`(`endTime` 없는 basis에 400 -1102를 돌려주는 가짜 서버).
- **수정:** 모든 contract 계열이 한 페이지 창(`endTime = min(start + 500 h − 1 ms, now)`)으로 묻는다. 과거 창이 비거나 짧으면 그 실행 안에서 다음 창으로 넘어간다(`test_an_empty_window_in_the_past_moves_the_series_on`). 커서는 빈 응답만으로는 움직이지 않는다(리뷰 지적, `test_a_series_answered_only_with_empty_pages_keeps_its_cursor`). 다만 같은 실행의 뒤 창에서 행이 오면 커서가 그 행으로 옮겨지므로, 일시적으로 비었던 앞 창은 다시 묻지 않는다. 구멍을 건너는 설계의 대가다.
  - 기존 테스트 `test_a_contract_cursor_moves_only_after_its_rows_are_written`의 "모든 요청이 시작점에서"를 "계열마다 첫 요청이 시작점에서"로 바꿨다. 창으로 나눈 결과이고, 단언의 강도는 같다.
- **배포:** 운영 D0는 `C:\dev\qr-d0-env`(설치 `5308295`) 복사본이라 사용자가 다시 설치할 때까지 실패가 계속된다. 30일 창 밖으로 나간 basis는 영구 손실이다.

## F-025 (2026-12-09, D0, 감사 §5b·§5f; 수정 2026-12-10 c3prep, 배포 전) 재부팅으로 죽은 실행의 lock이 다음 슬롯을 막음
- **증상:** 12-09 08:46 KST 부팅 뒤 따라잡기 1h 실행이 08:52 Windows Update 재시작으로 죽었다. 09:07 슬롯이 `d0.locked`(exit 4)로 끝났다. 10:07에 회복했다. upbit-sec도 같은 방식으로 2슬롯을 잃었다(23:56Z, 00:00Z).
- **원인:** `d0/store.py` `job_lock`은 lock 파일의 시각만 보고 `STALE_LOCK_S`(1h 1800초) 안이면 잡힌 것으로 본다. 적어 둔 pid는 확인하지 않았다.
- **수정:** lock 나이가 이 기계의 가동 시간(`GetTickCount64`, 부팅 뒤 경과, 절전 포함)보다 길면 부팅 전에 쓴 것이므로 넘겨받는다. 빠른 시작(Fast Startup)으로 켠 경우에는 가동 시간이 초기화되지 않아 이 규칙이 작동하지 않고, 기존 stale 나이만 적용된다. 파일 형식 `"<ns> <pid>"`는 그대로다. 같은 규칙을 Upbit 백필의 D0 lock 판독(`backfill/upbit_markets.py` `d0_seconds_busy`)에도 넣었다.
- **재현:** `tests/d0/test_d0.py::test_a_lock_from_before_this_boot_is_taken_over`, `::test_a_fresh_lock_from_this_boot_still_blocks`, `tests/backfill/test_upbit_markets.py::test_a_d0_lock_from_before_this_boot_does_not_hold_the_backfill`.
- **배포:** F-024와 같다(사용자 재설치).

## F-026 (2026-06-24 데이터, 발견 2026-12-08 t5-r1 역추적; 원인 확정 2026-12-10 c3prep) 펀딩 정산 04:00 UTC 행이 4h 주기 113종목 중 108종목에서 빠짐, 검사 코드가 없어 잡히지 않음
- **증상:** 레이크 `binance.um.bulk.funding` 2026-06 파일에 06-24 04:00 UTC 행이 없다. 4h 주기 113종목 중 108종목이고, 파일은 179행이다(한 달 180).
- **원인:** **원본 결측**이다. 지금 data.binance.vision의 월 zip(3종목 확인)에도 그 행이 없고, sha256과 Last-Modified(2026-07-01)가 catalog 기록과 같다. 정상 2종목에는 행이 있다. 측정 문서는 `docs/measurements/2026-12-10-funding-0624.md`다.
- **잡지 못한 이유:** 벌크 펀딩은 QA 격자 없이 받는다(`tools/bulk_extras.py` grid `None`). gapscan은 실시간 1 Hz 원본만 본다.
- **수정:** `bulk.extras.missing_settlements` / `interval_boundaries`와 `tools/funding_scan.py`(dry run 기본)를 추가했다. dry run 결과는 받은 달 안의 결측 112건이다. catalog 기록(`--write`)은 사용자 승인 뒤에 한다.
- **영향:** 그 회차 펀딩 현금 흐름은 0이고, 특성은 as-of로 직전 값을 잇는다. t5-r1 영향 상한은 ΔSR 0.0005였다. c3 영향은 [미확인]이다. 벌크 재수집으로는 메울 수 없다.

## F-027 (2026-11-22 ~ 2026-12-10, 백테스트, 발견 2026-12-10 c3prep 검증 후속; 수정 2026-12-10 fundfix, ADR-080) 밀리초가 붙은 펀딩 정산이 mark를 못 받아 현금 흐름에서 빠짐
- **증상:** 레이크 펀딩 행의 46.0 %가 분 경계 밖에 있다. 실제 `settlements()`로 BTC·ETH·SOL·DOGE·XRP 2020~2026을 돌리면 정산의 45.8 %(36,155건 중 16,558건)가 mark null이었다.
- **원인:**
  - `backtest/panel.py` `settlements()`가 mark 1분봉을 `(symbol, event_ns)`의 정확한 일치로만 붙였다.
  - 펀딩 `event_ns`는 Binance `calc_time`이라 정산 뒤 밀리초가 붙는다(예: `00:00:00.001`).
  - mark가 null인 정산은 `market.py`가 버렸다.
- **잡지 못한 이유:**
  - 테스트(`tests/backtest/test_panel.py:110`)가 분 경계 정산만 넣었다.
  - 합성 하네스는 정산에 mark를 붙이지 않아 펀딩 현금 흐름이 늘 0이다(`validator/null_pipeline.py:592`). 그래서 하네스로도 드러나지 않았다.
- **수정:**
  - mark를 정산이 속한 분의 시가로 붙인다(미래 분은 쓰지 않음).
  - 같은 분 두 행은 둘 다 정산한다(원천 대조, 사용자 결정).
  - 실험 키에 `funding_rule: 2`를 넣는다.
  - 정산 수(in / applied)를 기록하고, 차이가 있으면 flag를 단다.
  - 고친 뒤 같은 5종목에서 남은 미정산은 93건(0.26 %)이고, mark 1분봉이 없는 분이다.
  - 보강(2026-12-11, ADR-080 보강 1): 그런 정산은 같은 분의 index 시가, 그다음 선물 시가로 정산한다. 다른 분의 값은 쓰지 않는다. 정산마다 가격 출처를 남기고 trial 지표에 출처별 건수를 둔다. 세 가격이 모두 없을 때만 `funding_dropped`다.
  - 리뷰 지적(2026-12-11): 가격 레이크가 통째로 없는 실데이터 패널은 하나도 지급하지 않으면서 표시가 없었다. 이제 실데이터 판정을 출처 열로 하므로, 그런 패널에도 키와 `funding_dropped: all n settlements unpaid ...`가 붙는다.
- **열린 것:** 같은 분 두 행 중 두 rate가 모두 0이 아닌 6건(MU 07, NVDA 09, QQQ 06, SAMSUNG 06, SAMSUNG 09, SPY 06)이 **실제 계좌에서 이중 정산됐는지는 [미확인]**이다. 계좌 income 이력이 필요하고 키는 쓰지 않는다.
- **영향:**
  - 2026-11-22 ~ 12-08 시작 백테스트 4,362건(S2 3,743, S3 593, reference 26)이 정산의 약 절반만 냈다.
  - N은 불변이다. 검증기 제출은 0건이다.
  - 재평가 정책은 ADR-080에 있다. 범위는 보강 1의 결정 4로 확정됐고(2026-12-11), 순서와 시점은 사용자 결정이다.
  - 측정 문서는 `docs/measurements/2026-12-10-funding-settlement-join.md`다.

## F-028 (2026-11-24 ~ , PowerShell 테스트, 기존 문제; 기록 2026-12-11 fundfix) Pester 1건이 한국어 Windows에서 영어 오류 문구를 기대해 실패
- **증상:** `tests/powershell/RegisterTasks.Tests.ps1`의 'refuses a space version that does not exist'가 실패한다. 스크립트는 기대대로 거부한다(exit ≠ 0). 그러나 출력이 한국어("... ValidateSet 특성의 ... 집합에 속하지 않습니다")라서, 영어 문구 `does not belong to the set "2,3,5"`와 맞지 않는다.
- **원인:** 단언이 PowerShell 오류 메시지의 영어 문구에 묶여 있다(`db7b285`, 2026-11-24부터). 이 PC는 한국어 Windows(PowerShell 5.1)다.
- **영향:** 게이트와 CI 밖이다(Pester는 게이트에 없음). main에서도 같은 1건이 실패한다. 다른 42건은 통과한다(2026-12-11).
- **조치:** 기록만 한다(사용자 결정 2026-12-11). 고친다면 문구 대신 `FullyQualifiedErrorId`(`ParameterArgumentValidationError`)나 집합 값 "2,3,5"만 확인한다.

## F-029 (2026-12-11, CI, 불안정 테스트; 원인은 c3prep F-025 `cb00104`) CI 첫 실행에서 `test_a_fresh_d0_lock_holds_the_backfill_and_a_stale_or_missing_one_does_not`가 실패하고, 같은 커밋을 재실행하자 통과
- **증상:** main `8b9b39e` push의 CI 48714719668 첫 시도에서 `tests/backfill/test_upbit_markets.py:78`이 `assert False`로 실패했다(1 failed, 2370 passed). `--failed` 재실행(시도 2)은 성공했다. 로컬 게이트(Windows)는 통과했다.
- **원인(코드 근거):** `backfill/upbit_markets.py` `d0_seconds_busy`는 `uptime_ns`를 받지 않으면 이 기계의 부팅 뒤 시간(`_since_boot_ns`, Linux에서는 `time.monotonic_ns()`)을 쓴다. 그런데 이 테스트는 `uptime_ns`를 넘기지 않으면서 "60초 된 잠금은 살아 있다"를 단언한다. 그래서 CI 러너의 monotonic 시계가 60초보다 작으면 실패한다(F-025 규칙: 부팅 전 잠금은 무시). 그 시각의 러너 값은 [미확인]이다.
- **영향:** 테스트만 해당한다. 운영 코드의 규칙은 의도대로다.
- **재발:** 같은 테스트가 main `942ec92`의 CI 48716142712에서도 실패했다. 3회 중 2회 실패로, 재실행에 기대지 않고 고쳤다.
- **수정(2026-12-11, task `c3fix1`):** 부팅 시간에 의존하던 직접 호출에 고정 `uptime_ns`(10일)를 넘긴다. 운영 코드는 바꾸지 않았다.
  - `tests/backfill/test_upbit_markets.py`의 `d0_seconds_busy` 5곳.
  - `tests/d0/test_d0.py`의 `job_lock` 4곳(잠금 인계 테스트 3곳, 빈 잠금 테스트 1곳).
  - 재현 테스트: 부팅 시간 30초(`_since_boot_ns`), 0초와 0.5초(`store.since_boot_ns`)를 monkeypatch한다. 고치기 전에 실패했고 고친 뒤 통과한다.
  - 전수 검색: `uptime_ns` 없이 부르는 나머지 3곳(`run_once` 경유)은 잠금 나이가 수 ms다(`FakeClock`이 읽을 때마다 1 ms씩 나아감). 그래서 현실적인 부팅 시간(리뷰가 2초로 모사: `tests/d0`·`tests/backfill` 274 passed)과 무관하다. `time.time_ns()`를 쓰는 다른 테스트는 현재 시각 기준이고 부팅 시간과 무관하다.

## F-030 (2026-12-22, 게이트, 불안정 테스트) `test_memory_sample_private_grows_with_an_allocation`이 게이트에서 간헐 실패
- **증상:** 2026-12-21~22의 게이트(`-n 4`)에서 세 번 실패했다(64 MB를 잡았는데 `private` 증가가 31.6 / 41.8 MB, 기준 48 MB; 1 failed, 3,160 passed). 단독 실행은 여섯 번 모두 64.0 MB였다.
- **재현(2026-12-22, task `perf1`):** 저장소 밖의 진단 플러그인으로 그 테스트 구간의 `/proc/self/status`와 `/proc/self/smaps`를 기록하며 전체 스위트를 여섯 번 돌렸다. 세 번 실패했다(증가 37.9 / 41.9 / 약 42 MB).
- **원인(측정 근거):** 테스트가 64 MB를 잡는 사이에 워커 프로세스의 다른 익명 메모리 구역이 줄어든다. 통과한 실행에서도 구역 두 곳이 3~10 MB씩 줄었고, 실패한 실행에서는 한 구역이 16.9 MB 줄었다. 64 MB 블록의 구역은 매번 +65.5 MB였다. 오래 산 워커에서 앞선 테스트들이 해제한 메모리를 할당자가 뒤늦게 커널에 돌려주는 것이다.
  - GC는 아니다: 그 구간에 1·2세대 수집은 0회였다.
  - `memory_sample`의 결함이 아니다: 블록 자체는 정확히 잡힌다.
  - 어느 할당자의 구역인지(Polars 쪽인지 glibc 보조 아레나인지)는 [미확인]이다.
- **영향:** 테스트만 해당한다. 운영 코드는 바꾸지 않았다.
- **수정:** 측정을 새 자식 프로세스에서 한다(`tests/test_jobhost.py`의 `GROWTH` 스크립트, 같은 파일의 `lower_priority` 테스트와 같은 방식). 돌려줄 잔여 메모리가 없는 프로세스라 결정적이다. 기준 48 MB와 블록 64 MB는 그대로다.
  - 실패하는 재현 테스트는 따로 만들지 않았다: 결함이 테스트의 측정 방식에 있고, 다른 구역이 줄어드는 시점을 테스트에서 결정적으로 만들 수 없다. 근거는 위의 진단 기록이다.

## F-031 (Phase 2 구현 ~ 2026-12-27, 백테스트, 발견 2026-12-27 값 감사 `dataval` F1 / F3; 수정 2026-12-27 `btfix`, ADR-087과 보강 1·2) 상장폐지된 종목을 거래·보유하고, 변동성 0인 종목에 최대 비중을 주고, 묵은 봉을 구분하지 못함
- **증상:** (a) 폐지된 선물의 거래대금 0·가격 고정 봉이 거래 가능한 구성원으로 남아 진입·보유됐다(종일 거래량 0인 구성원-날 w1 122, w2 328). (b) `vol_target`은 변동성 0에서 `target / 0`이 무한대가 되어 이름당 최대 비중을 줬고, `equal` / `equal_capped`는 변동성 추정이 없어도 비중을 줬다. (c) 1분봉이 없는 날의 패널 행이 앞 봉의 값을 표시 없이 이어받았다(구성원 188행, w1의 5일).
- **원인:** `backtest/market.py`의 거래 가능 조건이 "체결가 관측, L1에서는 봉 완전"뿐이었고, 사이징이 변동성 추정의 유효성을 보지 않았다. `backtest/panel.py`의 as-of 결합에 허용 간격이 없다.
- **영향:** 실제 패널의 모든 실행(c1~c3, 사전 점검). 크기는 표본으로만 쟀다(`docs/measurements/2026-12-27-dead-exposure.md`: 죽은 봉에 실린 총 비중 최대 0.163 % / 0.679 %). 과거 손익에 미친 영향은 **미확인**이고, 사용자 결정대로 과거 판정은 다시 하지 않는다(N 738 유지).
- **수정:** 실제 패널(`Panel.universe`가 등록 규칙)에서 죽은 봉은 거래 불가·목표 0이고 보유분은 이어받은 가격에 사전값 비용으로 강제 정리된다(두 엔진, `forced_exits`). 세 사이징은 변동성 추정이 유한하고 0보다 클 때만 비중을 준다. 묵은 봉은 `bar_stale`로 표시되어 거래 불가이고 죽은 봉이 아니다(값은 비우지 않는다: 보강 2). 실험 키 `tradable_rule: 2`, `STORE_VERSION` 3.
- **재현 테스트:** `tests/backtest/test_dead_bars.py`, `tests/backtest/test_engines.py`(ADR-087 절), `tests/backtest/test_run.py`(강제 정리 기록, 키, 조합), `tests/backtest/test_panel.py`(묵은 봉 표시). 모두 구현 전에 실패를 확인했다.
- **남은 것:** 파일이 끝난 폐지 종목의 포지션(묵은 봉으로 남는다), 1h / 4h의 죽은 봉 빈도, 모의매매 쪽의 같은 규칙. 계획 `datafill`과 매매 경로 계획으로 넘긴다. 실제 자료에서의 수정 뒤 확인은 `datafix`에서 했다(2026-12-27, 측정 문서 "실제 자료에서의 확인"). 1h / 4h의 죽은 봉 빈도는 `datafill`에서 셌다(2026-12-28, `docs/measurements/2026-12-27-datafill.md` §2; 영향은 미확인). 파일이 끝난 폐지 종목의 포지션은 그대로 남아 있다.

## F-032 (Phase 2 구현 ~ 2026-12-27, 패널 읽기, 발견 2026-12-27 값 감사 `dataval` F2; 수정 2026-12-27 `datafix`, 커밋 `98637f2`) 연구 패널이 창 다음 달(holdout 달)의 lake 파일을 열고 조각 키에 넣음
- **증상(코드 추적과 합성 자료 테스트로 본 것이다; 실제 옛 조각의 파일 목록은 보지 않았다):** 연구 창의 패널을 만들면 2023-01과 2026-07(holdout 달)의 파일이 읽혔고, 그 파일이 연구 조각의 자료 버전과 키에 들어갔다.
- **원인:** `backtest/panel.py` `load_panel`의 달 목록이 `months_between(first_bar, last_bar + timeframe + 1일)`이라 창의 끝에서 다음 달로 넘어간다. 행은 `PointInTime.rows_visible`이 버렸다.
- **영향:** 값이 샌 경로는 찾지 못했다(행은 버려졌다). 원칙("연구는 holdout 파일을 열지 않는다")과 달랐고, holdout 달 파일이 바뀌면 연구 조각의 키가 바뀌었다. 과거의 모든 연구 패널 읽기에 해당한다.
- **수정:** 연구 역할은 그 자료의 연구 창과 겹치는 달만 연다(`data/access.py` `months_in_windows`, `PointInTime.readable_months`; `load_panel`의 읽기와 `PanelStore.key`가 같은 목록을 쓴다). 걸러진 달에 파일이 있으면 열지 않고 구간의 봉인 검사를 부른다: 창을 벗어난 구간은 전처럼 거부된다. 검증기 역할은 그대로다.
- **수정 중에 만든 결함 둘(리뷰가 찾음, 같은 커밋에서 고침):** 달을 먼저 거르면 (a) 어떤 자료의 연구 창이 구간과 겹치지 않을 때 파일이 0개가 되어 봉인 검사 없이 그 열이 전부 null이 됐고, (b) index 자료가 그럴 때 정산가가 선물 시가로 대체됐다. 둘 다 회귀 테스트로 재현한 뒤 고쳤다.
- **재현 테스트:** `tests/backtest/test_panel.py`(창 다음 달 파일을 열지 않음, 거르기 전과 값이 같음, 두 거부 테스트), `tests/backtest/test_panel_store.py`(holdout 달 파일이 키에 없음), `tests/data/test_access.py`, `tests/tools/test_measure_dead_exposure_tool.py`(도구의 달 검사). 구현 전에 실패를 확인했다(도구 쪽 첫 테스트 셋은 구현과 함께 썼다).
- **실제 자료 확인:** `docs/measurements/2026-12-27-dead-exposure.md` "실제 자료에서의 확인"(새 조각 576개의 파일 달이 모두 창 안, 독립 재계산 일치).
- **남은 것:** 옛 조각(버전 2 이하, 약 3.4 GB)은 읽히지 않은 채 남아 있다(삭제는 사용자 결정). Binance 벌크 달 파일에 다른 달의 행이 없다는 것은 실제 자료에서 보지 않았다(**미확인**; 있더라도 전부터 `rows_visible`의 창 조건으로 걸러졌다).

## F-033 (2026-12-27 값 감사 `dataval` F4의 잘못된 원인 추정; 고침 2026-12-28 `datafill`) "폐지 종목의 마지막 달 파일이 없다"를 다운로드 누락으로 읽음
- **증상:** 값 감사가 연구 창의 구성원-월 41건(선물 1분봉 8, 펀딩 10, mark 7, index 7, premium 9)에 lake 파일이 없다고 세고, 폐지 종목은 "마지막 달의 파일이 빠졌다(생존 편향 방향)", 한자 이름 종목은 "다운로드 경로의 문제로 보인다"고 적었다.
- **원인(확인됨):** 파일이 빠진 것이 아니라 원천에 없다. 원천의 S3 목록과 대조하면 41건 모두 월별·일별 파일이 없다: 15건은 계약의 선물 목록이 끝난 뒤의 달, 5건은 선물 파일은 있지만 한 달 내내(LEND는 파일 끝까지) 거래대금이 0인 달, 21건은 한자 이름 두 종목의 mark·index·premium으로 원천의 그 자료가 2026-10부터만 있다. 뿌리는 유니버스 구성원 자격이 거래가 끝난 뒤의 달까지 이어지는 것이다(F-031과 같다). 감사의 추정은 원천을 보지 않고 쓴 것이었다.
- **영향:** 붕괴한 달 자체는 lake에 있으므로 "붕괴한 달의 손익이 빠진다"는 걱정은 해당하지 않는다. 계약이 없던 달·죽은 달은 죽은 봉 규칙(ADR-087)으로 거래 불가이거나 묵은 봉이다. 한자 이름 종목 7 구성원-월은 펀딩 정산 가격이 선물 시가로 대체되고 premium 신호가 빈다(그대로 남는다).
- **처리:** 받을 파일이 없어 내려받지 않았다. 대조 도구 `tools/reconcile_missing_months.py`(분류와 `after_contract`), 죽은 봉 세기 `tools/count_dead_bars.py`. 기록 `docs/measurements/2026-12-27-datafill.md`, 독립 재계산 76칸 일치.
- **수정 중의 잘못된 읽기(리뷰가 잡음):** 첫 구현은 "그 자료의 목록 끝 이후"를 "폐지 뒤의 달"로 읽었다. 그 읽기는 그 자료의 목록 끝이 선물 목록 끝보다 이른 5건(펀딩 4, premium 1)에서 틀렸다: 원천이 그 자료를 끊은 뒤에도 선물 1분봉은 계속 냈다. 선물 목록까지 끝났을 때만 "계약이 없던 달"로 센다.
- **남은 것:** 구성원 규칙의 변경 여부(등록된 규칙, 사용자 결정), 한자 이름 종목의 mark·index·premium을 다른 경로로 채울지, 벌크 수집의 상시 재개.

## F-034 (Phase 5 / 6 구현 ~ 2026-12-28, validator와 모의매매 사이, 발견 2026-12-28 매매 경로 조사; 수정 2026-12-28 `tradepath1`, ADR-088) 통과 판정이 모의매매에 닿지 않고, 모의매매가 재현 못 하는 전략을 말없이 넘김
- **증상:** (a) validator가 통과 판정을 내도 lifecycle에 `Candidate` / `Validated`가 기록되지 않아 `approved_strategies`가 항상 빈 목록이었다. (b) 조합 전략(`components`)은 자리표시 spec이 컴파일됐는데 그 spec에는 진입 조건이 없어 **주문 0건인 채 `Paper`로 승격**됐다. (c) 1d / 4h 전략은 말없이 건너뛰었고, 피드에 없는 열을 읽는 전략과 변동성 창이 피드보다 긴 전략은 비중이 생기지 않았다. (d) 정책 키·서명을 만드는 도구와 리눅스 유닛이 없었다.
- **정정(계획 `tradepath1`의 Context와 사용자에게 한 질문):** "조합 전략이 자리표시 신호로 거래된다(주문이 나간다)"고 적었는데 **틀렸다**. 옛 tick에 조합 spec을 넣어 직접 돌리면 제출 0건이다. 결함은 "틀리게 거래"가 아니라 "거래하지 않으면서 `Paper`로 올라감"이다. 계획 파일은 승인된 글이라 고치지 않았다.
- **원인:** Phase 5는 판정까지만, Phase 6은 `Validated`를 읽는 쪽만 만들었고 둘을 잇는 쓰기가 어느 계획에도 없었다. 통과한 전략이 없어 드러나지 않았다. 모의매매의 지원 범위는 코드 여러 곳의 암묵적 조건이었다.
- **수정:** ADR-088. 재현 테스트는 구현 전에 실패를 확인했다: `tests/validator/test_lifecycle.py`, `tests/validator/test_process.py`(통과 → `Validated`, 쓰기 실패 뒤 대조), `tests/paper/test_support.py`, `tests/paper/test_feed_run.py`(조합·1d의 거부, 수동 전이 없는 `approved_strategies`), `tests/tools/test_paper_policy_tool.py`, `tests/deploy/test_systemd_units.py`.
- **수정 중에 만든 결함(리뷰가 찾음, 같은 커밋에서 고침):** (1) 두 lifecycle 쓰기 가운데 둘째만 실패하면 `Candidate`에서 영구히 멈췄다(대조가 "상태 없음"만 봤다). (2) 변동성 창의 경계가 실제 패널보다 느슨했다(피드 일수 기준; 실제 결정 구간은 하루 짧다. 4일 피드에서 창마다 새 ledger로 재면 72봉까지 주문이 나가고 73봉부터 0건이다; 검사는 72봉부터 거부해 1봉 보수적이다. 처음에 "72봉부터 0건"이라고 적은 것은 한 ledger에서 창을 이어 돌린 잘못된 측정이었고 재리뷰가 잡았다). (3) 한도 파일의 NaN / Infinity가 서명됐다(NaN은 `> 0` 검사를 지나고 뒤의 비교는 모두 거짓이라 한도가 없는 정책이 된다). (4) 프로세스 쪽 키 검사가 도구보다 약했고 읽지 못하는 키에서 죽었다. (5) 교체 경로의 임시 파일이 링크를 따라갔다.
- **남은 것:** 모의매매는 여전히 1h·봉 열·단일 전략만 거래한다(`tradepath2`~`4`; 보강 2026-12-29: `tradepath2b`부터 1h / 4h / 1d와 거래량 열, 손절·재조정 주기·밴드가 없는 단일 전략이다, ADR-090 결정 6). `Limits`의 유한값 검사와 재시작 뒤의 정책 롤백은 `tradepath4`. 실제 통과 전략으로 끝에서 끝까지 본 적은 없다(통과 전략이 없다).

## F-035 (Phase 6 구현 ~ 2026-12-28, 모의매매, 발견 2026-12-28 `tradepath2b` 계획 전 조사; 수정 2026-12-29 `tradepath2b`, ADR-090) 모의매매가 백테스트와 다른 자료로 결정하고, 손절이 있는 전략을 손절 없이 거래함
- **증상:** (a) 지원 판정(`paper/support.py`)이 `exit.time_stop_bars`와 `exit.stop_loss_atr`를 보지 않아, 손절이 있는 전략이 통과하면 손절 없이 거래됐을 것이다(v5 공간에는 시간 손절 축이 있다). 신호 자신의 창도 보지 않았다. (b) 결정에 쓰는 봉이 호가 중간값이었고(거래량 = 표본 수), 결정이 한 시간 늦었고, 종목은 CLI의 8개, 유동성 순위는 한 달 묵은 월 값, 죽은 봉·묵은 봉 규칙(ADR-087)이 없었다. 통과한 전략이 없어 실제로 일어난 적은 없다.
- **원인:** Phase 6은 "돌아가는 모의매매"까지 만들었고, 백테스트와 같은 결정을 내는지는 어느 테스트도 견주지 않았다. 지원 범위는 `tradepath1`에서 처음 명시됐는데 그때 손절을 빠뜨렸다.
- **수정:** ADR-090. 재현 테스트는 구현 전에 실패를 확인했다: `tests/paper/test_support.py`(손절·신호 창·주기·유니버스), `tests/paper/test_parity.py`(목표 비중이 `prepare`와 같음, 11가지 경우), `tests/paper/test_klines.py`, `tests/paper/test_tick_klines.py`, `tests/paper/test_tick_universe.py`.
- **수정 중에 만든 결함(리뷰와 보안 감사가 찾음, 같은 커밋에서 고침; 테스트 `tests/paper/test_tick_review.py`와 `test_klines.py`의 뒤 절반을 먼저 써서 실패를 봤다):** (1) [높음] 1분봉 파일 하나를 통째로 파이썬 값으로 올렸다(100만 봉에 544 MB, 리뷰 실측; 소급 일별 파일이면 수 GB로 추정). 소급 소스는 창 밖 파일까지 매번 읽었고, 겹친 시간은 캐시 없이 tick마다 다시 읽었다. (2) 유니버스를 떠난 종목의 옛 봉이 남아 있으면 모든 결정이 매번 10분 늦었다(리뷰가 재현). (3) 읽지 못한 파일·버린 행·중복이 요약에 없었고, 읽지 못한 파일이 있어도 결정했다. (4) 넘치는 수(`float(10**400)`), 64비트를 넘는 시각, 깊은 JSON이 tick 전체를 실패시켰다. (5) 다시 읽는 중 사라진 부분 파일이 tick을 실패시켰고, 나열 순서 때문에 압축과 겹치면 하루치가 말없이 빠질 수 있었다. (6) `research.db`의 어떤 `OperationalError`든 "요청 종류 없음"으로 읽었다. (7) 유니버스가 없으면 말없이 아무것도 하지 않았다. (8) `request_top_m`이 validator가 거부하는 fold(셀의 주기·창이 아닌 것)를 받아들였다. (9) `no_data`가 승인이 끝난 전략의 청산까지 멈췄다(계획은 결정만 건너뛴다). (10) 일별 건강 점검이 유니버스 전체의 호가 봉을 읽고 쥐고 있었다.
- **고친 기존 테스트(뜻은 그대로):** `tests/paper/test_feed_run.py`의 `no_liquidity` 단언은 `no_data`로(월 값 순위가 없어졌다), 1d 전략의 거부 이유는 "주기"에서 "변동성 창"으로(1d가 지원되므로 4일 피드에서는 창이 이유다); `tests/paper/test_support.py`의 열 거부 목록에서 `quote_volume`을 `taker_ls`로(체결 거래대금이 생겼다), 여러 이유 테스트는 15m + 시간 손절로. 약하게 한 단언은 없다(리뷰 확인).
- **남은 것:** ADR-090의 "남은 차이" 여덟 가지. 실제 통과 전략으로 본 적 없음. 실제 D0 파일에서의 읽기는 계획 8단계에서 쟀다(`docs/measurements/2026-12-28-tradepath2b-d0-check.md`: 파일 1,521개에서 읽지 못한 파일·버린 행·중복 0, 처음 읽기 약 90초, 최대 RSS 약 283 MB; 개수는 독립 재계산과 일치). 재리뷰(2026-12-29)가 찾아 같은 커밋에서 고친 둘: (11) 위 (10)을 고치면서 건강 점검의 종목을 **지금 보유 중인** 종목으로 줄여, 창 안에서 열고 닫은 포지션의 보유 손익이 0으로 읽혔다(`daily_returns_from_fills`는 종가가 없는 종목을 건너뛴다; 10주를 100에 사서 이틀 뒤 50에 판 경우 -0.4 / -0.1이 0 / 0이 됐다) → 점검하는 전략의 체결에 나온 모든 종목(`paper/run.health_symbols`). (12) 위 (2)를 고친 뒤, 유니버스를 떠났고 봉이 끊긴 종목을 보유하고 있으면 가격이 없어 청산 주문이 나가지 않는데 어디에도 이름이 실리지 않았다 → 요약 `held_without_price`와 경고 `paper.held_without_price`(자동 청산은 넣지 않았다: ADR-090 남은 차이 (9)).

## F-036 (2026-12-31 `bulkport` 4단계 ~ 같은 날 발견, 유닛 `qr-external-fetch`; 임시 조치 2026-12-31, 근본 수정 2027-01-02 task `vintage`, ADR-097) 매일 받는 DefiLlama가 연구 창 달의 새 판을 씀
- 증상: 외부 받기 두 회차가 `defillama.stablecoins_1d`에 새 판 104개를 21개 달 폴더에 썼다. `ALL`(`stable_usd`)은 w1의 2개 달, w2의 12개 달 포함(파일 이름·시각만 셈).
- 원인: 원천이 과거 값을 고쳐 내고, `write_monthly`는 내용이 달라진 달마다 새 판을 쓰며, 읽기는 가장 새 판을 쓴다. 한 번만 받을 때는 문제가 없던 설계를 매일 돌렸다(계획의 조사에서 놓쳤다: 원천 목록을 정할 때 "과거 달을 다시 쓰는가"를 확인하지 않았다).
- 조치: 유닛에서 `defillama`를 뺐다(테스트 고정). 새 판은 지우지 않았다. 기록 `docs/measurements/2026-12-31-bulkport.md` 3절.
- 남은 것: 연구가 읽을 판의 고정, 닫힌 달을 다시 쓰지 않는 규칙(계획 ③ / ④). 값의 차이는 미확인.
- 근본 수정(2027-01-02, `ffe4749` / `3741466`, ADR-097, 기록 `docs/measurements/2027-01-02-vintage.md`): 다 받고 가라앉은 달의 판을 `run/research-vintage.json`에 한 번 고정하고 읽는 쪽은 그 판만 읽는다(수집은 계속 새 판을 쓴다: 닫힌 달을 다시 쓰지 않는 규칙은 만들지 않았다). 2,672개 달 고정, 같은 날 다시 받아도 그대로, 독립 재계산 일치. 다섯 소스는 유닛에 되돌렸다. 처음 낸 설계(기준 시각 하나)는 리뷰에서 결함 셋이 재현돼 버렸다. 값의 차이(판 사이에 고쳐진 크기)는 여전히 미확인(③b).
- 보강(2027-01-02, `srcaudit`): 크기는 DefiLlama `ALL`의 14개 달에서 모두 1e-3 이하다. 다른 네 소스는 견줄 판이 없다(ADR-097 보강 1).
- 보강(같은 날, 리뷰 지적): `fng`·`coinmetrics`·`dvol`·`deribit-funding`(funding / index)도 매 회차 `--start`부터 전체 이력을 받아 `month_done` 확인 없이 `write_monthly`로 간다(`tools/fetch_external.py:121-161`). 그날은 2026-12 폴더만 건드렸지만 같은 경로라 유닛에서 같이 뺐다. 남은 셋(`coinbase`·`deribit-trades`·`bybit`)의 보호는 `run/external-fetched.json` 하나다(없거나 깨지면 전부 다시 받는다, `bulk/external.py:318-326`).

## F-037 (2027-01-01 09:14 KST, 유닛 `qr-external-fetch`, task `bulkport` 7단계; 고침 같은 날) 외부 받기가 받은 파일을 메모리에 쌓아 한도 5 GB에서 죽음
- 증상: 2026-12-31 19:22에 시작한 회차가 13시간 51분 뒤 `Result=oom-kill`로 끝났다(커널 로그: 메모리 cgroup 한도, python의 anon-rss 5,229,312 kB). 그 회차는 Coinbase 2026-12, Deribit BTC 옵션 체결 2024-11~2026-11, BTC 선물 체결 2024-11~2025-09, Bybit BTCUSDT 2024-11·2024-12를 쓴 뒤였고 Bybit 2025-01을 받던 중이었다. 수집기와 다른 유닛은 영향이 없었다(실패 유닛은 이것 하나).
- 처음의 설명은 틀렸다: "Bybit 하루 파일이 커서"가 아니다. 하루 하나는 최대 787 MB(2025-01-07, 압축 90 MB), 그 달의 가장 큰 날(2025-01-20, 압축 311 MB)도 1.55 GB였다(2027-01-01, 한도 3 GB의 scope 안에서 쟀다; 자료의 값은 읽지 않았다).
- 원인(측정): `fetch_bybit_day`가 하루 압축 파일을 `response.content`로 통째로 받아 들었고, 그 덩어리가 순환 참조에 묶여 전체 GC가 돌 때까지 풀리지 않았다. 같은 날을 한 프로세스에서 40번 받으면 상주 메모리가 날마다 약 90 MB(그 파일의 크기)씩 곧게 늘어 33번째에 3 GB 한도에서 죽었고, 날마다 `gc.collect()`를 부르면 401~451 MB로 평평했다. 어느 객체가 묶는지는 미확인이다(고친 뒤에는 큰 덩어리가 없어 상관이 없다). 2026-12-31에 잰 "4,463 MB"도 이 누적이다. 여기에 Deribit이 한 달의 체결을 전부 든 뒤에야 줄이는 것이 더해졌다(둘째 회차의 BTC 선물 2025-10 한 달에 유닛 최대 2.96 GB).
- 놓친 까닭: 2026-12-31에 큰 값을 보고 "하루를 통째로 읽는다"고 추정한 채 한도만 걸었다. 하루 하나의 메모리를 따로 재지 않았다.
- 고침: Bybit은 받으면서 풀고 나눠 읽는다(`bulk/flow.py` `bybit_flow_from_stream`, 8 MiB 조각; `fetch_bybit_day`는 `client.stream`과 조각별 sha256). Deribit은 200쪽마다 커서 밀리초 앞의 체결을 시간 단위로 줄인다(`bulk/external.py` `fetch_deribit_hours`). 둘 다 옛 경로와 같은 결과를 내는 것을 테스트가 지킨다(옛 Bybit 읽기는 테스트 안에 기준으로 남겼다). 고친 뒤 같은 날 40번은 167~185 MB(최대 219 MB)로 평평하고, 가장 큰 날 세 번은 최대 212 MB다. 유닛의 `MemoryMax=5G`는 안전망으로 그대로다. 임시로 유닛에서 뺐던 `bybit`은 같은 날 되돌렸다.
- 같은 회차에서 본 것(고치지 않음, 계획 ④에 제안): `deribit-trades`는 BTC 선물 2025-10에서 오류로 끝나 ETH에 닿지 못하고 Bybit으로 넘어갔다(2025-09 파일 08:52, Bybit 첫 파일 09:04; 오류 내용은 회차가 죽어 찍히지 않았다, 미확인). 요청에 재시도가 없다(`bulk/external.py` `_get`). Bybit은 달을 쓴 뒤에만 날을 기록해(`tools/fetch_external.py`) 멈춘 달을 처음부터 다시 받는다. 도구는 도중에 아무것도 찍지 않는다.

## F-038 (2027-01-01 14:22 KST, 유닛 `qr-external-fetch`, task `bulkport` 7c; 고침 같은 날) Bybit 체결 파일에 열이 늘어 2025-04-16부터 모든 날이 거부됨
- 증상: Bybit 받기가 BTCUSDT 2025-03까지 쓰고 조용히 끝나 다음 원천으로 넘어갔다(달은 통째로 버려지고 매 회차 같은 자리에서 끝난다). 날마다 따로 불러 보면 2025-04-16부터 "Bybit trade rows have 11 columns, expected 10".
- 원인: 원천이 2025-04-16부터 파일 끝에 `RPI` 열을 붙였다(머리줄 확인: 2025-04-01은 10열, 2025-04-16과 2026-11-30은 11열). `parse_bybit_chunk`의 폭 검사가 거부했다(의도한 동작: 모르는 배치를 추측하지 않는다). 2026-12의 받기는 2024년에 머물러 만나지 못했다.
- 고침: 10열과 11열을 받는다(열한째는 읽지 않음). 머리줄이 있으면 아는 두 가지 중 하나여야 한다. 테스트로 고정.
- 남은 것: `RPI` 열이 생긴 날부터 체결 집합의 정의가 달라졌는지는 미확인(계획 ③ / ④). 도구가 실패를 도중에 찍지 않아 원천 하나가 조용히 끝난 것을 파일 시각으로만 알 수 있었다(계획 ④에 넘긴 "도중 진행 로그").
- 보강(2027-01-02, `srcaudit`): 앞뒤 30일을 견주어 2배를 넘는 변화는 없었다. 작은 변화는 이 비교로 알 수 없다.

## F-039 (2027-01-01, task `univ3` 1단계의 시작 전 측정; 고치지 않음, 설계에 반영) 유니버스 파일은 다시 만들면 과거가 달라진다
- 증상: 2026-12-31에 새로 만든 `bulk/universe-20261231.json`의 달 구간이 2026-11-09 파일(카탈로그 v1·v2의 원본)과 **과거 달에서** 다르다. 2026-11까지의 구간이 다른 종목 10개, 옛 파일에만 있는 종목 1개(NUUSDT). 카탈로그와 대조하면 v1 632종목 중 같음 605, 열린 구간의 끝만 다름 27, 다름 9, 카탈로그에만 있음 2(ANTUSDT, NUUSDT); v2도 같은 꼴(같음 554, 끝만 26, 다름 9, 카탈로그에만 2).
- 원인(파일의 이름·달만 읽음): 원천에서 ANTUSDT와 NUUSDT의 이력이 사라졌다. NUUSDT는 옛 파일에서 벌크 1일 봉으로 되살린 다섯 종목 중 하나였고 새 파일에서는 그 목록에 없다. ANTUSDT는 새 파일의 구간에 전혀 없다(REST가 무엇을 돌려줬는지는 미확인). 두 종목이 빠진 달의 100위 자리에 101위였던 종목이 들어왔다(AKRO 2022-06, TOMO 2021-12, BAT·FLOW·MKR의 끊긴 구간이 이어짐, IOST·LINA·WOO·ZIL의 구간 끝이 한 달 이동).
- 뜻: 구성원 이력은 원천을 다시 물어 재현할 수 없다. "같은 규칙으로 다시 계산"은 과거를 바꾼다(미래 정보는 아니지만 등록된 유니버스가 조용히 달라진다). 카탈로그의 v1·v2가 넣기만 하고 고치지 않는 것은 이 점에서 옳았다.
- 처리: v3의 바탕을 "유니버스 파일에서 다시 계산"이 아니라 "카탈로그에 얼어 있는 v2 행 + 그 뒤 달만 새 파일에서"로 바꾼다(계획 `univ3` 개정, 사용자 승인 필요). ANT·NU는 ADR-081이 크립토 시절의 구성원 자격을 남기기로 한 종목이다: 얼어 있는 행이 그것을 지킨다.

## F-040 (2027-01-02, task `univ3`; 고침) v3의 날짜 파일이 `bulk/`에서 유니버스 파일로 집혔다

- 증상: 2027-01-02 05:10 KST의 `qr-bulk-download` 회차가 `KeyError: 'months'`(`tools/bulk_download.py:88`)로 실패했다
  (종료 코드 1, 유닛 failed). 08:52에 `systemctl --user --failed`로 발견.
- 원인: `tools/universe_v3.py daily`가 날짜 파일을 `bulk/universe-v3-days-<date>.json`에 썼다(계획의 데이터 변경
  범위에 내가 그렇게 적었다). `qr-bulk-download`의 셸과 `tools/run_data_queue.py:121`은 "가장 새
  `bulk/universe-*.json`"을 유니버스 파일로 고르고, `universe-v3-…`는 `universe-2026…`보다 뒤에 정렬된다. 내 도구의
  `newest_report`는 `universe-2*.json`으로 그것을 피했지만 다른 읽는 쪽을 확인하지 않았다.
- 영향: 벌크 받기 한 회차(2027-01-02 05:10)가 돌지 않았다. 받은 자료의 손상은 없다(도구가 파일을 읽자마자 죽었다).
  데이터 큐(`qr-data-queue`)는 그 사이 "ALL TIERS FINISHED"로 끝나 그 파일을 쓰는 데까지 가지 않았다(로그에서 확인;
  갔다면 같은 오류였을 것이다).
- 수정: 날짜 파일은 `run/universe-v3/universe-v3-days-<date>.json`에 쓴다(`tools/universe_v3.py` `DAYS_DIR`). 실제
  파일은 같은 이름으로 옮겼다(`mv -n`, csh). 테스트
  `test_the_days_file_never_looks_like_a_universe_report_to_the_bulk_tools`: `daily` / `spans` 뒤에도 `bulk/`의 가장
  새 `universe-*.json`은 유니버스 파일이다.
- 교훈: `bulk/`에 `universe-`로 시작하는 새 파일을 두지 않는다. 새 파일의 위치를 정할 때는 그 폴더를 glob으로 읽는
  쪽(도구, 유닛의 셸)을 먼저 찾는다.

## F-041 (2027-01-02, task `srcaudit`; 열림, 계획 ④) 빈 응답인 달이 "다 받음"으로 적히고, Deribit의 과거 체결을 놓쳤다
- 증상: `deribit.trades_flow_1h`에 w1 파일이 하나도 없는데 `run/external-fetched.json`에는 2020-01부터 받았다고 적혀 있다.
- 원인: 원천이 2026-12-10부터 공개 이력을 최근 2년으로 줄였다(공지 원문 확인). 그 앞의 달은 오류 없이 빈 응답이고,
  `tools/fetch_external.py` `by_month`는 행이 0이어도 그 달을 받은 것으로 적는다. 12-03의 조사에서는 2020년 체결이 나왔지만
  받기는 12-31에 시작했다.
- 영향: w1의 옵션·선물 체결은 공개 API로 되찾을 수 없다. 2024-11은 21일부터 열흘뿐인데 온전한 달로 적힌다(보류 구간의
  달이라 연구는 열지 않는다). 연구 결과에는 영향이 없다(어느 계열도 이 열을 읽지 않았다).
- 조치: 네 열을 패널에서 뺐다. 기록 방식은 고치지 않았다(④: 행이 0인 달과 달 중간에서 시작하는 달을 따로 적는다).
- 교훈: 조사에서 본 자료는 원천이 언제든 줄일 수 있다. 쓰기로 한 공개 이력은 조사 직후에 받는다.
