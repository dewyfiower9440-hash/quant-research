---
status: done
task: dashboard-rereview-fixes-2026-12-01
---
# 대시보드 재검토 지적 수정 (C:\dev\auto\dashboard)

## Context
리뷰 지적을 고친 부분을 `code-reviewer`가 2026-12-01에 재검토했다. 그중 2건은 코드와 대조해 맞다고 확인했다(CONFIRMED). 1건은 PLAUSIBLE이지만 함께 고친다.
1. 라벨은 "config 불러온 시각"인데 실제 값은 시작할 때 본 config.json의 **파일 수정 시각**이다(`server.py:115`). 8766 확인 때 서버를 막 띄웠는데도 "26분 전"이 나온 것이 실제 증거다.
2. 서버가 도는 중에 config.json이 없어지면 `mtime()`이 `None`을 돌려주고 `None != 값`이 되어 `재시작 필요`가 뜬다(`server.py:467`). 그 안내대로 재시작하면 서버가 뜨지 않는다.
3. 테스트 임시 폴더를 모듈 fixture로만 지운다. 이 모듈의 테스트가 모두 빠지거나 import가 실패하면 폴더가 남는다.

## 방법
- `server.py`
  - 시작할 때 두 값을 따로 보관한다.
    - `CONFIG_MTIME_AT_LOAD` = 그때의 파일 수정 시각(비교용, 기존 `CONFIG_LOADED_AT`의 이름을 바꿈)
    - `CONFIG_READ_AT` = 내용을 읽은 직후의 `time.time()`(화면 표시용)
  - 순수 함수 `config_state(loaded_mtime: float, current_mtime: float | None) -> Literal["ok", "changed", "missing"]`
    - `None`이면 `"missing"`
    - 값이 다르면 `"changed"`
    - 같으면 `"ok"`
  - `status()`는 `config_loaded`(=`CONFIG_READ_AT`)와 `config_state`를 돌려준다. `config_stale`(bool)은 없앤다.
- `index.html`
  - "config 불러온 시각"은 그대로 두고, 값만 실제로 읽은 시각이 된다.
  - `config_state`가 `"changed"`면 경고색 `재시작 필요` 태그를 붙인다(지금과 같음).
  - `"missing"`이면 빨간 `config 없음` 태그를 붙인다. 툴팁: "config.json을 찾을 수 없습니다. 이 상태로 다시 시작하면 서버가 뜨지 않습니다."
- `tests/test_server.py`
  - `_BASE_DIR`를 만든 직후 `atexit.register(shutil.rmtree, _BASE_DIR, True)`를 건다. 모듈 fixture는 그대로 둔다.

## 변경 범위
- `C:\dev\auto\code\docs\plans\2026-12-01-dashboard-rereview-fixes.md` (이 계획 파일만)

## 데이터 변경 범위
(git 저장소 밖)
- `C:\dev\auto\dashboard\server.py`
- `C:\dev\auto\dashboard\index.html`
- `C:\dev\auto\dashboard\tests\test_server.py`
- 편집 전 백업: scratchpad `dashboard-orig5`

## 단계
- [x] 1. **테스트 먼저**. 고치기 전에 실패하는 것을 확인한다.
  - `config_state`: 수정 시각이 같으면 `"ok"`, 다르면 `"changed"`, `None`이면 `"missing"`.
  - `status()`
    - `config_loaded`가 `CONFIG_READ_AT`이다(파일 수정 시각과 다른 값으로 monkeypatch해서 구분).
    - config를 지운 뒤에는 `config_state == "missing"`이다.
    - `os.utime`으로 수정 시각을 바꾼 뒤에는 `"changed"`다.
  - 기존 stale 테스트 2개는 새 필드에 맞게 바꾼다.
- [x] 2. **구현**: 위 방법대로 고친다.
- [x] 3. **검증**
  - pytest와 ruff(`--no-cache`)를 각각 단독으로 실행한다.
  - `-k no_such_test`로 이 모듈의 테스트를 모두 뺀 실행 뒤에도 `%TEMP%\dashboard-test-*`가 0개인지 확인한다.
  - 8766 임시 서버로 브라우저에서 확인한다.
    - 막 띄운 서버의 "불러온 시각"이 "N초 전"으로 나온다.
    - 임시 config를 touch하면 `재시작 필요` 태그가 뜬다.
    - 임시 config의 이름을 바꾸면 `config 없음` 태그가 뜬다. 확인 후 이름을 되돌린다.
    - 확인이 끝나면 서버를 끄고 남은 프로세스가 없는지 본다.
  - 8765(PID 5080)는 건드리지 않는다.

## 검증
- `uv run --no-project --with pytest python -m pytest -q -p no:cacheprovider --basetemp=<scratchpad>/pt tests` exit 0
- `uv run --no-project --with ruff ruff check --no-cache .` exit 0
- 위 임시 폴더 개수와 8766 브라우저 확인 결과

## 위험
- 8765(PID 5080)는 옛 코드라 재시작해야 반영된다. 재시작할지는 사용자에게 묻는다.
- `status()`의 응답 키가 바뀐다(`config_stale` → `config_state`). 이 키를 쓰는 곳은 index.html뿐이다(grep으로 확인).

## 결과 (2026-12-01)
- pytest 58 passed (exit 0), ruff --no-cache All checks passed (exit 0)
- 새 테스트 8개(config_state 4 + status 4)가 고치기 전에 맞는 이유로 실패하는 것 확인
- -k no_such_test 실행(58 deselected, exit 5) 뒤 %TEMP%\dashboard-test-* 0개
- 8766 브라우저: 불러온 시각 "13초 전"(전에는 파일 mtime "26분 전"), touch 뒤 "재시작 필요"(sev-warn), 이름 바꾼 뒤 "config 없음"(sev-error), 카드 오류 0. 이름 복원, 서버 종료, 남은 프로세스 없음
