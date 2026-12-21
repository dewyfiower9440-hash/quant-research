---
status: in-progress
task: ssdremove
---

# ssdremove: SSD 온도 감시 장치 제거와 현행 문서 정리

## Context
- 사용자 결정(2026-12-21)
  - SSD 온도는 이 서버에 해당하지 않는다. 관련 문서와 글은 삭제해도 된다.
  - 범위는 "장치 제거 + 현행 문서 정리"로 한다.
  - 과거 기록(ADR, failures, 완료된 계획, progress의 지난 기록)은 지우지 않는다. 폐지 표시 한 줄만 단다.
- 현재 상태
  - 온도 상태를 쓰던 Windows 작업(`tools/ssd_temp_monitor.ps1`, OPS-002)은 리눅스에 없다.
  - 모니터가 `ssd_monitor` warn 경보를 계속 낸다: "SSD state … s old" (`monitor/checks.py:75-78`).
  - 관문 `capture/thermal.py` `heavy_work_allowed`는 상태 파일이 없거나 오래되면 무조건 허용한다(`:59-62`). 따라서 지금은 아무 일도 하지 않는 코드다.
- 목표: 온도 관문과 경보를 없애고, 남은 관문(메모리, 디스크, 램)은 그대로 둔다.
- 비목표
  - dashboard 저장소의 SSD 언급(`tests/test_system.py` 등): 다른 저장소이므로 따로 계획한다.
  - qr-data의 옛 파일(`run/ssd_state.json`, `health/ssd_temp.jsonl`): 지우지 않는다(Windows 시절 기록).
  - D0: thermal을 쓰지 않으므로 바꾸지 않는다.
- 시기
  - 실행은 **E1 측정(P2c 7~10단계)이 끝나고 P2c가 닫힌 뒤**에 시작한다. 이유는 세 가지다.
    1. 측정 중에는 게이트를 돌리지 않는다.
    2. 한 프로젝트에 in-progress 계획은 하나만 둔다.
    3. 수집기 환경 `~/dev/qr-collector-env`가 main 트리를 editable로 가리킨다(`quant_research.pth` → `/home/csh/dev/auto/code/src`). 커밋되지 않은 중간 상태가 수집기 자식 재시작 때 실릴 수 있다.
  - 그때까지 이 파일은 `docs/plans/2026-12-21-ssdremove.md`에 `status: draft`로 둔다. 시작할 때 `status`만 `in-progress`로 바꾼다.

