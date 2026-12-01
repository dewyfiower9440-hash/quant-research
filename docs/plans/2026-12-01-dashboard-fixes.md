---
status: done
---
# 대시보드 개선 (C:\dev\auto\dashboard)

## Context
`C:\dev\auto\dashboard` 조사에서 찾은 문제 5개를 고친다. 읽기 전용·localhost·표준 라이브러리만이라는 server.py의 안전 규칙(server.py:6-10)은 그대로 둔다.
1. 문서 링크의 인라인 `onclick`에 파일명을 넣어 `'`가 든 이름이면 JS가 실행될 수 있음 (index.html:88, 140, 138)
2. ADR-062의 다음 측정 `funnel-power-3-v0p.jsonl`(960배치), `funnel-power-3-v1.jsonl`(394배치)이 `measurement_targets`에 없어 남은 시간이 안 나옴 (근거: code/docs/decisions.md:767-768)
3. "연구 두뇌" 점수는 config.json에 손으로 적는 값인데 언제 적었는지 안 보임
4. config.json을 검증 없이 읽어 키가 빠지면 KeyError로 죽음 (server.py:32-37)
5. `folders()`가 20초마다 `rglob("*")`로 전체를 훑고 .git/.venv 같은 폴더도 들어감 (server.py:328-341)

## 변경 범위
- `C:\dev\auto\code\docs\plans\2026-12-01-dashboard-fixes.md` (이 계획 파일만. quant 코드는 건드리지 않음)

## 데이터 변경 범위
(git 저장소 밖)
- `C:\dev\auto\dashboard\server.py`
- `C:\dev\auto\dashboard\index.html`
- `C:\dev\auto\dashboard\config.json`
- `C:\dev\auto\dashboard\tests\test_server.py` (새 파일)
- 확인용 임시 파일: scratchpad 폴더만 (가짜 run/docs 폴더, 임시 config)

## 단계
- [x] 1. **설정 검증 (문제 4)** — `load_config(text: str) -> dict`: JSON 파싱 → 필수 키(`paths.repo/working/run`), host(localhost만), port(1-65535 정수), `measurement_targets`(파일명→양의 정수), `brain` 항목(name/next 문자열, now/target 0-10), `watch_folders`·`plans`·`task_prefixes`·`watch_branches` 형식 확인. 틀리면 어느 키가 왜 틀렸는지 담은 `SystemExit` 메시지로 시작 거부. 기존 host 검사(server.py:38)는 이 함수로 옮김. 테스트 먼저: 정상 / 키 누락 / 잘못된 host / 범위 밖 port / 음수 목표 / 깨진 JSON.
- [x] 2. **측정 목표 (문제 2)** — config.json `measurement_targets`에 `funnel-power-3-v0p.jsonl: 960`, `funnel-power-3-v1.jsonl: 394` 추가. 목표가 없는 측정 파일은 표에 `목표 미등록` 태그 표시. 테스트: 목표가 있는 파일은 target·eta 계산, 없는 파일은 target None (가짜 run 폴더로).
- [x] 3. **두뇌 점수 갱신 시각 (문제 3)** — `status()`에 `brain_updated` = config.json 수정 시각을 넣고, 카드 제목에 "config 수정 N일 전" 표시. 점수 자동 산출은 하지 않음(기준이 없음). 테스트: status에 값이 들어감.
- [x] 4. **폴더 스캔 (문제 5)** — `os.walk`로 바꾸고 `.git .venv node_modules __pycache__ .pytest_cache` 폴더는 들어가지 않음. 최대 5000개까지만 세고 넘으면 `count_capped: true`(화면에 "5000+"). 캐시 TTL 20→60초. 테스트: 제외 폴더 무시, 상한 동작, BLOCKED 이름 제외 유지.
- [x] 5. **인라인 onclick 제거 (문제 1)** — 문서 링크·보고서 링크·문서 탭 버튼을 `data-root`/`data-name`/`data-tab` 속성으로 바꾸고, `document`에 클릭 리스너 하나를 둬서 처리. HTML 문자열 안에 JS 코드를 만들지 않음.
- [x] 6. **종단 확인** — scratchpad에 가짜 폴더(`a');alert(1);('.md` 같은 이름의 문서 포함)와 임시 config(port 8766)를 만들어 `DASH_CONFIG`로 두 번째 서버를 띄우고 브라우저 창에서 확인: 카드 오류 없음, 그 문서를 클릭하면 본문이 열리고 스크립트는 실행되지 않음, 목표 미등록 태그, config 수정 시각 표시. 끝나면 이 서버는 끈다. 지금 실행 중인 8765 서버는 건드리지 않음(재시작은 사용자에게 안내).

## 검증
- `uv run --no-project --with pytest python -m pytest -q C:\dev\auto\dashboard\tests` 통과
- `uv run --no-project --with ruff ruff check C:\dev\auto\dashboard` 통과
- 6단계 브라우저 확인
- dashboard 폴더는 git 저장소가 아니어서 프로젝트 게이트나 CI가 없음. 상태는 위 명령 결과로 보고함

## 위험
- dashboard가 git 저장소가 아니라 되돌리기 어려움 → 편집 전에 원본 4개 파일을 scratchpad에 복사해 둔다.
- 이 계획 파일이 `C:\dev\auto\code`의 미커밋 파일로 하나 더 생긴다(커밋은 사용자가 요청할 때만).
- 이미 떠 있는 8765 서버는 재시작해야 바뀐 내용이 반영된다.

## 결과 (2026-12-01)
- pytest 40 passed; ruff 7건은 모두 기존 코드(re.I, blind except, subprocess check) — 범위 밖, 미수정
- 8766 임시 서버 브라우저 확인: 따옴표 파일명 3개 본문 정상, alert 0건, 인라인 onclick 0개, 목표 미등록 태그·config 수정 시각·폴더 제외 동작
- 실행 중인 8765 서버는 재시작 전까지 옛 코드
