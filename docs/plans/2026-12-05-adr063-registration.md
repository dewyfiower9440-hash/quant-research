---
status: in-progress
task: adr063reg
---

# ADR-063 등록: 데이터 확장 1·2차 22개 데이터셋을 카탈로그에 넣는 1회 등록 도구 (dry-run부터)

(저장소 사본: `C:/dev/auto/code/docs/plans/2026-12-05-adr063-registration.md`. 승인 뒤 그대로 저장한다.)

## Context
- **사용자 결정(2026-12-05, `task:adr063reg`):** "ADR-063 등록 dry-run부터 진행". 실행 순서상 ADR 묶음 등록(be21ddb) 다음 단계다.
- **ADR-063**(`docs/decisions.md:803`)은 "제안 상태, 사용자 승인 전에는 등록·실행하지 않는다"이다. 승인 뒤 할 일은 두 가지다: ADR을 확정하고, `bootstrap_expansion_1`을 1회 실행하는 명령을 승인한다.
- **[사실] 지금 상태.**
  - `catalog/bootstrap.py:286` `bootstrap_expansion_1`(22개: 1차 19 + 2차 4, 겹침 1)을 **어떤 도구도 부르지 않는다.** 실행할 도구가 없다.
  - 운영 카탈로그(읽기 전용 조회)에서 22개 모두 dataset·lag·seal 행이 0이다. 다만 벌크 파일 행은 이미 있다(cm 청산 17,182, cm klines 2,649 등).
  - 카탈로그 245 MB, 디스크 여유 186 GB. 데이터 큐는 `agg_flow_1m`이 running("exit 2, bulk lock held")이다.
  - 공동 달력(ADR-065)은 이미 등록됐다(seal 71행, 최대 epoch 3). `plan_registration(catalog, datasets)`은 ADR-063 데이터셋이 epoch 2에 오른 뒤 epoch 3으로 잇는 경로다(`catalog/calendar.py:147`).
- **한 번의 등록에 들어가는 것:** dataset 22행, lag 사전값 22행, seal epoch 1(ADR-013) → epoch 2(ADR-040 창) → epoch 3(ADR-065 공동 달력 블록). 그래야 연구가 새 데이터셋을 읽을 수 있다(봉인 정책이 없으면 `Catalog.seal`이 거부).

## 방식 (권장안)
- `tools/register_joint_calendar.py`(D2)와 같은 형태의 1회 도구 `tools/register_expansion_1.py`를 만든다.
  - **dry-run(기본):** 운영 카탈로그를 **임시 사본**(SQLite 온라인 백업, 시스템 임시 폴더)으로 떠서, 사본에 `bootstrap_expansion_1` → `plan_registration(ids)` → `apply_registration`을 실제로 실행한다. 추가될 행과 결과를 보고한 뒤 사본을 지운다. 운영 카탈로그에는 쓰지 않는다.
    - 같은 코드를 그대로 돌리므로 "계획"과 "실행"이 갈라질 수 없다. 대안인 별도 계산 경로는 등록 함수와 따로 놀 수 있어 기각한다.
  - **--apply --downloads-stopped:** holdout 질의 0건 확인 → 백업(`backup_catalog`, `qr-data/backup/catalog-pre-adr063-<시각>.db`, sha256) → 운영 카탈로그에 같은 순서로 실행 → 검사.
- **검사(둘 다 같은 함수):**
  - 기존 seal 행의 digest가 변하지 않음.
  - 추가 행 수가 기대값과 같음: dataset 22, lag 22, seal_policy·seal_window 증가.
  - 22개 모두 최신 epoch = 3이고, 연구 창이 epoch 2 연구 창 + 공동 달력 연구 블록임(`research_windows`).
  - 그 밖의 데이터셋 seal 행은 그대로.
  - holdout 질의가 여전히 0건.
  - 두 번째 실행은 아무것도 더하지 않음(멱등).
- **보고 내용:** 데이터셋별 lag 사전값(시간), 최종 epoch, 연구 창, 이미 있는 벌크 파일 수(등록 뒤 연구가 읽게 될 범위), 다른 쓰기 주체의 최근 활동(`catalog_activity`).

## 변경 범위
- `src/quant_research/catalog/calendar.py`: 순수 함수 `register_expansion(catalog, ids) -> ExpansionResult`를 추가한다. `bootstrap_expansion_1` → `plan_registration(ids)` → `apply_registration` 순서이고, 추가 행 수와 옮긴 목록을 돌려준다. 검사 함수 `expansion_checks(...)`도 여기에 둔다.
- `tools/register_expansion_1.py`(새 파일): dry-run(임시 사본)과 `--apply --downloads-stopped`. 출력은 JSON 표준 출력뿐이고, 백업은 `qr-data/backup`에만 쓴다.
- `tests/catalog/test_calendar.py`: 아래 테스트를 추가한다.
  - 22개가 epoch 3에 오르고 연구 창이 맞음.
  - 기존 행 digest 불변.
  - 멱등.
  - 도구 dry-run이 운영 파일에 쓰지 않음(digest·행 수·mtime 불변, 백업 없음, 임시 사본 정리).
  - `--apply`는 `--downloads-stopped` 없이 거부.
  - holdout 질의가 있으면 거부.
  - 적용 검사가 모두 참.