## 변경 범위
- /home/csh/dev/auto/code/docs/plans/2026-12-21-ssdremove.md
- /home/csh/dev/auto/code/src/quant_research/capture/thermal.py
- /home/csh/dev/auto/code/src/quant_research/capture/run.py
- /home/csh/dev/auto/code/src/quant_research/research/guard.py
- /home/csh/dev/auto/code/src/quant_research/monitor/checks.py
- /home/csh/dev/auto/code/src/quant_research/monitor/observe.py
- /home/csh/dev/auto/code/src/quant_research/bulk/download.py
- /home/csh/dev/auto/code/src/quant_research/director/director.py
- /home/csh/dev/auto/code/tools/bulk_download.py
- /home/csh/dev/auto/code/tools/bulk_extras.py
- /home/csh/dev/auto/code/tools/run_backtest.py
- /home/csh/dev/auto/code/tools/upbit_candles_backfill.py
- /home/csh/dev/auto/code/tools/build_panels.py
- /home/csh/dev/auto/code/tools/run_campaign.py
- /home/csh/dev/auto/code/tools/run_search.py
- /home/csh/dev/auto/code/tools/register_bulk_task.ps1
- /home/csh/dev/auto/code/tools/ssd_temp_monitor.ps1
- /home/csh/dev/auto/code/tools/register_ssd_monitor_task.ps1
- /home/csh/dev/auto/code/tests/capture/test_thermal.py
- /home/csh/dev/auto/code/tests/monitor/test_monitor.py
- /home/csh/dev/auto/code/tests/research/test_guard.py
- /home/csh/dev/auto/code/tests/bulk/test_klines_download.py
- /home/csh/dev/auto/code/tests/director/test_isolation.py
- /home/csh/dev/auto/code/tests/powershell/*.ps1
- /home/csh/dev/auto/code/docs/operations.md
- /home/csh/dev/auto/code/docs/decisions.md
- /home/csh/dev/auto/code/docs/progress.md
- /home/csh/dev/auto/code/CLAUDE.md

## 데이터 변경 범위
- 없음. qr-data는 쓰지 않는다.
- 수집기 재시작(7단계)은 서비스 상태만 바꾼다.

## 단계
- [x] 1. 테스트를 먼저 바꾼다. 새 동작을 기대하게 하고, 실패하는 것을 확인한다.
  - `tests/monitor/test_monitor.py`:
    - `ssd_monitor`·`ssd_temp` finding 케이스와 `Observation`의 ssd 필드를 지운다.
    - "SSD 상태 파일이 없어도 ssd finding이 나오지 않는다"를 새로 단언한다.
  - `tests/research/test_guard.py`: critical `ssd_state.json`이 있어도 게이트가 막지 않는다.
  - `tests/bulk/test_klines_download.py:138`: thermal 정지 테스트를 지운다. 같은 파일의 자원 관문 정지 테스트는 남긴다.
  - `tests/capture/test_thermal.py`: 파일을 지운다.
  - `tests/director/test_isolation.py:66`: 허용 import 목록에서 `quant_research.capture.thermal`을 뺀다.
  - 확인: 바꾼 테스트 파일만 `uv run pytest -q <files>`로 돌려 실패하는 것을 본다(E1 뒤라 가볍게 돌린다).
- [x] 2. 코드에서 관문과 경보를 뺀다.
  - `capture/thermal.py`를 지운다.
  - `capture/run.py`
    - `thermal_gated`를 지운다.
    - `heavy()`는 작업을 그대로 실행하는 래퍼로 바꾼다(반환값은 버림, 기존 타입 유지).
    - import와 모듈 docstring의 decision 3 언급도 지운다.
  - `research/guard.py`: `combine(heavy_work_allowed(...), resource_gate(...))`를 `resource_gate(...)` 하나로 바꾸고 docstring을 고친다.
  - `monitor/checks.py`
    - `Thresholds.ssd_stale_ns`와 ssd 분기(`:75-81`)를 지운다.
    - `Observation`에서 `ssd_state_ns`·`ssd_level`을 지운다.
  - `monitor/observe.py`: `read_state` import와 `ssd_state.json` 읽기(`:106-132`)를 지운다.
  - `bulk/download.py`: docstring과 `always_allowed`의 "no thermal gate" 문구를 "no gate"로 바꾼다.
  - `director/director.py`: 메시지 "resource / thermal gate"를 "resource gate"로 바꾸고 docstring을 고친다.
  - 확인: 1단계 테스트가 통과한다. `git grep -n -i "thermal\|ssd_state" -- src tests`가 0건이다.
- [x] 3. 도구를 정리한다.
  - `bulk_download.py`, `bulk_extras.py`, `run_backtest.py`, `upbit_candles_backfill.py`
    - 관문 조합에서 `heavy_work_allowed(read_state(...))`와 `state_path`를 빼고, 자원 관문만 남긴다.
    - docstring의 "SSD thermal" 문구를 지운다.
  - `build_panels.py`, `run_campaign.py`, `run_search.py`, `register_bulk_task.ps1`: docstring과 도움말의 "SSD heat/thermal" 문구만 지운다.
  - `tools/ssd_temp_monitor.ps1`, `tools/register_ssd_monitor_task.ps1`: 파일을 지운다.
    - `tests/powershell`에 이 두 스크립트의 Pester 테스트가 있으면 함께 지운다.
    - `tools/phase0_probe.py:302`는 측정 기록 필드라 그대로 둔다.
  - 확인
    - 바뀐 도구마다 `uv run pyright tools/<file>.py`가 0 errors다.
    - `git grep -n -i "thermal\|ssd_state\|ssd_temp\|ssd_monitor" -- tools src tests`가 0건이다(phase0_probe의 기록 필드는 예외).
- [x] 4. 현행 문서를 고친다.
  - `docs/operations.md`
    - OPS-002 절을 지우고, 그 자리에 "OPS-002 폐지(2026-12-21): 리눅스 서버에 해당 없음, 장치 제거(task ssdremove)" 한 줄만 남긴다.
    - `:72` "현재 열린 incident: `ssd_monitor`" 줄과 `:408`의 SSD 감시 등록 문구를 지운다.
  - `docs/decisions.md`
    - 끝에 "ADR-012 폐지(2026-12-21)"를 단다. 내용은 사용자 결정, 리눅스 서버에 해당 없음, 제거한 코드다.
    - ADR-012 본문과 `:161`은 과거 기록이라 그대로 둔다.
  - `docs/progress.md`: 새 항목만 더한다. 지난 기록은 고치지 않는다.
  - `CLAUDE.md`: SSD나 thermal 언급이 있으면 지운다(현재 grep 0건이면 변경 없음).
- [x] 5. 게이트를 선언된 그대로 돌린다(E1 측정이 끝난 뒤, 다른 측정이 없을 때). 그다음 `code-reviewer`(이 diff만), `/commit`, push, CI까지 간다.
- [x] 6. 수집기 환경을 확인한다.
  - `qr-collector-env`는 editable이라 다시 설치할 필요가 없다.
  - `qr-d0-env`는 thermal을 쓰지 않으므로 다시 만들지 않는다.
- [ ] 7. 경보가 닫히게 한다.
  - 실행 중인 rest 프로세스에는 옛 모니터 코드가 올라가 있으므로 `qr-collector-supervisor`를 재시작해야 한다.
  - 재시작은 수 초의 수집 공백을 남긴다. **재시작 직전에 사용자에게 묻는다.**
  - 확인
    - supervisor가 active이고 하트비트가 최신이다.
    - 새 `ssd_monitor` finding이 없다(`run/alerts.json`의 finding 키만 읽는다).
- [ ] 8. 계획을 닫는다(`status: done`) → 커밋 → push → CI.

## 리스크
- **관문 제거가 다른 정지 사유까지 지울 위험.** 메모리·디스크·램 관문은 그대로 두는지 테스트로 확인한다.
  - `test_guard`, `test_klines_download`의 자원 정지 테스트를 유지한다.
- **수집기 editable 환경.** 커밋 전 중간 상태가 수집기 자식 재시작에 실릴 수 있다.
  - 2~3단계 편집은 한 번에 끝내고 곧바로 게이트를 돌린다. 그 사이 supervisor는 건드리지 않는다.
- **열린 incident.** 모니터가 `ssd_monitor` incident를 열린 상태로 기억하는 방식이면, 재시작 뒤에도 닫힘 처리가 필요할 수 있다(`monitor/incidents.py`를 1단계에서 확인).
- **외부 저장소.** dashboard의 SSD 표시는 남는다. 다음 계획에서 다룬다.

## 검증
- 1단계: 바꾼 테스트가 먼저 실패하고, 2단계 뒤 통과한다.
- grep으로 0건(src, tests, tools)을 확인한다.
- 바뀐 도구의 pyright가 0 errors다.
- 게이트가 통과하고(exit 0, 통과 수), CI run id를 남긴다.
- supervisor 재시작 뒤 active이고 `ssd_monitor` finding이 없다.
