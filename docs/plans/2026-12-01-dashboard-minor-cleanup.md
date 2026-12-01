---
status: done
task: dashboard-minor-cleanup-2026-12-01
---
# 대시보드 마지막 리뷰의 사소한 지적 정리 (C:\dev\auto\dashboard)

## Context
2026-12-01 `code-reviewer`의 마지막 재검토는 출시 가능(ship) 판정이었고, 사소한 지적 3건만 남겼다. 사용자 요청으로 모두 정리한다. 동작은 바뀌지 않는다(표시 문구, 빈 줄, 주석).
1. `server.py:129-130`: `config_state()` 바로 다음 줄에 빈 줄 없이 `REPO = ...`가 붙어 있다. ruff 미리보기 규칙 E305 1건. 직접 확인했다.
2. `index.html:158`: `config 없음` 태그의 툴팁이 "찾을 수 없습니다"인데, `mtime()`은 파일이 잠긴 경우를 포함해 모든 OSError를 `None`으로 바꾼다. 그래서 문구가 실제 상황보다 좁다.
3. `tests/test_server.py:205`: 섹션 제목 "brain timestamp"가 내용(config 상태)과 맞지 않는다.

## 방법
- `server.py`: `config_state()`를 상수 블록 사이에서 빼서, 같은 성격의 `mtime()` 바로 뒤로 옮긴다. `status()`가 실행될 때만 부르므로 위치를 옮겨도 동작은 같다.
- `index.html`
  - `config 없음` 툴팁을 "config.json을 읽을 수 없습니다(없거나 잠김). 이 상태로 다시 시작하면 서버가 뜨지 않을 수 있습니다."로 바꾼다.
  - 태그 문구는 `config 읽기 실패`로 바꾼다.
- `tests/test_server.py`: 섹션 제목을 "config load time / state"로 바꾼다.
- 새 테스트는 없다. 동작이 바뀌지 않기 때문이고, 기존 `config_state`·`status()` 테스트가 위치를 옮긴 뒤에도 같은 동작을 확인한다.

## 변경 범위
- `C:\dev\auto\code\docs\plans\2026-12-01-dashboard-minor-cleanup.md` (이 계획 파일만)

## 데이터 변경 범위
(git 저장소 밖)
- `C:\dev\auto\dashboard\server.py`
- `C:\dev\auto\dashboard\index.html`
- `C:\dev\auto\dashboard\tests\test_server.py`
- 편집 전 백업: scratchpad `dashboard-orig6`

## 단계
- [x] 1. **수정**: 위 방법대로 3개 파일을 고친다.
- [x] 2. **검증**
  - pytest를 단독으로 실행한다.
  - `ruff check --no-cache .`를 단독으로 실행한다.
  - `ruff check --no-cache --preview --select E3 server.py`로 E305가 없어졌는지 확인한다.
  - 8766 임시 서버로 임시 config의 이름을 바꿔 새 태그와 툴팁을 확인한다. 확인 후 이름을 되돌리고, 서버를 끄고, 남은 프로세스가 없는지 확인한다.

## 검증
- `uv run --no-project --with pytest python -m pytest -q -p no:cacheprovider --basetemp=<scratchpad>/pt tests` exit 0
- `uv run --no-project --with ruff ruff check --no-cache .` exit 0
- `uv run --no-project --with ruff ruff check --no-cache --preview --select E3 server.py` exit 0
- 8766 브라우저 확인

## 위험
- 8765(PID 28664)는 재시작해야 바뀐 문구가 반영된다. 재시작할지는 사용자에게 묻는다.

## 결과 (2026-12-01)
- pytest 58 passed (exit 0), ruff --no-cache All checks passed (exit 0), ruff --preview --select E3 server.py All checks passed (exit 0)
- 8766 브라우저: 임시 config 이름을 바꾸자 "config 읽기 실패"(sev-error)와 새 툴팁, 카드 오류 0. 이름 복원, 서버 종료, 남은 프로세스 없음