- `docs/decisions.md`: ADR-063 상태를 "채택(사용자 결정 2026-12-05)"으로 바꾸고 등록 결과 보강을 붙인다. **--apply 승인과 실행 뒤에만.**
- `docs/measurements/2026-12-05-adr063-registration.md`: dry-run과 적용 기록.
- `docs/progress.md`: 이 작업 항목.
- 이 계획 파일 `docs/plans/2026-12-05-adr063-registration.md`.
- **바꾸지 않는 것:** `bootstrap_expansion_1`과 데이터셋 정의·lag 값(ADR-063 결정 1·2 그대로), `bootstrap()`(모든 도구가 부르는 함수에는 넣지 않는다, ADR-063 결정 3), 다운로드·D0 코드, 예약 작업.
  - lag 정책 rationale 문자열 "ADR-063 draft: …"는 그대로 둔다. 바꾸면 등록 함수의 값이 바뀐다. 이 사실은 등록 기록에 적는다.

## 데이터 변경 범위 (저장소 밖)
- **dry-run:** 시스템 임시 폴더의 카탈로그 사본(실행 끝에 삭제). 운영 `C:\dev\qr-data\meta\catalog.db`는 읽기만 한다(온라인 백업은 읽기).
- **--apply(사용자 승인 + 다운로드 정지 뒤에만):** `C:\dev\qr-data\meta\catalog.db`에 행 추가. `C:\dev\qr-data\backup\catalog-pre-adr063-<시각>.db`(새 파일, 덮어쓰기 금지).

## 단계
- [x] 0. 계획 저장.
- [x] 1. 테스트 먼저(`register_expansion`, 검사, 도구 dry-run·apply·거부). 실패를 확인한다.
- [x] 2. `calendar.py` 구현 → 테스트 통과.
- [x] 3. 도구 구현 → 테스트 통과. `uv run pyright tools/register_expansion_1.py`.
- [ ] 4. code-reviewer(이 diff) → 게이트 단독 → 커밋 → push → CI → `git fsck --no-dangling` · HEAD == origin/main.
- [ ] 5. **운영 카탈로그 dry-run**(커밋된 코드로): 결과를 기록 문서에 적고 사용자에게 보고한다. → **정지점: 사용자가 결과를 승인하고 다운로드 작업을 멈춘 뒤에만 6.**
- [ ] 6. `--apply --downloads-stopped` 1회. 검사가 모두 참이어야 한다. 그 뒤 다시 dry-run으로 "추가 0"(멱등)을 확인한다.
- [ ] 7. 문서: ADR-063 상태 = 채택 + 등록 결과 보강, 기록 문서, progress → 게이트 → 커밋 → push → CI → fsck.
- [ ] 8. 계획 닫기(마지막 편집) → 커밋·push. 다운로드 재개는 사용자에게 안내한다(예약 작업은 사용자만 바꾼다).

## 위험
- **적용 중 다른 쓰기 주체:** 다운로드가 벌크 파일 행을 쓰는 중에 등록하면, 백업에서 복원할 때 그 행을 잃을 수 있다. 그래서 `--downloads-stopped`를 요구하고 `catalog_activity`를 보고한다(D2와 같은 방식).
- **이미 받은 벌크 파일:** 등록 즉시 연구 창 안의 파일을 연구가 읽을 수 있게 된다. ADR-063 결정 5(셀은 VOI·가설로만 연다)는 그대로이므로 캠페인이 자동으로 읽지는 않는다.
- **D0 데이터셋**(지갑 상태, 롱숏, Coinalyze 1m·5m)도 같은 epoch 3 블록을 받는다. ADR-063 결정 3과 ADR-065 문구 그대로이고, 이 해석을 등록 기록에 적는다.
- **스키마 불일치:** `open_for_registration`은 이 코드와 스키마가 다르면 거부하고 마이그레이션하지 않는다.

## 검증
- 게이트 `uv run ruff check . && uv run ruff format --check . && uv run pyright && uv run pytest -q --cov -n 4`를 단독 실행한다.
- `uv run pyright tools/register_expansion_1.py`(게이트 밖 도구).
- 운영 dry-run의 JSON 결과와 적용 검사 결과를 보고한다.
- CI run id와 fsck 결과를 보고한다.
