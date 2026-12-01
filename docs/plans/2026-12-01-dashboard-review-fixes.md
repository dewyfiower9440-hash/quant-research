---
status: done
task: dashboard-review-fixes-2026-12-01
---
# 대시보드 리뷰 지적 수정 (C:\dev\auto\dashboard)

## Context
2026-12-01 `code-reviewer`가 대시보드 변경(diff 614줄)을 리뷰했고, 아래 3건은 코드와 대조해 맞다고 확인했다(CONFIRMED). 4번은 PLAUSIBLE이지만 사용자가 함께 고치기로 한 것이다.
1. `brain_updated`가 요청마다 지금 config.json의 수정 시각을 돌려준다(server.py:460). 하지만 `CFG`는 시작할 때 한 번만 읽는다(server.py:113). 그래서 서버가 도는 중에 config를 고치면 "N초 전"으로 보이지만 점수와 목표는 옛 값이다.
2. `watch_folders` 값과 `paths.data_root`의 빈 문자열이 검사를 통과한다(server.py:67, 104). `Path("")`는 현재 폴더가 된다.
3. 테스트가 import될 때 `tests/_base_config.json`을 저장소 안에 쓰고 `DASH_CONFIG`를 프로세스 전체에 남긴다(tests/test_server.py:34-35).
4. `make_server()`가 모든 `OSError`를 "already in use"로 안내한다. 권한 거부나 주소 없음도 같은 문구로 나온다.

## 방법
1. 시작할 때 `CONFIG_LOADED_AT = mtime(CONFIG_PATH)`를 고정한다. `status()`는 `brain_updated` 대신 `config_loaded`(그 값)와 `config_stale`(지금 mtime ≠ 그 값)을 돌려준다. 화면은 두뇌 카드 제목에 "config 불러온 시각 N분 전"을 보이고, stale이면 경고색 `재시작 필요` 태그를 붙인다. config를 자동으로 다시 읽지는 않는다(단순함 유지).
2. `load_config`: `watch_folders`의 각 값과 `paths.data_root`(있을 때)가 비어 있으면 거부한다. 키 이름을 담은 SystemExit.
3. 테스트의 기본 config는 `tempfile.mkdtemp()` 아래에 만들고, `import server` 직후 `DASH_CONFIG`를 원래 값으로 되돌린다(없었으면 제거). 모듈이 끝날 때 그 임시 폴더를 지운다.
4. `make_server`: `e.errno == errno.EADDRINUSE` 또는 `getattr(e, "winerror", None) == 10048`일 때만 "already in use ..." 문구를 쓴다. 그 밖은 `cannot bind {host}:{port}: {e}`로 원래 오류를 보여 준다. 둘 다 `from e`.
5. 정리: 이 세션이 만든 `C:\dev\auto\dashboard\.pytest_cache`와 `.ruff_cache`를 지운다. 이후 ruff는 `--no-cache`로, pytest는 `-p no:cacheprovider`로 실행한다.

## 변경 범위
- `C:\dev\auto\code\docs\plans\2026-12-01-dashboard-review-fixes.md` (이 계획 파일만)

## 데이터 변경 범위
(git 저장소 밖)
- `C:\dev\auto\dashboard\server.py`
- `C:\dev\auto\dashboard\index.html`
- `C:\dev\auto\dashboard\tests\test_server.py`
- 삭제: `C:\dev\auto\dashboard\.pytest_cache\`, `C:\dev\auto\dashboard\.ruff_cache\` (이 세션이 만든 캐시)
- 편집 전 백업: scratchpad `dashboard-orig4`

## 단계
- [x] 1. **테스트 먼저**. 고치기 전에 실패하는 것을 확인한다.
  - config를 고치기 전에는 `config_stale`이 False이고, `os.utime`으로 수정 시각을 바꾼 뒤에는 True이며 `config_loaded`는 그대로다.
  - `watch_folders: {"x": ""}`와 `paths.data_root: ""`가 거부된다.
  - 테스트를 실행한 뒤 `tests/`에 `_base_config.json`이 없다.
  - TEST-NET 주소 `192.0.2.1`(이 PC에 없는 주소, 패킷은 나가지 않음)에 바인딩하면 "cannot bind" 메시지가 나오고 "already in use"는 나오지 않는다. 같은 포트로 두 번째 실행은 계속 "already in use"가 나온다.
- [x] 2. **구현**: 위 방법 1~4대로 고친다.
- [x] 3. **정리**: 캐시 폴더 2개를 지운다.
- [x] 4. **검증**
  - pytest와 ruff를 각각 단독으로 실행한다.
  - 임시 config로 8766에 서버를 띄워 브라우저에서 확인한다: "불러온 시각"이 보이고, 임시 config를 `touch`하면 `재시작 필요` 태그가 뜬다. 확인 후 그 서버를 끈다.
  - 8765(PID 10488)는 건드리지 않는다.

## 검증
- `uv run --no-project --with pytest python -m pytest -q -p no:cacheprovider --basetemp=<scratchpad>/pt tests` exit 0
- `uv run --no-project --with ruff ruff check --no-cache .` exit 0
- 8766 브라우저 확인 결과

## 위험
- 8765(PID 10488)는 옛 코드다. 반영하려면 재시작해야 한다. 재시작할지는 사용자에게 묻는다.
- 8766 확인 서버는 `TaskStop`만으로는 자식 python이 남을 수 있다. 끈 뒤 프로세스 목록으로 남은 것이 없는지 확인한다.

## 결과 (2026-12-01)
- pytest 52 passed (exit 0), ruff --no-cache All checks passed (exit 0)
- 새 테스트 5개가 고치기 전에 맞는 이유로 실패하는 것 확인(192.0.2.1 바인딩은 WinError 10049인데 "already in use"로 나오던 것 재현)
- 8766 브라우저: 불러온 시각 표시, 임시 config touch 뒤 "재시작 필요" 태그, 카드 오류 0. 끈 뒤 남은 프로세스 없음
- .pytest_cache, .ruff_cache 삭제
