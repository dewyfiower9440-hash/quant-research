# 운영 문서 (T0 원본 수집)

## 1. 상시 실행
| 항목 | 내용 |
|---|---|
| 실행 주체 | Windows 작업 스케줄러 `qr-collector-supervisor`. 일반 사용자(`LogonType Interactive`, `RunLevel Limited`), 저장된 비밀번호 없음 |
| 등록·갱신 | `powershell -File C:\dev\auto\code\tools\register_collector_task.ps1`. 다시 실행해도 안전하며, 실행 중인 인스턴스는 유지됩니다 |
| 트리거 | 로그온할 때 + 1분마다 반복(F-006, 2026-11-08 결정 6). 인스턴스가 살아 있는 동안에는 `IgnoreNew` 때문에 반복 트리거가 새 프로세스를 띄우지 않습니다 |
| 프로세스 | `pythonw.exe -m quant_research.capture.run supervisor --log-dir C:\dev\qr-data\logs`. 그 아래 자식 `rest`(REST 폴러)와 `ws`(forceOrder WS)가 있습니다 |
| 로그 | `C:\dev\qr-data\logs\{supervisor,rest,ws}.log`(JSON 줄) |
| 상태 | `C:\dev\qr-data\run\{rest,ws}.heartbeat.json`(10초 주기), incident는 `raw/collector.incidents.{rest,ws}` |
| 중복 방지 | 작업 설정 `IgnoreNew` + 프로세스별 잠금 `run\*.lock`. 수동으로 실행하면 exit 2로 거부됩니다 |

## 2. 제약 (중요)
- **로그인해야 수집이 재개됩니다.** 재부팅하거나 로그아웃하면 다음 로그인 때까지 수집이 멈춥니다. 그 구간은 gap(`process.*`, cause `restart`)으로 기록됩니다.
  - 로그인 없이 실행하려면 S4U, 비밀번호 저장, 또는 관리자 등록이 필요하며 **승인 범위 밖**입니다.
- **로그인 후 자동 재개는 미검증입니다**(2026-11-08 결정 5). PC는 사용자의 명시적 승인 없이 재부팅하지 않습니다.
  - 검증 방법: 재부팅하고 로그인한 뒤 다음을 확인합니다.
    - (1) `Get-ScheduledTaskInfo qr-collector-supervisor`의 `LastRunTime`이 로그인 시각인지
    - (2) `raw/_gaps/process.rest.jsonl` 마지막 줄의 `end_ns`가 로그인 직후인지
    - (3) heartbeat 파일의 나이가 10초 이하인지
- **장애 복구 지연(실측):** supervisor 프로세스 트리가 통째로 죽은 경우 46초(1분 트리거, 2026-11-09). 자식 하나만 죽으면 supervisor가 backoff 10초부터 재시작합니다.

## 3. 정지와 재시작
- **완전 정지:** 다음 순서를 지켜야 합니다(순서가 바뀌면 1분 안에 다시 시작됩니다).
  1. `Disable-ScheduledTask qr-collector-supervisor`
  2. `New-Item C:\dev\qr-data\run\STOP` 생성 → 자식이 세그먼트를 닫고 정상 종료하며, supervisor도 종료됩니다.
- **재개:** `STOP` 파일을 지운 뒤 `Enable-ScheduledTask qr-collector-supervisor`, 그리고 `Start-ScheduledTask qr-collector-supervisor`
- **코드 갱신 반영:** 위 순서대로 완전 정지 → `git pull` → `uv sync` → 재개. 원본 헤더의 `git_sha`로 어떤 코드가 수집했는지 구분됩니다.
- **main 병합과 T0 (fundfix, 2026-12-11).**
  - T0 환경은 main 작업 트리 `src`를 쓰는 편집 설치다(`C:\dev\qr-collector-env\Lib\site-packages\quant_research.pth` = `C:\dev\auto\code\src`, `direct_url.json` `editable: true`). 그래서 main에 병합된 코드는 **다음 자식 재시작(supervisor 재시작·재부팅) 때** T0에 들어간다.
  - 2026-12-11 병합(`8b9b39e`) 때는 의도적 재시작을 하지 않았다(사용자 결정). 근거: T0 import 경로(capture, data, normalize, monitor, adapters, catalog/store, config, errors, log, domain)와 `uv.lock`·`pyproject.toml`이, 당시 T0가 읽은 `53d0e38`(2026-12-09 08:53 시작)부터 `8b9b39e`까지 바뀌지 않았다(`git diff --stat` 결과 없음).
  - 의도적 재시작이 필요할 때의 순서: 사람이 보는 시간에 위 "완전 정지" → `STOP` 삭제 → 재개. 프로세스 트리 복구 실측은 46초(2026-11-09)이고, 공백은 `process.rest`·`process.ws` `restart`로 catalog에 기록된다.
  - 다음 자연 재시작 뒤 확인(PowerShell):
    ```powershell
    Get-ChildItem C:\dev\qr-data\run\rest.heartbeat.json, C:\dev\qr-data\run\ws.heartbeat.json | Select-Object Name, LastWriteTime   # 둘 다 10초 이내
    Select-String -Path C:\dev\qr-data\logs\supervisor.log -Pattern 'supervisor.started|supervisor.child_exited' | Select-Object -Last 6 | ForEach-Object Line   # started 뒤 child_exited 반복이 없어야 함
    ```
  - 이상하면 되돌린다: 완전 정지 → `git -C C:\dev\auto\code checkout --detach <이전 커밋>` → 재개. 원인을 찾은 뒤 같은 정지 절차로 `git checkout main`. 분리해 둔 동안에는 `qr-validator`도 그 커밋으로 돈다.

## 4. 저장·백업
- **원본:** `C:\dev\qr-data\raw\<source>\<UTC날짜>\*.jsonl`(현재 시간대) / `*.jsonl.gz`(시간대가 끝나고 10분 뒤 압축, sha256 검증 뒤 원본 삭제, ADR-006)
- **백업(임시):** `C:\dev\qr-backup`(같은 SSD, 매시간 증분, sha256 manifest, ADR-008). **SSD 고장에는 대비하지 못합니다.** 외부 백업은 OneDrive 조건부 승인 상태입니다(§6).
- **복원 리허설:** `uv run python -c "from pathlib import Path; from quant_research.capture.backup import restore_and_verify; print(restore_and_verify(Path('C:/dev/qr-backup'), Path('<임시 경로>')))"`(2026-11-08 실데이터 72/72 일치)

## 5. 카탈로그
- `C:\dev\qr-data\meta\catalog.db`(SQLite WAL). 초기화와 gap 가져오기: `uv run python -m quant_research.catalog.bootstrap`(멱등)
- 봉인 경계와 lag 정책은 수정·삭제할 수 없습니다(SQL 트리거). 변경은 새 epoch나 새 version을 추가하는 방식으로만 하며, lag는 늘리는 방향으로만 바꿀 수 있습니다.

## 6. 벌크 다운로드 작업 (작업 8)
- **작업:** `qr-bulk-download`. 등록은 `tools/register_bulk_task.ps1`로 하며, 일반 사용자 권한이고 로그인 상태에서만 실행됩니다.
  - 30분마다 시작을 시도합니다(7일 동안). 실행 중이면 무시됩니다(IgnoreNew와 `run/bulk.lock`).
- **상태 확인**
  - 진행 상태: `C:\dev\qr-data\run\bulk.progress.json`(state, weighted_progress, eta_s, totals, memory_mb)
  - 로그: `C:\dev\qr-data\logs\bulk-download-task.log`
- **종료 코드:** 0 완료, 2 이미 실행 중, 3 자원 차단으로 중지(다음 주기에 재개), 4 실패 파일 있음(다음 주기에 재시도), 1 오류
- **일시 정지:** `Disable-ScheduledTask qr-bulk-download`
  - 실행 중인 프로세스를 끝내려면 `Stop-ScheduledTask qr-bulk-download`를 실행합니다.
  - 파일 단위로 기록하므로 중간에 강제 종료해도 다음 실행에서 이어 받습니다.
- **완료 후:** `bulk/complete-universe-20261109.json`이 생기면 `Unregister-ScheduledTask -TaskName qr-bulk-download -Confirm:$false`로 작업을 지웁니다.

## 7. 절전·공백
- **절전 영향:** 노트북이 절전(덮개 닫힘, 유휴)에 들어가면 수집기 프로세스가 멈춥니다. 그동안의 실시간 데이터(bookTicker, 호가, 강제청산)는 **영구히 손실**됩니다.
- **자동 복구:** 깨어나면 프로세스가 그대로 이어서 실행됩니다. Upbit 체결(7일 범위)과 Binance 지표(30일 범위)는 자동으로 따라잡습니다.
- **공백 기록:** 이 공백은 rest 작업 프로세스의 컴팩션 주기(10분) 안에 수신 공백 스캔이 gap으로 기록합니다(`gap.detail = 'receive_gap'`). 공백이 들어 있는 시간대의 세그먼트가 닫힌 뒤에 기록됩니다.
- **조회:** `select source, start_ns, end_ns from gap where detail = 'receive_gap' order by start_ns`
- **권장(사용자 결정):** 수집 중에는 전원을 연결하고 설정 → 시스템 → 전원에서 "전원 연결 시 절전 안 함"으로 두세요. 이 SSD는 절전 중 BSOD 이력이 있습니다. Claude는 OS 전원 설정을 바꾸지 않습니다.

## 8. 모니터와 알림 (작업 10, ADR-017)
- rest 작업 프로세스가 5분마다 점검합니다. 새 incident는 `C:\dev\qr-data\run\alerts.log`에 남고 Windows 토스트로 뜹니다.
- **조회:** `select key, severity, opened_ns, closed_ns, detail from incident order by opened_ns desc`

## 9. 백업과 복원 리허설
- 백업 job(1시간 주기)이 원본을 증분 복사하고, 카탈로그 스냅샷(`C:\dev\qr-backup\catalog\catalog-YYYYMMDD.db`, 7일)을 만듭니다.
- **리허설:** `uv run python tools/restore_drill.py --to C:/dev/qr-restore-drill --snapshot` → exit 0이면 전부 일치입니다. 복원 폴더는 자동으로 지웁니다.

## 10. T1 추가 벌크와 유니버스 적재
- **등록(사용자 실행):** `powershell -NoProfile -File C:\dev\auto\code\tools\register_bulk_extras_task.ps1`(작업 `qr-bulk-extras`)
  - klines가 실행 중이면 exit 2로 끝나고 30분 뒤 다시 시도합니다.
- **상태:** `run/bulk-extras.progress.json`, `logs/bulk-extras-task.log`. 완료되면 `bulk/complete-extras-universe-20261109.json`이 생깁니다.
- **유니버스 적재(멱등):** `uv run python tools/load_universe_catalog.py --universe C:/dev/qr-data/bulk/universe-20261109.json`
- **벌크와 REST 대조:** `uv run python tools/validate_bulk_klines.py [--seed N]`
- **7일 검증 보고:** `uv run python tools/validate_week.py`

## 13. Phase 3 Director 실행
- **무료 실행(가짜 LLM):** `uv run python tools/run_director.py --cycles 10 [--seed N] [--universe-n N] [--memory off] [--policy uniform]`
- **유료 실행(승인 후에만):** `--llm claude --approve-paid-calls --max-total-usd 5`
  - 누적 청구 가능 비용은 research.db `llm_call.usage_cost_usd`(billed=1)의 합입니다.
- **조회**
  - 전이: `select c.seq, t.from_state, t.to_state, t.reason from transition t join cycle c using (cycle_id) where c.run_id = ?`
  - 비용: `select purpose, count(*), sum(estimate_usd), sum(usage_cost_usd) from llm_call group by 1`
- **잠금과 게이트:** `run/research.lock`으로 하나만 실행합니다. 자원 게이트에 걸리면 PAUSED로 멈추고, 다음 실행이 그 사이클을 이어 갑니다.

## 12. Phase 2 연구 실행
- **연구 DB:** `C:\dev\qr-data\meta\research.db`(experiment, trial, backtest_run). 쓰는 쪽은 research 프로세스 하나이며 `run/research.lock`으로 보장합니다. catalog.db에는 쓰지 않습니다.
- **스모크:** `uv run python tools/run_backtest.py [--symbols ...] [--from 2025-01] [--to 2025-06]`
  - 연구 구간만 쓸 수 있고, 봉인 경계에 닿으면 거부합니다.
  - 자원 게이트에 걸리면 exit 3으로 멈춥니다.
- **조회:** `select stage, status, count(*) from trial group by 1, 2`
- **원칙:** 모든 평가는 trial입니다(거부·실패 포함). 백테스트 수익률만으로 성공을 판단하지 않습니다(validator는 Phase 5).

## 11. 이월 운영 이슈 (Phase 1 → Phase 2, 2026-11-09)
Phase 1은 **IMPLEMENTED / OPERATIONAL_VALIDATION_PENDING**입니다(progress 머리말). 아래 이슈는 해결 기준을 충족할 때만 닫습니다. 상태 값은 OPEN / IN_PROGRESS / BLOCKED(사용자) / CLOSED이며, 닫을 때는 증거(명령 출력, run id)를 적습니다.

### OPS-001 절전으로 인한 실시간 데이터 공백
- **상태:** OPEN(사용자 결정 대기). Claude는 OS 전원 설정을 바꾸지 않습니다.
- **영향 범위:** bookTicker 1초, Upbit 호가 1초, 강제청산 WS는 공백이 영구 손실입니다. Upbit 체결(7일)과 Binance 지표(30일)는 자동으로 따라잡습니다.
- **위험도:** 높음
  - 2026-11-09에 두 번 있었습니다(190분, 83분). 7일 검증 커버리지가 82%까지 떨어졌습니다.
  - 이 SSD는 절전 중 BSOD 이력이 있습니다.
- **임시 대응책:** 수신 공백 스캔이 gap(`receive_gap`)을 기록하고 incident와 토스트 알림을 냅니다(ADR-016, ADR-017). 공백 구간은 연구에서 결측으로 처리합니다.
- **해결 계획:** 사용자가 "전원 연결 시 절전 안 함"과 덮개 닫힘 동작을 설정하거나, 절전 방지를 승인합니다(OS 설정 변경이므로 별도 승인).
- **완료 판정 기준:** 설정 후 7일 동안 receive_gap 중 절전 이벤트(506/507)와 겹치는 구간이 0건입니다.
- **Phase 2 영향:** Phase 2는 벌크 과거 데이터(klines, funding)로 동작하므로 막히지 않습니다. 실시간 데이터로 스프레드를 보정하는 일만 표본이 줄어듭니다.

### OPS-002 SSD 온도 감시 (폐지)
- **폐지(2026-12-21):** 리눅스 서버에는 해당하지 않아 장치를 제거했습니다(task `ssdremove`, ADR-012 폐지). 온도 관문, 모니터의 `ssd_monitor`·`ssd_temp` 점검, Windows 감시 스크립트가 없어졌습니다. 메모리·디스크·RAM 관문은 그대로입니다.

### OPS-003 작업 스케줄러 등록과 재부팅 후 자동 복구 검증
- **결정(2026-11-10):** 등록을 진행합니다. 등록 명령은 사용자가 실행합니다.
- **사전 확인(2026-11-10 01:3xZ)**

  | 작업 | 동시 실행 제한 | 자원 영향 | 확인 |
  |---|---|---|---|
  | `qr-upbit-backfill` | 작업 `IgnoreNew`, 잠금 `run/upbit-backfill.lock`(두 번째 실행은 exit 2) | 초당 6회 이하(candle 그룹 한도 10회/IP), 페이지마다 자원 게이트, Upbit 418이면 즉시 exit 5. 수집기는 candle 그룹을 쓰지 않습니다. 파일럿 실측 메모리 76MB | `-WhatIf` 정상, PSScriptAnalyzer 경고 0 |
  | `qr-bulk-extras` | 작업 `IgnoreNew`, klines 다운로드와 같은 잠금 `run/bulk.lock`(klines가 끝날 때까지 exit 2로 대기) | 한 번에 파일 하나, 자원 게이트. 파일럿 bookDepth 월 묶음의 메모리 530MB | `-WhatIf` 정상 |

  - 두 작업 모두 일반 사용자 권한, 우선순위 7(BelowNormal)입니다.
  - 수집기 supervisor와 잠금이 겹치지 않습니다(`supervisor.lock`, `rest.lock`, `ws.lock`과 별개).
  - 2026-11-10 01:3xZ 확인 시 klines 벌크는 마지막 실행 주기의 재검사 단계였습니다(632개 중 66번째 심볼, 기존 파일은 건너뜀).
- **상태:** BLOCKED(사용자 실행 대기)
  - `qr-upbit-backfill`, `qr-bulk-extras` 등록은 자동 모드 분류기가 거부했습니다(2회).
  - 재부팅 검증은 사용자 승인이 필요합니다.
  - `qr-collector-supervisor`와 `qr-bulk-download`는 등록돼 가동 중입니다.
- **영향 범위:** Upbit 분봉 과거 데이터와 T1 추가 데이터(funding, metrics, bookDepth, 현물 klines)가 쌓이지 않습니다. 재부팅 후 수집이 자동으로 재개되는지 확인되지 않았습니다.
- **위험도:** 중간
- **임시 대응책:** 강제 종료 후 복구는 실측했습니다(16.2초). 로그온 트리거 작업은 등록돼 있습니다.
- **해결 계획**
  - 사용자가 실행합니다:
    - `! powershell -NoProfile -File C:\dev\auto\code\tools\register_upbit_backfill_task.ps1`
    - `! powershell -NoProfile -File C:\dev\auto\code\tools\register_bulk_extras_task.ps1`
  - 사용자가 정한 시점에 재부팅하고, 재시작 gap과 하트비트로 복구 시간을 잽니다.
- **완료 판정 기준:**
  - 두 작업이 Ready/Running 상태입니다.
  - 재부팅 후 5분 안에 rest와 ws 하트비트가 재개되고, restart gap이 기록됩니다(10단계 완료 조건).
- **Phase 2 영향:** funding·basis 계열 전략은 bulk funding 이력이 필요합니다. 등록 전에는 파일럿 2개월치만 있어 이 계열의 실데이터 검증이 제한됩니다. Upbit 전략의 실데이터 검증도 마찬가지입니다.

### OPS-004 수집기 프로세스가 살아 있으나 수신이 멈춘 경우(hang)의 감지·복구
- **상태:** OPEN
- **영향 범위:** rest 작업 프로세스가 멈추면(이벤트 루프 정지, 무한 대기) 하트비트가 끊깁니다. 그런데 이 프로세스를 감시하는 모니터가 같은 rest 프로세스 안에 있어서 감지하지 못합니다. supervisor는 종료 코드만 보므로 재시작하지 않습니다. ws 프로세스가 멈춘 경우는 rest 쪽 모니터가 하트비트 120초 지연으로 감지하지만, 알림만 하고 복구는 하지 않습니다.
- **위험도:** 중간. 아직 발생 사례는 없고 가능성만 있습니다. 발생하면 실시간 데이터를 영구히 잃습니다.
- **임시 대응책:** 1초 소스는 수신 공백 스캔이 사후에 gap을 기록합니다(그 스캔도 rest 안에서 돌기 때문에, rest가 멈추면 재시작 뒤에 기록됩니다).
- **해결 계획:** supervisor가 자식의 하트비트(`run/*.heartbeat.json`의 at_ns)를 감시하게 합니다. N초(초깃값 180초) 동안 갱신이 없으면 종료하고 재시작한 뒤, `hang` 원인 gap을 기록합니다. 먼저 테스트를 만들고, 수집기 재시작으로 적용합니다(Phase 1 운영 개선, 별도 작은 계획).
- **완료 판정 기준:**
  - 단위 테스트: 하트비트가 멈춘 가짜 자식을 재시작하는지 확인합니다.
  - 실측: 테스트용 SIGSTOP 대체 수단(예: 디버그 대기 플래그)으로 자식을 멈추고, 180초 + 재시작 대기 안에 복구되는지 확인합니다.
- **Phase 2 영향:** 직접 영향은 없습니다(Phase 2는 과거 데이터 사용).

### OPS-005 외부 백업 부재
- **상태:** OPEN(보류, 2026-11-09 사용자 결정). OneDrive 5GB로는 부족합니다.
- **영향 범위:** SSD 고장, 랜섬웨어, 실수로 삭제하면 실시간 수집분(재수집 불가)과 카탈로그를 잃습니다. 벌크는 다시 받을 수 있습니다.
- **위험도:** 높음
- **임시 대응책:** 같은 SSD의 `C:\dev\qr-backup`에 원본을 증분 백업하고, 카탈로그 스냅샷을 7일 보관합니다. 복원 리허설은 통과했습니다.
- **해결 계획:** 사용자가 외장 디스크나 더 큰 클라우드를 정하면 `QR_BACKUP_ROOT`만 바꿉니다(ADR-008).
- **완료 판정 기준:** 외부 대상에 백업하고, 그 대상에서 복원 리허설이 통과합니다(`tools/restore_drill.py`).
- **Phase 2 영향:** 없습니다. 연구 산출물(`research.db`)도 같은 위험에 포함됩니다.

### OPS-006 벌크 다운로드 미완료
- **상태:** IN_PROGRESS
  - klines 4종: 444/632 심볼(70%), 2026-11-09 23:30Z 기준 약 4.2시간 남음. 실패 3건은 재시도 대상입니다.
  - T1 추가 데이터와 Upbit 분봉: 작업이 등록되지 않았습니다(OPS-003).
- **영향 범위:** 아직 받지 않은 심볼·데이터셋으로는 연구할 수 없습니다.
- **위험도:** 낮음(시간 문제)
- **임시 대응책:** Phase 2는 이미 받은 심볼과 BTCUSDT 등 파일럿 데이터로 개발·검증합니다. 데이터가 없는 조합은 결과를 만들지 않고 "데이터 없음"으로 기록합니다.
- **해결 계획:** 진행 상황을 확인하고, 다 받으면 `bulk/complete-*.json` 완료 표시와 실패 0건을 확인합니다.
- **완료 판정 기준:**
  - `complete-universe-20261109.json`과 `complete-extras-universe-20261109.json`이 있습니다.
  - Upbit 백필 완료 표시가 있습니다.
  - 실패 파일이 0건입니다.
- **Phase 2 영향:** 전체 유니버스 백테스트(생존 편향 포함)는 완료 이후에만 의미가 있습니다. 엔진과 기준 사례 검증은 영향을 받지 않습니다.

### OPS-007 7일 연속 운영 검증 미완료
- **상태:** IN_PROGRESS. 중간 보고는 1.16일치이며, `docs/measurements/validate-week.md`에 있습니다.
- **영향 범위:** 데이터 카탈로그 v1을 보고하지 못했습니다. 실시간 데이터의 품질 수치가 확정되지 않았습니다.
- **위험도:** 중간
- **임시 대응책:** 실시간 데이터에 기반한 비용 보정(스프레드 실측)은 "미검증 데이터" 표시를 달고 보고용으로만 씁니다.
- **해결 계획:** 2026-11-15 이후 `tools/validate_week.py`로 최종 판정합니다. OPS-001(절전)이 해결되지 않으면 커버리지 기준에 미달할 수 있으며, 이 경우에도 결과를 그대로 보고합니다.
- **완료 판정 기준:**
  - 창이 7일 이상입니다.
  - 기록된 gap의 원인이 모두 분류돼 있습니다.
  - OI·비율 재수집 대조, 벌크 체크섬 100%, REST 대조를 보고합니다.
  - 사용자가 커버리지 결과를 확인합니다.
- **Phase 2 영향:** 실시간 데이터(bookTicker 스프레드 등)를 비용 모델에 쓰는 기능은 "미검증" 표시를 단 채로만 동작합니다.

### OPS-008 Claude Code CLI 구독 플랜 표시 불일치 (2026-11-10)
- **상태:** OPEN
- **증상:** `claude auth status --json`(CLI 2.1.321)이 `subscriptionType=pro`, `planTier=pro`를 보고합니다. 사용자는 계정이 Max라고 확인했습니다.
  - 로그인 방식은 `claude.ai`이고 API 제공자는 firstParty입니다. 인증 정보는 출력하거나 기록하지 않았습니다.
- **영향 범위:** Director 실제 LLM 호출(`--llm claude-cli`)의 사용량 한도를 예상할 수 없습니다.
  - Pro와 Max는 5시간 세션 한도와 주간 한도가 다릅니다.
  - API 청구 경로는 쓰지 않으므로 과금에는 영향이 없습니다.
- **위험도:** 낮음. 한도에 걸리면 Director는 재시도하지 않고 PAUSED로 멈춥니다.
- **원인:** **미확인**입니다. 로그인할 때 저장된 플랜 값이 업그레이드 뒤에 갱신되지 않았을 가능성과, 다른 계정이나 조직으로 로그인했을 가능성이 있습니다.
- **해결 계획:** 사용자가 `claude auth logout`, `claude auth login`으로 다시 로그인한 뒤 `claude auth status`로 확인합니다.
  - 인증 토큰은 읽거나 추출하지 않습니다.
- **완료 판정 기준:** CLI가 보고하는 플랜이 사용자 계정 플랜과 같습니다. 그렇지 않으면 공식 지원 채널에 문의한 결과를 기록합니다.

### OPS-009 WS 수집기 7일 크래시 루프를 모니터가 1회만 알림 (2026-11-19, F-017)
- **상태:** 해결(2026-11-20, v2.2 A10): 6시간 재알림, 연속 재시작 incident, paper 등록 표시
- **증상:** 2026-11-12 09:42Z `heartbeat:ws` critical incident가 열리고 토스트 1회 뒤 재경보가 없어 7일간 아무도 몰랐습니다. supervisor는 5분마다 재시작했고 ws는 빈 heartbeat 파일 때문에 시작 직후 죽었습니다.
- **해결 계획:** (1) 열린 critical incident는 N시간(초깃값 6시간)마다 다시 알린다(`monitor/incidents.py`), (2) supervisor가 같은 자식의 연속 재시작 횟수(초깃값 10회)를 넘으면 별도 incident를 연다. OPS-004(hang 감지)와 함께 작은 계획으로 구현합니다.
- **회피책(지금):** 수집기 재배포 뒤 `C:\dev\qr-data\run\*.heartbeat.json`의 갱신 시각과 `logs\supervisor.log`의 `child_exited` 빈도를 하루 1회 눈으로 확인합니다.

### OPS-010 Windows Update 자동 재시작으로 수집 공백 (2026-12-09, 감사 2026-12-09 §5b; 기록 2026-12-10 c3prep)
- **상태:** 열림. 재시작 정책(활성 시간, 업데이트 일시 중지)은 사용자 결정이다.
- **원인**(System 이벤트 로그): 노트북을 끈 것이 아니라 업데이트 재시작이 두 번 있었다.
  - 1074 04:29:20 MoUsoCoreWorker "서비스 팩(계획됨)" → 6006 04:36:03 → 부팅 6005 08:46:19(약 4시간 10분 꺼짐, 길었던 이유는 [미확인]).
  - 1074 08:52:20 TrustedInstaller "업그레이드(계획됨)" → 6006 08:52:22 → 6005 08:53:08.
  - 41 / 6008(비정상 종료)과 42 / 107(절전)은 없다.

| 수집기·스트림 | 공백(KST, 12-09) | 기록 | 보충 |
|---|---|---|---|
| T0 `process.rest` / `process.ws` | 04:36:00 ~ 08:46:37(250.6분), 08:52:20 ~ 08:53:36 | catalog `gap` cause `restart` | 프로세스 공백 기록 |
| T0 `book_ticker_1s`, `upbit.orderbook_l1_1s` | 04:36:02 ~ 08:46:42(250.7분), 08:52:22 ~ 08:54:31, 08:55:40 ~ 08:56:11 | catalog `gap` `receive_gap`, `run/alerts.log` | 영구 손실(감사가 인용한 이 문서의 수집 공백 규칙), 연구에서는 결측 |
| T0 forceOrder WS | ws 공백과 같음 | process.ws gap | 영구 손실 |
| T0 Upbit 체결 / Binance 지표 | 같음 | — | 자동으로 따라잡음 |
| D0 `1m` premium_index | 04:29:08 ~ 08:47:11(약 258분), 08:53 1회 누락 | **로그만**(`d0/logs/d0-2026-12-08.log`) | 스냅샷이라 다시 받을 경로 없음 [미확인] |
| D0 `1h`(insurance, adl, option) | 05:07 ~ 09:07 **5슬롯 손실**. 09:07은 `d0.locked`(F-025) | 로그만 | 다시 받을 경로 없음 [미확인] |
| D0 `upbit-sec` | 04:25:39 → 09:07:09 | 로그 | 백필로 메워짐(약 3개월 보관) |
| D0 `ext` | 04:22:18 → 08:52:19, hourly 하위 작업 4회 미실행 | 로그 | coinalyze는 커서로 이어 받음(약 25시간 보관). 실제로 이어 받았는지 [미확인] |
| **12-11 23:29 재시작**(추가 2026-12-12 c3reg, c3 시작 점검): 1074 23:29:47 MoUsoCoreWorker "서비스 팩(계획됨)" → 6006 23:30:38 → 6005 23:31:29 | T0 `process.rest` / `ws` 23:30:40 ~ 23:31:42(1.0분), `book_ticker_1s`·`upbit.orderbook_l1_1s` 23:30:38 ~ 23:31:47(1.1분) | catalog `gap` 28475·28476(`restart`), 28483·28484(`receive_gap`) | 호가 1초 샘플은 영구 손실. D0 공백은 확인하지 않음 [미확인] |

- **c3 기간 대응(2026-12-12):** 사용자가 Windows Update를 최대 기간 일시 중지했다. 16:07 읽기 확인에서 `PauseUpdatesExpiryTime`은 레지스트리(`HKLM:/SOFTWARE/Microsoft/WindowsUpdate` 아래 전체)에 없고 `UpdatePolicy/Settings`의 `PausedQualityStatus`는 0이다. 일시 중지가 걸렸는지는 [미확인]이며 설정 앱(Windows 업데이트 화면의 "업데이트 재개" 버튼과 날짜)으로 확인한다.

- **D0 공백 기록:** D0에는 공백을 기록하는 경로가 없다(로그에만 있다). 방법은 c3prep 계획 3-c에 선택지 3개로 정리돼 있고, 사용자가 고르지 않아 구현하지 않았다.
- **D0 `basis`:** 공백과 별개로 12-04부터 매번 실패한다(F-024, 수정됨, 배포 전).

## 14. Phase 4 탐색 배치 (2026-11-19)
- 실행: `uv run python tools/run_search.py --s1-count 200 --top-k 10 --promote-rate 0.05 --searchers tpe,random --seed 7 --run-id <id>` (저장소 루트, 작업자 1, BelowNormal, `POLARS_MAX_THREADS=2`). 수집기 rest heartbeat가 120초보다 오래되면 배치를 거부합니다. research.lock을 잡으므로 Director 실행과 동시에 돌리지 않습니다.
- 산출: `docs/measurements/phase4-search-batch.md`(비용 예측/실측 비율, 회계, N_eff·DSR, 순위상관, Random 대 TPE). trial은 운영 research.db에 기록되며 fold `<run-id>:<family>:<searcher>`로 구분합니다.
- 주의: 합성 비교(`--compare-budget-s`)는 TPE ask 비용 때문에 예산보다 훨씬 오래 걸릴 수 있습니다(20초 예산이 30분 이상). 기본값 3초, 0이면 생략.

