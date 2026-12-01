---
status: done
task: dashboard-port-guard-2026-12-01
---
# 대시보드 포트 중복 실행 막기 (C:\dev\auto\dashboard\server.py)

## Context
2026-12-01 재시작 때 8765에 서버 두 개(PID 2220, 10488)가 동시에 떠 있었다. `http.server.HTTPServer.allow_reuse_address = 1`(이 PC의 Python 3.13.5에서 확인)이 소켓에 SO_REUSEADDR를 켜고, Windows에서는 이 옵션이 있으면 이미 쓰이는 포트에도 다시 바인딩된다. 그래서 두 번째 실행이 오류 없이 떴고, 요청이 어느 쪽으로 갈지 정해지지 않았다. 목표: 포트가 이미 쓰이고 있으면 두 번째 실행이 분명한 메시지와 함께 바로 끝나게 한다.

## 방법
- `server.py`에 `class DashboardServer(ThreadingHTTPServer)`:
  - `allow_reuse_address = False`
  - `server_bind()`에서 `socket.SO_EXCLUSIVEADDRUSE`가 있으면(Windows, 이 PC에서 확인) 켠 뒤 부모 `server_bind()` 호출. 다른 프로그램이 SO_REUSEADDR로 같은 포트를 가로채는 것도 막는다.
- `make_server(host, port) -> DashboardServer`: 바인딩 실패(`OSError`)를 `SystemExit("port {port} on {host} is already in use: another dashboard is probably running (...)")`로 바꿔 원인(`from e`)을 붙인다.
- `__main__`은 `ThreadingHTTPServer(...)` 대신 `make_server(HOST, PORT)` 사용.
- 표준 라이브러리만 쓰는 규칙은 그대로 유지.

## 변경 범위
- `C:\dev\auto\code\docs\plans\2026-12-01-dashboard-port-guard.md` (이 계획 파일만)

## 데이터 변경 범위
(git 저장소 밖)
- `C:\dev\auto\dashboard\server.py`
- `C:\dev\auto\dashboard\tests\test_server.py`
- 편집 전 백업: scratchpad `dashboard-orig3`

## 단계
- [x] 1. **테스트 먼저** (127.0.0.1의 포트 0, 루프백만 사용):
  - 첫 `make_server`는 성공하고, 같은 포트로 두 번째 `make_server`를 하면 "already in use"를 담은 `SystemExit`
  - 첫 서버를 닫은 뒤에는 같은 포트로 다시 뜸(정상 재시작이 막히지 않음)
  - Windows 한정: SO_REUSEADDR를 켠 일반 소켓도 그 포트에 바인딩하지 못함(`OSError`)
  - 고치기 전에 이 테스트들이 실패하는 것을 먼저 확인
- [x] 2. **구현** — 위 방법대로 server.py 수정
- [x] 3. **검증** — pytest와 ruff를 각각 단독 실행. 실행 중인 8765 서버(PID 10488, 사용자가 띄운 bat)를 둔 채로, 수정한 server.py를 8765에 한 번 더 띄우면 메시지와 함께 바로 끝나는지 확인(exit 1).

## 검증
- `uv run --no-project --with pytest python -m pytest -q -p no:cacheprovider --basetemp=<scratchpad>/pt tests` exit 0
- `uv run --no-project --with ruff ruff check .` exit 0
- 두 번째 실행 확인 명령의 exit 1과 메시지

## 위험
- 지금 떠 있는 PID 10488은 옛 바인딩 방식으로 떠 있다. 새 코드의 보호는 그 프로세스가 다시 시작돼야 완전해진다. 그 전에도, 새 코드로 두 번째 실행을 하면 SO_REUSEADDR 없이 바인딩을 시도하므로 Windows가 거부한다(3단계에서 확인).
- 서버를 끈 직후 바로 다시 띄울 때 Windows의 TIME_WAIT 때문에 바인딩이 실패하는지는 **미확인**. Windows는 리스닝 포트 재사용에 TIME_WAIT 제한이 Linux보다 느슨하다고 알려져 있으나, 1단계의 닫고 다시 띄우기 테스트로 확인한다.

## 결과 (2026-12-01)
- pytest 47 passed (exit 0), ruff All checks passed (exit 0)
- 8765(PID 10488 실행 중)에 새 코드로 두 번째 실행: WinError 10048 메시지와 exit 1, 리스너는 10488 하나 유지
- 닫은 직후 같은 포트 재바인딩은 테스트로 확인(TIME_WAIT 문제 없음, 리스닝 소켓만인 경우)
