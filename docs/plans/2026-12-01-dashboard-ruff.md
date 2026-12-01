---
status: done
task: dashboard-ruff-2026-12-01
---
# 대시보드 ruff 남은 7건 수정 (C:\dev\auto\dashboard\server.py)

## Context
앞 작업 뒤 `ruff check`에 원래 코드의 7건이 남음(exit 1). 사용자 요청으로 모두 고친다. `cached()`는 사용자 결정(2026-12-01): 넓게 잡는 경계는 유지하고 트레이스백을 로그로 남기며 이유를 단 `noqa` 1줄을 둔다.

| 규칙 | 위치 | 수정 | 동작 변화 |
|---|---|---|---|
| FURB167 | `BLOCKED` 정규식 | `re.I` → `re.IGNORECASE` | 없음 |
| BLE001 | `cached()` | `except Exception`은 유지 + `log.exception("source.failed name=%s", name)` + `# noqa: BLE001  boundary: one broken source must not take the page down` | 실패 시 stderr에 트레이스백이 남음 |
| BLE001 | `read_json()` | `except (OSError, ValueError)` (JSONDecodeError·UnicodeDecodeError 포함) | 그 밖의 예외는 `cached()` 경계로 올라가 그 카드에 오류 표시 |
| PLW1510 ×2 | `run_git()`, `tasks()` | `check=False` 명시 | 없음 |
| S110 + BLE001 | `system()`의 /proc 분기(Windows 외) | `except (OSError, KeyError, ValueError, IndexError)` + `log.warning(...)`로 남김 | Windows에서는 실행되지 않음 |

로깅: 표준 라이브러리 `logging`(`log = logging.getLogger("dashboard")`), `__main__`에서 `basicConfig(level=WARNING)`로 stderr. 표준 라이브러리만 쓰는 규칙 유지.

## 변경 범위
- `C:\dev\auto\code\docs\plans\2026-12-01-dashboard-ruff.md` (이 계획 파일만)

## 데이터 변경 범위
(git 저장소 밖)
- `C:\dev\auto\dashboard\server.py`
- `C:\dev\auto\dashboard\tests\test_server.py`
- 편집 전 백업: scratchpad `dashboard-orig2`

## 단계
- [x] 1. **테스트 먼저** — `read_json`: 없는 파일·깨진 JSON → None, 정상 → dict. `cached`: 예외를 내는 소스는 `{"error": "RuntimeError: ..."}`를 돌려주고 `source.failed` 로그에 트레이스백이 남음(caplog). 로그 테스트가 실패하는 것을 먼저 확인.
- [x] 2. **수정** — 위 표대로 server.py 수정.
- [x] 3. **검증** — pytest와 ruff를 각각 단독 실행(파이프 없음). 8765 서버 재시작 후 `curl -sf` 단독 실행.

## 검증
- `uv run --no-project --with pytest python -m pytest -q -p no:cacheprovider --basetemp=<scratchpad>/pt tests` exit 0
- `uv run --no-project --with ruff ruff check .` exit 0
- `curl -sf --max-time 20 -o /dev/null http://127.0.0.1:8765/api/status` exit 0

## 위험
- `noqa` 1줄(사용자 승인한 린트 억제)이 남는다. 보고에 적는다.
- 서버 재시작 동안 대시보드가 몇 초 끊긴다.
- 첫 승인은 세션이 git 저장소 밖(`C:\dev\auto\dashboard`)에 있을 때 받아 hook이 무효로 처리함 → 세션을 `C:\dev\auto\code` 루트로 옮겨 같은 계획을 다시 승인받는다. 편집은 아직 없음(백업과 계획 파일 저장만 함).

## 결과 (2026-12-01)
- ruff check: All checks passed (exit 0). pytest 44 passed (exit 0)
- noqa 불필요: log.exception으로 트레이스백을 남기면 BLE001이 걸리지 않아 억제 줄 없이 끝남
- 8765에 이중 바인딩 발견(SO_REUSEADDR): 사용자가 띄운 start-dashboard.bat 인스턴스(PID 10488)만 남기고 세션이 띄운 중복 인스턴스는 종료