## 15. Phase 5 validator와 귀무 파이프라인 (2026-11-19)
- validator.db(`C:\dev\qr-data\meta\validator.db`)는 validator 프로세스만 씁니다. 아직 상시 프로세스는 없고 라이브러리·도구만 있습니다. research는 `validation_request`(research.db)에 제출하고 `ack`를 읽기 전용으로 폴링합니다.
- 비용 보정표(ADR-077 결정 6, 2026-12-06): `tools/run_validator.py`는 코드에 고정된 표 `VALIDATOR_CALIBRATION`(`validator/process.py`, 지금 `cost-cal-v1:ecb38effb8f1`)을 `C:\dev\qr-data\run\cost-calibration\`에서 읽어 모든 검증기 실행의 비용을 max(보정, 사전)으로 둡니다. 표가 없거나 손상되었거나 다른 표면 잠금·DB를 열기 전에 `{"refused": ...}`를 출력하고 **exit 3**으로 끝납니다(사전값으로 돌아가지 않음). 확인만: `uv run python tools/run_validator.py --check-calibration`(DB를 열지 않음). 표 교체는 코드 커밋과 ADR-077 보강으로만 합니다.
- 귀무 검증: `uv run python tools/run_null_pipeline.py --reps 100` → `docs/measurements/phase5-null-pipeline.md`. 반복마다 임시 폴더의 DB를 쓰고 지우므로 운영 DB에 trial이 남지 않습니다. research.lock을 잡지 않지만 CPU를 오래 쓰므로 탐색 배치와 동시에 돌리지 않습니다.

## 16. Phase 6 모의매매 프로세스 (2026-11-19)
- 등록(**사용자 실행**, 자동 모드 분류기가 거부): `! powershell -NoProfile -File C:/dev/auto/code/tools/register_paper_task.ps1` (Git Bash의 `!`는 백슬래시를 지우므로 슬래시로 적습니다). 작업 `qr-paper`, 10분 간격 tick, 로그 `C:\dev\qr-data\logs\paper.log`, heartbeat `run\paper.heartbeat.json`, 잠금 `run\paper.lock`.
- 정지: `C:\dev\qr-data\run\STOP` 파일(수집기와 공유). 수집기 rest heartbeat가 120초보다 오래되면 그 tick은 건너뜁니다.
- 정책: `C:\dev\qr-data\paper\policy.json`(`risk.policy.policy_bytes` 형식) + `policy.sig`(hex) + `policy.key`(HMAC 비밀, 모의매매 전용). 정책이 없거나 만료되면 모든 주문을 거부하고 tick 요약에 `policy` 사유를 남깁니다. 키가 32바이트 미만이거나 소유자 밖의 권한 비트가 있거나 읽히지 않을 때, 한도가 유한하지 않을 때도 주문은 나가지 않습니다(2026-12-28, ADR-088 결정 4). 다만 정책 파일이 있는 상태에서는 그 tick 자체가 실패로 기록됩니다(`paper.tick_failed`, 키 쪽은 `paper.policy_key_weak` / `_unreadable` / `_missing`): tick 요약이 없고 그 tick의 정산과 대조도 돌지 않으므로, 요약의 `policy` 사유가 아니라 로그에서 찾습니다. 키와 서명은 `tools/paper_policy.py`로 만듭니다(§41).
- 대상 전략: validator.db에서 verdict 통과 + 수명주기 `Validated`/`Paper`인 spec만, 그중 모의매매가 재현할 수 있는 것만 결정합니다(나머지는 tick 요약 `unsupported`, ADR-088 결정 3). 현재 그런 전략은 **0개**이므로 프로세스는 heartbeat만 쓰며 주문을 내지 않습니다.
- 리눅스에서의 설치와 tick 요약 읽기는 §41과 §43이다(결정에 쓰는 자료는 2026-12-29부터 D0의 체결 1분봉).
- 30일 운영 판정은 `ledger.db`의 `verify_chain`·`reconcile`과 `paper/divergence.py`의 분해 보고로 하며, 시작 시점은 사용자가 작업을 등록한 날입니다.

## 17. 모의매매 작업 해제 (v2.2 A10, 2026-11-20)
- `tools/register_paper_task.ps1`은 등록 뒤 `C:\dev\qr-data\run\paper.expected`를 만든다. 이 표시가 있으면 모니터는 paper heartbeat가 없어도 `heartbeat:paper` critical을 열고 6시간마다 다시 알린다.
- **해제 절차:** `Unregister-ScheduledTask -TaskName qr-paper -Confirm:$false` → `C:\dev\qr-data\run\paper.expected`와 `paper.heartbeat.json` 삭제. 표시만 남기면 경보가 계속된다.
- supervisor 상태(`run/supervisor.state.json`)는 60초마다 다시 쓰이며, 10분보다 오래된 상태는 모니터가 무시한다(supervisor가 꺼진 동안 이전 연속 재시작 횟수로 경보하지 않음).

## 18. 멈추지 않는 자율 캠페인 예약 작업 (v2.3, ADR-049, 2026-11-22)
- 예약 작업 등록은 자동 모드에서 거부되므로 사용자가 직접 실행한다(Gotchas). 세 작업 모두 사용자 권한(관리자 아님), 우선순위 7(BelowNormal), IgnoreNew로 등록된다. 각 스크립트는 `-WhatIf`로 무엇을 등록할지 먼저 보여 준다. 인자 검증 테스트: `Invoke-Pester -Path tests/powershell`.
- 등록 명령(Claude Code 프롬프트에서 `!`로 시작해 실행):
  - `! powershell -NoProfile -File C:/dev/auto/code/tools/register_campaign_task.ps1`
    - 매시간 실행한다. 한 번에 최대 6시간, 30일 동안 돈다. c1을 사전 등록 격자로 이어서 돌리고, 라운드마다 G2~G4 묶음과 재개방 셀을 연다.
    - 틱이 끝날 때마다 후보를 validator 대기열(outbox)에 넣는다.
    - 로그: `qr-data/logs/campaign-c1.log`
  - `! powershell -NoProfile -File C:/dev/auto/code/tools/register_data_queue_task.ps1`
    - 2시간마다 실행하고, 한 번에 tier 하나의 한 단계만 처리한다(파일럿 → 투영 → 상한 검사 → 전체).
    - 로그: `qr-data/logs/data-queue.log`, 상태: `qr-data/run/data-queue-state.json`
  - `! powershell -NoProfile -File C:/dev/auto/code/tools/register_validator_task.ps1`
    - 매시간 실행해 대기 중인 요청을 holdout에서 판정한다. 결과는 1비트로만 남긴다.
    - 로그: `qr-data/logs/validator.log`. 트레이스백에 지역변수가 남지 않는다(holdout 값 차단).
- 멈추기:
  - `Disable-ScheduledTask`는 다음 틱만 막는다. 실행 중인 틱(캠페인 최대 6시간)은 계속 돈다.
  - 캠페인을 지금 멈추려면 `qr-data/run/STOP-campaign` 파일을 만든다(다음 배치 경계에서 멈춤). 그리고 `Disable-ScheduledTask qr-campaign`.
  - 곧바로 끊으려면 `Stop-ScheduledTask`. 끊긴 배치는 재개할 때 같은 trial로 다시 돈다.
  - 데이터 큐·validator: `Disable-ScheduledTask` 또는 `Stop-ScheduledTask`에 `qr-data-queue` / `qr-validator`.
- 다시 시작하기:
  - `STOP-campaign` 파일을 지우고 `Enable-ScheduledTask`.
  - 세 작업 모두 상태 파일·catalog·ledger에서 이어 간다.
- 상태 확인:
  - 캠페인 라운드와 원인: `qr-data/run/campaign-c1.md`
    - 예약 실행은 저장소 밖에 쓴다. 커밋된 측정표를 매 틱 덮어쓰지 않기 위해서다.
    - 기록으로 남길 때 `docs/measurements/`로 복사해 커밋한다.
  - 캠페인이 기다리는 데이터: `qr-data/run/campaign-c1.json`의 `data_requests`와 캠페인 로그의 `waiting_data` 사유.
    - `data-queue.json`은 큐 순서(요청 + 기본 tier 6개 전부)이지 대기 목록이 아니다.
  - tier 상태: `qr-data/run/data-queue-state.json`
  - `skipped_cap` tier는 lake 상한(200GB)이나 디스크 여유 때문에 멈춘 것이다. 상한 상향은 사용자 결정이다.
- 동시 실행:
  - 연구 프로세스는 `run/research.lock`으로 하나만 돈다. 캠페인 두 개나 run_search와는 같이 돌지 않는다.
  - 다운로드:
    - tier 전체 다운로드는 다른 벌크 다운로드와 `run/bulk.lock`을 공유한다. 잠금이 잡혀 있으면 다음 틱까지 기다린다.
    - 파일럿은 별도 잠금(`bulk-extras-pilot.lock`)을 쓰므로 다른 다운로드와 같이 돌 수 있다.
    - 외부 소스(`fetch_external.py`)는 잠금이 없다. 예약 작업의 IgnoreNew로만 한 번에 하나씩 돈다.
  - validator는 `run/validator.lock`으로 하나만 돈다.
  - 캠페인과 다운로드는 같이 돌 수 있다. 메모리 가드는 research gate 2GB, 다운로드 RAM 1.5GB이다.
- tier 상태(`data-queue-state.json`)의 뜻:
  - `pending`·`piloted`·`running`: 진행 중. 이 tier의 데이터셋은 캠페인에서 숨겨진다(끝난 tier만 쓴다, ADR-049 보강 2).
  - `deferred`: 진척 없는 종료나 오류가 이어져 다른 tier 뒤로 미뤄졌다. 계속 재시도한다(오프라인이면 여기로 온다).
  - `done`: 완료. 이때부터 그 데이터를 요구하는 셀이 다시 열린다.
  - `skipped_cap`: lake 상한이나 디스크 여유 때문에 멈췄다. 사용자 결정이 필요하다. 다시 시도하려면 그 항목을 상태 파일에서 지운다.
  - 알림은 없다. 상태 파일과 `data-queue.progress.json`(마지막 틱)을 직접 확인한다.
- 캠페인 틱의 종료 코드: 0(라운드 대기·예산), 1(tier 상태 파일이나 다른 캠페인 파일을 읽을 수 없음), 2(다른 연구 프로세스가 잠금 보유), 3(자원 가드·STOP 파일).
- validator 질의 예산(k = 20)은 자동 제출된 후보가 판정될 때마다 줄어든다. 사전 조건 미달로 거부된 요청은 예산을 쓰지 않는다.
- 세션에서 손으로 돌리는 `run_data_queue.py`와 예약 작업은 `run/data-queue.lock`으로 겹치지 않는다(늦게 온 쪽이 exit 2).
- 첫 등록 뒤 첫 캠페인 틱은 패널 캐시를 다시 만든다(패널 코드 변경, 창·주기·top-M 조합마다 약 8~10분).

## 19. 캠페인 c2 (v2.4, ADR-050~055, 2026-11-24)
- c1은 끝난 캠페인이다. 상태 파일(`qr-data/run/campaign-c1.json`)은 보관하고, 그 S3 판정 수는 c2의 결합 기준 N에 더해진다.
- c2는 공간 v3로 돈다: lookback 상한(워밍업 90일), 펀딩 데이터 필수, 결합·Ridge 셀, 국면 게이트.
- 등록 명령(사용자 실행). 기본값이 c2와 공간 v3다. 이미 등록된 `qr-campaign`을 같은 이름으로 덮어쓰고 다시 켠다.
  - `! powershell -NoProfile -File C:/dev/auto/code/tools/register_campaign_task.ps1`
  - 먼저 확인만 하려면 끝에 `-WhatIf`를 붙인다.
  - c1을 다시 돌릴 일이 있으면 `-RunId c1 -SpaceVersion 2`를 준다. 상태 파일은 다른 공간 버전으로 재개되지 않는다(exit 1).
- 라운드 순서(사전 등록): G1′(w2·4h/1d·상위 100) → G2′(w1) → 결합(`combo`) → Ridge(`ridge`) → 1h → 상위 30 → 국면 게이트(`<계열>~regime`).
  - 새 데이터 계열(OI·테이커·현물)은 처음에는 `data_missing`으로 닫히고, 해당 tier가 `done`이 되면 다음 라운드에 다시 열린다.
  - `trend@1d`, `volatility@1d`는 90일 워밍업에 들어가지 않아 격자에 없다. 전이(예: `trend@4h`가 `cost_dominated`면 1d로)로 큐에 들어오면 `infeasible`로 기록되고 닫힌다. 그 배치는 패널·trial·S3 N을 쓰지 않는다.
  - 국면 게이트 셀은 패널에 BTCUSDT가 있어야 한다(연구 패널과 validator 패널에는 있다). 게이트가 걸린 후보를 모의매매에 올릴 때는 심볼 목록에 BTCUSDT를 넣어야 한다. 없으면 게이트가 비어 거래하지 않는다(모의매매 쪽 검사는 아직 없다).
  - 결합·Ridge 셀은 한 배치만 돈다(같은 패널에서는 같은 점이 나오기 때문).
- 상태 확인: `qr-data/run/campaign-c2.md`.
  - 배치 표에 순수익·비용·펀딩, 자기 S3, 교차 S3, 결합 SR, 결합 기준이 나온다.
  - "다음 배치의 결합 기준과 검정력" 표: 그 시점 누적 N에서의 기준(연 SR)과 참 SR별 통과 확률이다. N이 늘면 기준이 오른다.
- 원인 코드(라벨 v3):
  - `below_bar`: 확인 구간 SR은 양수지만 결합 확인을 넘지 못했다(교차 측정 없음 / 교차 SR ≤ 0 / 결합 SR ≤ 기준).
  - `unstable`: 확인 구간 SR ≤ 0.
  - `infeasible`: 실행 가능한 공간이 없다.
  - `data_missing`에 `binance.um.bulk.funding`이 보이면 펀딩 커버리지 80% 미만이거나 정산 이벤트가 없는 것이다.
- 읽기 전용 도구:
  - `uv run python tools/relabel_campaign.py --run-id c1`: 저장된 캠페인을 현재 라벨 규칙으로 다시 분류한다(평가 없음).
  - `uv run python tools/measure_combined_null.py`: 귀무 시장에서 결합 판정의 거짓 후보 비율을 잰다. 임시 DB만 쓰고, 진행 상태는 `qr-data/run/combined-null.jsonl`에 쌓여 이어서 돈다. 다른 pytest와 함께 돌리면 매우 느려진다.
- 게이트(`pytest`)를 돌릴 때: 다운로드 틱이나 다른 무거운 작업이 돌면 수집기 supervisor 타이밍 테스트가 실패할 수 있다. 그 테스트만 실패하면 `Stop-ScheduledTask qr-data-queue`(남은 `bulk_extras.py` 프로세스도 종료) 뒤 다시 돌린다. 다운로드는 다음 틱에 이어진다.

## 20. 수집기 실행 환경과 자동 복구 (v2.5, F-022, 2026-11-24)
- **실행 환경:** 수집기는 `C:\dev\qr-collector-env`의 `pythonw.exe`로 돈다. 의존성은 `uv.lock`에 고정된 것만(개발 도구 없음), 프로젝트는 편집 가능한 설치다. 저장소에서 `uv add`·`uv sync`를 해도 이 환경은 바뀌지 않는다.
- **만들기·다시 만들기:** `powershell -NoProfile -File tools\build_collector_env.ps1`. 수집기가 도는 동안에는 거부한다(잠금 파일로 확인). 옆 폴더에 만든 뒤 바꿔 끼우므로 실패해도 기존 환경이 남는다. `qr-env.json`에 만든 시각과 `uv.lock` 해시가 남는다.
- **언제 다시 만드나:** `uv.lock`이 바뀐 뒤 수집기에 그 변경이 필요할 때, 그리고 수집기 코드(`capture/`, `monitor/`, `catalog/`, `data/compact`·`gapscan`)를 고친 뒤. 순서: `Disable-ScheduledTask qr-collector-supervisor`(작업이 1분마다 다시 띄우고 STOP 파일을 지우므로 먼저 끈다) → `C:\dev\qr-data\run\STOP` 파일을 만들어 멈춤 → 잠금이 풀리면 환경 다시 만들기 → `Enable-ScheduledTask` → `Start-ScheduledTask qr-collector-supervisor`. 멈춘 동안은 공백이 생기므로 한 번에 모아서 한다. 바꿔 끼우기가 실패하면 스크립트가 이전 환경을 되돌려 놓는다.
- **등록:** `register_collector_task.ps1`은 이 환경이 없으면 등록을 거부한다(`-EnvDir`로 바꿀 수 있다).
- **자동 복구:** 1초 작업이 5분 동안 성공이 없으면 프로세스가 exit 5로 끝나고 supervisor가 다시 띄운다. 작업당 6시간에 한 번이고, 거절된 뒤에도 실패가 이어지면 5분마다 다시 묻는다. 세는 것은 재시작으로 고칠 수 있는 실패뿐이다: 거래소가 응답하지 않는 경우(재시도 뒤 포기한 요청)는 세지 않는다. 연속 30회 이상 실패해야 하므로 절전 앞뒤의 실패 두 번은 해당하지 않는다. 기록은 `run/rest.stale.json`, 로그는 `collector.stale`.
- **경보:** 재시작이 일어나면 모니터가 `stale_restart:<작업>:<시각>` critical을 6시간 동안 열어 둔다. 재시작 예산이 없어 프로세스가 계속 실패하는 동안에는 `stale_job:<작업>` critical이 난다(heartbeat가 2분 이상 뒤처져 있으면 판단하지 않는다).
- **Upbit가 내려가 있을 때 시작하면:** Upbit 목록 없이 시작해 Binance 소스를 먼저 받는다. 목록은 1초 작업이 60초에 한 번씩 다시 시도해 채운다.
- **Upbit 시장 목록:** 하루 한 번, 그리고 호가 요청이 404일 때 즉시 다시 받는다. 바뀌면 `collector.universe` 레코드(`reason`: `daily_refresh` 또는 `unknown_market`)가 남는다. Binance 호가 목록도 하루 한 번 다시 계산한다(`reason`: `daily_refresh_binance`, §42).

## 21. 추가 벌크 다운로드의 순서·건너뛰기·진행률 (v2.5 N02, 2026-11-25)
- **무엇이 느렸나:** 재개할 때마다 달 하나당 카탈로그 조회 1회가 `bulk_file` 전체 스캔이었다(0.26초). 받은 것이 늘수록 한 틱(105분)이 재확인에 다 쓰였다. `exit -9`는 오류가 아니라 틱 예산 종료다.
- **지금:** 인덱스 `bulk_file_symbol_month`(마이그레이션 0010)로 조회가 0.16ms다. 종목 순서는 w2에 필요한 달이 많은 종목 → w1 → 이름순이다. 목록의 달을 모두 가진 종목은 1주일 동안 S3 목록 요청을 건너뛴다(`run/bulk-extras-checked.json`).
- **진행률 보는 곳:** `run/bulk-extras.progress.json`의 `coverage`: `{"w2": [필요, 보유], "w1": [필요, 보유]}`. 원천에 없는 달은 필요에서 빠진다. `totals.symbols_skipped`는 건너뛴 종목 수다.
- **원천에 없는 달:** `run/bulk-extras-checked.json`의 종목별 `unavailable`. 나중에 원천에 생기면 1주일 안의 다음 확인에서 받아지고 목록에서 빠진다.
- **감속 경고:** 예산까지 돈 틱의 새 달 수를 5개까지 `run/data-queue-state.json`의 `recent_new`에 둔다. 최근 2틱이 모두 그 앞 3틱 중앙값의 절반 미만이면 `note`에 `slowing: ...`이 붙고 `data-queue.log`에 `WARNING`이 남는다.
- **처음부터 다시 확인하려면:** `run/bulk-extras-checked.json`을 지운다(다운로드한 데이터에는 영향이 없다).
- **건너뛰기의 조건:** 표시에는 그때 필요했던 달이 함께 남는다. 달이 바뀌어 필요한 달이 늘거나 유니버스 파일·`--since`가 달라지면 1주일이 안 됐어도 다시 확인한다. 목록에 달이 하나도 없는 종목(현물 쌍이 없는 종목 등)은 표시하지 않고 그 달들만 `unavailable`로 적는다(커버리지에서 빠지고, 매 틱 한 번 다시 묻는다).
- **커버리지의 분모:** 그 종류가 실제로 받는 종목만이다(`--top`, 호가 깊이 상위 20 등). 현물은 카탈로그의 종목 이름(배수 접두 없는 이름)으로 센다.
- **목록 응답 검사:** S3 목록이 `ListBucketResult`가 아니면(프록시·포털 페이지, 빈 본문) 오류로 끝난다. "원천에 파일 없음"으로 읽지 않는다.
- **테스트 범위의 한계:** `tools/bulk_extras.py`의 배선(건너뛰기, 표시, 완료 마커)은 단위 테스트가 없다. 순서·커버리지·표시 규칙은 `bulk/plan.py`의 테스트가, 목록 검사는 `bulk/s3.py`의 테스트가 다룬다.

## 22. CLAUDE.md에서 옮겨 온 운영 함정 (2026-12-04, Gotchas 40줄 상한 정리)
`CLAUDE.md` `## Gotchas`가 40줄을 넘어, 수집기(T0) 운영과 처음 설치 때만 해당하는 줄을 원문 그대로 여기로 옮겼다. 해당 작업을 할 때 읽는다.
- The scaffold .gitignore line `data/` ignored every `data/` folder, so src/quant_research/data and tests/data were never committed while the local gate passed (F-007) -> keep `/data/` (root only) and check `git status --porcelain --ignored` for ignored sources before calling a step done (2026-11-09)
- The scaffold refuses a non-empty target and deleting the workspace dir is blocked by a safety check → move existing files aside, scaffold into the empty dir, move them back (2026-11-08)
- Registering a scheduled task (Register-ScheduledTask via a tools/*.ps1) is refused by the auto-mode classifier as persistence → write the script, dry-run it with `-WhatIf`, and hand the user the `! powershell -NoProfile -File ...` command (2026-11-09; moved here 2026-12-06)
- `Stop-ScheduledTask qr-collector-supervisor` alone is undone within seconds by the task's restart settings → `Disable-ScheduledTask` first; re-registering with `-Force` re-enables it (2026-11-19)
- A 0-byte `run/ws.heartbeat.json` left by a crash made every ws restart die for 7 days with only one toast (F-017) → after any collector redeploy check `logs/supervisor.log` for repeating `child_exited` (2026-11-19)

## 23. D1: T0 수집기 S4U 재등록과 전원·덮개 확인 (2026-12-04, ADR-제안-G 채택, 기한 2026-12-31)
v2.5 단계 1의 공백 3건은 장비 정지(AC 분리 뒤 대기, 배터리 방전, BSOD 뒤 자동 재시작 꺼짐)와 "로그온해야 시작하는 수집기 작업"이 겹친 결과다. 수집기를 로그온과 상관없이(S4U) 부팅 때 시작하게 바꾸고, 전원·덮개 설정을 확인한다. **수집기가 재시작되므로 사용자가 측정·커밋이 없는 시간에 관리자 PowerShell에서 실행한다.** S4U에서 pythonw·네트워크가 정상인지는 미확인이라 4번으로 확인한다.

1. 현재 상태 기록(되돌릴 때 비교용)
   ```powershell
   Get-ScheduledTask qr-collector-supervisor | Select-Object TaskName, State, @{n='LogonType';e={$_.Principal.LogonType}}
   (Get-ScheduledTask qr-collector-supervisor).Triggers | Select-Object CimClass, Enabled
   Get-ScheduledTaskInfo qr-collector-supervisor | Select-Object LastRunTime, LastTaskResult
   ```
2. 미리 보기(아무것도 바꾸지 않음): `cd C:\dev\auto\code; .\tools\register_collector_task.ps1 -S4U -WhatIf` → `logon mode: S4U ...`와 `Register S4U scheduled task (admin)`이 나오면 된다.
3. 재등록(수집기 재시작). `Stop-ScheduledTask`만으로는 재시작 설정 때문에 몇 초 안에 다시 뜨므로 먼저 끈다(22절).
   ```powershell
   Disable-ScheduledTask qr-collector-supervisor
   Stop-ScheduledTask qr-collector-supervisor
   Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" | Where-Object CommandLine -Match 'quant_research.capture.run' | Select-Object ProcessId, CommandLine
   # 위 목록이 비어 있지 않으면 Stop-Process -Id <ProcessId> 로 끝낸 뒤 진행
   .\tools\register_collector_task.ps1 -S4U          # -Force 등록이라 작업이 다시 켜진다
   Start-ScheduledTask qr-collector-supervisor
   ```
4. 확인
   - `Get-ScheduledTask qr-collector-supervisor | Select-Object State, @{n='LogonType';e={$_.Principal.LogonType}}` → `Running`, `S4U`.
   - 1~2분 뒤 `Get-Content C:\dev\qr-data\logs\supervisor.log -Tail 20`: 새 시작 기록이 있고 `child_exited`가 반복되지 않는다. `C:\dev\qr-data\run\`의 heartbeat 파일 시각이 갱신된다.
   - 로그오프 상태 확인: 재부팅한 뒤 **로그인하지 않고** 10분쯤 두었다가 로그인해서, 그 사이 `supervisor.log`와 raw 세그먼트 파일 시각이 이어지는지 본다(S4U·네트워크 동작 확인).
5. 전원·덮개 확인(읽기만, 바꾸는 것은 사용자 판단)
   ```powershell
   powercfg /a                                                   # 지원하는 절전 상태
   powercfg /query SCHEME_CURRENT SUB_BUTTONS LIDACTION          # 덮개 닫기 동작(AC/DC 인덱스, 0 = 아무것도 안 함)
   powercfg /query SCHEME_CURRENT SUB_SLEEP STANDBYIDLE          # 절전 진입 시간(0 = 사용 안 함)
   powercfg /query SCHEME_CURRENT SUB_SLEEP HIBERNATEIDLE        # 최대 절전 진입 시간
   Get-CimInstance Win32_OSRecoveryConfiguration | Select-Object AutoReboot   # BSOD 뒤 자동 재시작(True 권장)
   ```
   AC에서 덮개를 닫아도 계속 돌게 하려면(사용자 결정): `powercfg /setacvalueindex SCHEME_CURRENT SUB_BUTTONS LIDACTION 0`, `powercfg /setacvalueindex SCHEME_CURRENT SUB_SLEEP STANDBYIDLE 0`, `powercfg /setactive SCHEME_CURRENT`. 배터리(DC) 쪽 값은 방전 종료를 막지 못하므로 그대로 둔다. 회사 노트북 정책이 값을 덮어쓰면 그대로 기록한다.
6. 되돌리기: 3번과 같은 순서에서 `.\tools\register_collector_task.ps1 -S4U` 대신 `.\tools\register_collector_task.ps1 -Rollback`(이것도 관리자 PowerShell에서: 관리자로 등록한 S4U 작업은 일반 권한으로 바꾸지 못할 수 있다. 로그온 + 1분 반복으로 돌아감). 확인은 4번과 같고 LogonType은 `Interactive`.
7. 결과(LogonType, 첫 실행 로그, powercfg 값)는 `docs/measurements/`에 남기고, ADR-제안-G 재측정(M4) 조건 (1)의 충족으로 기록한다.
8. 적용 기록(2026-12-14 11:09 KST 읽기 전용 확인; 설정은 사용자가 관리자 PowerShell에서 실행, 명령은 `C:/dev/auto/working/2026-12-14-opsnow.md`)
   - `qr-collector-supervisor` Running / S4U(트리거 Boot + 시간 반복). 12-11 23:31 업데이트 재시작에서 로그온(23:33:13)보다 먼저 23:31:30에 시작, T0 공백 1.0분(catalog gap 28475·28476). 로그오프 상태 확인(4번 셋째 줄)과 `docs/measurements/` 결과 문서는 아직이다(백로그 #16, 기한 2026-12-31).
   - 덮개 LIDACTION AC 0 / DC 0, 대기 AC·DC 0, 최대 절전 꺼짐. OPS-001 완료 판정은 7일 관찰 뒤(2026-12-21, 백로그 #12).
   - w32tm `SpecialPollInterval` 900(`w32tm /query /configuration`은 1024로 표시, 이유 미확인), 서버 `time.windows.com,0x9 time.google.com,0x9`, 예약 `qr-timesync`(매시간)·`qr-timesync-boot`(부팅 2분 뒤) SYSTEM 등록, 첫 실행 전(백로그 #13).
   - `CrashDumpEnabled` 3, `AutoReboot` 1.
   - Windows Update 일시 중지 `PauseUpdatesExpiryTime` 2027-01-18T01:36Z(만료 전 재연장: 백로그 #274). 사용 시간은 아직 7~23시(D1 문서 값 6~0시 미반영, 백로그 #11).

## 24. 하네스 v2 측정 실행 (2026-12-06, ADR-070~077 등록 보강 2·3·4, 하네스 v2.1, 설정 해시 v2 `e4cade98…`; 이전 `6bc34831…`·`5a44b345…`·`abb55d3b…`는 대체됨)
- 등록된 v2 실행만 `--trial` 없이 돈다: 비용 `cost-cal-v1:ecb38effb8f1`, 씨앗 66(M4; 62·65는 옛 조건에서 M4-0 불합격)·63(M2 재실행)·64(탐침; 61은 등록 전 3반복을 열람해 교체). 그 밖은 `--trial`(판정에 쓰지 않음).
- **등록 씨앗(56~66; 정정 2026-12-07: 지금은 56~68; 정정 2026-12-17: 코드 거부 목록은 56~90)으로는 시험 실행을 하지 않는다.** 시험은 `--trial --seed 9` 등 따로 쓴다.
- 실행 전 확인: 예약 작업과 겹치지 않게 하고(research 게이트), 보정표가 읽히는지 본다(`uv run python tools/run_validator.py --check-calibration`).
- **M4-0(강도 0 검사, ADR-071 결정 5). 통과 전에는 다른 v2 측정을 시작하지 않는다.** 약 9분(강도 0 4,000회 × 2알파, 보정 32회 × 4건, 보정 점검 500회 × 4건), 배치는 돌지 않는다.
  ```
  cd C:/dev/auto/code
  uv run python tools/measure_funnel_power.py --m1 m1a --source neutral --cost cost-cal-v1:ecb38effb8f1 --strength-zero --seed 66 --z 4,3 --state C:/dev/qr-data/run/funnel-power-m4v21.jsonl
  ```
  - 출력의 `strength_zero`에서 slow_reversion과 cross가 둘 다 `"valid": true`여야 한다. **유효 조건(v2.1, 보강 4): 4,000회 평균의 99% 구간(`lower`~`upper`)이 [−0.2, +0.2] 안.** 값은 `funnel-power-m4v21.setup.json`에 고정된다. 실측 평균과 구간이 원본의 치우침 기록이다(편향 0.1 정도는 통과한다).
  - 출력의 `calibration_check`는 보정된 강도의 실측 z다(알파:z마다 목표 `target`, 실측 `mean`, `se`, 차이 `gap`, 500회). **관문이 아니라 기록**이다. 차이가 크면(예: |gap| > 0.3) 보고에서 목표 z 대신 실측 z로 읽는다. `--m4b-report`에 `--setup M4`를 주면 보고서 끝에 이 표가 붙는다.
  - 하나라도 `false`면 멈춘다. 그 setup으로는 neutral v2 측정이 거부된다. **이 실행은 씨앗 62·65 불합격과 규칙 변경(보강 4) 뒤의 1회 한정 실행이다. 불합격이면 씨앗도 조건도 더 바꾸지 않고 v2 원본을 고친다.** 새 조건의 우연 불합격은 편향 0에서 0.0%다.
  - 씨앗 62의 `funnel-power-m4.setup.json`과 씨앗 65의 `funnel-power-m4r.setup.json`은 옛 조건의 불합격 기록이다. 고치거나 지우지 않고, 그 이름의 상태 파일로 다시 돌리지도 않는다(200회 기록은 새 조건의 기록으로 쓰이지 않는다).
  - 결과는 result-verifier 재계산 뒤 `docs/measurements/`에 기록한다.
- M4-0은 커밋된 코드에서 돌린다(커밋 전이면 setup의 `code_sha`에 `+dirty`가 붙는다). 상태 파일 이름은 새것이어야 한다(v1 행이 있는 파일에는 이어 쓰지 못한다).
- 그 뒤 순서. **아래 명령은 코드 경로를 읽어 확인한 것이고 끝까지 돌려 본 것은 아니다. 각각 실행 전에 다시 확인한다.** `COST`는 `cost-cal-v1:ecb38effb8f1`, `M4`는 `C:/dev/qr-data/run/funnel-power-m4v21.setup.json`이다.
  - **(2026-12-07, `m4close`) M4b는 조기 종료됐다: 스위치 S1 노출 미채택, 기본 꺼짐 유지(사용자 중단 결정이며 `m4b_judgment` 판정이 아니다; ADR-070 보강 2026-12-07).** 남은 기록은 끔 neutral 1,404행과 켬 neutral 548행(귀무만)이고 고치거나 지우지 않는다. 아래 3·4·5번과 켬의 나머지는 돌지 않았다. 재개는 아래와 같은 명령·같은 `--state`로 되지만 **코드 f61e996(해시 `e4cade98…`)에서만** 된다(main 반영 뒤에는 f61e996을 체크아웃한 작업 트리에서). M4a는 끔 neutral 실행이 겸한다.
  - M4b 스위치 짝(끔/켬, 상태 파일은 따로, setup은 M4-0의 것): `--m1 m1a --source neutral --cost COST --seed 66 --z 4,3 --null --setup M4 --state …/funnel-power-m4b-off.jsonl`, 켬은 `--switch s1_exposure`와 다른 `--state`. 풀어 쓰면 네 실행이다(공통: `--m1 m1a --cost COST --seed 66`).
    1. 끔 neutral: `--source neutral --z 4,3 --null --setup M4 --state …/funnel-power-m4b-off.jsonl`
    2. 켬 neutral: 1번에 `--switch s1_exposure`, `--state …/funnel-power-m4b-on.jsonl`
    3. 켬 bootstrap 귀무: `--source bootstrap --switch s1_exposure --z 4 --null --state …/funnel-power-m4b-on-boot.jsonl`. `--switch s1_exposure`가 빠지면 보고가 이 파일을 거부한다(다시 수 시간). 귀무가 먼저 돌고, 판정에는 이 파일의 귀무 888배치만 쓴다. setup은 자기 것이다(M4-0 기록을 보지 않는다).
    4. 끔 bootstrap 귀무(보고만, 선택): 3번에서 `--switch` 없이, `--state …/funnel-power-m4b-off-boot.jsonl`
    5. **짝 258개(ADR-075)**: 1번과 2번이 끝난 뒤 각각 같은 `--state`·`--setup M4`로 `--z 4 --m4b-pairs`를 한 번 더 돌린다(2번 쪽은 `--switch s1_exposure` 포함). z 4 규칙 2셀의 반복 43~128만 돈다(실행당 172배치, 둘 합쳐 약 1시간 추정·미확인).
  - 네 파일(끔 neutral, 켬 neutral, 켬 bootstrap, 끔 bootstrap)이 다 차면 채택 판정 보고를 만든다(실행 없음): `--m4b-report --off-state …/funnel-power-m4b-off.jsonl --on-state …-on.jsonl --on-boot-state …-on-boot.jsonl --off-boot-state …-off-boot.jsonl`. 판정은 규칙 셀만(z 4, 258짝), 모델 셀은 따로 보고, 판정 배치가 하나라도 없으면 "대기". 모든 행이 등록 실행의 것이어야 한다(시험 행, 다른 설정 해시·씨앗·비용표, 예산 탐침 행, 중복·설계 밖 배치는 거부). (c) 미달로 인한 기각은 스위치의 유해를 뜻하지 않는다(검정력 표: `docs/decisions.md` 보강 2). 숫자는 result-verifier 재계산 뒤 ADR로 기록한다. 등록 실행의 M1 보고는 씨앗 59 기준이라 나오지 않는다(c3 전 할 일).
  - **(2026-12-07) 같은 시장 반복은 c3 전에는 돌리지 않는다(ADR-072 보강 2026-12-07). 탐침은 main 반영 뒤, M2 재확인 다음에 새 해시 `fa42d9e1…`로 돌리고 c3 등록 전에 끝낸다(ADR-074 보강 2026-12-07; 명령은 아래 그대로, 새 상태 파일).**
  - 같은 시장 반복(약 1.7시간): `--m1 m1a --repeat --source neutral --cost COST --seed 66 --z 4 --setup M4 --state …/funnel-power-m4c-repeat.jsonl`.
  - 탐침(약 41분, `--z 4`가 있어야 등록 검사를 통과한다): `--m1 m1a --probe low_vol --cost COST --seed 64 --z 4 --state …/funnel-power-m4c-probe.jsonl`. 탐침 점은 low_vol 격자 중앙 spec이다. 반복 측정은 격자 중앙 spec이 아니라 계열 셀 탐색이다(slow_reversion → mean_reversion, cross → low_vol).
  - **M2 재실행은 자기 setup(씨앗 63)으로 강도 0 검사를 한 번 더 한다(M4-0과 같은 v2.1 조건: 4,000회, 99% 구간이 ±0.2 안; 등록 절차, 사용자 결정 2026-12-06; M4-0 기록을 읽지 않는다).** 먼저 `--m2 precise --source neutral --cost COST --seed 63 --strength-zero --state …/funnel-power-m2-v2.jsonl`, 통과하면 같은 `--state`로 `--strength-zero` 없이 다시 돌린다. 이 검사가 `false`면 M2 재실행을 시작하지 않는다.
    - (2026-12-07) 이 실행은 끝났다(344행, 판정 기록 `docs/measurements/2026-12-07-m2v2-verdict.md`). 씨앗 63은 이제 등록 실행이 아니다.
- **검증기 규칙 적용 뒤(ADR-076 보강 2, 2026-12-07, 설정 해시 v2 `fa42d9e1…f657`, 규칙 해시 `6f442c6d…cb8f`).**
  - **반영 순서.** 이 변경이 든 커밋에서는 하네스의 모든 판정이 새 규칙(lag 스트레스도 H0 기각)으로 나오고, 새 해시의 실행은 `e4cade98…` 행이 있는 상태 파일에 이어 쓰지 못한다. **main 반영은 M4b 상태 파일 넷이 다 차고 M4a·M4c도 끝난 뒤, 사용자 지시로 한다.** `--m4b-report`는 반영 뒤에도 M4b 행을 `e4cade98…`로 대조한다(`M4B_SETTINGS_DIGEST`). **M4a·M4c는 옛 규칙(`e4cade98…`)으로 잰다(사용자 결정 2026-12-07): main 반영 전에, f61e996의 코드로.** main 반영·재묶기·M2 재확인은 M4 측정(M4a·M4b·M4c)이 모두 끝난 뒤 사용자가 지시한다. **(2026-12-07 `m4close`에서 변경: M4b 조기 종료, M4a는 끔 실행이 겸함, 같은 시장 반복 보류, 탐침은 반영 뒤. 그래서 반영을 기다릴 측정이 없다. 순서: main fast-forward → 그 폴더의 게이트 → 재묶기 dry-run → `--apply` → 기록 커밋 → M2 재확인 → 탐침.)**
  - **epoch 2 예산 재묶기(사용자 실행, 1회).** **재묶기는 main 반영 직후에만 한다. 그 전에는 실행 금지다**(main이 옛 규칙인 동안 재묶으면 옛 코드의 검증기가 시작을 거부하고, 새 규칙의 코드는 아직 main에 없다). 운영 `validator.db`의 epoch 2 예산은 옛 규칙 해시 `9755de81…`에 묶여 있어 새 규칙의 검증기는 시작을 거부한다. **먼저 research 쪽에 옛 규칙으로 대기 중인 검증 요청이 없는지 본다**(있으면 재묶기 뒤 검증기가 거부로 닫는다: 새 규칙으로 다시 제출). 확인 명령(읽기 전용, `mode=ro`): `uv run python -c "import sqlite3; c=sqlite3.connect('file:C:/dev/qr-data/meta/research.db?mode=ro', uri=True); print(c.execute('select count(*), count(distinct rule_hash) from validation_request').fetchone())"`. **출력이 `(0, 0)`이어야 재묶기를 진행한다**(research 쪽 요청이 한 건도 없다; 2026-12-07 확인값 `(0, 0)`). 0이 아니면 멈춘다: 대기는 `validation_request` 가운데 validator.db `submission`에서 `judged`·`refused`가 아닌 것이라(`validator/process.py` `pending_requests`) 검증기 쪽 대조가 필요하다. 그다음 dry-run: `uv run python tools/rebind_validator_rule.py`(DB를 읽기 전용으로 열고 내용을 바꾸지 않는다. WAL 보조 파일 `-wal`·`-shm`이 옆에 생길 수 있고 변경은 담기지 않는다. 현재 행과 바뀔 값·거부 사유를 JSON 한 줄로 낸다). 문제가 없으면 `uv run python tools/rebind_validator_rule.py --apply`. used 0 · 제출 0 · 판정 0 · 저장된 해시가 `9755de81…`일 때만 바꾸고, 바꾸기 전에 `qr-data/backups/validator/validator-<UTC>-pre-rebind.db`를 만든다(백업 실패면 바꾸지 않음). **DB 구조는 그대로 두고 기록은 저장소에 남긴다(사용자 결정 2026-12-07; DB 안에는 변경 기록이 없다).** `--apply`를 돌린 날 `docs/measurements/YYYY-MM-DD-validator-rule-rebind.md`를 만들어 커밋한다. 적을 것: (1) dry-run과 `--apply`가 낸 JSON 한 줄씩 그대로, (2) 백업 파일의 전체 경로, (3) 백업 파일의 SHA-256(`certutil -hashfile <백업 경로> SHA256` 또는 PowerShell `Get-FileHash <백업 경로> -Algorithm SHA256`), (4) 실행 시각(UTC)과 그때의 main 커밋(`git rev-parse HEAD`), (5) 재묶기 전에 확인한 대기 검증 요청 수. 백업 파일 자체는 커밋하지 않는다(데이터는 저장소 밖). 검증기가 돌고 있으면(`run/validator.lock`) 거부한다. 종료 코드 0 = 문제 없음·적용·할 일 없음, 2 = 거부.
  - **M2 재확인(씨앗 67, 새 상태 파일).** 강도 0 검사부터: `uv run python tools/measure_funnel_power.py --m2 precise --source neutral --cost cost-cal-v1:ecb38effb8f1 --seed 67 --strength-zero --state C:/dev/qr-data/run/funnel-power-m2-v3.jsonl`. `valid: true`면 같은 명령에서 `--strength-zero`를 빼고 `--max-minutes 600`을 붙여 돌린다(344배치). 보고서(`funnel-power-m2-v3.md`)의 "M2 유효 판정" 절을 읽는다:
    - `extend_overfit`(overfit이 검증기에 0건): 같은 명령에 `--overfit-x2`를 붙여 한 번 더 돌린다(overfit 8 → 16, 1회 한정). 그래도 0건이면 `valid_overfit_unconfirmed`(overfit은 미확인으로 닫고 lookahead·short_holdout으로 판정).
    - `extend_lookahead`: 기존 규칙대로 `--lookahead-x2`.
    - `invalid`: 결함이 검증기를 통과했다. 측정은 무효이고 검증기를 고친다(ADR-067 결정 6).
    - `valid` / `valid_overfit_unconfirmed`: 이 M2가 기준선이다. 다음 M2부터 `--m2-baseline <이 파일>`로 등록 허용치(0.10 / 0.05 / 0.10 / 0)와 견준다(`--m2-tolerance`는 `--trial` 전용).
  - 등록 씨앗은 56~67이다(정정 2026-12-07: 아래 보강 3 절차로 56~68). 이 씨앗으로는 시험 실행을 하지 않는다(시험은 씨앗 9; 코드가 막는 것이 아니라 운영 규칙이다).
    - (2026-12-07) 씨앗 67의 M2 재확인(B 규칙)은 끝났다(344행, `funnel-power-m2-v3.jsonl`). 그 행은 ADR-076 보강 3의 확인 자료로 쓰였고 이제 등록 실행이 아니다.
- **검증기 규칙 C4(0.25) 적용 뒤(ADR-076 보강 3, 2026-12-07, task `adr076c4`, 설정 해시 v2 `a1ce2b48…69cb`, 규칙 해시 `cd87ba40…ce09`, `STRESS_VERSION` 4).** 위 보강 2 절차 중 바뀐 것만 적는다.
  - **반영 순서(사용자 실행).** 브랜치 `adr076c4`는 `t5impl` 위에 있고, main(t5impl 반영 뒤)을 병합해 두어 main이 그 조상이다(사용자 결정 2026-12-07 (가)). `C:/dev/auto/code`에서 진행 중인 측정이 없을 때:
    1. `git -C C:/dev/auto/code merge --ff-only adr076c4`(t5impl이 아직 main에 없더라도 이 한 번으로 함께 들어간다)
    2. 그 폴더에서 게이트
    3. push
    4. 대기 요청 확인(아래)
    5. 재묶기 dry-run
    6. `--apply`
    7. 기록 문서 커밋
    8. M2 재확인(씨앗 68) — **완료(2026-12-08, valid; `docs/measurements/2026-12-08-m2v4-verdict.md`)**
    9. ~~탐침(씨앗 64)~~ (정정 2026-12-07) 탐침은 다시 돌리지 않는다. 이미 끝났고(not_reproduced), 탐침 모드는 검증기 판정을 쓰지 않아(`tools/measure_funnel_power.py:877` "no search, no verdict") 규칙 변경과 무관하다.
    - (2026-12-07) 1~7은 실행됐다: main `1272166`, 재묶기 12:47Z, 기록 `docs/measurements/2026-12-07-validator-rule-rebind-2.md`.
    - 2~6 사이에 검증기 예약 작업(`qr-validator`)이 돌면 **거부(예외)로 끝나는 것이 정상이다**: 새 코드의 규칙 해시(`cd87ba40…`)가 예산의 해시(`6f442c6d…`)와 달라 `ensure_budget`가 시작을 막는다(질의·제출은 생기지 않고 재묶기 조건도 깨지지 않는다). 이 실패를 고치려 하지 말고 재묶기를 마친다.
    - 진행 중인 탐침 측정의 행(`fa42d9e1…`)에는 새 해시의 실행이 이어 쓰지 못한다(ADR-067 보강 2). 탐침을 끝까지 마친 뒤 반영하거나, 반영 뒤 새 상태 파일로 다시 돈다.
  - **epoch 2 예산 재묶기(두 번째).**
    - 확인 명령과 조건은 보강 2와 같다. 대기 요청 `(0, 0)`일 때만 진행하고, used 0 · 제출 0 · 판정 0이어야 한다.
    - 이번에는 저장된 해시가 **`6f442c6d…`(B)**일 때만 바뀐다. 도구의 `OLD_RULE_HASH`이고, `9755de81…`에 묶인 예산은 거부한다.
    - 새 해시는 `DecisionRule().hash()` = `cd87ba40…`다.
    - 순서: dry-run `uv run python tools/rebind_validator_rule.py` → `--apply` → `docs/measurements/YYYY-MM-DD-validator-rule-rebind-2.md`. 적는 다섯 가지는 보강 2와 같다.
  - **M2 재확인(씨앗 68, 새 상태 파일).**
    - 먼저 강도 0 검사: `uv run python tools/measure_funnel_power.py --m2 precise --source neutral --cost cost-cal-v1:ecb38effb8f1 --seed 68 --strength-zero --state C:/dev/qr-data/run/funnel-power-m2-v4.jsonl`.
    - `valid: true`면 같은 명령에서 `--strength-zero`를 빼고 `--max-minutes 600`을 붙인다.
    - 보고서의 "M2 유효 판정"을 읽고 위 분기(`extend_overfit` 등)를 따른다. 다음 절 "ADR-076 lag 규칙별 생존"(OLD·B·C4의 단독 탈락)도 함께 읽는다.
    - 기준선 규칙(첫 유효 M2)과 허용치는 바뀌지 않았다.
    - **(2026-12-08) 완료.** 344행(`funnel-power-m2-v4.jsonl`, 행 `code_sha` `4a31bc8`), 강도 0 유효, M2 유효 판정 `valid`(lookahead 8/8, overfit 1/1, short_holdout 5/5), 귀무 후보 0/80, 심은 신호 통과 27/240, lag 규칙별 생존 OLD 28 / B 21 / C4 27. 판정 기록 `docs/measurements/2026-12-08-m2v4-verdict.md`. 현행 규칙의 첫 유효 M2이므로 다음 M2는 `--m2-baseline C:/dev/qr-data/run/funnel-power-m2-v4.jsonl`로 견준다. 씨앗 68로 다시 돌리지 않는다.
  - 등록 씨앗은 56~68이다.
- **c3 전 할 일(기록만, 미구현):** (1) 도구가 쓰는 장부 항목에 데이터 버전을 넣는다(ADR-072 결정 6의 데이터 변경 재개 규칙). (2) `tools/run_campaign.py --space-version`이 5를 받게 한다. (3) 등록 v2 실행의 M1 보고(씨앗 59 기준 검사). (4) ADR-078의 잔차 선택을 c3 기본으로: `--selection-sr residual` 플래그(지금 도구에 없고 `CampaignConfig.selection_sr`의 기본은 `"raw"`). (5) `--stage1-rule` 플래그. (6) 하네스 `--trial`이 등록 씨앗을 거부하게 한다(ADR-070~078 정정 보강 5).
  - **(2026-12-10, task `c3prep`) (1) ~ (6) 구현됨**("c3 준비 보강", `docs/decisions.md` 끝).
    - 번호 정정(감사 §1c-14): 이 목록의 (6)은 decisions.md "정정 보강 5"의 (7)과 같은 항목이다. 거부 범위는 56~70이다.
    - 새 플래그: `--space-version 5`, `--selection-sr`(기본 residual; c1·c2를 이어 돌릴 때는 `--selection-sr raw`), `--stage1-rule`, `--selection-rule`(f1b는 v5 + `--selection-sr raw`).
    - `measure_funnel_power.py`의 `--seed`는 이제 기본값이 없다. 시험 실행은 9를 쓰고, 등록 실행은 씨앗을 명시한다.
    - c3 기본값(A / B / C)은 H5에서 사용자가 정한다.
    - **(2026-12-10, task `fundfix` 8-c) 위 주의 해소:** `tools/register_campaign_task.ps1`이 `-SpaceVersion`(2, 3, 5), `-SelectionSr`(raw | residual; 빼면 v2·v3은 raw(c1·c2 이어 돌리기), v5는 거부: c3는 명시해야 한다, 리뷰 지적으로 2026-12-11 변경), `-Stage1Rule`(r0 | r1 | r2, 기본 r0), `-SelectionRule`(funnel | f1b, 기본 funnel)을 받아 넘긴다. f1b는 v5와 raw만 허용하고, 아니면 등록 때 거부한다. Pester는 `tests/powershell`에서 `-WhatIf`로 돈다. `qr-campaign`은 Disabled 그대로다(등록하지 않음). 참고로 기존 Pester 'refuses a space version that does not exist'는 한국어 로캘에서 오류 문구가 달라 main에서도 실패한다(기존 실패).
    - **H5 결정 항목 추가(2026-12-10, task `fundfix`, ADR-080 후속):** 주식·ETF 토큰 무기한 선물(AAPL, NVDA, SPY, QQQ, SAMSUNG 등; 2026년 상장, 1h 펀딩, 같은 분 두 정산이 있는 상품군)을 c3 연구 유니버스에 넣을지 정한다.
    - **재평가 정책(ADR-080 초안, 채택 전):** 펀딩 정산 결함(F-027)에 영향받은 백테스트 4,362건의 판정을 c3 등록 전에 재평가할지 정한다.
    - **(해소됨, 위 fundfix 8-c 줄)** **주의(리뷰 지적):** `tools/register_campaign_task.ps1`은 아직 `--selection-sr`와 c3 플래그를 넘기지 못하고 `-SpaceVersion`도 (2, 3)만 받는다. `qr-campaign`(Disabled, 2026-12-10 확인)을 c2로 다시 켜면 매 틱이 "resume with other settings"(exit 1)로 끝난다. c2를 다시 돌리려면 스크립트에 `--selection-sr raw`를 넣어야 하고, c3 예약은 c3 등록 때 스크립트를 고친다(이번 범위 밖).
- c3 옵션(`tools/run_campaign.py`): `--n-cap 1000 --family-budget 1.5 --cost-calibration cost-cal-v1:ecb38effb8f1 --s1-calibrated --harness-recovery <z 4 회수/심은 수>`. `--min-s1-exposure`는 쓰지 않는다(S1 노출 스위치 미채택, ADR-070 보강 2026-12-07; 이 줄의 옛 값 0.05는 2026-12-07에 뺐다). `--harness-recovery`의 z 4 회수는 현행 검증기 규칙(C4(0.25))으로 다시 잰 값을 쓴다(ADR-070~078 정정 보강 1). 모두 c3 등록 때 정해 켠다(기본은 꺼짐, c1·c2 재개 그대로; c3 등록값은 `--n-cap 957`, `--universe v2`, `--harness-recovery 2/60`, §27.3). 보정표를 못 읽거나 장부 파일이 깨져 있으면 시작 전에 거부(exit 3)한다.

## 25. T5 재료 사전 점검 (2026-12-07, ADR-073 구현 메모, task `t5impl`)
- 도구: `tools/precheck_ingredients.py`. 목록 형식은 `search/precheck.py`의 `PrecheckList`, 예시는 `docs/examples/t5-precheck-list.example.json`(합성 시장용, 등록 목록 아님).
- **등록된 목록은 `t5-r1` 하나다**(2026-12-08, "ADR-073 보강: 재료 목록 `t5-r1` 등록"). 파일은 `docs/precheck-lists/2026-12-08-t5-r1.json`(sha256 `22fc6b17…dfb2b`)이고, 실데이터로 도는 것은 이 목록뿐이다.
  ```
  cd C:/dev/auto/code
  uv run python tools/precheck_ingredients.py --list docs/precheck-lists/2026-12-08-t5-r1.json
  ```
  - 실행 전 확인할 것:
    - 캠페인 tick이나 다른 연구 프로세스가 `run/research.lock`을 잡고 있지 않은지(잡혀 있으면 exit 2).
    - `run/precheck-t5-r1.json`이 없는지(있으면 이미 끝난 최종 기록이라 거부).
    - 보정표 `cost-cal-v1:ecb38effb8f1`가 `run/cost-calibration/`에 있는지.
  - t5fix1 뒤 첫 실행은 패널 캐시를 다시 만든다(시간과 디스크).
  - 기록이 생기면 그 spec 단위 수가 이후 모든 캠페인의 이전 N에 더해진다. 같은 목록을 다시 돌릴 수 없다(중단된 실행만 이어진다).
  - 목록은 바이트가 정체성이다. 파일을 고치면 등록 목록이 아니다.
- **시험 실행**(합성 시장, 미등록 목록):
  ```
  cd C:/dev/auto/code
  uv run python tools/precheck_ingredients.py --list docs/examples/t5-precheck-list.example.json --trial --synthetic --out C:/dev/qr-data/run/trial-precheck
  ```
  - 합성 시장(6종목, 40일, 확인 14일 × 2), 임시 저장소, 사전값 비용. `qr-data`의 데이터베이스와 장부를 건드리지 않는다. 기록의 `trials.precheck`는 0이라 어느 prior N에도 들어가지 않는다.
  - `--out`은 필수다. 기록은 `trial-precheck-<id>.json` / `.md`로 쓰여 캠페인 도구가 세는 `precheck-*.json`과 겹치지 않는다.
- **등록 실행(재료 목록 보강 뒤).** 순서: (1) 목록 JSON을 쓴다(재료 8개 이하, 축 2개 이하, 결합기 3개 이하, 예측 칸 전부). (2) ADR-073 보강으로 목록의 sha256과 예측을 등록하고 `REGISTERED_LISTS`에 넣는다(코드 변경, 게이트·CI). (3) `uv run python tools/precheck_ingredients.py --list <목록>`.
  - 읽는 것: `run/cost-calibration/`의 보정표(목록의 `cost_calibration`), `run/campaign-*.json`과 `run/precheck-*.json`(이전 N), `run/data-queue-state.json`(끝나지 않은 tier의 데이터는 거부).
  - 쓰는 것: `run/precheck-<id>.json`(기록), `run/precheck-<id>.md`(보고), 연구 장부의 trial, 영역 숫자가 목록에 있으면 `run/absence-ledger.json`.
  - 잠금 `run/research.lock`을 캠페인과 같이 쓴다. 캠페인 tick과 겹치면 exit 2다.
  - 종료 코드: 0 끝, 3 거부(미등록 목록, 예측 누락, 보정표 없음, 끝나지 않은 tier, 연구 창 밖 읽기, trial 상한), 2 잠금, 1 읽지 못하는 상태 파일.
  - **실데이터 경로는 아직 한 번도 돌지 않았다.** 첫 실행 전에 작은 목록(재료 1개, 이웃 없음)으로 등록 절차까지 포함해 한 번 확인한다.
- 기록(`run/precheck-<id>.json`)은 끝에 한 번 쓰인다. 기록이 있는 사전 점검은 끝난 것이라 다시 돌리면 거부한다(exit 3). 기록 없이 중단된 실행만 같은 명령으로 잇고, 같은 실험(spec·데이터 버전·창·비용)의 끝난 trial은 다시 평가하지 않는다.
- 사전 점검이 끝나면 그 trial 수가 다음 캠페인 tick의 `prior_s3` 출력에 `precheck`로 보인다. `run/precheck-*.json`이 깨져 있으면 캠페인 도구가 시작 전에 exit 1로 멈춘다.
- 검증기 제출은 이 도구가 하지 않는다. 보고 5절의 S3 trial id가 제출 대상이다(명령은 목록 등록 때 정한다, ADR-075의 α 재검토가 먼저다).
- **등록된 재실행 `--rerun-as <id>` (2026-12-11, ADR-080 보강 2, task `c3fix1`).**
  - 끝난 사전 점검을 같은 목록과 같은 예측으로 새 id 아래 다시 돌린다. 등록된 것은 `t5-r1b` 하나다(`REGISTERED_RERUNS`, 원 id `t5-r1`, 목록 sha256 `22fc6b17…`).
  - 확인 순서(PowerShell, main 작업 트리):
    ```powershell
    (Get-FileHash C:\dev\auto\code\docs\precheck-lists\2026-12-08-t5-r1.json -Algorithm SHA256).Hash.ToLower()   # 22fc6b17d5509d82e131bfc75372b6759c3566ec4e2e8ed86106d9137c7dfb2b
    Select-String -Path C:\dev\auto\code\tools\precheck_ingredients.py -Pattern '"t5-r1b"' -Context 0,3              # 같은 sha, 원 id "t5-r1"
    Test-Path C:\dev\qr-data\run\precheck-t5-r1.json; Test-Path C:\dev\qr-data\run\precheck-t5-r1b.json            # True, False
    Test-Path C:\dev\qr-data\run\research.lock                                                                      # 다른 연구 실행이 없는지(잠금은 도구가 잡는다)
    ```
  - 여유 메모리 5,000 MB 이상에서 실행한다. 패널 shard는 코드 변경으로 모두 다시 만들어지므로 첫 실행이 길다:
    ```powershell
    cd C:\dev\auto\code
    uv run python tools/precheck_ingredients.py --list docs/precheck-lists/2026-12-08-t5-r1.json --rerun-as t5-r1b
    ```
  - 결과: `run/precheck-t5-r1b.json`(필드 `rerun_of: "t5-r1"`, `rerun_reason`)과 `run/precheck-t5-r1b.md`. 원 t5-r1의 13은 prior에 남는다. 판정 N은 조합이 없으면 479 + 13 = 492이고, 조합이 생기면 그 수(1~3)만큼 더 늘어난다.
  - 거부(exit 3): 미등록 재실행 id, 목록·원 id 불일치, 원 기록 없음, 새 id 기록이 이미 있음(final).
  - 재실행 기록이 원 기록을 대체한다(c3fix2). 보정 곡선(`tools/brain_weekly_report.py --calibration-*`)과 사전 점검의 영역 근거는 t5-r1을 빼고 t5-r1b만 센다. 보고에는 `t5-r1: superseded_by t5-r1b`가 나온다. 원 기록 파일은 그대로 두고, 그 trial은 prior N에 남는다.

## 26. F1b 확인 측정 (2026-12-09, ADR-079 결정 5, task `f1bimpl`)
- 등록 문서: `docs/measurements/2026-12-09-f1b-confirm-registration.md`. 도구: `tools/measure_f1b_confirm.py`. 설계와 판정: `validator/f1b_confirm.py`.
- **고정 작업 트리에서만 돈다**: `C:/dev/auto/code-f1bconfirm`(등록 커밋, `git worktree add` 뒤 그 폴더에서 `uv sync --frozen`). main이 바뀌어도 측정은 이 폴더 코드로 돈다. 작업 트리에 파일을 만들거나 고치면 시작 확인에서 exit 3이다.
- 순서(사용자 PowerShell, 한 번에 하나):
  ```
  cd C:/dev/auto/code-f1bconfirm
  uv run --project C:/dev/auto/code-f1bconfirm python tools/measure_f1b_confirm.py --check-only
  uv run --project C:/dev/auto/code-f1bconfirm python tools/measure_f1b_confirm.py signal --alpha slow_reversion
  uv run --project C:/dev/auto/code-f1bconfirm python tools/measure_f1b_confirm.py signal --alpha cross
  uv run --project C:/dev/auto/code-f1bconfirm python tools/measure_f1b_confirm.py null --kind neutral
  uv run --project C:/dev/auto/code-f1bconfirm python tools/measure_f1b_confirm.py null --kind bootstrap
  uv run --project C:/dev/auto/code-f1bconfirm python tools/measure_f1b_confirm.py --report
  ```
- 종료 코드: 0 끝(또는 `--limit` / `--max-hours`에 닿음), 3 거부(시작 확인 실패, 여유 메모리 3,000 MB 미만, 판정할 수 없는 행), 2 인자 오류. 3이면 원인을 고친 뒤 같은 명령을 다시 부른다. 끝난 키는 건너뛴다.
- 쓰는 것: `qr-data/run/f1b-confirm/{signal,null-neutral,null-bootstrap}.jsonl`, 자 시장 캐시 `ruler_<alpha>.npz`, 임시 데이터베이스 `tmp/`(끝나면 지움), 판정 `report.md`. 읽는 것: `run/funnel-power-m4v21.setup.json`, `meta/catalog.db`(기본 구간 2022-04 ~ 2022-09), `run/cost-calibration/`. 연구 장부·validator.db·holdout 데이터는 쓰지도 읽지도 않는다.
- 시험(`--trial`): 씨앗 9(또는 56..92 밖. 71~76은 ADR-083, 77~80은 ADR-084, 81~90은 ADR-085 예약, 91은 비용 과소 결함, 92는 펀딩 누락 결함), `qr-data/run/f1b-confirm-trial/`, 판정하지 않는다. `--small`은 테스트용 짧은 시장이다.
- 예상 시간(2-1 실측 상한): 신호 약 10.4시간, neutral 약 27시간, bootstrap 약 29시간. `--max-hours`로 나눠 돌려도 된다.

## 27. 캠페인 c3 (2026-12-12, ADR-081, task `c3reg`; 등록 문서 `docs/measurements/2026-12-12-c3-registration.md`)

### 27.1 시작 전(순서대로)
1. 유니버스 v2 행을 catalog에 넣는다(사용자 승인 뒤).
   - 명령: `uv run python tools/universe_v2.py load-catalog --write`(작업 트리에서).
   - 먼저 dry run(`load-catalog`)으로 월별 v1/v2 구성 수를 본다.
   - `--write`는 백업(`backups/catalog-before-universe-v2-<UTC>.db`)을 만든 뒤 INSERT만 한다.
2. research.db를 백업한다: `uv run python tools/backup_research_db.py`. 이 백업은 영구 보존한다(등록 문서 7절에 경로와 sha256을 적는다).
   - 그 직후 research 마이그레이션 0005(`validation_request.kind`, ADR-081 보강 1)를 적용한다.
     1. mode=ro로 `select count(*) from validation_request`가 0인지 확인한다.
     2. 작업 트리에서 `ResearchStore.open`을 한 번 연다.
     3. `pragma user_version`이 5인지 확인한다.
   - main의 옛 코드는 더 높은 user_version을 건너뛰므로 병합 전에 적용해도 된다(2026-12-12 확인: 옛 main 599229e 코드에 0005만 얹어 validator·research·search 테스트 898 통과, 실패 5건은 사본에 `.git`이 없어서 생긴 것; 옛 run_validator 1회 exit 0). 되돌리기는 27.5.
3. main을 병합한다(P14 = B 포함, c3 첫 틱 전). 검증기는 main 트리에서 돈다. 다음 경우에는 exit 3으로 멈춘다.
   - v2 행이 없거나 낡았을 때
   - 고정 목록 파일이 없거나 sha가 다를 때
   - outbox에 kind 열이 없을 때
   - 셀 요청의 fold가 셀을 가리키지 않을 때
4. D0를 재배포한다(`docs/d0.md:262-278`, 관리자, 사용자 실행).
5. 고정 작업 트리를 만든다: `git worktree add --detach C:/dev/auto/code-c3 <병합 sha>`, 그다음 `uv sync`.
6. 첫 틱을 손으로 돌린다(27.2).
7. 예약을 등록한다(27.3). P14는 B로 정해졌다(2026-12-12).

### 27.2 첫 틱 점검(l단계)
- 실행: `C:\dev\auto\code-c3`에서 등록 문서 2절의 인자에 `--max-batches 1`을 붙여 포그라운드로 돌린다.
- 점검 목록. 하나라도 어긋나면 예약하지 않고 보고한다.
  - `run/campaign-c3.json`의 `settings.config`에 `space_version 5`, `selection_sr residual`, `universe v2`, `n_cap 957`, `family_budget 1.5`가 있고, `cost`에 표 id와 `s1_calibrated`가 있다.
  - trial 지표: `funding_rule` 2, 보정 비용 id, sizing `equal_capped` 또는 `portfolio_vol_target`, 실험 키 `universe: v2`.
  - 남은 예산(약 463) = 957 − 다음 배치 pooled N(약 494)이다.
  - 패널에 제외 종목이 없다(고정 목록의 onboardDate 이후 구간).
  - 부재 장부: 기록이 생겼거나 기록할 영역이 아직 없다.
  - **배치당 실제 시간**(로그 `campaign-c3.log`의 배치 경과와 trial `started_ns`·`finished_ns`). 그 속도로 다시 계산한다.
    - c3 완료 예상일 = 시작 + 남은 배치(약 326) × 배치당 시간 × (c2의 벽시계/실행 비 1.15)
    - G4 도달 예상일 = 시작 + 약 230배치분
  - 배치당 시간이 c2(약 24.5분, 교차 확인 포함)의 2배 이상이면 보고한다.

### 27.3 예약
- 캠페인
  - 명령: `register_campaign_task.ps1 -Project C:\dev\auto\code-c3 -RunId c3 -SpaceVersion 5 -SelectionSr residual -Universe v2 -NCap 957 -FamilyBudget 1.5 -CostCalibration cost-cal-v1:ecb38effb8f1 -S1Calibrated -HarnessRecovery 2/60`
  - 등록 전에 `-WhatIf`로 첫 틱과 인자가 같은지 확인한다.
  - 반복 60분, 30일. c3 예상 소요(c2 속도로 약 6.4일)보다 여유가 크다.
  - 주간 복기에서 배치 진행이 c2 속도의 1/4보다 느리면 만료 전에 같은 명령으로 다시 등록한다. 같은 run id라 이어 돈다.
- 주간 복기(첫 동작이 research.db 백업, 둘째가 복기)
  - 명령: `register_weekly_review_task.ps1 -Out <저장소 밖 폴더> -DirectionShareMin 0.3`
  - 백업은 지우지 않는다. 여유 공간이 50 GB 미만이면 복기 보고에 경고가 뜬다.

### 27.4 운영 중
- **c3는 끝났다(2026-12-17, 등록 밖 정지; ADR-082 보강 4, `docs/measurements/2026-12-17-c3readout.md`).** `qr-campaign`은 Disabled로 두고 `qr-data\run\STOP-campaign`은 지우지 않는다. c3는 재개하지 않는다. 아래 절은 기록으로 남긴다.
- **c3 코드는 고정 트리 그대로 둔다.** 바꿔야 하면 c3 정지(`qr-data\run\STOP-campaign` 또는 작업 비활성화) → ADR → 새 sha로 트리 교체 → 재등록 순서로 한다.
- 검증기는 main 트리에서 돈다. c3 기간에 main을 병합하면 ADR에 적는다.
- T5 2회차 사전 점검은 c3 틱 사이에만 돈다(research.lock). 그 trial은 c3의 pooled N을 줄인다. [표시 2026-12-14: ADR-084 보강 1로 T5 2회차는 v6 뒤로 미뤘다. c3 기간에는 돌리지 않는다]
- 정지와 보고
  - n_cap에 닿으면 멈춘다.
  - 정보원 3개가 연속으로 닫히면 사람이 다시 본다.
  - R0 후보 0인 채로 예산 50%를 쓰면 중간 보고를 한다.
  - 첫 R0 후보가 나오면 ADR-075 α 재검토를 한다(대기 상한 14일).
- P14 = B(등록 문서 6절): 상위 30 셀의 후보는 holdout 상위 30으로 판정한다. 검증기 exit 3이 나오면 validator.log의 `refused` 줄로 원인을 본다.
  - `request N: cell request fold ... names no cell`: 그 요청 하나 때문에 큐 전체가 멈춘 상태다(사용자 조건: 조용히 전체 패널로 돌지 않음). 대표 원인은 사전 등록 그리드 밖의 캠페인(`--grid cli --top-m 50` 등)이 낸 후보다. 그 요청은 spec 중복 거부 때문에 다시 낼 수 없다. 처리는 사용자가 정한다(outbox 행 정리 또는 규칙 보강, ADR 기록). c3 기간에는 c3 말고 캠페인을 돌리지 않는다.
- 캠페인 c3도 v2 행이 없거나 낡았거나 고정 목록이 어긋나면 시작 전에 exit 3으로 거부한다(`run_campaign.py` `v2_catalog_problem`). 셀이 `error`로 은퇴하는 일을 막는다. catalog를 백업에서 복원했다면 `tools/universe_v2.py load-catalog`부터 다시 한다.
- **질의 관문(P1a, 2026-12-17; ADR-084 코드 묶음 A).** 대기 요청은 사용자의 승인 파일이 있어야 판정된다.
  - 파일: `C:\dev\qr-data\run\validator-approval.json`. **사용자가 쓴다.** 도구는 만들지도 지우지도 않는다. UTF-8로 저장한다. PowerShell 5.1의 `>`는 UTF-16으로 써서 거부된다.
  - 틀 보기: `uv run python tools/run_validator.py --approval-template`. 대기 요청의 `request_id`·`spec_hash`와 현재 rule hash를 찍기만 한다(쓰기 없음, 판정 없음).
  - 내용 예시:
    ```json
    {"rule_hash": "<64자리 hex>",
     "requests": [{"request_id": 1, "spec_hash": "<...>"}],
     "retry_registered": [],
     "decision": "<근거 ADR·문서>",
     "approved_by": "<이름>",
     "approved_at": "2027-01-20T10:00:00+09:00"}
    ```
  - 통과 조건(모두):
    - `requests`가 대기 요청과 **정확히 같다**(같은 id, 같은 spec_hash, 제출 순).
    - `rule_hash`가 현재 규칙과 같다.
    - `approved_at`에 시간대가 있다. 미래가 아니고, 지명한 요청의 가장 늦은 제출 시각보다 이르지 않다.
    - `decision`·`approved_by`가 비어 있지 않다.
  - 어긋나면 exit 3이고 validator.db의 내용은 바뀌지 않는다. 대기 요청이 0건이면 승인 없이 exit 0이고 validator.db를 열지 않는다.
  - 판정 직전에 outbox를 다시 읽는다. 관문 뒤에 들어온 요청이 있으면 아무것도 등록하지 않고 exit 3이다.
  - 승인은 요청에 묶인다. 일부만 판정된 뒤 남은 요청은 **새 승인**이 필요하다. 등록된 뒤 실패해 `registered`로 남은 요청을 다시 돌리려면 그 id를 `retry_registered`에 적는다.
  - 통과한 실행은 validator.log의 `validator.approval` 줄과 마지막 요약 줄에 승인 파일의 sha256을 남긴다. `validator.approval` 줄은 "승인이 관문을 통과했다"는 기록일 뿐이다. 판정이 실제로 일어났다는 증거는 요약 줄의 `processed`와 validator.db다.
  - 판정 직전에 spec 본문의 해시도 승인값과 대조한다. 승인 뒤 research.db의 실험 행이 바뀌었으면 그 요청은 거부된다(exit 3, `approval` 문구).
  - `--check-calibration`은 승인이 필요 없다.
  - 승인 파일을 쓰기 전에 ADR-082 결정 2의 일곱 조건(α 결정 기록, StepM 보고, 묶음 B, outbox 확인 등)을 끝낸다. 관문은 그 절차를 대신하지 않는다.
- **검증기 마지막 종료 코드 확인**(매시 :59에 돈다)
  - 명령(PowerShell 한 줄): `Get-ScheduledTaskInfo -TaskName qr-validator | Select-Object LastRunTime, LastTaskResult; Get-Content C:\dev\qr-data\logs\validator.log -Tail 3`
  - 대시보드: 홈 → "부품 신호등"의 "스케줄 작업". 0이 아니면 빨강이고 "qr-validator: 마지막 결과 3"처럼 표시된다(빨강 작업이 여럿이면 이름순으로 첫 작업만 나온다). 작업 화면의 "예약 작업" 카드는 상태와 다음 실행만 보이고 결과 코드는 안 보인다.
  - `LastTaskResult`
    - 0: 끝까지 돌았다(처리할 요청이 없을 때도 0). 단, 로그에 `"retry": true` 줄이 있으면 그 요청은 실패해 `registered`로 남았다(traceback은 validator.log). 자동으로 다시 돌지 않는다. `retry_registered`에 그 id를 적은 새 승인이 필요하다(아래 질의 관문).
    - 267009: 지금 실행 중이다. 작업은 IgnoreNew라 앞 예약 실행이 끝나지 않았으면 새 틱은 시작하지 않는다.
    - 1: 처리되지 않은 예외다(validator.log의 traceback).
    - 2: `another validator holds run/validator.lock`. 예약 실행끼리는 겹치지 않으므로 손으로 띄운 검증기가 돌고 있다는 뜻이다. 그 프로세스를 확인한다.
    - 3: 거부다.
  - exit 3이면 validator.log 마지막 `{"refused": ...}` 줄의 문구로 원인을 고른다.
    - `pending request(s) and no approval` / `run/validator-approval.json ...` / `the pending requests changed after the query gate`: 질의 관문이다(아래). 승인 파일을 쓰거나 고친다. 사용자만 한다.
    - `validator.db exists and cannot be read for the query gate`: validator.db가 비었거나 손상됐다. 파일을 확인한다. 지우지 않는다.
    - `research.db has no validation_request.kind`: 마이그레이션 0005가 빠졌다(27.1 2단계, 또는 27.5로 복원한 뒤). 0005를 다시 적용한다.
    - 유니버스 문구(`... v3 load ...`, `catalog has no / holds ...pit_top100.v3 rows`, `... not the pinned ones`, `request N was searched on ...`, `the v3 rows changed during the run`): §52의 2번. (`univ3b` 전, c3 때의 문구는 `catalog has no binance.um.pit_top100.v2 rows` / `holds stale ...` / `exclusion list ... refused`였고 `tools/universe_v2.py load-catalog`(dry run)로 봤다.)
    - `request N: cell request fold ... names no cell` 또는 `no request kind`: 위의 큐 정지다. 처리는 사용자가 정한다.
    - 보정 비용 표 문구: `--check-calibration`으로 표를 확인한다(ADR-077 보강 2).
    - `epoch 2 budget is pre-registered under rule …`: 예산과 판정 규칙의 결합 문제다(`tools/rebind_validator_rule.py`, §24).
  - 거부 중에는 holdout을 읽지 않고 예산도 쓰지 않는다. 후보는 outbox에 그대로 남아 다음 실행에서 처리된다.
- **α 재검토 동안 검증기 보류**(ADR-082 결정 2, ADR-075 결정 5; 2026-12-12 사용자 결정: 첫 질의 전 `qr-validator` Disable)
  - 이유: 캠페인은 후보를 틱마다 outbox에 자동으로 넣고(`run_campaign.py` `submit_campaign_candidates`), 검증기에는 재검토 대기 관문이 없다. 검증기를 끄는 것이 질의를 미루는 유일한 장치다.
  - 상태 확인(읽기 전용)
    - `Get-ScheduledTask qr-validator | Select-Object State` → `Disabled`여야 한다.
    - outbox는 research.db의 `validation_request`(마이그레이션 0003, `kind` 열은 0005)다. 판정·거부 여부는 validator.db의 `submission.status`(`judged` / `refused`)에 있고, 검증기는 그 둘에 없는 요청을 대기로 본다(`validator/process.py` `pending_requests`). validator.db는 열지 않는다. 질의가 0건인 동안은 outbox의 모든 행이 대기 요청이다.
    - 대기 수와 종류만 센다. `in_sample_sr` 열은 SR이라 읽지 않는다(정보 차단):
      `uv run python -c "import sqlite3; c=sqlite3.connect('file:C:/dev/qr-data/meta/research.db?mode=ro', uri=True); print(c.execute('select count(*), group_concat(kind) from validation_request').fetchone())"`
  - 보류 중에도 c3는 계속 돈다. 후보는 outbox에 쌓이기만 하고 판정되지 않는다(k 사용 없음). 대시보드 스케줄 작업 신호등에 qr-validator가 꺼짐으로 보이는 것은 정상이다.
  - 첫 R0 후보가 outbox에 들어오면(D0) ADR-082 결정 2의 14일 일정을 시작한다. 손으로 검증기를 돌리지 않는다(`tools/run_validator.py`를 직접 실행해도 대기 요청 전부가 판정된다).
  - **정보 차단 기간**(첫 R0 후보부터 α 결정 기록까지)
    - 상태 확인과 보고에서는 후보 수, 진행률, 에러만 말한다. 후보의 셀과 SR(S2·S3·결합·best_sr_net)은 말하지 않는다.
    - 사용자는 `campaign-c3.md`와 c3 로그의 candidate 줄을 열지 않는다.
  - 재개 조건 7개는 ADR-082 결정 2에 있다. 모두 확인한 뒤 사용자가 `Enable-ScheduledTask -TaskName qr-validator`로 재개한다. 재개 직후 첫 실행(:59)의 `validator.log` 마지막 줄과 `LastTaskResult` 0을 확인한다. exit 3이면 위 코드표대로 처리한다.
  - 다음 재검토 시점이나 새 규칙 등록 전에는 같은 방법으로 다시 Disable한다.
  - 금지
    - 보류 중에 outbox 행을 지우거나 고치는 것. spec 중복 거부 때문에 다시 낼 수 없다.
    - α 재검토 자료(묶음 A)에 후보 trial의 수치를 넣는 것.
- **c3 매일 확인**(ADR-082 결정 1; ADR-072 4(b)·(c)는 코드에서 호출되지 않아 사람이 본다. c3 배치는 약 5분 간격)
  - **함께 확인하고 지킬 것**(ADR-082·083·084 보강, task `fix1213`)
    - `(Get-ScheduledTask qr-validator).State`가 `Disabled`인지 매일 확인한다. 아니면 즉시 사용자에게 보고한다.
    - `run_validator.py`를 손으로 실행하지 않는다. [표시 2026-12-17: 질의 관문이 코드에 들어갔다(P1a). 승인 파일 없이는 대기 요청이 판정되지 않는다. 그래도 손 실행은 ADR-082 결정 2의 일곱 조건 뒤에만 한다]
    - c3 중에는 `qr-campaign`을 재등록하지 않는다. harness_recovery는 identity 밖이라 다른 값으로도 재개된다. [표시 2026-12-17: P1a부터 harness_recovery는 identity 안이다. 값 없이 저장된 run(c3)에 `--harness-recovery`를 붙이면 재개가 거부된다(exit 1). c3는 닫혔다]
    - c3 로그 파일의 candidate 줄을 열지 않는다(ADR-082 결정 2).
  - 명령(읽기 전용. research.db는 mode=ro로 열고 research.lock을 잡지 않으며 아무것도 쓰지 않는다. 후보의 셀·SR은 출력하지 않는다)
    ```
    C:\dev\auto\code-c3\.venv\Scripts\python.exe -I C:\dev\auto\working\c3watch\c3watch.py; Get-ScheduledTaskInfo qr-campaign | Select-Object LastRunTime, LastTaskResult
    ```
    - 스크립트는 저장소 밖에 있다(사용자 결정 2026-12-12, task `sourcedef`). c3 고정 트리의 패키지 함수(`pooled_n`, `area_budget`, `area_state`, `preregistered_groups_v3`)를 import해서 c3 틱과 같은 계산을 한다.
    - **pooled N**은 c3와 같은 정의다. 기존 캠페인과 T5 사전 점검을 합친 prior에 c3 history의 판정 S3를 더하고 2를 더한다. 매 배치 뒤에 갱신되는 `campaign-c3.json`에서 계산하므로 로그 `pooled_n` 줄처럼 틱 단위로 늦지 않다.
    - research.db(ro)에서는 c3 S3 완료 trial 수와 `running` 수를 따로 보여 준다. 이 값은 정의가 달라 pooled N과 같지 않다. 검산용이다.
    - 출력 항목: 사용률과 50%(N 726) 도달 여부, 원인 분포, error 배치, R0 후보 수, 계열별 상태와 배치 수 대 B_f, 정보원별 상태와 닫힌 시각, 연속 집계, 부재 장부의 c3 항목.
    - **R0 후보가 1개라도 있으면** 수·진행·원인·에러만 출력한다. 계열표와 정보원표는 후보의 계열을 가리킬 수 있어 출력하지 않는다(ADR-082 결정 2 차단 규칙).
    - `LastTaskResult` 267009(실행 중)와 0x800710E0 = 2147946720(IgnoreNew로 건너뜀)은 정상이다.
  - **50% 중간 보고:** 사용률 = (pooled N − 494) / (957 − 494)이고, 0.5 = **pooled N 726**이다. 이 값 이상인데 R0 후보가 0이면 아래 양식으로 보고한다. 정지가 아니다.
  - **4(b) 정보원 3개 연속 닫힘**(ADR-082 보강 1)
    - 정보원은 4묶음이다.
      - ① 가격·거래량: trend, mean_reversion, momentum, volatility, xs_reversal, low_vol, liquidity, breakout
      - ② 무기한–현물 괴리: funding_basis, funding_carry, premium_basis, spot_basis
      - ③ 포지셔닝: oi_positioning
      - ④ 주문 흐름: taker_flow
    - 정보원이 닫히려면 그 정보원의 계열이 모두 닫힘이어야 한다. 닫힘은 `exhausted`, `undetermined`, `absent_with_power`, 또는 "끝남(예산 미소진)"이다. 끝남은 사전 등록 그룹이 다 열렸고, 그 계열의 셀이 전부 은퇴했고, 예산은 남은 경우다.
    - 닫힌 시각 = 그 정보원 계열 셀들의 마지막 trial 완료 시각(research.db).
    - 닫힌 시각 순으로 3개 연속이면 사람이 재검토한다. c3 어디서든 R0 후보가 나오면 연속 집계는 0으로 되돌린다.
    - B_f는 N이 커지는 속도로 다시 계산된다. 그래서 닫힌 계열이 다시 열릴 수 있고(`open`), 그러면 그 정보원도 다시 열린다.
    - **시험 불완전 반영**(ADR-082 보강 2)
      - ②는 시험 가능한 3계열(funding_basis, funding_carry, premium_basis)로만 판정한다. spot_basis는 시험 불완전이다.
      - ④ 주문 흐름(taker_flow)은 닫힘 판정과 연속 집계에서 뺀다. 그래서 "연속 3개"는 ①②③이 모두 닫힌 것과 같다.
      - ③ oi_positioning은 시험 가능이다. 다만 w2 셀만 시험된다(w1 선택 분할에 metrics가 없다).
      - c3watch는 w1 metrics 4h 패널 캐시가 다 생기면 taker_flow의 정확 커버리지를 읽기 전용으로 계산해 출력한다. 0.8 이상이 나오면 taker_flow를 시험 가능으로 바꾼다. 데이터 사실이므로 결과 전 규칙이다. ADR-082 보강 2를 갱신한다.
  - **c3 결과 보고(c3readout)에 적는 항목**(ADR-082 보강 2)
    - "c3가 실제로 시험한 계열"과 "시험 불완전 계열"을 나눠 적는다.
    - 시험 불완전 계열은 exhausted나 "없음"으로 세지 않는다. 계열마다 사유를 적는다. 사유 예: w2 data_missing, no_cross 확정, w2 셀만.
    - 시험 불완전 계열이 쓴 배치와 N을 따로 적는다. spot_basis w1과 taker_flow w2를 합쳐 최대 약 60배치다.
    - 장부에 시험 불완전 계열의 `exhausted`가 기록되면 그 항목에 "후보 불가 구조"를 주석으로 단다. 장부 자체는 고치지 않는다.
    - c3 후보 0이면 데이터 확장과 병행해 ADR-083 실험을 E3 → E2 → E1 순으로 실행한다(연구 N 소모 없음).
    - c3 뒤 일정과 v6 시작 조건은 ADR-084를 따른다(결정 7 일정표, c3 종료가 늦어지면 같은 간격으로 밀림).
  - **이상 신호:** 틱 실패(`LastTaskResult` 1 등), 로그의 `refused` 또는 Traceback, `error` 원인 배치, 재시작 뒤 틱이 멈춘 경우(로그온 필요).
  - 중간 보고 양식(한 쪽)
    ```
    c3 중간 보고 (예산 50%, 날짜 YYYY-MM-DD)
    1. 진행: 배치 n, pooled N (시작 494 → 지금 x, 상한 957), 사용률 y %, 경과 일수, 배치당 평균 분
    2. 원인 분포: below_bar a / unstable b / no_signal c / infeasible d / error e / candidate 0
    3. 계열별: 배치 수 / B_f, 상태(진행·exhausted·undetermined), 최고 best_sr_net(셀); 시험 불완전 계열(spot_basis, taker_flow)은 따로
    4. 검정력: 지금 N의 R0 문턱(연 SR), 배치당 통과 확률(연 SR 2.0 / 3.0), exhausted 계열의 [하한, 상한]
    5. 결손·오류: error 배치, data_missing, unready_tiers, 틱 실패, 재시작
    6. 남은 예상: 남은 배치 수, 예상 종료일 (n_cap 또는 예산)
    7. 결정 요청: 계속(기본) / 정지 / 설정 변경(= 새 run id와 새 등록)
    ```
    - 3번의 best_sr_net은 후보가 0일 때만 쓴다. 후보가 생긴 뒤에는 정보 차단 기간 규칙이 우선이다.

### 27.5 되돌리기: 마이그레이션 0005(k2 백업 복원)
- **c3 첫 틱 전까지만 복원으로 되돌린다.** 첫 틱 뒤에 복원하면 c3 trial이 사라져 pooled N 장부가 어긋난다. 그 뒤에는 열을 그대로 둔다. kind는 null을 허용하는 열이라 옛 코드에 해가 없다(27.1 2단계의 확인). 되돌릴 것은 코드뿐이다.
- 복원하면 user_version이 4로 돌아간다. 병합된 main 코드의 검증기는 그때부터 매시간 exit 3("no validation_request.kind")을 낸다. 새 코드의 `ResearchStore.open`(캠페인, 사전 점검)은 0005를 다시 적용한다. 그래서 복원은 병합 전이거나, main을 되돌릴 때만 의미가 있다.
- 절차(사용자 확인 뒤):
  1. research.db를 여는 주체를 멈춘다. `qr-campaign*`, `qr-weekly-review`, `qr-validator` 작업을 비활성화한다(`Disable-ScheduledTask`). `qr-validator`는 읽기만 하지만 복원 동안은 끈다. 손으로 도는 도구가 없는지 확인하고, 대시보드를 종료한다.
  2. `C:\dev\qr-data\meta\research.db-wal`이 없거나 0바이트인지 확인한다. 0보다 크면 멈춘다(체크포인트 안 된 쓰기가 있다). mode=ro 연결은 닫힌 뒤에도 0바이트 `-wal`과 `-shm`을 남기므로, 0바이트는 정상이다.
  3. 지금 파일을 먼저 보존한다: `uv run python tools/backup_research_db.py --out C:/dev/qr-data/backups/research-before-restore-<UTC>.db`.
  4. mode=ro로 지금 파일의 `select count(*) from validation_request`가 0인지 확인한다. 0이 아니면 복원하지 않는다. validator.db에 기록된 request_id가 복원 뒤 다시 쓰이면, 새 요청이 이미 끝난 것으로 보여 조용히 건너뛰어진다.
  5. k2 백업(등록 문서 7절의 경로와 sha256)의 sha256을 `Get-FileHash`로 대조한다.
  6. 백업을 `meta\research.db.restore`로 복사하고 mode=ro로 `pragma integrity_check`(ok)와 `pragma user_version`(4)을 확인한다.
  7. 2단계의 `-wal` 확인을 다시 한다(3·4단계의 읽기도 0바이트 `-wal`/`-shm`을 남긴다). 그다음 `Move-Item -Force meta\research.db.restore meta\research.db`. Move-Item이 실패하면 멈춘다(다른 프로세스가 파일을 쥐고 있을 수 있다). 0바이트 `-wal`/`-shm`은 그대로 둔다. 백업 파일은 지우지 않는다.
  8. 작업들을 다시 켠다. 무엇을 왜 되돌렸는지 ADR-081에 적는다.

## 28. E1: F1b + R0 측정 (2026-12-18, ADR-083 결정 5·보강 1~3, task `powerplan` P2)

- **측정 끝남(2026-12-21).** 판정은 "아니오"(잠정, `docs/measurements/2026-12-21-e1-verdict.md`, ADR-083 보강 4)다. 2026-12-22 E3가 끝나 "잠정"이 풀렸다(보강 8). 아래 Windows 절차와 예상 시간은 기록이고, 실제 실행은 "리눅스 실행" 항목을 따랐다.
- 등록 문서: `docs/measurements/2026-12-18-e1-registration.md`. 도구는 F1b 확인 측정과 같은 `tools/measure_f1b_confirm.py`이고, **모든 호출에 `--experiment e1`을 붙인다**(빼면 F1b다).
- **고정 작업 트리에서만 돈다**: `C:/dev/auto/code-e1`(등록 커밋, `git worktree add --detach` 뒤 그 폴더에서 `uv sync --frozen`). 작업 트리에 파일을 만들거나 고치면 시작 확인에서 exit 3이다.
- 시작 확인(`--check-only`)이 보는 것: 작업 트리가 깨끗함, HEAD가 등록 커밋, 등록 문서 sha256, 설정 파일 `qr-data/run/funnel-power-m4v21.setup.json`의 sha256.
- 순서(Git Bash에서, 한 번에 하나. 표준 출력은 파일로 보내고 읽지 않는다. PowerShell 5.1의 `>>`는 UTF-16으로 쓰므로 쓰지 않는다):
  ```
  cd C:/dev/auto/code-e1
  uv run --project C:/dev/auto/code-e1 python tools/measure_f1b_confirm.py --experiment e1 --check-only
  mkdir -p C:/dev/qr-data/run/e1-f1b-r0
  uv run --project C:/dev/auto/code-e1 python tools/measure_f1b_confirm.py signal --alpha slow_reversion --experiment e1 >> C:/dev/qr-data/run/e1-f1b-r0/stdout-signal.log 2>&1
  uv run --project C:/dev/auto/code-e1 python tools/measure_f1b_confirm.py signal --alpha cross --experiment e1 >> C:/dev/qr-data/run/e1-f1b-r0/stdout-signal.log 2>&1
  uv run --project C:/dev/auto/code-e1 python tools/measure_f1b_confirm.py null --kind neutral --experiment e1 >> C:/dev/qr-data/run/e1-f1b-r0/stdout-neutral.log 2>&1
  uv run --project C:/dev/auto/code-e1 python tools/measure_f1b_confirm.py null --kind bootstrap --experiment e1 >> C:/dev/qr-data/run/e1-f1b-r0/stdout-bootstrap.log 2>&1
  uv run --project C:/dev/auto/code-e1 python tools/measure_f1b_confirm.py --experiment e1 --report
  ```
  - 첫 호출 전에 `C:/dev/qr-data/run/e1-f1b-r0` 폴더가 있어야 로그 파일을 쓸 수 있다(없으면 만든다).
  - 끊기면 같은 명령을 다시 부른다. 끝난 키는 건너뛴다. `--max-hours`로 나눠 돌려도 된다.
- **측정 중 정보 차단.** 진행 출력은 행마다 팔별 cause를 찍고 `candidate`가 R0 후보다. `--report`가 판정을 내기 전에는 로그와 행의 후보·판정 필드를 읽지 않는다. 진행은 줄 수와 `seconds`·`peak_mb`·`free_mb`로만 본다.
- 측정 중에는 게이트, 다른 측정, 캠페인을 돌리지 않는다. 여유 메모리가 3,000 MB 미만이면 도구가 exit 3으로 멈춘다.
- 종료 코드: 0 끝(또는 `--limit` / `--max-hours`에 닿음), 3 거부(시작 확인 실패, 여유 메모리 부족, 판정할 수 없는 행), 2 인자 오류.
- 쓰는 것: `qr-data/run/e1-f1b-r0/{signal,null-neutral,null-bootstrap}.jsonl`, 자 시장 캐시 `ruler_e1_<alpha>.npz`, 임시 데이터베이스 `tmp/`, 판정 `report.md`. 연구 장부·validator.db·holdout 데이터는 쓰지도 읽지도 않는다.
- 시험(`--trial --experiment e1`): 씨앗 9, `qr-data/run/e1-f1b-r0-trial/`, 판정하지 않는다.
- 예상 시간: 약 95~100시간(2026-12-17~18 시험 속도). F1b 때의 속도가 나오면 약 41시간이다. 시험 때 CPU가 최대 주파수의 약 53 %로 돌았다(전원 구성표 "균형 조정"). 시작 전에 전원 모드와 열 상태를 본다.
- **리눅스 실행(2026-12-20부터, ADR-083 보강 5·6).**
  - `3fab4ff`는 리눅스에서 돌지 않는다(`memory_sample`). 그래서 E1은 등록 문서 8절의 재등록 커밋에 다시 등록했다(보강 6).
  - 고정 작업 트리는 `/home/csh/dev/auto/code-e1-linux`다(재등록 커밋, csh 소유, `uv sync --frozen`). 옛 `/home/csh/dev/auto/code-e1`(`3fab4ff`)은 쓰지 않는다.
  - 측정은 csh로 돌린다. 모든 호출에 `--experiment e1 --root /home/csh/dev/qr-data`를 붙인다. 표준 출력은 `run/e1-f1b-r0/stdout-*.log`로 보내고, `--report` 전에는 읽지 않는다. root 세션에서 부를 때의 예:
  ```
  E="runuser -u csh -- env HOME=/home/csh PATH=/home/csh/.local/bin:/usr/bin:/bin bash -c"
  $E 'cd /home/csh/dev/auto/code-e1-linux && uv run python tools/measure_f1b_confirm.py --experiment e1 --root /home/csh/dev/qr-data --check-only'
  $E 'cd /home/csh/dev/auto/code-e1-linux && uv run python tools/measure_f1b_confirm.py signal --alpha slow_reversion --experiment e1 --root /home/csh/dev/qr-data --max-hours 6 >> /home/csh/dev/qr-data/run/e1-f1b-r0/stdout-signal.log 2>&1'
  ```
  - 예상 시간은 약 25시간이다(리눅스 시험, 등록 문서 8절). 실측 누적이 38시간을 넘으면 멈추고 보고한다.
  - 실측(2026-12-20~21): 벽시계 약 15.6시간(신호 약 3.2 h, neutral 약 6.2 h, bootstrap 약 6.3 h), 프로세스 최대 444 MB, 여유 메모리 최소 3,077 MB. 판정은 `docs/measurements/2026-12-21-e1-verdict.md`다.
  - 리눅스 시험 행은 `run/e1-f1b-r0-trial/`에 있다. Windows 시험 행은 `run/e1-f1b-r0-trial-win/`으로 옮겼다.
  - 보관만 하고 읽지 않는 것:
    - Windows에서 멈춘 행: `run/e1-f1b-r0-win-aborted/`
    - `3fab4ff`로 리눅스에서 실패한 출력: `run/e1-f1b-r0-linux-3fab4ff/`
- 판정 뒤: `report.md`의 판정은 E3가 끝날 때까지 잠정이다(ADR-083 보강 2). 판정 문서에는 행의 등록 sha가 등록 문서의 sha256과 같은지, 설정 파일 sha256이 측정 뒤에도 같은지를 함께 적는다.

## 29. E3·E2 측정 도구 (2026-12-18, ADR-083 구현 메모, task `powerplan` P3c) — 절차 (E3 2026-12-21, E2 2026-12-22 등록)
- **(등록 전의 기록, 지금은 둘 다 등록됐다.)** 그때는 두 도구의 `REGISTRATION_SHA256`·`SETUP_SHA256`이 비어 있고 E3의 후보_v1(`e3_decompose.CANDIDATES_V1`), E2의 ρ̄(`e2_effective_n.RHO_BAR`)가 미정이다. 시험이 아닌 호출은 모두 exit 3이다. 아래 순서는 등록 커밋과 고정 작업 트리가 생긴 뒤의 것이고, 그때 이 절을 등록 문서에 맞춰 고친다.
- **E3는 2026-12-21에 등록됐다**(ADR-083 보강 7, `docs/measurements/2026-12-21-e3-registration.md`). (E2도 2026-12-22에 등록됐다: 아래 E2 항목.)
- E3 (`tools/measure_e3.py`, 상태 `qr-data/run/e3-cost-prior`). 고정 작업 트리 `/home/csh/dev/auto/code-e3`에서 csh로 돌리고, 모든 호출에 `--root`를 붙인다:
  ```
  cd /home/csh/dev/auto/code-e3
  uv run python tools/measure_e3.py --check-only --root /home/csh/dev/qr-data
  uv run python tools/measure_e3.py signal --alpha slow_reversion --root /home/csh/dev/qr-data --max-hours 6
  uv run python tools/measure_e3.py signal --alpha cross --root /home/csh/dev/qr-data --max-hours 6
  uv run python tools/measure_e3.py null --root /home/csh/dev/qr-data --max-hours 6
  uv run python tools/measure_e3.py --report --root /home/csh/dev/qr-data
  ```
  - 표준 출력은 `run/e3-cost-prior/stdout-*.log`로 보내고 `--report` 전에 읽지 않는다. 진행은 행 수와 `seconds`·`peak_mb`·`free_mb`로만 본다.
  - 예상 약 5~10시간(리눅스 시험 2026-12-21). 15시간을 넘으면 멈추고 보고한다.
  - 실측(2026-12-21~22, 기록 `docs/measurements/2026-12-22-e3-record.md`): 약 5시간 14분. 신호 짝 평균 25.0초, 귀무 배치 평균 13.5초, 최대 메모리 437 MB. E3는 끝났다(ADR-083 보강 8).
  - 도구의 `POLARS_MAX_THREADS` 설정은 Polars 로드 뒤에 실행돼 효과가 없다. 제한하려면 실행하는 셸에서 `POLARS_MAX_THREADS=2`를 먼저 내보낸다(고칠 때까지). E3는 8스레드로 돌았다(도는 중에 잰 값). E1도 같은 결함이라 8스레드였을 것이다(잰 값은 아니다). 2스레드와 8스레드의 행이 같다는 근거는 시험 3짝(cross)뿐이다. E2부터는 쓴 스레드 수를 등록 문서에 적는다.
  - 2026-12-22(perf1): `measure_e2`·`measure_e7`·`measure_source5`·`measure_cost_defect`는 변수가 없으면 스스로 2스레드로 다시 시작한다(`limit_polars_threads`; 물려받은 변수는 그대로 따른다). `measure_e3`·`measure_f1b_confirm`은 고치지 않았으니 다시 돌릴 때는 변수를 내보낸다. 전후 실측은 `docs/measurements/2026-12-22-perf1-before-after.md`.
- **E2는 2026-12-22에 등록됐다**(ADR-083 보강 9, `docs/measurements/2026-12-22-e2-registration.md`, ρ̄ 0.09191609165990049). 이 절 첫 줄의 "등록되지 않았다"는 이제 어느 도구에도 해당하지 않는다.
- **E2 실측과 판정(2026-12-22)**: 15:21~18:10 KST, 벽시계 169분(신호 258배치 26분, 귀무 888배치 각 71분; 배치당 신호 약 6.0초, 귀무 약 4.6초), 여유 메모리 최저 4,041 MB, 프로세스 최대 349 MB, exit 3 없음. 실행은 csh 사용자 유닛 `qr-e2-measure`(`systemd-run --user`, 스크립트 `/home/csh/dev/e2-measure.sh`: 네 부분을 차례로, exit 3이면 10분 뒤 재시도, 7.5시간에 정지; 두 분기는 실행된 적이 없다). 판정 **구분 불가**, raw N 유지(`docs/measurements/2026-12-22-e2-verdict.md`, ADR-083 보강 10).
- E2 (`tools/measure_e2.py`, 상태 `qr-data/run/e2-effective-n`). 고정 작업 트리 `/home/csh/dev/auto/code-e2`에서 csh로 돌리고, 모든 호출에 `--root`를 붙인다:
  ```
  cd /home/csh/dev/auto/code-e2
  uv run python tools/measure_e2.py --check-only --root /home/csh/dev/qr-data
  uv run python tools/measure_e2.py signal --alpha slow_reversion --root /home/csh/dev/qr-data --max-hours 6
  uv run python tools/measure_e2.py signal --alpha cross --root /home/csh/dev/qr-data --max-hours 6
  uv run python tools/measure_e2.py null --kind neutral --root /home/csh/dev/qr-data --max-hours 6
  uv run python tools/measure_e2.py null --kind bootstrap --root /home/csh/dev/qr-data --max-hours 6
  uv run python tools/measure_e2.py --report --root /home/csh/dev/qr-data
  ```
  - `POLARS_MAX_THREADS`를 내보내지 않는다. 도구가 2스레드로 스스로 다시 시작한다(등록 문서 6절).
  - 표준 출력은 `run/e2-effective-n/stdout-*.log`로 보내고 `--report` 전에 읽지 않는다. 진행은 행 수와 `seconds`·`peak_mb`·`free_mb`로만 본다.
  - 예상 약 3~5시간(리눅스 시험 2026-12-22: 배치당 3.7~8.6초). 7.5시간을 넘으면 멈추고 보고한다.
- 공통: 끊기면 같은 명령을 다시 부른다(끝난 키는 건너뛴다). 여유 메모리 3,000 MB 미만이면 exit 3. 측정 중에는 게이트, 다른 측정, 캠페인을 돌리지 않는다. `--report`는 등록된 키 집합이 모두 있을 때만 읽는다.
- 측정 중 정보 차단: E3 도구의 진행 출력은 E1처럼 파일로 보내고 `--report` 전에 읽지 않는다. E2 도구는 키와 시간만 찍는다.
- 시험: `--trial`(씨앗 9, 상태 폴더 `...-trial`, 판정하지 않는다). E2의 시험은 `--rho-bar R`을 준다. 등록·예약 씨앗 56..92와 101..112(srcloop2: 정보원 카드)는 거부된다.
- ρ̄ 계산(E2 등록 때, 사용자 승인 아래 한 번): `uv run python tools/compute_rho_bar.py --research-db <research.db> --state <campaign-c1.json> --state <campaign-c2.json>`. 기본 경로가 없다. `mode=ro`로 열고 잠금을 잡지 않으며 결과는 표준 출력의 JSON 하나다. c3 상태 파일은 넣지 않는다. WAL 보조 파일(`-wal` / `-shm`)이 없으면 SQLite가 빈 파일을 만든다(데이터베이스 파일은 그대로).

## 30. `run_campaign.py`의 v6 후보 옵션 (2026-12-18, ADR-085 구현 메모, task `powerplan` P4a) — 등록 전
- **아직 등록되지 않았다.** 아래 옵션은 E7의 관문과 v6 등록 전에는 실제 캠페인에 쓰지 않는다. 도구가 막지 않으므로(r1 / r2, f1b 옵션과 같은 관례) 예약 작업을 다시 등록할 때는 `-WhatIf`로 명령줄을 먼저 본다. 기본값이면 정체성에 들어가지 않고, 값을 주면 정체성의 일부라서 다른 값으로의 재개는 거부된다.
- `--cross-span confirmation|evaluation` (C1): `evaluation`이면 교차 S3가 다른 창의 평가 구간 전체에서 돈다. 보고서의 풀링 일수와 검정력 표는 셀의 창별로 나온다. 교차 배치마다 패널을 한 번 더 읽으므로, 등록 전에 가장 큰 패널에서 프로세스 메모리를 잰다(틱은 2,048 MB에서 끝난다).
- `--ridge-alphas 1,10,100` (A3): ridge 셀에서 겨루는 α. `--model-terms a,b,...`: ridge 셀의 특징 부분집합(이름은 `strategy/templates.py`의 `CONSTITUENTS` / `AUX_TERMS`).
- `--model-choice-n s3|candidates` (A3): `candidates`이면 ridge 배치가 S2에서 겨룬 점의 수(2개 이상일 때)를 누적 N에 더한다. 보고서의 N 줄 아래에 그 사실이 한 줄 나온다. `--n-cap`과 함께 쓰면 뽑힌 ridge 셀의 판정 N이 상한을 넘을 때 그 배치를 시작하지 않고 `n_cap`으로 끝난다(exit 3, 다른 셀이 남아 있어도 끝난다).
- A2(사전 고정 묶음)는 도구 옵션이 없다. 묶음은 `search/prefixed.py`의 `REGISTERED_BUNDLES`(지금은 비어 있다)에 등록 커밋으로만 들어가고, 도구 연결은 v6 등록 단계의 일이다.

## 31. E7 측정 절차의 뼈대 (등록 전) (2026-12-19, ADR-085 구현 메모: E7 도구, task `powerplan` P5c)
- **사양 고정(2026-12-22, task `e7spec`, "ADR-085 보강: E7 사양 고정"), 아직 미등록.** `e7_realistic.SPEC`(digest `11dd7e49…`)과 `HARNESS_SETUP_SHA256`(`70a0df42…`)이 채워졌다. 아래 1이 끝난 상태다. `REGISTRATION_SHA256`·`SETUP_SHA256`은 비어 있어 시험과 `setup` 말고는 모두 exit 3이다. 모든 호출에 `--root /home/csh/dev/qr-data`를 붙이고 csh로 돌린다(도구 기본 경로는 Windows의 것이다). setup 값은 시험과 등록 모두 `--draws 256 --iters 20 --zero-draws 4000`이다. 이 줄 아래의 "None / 비어 있다"는 사양 고정 전의 서술이다. **이 사양으로는 등록용 setup도 등록도 하지 않는다**: 시험 setup에서 함께 심은 `xs_momentum`의 오라클이 음수였다(`docs/measurements/2026-12-22-e7-timing-trial.md` 3). 그 setup(digest `11dd7e49…`)은 쓰지 않는다. 그때의 시험 로그는 `/tmp/qr-e7-trial/`에 있다.
- **신호별 적합과 setup 허용 폭(2026-12-23, task `e7fit`, "ADR-085 보강: E7 신호별 적합과 setup 허용 폭").** 지금의 `SPEC`은 digest `c1ff5404…`다. setup은 신호마다 자기 목표에 맞추고(`fit` "each"), 확인 표본에서 어느 신호든 목표의 ±0.25 밖이거나 강도 0 확인이 0.15 x 목표 z 밖이면 파일에 `problems`를 적고 **exit 3**으로 끝난다. 맞출 수 없는 구성("cannot reach" / "did not converge")은 파일을 쓰지 않고 exit 3이다. 어느 쪽이든 그 setup으로는 시험도 본 측정도 돌지 않는다. **허용 폭을 넓히거나 값을 줄여 다시 돌리지 않는다**: stdout의 이유와 수치를 사용자에게 보고한다. setup의 stdout은 읽어도 된다(오라클의 적합 기록이고 팔의 결과가 아니다). 앞 시험의 폴더가 있으면 setup이 덮어쓰지 않으므로 먼저 옮긴다(`run/e7-realistic-trial-<digest 앞 8자>/`). 시험 로그는 `run/e7-trial-logs/`에 둔다. 맞출 수 없는 적합의 실패 문구는 `setup failed, nothing written: condition <조건> (plant_corr <값>): …`으로 조건을 적는다(task `e7diag`; 그 전의 문구에는 조건이 없어 두 번째 시험의 실패를 첫 조건의 것으로 잘못 읽었다: 조건은 문구에서 읽고 순서로 추론하지 않는다).
- **신호 구성 K2(2026-12-23, task `e7k2`, "ADR-085 보강: E7 신호 구성 K2").** 지금의 `SPEC`은 digest `9b7c9201…`이고 신호는 셋이다(`cross`, `xs_momentum`, `funding_tilt`, 각 연 SR 0.75; `slow_reversion`은 뺐다). 위 줄의 `c1ff5404…`는 그 전의 네 신호 사양이다. 팔·허용 폭·setup 값(`--draws 256 --iters 20 --zero-draws 4000`)은 그대로다. 약한 신호 조건에서 기준 팔 셋의 mean_reversion 배치는 읽을 신호가 없다: 이득을 읽는 법은 등록 계획이 정한다.
- **이득의 두 읽기(2026-12-24, task `e7reg`, "ADR-085 보강: E7의 이득 읽기").** 지금의 `SPEC`은 digest `baea3c8f…`다(위 줄의 `9b7c9201…`는 그 전). 후보 팔의 이득은 합친 516짝과, 기준 팔의 배치가 low_vol인 258짝(짝 번호 홀수)으로 두 번 읽고 **둘 다** 기준(0.05 이상, p <= 0.05 / m)을 채워야 채택이다. 보고서는 두 읽기를 모두 찍는다. 등록 호출은 고정한 setup 파일의 `spec_digest`와 `trial`도 확인한다(다른 사양이나 시험의 파일이면 exit 3). 세 번째 시험 setup(digest `9b7c9201…`, `docs/measurements/2026-12-23-e7-timing-trial-3.md`)은 허용 폭 안에서 끝났고, 둘째 읽기는 적합과 실행에 들어가지 않아 새 시험은 하지 않았다. 시험 로그는 `run/e7-trial-logs/k2/`, 등록 setup의 로그는 `run/e7-reg-logs/`.
- **등록됨(2026-12-24, task `e7reg`, 등록 문서 `docs/measurements/2026-12-24-e7-registration.md`).** `REGISTRATION_SHA256`과 `SETUP_SHA256`(`run/e7-realistic.setup.json`, sha256 `e3795d678ad11d7d…`, 커밋 `f373ac4`에서 한 번 적합; 허용 폭 안)이 채워졌다. 아래 목록의 1~6은 끝났고 7부터가 남은 순서다. 고정 작업 트리는 `/home/csh/dev/auto/code-e7`이고, 본 측정은 거기서 csh로 `--root /home/csh/dev/qr-data`를 붙여 돌린다(유닛이 부르는 반복 스크립트 `/home/csh/dev/e7-measure.sh`, 저장소 밖). 측정의 stdout은 `run/e7-realistic/stdout-*.log`로 보내고 읽지 않는다. 예상 시간은 팔 단계 약 12~16시간, 합성 라운드 회당 3~5시간이다(둘 다 추정; 아래 "예상 시간: 재지 않았다" 줄은 시험 전의 서술이다). 등록 뒤에는 사양·등록 문서·setup 파일을 고치지 않는다.
- **판정(2026-12-24, `docs/measurements/2026-12-24-e7-verdict.md`, "ADR-085 보강: E7 판정"): 채택 없음.** 팔 단계 12,750배치는 788분에 끝났다(다섯 호출 exit 0, 여유 메모리 최저 3,737 MB). 채택 후보가 없어 아래 목록의 합성 라운드(`combined --round`)는 돌리지 않았고 돌리지 않는다. E7은 다시 재지 않는다. 행과 보고서는 `qr-data/run/e7-realistic/`에 그대로 두고, 고정 작업 트리 `/home/csh/dev/auto/code-e7`은 판정의 근거이므로 지우지 않는다. 위 줄의 "7부터가 남은 순서"와 이 절 제목의 "등록 전"은 판정 전의 서술이다.
- (사양 고정 전의 서술) `validator/e7_realistic.py`의 `SPEC`이 None이고 `tools/measure_e7.py`의 `REGISTRATION_SHA256`·`SETUP_SHA256`·`HARNESS_SETUP_SHA256`이 비어 있다. `SPEC`이 None인 동안은 시험을 포함해 모든 호출이 exit 3이다. 시험이 아닌 호출은 sha 상수가 채워질 때까지도 exit 3이다(아래 5의 `setup`만 예외로 `HARNESS_SETUP_SHA256` 하나를 본다). **사용자가 E7의 `SPEC` 커밋을 승인하기 전에는 아래 어느 것도 `qr-data`에서 돌리지 않는다.** 1~5는 등록 전 단계이고 6부터가 등록 뒤 단계다. 등록 때 이 절을 등록 문서에 맞춰 고친다. 측정 순서는 E1 → E3 → E2 → E7이다(팔 구성은 E1·E3 결과 뒤에 확정).
- **실행 시간 시험은 등록 전에 한다**(ADR-085 결정 3, `docs/decisions.md` ~2550-2551). 팔이나 조건을 줄이면 `SPEC`과 digest가 바뀌기 때문이다. 순서(한 번에 하나):
  1. `SPEC`을 채우는 커밋(등록 sha 상수는 비워 둔다). 이 커밋, 또는 4에서 마지막으로 고친 `SPEC` 커밋이 `HARNESS_SETUP_SHA256`도 채운다. 5의 등록된 `setup`이 이 상수를 요구하기 때문이다(`measure_e7.harness_problems`). 시험은 이 상수를 보지 않는다.
  2. 시험 setup: `uv run python tools/measure_e7.py setup --trial --draws N --iters N --zero-draws N`(세 값 모두 필수, 기본값 없음; 씨앗 9). `qr-data/run/e7-realistic-trial/setup.json`에 쓴다.
  3. 실행 시간 시험: 예 `uv run python tools/measure_e7.py signal --condition weak-c0 --trial`(씨앗 9, 20행에서 멈춤, 상태 `qr-data/run/e7-realistic-trial/`). 조건 이름은 사양의 `corr_levels`를 따른다(`weak-c<수준>`, 예 `weak-c0`, `weak-c0.5`; z4 대조는 `z4`). 출력은 키와 초만 읽는다. 통과율·원인은 찍히지 않는다.
  4. 팔·조건을 줄일지 정한다. 줄이면 새 `SPEC` 커밋을 만들고 2~3을 되풀이한다. 그 전에 `qr-data/run/e7-realistic-trial/`을 손으로 치운다. setup은 덮어쓰지 않고, 시험 상태에 남은 키는 건너뛰기 때문이다.
  5. 등록용 setup: `uv run python tools/measure_e7.py setup --draws N --iters N --zero-draws N`. 비시험 setup이 보는 것은 `SPEC`과 `HARNESS_SETUP_SHA256`(하네스 setup `run/funnel-power-m4v21.setup.json`의 sha)뿐이다. 등록 문서 확인은 하지 않는다. 적합 씨앗은 첫 약한 조건의 씨앗에서 나온다. 결과는 E7 자신의 setup 파일 `qr-data/run/e7-realistic.setup.json`에 쓰고 덮어쓰지 않는다(하네스 setup은 읽기만). 이 적합은 고정 작업 트리가 아니라 `SPEC` 커밋의 트리에서 돌고 setup 파일에는 코드 sha가 남지 않으므로, 적합에 쓴 커밋 sha를 등록 문서에 적는다.
  6. 등록 커밋 하나에서 등록 문서를 쓰고 `REGISTRATION_SHA256`(등록 문서)과 `SETUP_SHA256`(5의 파일)을 채운다. `HARNESS_SETUP_SHA256`은 1에서 이미 채웠다. 이 커밋은 등록 문서와 이 두 상수만 바꾼다: `SPEC`이나 digest에 들어가는 것(심기·하네스 상수 등)을 바꾸면 9에서 `read_strengths`가 다른 사양의 적합이라며 exit 3을 내고, 5의 파일은 덮어쓸 수 없어 손으로 지우고 다시 적합해야 한다. 이 커밋이 등록 문서를 마지막으로 고친 커밋이어야 한다(`paired_harness.start_problems`: HEAD = 문서를 마지막으로 바꾼 커밋, 깨끗한 작업 트리).
  7. 그 커밋에서 `git worktree add --detach`로 고정 작업 트리를 만들고, 그 폴더에서 `uv sync --frozen`.
  8. `uv run python tools/measure_e7.py --check-only`. 등록 문서 sha, HEAD, 깨끗한 트리, 두 setup sha를 본다.
  9. 팔별 측정(1단계):
     ```
     uv run python tools/measure_e7.py signal --condition weak-c0
     uv run python tools/measure_e7.py signal --condition weak-c0.5
     uv run python tools/measure_e7.py signal --condition z4
     uv run python tools/measure_e7.py null --kind neutral
     uv run python tools/measure_e7.py null --kind bootstrap
     ```
  10. `uv run python tools/measure_e7.py --report`.
  11. 합성 관문: `uv run python tools/measure_e7.py combined --round 1 --arms <채택 팔, 쉼표로>`(보고서의 "다음 n차, 팔 [...]" 순서 그대로, 예 `a2,a3,c1`; 순서가 다르면 거부되고 거부 메시지가 맞는 목록을 알려 준다). 실패하면 `--round 2` …. 라운드와 구성은 도구가 강제한다. 규칙이 주는 구성이 아니거나, 앞 라운드가 다 재어지지 않았거나 이미 통과했으면 거부한다. 라운드 n의 씨앗은 86..90의 n번째다.
  12. 마지막 `--report`(팔 단계와 재어진 라운드를 함께 판정).
- 공통: 끊기면 같은 명령을 다시 부른다(끝난 키는 건너뛴다). `--limit`(행 수)나 `--max-hours`로 나눠 돌려도 된다. 시장마다 여유 메모리 3,000 MB 미만이면 exit 3이다. 측정 중에는 게이트, 다른 측정, 캠페인을 돌리지 않는다.
- 임시 작업 폴더 `tmp/`(상태 폴더 안의 `tmp/<signal-…|null-…>`, 합성 라운드는 `e7-combined-<n>/tmp/`)는 **정상 종료 때만** 지운다. 여유 메모리 정지(exit 3)로 끝나면 남으므로 손으로 지운다.
- **측정 중 정보 차단.** 진행 출력은 키와 초만 찍는다. `--report` 전에는 아무도 행의 후보·판정 필드와 통과율을 읽지 않는다. 진행은 줄 수와 `seconds`·`peak_mb`·`free_mb`로만 본다.
- 쓰는 것: 팔별 측정 `qr-data/run/e7-realistic/{signal-<조건>,null-neutral,null-bootstrap}.jsonl`과 `report.md`, 합성 라운드 `qr-data/run/e7-combined-<n>/{z4,null-neutral,null-bootstrap}.jsonl`, 임시 데이터베이스 `tmp/`(정상 종료 때만 지운다, 위 참조). 시험은 `...-trial` 폴더다. `--report`는 등록 키 집합이 모두 있고 모든 행이 등록 sha 아래 쓰였을 때만 판정한다.
- 종료 코드: 0 끝(또는 `--limit` / `--max-hours`에 닿음), 3 거부(등록 전, 시작 확인 실패, 여유 메모리 부족, 판정할 수 없는 행, 규칙에 없는 라운드), 2 인자 오류.
- 예상 시간: 재지 않았다. 설계 노트의 약 178시간은 F1b 속도 기준이고 E1 시험 속도로는 약 430시간이다(추정). 3의 시험 뒤에 팔·조건 수를 줄일지 정한다(4).

## 32. 등록 전 점검과 방향 전환 신호 (2026-12-19, ADR-084 구현 메모, ADR-072 보강, task `powerplan` P4b-1)
- **등록 전 점검.** v6 공간 등록 문서를 쓰기 전에 그 사양을 JSON으로 적고(틀: `docs/examples/preregistration.example.json`) `uv run python tools/preregistration_check.py --registration <file>`. 읽기만 한다(catalog `mode=ro`, research.lock 없음, 빌드 없음, 데이터 쓰기 없음). 출력은 항목별 pass / hold / fail과 문제 문장, C1 커버리지 행, C3 제외·부분 시험 셀, C2의 세 원인(data_missing / no_cross / infeasible) 표다. SR, 성과형 원인, 직전 캠페인의 후보 셀은 나오지 않는다(C7). 종료 코드: 0 모두 통과, 3 보류나 실패가 하나라도 있음(사양 오류 포함), 그 밖의 예상하지 못한 예외는 traceback과 함께 1.
  - 보류가 나오는 흔한 이유: 패널 캐시 shard가 없음(C1; 이 도구는 빌드하지 않는다. 캐시는 사용자 승인으로 따로 만든다), `V6_SOURCES`가 아직 None(C4; ⑤ 측정 뒤), 검정력 진술 필드가 비어 있음(C5; E1·E3·E2·E7 결과 뒤).
  - 등록 문서에는 도구 출력 전체와 그 커밋 sha를 붙인다.
- **방향 전환 신호(캠페인 틱).** 틱 끝에 `{"direction": ...}` 한 줄이 나온다. `review` = 마지막 R0 후보 뒤에 정보원 3개가 연속으로 닫혔다: 캠페인은 계속 돈다. 사람이 그 주 안에 보고서의 "방향 전환" 절과 주간 복기를 읽고 계속 / 공간 변경 / 종료를 정해 `docs/decisions.md`에 적는다. `stop` = 다음 배치가 N 상한을 넘는다(러너도 멈춘다). `interim_report` = R0 후보 없이 사용률이 50 %(`INTERIM_SHARE`, ADR-072 4(c))에 닿았다: 중간 보고만 쓴다. `no_source_set` = 그 공간의 정보원 집합이 코드에 없다(v6 등록 전 `V6_SOURCES`를 채워야 한다). R0 후보가 있는 동안에는 틱 출력과 방향 절에 정보원 이름이 나오지 않는다(ADR-082 정보 차단).
- **주간 복기.** `tools/brain_weekly_report.py`에 `--research-db <research.db>`를 주면 정보원 닫힘 절이 붙는다(읽기만, `mode=ro`, 같은 정보 차단). 없으면 사용률, 원인 대조, 시험 불완전 계열 목록만 낸다. 시험 불완전 계열 목록은 코드 상수라 후보가 있어도 나온다.

## 33. ⑤ 스테이블코인 정보원 측정 절차의 뼈대 (등록 전) (2026-12-19, ADR-084 구현 메모: 시장 수준 열 장치와 ⑤ 계열, task `powerplan` P4b-2)
- **측정이 끝났다(2026-12-25, 판정 `docs/measurements/2026-12-25-source5-verdict.md`, "ADR-084 보강: ⑤ 측정 판정"): 시험 가능한 정보원 — 예.** z4 회수 18 / 129, 오라클 76 / 129((a) 0.2368, (b) 0.0901, (c) 0.5891), 두 귀무 모두 거짓 후보 0 / 888. 268분. 아래 6~7도 끝났다: 다시 돌리지 않는다. 행과 보고서는 `qr-data/run/source5-recovery/`에 있고 고정 작업 트리 `/home/csh/dev/auto/code-s5`는 그대로 둔다.
- **등록됐다(s5reg, 2026-12-25, `docs/measurements/2026-12-25-source5-registration.md`, "ADR-084 보강: ⑤ 측정 등록").** 아래 1~5는 끝났다: 등록 setup `run/source5-recovery.setup.json`(sha `a6d08ff9…`, 커밋 `984237f`, 씨앗 79, 문제 없음), `REGISTRATION_SHA256`·`SETUP_SHA256` 고정. 6~7은 고정 작업 트리 `/home/csh/dev/auto/code-s5`에서 csh로 `--root /home/csh/dev/qr-data`를 주고 돌린다(csh 유닛 `qr-s5-measure`, 스크립트 `/home/csh/dev/s5-measure.sh`). 바로 아래 줄의 "아직 등록되지 않았다"는 이 등록 전의 상태다.
- **아직 등록되지 않았다. 사양은 고정됐다(s5spec, 2026-12-25, "ADR-084 보강: ⑤ 사양 고정"):** `validator/source5_recovery.py`의 `SPEC` = 현행 규칙 한 팔(funnel / residual / calibrated, R0; digest `be83734c…`), `tools/measure_source5.py`의 `HARNESS_SETUP_SHA256` = `70a0df42…`. `REGISTRATION_SHA256`·`SETUP_SHA256`은 None이다.
  - 그래서 아래 1은 끝났다. 시험(2, 3)은 돌 수 있고, 시험이 아닌 호출은 등록용 setup(4)을 빼고 exit 3이다.
  - Linux에서는 모든 호출에 `--root /home/csh/dev/qr-data`를 주고 csh로 돌린다. 시험 값은 E7과 같이 `--draws 256 --iters 20 --zero-draws 4000`이다.
  - 시험에서 읽는 것은 setup 파일의 `strengths`·`zero`·`fit`과 행의 `key`·`seconds`·`peak_mb`·`free_mb`뿐이다. 등록용 setup(4)은 등록 계획(`s5reg`)이 승인된 뒤에만 돌린다.
  - 측정 순서는 E1 → E3 → E2 → E7 → ⑤다. `SPEC`의 깔때기 팔과 1단 규칙은 E1(아니오)·E2(구분 불가)가 끝나 funnel과 r0만 남았다(ADR-083 보강 10; 후보 팔 A2·A3·C1은 E7 등록 때 정한다).
- 순서(한 번에 하나, §31 E7과 같은 틀):
  1. `SPEC`을 채우는 커밋. 이 커밋은 `HARNESS_SETUP_SHA256`도 채운다(하네스 setup `run/funnel-power-m4v21.setup.json`의 sha, `paired_harness.SETUP_NAME`). 4의 등록용 setup이 이 상수를 요구하기 때문이다(`measure_source5.harness_problems`). `REGISTRATION_SHA256`·`SETUP_SHA256`은 비워 둔다. 시험은 이 상수들을 보지 않는다.
  2. 시험 setup: `uv run python tools/measure_source5.py setup --trial --draws N --iters N --zero-draws N`. 세 값 모두 필수이고 씨앗은 9다.
  3. 실행 시간 시험: `uv run python tools/measure_source5.py signal --condition z4 --trial`(20행에서 멈춤). 출력은 키와 초만 읽는다.
  4. 등록용 setup: `uv run python tools/measure_source5.py setup --registered-setup --draws N --iters N --zero-draws N`. 결과는 `qr-data/run/source5-recovery.setup.json`에 쓰고 덮어쓰지 않는다.
     - `--registered-setup` 없이 `--trial`도 없거나 `--zero-draws`가 4000이 아니면 적합 전에 exit 3이고 아무것도 쓰지 않는다(s5reg, "ADR-084 보강: ⑤ setup 확인과 등록 setup 가드").
     - setup은 `problems`를 적는다(`source5_recovery.setup_fit_problems`: 두 강도가 양수이고 z6 > z4, 강도 0 점검이 4,000회에 99 % 구간 ±0.2 안). 문제가 있으면 exit 3이고 파일은 기록으로 남는다. 그때는 멈추고 보고한다. 다시 적합하지 않는다.
     - 등록 호출은 고정한 setup 파일의 digest·`trial`·씨앗 79·`problems`를 보고 확인을 다시 계산한다.
  5. 등록 커밋: 등록 문서를 쓰고, `REGISTRATION_DOC`의 경로, `REGISTRATION_SHA256`(등록 문서의 sha), `SETUP_SHA256`(4의 파일의 sha)을 채운다.
     - 이 커밋은 등록 문서와 이 상수들만 바꾼다. `SPEC`이나 digest에 들어가는 것(심기·하네스 상수 등)을 바꾸면 6에서 `read_strengths`가 "다른 사양의 적합"이라며 exit 3을 낸다.
     - 4의 파일은 덮어쓸 수 없다. 그래서 그 경우에는 손으로 지우고 다시 적합해야 한다.
     - 이 커밋이 등록 문서를 마지막으로 고친 커밋이어야 한다.
     - 그 커밋에서 고정 작업 트리를 만들고 `--check-only`를 돌린다.
  6. 측정:
     ```
     uv run python tools/measure_source5.py signal --condition z4
     uv run python tools/measure_source5.py signal --condition z6
     uv run python tools/measure_source5.py null --kind neutral
     uv run python tools/measure_source5.py null --kind bootstrap
     ```
     z4·z6·neutral은 씨앗 79, bootstrap은 80이다.
  7. `uv run python tools/measure_source5.py --report`. 등록 키 집합이 모두 있을 때만 판정한다. 판정은 (a)(b)(c)와 두 귀무 관문이고, 모두 충족해야 ⑤를 센다. 결과는 result-verifier가 원 행에서 다시 센다.
- 공통 규칙:
  - 끊기면 같은 명령을 다시 부른다. 끝난 키는 건너뛴다. `--limit`, `--max-hours`로 나눠 돌려도 된다.
  - 측정 중에는 게이트, 다른 측정, 캠페인을 돌리지 않는다.
  - **정보 차단:** `--report` 전에는 행의 후보·판정 필드를 읽지 않는다.
- 쓰는 것: `qr-data/run/source5-recovery/`(시험은 `-trial`). 종료 코드는 0 끝, 3 거부, 2 인자 오류다.
- ⑤가 하한을 넘으면 v6 등록이 `V6_SOURCES`를 채우고, 등록 전 점검(§32)의 C1이 실데이터 커버리지를 잰다. 실데이터 lake의 `ALL` 파일과 그 기간은 미확인이다.

## 34. 비용 과소 결함 측정 절차의 뼈대 (등록 전) (2026-12-19, ADR-084 보강: 비용 과소 결함과 씨앗 91, task `powerplan` P4b-3)
- **아직 등록되지 않았다.**
  - `validator/defect_cost.py`의 `SPEC`이 None이다.
  - `tools/measure_cost_defect.py`의 `REGISTRATION_SHA256`·`HARNESS_SETUP_SHA256`이 None이다.
  - `SPEC`이 None인 동안은 시험을 포함해 모든 호출이 exit 3이다.
  - 사용자가 `SPEC` 커밋을 승인하기 전에는 아래 어느 것도 `qr-data`에서 돌리지 않는다.
  - 순서는 ⑤(§33) 다음이다. `SPEC`의 깔때기 팔과 1단 규칙은 E1(아니오)·E2(구분 불가)가 끝나 funnel과 r0만 남았다(ADR-083 보강 10; 후보 팔 A2·A3·C1은 E7 등록 때 정한다).
- 순서(한 번에 하나, §31·§33과 같은 틀):
  1. `SPEC`을 채우는 커밋. 결함 팔(`cost_defect="under"`, `cost_scale`), 계열, 심기 모양과 강도, 배치 수, 1단 규칙을 정한다.
     - 이 커밋은 `HARNESS_SETUP_SHA256`도 채운다. 값은 하네스 setup `run/funnel-power-m4v21.setup.json`의 sha다.
     - `REGISTRATION_SHA256`는 비워 둔다.
  2. 시험: `uv run python tools/measure_cost_defect.py run --trial`. 씨앗 9로 20행에서 멈춘다.
     - 출력은 키와 초만 읽는다.
     - 시험 행에서 도달률과 거래당 비용 비(연구/검증기)만 보고 `SPEC`을 다시 정할 수 있다. 판정 필드는 읽지 않는다.
  3. 등록 커밋.
     - 등록 문서를 쓰고 `REGISTRATION_DOC`의 경로와 `REGISTRATION_SHA256`를 채운다.
     - 이 커밋은 등록 문서와 이 상수들만 바꾼다. 그 커밋에서 고정 작업 트리를 만들고 `--check-only`를 돌린다.
  4. 측정: `uv run python tools/measure_cost_defect.py run`(씨앗 91).
  5. `uv run python tools/measure_cost_defect.py --report`.
     - 등록 키 집합이 모두 있을 때만 판정한다.
     - "잡음"은 도달한 배치를 전부 잡은 경우다. 도달 0은 "미판정"이다.
     - 결과는 result-verifier가 원 행에서 다시 센다.
- 공통 규칙:
  - 끊기면 같은 명령을 다시 부른다. 끝난 키는 건너뛴다.
  - 측정 중에는 게이트, 다른 측정, 캠페인을 돌리지 않는다.
  - **정보 차단:** `--report` 전에는 행의 후보·판정 필드를 읽지 않는다.
- 쓰는 것: `qr-data/run/cost-defect/`(시험은 `cost-defect-trial/`). 종료 코드는 0 끝, 3 거부, 2 인자 오류다.
- **현재 상태(2026-12-27):** 비용 과소 결함은 세 탐침에서 기준을 채우는 시장이 없어 등록하지 않았다(씨앗 91 미사용). 아래 34.1이 그 뒤를 잇는다.

### 34.1 펀딩 현금흐름 누락 결함 (등록 전) (2026-12-27, ADR-084 보강: 펀딩 현금흐름 누락 결함(채택)과 씨앗 92, task `fimpl`)
- **아직 등록되지 않았고, 아무것도 돌리지 않았다.** 같은 도구(`tools/measure_cost_defect.py`)와 같은 설계 모듈(`validator/defect_cost.py`)이 `SPEC`의 팔로 결함 종류를 정한다.
  - 팔이 `funding_defect="omit"`이면 펀딩 결함이다: 씨앗 92(`funnel_power.DEFECT_FUNDING_SEED`), 상태 폴더 `qr-data/run/funding-defect/`(시험은 `funding-defect-trial/`), 보고 제목 "Funding-omission defect".
  - 팔이 `cost_defect="under"`이면 위 34와 같다(씨앗 91, `run/cost-defect/`).
  - `SPEC`이 None인 동안 모든 호출이 exit 3인 것, 등록 상수가 None이면 비시험 호출이 exit 3인 것은 같다.
- 결함의 모양:
  - 시장: 하네스의 모든 시장(연구 창, 합성 holdout)이 펀딩을 정산한다(`Harness(settle_funding=True)`). 심은 모양(`DefectSpec.shape`)을 심은 시장은 정산 펀딩률에 `c × 2 × 기울기`를 더한다(`funding_coupling=(shape, c)`, `DefectSpec.coupling`). 패널의 펀딩 입력 열은 그대로다.
  - 연구 쪽: 결함 팔의 S2·자기 S3·교차 S3는 정산을 내지 않는다(`RunConfig.funding="omit"`, 결과에 `funding_omitted` 플래그). S1은 원래 펀딩이 없다.
  - 검증기: 지금처럼 `validator_run_config`로 판정한다. 합성 holdout이 정산하므로 펀딩을 낸다.
  - 지연 스트레스에서는 정산이 한 봉 어긋난 포지션에 걸린다. 테스트 시장(씨앗 3, 120봉, 6종목)에서 기울기 보유자가 내는 연동분은 지연 없는 때의 0.90배(lag+1), 0.84배(lagx2)였다. 맞추지 않았다.
- 등록까지의 순서(1에서 멈췄다, 2·3의 계획은 없다):
  1. `c`의 근거: **측정했고 근거가 없었다**(2026-12-27, task `fcal`, `docs/measurements/2026-12-27-funding-coupling.md`). 두 연구 창 모두에서 양수·t ≥ 2인 모양이 없어 `c`를 고정하지 않았다. 아래 2·3은 그래서 진행하지 않는다. 도구: `uv run python tools/measure_funding_coupling.py --root /home/csh/dev/qr-data [--write]`(csh로; 연구 창 w1·w2의 1d 패널만 읽고 `run/funding-coupling/`에 새 파일 하나를 쓴다). 다시 돌려도 규칙은 바꾸지 않는다.
  2. 탐침(씨앗 9): 미리 고정한 기준 (P1)(P2)(P3)을 그대로 쓴다. 기준을 채우는 시장이 없으면 멈춘다.
  3. `SPEC`을 채우는 커밋 → 시험 → 등록 커밋 → 측정(씨앗 92) → `--report` → result-verifier. 틀은 위 34의 1~5와 같다.
- 쓰면 안 되는 곳: `funding="omit"`은 하네스 팔의 결함이다. `tools/run_campaign.py`에는 옵션이 없고, 실데이터 정산(가격 출처 열이 있는 패널)에서는 `run_backtest`가 거부한다.

## 35. 리눅스 수집기 운영 (systemd 사용자 유닛) (2026-12-20, task `migrate-m2`)
- 2026-12-20 19:04 KST부터 리눅스(`csh@192.168.200.145`)에서 다음이 돈다. 모두 csh의 systemd 사용자 유닛이다.
  - T0 수집기
  - D0 작업 6종(지금은 10종: 아래 유닛 목록)
  - 주간 리뷰
  - 벌크·외부 받기 유닛 넷(2026-12-31부터, §50)
- Windows 예약 작업(`register_*.ps1`)은 되돌리기용으로 저장소에 남긴다. Windows PC는 꺼져 있다.
- 유닛 원본은 `deploy/systemd/`에 있고, `~csh/.config/systemd/user/`에 설치된다. linger를 켜 두었다(`loginctl enable-linger csh`). 그래서 로그인하지 않아도 부팅 때 시작한다. Windows의 S4U에 해당한다.
  - `qr-collector-supervisor.service`:
    - `Restart=always`라서 멈추면 60초 뒤 다시 시작한다.
    - 정지할 때는 `run/STOP`을 쓰고, supervisor가 자식을 닫을 때까지 기다린다(`TimeoutStopSec=90`).
  - `qr-d0@<job>.service` + `qr-d0-<job>.timer` 10개(Windows 작업에서 온 6개, tradepath2a의 `binance-klines-1m`, `binance-klines-backfill`: §42, tradepath3a의 `binance-mark-klines-1m`, `binance-funding-settled`: §46):
    - 앞의 6개는 시각이 Windows와 같다(`docs/d0.md` Scheduled tasks).
    - oneshot이라 앞 실행이 끝나지 않으면 새 실행을 시작하지 않는다.
    - exit 4(잠금 보유)는 실패로 치지 않는다.
    - 실행 제한은 2시간이다.
  - `qr-weekly-review.service` + `.timer`: 월요일 09:00에 research.db를 백업한 뒤 리뷰를 쓴다(`run/weekly-review/`).
  - `qr-bulk-universe` / `qr-bulk-download` / `qr-data-queue` / `qr-external-fetch`의 `.service` + `.timer`(2026-12-31, `bulkport`): 저장소의 `.venv`에서 돈다. 절차는 §50.
  - `qr-paper.service`(2026-12-28, `tradepath1`): 저장소에만 있다. 설치 스크립트를 돌리면 파일은 복사되지만 켜지지 않는다. 절차는 §41.
  - 모든 유닛은 `DATA_ROOT=%h/dev/qr-data`를 명시하고, 비밀은 담지 않는다. 키는 `d0/keys.py`가 `~/dev/secrets`에서 읽는다.
- root(Claude Code 세션)에서는 csh의 매니저에 붙어서 조작한다.
  ```bash
  U="runuser -u csh -- env XDG_RUNTIME_DIR=/run/user/1000 HOME=/home/csh systemctl --user"
  $U list-timers 'qr-*'
  $U show qr-collector-supervisor.service -p ActiveState -p NRestarts
  $U show qr-d0@1m.service -p Result -p ExecMainStatus
  runuser -u csh -- env XDG_RUNTIME_DIR=/run/user/1000 journalctl --user -u 'qr-d0@*' --since -1h --no-pager
  ```
  - 저널은 csh로 읽는다. root에서 쓰는 `journalctl -M csh@ --user`는 "Connecting to a machine as non-root is not supported"로 실패한다. `_UID=1000 --user-unit=`은 아무것도 보여 주지 않는다(2026-12-20에 확인).
  - `disable`, `enable`, `is-enabled` 같은 유닛 파일 명령은 glob(`'qr-d0-*.timer'`)을 받지 않는다. 유닛 이름을 하나씩 적는다. `stop`, `start`, `list-*`는 glob을 받는다.
- qr-data에 쓰는 명령은 root가 아니라 csh로 돌린다: `runuser -u csh -- env DATA_ROOT=/home/csh/dev/qr-data ...`. root가 쓴 파일은 csh로 도는 수집기가 고치거나 지우지 못한다.
- 실행 환경(코드 배포):
  - `~/dev/qr-collector-env`: editable 설치다. Windows와 같이 저장소 작업 트리가 곧 실행 코드다. 코드를 바꾼 뒤에는 supervisor만 다시 시작하면 된다.
  - `~/dev/qr-d0-env`: 복사 설치이고, `_build_sha.txt`에 빌드한 커밋이 적혀 있다. D0 코드를 바꾸면 다시 빌드한다.
  - 빌드: `tools/build_runtime_env.sh collector|d0|paper [--apply]`(paper는 §41). 기본은 dry run이다. csh로, 해당 유닛을 멈춘 뒤 돌린다.
    - 다음 경우에는 exit 3으로 거부한다:
      - 잠금을 가진 작업이 있을 때
      - 켜진 유닛이 있을 때
      - 사용자 매니저에 물어볼 수 없을 때
      - 남은 D0 잠금이 있을 때
      - (d0·paper 빌드) src, pyproject, uv.lock에 커밋되지 않은 변경이 있을 때
    ```bash
    B="runuser -u csh -- env XDG_RUNTIME_DIR=/run/user/1000 HOME=/home/csh PATH=/home/csh/.local/bin:/usr/bin:/bin bash /home/csh/dev/auto/code/tools/build_runtime_env.sh"
    # D0
    $U stop 'qr-d0-*.timer'   # 돌던 qr-d0@ 작업이 끝나기를 기다린다
    $B d0 --apply
    $U start qr-d0-1m.timer qr-d0-1h.timer qr-d0-1d.timer qr-d0-upbit-sec.timer qr-d0-ext.timer qr-d0-binance-contract-ls.timer qr-d0-binance-klines-1m.timer qr-d0-binance-klines-backfill.timer qr-d0-binance-mark-klines-1m.timer qr-d0-binance-funding-settled.timer
    # T0 수집기
    $U stop qr-collector-supervisor.service
    $B collector --apply
    $U start qr-collector-supervisor.service
    ```
  - 유닛 파일을 바꾸면 csh로 `tools/install_systemd_units.sh [--apply]`를 돌린다. `daemon-reload`까지 하고, 유닛을 켜거나 시작하지는 않는다. `--expect-paper`는 §41.
- 되돌리기:
  1. `$U disable --now qr-collector-supervisor.service qr-weekly-review.timer qr-d0-1m.timer qr-d0-1h.timer qr-d0-1d.timer qr-d0-upbit-sec.timer qr-d0-ext.timer qr-d0-binance-contract-ls.timer qr-d0-binance-klines-1m.timer qr-d0-binance-klines-backfill.timer qr-d0-binance-mark-klines-1m.timer qr-d0-binance-funding-settled.timer qr-bulk-universe.timer qr-bulk-download.timer qr-data-queue.timer qr-external-fetch.timer`, 이어서 `$U stop 'qr-d0@*.service' qr-bulk-universe.service qr-bulk-download.service qr-data-queue.service qr-external-fetch.service`(돌고 있는 작업)
  2. `~csh/.config/systemd/user/qr-*`를 지우고 `daemon-reload`
  3. `loginctl disable-linger csh`
  - Windows 분기 코드는 그대로라서, Windows 작업을 다시 켜면 예전처럼 돈다.
  - 두 곳을 동시에 켜지 않는다. 같은 IP의 API 한도를 나눠 쓰게 된다.
- Binance 금지(418)를 받았을 때:
  - D0는 정지 파일로 멈춘다(exit 3).
  - T0 supervisor는 금지 뒤 exit 0으로 끝나지만(`capture/run.py:836-837`), `Restart=always` 때문에 60초 뒤 다시 시작한다. Windows의 1분 반복 트리거와 같다.
  - 그래서 금지가 나면 `$U stop qr-collector-supervisor.service`로 직접 멈춘다. 다시 켤 때는 `$U start ...`로 한다.
- 이전 때 생긴 수집 공백은 `docs/measurements/2026-12-20-m2-collection-gap.md`에 있다. T0 실시간은 약 9.9~10.2 h, D0와 시간 단위 데이터셋은 15.8~17.5 h다.
  - 공백은 컷오버 뒤 첫 1d 실행 전에 잰다. 1d 작업이 D0 조각 파일을 합치기 때문이다.

## 36. CLAUDE.md에서 옮긴 Gotchas (2026-12-22)

CLAUDE.md의 Gotchas가 58줄(한도 40)이 되어, 이미 코드로 고쳐졌거나 Windows 시절·끝난 작업(c3, 이관)에만 해당하는 줄을 글자 그대로 여기로 옮겼다. 지운 것은 없다. Windows로 되돌리거나 같은 영역을 다시 만질 때 읽는다.

- `python -I` ignores PYTHONIOENCODING, so printing a Polars frame (box-drawing chars) raises UnicodeEncodeError on the cp949 console → print `.rows()` / JSON in scripts (2026-11-09)
- `! powershell -File C:\dev\...` typed by the user runs in Git Bash, which eats the backslashes (`C:devauto...`) → hand the user forward-slash paths (`C:/dev/auto/code/tools/x.ps1`) (2026-11-19)
- ONC clustering (`search.multiplicity.onc_clusters`) over ~300 trials took tens of minutes with the python-loop silhouette → it is vectorised and capped at k <= 30; pass `max_k=None` only for small groups (2026-11-19)
- `Path.write_text` on Windows writes CRLF (text mode) and the repository is LF (`.gitattributes eol=lf`) -> patch scripts write with `write_bytes(s.encode("utf-8"))` (2026-11-20)
- `months_between(first_ns, end_ns - 1)` included the month after the window: `datetime.fromtimestamp(ns / 1e9)` rounds ns - 1 back up to the boundary → subtract a whole second (`end_ns - 10**9`) for an exclusive end (2026-11-20)
- A per-row join of (symbol, day) with all of a symbol's days looked fine on 6-month panels and took 4.4 GB on a 36-month 1d panel (F-020) → measure memory of every per-day aggregation on the longest window before a campaign; prefer cumulative sums + as-of joins over cross joins (2026-11-21)
- Binance lists symbols with CJK names (`币安人生USDT`); printing them to the cp949 console killed `tools/bulk_extras.py` at symbol 629/632 → job CLIs print through `adapters.jobhost.Log` (escapes what the console cannot encode); for one-off scripts set `PYTHONIOENCODING=utf-8` (not with `python -I`) (2026-11-21)
- `sed` with a Windows path in the replacement turned `run\campaign` into a control character (`\c`) inside a .ps1 → never put backslashes through sed; use Edit, or a Python script that replaces exact bytes (2026-11-22)
- A dataset counted as available as soon as one file existed, so a campaign cell ran on a tier that was 20 % downloaded → research uses a tier only when `run/data-queue-state.json` says `done`, and an input must cover 80 % of the member rows (2026-11-23)
- The supervisor restart test (`tests/capture/test_run_orchestration.py`) failed the gate twice while a download tick and Defender were busy (child start took 10-16 s instead of 1 s); it passes alone → when the gate fails only there, stop the `qr-data-queue` tick (and its orphaned `bulk_extras.py` children) and rerun; do not run other pytest jobs beside the gate (2026-11-23)
- The synthetic panels fixed a symbol's daily quote volume at 1,000-100,000 (real medians: 12 million and up), so the impact term made every trade cost 20-56 bp instead of 8 → pass `quote_volume=` (real medians) to `synthetic_panel`; compare a harness's cost per traded notional with the real campaigns' trials before reading its results (2026-11-27)
- A lint run cut off by a dying session left `.ruff_cache` broken (`wrong package cache for file`, 133 false errors) → `uv run ruff clean`, then lint again (2026-11-27)
- A test count that "does not add up" after a port: compare node ids, not totals → `git archive <sha> tests pyproject.toml | tar -x -C <folder outside the repo>`, `pytest --collect-only -q` there and here, then `comm` the sorted `::` lines (missing, duplicated, new) (2026-12-03)
- `bulk/external.py` `write_monthly` records no `bulk_file` row when a refetch brings the same rows, so `max(fetched_ns)` cannot say a month was fetched after it ended → resume by the fetch log `run/external-fetched.json` (`note_fetched` / `fetched_at`) (2026-12-03)
- `binance.um.book_ticker_1s` repeats (symbol, event_ns) in 8.8 % of rows: the collector polls REST bookTicker about once a second and an unchanged book keeps its exchange `time` → these are 1 s state samples (ADR-077's 3,240 samples per hour counts them); do not dedupe them as duplicates (2026-12-05)
- Binance bulk funding `calc_time` carries milliseconds past the settlement (46 % of the lake's rows), and an exact `event_ns` join with 1m bars silently dropped those settlements (F-027) → join event data to bars on the floored minute and count rows in vs matched; test fixtures must include off-minute timestamps (2026-12-10)
- c3's `--harness-recovery 2/60` is outside `CampaignConfig.identity()` and the settings, so a resume with another value (or none) is NOT refused → every re-registration of `qr-campaign` goes through `-WhatIf` first and must show `--harness-recovery 2/60` (2026-12-12)
- `qr-campaign` (and `qr-weekly-review`) run with LogonType Interactive: no tick runs while the user is logged off, and a reboot pauses c3 until the next logon → after any restart, log on and check `Get-ScheduledTaskInfo qr-campaign` (2026-12-12)
- c3 runs hourly from `C:/dev/auto/code-c3` with polars 2 threads for about a week → during c3 no full gate beside it: check free memory first (5,000 MB or more) and run the gate with `-n 2`; never run panel builds, measurements or a second campaign next to it (2026-12-12)
- `tools/collection_gap.py` reads file names: the D0 1d job compacts the day's parts, after which the D0 gap cannot be measured → after any collector switch-over, measure the gap before the first 1d run (09:17:15 KST) (2026-12-20)
- Repos copied by `tar | ssh` from Windows to Linux showed every file modified: the Windows checkouts have `core.autocrlf=true` (CRLF working files) → after copying, run `git checkout -- .` on Linux once `git diff --ignore-cr-at-eol --stat` is empty; also delete a copied stale `.git/index.lock` (2026-12-20)

## 37. 전방 장부 일정 (2026-12-22, ADR-086 채택, 범위는 보강 1; task `fwdledger` / `fwdadopt`)
- ADR-086은 **문헌 근거 조합 2자리만**으로 채택됐다(보강 1, 2026-12-22). v6 유망 후보 자리와 사후 표시 가설은 없다. 두 자리도 1단 관문 R0를 거치지 않고 질의를 받는다는 예외는 남는다. 아래의 일은 각각 자기 계획과 승인을 거친 뒤에만 실행한다.
- 고정 기한: **2027-03-08 10:21:50Z**(J1 holdout 시작, ADR-065) 전. 목표 고정일은 2027-02-28이다. 이 날을 넘기면 등록된 달력(630일, 2029-07-25) 안에서 holdout 600일을 채우지 못한다.
- **여유 0일**: 2027-01-07 뒤에 고정하면 쓸 수 있는 holdout은 J1~J10의 정확히 600일이고 검증기는 일 손익 행 수로 600을 센다. 고정일 전에 (i) 일봉 전략이 블록당 60행을 내는지 확인하고(지금은 미확인), (ii) 달력 연장(J11~, ADR-084 보강 1 (다))을 다시 판단한다. 수집 공백 하루도 모든 항목을 insufficient로 만들 수 있다.
- 같은 spec을 v6와 장부에 함께 올리지 않는다(v6에서 통과하면 모의매매가 J holdout 날의 손익을 쌓는다).
- 고정일까지의 순서(각각 자기 계획과 승인):
  1. (닫힘, 2026-12-22) 사용자 판단 세 가지: 문헌 조합 2자리만, SR_in은 연구 창의 한 번 실행, 사후 표시 가설은 올리지 않는다(ADR-086 보강 1).
  2. 문헌 근거 조합의 선정 계획: 후보 목록, 근거 문서와 줄(c3 결과 전에 쓴 것만), 재료 간 상관을 잴 데이터와 그 N 회계, SR_in으로 삼을 실행의 정의(창의 범위, S3 한 번).
  3. (없어짐) v6 등록 문서의 유망 후보 순위 규칙은 적지 않는다. v6의 탐색 쪽 질의 예산은 18이다(v6 등록은 일정표상 2027-01-19~21 무렵, ADR-084 보강 2).
  4. **고정 = 장부 등록 문서의 커밋.** 등록 문서(항목별 spec 해시, 방향, 유니버스, 비용 표, 근거 문서와 줄) 한 장을 고정일에 커밋한다. 이 커밋 뒤 spec은 바꾸지 않는다. 요건을 채운 조합이 2개가 안 되면 남는 자리는 비운다.
  5. 그 커밋 **뒤에** SR_in 실행을 한 번 한다(연구 창, 현행 비용, trial로 N에 센다).
  6. 같은 등록 문서에 SR_in 값만 덧붙여 다시 커밋한다(spec 줄은 바꾸지 않는다). 값이 무엇이든 항목을 고치거나 빼지 않는다. 두 커밋의 순서가 그 증거다. 4~6은 모두 기한(2027-03-08 10:21:50Z) 전에 끝낸다.
- 고정일 뒤 판정(2029-07-25 이후)까지: 장부 항목의 holdout 손익을 계산하지 않는다(백테스트, 모의매매, 보고서 모두). J 블록 검증기 경로와 블록 합산의 귀무 보정은 판정 전에 별도 계획으로 만든다.
- 검정력: `docs/measurements/2026-12-22-fwdledger-power.md`(참 SR 2에서 약 0.40, 가정에서 계산).

## 38. 연구 창 자료의 값 감사 (2026-12-27, task `dataval`)
- 도구: `tools/audit_values.py --root /home/csh/dev/qr-data`(계획만 출력) / `--run`(읽고 상태에 한 줄씩) / `--report`(집계, 모든 키가 있어야 한다). csh로 실행한다. 상태는 `run/value-audit/rows.jsonl`이고 이미 있는 키는 다시 읽지 않는다(다시 재려면 그 파일을 옮긴다; 삭제는 사용자 결정).
- 읽는 것: 유니버스 v2 구성원인 달의 선물·mark·index·premium·현물 1분봉, `metrics_5m`(w2만), 종목-창의 펀딩, 캐시에 있는 1d 패널 조각. 달은 w1·w2의 달만이고 그 밖의 달은 읽기 전에 거부한다. **패널 조각은 만들지 않는다**: 캐시에 없는 조각이 있으면 exit 3이다(이 규칙을 정할 때는 조각을 만들면 `load_panel`이 창 다음 달의 파일을 열었다: F2. `datafix`에서 고쳤지만(F-032) 감사 도구는 여전히 조각을 만들지 않는다). 조각이 없으면 먼저 `tools/measure_dead_exposure.py --build`나 연구 경로로 만들고 다시 돌린다.
- 세는 것과 기준은 `data/value_audit.py`의 상수다. 건수이지 통과 문턱이 아니다. 기준을 바꾸면 앞선 기록과 견줄 수 없다.
- 첫 실행의 기록과 찾은 결함(F1 상장폐지 종목, F2 holdout 달 파일, F3 묵은 종가, F4 파일 없는 구성원-월(원천에도 없다: §40)): `docs/measurements/2026-12-27-value-audit.md`. 약 7분이 걸렸다.
- lake에 새 달이 들어오거나 파일 버전이 바뀌면 패널 키가 달라져 캐시가 맞지 않는다. 그때 `--run`은 첫 패널 키에서 exit 3으로 멈춘다(키 순서가 w1, `panel|w1`, w2라 그 뒤 창의 키는 쓰이지 않는다). 조각을 연구 경로로 만든 뒤 다시 돌린다. 패널 코드나 `STORE_VERSION`이 바뀌어도 같다(2026-12-27 `btfix` 뒤의 지금 상태: §39).
- 그 밖의 종료 코드와 옵션: exit 2는 `run/research.lock`이 잡혀 있을 때(패널 키), `--limit n`은 한 번에 쓸 키 수다.

## 39. 죽은 봉·묵은 봉 규칙 (2026-12-27, task `btfix` / `datafix`, ADR-087과 보강 1~3, F-031 / F-032)
- **무엇이 바뀌었나.** 실제 패널(`load_universe_panel`이 만든, 유니버스 규칙이 실린 패널)에서만: 결정이 읽는 봉의 거래대금이 0이면 그 종목은 거래 불가이고 보유분은 강제 정리된다(실행 기록 `forced_exits`). 묵은 봉(`bar_stale`)은 거래 불가이고 포지션은 이어진다. 모든 패널에서: 변동성 추정이 없거나 0인 종목은 비중 0이다.
- **실험 키.** 실제 패널의 키에 `tradable_rule: 2`가 들어간다. 이전 결과와 키가 겹치지 않는다. `evaluation_rules()`는 `funding_rule=2,tradable_rule=2`이고 부재 장부의 항목은 규칙이 달라 다시 열린다.
- **패널 캐시.** `STORE_VERSION` 3. 기존 조각(`qr-data/cache/panels`)은 읽히지 않고, 연구 경로가 다음에 읽을 때 다시 만들어진다. F2(`load_panel`이 창 다음 달 파일을 열던 것)는 `datafix`에서 고쳤고(F-032), 1d w1 / w2 조각 576개는 그 뒤에 만들어졌다(2026-12-27). 패널 코드(`panel.py`, `access.py`, `lake.py`, `panel_store.py`)가 바뀌면 조각 키가 바뀌어 다시 만들어진다. 옛 조각의 삭제는 사용자 결정이다(자동으로 지우지 않는다).
- **영향 측정 도구.** `tools/measure_dead_exposure.py --root /home/csh/dev/qr-data [--build] [--write]`(csh로; 기본은 캐시 조각만 읽고, `--build`를 주면 없는 조각을 만든 뒤 파일의 달이 연구 창 안인지 검사한다; 종료 코드 0 / 2 잠금 / 3 거부). 수정 전 측정은 `run/dead-exposure/exposure-20261227T095355Z.json`. 수정 뒤 확인은 `run/dead-exposure/exposure-20261227T131553Z.json`(죽은 봉 몫 0·변동성 0 몫 0, 독립 재계산 일치; 측정 문서 "실제 자료에서의 확인").
- **적용되지 않는 곳.** 유니버스 규칙 없이 `load_panel`을 직접 부르는 도구, 합성 시장(하네스), 모의매매 피드(2026-12-29 `tradepath2b`부터는 적용된다: 죽은 봉은 목표 0, 묵은 봉은 주문 없음, 준비 구간 140일에 결정 구간 139일, ADR-090과 §43; 강제 청산 비용만 아직 없다. 그 전에는 죽은 봉·묵은 봉 규칙이 없고 변동성 조건만 적용됐다: 준비 구간 × 봉 길이가 피드의 결정 구간(45일 피드에서 44일) 이상이면 결정하지 않고 tick 요약 `unsupported`에 이유를 남긴다, ADR-088 결정 3과 §41; 2026-12-28 `tradepath1` 전에는 주문이 0건이 될 뿐이었다).

## 40. 빠진 구성원-월의 대조와 죽은 봉 세기 (2026-12-28, task `datafill`, ADR-087 보강 4, F-033)
- **언제.** 유니버스나 lake가 바뀐 뒤(새 벌크 수집, 새 구성원 규칙), 그리고 v6 등록 전 점검에서. 둘 다 읽기만 하고(카탈로그 읽기 전용, 연구 창의 달만) csh로 돌린다. 측정이 도는 동안에는 돌리지 않는다.
- **대조.** `uv run python tools/reconcile_missing_months.py --root /home/csh/dev/qr-data [--write]`. 구성원-월 가운데 lake 파일이 없는 것을 자료 다섯에 대해 세고 원천의 S3 목록(공개, 약 50번 요청, 1분 안쪽)과 대조한다. `monthly_available`이 0이 아니면 그 (종목, 달)만 `tools/bulk_download.py --universe <bulk/universe-*.json> --symbols ... --kinds ...` / `tools/bulk_extras.py --universe <bulk/universe-*.json> --kinds fundingRate --symbols ...`로 받고(csh, `DATA_ROOT`) 다시 대조한다. `source_absent`는 받을 수 없다: `after_contract`가 참일 때만 "계약이 없던 달"로 읽는다. exit 3은 거부다(목록 실패, 목록 모순 `listing_contradiction`, 저장 실패): 결과가 출력돼 있어도 기록으로 쓰지 않는다. `--write`는 `run/missing-months/reconcile-<UTC>.json`을 새로 쓴다(덮어쓰지 않음).
- **죽은 봉 세기.** `uv run python tools/count_dead_bars.py --root /home/csh/dev/qr-data [--write]`(기본은 계획만 출력; 2026-12-28에 4,629 구성원-월을 38초). 내려받기가 있었다면 그 **뒤에** 돌린다: 상태 `run/dead-bars/rows.jsonl`의 행은 다시 읽지 않으므로, 파일이 바뀌었으면 상태 파일을 다른 이름으로 옮기고 다시 센다(삭제하지 않는다). exit 2는 다른 연구 프로세스가 `run/research.lock`을 쥐고 있는 것이다.
- **읽는 법.** "꼬리"는 읽은 달 안에서 뒤에 거래가 없다는 뜻일 뿐 폐지의 증거가 아니다. 패널의 죽은 봉 수와는 구간마다 한 봉씩 어긋날 수 있다(패널은 결정 시각, 이 도구는 봉 시작에서 구성원 여부를 본다).
- **2026-12-28의 결과.** 빠진 41건은 모두 원천에 없다(받은 파일 0). 기록 `docs/measurements/2026-12-27-datafill.md`, 재계산 스크립트 `qr-data/run/missing-months/recount_datafill.py`.

## 41. 리눅스 모의매매: 유닛·환경·정책 (2026-12-28, task `tradepath1`, ADR-088; §16 / §17의 리눅스 대응)
- **지금 상태.** 저장소에 파일만 있다. 유닛은 설치·시작하지 않았고 정책 키도 없다. validator를 통과한 전략이 없으므로 켜도 거래할 것이 없다. 아래는 통과 전략이 생긴 뒤 **사용자가** 하는 절차다(모두 csh로, `DATA_ROOT=/home/csh/dev/qr-data`).
- **1. 실행 환경.** `tools/build_runtime_env.sh paper`(dry run) → `tools/build_runtime_env.sh paper --apply`. `/home/csh/dev/qr-paper-env`에 프로젝트의 **복사본**을 설치하고 `_build_sha.txt`를 남긴다. `src`·`pyproject.toml`·`uv.lock`에 커밋되지 않은 변경이 있거나, `run/paper.lock`이 잡혀 있거나 `qr-paper.service`가 돌고 있으면 거부한다(exit 3): 먼저 `systemctl --user stop qr-paper.service`.
- **2. 정책 키(한 번).** `uv run python tools/paper_policy.py init-key --root /home/csh/dev/qr-data` → `paper/policy.key`(32바이트, 0600, 폴더 0700). 값은 출력되지 않는다. 이미 있으면 거부한다(바꾸려면 손으로 옮긴 뒤 다시; 그 키로 서명한 정책은 무효가 된다). 키는 백업·커밋하지 않는다.
- **3. 정책 서명.** 키에 소유자 밖의 권한 비트가 있으면 `sign` / `show`가 거부한다(프로세스도 그런 키를 거부한다: `chmod 600`). 한도 JSON(여덟 필드 전부: `max_gross_notional`, `max_symbol_notional`, `max_leverage`, `max_daily_loss`, `max_weekly_loss`, `max_total_loss`, `max_orders_per_minute`(정수), `max_order_notional`; 모두 유한한 양수)을 만들고 `uv run python tools/paper_policy.py sign --root /home/csh/dev/qr-data --limits <파일> --version 1 --days 30`. 교체는 `--replace`와 더 높은 `--version`. 서명 파일을 먼저, 본문을 나중에 쓰므로 중간에 죽으면 검증되지 않는 쌍이 남는다(거부). `policy.json.new` / `policy.sig.new`가 남아 있으면 거부한다: 내용을 본 뒤 지우고 다시. 확인은 `... show --root ...`(한도, 버전, 만료, `verified`, `expired`; 검증 실패나 만료면 exit 3). 정책이 만료되면 모든 주문이 거부된다: 만료 전에 새 버전을 서명한다.
- **4. 유닛.** `tools/install_systemd_units.sh --expect-paper`(dry run) → `--apply`. 유닛 파일을 설치하고 `run/paper.expected`를 쓴다(그때부터 모니터가 paper heartbeat를 본다). 설치 스크립트는 아무것도 켜지 않는다: `systemctl --user enable --now qr-paper.service`. 10분마다 한 틱, 실패하면 120초 뒤 재시작, 정지는 SIGINT(ledger.db를 닫고 나간다; `systemctl --user stop`은 재시작하지 않는다)나 `run/STOP`.
- **해제.** `systemctl --user disable --now qr-paper.service` → `run/paper.expected`와 `run/paper.heartbeat.json` 삭제(표시만 남기면 `heartbeat:paper` 경보가 계속된다, §17과 같다).
- **통과 전략이 모의매매에 보이지 않을 때.** (a) validator 로그에 `validator.lifecycle_write_failed`가 있으면 판정은 남아 있고 상태만 빠진 것이다: 다음 **판정하는** validator 실행이 대조로 채운다(대기 요청이 없는 실행은 validator.db를 열지 않으므로 채우지 않는다). `Degraded` / `Suspended`였던 전략이면 대조가 고치지 않는다: 사용자가 본다. (b) tick 요약의 `unsupported`에 그 전략이 있으면 모의매매가 아직 재현하지 못하는 것이다(이유가 적혀 있다; `tradepath2b`부터 1h / 4h / 1d, 봉과 거래량 열, 단일 전략만 거래한다(재조정 주기와 밴드는 `tradepath2c`부터, 시간 손절·ATR 손절은 `tradepath2d`부터 재현한다): ADR-090 결정 6, ADR-091 결정 6, ADR-092 결정 6, §43, §44, §45).
- **하지 않는 것.** Claude 세션은 키를 만들지 않고, 유닛을 켜지 않고, 실제 정책·ledger.db·validator.db를 열지 않는다.

## 42. 모의매매용 자료 수집: D0 1분봉과 호가 범위 (2026-12-28, task `tradepath2a`, ADR-089)
- **무엇.** 모의매매가 백테스트와 같은 양(체결가 1분봉, 거래대금)으로 신호·순위·죽은 봉을 계산하도록 D0가 유니버스 구성원(2027-01-02의 `univ3b`부터 규칙 v3, 그 전에는 v2: §52)의 Binance 선물 1분봉을 받고, T0가 그 구성원의 호가를 받는다. 모의매매가 이 자료를 읽는 것은 `tradepath2b`다(§43). 연구와 validator는 읽지 않는다(catalog에 등록하지 않는다).
- **종목 파일.** `tools/export_universe_symbols.py --root /home/csh/dev/qr-data [--write]`(csh로; catalog.db를 읽기 전용으로, 유니버스 구성원 표만)가 `run/universe-symbols.json`을 쓴다. 구성원 = 규칙 v3(기본; `--rule v2`는 `run/universe-symbols-v2.json`에 쓰고 수집기는 그 파일을 읽지 않는다: §52)의 열린 구간, 없으면 catalog가 덮는 마지막 달의 구성원. 파일에 규칙 이름(`rule`)이 들어간다. 출력의 `as_of_month`가 그 달이고 `stale: true`면 31일 넘게 묵은 것이다(그래도 쓴다: 고치려면 카탈로그의 유니버스를 다시 불러와야 한다. `qr-bulk-universe`는 받기 목록만 쓴다: §50). **유니버스를 다시 불러온 뒤에는 이 도구를 다시 돌린다.** 반드시 csh로 돌린다(root로 돌리면 `run/`의 파일이 root 소유가 된다). `--now <오프셋 있는 ISO 시각>`은 `stale` 판정의 기준 시각이고, catalog가 없거나 구성원이 없으면 exit 3이다. 파일이 손상되면 D0의 두 작업은 실행이 실패하고 T0는 경고(`collector.universe_file_malformed` / `_unreadable`)만 남기고 순위만으로 돈다. D0는 다음 실행부터, T0는 하루 한 번의 갱신(또는 재시작)에서 새 파일을 읽는다.
- **D0 작업 둘.** `binance-klines-1m`(매시 01:20, 01~04분에 분당 50까지; 종목마다 커서 뒤의 닫힌 봉)과 `binance-klines-backfill`(10분마다 06:40, 16:40, …; 종목의 첫 봉 앞 150일을 뒤로 채우고, 다 채우면 아무것도 묻지 않는다). 파일이 없으면 둘 다 아무것도 하지 않는다(`d0.klines_no_symbols`). 자료는 `d0/binance.klines_1m/`과 `d0/binance.klines_1m_backfill/`, 커서는 `d0/_state/klines-fwd-<종목>.json`과 `klines-back-<종목>.json`. 두 작업은 타이머로만 돈다(`--loop` 일정에 없다). `1h`·`1d`·`binance-contract-ls`가 도는 동안과 그 분의 D0 장부가 100에 닿은 뒤에는 묻지 않고, 재시도를 다 쓴 실패(5xx·전송 오류)가 3번 잇달으면 그 실행을 끝낸다(`d0.klines_giving_up`; 4xx는 그 종목만 건너뛴다). 분당 몫과 예산표는 `docs/d0.md`와 `docs/measurements/2026-12-28-tradepath2a-endpoints.md`.
- **켜기(한 번).** §35의 D0 재빌드 순서(타이머 정지 → `$B d0 --apply` → `tools/install_systemd_units.sh --apply`) 뒤에 `$U enable --now qr-d0-binance-klines-1m.timer qr-d0-binance-klines-backfill.timer`. 기존 6개는 `$U start`로 다시 시작한다.
- **T0.** 유닛의 `BINANCE_TOP_N=100`: 호가는 실시간 상위 100 ∪ 종목 파일, 5분 metrics는 상위 50 그대로(`binance_metrics_top_n`; 두 패스가 겹치는 구간의 호출 수 때문이다). 종목 목록은 시작 때와 하루 한 번 다시 계산한다. 유닛 파일을 바꿨으므로 `tools/install_systemd_units.sh --apply` 뒤 `$U restart qr-collector-supervisor.service`(정지는 `run/STOP`을 거친다; 호가 공백 1~2분).
- **확인.** `$U list-timers 'qr-d0-*'`에 8개(tradepath3a 뒤로는 10개: §46), `d0/logs`의 `d0.run_done`에서 `job`별 `weight`와 `parts`, `d0/_state/weight/<분>.log`의 합이 120 이하, `d0/alerts.log`에 새 줄 없음, `d0/_gaps/d0-binance-klines-1m.jsonl`에 빠진 시간. 소급이 끝났는지는 `klines-back-*.json`의 `done`.
- **되돌리기.** `$U disable --now qr-d0-binance-klines-1m.timer qr-d0-binance-klines-backfill.timer`; 유닛에서 `BINANCE_TOP_N` 줄을 빼고 재설치·재시작. 받은 파일은 지우지 않는다.
- **429 / 418.** 기존 규칙 그대로다(§D0: 429는 그 venue의 cooldown, 418은 D0 전체 정지와 `alerts.log`). 한 번이라도 나면 새 타이머 둘을 끄고 원인을 본다.

## 43. 모의매매가 읽는 자료와 tick 요약 (2026-12-29, task `tradepath2b`, ADR-090, F-035)
- **지금 상태.** 모의매매 유닛은 여전히 설치·시작하지 않았다(§41). 아래는 켠 뒤에 tick 요약(`paper.tick` 로그)을 읽는 법이다.
- **무엇을 읽는가.** 결정: D0의 체결 1분봉(§42의 두 소스)을 시간 봉으로, 준비 구간 140일. 종목: catalog의 유니버스 v3 구성원(읽기 전용; `univ3b`부터, §52). 체결과 일별 건강 점검: T0의 호가(전과 같다). `--symbols`는 시험용이고 기본은 구성원이다: **운영 유닛에는 `--symbols`를 주지 않는다**(주면 catalog가 없을 때 그 종목 전부가 구성원으로 취급된다).
- **결정 시각.** 1h 전략은 매시 hh:01 뒤 D0의 봉이 다 닿은 첫 tick(실측으로 hh:02~03에 닿는다; tick은 시계에 맞춰 돌지 않으므로 봉이 닿은 뒤 tick 간격(10분) 안의 첫 tick이다), 4h / 1d 전략은 자기 봉 끝 + 1분 뒤 첫 tick. 오늘의 구성원 가운데 새 봉이 안 온 종목이 있으면 결정 시각 + 10분까지 기다린다(`waiting_bars`).
- **요약의 필드(새것과 뜻이 바뀐 것).** 새것: `decisions`(전략별 결정 시각). 뜻이 바뀐 것: `unsupported`(거부된 전략과 이유: 열, 창, 유니버스; 주기와 밴드는 `tradepath2c`부터(§44), 손절은 `tradepath2d`부터(§45) 거부하지 않는다), `stale`(새 봉이 없는 **오늘의 구성원**: 그 종목은 주문 없음). 없어진 것: `no_liquidity`(월 값 순위가 없어졌다; `no_data`가 대신한다). 새것 계속: `held_without_price`(보유 중인데 가격이 없는 종목: 유니버스를 떠나 봉이 끊긴 것. **청산 주문이 나가지 않는다**; 결정까지 간 tick에만 실린다. `tradepath2c`부터 뜻이 바뀌었다: §44), `waiting_bars`, `no_data`(봉이 하나도 없는 오늘의 구성원: **어느 전략도 결정하지 않는다**), `no_universe`(catalog가 없거나 v3 구간이 없다), `klines_unreadable`(읽지 못한 1분봉 파일: **결정하지 않는다**), `klines_dropped`, `klines_duplicates`, `klines_short_hours`(가장 새 시간에 분이 빠진 종목과 그 시간이 **가진** 분 수(60 미만); 결정은 한다), `universe_as_of`(유니버스의 가장 새 변경일).
- **일찍 끝나는 tick.** `klines_unreadable`과 `no_universe`는 주문 계획 전에 tick을 끝낸다: 승인이 끝난 전략의 청산 주문도 그 tick에는 나가지 않는다(`no_data`는 청산을 계속한다). 주문 수량을 정하는 가격은 호가 중간값이 아니라 가장 새 시간 봉의 종가다(체결은 전과 같이 호가). 일별 건강 점검의 준비 구간은 45일 그대로다(`HEALTH_LOOKBACK_DAYS`; 결정의 140일과 별개). `tools/paper_smoke.py`는 여전히 고정 8종목을 `--symbols`처럼 넘긴다.
- **대응.** `held_without_price`: 그 종목의 포지션은 사용자가 닫는다(`tradepath2c`부터 창 안에 종가가 있는 떠난 종목은 자동으로 닫힌다: §44). `no_data`: 종목 파일(§42)과 catalog가 어긋났다 → 유니버스를 불러온 뒤 `export_universe_symbols.py --write`를 다시 돌리고 D0의 다음 실행과 소급을 기다린다. `klines_unreadable`: 이름이 실린 파일을 본다(잘린 gzip이면 D0의 그 날 부분 파일·일별 파일; 지우지 말고 옮겨 둔다. 그 파일이 창(140일)을 벗어날 때까지 결정이 멈추므로 사용자가 판단한다). `klines_short_hours`가 이어지면 D0의 `_gaps/d0-binance-klines-1m.jsonl`과 로그를 본다. `universe_as_of`가 한 달 넘게 묵었으면 벌크 유니버스 수집이 멈춘 것이다(리눅스 이식은 아직 없다: 유닛을 켜기 전에 필요).
- **D0의 IP 사용량.** `d0.run_done`의 `ip_used_1m`(그 실행의 마지막 `X-MBX-USED-WEIGHT-1M`)과 `ip_used_1m_max`(그 실행 중 최대)로 서버가 센 분당 가중치를 본다(한도 2,400; T0와 같은 IP라 T0의 몫이 섞인다). 배포 = §35의 D0 재빌드.
- **메모리와 시작 시간.** 프로세스를 시작한 뒤 첫 tick은 창 안의 1분봉 파일을 전부 한 번 읽는다(파일을 10만 봉씩; 실제 파일 1,521개·64종목·140일에서 한 번 잰 값: 약 90초, 최대 RSS 약 283 MB, `docs/measurements/2026-12-28-tradepath2b-d0-check.md`). 그 뒤는 바뀐 파일만 읽지만 호출마다 약 4.5초가 든다(시간 봉을 다시 합친다).
- **하지 않는 것.** Claude 세션은 유닛을 켜지 않고 실제 ledger.db·validator.db·research.db·정책을 열지 않는다.

## 44. 모의매매의 실행 규칙과 강제 청산 (2026-12-29, task `tradepath2c`, ADR-091)
- **지금 상태.** 모의매매 유닛은 여전히 설치·시작하지 않았다(§41). 아래는 켠 뒤에 tick 요약을 읽는 법이고, §43의 `held_without_price` 설명을 바꾼다.
- **주문이 나가는 때.** 전략의 `rebalance_bars`가 k이면 `(결정 시각 // 봉 길이) % k == 0`인 결정에서만 주문한다(백테스트 엔진과 같은 봉). 그 밖의 결정에서는 `off_schedule`에 전략이 실리고 주문이 없다. 죽은 봉과 유니버스를 떠난 종목의 청산만 주기와 무관하다.
- **수량.** 비중 × 전략의 자기자본(시작 자본 + 그 전략의 체결 손익과 수수료 + 보유분의 평가). 요약 `equity`에 전략별 값이 실린다(주기 행에서만). 시작 자본은 `--capital` / 지원되는 승인 전략 수다: **전략 수가 바뀌면 기존 전략의 자기자본이 바뀐다**(알려진 한계, ADR-091).
- **요약의 새 필드.** `capital_each`(그 tick이 쓴 전략별 시작 자본 = `--capital` / 지원되는 승인 전략 수; **이 값이 앞 tick과 다르면 모든 전략의 자기자본이 그만큼 움직였다**: 줄었으면 손실이 난 전략이 `equity_exhausted`로 전량 청산될 수 있다), `off_schedule`(주기 밖이라 주문하지 않은 전략), `equity`(전략별 자기자본), `equity_unknown`(보유 종목에 창 안의 봉이 하나도 없어 크기를 정하지 못한 전략), `equity_exhausted`(자기자본이 0 이하: 새 포지션 없이 보유분을 닫는다; 로그 `paper.equity_exhausted`는 error), `band_held`(전략별: 거래 밴드 안이라 주문하지 않은 종목), `must_close_pending`(전략별: 닫아야 하는데 그 tick 끝에 아직 들고 있는 종목. 닫는 주문이 나가 있는 한두 tick은 정상이다. **여러 결정에 걸쳐 같은 종목이 남으면** 호수가 한 결정 넘게 늦거나(§43의 지연을 본다) 잔량이 최소 주문 금액 미만이다: 사용자가 판단해 닫는다), `forced_exits`(그 tick에 장부에서 닫은 포지션 수; 로그 `paper.forced_exit`에 전략·종목·수량·가격·비용).
- **`held_without_price`의 뜻이 바뀌었다.** 유니버스를 떠났더라도 창(140일) 안에 종가가 있으면 그 종가로 닫는 주문이 나간다: 이 필드에는 실리지 않는다. 실리는 것은 (가) 오늘의 구성원인데 새 봉이 없는 보유 종목(묵은 봉: 주문 없음, 포지션 유지), (나) 창 안에 봉이 하나도 없는 보유 종목(닫을 가격이 없다: 사용자가 닫는다).
- **강제 청산.** 닫아야 하는 포지션(죽은 봉, 떠난 종목, 승인이 끝난 전략)은 먼저 보통의 reduce-only 주문으로 호가에 닫는다. 그 주문(포지션 **전량**의 reduce-only 주문이고 지금 결정이나 바로 앞 결정에서 나간 것; 부분 축소 주문이나 오래된 주문은 세지 않는다)이 체결 없이 취소되면(`paper: no fill within max_wait`) 다음 tick이 장부에서 닫는다: 가격은 창 안의 마지막 종가, 비용은 명목 × (수수료 + 사전 half spread). 확인: `select o.symbol, f.qty, f.price, f.fee, f.at_ns from fill f join order_ o using (client_id) where f.forced = 1`(읽기 전용으로; Claude 세션은 실제 ledger.db를 열지 않는다). 강제 청산은 **가상의 체결**이다: 손익 보고에서 실제 호가 체결과 나눠 읽는다. 호가 수집에 공백이 있었던 시간에도 일어날 수 있다(주문이 체결되지 않고 취소되면 이유를 묻지 않는다).
- **장부 마이그레이션.** `fill.forced` 열(0 / 1, 기본 0)이 더해졌다(`paper/migrations/0002_fill_forced.sql`). 모의매매 프로세스가 장부를 여는 때 적용된다(열 추가만; 기존 행과 저널 해시는 그대로). 되돌릴 필요가 없다(옛 코드는 그 열을 읽지 않는다).
- **여전히 거부되는 것.** 조합, 피드에 없는 열, 맞지 않는 창, 유니버스를 모르는 통과(§43). 시간 손절·ATR 손절이 있는 전략은 `tradepath2d`부터 거부하지 않고 적용한다(§45).
- **하지 않는 것.** Claude 세션은 유닛을 켜지 않고 실제 ledger.db·validator.db·research.db·정책을 열지 않는다.
- **(tradepath2d 보탬)** `must_close_pending`은 그 전략이 **결정한 tick에만** 실린다: `no_data` / `klines_unreadable` / `no_universe` / `waiting_bars`로 결정하지 않은 tick의 요약에는 없다(닫아야 할 포지션이 없다는 뜻이 아니다). 4h / 1d 전략의 "한 결정 이내"는 그 전략 주기의 한 봉이다(4h 전략은 호수가 3시간 넘게 늦어도 다음 4h 결정에서 강제 청산된다; 테스트 `tests/paper/test_forced_exit_timeframes.py`).

## 45. 모의매매의 손절과 재진입 차단 (2026-12-29, task `tradepath2d`, ADR-092)

- **무엇이 바뀌었나.** 시간 손절·ATR 손절이 있는 전략이 더는 `unsupported`가 아니다. tick은 손절이 있는 전략마다(tradepath3a부터 모든 전략: §46) 장부의 `stop_state`(전략·종목별: 방향, 진입 결정, 진입가, 손절가, 걸린 손절, 차단된 방향)를 체결과 맞추고 엔진의 규칙(`paper/rules.py`)을 적용한다. 손절 청산은 보통의 reduce-only 주문으로 호가에 나간다(주기 밖에서도). 장부는 프로세스가 다음에 열 때 마이그레이션 0003(표 추가)이 적용된다.
- **요약의 새 필드(전략별).** `stops`(그 tick에 걸린 손절: 종목 -> `time` | `atr`; 로그 `paper.stop`), `blocked`(손절 뒤 같은 방향 재진입이 막힌 종목: 신호가 바뀌는 결정에서 풀린다), `stop_pending`(앞 tick에 걸린 손절인데 아직 들고 있는 종목: 닫는 주문이 아직 열려 있거나(한두 tick은 정상이다) 체결 없이 취소됐다. **여러 결정에 걸쳐 남으면** 호가가 없거나 잔량이 최소 주문 금액 미만이다: 사용자가 판단한다. 강제 청산되지 않는다), `stop_unplaced`(ATR 손절 전략인데 진입 결정의 ATR을 창에서 찾지 못해 손절가가 없는 포지션; 로그 `paper.stop_unplaced`는 error. **그 포지션을 처음 본 tick의 요약에만 실린다**: 뒤 tick에 없다고 해소된 것이 아니다. 지금 상태는 `select symbol from stop_state where side != 0 and stop_price is null`로 본다), `stop_unevaluated`(보유 중인데 이 tick에서 가장 새 결정의 손절을 판정하지 못한 종목: 그 봉이 아직 안 왔거나, 가격이 없거나, 패널에 그 종목의 행이 없다. 봉이 늦게 오면 다음 tick이 그 결정을 마저 읽는다. **여러 결정에 걸쳐 남으면** 그 종목의 손절은 꺼져 있는 것이다: D0의 그 종목 수집을 본다; 로그 `paper.stop_unevaluated`).
- **상태를 보는 법(읽기 전용, 실제 장부는 사용자만 연다).** `select * from stop_state where spec_hash = ?`; 바뀐 이력은 `select at_ns, ref, payload_json from journal where kind = 'note' and ref like 'stop:%' order by seq`.
- **백테스트와 다른 점(ADR-092).** ATR 손절은 손절가가 아니라 다음 결정의 호가에 체결된다(한 결정 늦다). **청산(liquidation)은 모의매매에 없다**: 백테스트가 청산했을 포지션을 모의매매는 계속 든다(`tradepath3`; tradepath3a부터 있다: §46). 손절은 결정한 tick에서만 평가된다. 평가는 종목별로 결정 순서대로 한 번씩이다: 봉이 늦게 온 결정은 그 봉이 온 뒤의 tick이 읽고(그만큼 손절이 늦다), 뒤 봉은 있는데 그 봉만 없는 결정은 공백으로 건너뛴다(엔진도 거래 불가 봉을 건너뛴다).

## 46. 모의매매의 청산·펀딩과 D0의 마크 1분봉·정산 수집 (2026-12-29, task `tradepath3a`, ADR-093)

- **D0의 새 작업 둘(가동 중, 2026-12-29 19:09 KST부터).** `qr-d0-binance-mark-klines-1m.timer`(매시 hh:05:20; 소스 `d0/binance.mark_klines_1m`)와 `qr-d0-binance-funding-settled.timer`(매시 hh:11:20; 소스 `d0/binance.funding_settled`). 종목은 `run/universe-symbols.json`(§42). 커서는 `d0/_state`의 `klines-mark-*` / `klines-fund-*`. 등록하지 않는 소스다: 연구와 validator는 읽지 않는다. 확인: `$U list-timers 'qr-d0-*'`에 10개, `d0/logs`의 `d0.run_done`에서 `job`별 `calls`와 `ip_used_1m_max`(정산 작업의 `weight`는 엔드포인트 가중치가 0이라 서버 시각 호출의 1만 보인다: `calls`를 본다), `d0/alerts.log`에 새 줄 없음. 정산 엔드포인트의 429는 기존 규칙대로 Binance D0 작업 전체를 식힌다. **되돌리기:** `$U disable --now qr-d0-binance-mark-klines-1m.timer qr-d0-binance-funding-settled.timer`(기존 수집은 그대로, 받은 파일은 지우지 않는다; 그러면 모의매매의 청산·펀딩은 `liq_unevaluated` / `funding_missing`으로 드러난다).
- **모의매매에서 바뀐 것.** 장부는 프로세스가 다음에 열 때 마이그레이션 0004가 적용된다(`stop_state`에 열 둘, `fill.liquidated`, 표 `funding_payment`). 매 tick, 결정보다 먼저: (1) 청산가가 있는 포지션마다 진입 결정 뒤의 마크 1분봉을 읽어, 건드렸으면 **장부에서** 청산가에 닫고(수수료 0.5 %, `fill.liquidated = 1`, 그 종목의 열린 주문 취소; 한 트랜잭션이라 도중에 멈추면 아무것도 남지 않고 다음 tick이 청산한다) 그 방향을 차단한다; (2) 아직 적지 않은 정산마다 그 시각의 수량으로 펀딩 현금흐름을 적는다. 자기자본(주문 크기)과 손실 한도의 실현 손익에 펀딩이 들어간다. `stop_state`는 이제 손절 없는 전략에도 있다(청산가와 차단).
- **요약의 새 필드(전략별).** `liquidations`(그 tick에 청산된 종목; 로그 `paper.liquidation` error: **가상의 체결이다**, 손익 보고에서 `fill.liquidated`로 나눠 읽는다), `liq_unplaced`(청산가를 두지 못한 보유 종목: 진입 결정 행이 창에 없거나 그 행의 비중이 0이다. 결정하는 tick마다 실린다. 그 포지션은 청산 판정을 받지 않는다), `liq_unevaluated`(보유 중인데 가장 새 마크 분이 130분보다 오래됨: D0의 마크 작업을 본다. 그 동안 청산은 꺼져 있다), `funding`(그 tick에 적은 금액의 합, 받으면 +), `funding_unpriced`(정산 기록은 있는데 그 분의 마크 봉도 기록의 `markPrice`도 없어 적지 못함: 마크 분이 오면 적힌다), `funding_missing`(10시간 넘게 든 종목에 그 동안의 정산 기록이 없음: D0의 정산 작업을 본다. 정산이 실제로 없던 것과 구별하지 못한다), `funding_waiting`(정산 기록은 있는데 그 전략·종목에 정산 시각 이전에 결정된 주문이 아직 열려 있어 적지 않음: 그 주문의 체결이 과거 시각으로 적히므로 정산 시각의 수량을 아직 모른다. 주문이 체결되거나 취소되면 적힌다; 여러 tick에 남으면 호가 수집을 본다), `funding_lapsing`(기다리거나 가격이 없는 정산이 정산 시각에서 6일을 넘김; 로그 `paper.funding_lapsing` error. **하루 안에 원인을 풀지 않으면 그 정산은 7일 창 밖으로 나가 영영 적히지 않는다**: 호가 수집(열린 주문이 정산되지 않는 이유)과 마크 수집을 본다). **`blocked`의 뜻이 넓어졌다**: 손절 없는 전략에도 나오고, 청산으로 막힌 방향도 싣는다(§45의 경로로 풀린다).
- **상태를 보는 법(읽기 전용, 실제 장부는 사용자만 연다).** `select symbol, side, liq_price, liq_evaluated_ns from stop_state where spec_hash = ?`; `select * from funding_payment where spec_hash = ? order by event_ns`; 청산 체결은 `select * from fill where liquidated = 1`.
- **백테스트와 다른 점(ADR-093의 남는 차이 10개).** 청산은 그 분이 수집된 뒤의 tick에 적힌다(최대 한 시간 남짓 늦고, 그 사이의 정산은 부과된다). 청산가는 실제 체결 평균과 진입 결정의 목표 비중으로 정한다. 마크 분이 없을 때의 펀딩 가격은 정산 기록의 값이다. 일별 수익(모니터)과 건강 점검에는 펀딩이 아직 없다(`tradepath4`). 7일 넘게 쉰 뒤에는 그 전의 정산을 적지 않는다.

## 47. 자료 대장과 공개 자료 받기, 새 패널 열 (2026-12-30, task `srcloop1b`, ADR-094 초안)

- **대장(읽기 전용, 파일 이름만 센다).** `runuser -u csh -- env HOME=/home/csh PATH=/home/csh/.local/bin:/usr/bin:/bin DATA_ROOT=/home/csh/dev/qr-data uv run python tools/source_inventory.py --root /home/csh/dev/qr-data --write` → `run/source-inventory/rows-<UTC>.jsonl`(이전 결과를 덮어쓰지 않는다). 데이터셋마다 달 수, 처음·끝, 종목, w1 / w2 / 사이 / 뒤의 달 수. **카탈로그에 등록돼 있다는 것은 파일이 있다는 뜻이 아니다**: 새 자료를 쓰는 계획은 대장부터 낸다.
- **받기.** `tools/fetch_external.py --sources <이름들>`(csh로, `DATA_ROOT` 지정). 월 단위로 이어받는다(`run/external-fetched.json`). 418 / 429면 전체가 멈춘다: 다시 시작하지 않고 보고한다. 주기적인 받기는 2026-12-31부터 유닛 `qr-external-fetch`가 한다(§50): 손으로 받을 때는 그 유닛이 돌지 않는 것을 먼저 확인한다(도구에 잠금이 없고 같은 상태 파일을 쓴다; 겹쳤을 때의 동작은 미확인). **`--sources`는 필수다**(2027-01-02부터 기본값이 없다, task `vintage`). 전체 이력 소스 다섯(`defillama`·`fng`·`coinmetrics`·`dvol`·`deribit-funding`)은 2027-01-02부터 다시 받는다: 연구가 읽는 판이 고정되기 때문이다(§53). 아래의 `qr-srcloop-fetch`는 srcloop1b 때의 일회성 유닛이고 재부팅 때 사라졌다. 그때의 긴 받기는 csh 사용자 유닛으로 했다(`/home/csh/dev/srcloop-fetch.sh`, 유닛 `qr-srcloop-fetch`, 로그 `run/srcloop-fetch/`; 저장소 밖). 상태: `runuser -u csh -- env XDG_RUNTIME_DIR=/run/user/1000 HOME=/home/csh systemctl --user is-active qr-srcloop-fetch`. 받는 동안 `bulk/external.py`는 고치지 않는다(소스마다 새 프로세스가 뜬다). 받는 일은 보류 구간의 달도 받지만, 연구 역할은 연구 창의 월만 연다.
- **받은 것(2026-12-30).** 1차: `alternative.fng_1d`, `coinmetrics.asset_1d`, `deribit.dvol_1h`, `deribit.funding_1h`, `deribit.index_1h`(모두 두 창에 걸친다; DVOL은 2021-03부터). 2차: `coinbase.candles_1m`, `bybit.trading_flow_1m`(두 창에 걸친다), `deribit.trades_flow_1h`(2024-11-21부터만, w1 없음: 패널에서 뺐다, F-041, §50). 기록 `docs/measurements/2026-12-30-source-fetch.md`.
- **패널의 새 열.** 목록과 규칙은 `docs/measurements/2026-12-30-source-columns.md`. 시장 수준(`MARKET_DATASETS`): 결정 시각만으로 뒤로 as-of, 일 자료는 하루, 시간 자료는 두 시간보다 오래되면 null. 종목별(`SYMBOL_DATASETS`): 결정의 자기 봉으로 모은다(종가는 마지막 저장된 분, 흐름은 합), 봉에 분이 없거나 아직 알려지지 않았으면 null, 앞 봉을 끌어오지 않는다. 패널에 붙이려면 `load_panel(..., datasets=(...))`에 그 데이터셋을 넣는다. 전략에서는 열 이름이 곧 데이터 연산자다(`{"op": "fng"}`); 입력 규칙은 `missing_inputs(family, panel, also=("fng",))`로 같은 0.8에 본다.
- **주의.** `backtest/panel.py`·`panel_store.py`·`data/access.py`·`data/lake.py`를 고치면 shard 키가 모두 바뀐다(`_source_hash`): 기존 shard는 필요할 때 다시 만들어진다(1d 576개 포함). 값을 수익과 견주어 보는 일은 등록된 측정·캠페인 밖에서는 하지 않는다. 새 열을 읽는 전략은 모의매매에서 `unsupported`다.

## 48. 정보원 카드와 카드별 하네스 시험 (2026-12-30, task `srcloop2`, ADR-094 보강 1)
- **카드 목록**: `docs/source-cards/2026-12-30-cards-r1.json`(기계가 읽는 목록, 순서 = 여는 순서)과 같은 이름의 `.md`(설명). 코드와의 대조는 `search/source_cards.py` `problems`(열 ↔ 데이터 연산자, 계열 ↔ 공간·자료 요구·틀의 변환·부호, 씨앗 101..112). 카드를 고친 뒤에는 `uv run pytest -q tests/search/test_source_cards.py`. 고정 뒤에는 문구 정정만: 부호·열·변환·순서를 바꾸려면 새 목록(`cards-r2`)을 쓴다.
- **열린 카드 셋**: `fng`(`fng_beta`), `dfund`(`dfund_beta`), `onchain`(`onchain_beta`). 모두 v5 1d 공간이고 `ALL_FAMILIES` 밖이라 캠페인은 뽑지 않는다. **막힌 카드 셋**: `dvol`(w1에 22 / 36개월), `cm_basis`(50개 계약 자신의 w1 달 수 평균 15.4 / 36), `um_flow`(5개 계약). 입력 규칙 0.8과 그 분모는 바꾸지 않았다. 종목별 틀(`symbol_tilt`)의 계열은 없다.
- **시험 실행**(등록 아님, 판정 없음; csh로, 카드 하나씩 차례로, 다른 시험·측정·게이트와 동시에 돌리지 않는다):
  `runuser -u csh -- env HOME=/home/csh PATH=/home/csh/.local/bin:/usr/bin:/bin DATA_ROOT=/home/csh/dev/qr-data uv run python tools/measure_source.py --card <id> --trial --root /home/csh/dev/qr-data setup --draws 256 --iters 20 --zero-draws 4000`, 이어서 `... signal --condition z4|z6 [--limit N]`, `... null --kind neutral|bootstrap [--limit N]`. 상태는 `qr-data/run/source-trial-<id>/`(setup은 덮어쓰지 않는다: 다시 하려면 폴더를 사용자가 치운다). 시험은 seed 9만(56..92와 101..112는 거부). 2026-12-30의 기록: `docs/measurements/2026-12-30-source-cards-trials.md`(세 카드 모두 적합, 묶음당 8~9.5초, setup 8분, 메모리 약 350 MB).
- **`--trial` 없는 호출은 모두 exit 3**이다(`--report` 포함): 어느 카드도 등록되지 않았다(`validator/source_recovery.py` `SPECS`가 모두 None). 등록 경로(등록 문서와 setup 파일의 sha 고정, 고정 작업 폴더, 보고)는 이 도구에 **아직 없다**: 카드의 등록 계획(`srcloop2b`)이 더한다.
- **읽는 법**: 하네스의 합성 계열은 실제 정보원을 본뜬 것이 아니다. 카드의 열 이름으로 보여 줄 뿐이라, 틀이 같은 카드(`fng`, `onchain`: 변화, +1)는 ⑤와 같은 것을 잰다. 하네스 바닥은 "이 틀과 격자가 심은 신호를 찾는가"이지 실제 자료에 신호가 있다는 증거가 아니다.

## 49. 정보원 카드의 등록 측정 (2026-12-30, task `srcloop2b`, ADR-094 보강 2·3)

- **등록**: 문서 `docs/measurements/2026-12-31-source-cards-registration.md`(세 카드 `fng`, `dfund`, `onchain`을 한 장으로). 도구 `tools/measure_source.py`가 그 문서의 sha256(`REGISTRATION_SHA256`)과 카드별 setup 파일(`qr-data/run/source-<카드>.setup.json`, `SETUP_SHA256`)을 고정한다. §48의 "`--trial` 없는 호출은 모두 exit 3, `SPECS`가 모두 None, 등록 경로는 아직 없다"는 이 절 이전의 상태다.
- **어디서 도는가**: 등록 커밋의 고정 작업 트리 `/home/csh/dev/auto/code-src1`에서만, csh로, 항상 `--root /home/csh/dev/qr-data`. 다른 커밋·고친 트리에서는 시작 점검이 거부한다(exit 3). 점검만: `uv run python tools/measure_source.py --card <id> --root /home/csh/dev/qr-data --check-only`.
- **실행**: csh 사용자 유닛 `qr-src-measure`(스크립트 `/home/csh/dev/src-measure.sh`, 저장소 밖). 카드 `fng` → `dfund` → `onchain`, 카드 안에서는 z4 → z6 → neutral → bootstrap. 카드당 1,969배치 약 4.3시간, 셋 약 13시간(추정). 여유 메모리 정지(exit 3)면 10분 뒤 다시 부르고, 새 행 없는 exit 3이 6번이면 멈추고, 24시간에 멈춘다. 끊기면 아래 "재부팅 뒤"의 확인을 하고 같은 `SRC_START`로 유닛을 다시 시작한다(끝난 키는 건너뛴다).
  - 시작: `runuser -u csh -- env XDG_RUNTIME_DIR=/run/user/1000 HOME=/home/csh systemd-run --user --unit qr-src-measure --setenv=PATH=/home/csh/.local/bin:/usr/bin:/bin /home/csh/dev/src-measure.sh` (`--setenv=PATH=...`이 없으면 유닛에 `uv`가 없어 exit 127로 곧바로 끝난다: 2026-12-30의 첫 시작이 그랬다)
  - 상태: `runuser -u csh -- env XDG_RUNTIME_DIR=/run/user/1000 HOME=/home/csh systemctl --user status qr-src-measure`, 진행 기록 `qr-data/run/source-runner-progress.txt`(부분 이름과 줄 수만).
- **측정 중**: 게이트, 다른 측정, 캠페인, 저장소 편집을 하지 않는다. `--report` 전에는 줄 수와 행의 `key`·`seconds`·`peak_mb`·`free_mb`만 읽고, `run/source-<카드>/stdout-*.log`와 행의 후보·판정·오라클 필드는 읽지 않는다.
- **판정**: 세 카드가 모두 끝난 뒤 카드마다 `uv run python tools/measure_source.py --card <id> --root /home/csh/dev/qr-data --report`(보고는 `run/source-<카드>/report.md`). 숫자는 `result-verifier`가 행에서 다시 센다. 통과한 카드는 "열 수 있는 정보원"일 뿐이고, 실제 자료의 신호나 카드 사이의 독립된 증거가 아니다. 탈락한 카드는 다시 재지 않는다.
- **등록 setup은 다시 적합하지 않는다**: `--registered-setup`은 카드마다 한 번이었고 파일은 덮어쓰지 않는다.
- **재부팅 뒤**: `systemd-run`의 임시 유닛은 재부팅하면 사라진다. 행 파일이 온전한지(깨진 줄·중복 키·NUL 바이트 없음, 줄 수와 `key`만 읽는다), setup 파일의 sha256과 고정 트리의 HEAD가 그대로인지, `--check-only`가 통과하는지 확인한 뒤 같은 명령에 `--setenv=SRC_START=<진행 파일의 마지막 "runner start" 줄의 값>`을 더해 다시 시작한다(24시간 한도가 처음 시작 기준으로 남는다). 2026-12-31 02:12에 이렇게 한 번 했다.
- **끝남 (2026-12-31 13:07 KST)**: 세 카드 모두 "시험 가능한 정보원: 예"(`docs/measurements/2026-12-31-source-cards-verdict.md`, ADR-094 보강 3). 이 측정은 다시 돌리지 않는다.

## 50. 벌크·외부 받기의 리눅스 유닛 (2026-12-31, task `bulkport`)

- **유닛 넷**(`deploy/systemd/`, csh의 사용자 유닛, 모두 oneshot·`Nice=10`·타이머 `Persistent=true`): `qr-bulk-universe`(매달 3~28일 04:30, 이번 달(UTC) 파일이 이미 있으면 건너뛴다: 3일에 건너뛰거나 실패한 달을 다음 날이 메운다; `tools/bulk_universe.py`: `bulk/universe-<UTC 날짜>.json`만 쓴다. **받기 목록일 뿐 카탈로그의 유니버스는 건드리지 않는다**), `qr-bulk-download`(매일 05:10, `tools/bulk_download.py`를 가장 새 유니버스 파일로), `qr-data-queue`(매시 42분, `tools/run_data_queue.py --max-hours 2`), `qr-external-fetch`(매일 06:20, `tools/fetch_external.py --sources fng coinmetrics dvol deribit-funding defillama coinbase bybit deribit-trades`, 이어서 `ExecStartPost`로 `tools/research_vintage.py --root … --write`(§53): 전체 이력 다섯이 먼저, 오래 걸리는 Deribit 체결이 마지막이다; Coinalyze는 키 파일이 필요해 넣지 않았다).
- **저장소의 `.venv`에서 돈다**(주간 리뷰 유닛과 같다). 그래서 `ExecCondition`이 `git diff --quiet HEAD -- src tools pyproject.toml uv.lock`을 본다: **실행되는 코드**에 커밋하지 않은 변경이 있으면 그 회차는 **건너뛴다**(exit 1, 실패가 아니다; 문서만 고친 상태는 막지 않는다). 코드를 오래 고치는 동안에는 받기가 쉰다는 뜻이다. git 자체가 답하지 못하면(저장소 소유자가 바뀜, 저장소가 아님 등 0·1 이외의 종료) 255로 바꿔 유닛이 **실패**로 보이게 했다: 조용히 계속 쉬는 일을 막는다. 건너뛴 회차는 `systemctl --user status <유닛>`과 저널에서 본다: `Skipped due to 'exec-condition'`으로 끝나고 실패 표시는 없다(2026-12-31 확인).
- **겹치지 않는다**: `qr-bulk-download`와 `qr-data-queue`는 `flock -n -E 0 <data root>/run/bulk-units.lock` 뒤에서 돈다. 잠금을 못 잡은 쪽은 exit 0으로 곧바로 끝나고 다음 회차에 다시 온다.
- **종료 코드**: 벌크 도구의 3(자원 가드가 멈춤)과 2(이미 도는 중)는 결과로 친다(`SuccessExitStatus`). 1(오류)과 4(실패한 파일)는 실패로 남는다. 외부 받기는 원천 하나가 실패하거나 418 / 429를 받으면 exit 1이고 유닛이 실패로 보인다: `systemctl --user --failed`로 본 뒤 **원인을 보고 다시 시작한다**(418 / 429면 바로 다시 시작하지 않는다; 다음 날 회차가 빠진 달을 잇는다).
- **상태**: 2026-12-31 14:41 KST에 설치했고 타이머 넷이 enable 돼 있다(기록 `docs/measurements/2026-12-31-bulkport.md` 2절). 시작 제한 시간은 유니버스 3시간, 벌크 받기 12시간, 자료 대기열 4시간, 외부 받기 20시간이다. 되돌리기는 §35의 되돌리기 1번에 같이 있다.
- **메모리**: 벌크 도구 둘은 자원 가드를 거친다(프로세스 1,024 MB, 여유 RAM 1,536 MB). 외부 받기에는 가드가 없어서 그 유닛만 `OOMScoreAdjust=500`(메모리가 모자라면 수집기보다 먼저 죽는다)·`MemoryMax=5G`·`MemorySwapMax=0`이다. 한도에 걸리면 유닛이 **실패**로 보인다(`Result=oom-kill`, 저널과 커널 로그에 oom-kill). **실제로 한 번 걸렸다(2027-01-01 09:14, F-037)**: 수집기는 영향이 없었다(의도한 대로 이 유닛만 죽었다). 원인은 하루 파일의 크기가 아니었다(하루는 최대 0.8~1.6 GB였다): 도구가 Bybit의 하루 압축 파일을 통째로 받아 들었고 그 덩어리가 전체 GC가 돌 때까지 풀리지 않아 **받은 날마다 파일 하나씩** 쌓였다(같은 날을 40번 받으면 날마다 약 90 MB씩 늘어 33번째에 3 GB에 닿았다; 2026-12-31에 잰 4,463 MB도 이 누적이다). Deribit은 한 달의 체결을 전부 든 뒤에야 시간 단위로 줄였다(한 달에 2.96 GB). 2027-01-01에 둘 다 **받으면서 나눠** 처리하게 고쳤다(`bulk/flow.py` `bybit_flow_from_stream`, `bulk/external.py` `fetch_bybit_day`·`fetch_deribit_hours`): 같은 날 40번이 167~185 MB로 평평하고, 가장 큰 날(압축 311 MB)도 최대 212 MB다. 한도는 안전망으로 남긴다(올리지 않는다). 다시 걸리면 원인부터 찾는다: `bybit`을 유닛에서 빼고, csh로 `systemd-run --user --scope -p MemoryMax=3G -p MemorySwapMax=0` 안에서 같은 날을 여러 번 받으며 상주 메모리가 날마다 느는지 본다. 외부 받기가 도는 동안 여유 RAM이 모자라면 벌크 쪽이 exit 3으로 쉴 수 있다(다음 회차가 잇는다). 등록 측정을 돌릴 때는 외부 받기를 멈춘다(`systemctl --user stop qr-external-fetch.service`, 달 단위로 이어받는다: 받던 달은 처음부터 다시 받는다; 멈춘 뒤의 실패 표시는 `reset-failed`). 게이트는 같이 돌려도 된다(2027-01-01에 세 번 그렇게 돌렸다).
- **2027-01-02부터(task `vintage`, ADR-097, §53) 이 유닛은 전체 이력 소스 다섯(`fng`·`coinmetrics`·`dvol`·`deribit-funding`·`defillama`)도 다시 받고, 수집 뒤에 `ExecStartPost`로 `tools/research_vintage.py --write`를 불러 다 받은 달의 판을 고정한다. 읽는 쪽은 고정된 달을 그 판으로만 읽으므로 새 판이 쓰여도 연구가 읽는 값은 바뀌지 않는다. 아래는 그 전(2026-12-31 ~ 2027-01-02)의 상태와 이유다.** 그때 이 유닛은 `coinbase`·`deribit-trades`·`bybit`만 받았다(끝난 달을 `run/external-fetched.json`으로 건너뛰는 셋; `bybit`은 2027-01-01 하루 동안 빠져 있었다, F-037). `defillama`·`fng`·`coinmetrics`·`dvol`·`deribit-funding`은 매 회차 전체 이력을 다시 받고 `write_monthly`에 닫힌 달 보호가 없어서 뺐다(넷은 2026-12-31에 2026-12 폴더만 건드렸지만 같은 경로다). 다섯 모두 같은 조건으로만 되돌리기로 했고, 그 전에는 손으로도 돌리지 않았다. `run/external-fetched.json`이 없어지거나 깨지면 남은 원천도 모든 달을 다시 받는다: 그 파일을 지우지 않는다. DefiLlama에서 생긴 일(2026-12-31, F-036): 원천이 과거 날짜의 값을 고쳐 내서, 매일 받으면 `write_monthly`가 연구 창 안의 달에도 새 판을 쓰고 읽기는 가장 새 판을 쓴다(그날 두 회차가 `ALL`의 w1 2개 달·w2 12개 달에 새 판을 썼다; 지우지 않았다). 연구가 읽을 판을 고정하고 닫힌 달을 다시 쓰지 않는 규칙이 생긴 뒤에만 다섯을 목록에 되돌리기로 했다. 손으로 그 다섯 중 하나를 `--sources`에 적어 돌려도 같은 일이 생길 수 있어 그 전에는 돌리지 않았다. 2027-01-02에 판 고정만으로 되돌렸다: 닫힌 달을 다시 쓰지 않는 규칙은 만들지 않았다(§53, ADR-097). `run/external-fetched.json`은 이제 고정 자격의 유일한 근거이기도 하다(`bulk/external.py` `pin_eligible`).
- **원천의 파일 형식이 바뀌면(F-038, 2027-01-01)**: Bybit 체결 파일은 2025-04-16부터 끝에 `RPI` 열이 붙는다. `parse_bybit_chunk`는 열 10개·11개와 아는 머리줄 두 가지만 받고, 그 밖의 배치는 거부한다(추측해 읽지 않는다). 거부된 날은 그 달 전체를 버리고 원천이 조용히 끝나므로, Bybit의 키가 같은 달에 머물면 그 달의 날을 하나씩 불러 본다(`fetch_bybit_day`; 머리줄 한 줄만 읽어 열을 확인한다). 새 열을 받아들이는 것은 코드 변경과 리뷰를 거친다. `RPI` 열이 생긴 날 앞뒤 30일을 견준 감사에서 2배를 넘는 변화는 없었다(작은 변화는 이 비교로 알 수 없다; `docs/measurements/2027-01-02-source-audit.md` 1.4절).
- **받기의 남은 약점(2027-01-01, 고치지 않음, 계획 ④에 제안)**: Bybit은 달을 쓴 뒤에만 그 달의 날들을 기록하므로 도중에 멈춘 달은 처음부터 다시 받는다. Deribit 체결은 한 달이 요청 수천 번(50~90분 이상)인데 재시도가 없어서 요청 하나가 실패하면 그 달과 그 회차의 `deribit-trades` 전체(뒤의 자산 포함)가 끝난다. 도구는 결과를 끝에 한 번만 찍으므로 도중에 죽은 회차는 로그에 아무것도 남기지 않는다. 진행은 `run/external-fetched.json`의 키와 lake의 파일 시각으로 본다. lake의 `deribit.trades_flow_1h`는 2024-11-21부터만 있다: Deribit이 2026-12-10부터 공개 이력을 최근 2년으로 줄였고 나중에 아예 끊는다고 공지했다(F-041, 기록 `docs/measurements/2027-01-02-source-audit.md` 4절). 그 앞 58개 달은 빈 응답인데 받은 것으로 기록돼 있고, 2024-11은 열흘뿐이다. 이 자료의 열은 패널에 없다.
- **설치와 켜기**(csh로): `tools/install_systemd_units.sh --apply`(복사와 daemon-reload만, 아무것도 켜지 않는다) → `systemctl --user enable --now qr-bulk-universe.timer qr-bulk-download.timer qr-data-queue.timer qr-external-fetch.timer`. 한 번 손으로: `systemctl --user start --no-block qr-data-queue.service`. root에서는 앞에 `runuser -u csh -- env XDG_RUNTIME_DIR=/run/user/1000 HOME=/home/csh`를 붙인다.
- **보는 곳**: `systemctl --user list-timers 'qr-*'`, 로그 `qr-data/logs/bulk-download.log`·`data-queue.log`·`external-fetch.log`, 상태 `run/bulk.progress.json`·`run/bulk-extras.progress.json`·`run/data-queue-state.json`·`run/external-fetched.json`.
- **`tools/bulk_universe.py`**: `--root`(없으면 `DATA_ROOT`, 그것도 없으면 플랫폼 기본값) 아래에 쓴다. 예전에는 리눅스에서 저장소 안의 `C:/dev/qr-data/bulk`에 썼다. 새 유니버스 파일이 생기면 완료 표시(`bulk/complete-<파일 이름>.json`)가 새 이름을 기다리므로 다음 회차가 카탈로그에 없는 것(새 달)만 받는다.
- **디스크**: 벌크 가드는 여유 50 GB 아래에서 멈춘다(`bulk/guard.py`). 2026-12-31의 여유는 64.6 GB이고 수집기가 매일 쓴다(`docs/measurements/2026-12-31-bulkport.md` 1절): 가드에서 멈추기 시작하면 공간을 만드는 것은 사용자 결정이다.

## 51. 유니버스 v3의 갱신 (2027-01-01, task `univ3`, ADR-095)

모두 csh로, `--root /home/csh/dev/qr-data`. 플래그 없이는 전부 dry run이다. 기록: `docs/measurements/2027-01-01-universe-v3.md`.

1. 새 달의 유니버스 파일이 있어야 한다(`qr-bulk-universe`가 매달 3 ~ 28일에 `bulk/universe-<date>.json`을 쓴다: §50).
2. `uv run python tools/universe_v3.py --root ... daily --write`: 기준일은 기본이 오늘 - 2일(바탕의 마지막 달 말일을
   넘지 않는다). 앞 날짜 파일이 정한 날은 다시 받지 않는다. 종료 코드 3 "not published" = 기준일 파일이 아직
   원천에 없다: 같은 `--as-of`로 나중에 다시 돌리거나 파일을 지우고 더 이른 날을 고른다(쓴 것을 손으로 고치지
   않는다). 종료 코드 4 = 원천이 418 / 429로 거부: 그 회차는 끝, 나중에 **그 회차의 기준일을 `--as-of`로 적어**
   이어받는다(기본 기준일은 날마다 달라지고, 미완성 파일이 있으면 다른 기준일은 종료 코드 3 "is not complete"로
   거부된다).
3. `... spans --write`: 무엇이 잘리는지 개수로 본다(`run/universe-v3/spans-<date>.json`). 꼬리 첫 달의 교체가 평소
   (월 20 ~ 40종목)를 크게 벗어나거나 잘린 양이 설명되지 않으면 올리지 않고 원인을 찾는다.
4. `... load-catalog`(복사본에서) → `... load-catalog --apply --backup /home/csh/dev/qr-backup/catalog/catalog-before-universe-v3-<date>.db`.
   모두 종료 코드 3이고 아무것도 쓰지 않는다: "the past of a rule cannot change" = 날짜 파일이나 유니버스 파일이
   달라져 앞 올리기의 기준 시각 이전의 구성원이 바뀌었다(날짜 파일을 지우고 다시 만든 경우 등); "are not the rows
   run/universe-v3-loaded.json recorded" / "no record of the load" / "the catalog has no v3 rows" = 적재 기록
   (`run/universe-v3-loaded.json`)과 카탈로그가 어긋났다(손으로 고친 행, 되돌린 복사본). 기록 파일을 손으로 고치지
   않는다: 원인을 찾고, 필요하면 5번으로 되돌린다. 종료 코드 1 = 제외 목록이 코드에 고정되지 않았다.
5. 되돌리기: v3 행만 지우고(`delete from universe_membership where rule_version = 'binance.um.pit_top100.v3'`) 적재
   기록을 치우거나, 올리기 전의 복사본으로 카탈로그를 바꾼다(수집기를 멈추고). v1 / v2 행은 올리기가 건드리지
   않는다(도구가 전후를 대조한다).
6. 새 비크립토 상품이 상위 100에 들어오면 제외 목록이 낡는다: 목록을 바꾸는 것은 새 규칙 버전이다(ADR-095 결정 2).
   `... exclusions`(dry run)의 `added`는 v2 목록(263개)에 없는 항목 수라서 지금 목록 그대로면 18이다: 18보다
   크면(`exclusions`가 281보다 크면) 보고한다. `sha256`은 스냅샷 이름이 목록에 들어가 새 스냅샷에서는 늘 다르므로
   기준이 아니다. `--write`는 내용이 다르면 종료 코드 1로 거부한다.
7. 읽는 쪽: `tools/run_campaign.py --universe v3`(카탈로그의 v3 행이 고정한 과거 해시·적재 기록과 같아야 시작; `univ3b`부터 후보가 validator에
   제출된다), 자료 도구 다섯(`audit_values`, `count_dead_bars`, `reconcile_missing_months`,
   `source_inventory`, `measure_dead_exposure`)의 `--rule v3`(기본 v2; v3의 기록은 `run/<이름>-v3/`에 따로; §38 / §40 /
   §47의 명령에 그대로 붙인다). `export_universe_symbols`는 `univ3b`부터 기본이 v3이고 수집기의 파일을 쓴다(§52).
   validator와 모의매매도 `univ3b`(2027-01-02, ADR-096)부터 v3다: v3 캠페인의 후보만 제출된다.
8. v3 캠페인을 돌릴 유닛은 없다: Windows의 `tools/register_campaign_task.ps1`은 `-Universe`에 v1 / v2만 받고
   리눅스용 캠페인 유닛은 아직 없다(v6 등록 때의 일).
9. `--as-of`는 유니버스 파일의 마지막 달 말일을 넘을 수 없다(종료 코드 3 "wait for the next month's universe
   report"; 2027-01-02부터). 넘겨 올리면 마지막 달의 구성원이 다음 달 날짜까지 "정해진 과거"가 되어, 다음 달
   파일로 하는 갱신이 모두 "the past of a rule cannot change"로 거부된다(전체 리뷰가 재현한 결함).
10. `load-catalog --apply`가 카탈로그를 바꾼 직후(적재 기록을 쓰기 전)에 죽으면 행과 기록이 어긋나 4번의
   메시지로 멈춘다: 적재 직전의 복사본(`--backup`)으로 카탈로그를 되돌리고 다시 올린다.
11. 열린 구성원의 마지막 봉이 기준일 전날이고 그 뒤로 원천에 파일이 끝내 올라오지 않으면 그 기준일의 `daily`는
   언제 돌려도 "not published"(종료 코드 3)다: 2번대로 미완성 파일을 지우고 더 이른 기준일을 쓴다. 무인 갱신
   (⑥)에서는 이 경우의 규칙을 따로 정해야 한다(새 결정).

## 52. validator와 모의매매의 유니버스 v3 (2027-01-02, task `univ3b`, ADR-096)

기록: `docs/measurements/2027-01-02-univ3b.md`. §27(c3 때의 v2 절차: `v2_catalog_problem`, "catalog has no ...v2 rows")은
v1 / v2 캠페인에 그대로이고, **validator의 시작 검사는 이제 v3다**. 모든 명령은 csh로, `--root /home/csh/dev/qr-data`.

1. **검사만**: `uv run python tools/run_validator.py --root /home/csh/dev/qr-data --check-universe`. 종료 코드 0이면
   `{"universe": "v3", "rule", "exclusions_sha256", "past_rows_sha256", "rows"}` 한 줄. validator.db와 research.db는
   열지 않는다. 보정표를 먼저 읽고(없으면 3) `run/validator.lock`을 잡는다(다른 validator가 돌면 2).
2. **종료 코드 3의 메시지와 할 일**(validator·`run_campaign.py --universe v3`·모의매매가 같은 검사를 쓴다):
   - `no readable record of a v3 load` / `... is not a load record` / `... was not written under the pinned v3
     exclusion list` / `catalog has no ...v3 rows` / `catalog holds ...v3 rows the last load did not write`
     (모의매매는 `the v3 load record cannot be read again` / `... is no record any more`도): §51의 4번과 같다
     (적재 기록·목록·행이 서로 어긋남). 꼬리를 다시 올리거나 복사본으로 되돌린다.
   - `... rows before the first load's horizon are not the pinned ones`: 2027-01-01 이전의 행이 코드의 `V3_PAST_SHA256`과 다르다. 갱신으로는
     생길 수 없는 상태다(적재기가 과거의 변경을 거부한다): `qr-backup/catalog/`의 복사본으로 카탈로그를 되돌린다.
     상수를 고치지 않는다(고치는 것은 새 규칙 버전의 결정이다).
   - `... name an instrument that is not a binance instrument`: v3 종목의 `venue`가 바뀌었다. 같은 복구.
   - `request <id> was searched on <v>, the validator judges on v3`: 대기 중인 요청이 v3에서 찾은 것이 아니다. 승인 틀을 찍기 전에
     멈추고 그런 요청을 모두 이름 댄다. **그 요청이 남아 있는 한 v3 요청도 판정되지 않는다**; 치우는 도구는 없다:
     사용자에게 보고한다(ADR-096 한계 iv).
   - `the v3 rows changed during the run`: 판정 도중에 행이 바뀌었다. 그 회차는 거기서 멈춘다. 멈춘 요청은 등록만
     된 상태(판정 없음, 질의 소비 없음)이므로 행을 바로잡은 뒤 `retry_registered`가 든 승인으로 다시 돌린다(§27.4).
   - `tools/submit_candidates.py`의 `... the validator judges on v3 members only, candidates are not submitted`: v1 / v2 캠페인의 후보는 제출하지 않는다.
3. **종목 파일**: `tools/export_universe_symbols.py --root ...`(dry run: 종목 수와 `as_of_month`) → `--write`.
   기본 규칙이 v3이고 수집기의 파일 `run/universe-symbols.json`을 쓴다. `--rule v2`는 `run/universe-symbols-v2.json`
   (아무 수집기도 읽지 않는다; 2027-01-02에 바꾸기 전의 파일이 그 이름으로 남아 있다). **v3를 갱신한 뒤(§51)에는
   이 도구를 다시 돌린다**: D0는 다음 회차부터, T0는 하루 한 번의 갱신에서 읽는다. 되돌리기: `universe-symbols-v2.json`을
   `universe-symbols.json`으로 복사(그러면 모의매매는 `universe_symbols_mismatch`로 새 결정을 멈춘다).
4. **모의매매 tick 요약의 새 필드**: 보류 이유가 요약의 키로 직접 실린다(아래 셋, 값은 문장; 같은 내용이 로그
   `paper.universe_hold`에 error로 남는다)와 `universe_held`(새 결정을 하지 않은 전략). 승인된 전략도 보유도 없는
   tick은 이 검사 전에 끝나므로 키가 없다고 유니버스가 정상이라는 뜻은 아니다. 보류 중인 tick에는 `capital_each`가
   실리지 않는다.
   - `universe_stale`: v3 적재의 기준일이 지난달 말일보다 앞이다(매달 10일까지는 전전달 말일도 허용). §51대로 v3를
     갱신하고 3번을 돌린다. 갱신하지 않으면 **매달 11일부터 새 결정이 멈춘다**.
   - `universe_symbols_mismatch`: 종목 파일이 v3의 것이 아니다(없음·읽을 수 없음·다른 규칙). 3번.
   - `universe_invalid`: 2번의 검사 실패. 이때만 손절·죽은 봉·이탈 종목의 청산까지 멈춘다(구성원을 믿을 수 없다).
     청산(강제 청산가)과 펀딩 기록은 계속 돈다.
   - 앞의 둘 동안에는 보유 포지션의 손절·죽은 봉·유니버스를 떠난 종목의 청산이 그대로 나간다.
   - `unsupported`의 `universe:` 사유: 통과한 요청이 v3에서 찾은 것이 아니다. 매매하지 않는다.
5. 종목 파일을 바꾼 뒤에는 D0의 다음 회차를 본다: `journalctl --user -u 'qr-d0@binance-klines-*'`의 `d0.run_done`에서
   `ip_used_1m_max`(한도 120)와 실패 유닛 0(`systemctl --user --failed`). 새로 들어온 종목의 150일 채우기는 10분
   작업이 제 몫 안에서 한다.

## 53. 연구가 읽는 판의 고정 (2027-01-02, task `vintage`, ADR-097)

기록: `docs/measurements/2027-01-02-vintage.md`. 모든 명령은 csh로, `--root /home/csh/dev/qr-data`.

1. **무엇이 고정되는가.** 받은 시각으로 판 이름이 붙는 외부 자료(`write_monthly`가 쓴 것)의 (데이터셋, 종목, 달).
   `run/research-vintage.json`에 있는 달은 언제나 그 판으로 읽힌다. 없는 달은 가장 새 판이다. Binance 벌크는 대상이
   아니다.
2. **보기**: `uv run python tools/research_vintage.py --root /home/csh/dev/qr-data`(dry run). `pinned_before`, `added`,
   `waiting`과 데이터셋별 수(`problems`는 앞의 20개만, 전체 수는 `problem_count`). **고정**: 같은 명령에 `--write`. 종료 코드 0 = 이상 없음, 3 = `problems`.
   매일의 `qr-external-fetch`가 수집 뒤에 `ExecStartPost`로 `--write`를 부른다: 손으로 돌릴 일은 보통 없다.
3. **언제 고정되는가.** 달 단위 소스(coinbase, deribit-trades, bybit; 예외: deribit-trades의 2024-11은 열흘뿐인데 통째로 받은 것으로 적힌다, F-041)는 그 달을 끝난 뒤 하루 지나 통째로 받은 기록이
   생긴 뒤의 첫 고정 실행에서. 전체 이력 소스는 달이 끝나고 7일 뒤의 수집에서(예: 2026-12는 1월 8일 00:00 UTC 뒤에 시작하고 마지막 행도 그 뒤인 수집에서(06:20 KST의 유닛이면 1월 9일 회차부터)). 수집이 `--start` / `--end`로 잘렸거나
   응답이 그 시각까지 오지 않았으면 고정되지 않는다.
4. **종료 코드 3(고정된 파일이 바뀜·없어짐).** 유닛이 실패로 보인다. 기록을 고치거나 지우지 않는다. lake의 그
   파일이 왜 달라졌는지부터 본다(옛 판을 지웠는가, 디스크 오류인가). 사본은 `qr-backup/vintage/`.
   **옛 판 파일을 지우는 정리는 고정된 판을 지우지 않는지 이 기록으로 먼저 확인한다.**
5. **v3 캠페인이 "not pinned yet"으로 거부될 때.** 이름 붙은 (데이터셋, 종목, 달)이 수집 기록에서 왜 자격이 없는지
   본다: 달 단위 소스면 그 달을 통째로 받지 못한 것(수집이 끝나면 풀린다; 받기를 그만둔 상품이면 그 상품을 한 번
   더 받는다), 전체 이력 소스면 그 종목이 더는 수집되지 않는 것. 고정을 손으로 더하는 도구는 없다.
6. **손으로 받을 때.** `fetch_external.py`는 `--sources`가 필수다. 전체 이력 소스를 `--start` / `--end`와 함께 돌리면
   받기는 하지만 고정의 근거(`…|all`)는 남기지 않는다(`--start`를 기본값 `2020-01-01` 그대로 적은 것은 잘린 실행이
   아니다). 기록 파일을 손으로 합치지 않는다: 같은 키가 두 번 나오면 읽는 쪽이 오류를 낸다. 유닛이 도는 중에 손으로 받으면 두 프로세스가 같은 수집
   기록을 잠금 없이 쓴다(2027-01-02에 한 번 그렇게 했다: 문제는 보이지 않았다; 겹치면 키 하나를 잃고 그 달을 다시
   받는다).
7. **되돌리기.** 기록 파일을 치우면 모든 달이 다시 "가장 새 판"이다(2026-12-31 이전의 동작). 유닛에서 다섯 소스를
   빼면 그날의 상태다. 어느 쪽이든 사용자의 결정이다.

## 54. 외부 열의 값 감사 (2027-01-02, task `srcaudit`)

기록 `docs/measurements/2027-01-02-source-audit.md`(0절 = 미리 정한 정의). 읽기 전용이고 개수만 찍는다. csh로 돌린다.

1. 확인만: `.venv/bin/python tools/audit_sources.py --root /home/csh/dev/qr-data`(키의 수와 창 확인).
2. 실행: `--run`(키 4,416개에 약 100초; 상태 `run/source-audit/rows.jsonl`, 끝난 키는 건너뛴다). 읽은 파일의 이름을 행마다
   적으므로 lake의 그 달이 바뀌면 그 키는 미완료가 된다.
   종료 코드 0 = 이번 호출이 끝났다(`--limit`이면 키가 남을 수 있다), 3 = 거부되었거나 읽지 못한 첫 키에서 멈췄다(키와
   오류의 종류만 찍고, 뒤의 키는 읽지 않는다).
3. 보고: `--report`. 0 = 모든 키가 있다, 3 = 미완료이거나 거부되었다. 완료 여부는 이것만 말한다.
   거부(모든 방식): 카탈로그·고정 기록·상태 파일을 읽을 수 없음, 연구 창 밖의 달. 고침의 수는 이웃한 판 쌍의 합이다.
4. 연구 창 밖의 달은 열지 않고 거부한다. 열을 더하면 `data/source_audit.py`의 목록도 함께 고친다(테스트가 묶는다).
