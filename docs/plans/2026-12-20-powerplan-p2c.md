---
status: in-progress
task: powerplan
---

# powerplan P2c: E1(F1b + R0)을 리눅스 커밋에 다시 등록하고 끝까지 측정해 잠정 판정 (막힌 P2b를 다시 제시)

## Context
- 처음 지시의 3단계는 E1 재등록과 측정이다. 앞 단계인 M1(이전)·M2(수집기, `785142e`, CI 50631839514)·M3(Claude 설정)은 모두 끝났다.
- P2b(`docs/plans/2026-12-19-powerplan-p2b.md`)는 `blocked`다. 이유: 등록 커밋 `3fab4ff`의 `memory_sample`이 리눅스에서 동작하지 않는다. 그래서 M2의 수정(`527b8e7`)이 들어간 커밋에 결과를 보기 전에 다시 등록해야 한다. 막힌 계획은 이어 갈 수 없으므로 이 계획으로 다시 제시한다. P2와 P2b는 마지막에 이 계획이 닫는다.
- 확인한 사실(2026-12-20, 읽기만 함):
  - E1 설정 digest(`validator/f1b_confirm.py` `digest(E1)`): 지금 main `785142e`에서 `753d2b78…`이다. 등록 문서 1절과 같다.
  - 설정 파일 `run/funnel-power-m4v21.setup.json`의 sha256은 리눅스 사본에서도 `70a0df42…`이다. 도구 상수 `SETUP_SHA256["e1"]`과 같다.
  - 도구의 시작 확인(`tools/measure_f1b_confirm.py` `start_problems`)이 요구하는 것:
    - HEAD가 등록 문서를 마지막으로 바꾼 커밋이다.
    - 문서 sha256이 `REGISTRATION_SHA256["e1"]`과 같다.
    - 트리가 깨끗하다.
    - 그래서 재등록 = 등록 문서에 재등록 절을 더하고, 같은 커밋에서 상수를 새 sha로 바꾸는 것이다.
  - E1 등록 sha를 고정한 테스트는 없다(`tests/validator/test_f1b_confirm_tool.py`는 상수를 바꿔 끼워 시험한다). F1b digest와 보고서 문구는 테스트가 고정한다(바뀌지 않는다).
  - `run/e1-f1b-r0/`에는 `3fab4ff`로 리눅스에서 시도했다 실패한 `stdout-signal.log`(936 B)만 있고 행 파일은 없다. 읽지 않았다.
  - `run/e1-f1b-r0-trial/`에는 Windows 시험 행이 있다. 리눅스 시험을 그 자리에 돌리면 끝난 키로 건너뛰므로 먼저 옮긴다.
  - 리눅스 장비: i5-1035G4 4코어 8스레드, RAM 7.7 GB. 수집기가 상시 돌고, 지금 여유 메모리는 약 4,000 MB다. 도구는 3,000 MB 미만이면 exit 3이다. Windows 예상 95~100시간은 이 장비에 맞지 않는다.
- 바꾸지 않는 것: 씨앗 71·71·72, 키 집합(신호 258 + 귀무 2 × 888), 판정 기준 (a)(b)(c), 설정 digest `753d2b78…`, 설정 파일 sha `70a0df42…`, 비용표, 검증기 규칙. 등록 문서의 기존 1~7절 본문은 그대로 두고, 재등록 절을 덧붙이기만 한다.

## 결정 사항
- **재등록 커밋**: main 위의 새 커밋 하나에 다음을 담는다.
  - 등록 문서 `docs/measurements/2026-12-18-e1-registration.md` 끝에 "8. 리눅스 재등록(2026-12-20, 결과 전)" 절. 내용: 이유, 바뀐 것(커밋·장비·경로·예상 시간)과 바뀌지 않은 것, 리눅스 시험 실행에서 읽은 것(키·`seconds`·`peak_mb`·`free_mb`뿐), 새 멈춤 기준.
  - `tools/measure_f1b_confirm.py`의 `REGISTRATION_SHA256["e1"]` 한 줄. 옛 값 `897eca7d…`는 등록 문서와 ADR에 적어 남긴다.
  - decisions.md "ADR-083 보강 6: E1 리눅스 재등록(결과 전)". 보강 4는 판정용으로 비워 둔다.
- **새 고정 작업 트리**: `/home/csh/dev/auto/code-e1-linux`(`git worktree add --detach`, 재등록 커밋, csh 소유, `uv sync --frozen`). 옛 `code-e1`(`3fab4ff`)은 건드리지 않는다.
- **실행 주체**: 측정은 csh로 돈다(`runuser -u csh -- env HOME=/home/csh PATH=/home/csh/.local/bin:/usr/bin:/bin ...`). 모든 호출에 `--experiment e1 --root /home/csh/dev/qr-data`를 붙인다. 표준 출력은 `run/e1-f1b-r0/stdout-*.log`로 보내고 `--report` 전에는 읽지 않는다(정보 차단).
- **예상 시간은 리눅스 시험으로 다시 잰다.** 시험은 씨앗 9, `--trial --limit`, 신호 알파마다 2짝, 귀무 종류마다 2배치로 한다. 읽는 것은 키·`seconds`·`peak_mb`·`free_mb`뿐이다.
  - 예상이 **200시간 이하**면 재등록 문서에 적고 본 측정으로 간다.
  - 200시간을 넘으면 등록 전에 멈추고 보고한다.
- 측정 중에는 게이트, 다른 측정, 캠페인을 돌리지 않는다. 수집기는 계속 돈다(재등록 문서에 적는다).

## 변경 범위
- /home/csh/dev/auto/code/docs/plans/2026-12-20-powerplan-p2c.md
- /home/csh/dev/auto/code/docs/plans/2026-12-19-powerplan-p2b.md
- /home/csh/dev/auto/code/docs/plans/2026-12-18-powerplan-p2.md
- /home/csh/dev/auto/code/docs/measurements/2026-12-18-e1-registration.md
- /home/csh/dev/auto/code/tools/measure_f1b_confirm.py
- /home/csh/dev/auto/code/docs/measurements/2026-12-2*-e1-verdict.md
- /home/csh/dev/auto/code/docs/decisions.md
- /home/csh/dev/auto/code/docs/operations.md
- /home/csh/dev/auto/code/docs/progress.md
- /home/csh/dev/auto/code/CLAUDE.md

고정 트리 `code-e1`과 `code-e1-linux`의 파일은 고치지 않는다. 테스트·src 코드도 바꾸지 않는다.

## 데이터 변경 범위
- `/home/csh/dev/qr-data/run/e1-f1b-r0/`: 행 jsonl 세 개, 자 시장 캐시, `tmp/`, `stdout-*.log`, `report.md`.
- `/home/csh/dev/qr-data/run/e1-f1b-r0-linux-3fab4ff/`: 실패한 `stdout-signal.log`를 읽지 않고 옮겨 둔다.
- `/home/csh/dev/qr-data/run/e1-f1b-r0-trial-win/`: Windows 시험 폴더를 옮긴 곳이다.
- `/home/csh/dev/qr-data/run/e1-f1b-r0-trial/`: 리눅스 시험(씨앗 9)이 쓴다.
- 읽기만 하는 것: 설정 파일 sha. 연구 장부, validator.db, holdout, `run/e1-f1b-r0-win-aborted/`는 열지 않는다.
- 데이터에 쓰는 명령은 모두 csh로 실행한다.

## 단계
- [x] 1. 이 계획을 `docs/plans/2026-12-20-powerplan-p2c.md`로 저장한다(`in-progress`).
- [x] 2. 재등록 전 점검(읽기만):
  - main 깨끗함, HEAD `785142e` 이후.
  - `digest(E1)` = `753d2b78…`.
  - 설정 파일 sha = `70a0df42…`.
  - 여유 메모리 ≥ 5,000 MB이거나, 수집기만 도는 상태에서 실측값을 기록한다.
- [x] 3. 데이터 정리(csh로):
  - `run/e1-f1b-r0/stdout-signal.log` → `run/e1-f1b-r0-linux-3fab4ff/`(읽지 않음).
  - `run/e1-f1b-r0-trial` → `run/e1-f1b-r0-trial-win`.
  - 검증: `run/e1-f1b-r0/`가 비어 있다.
- [x] 4. 리눅스 시험 실행(main 트리 `785142e`, csh, `--trial --experiment e1 --root ... --limit 2`, 신호 두 알파와 귀무 두 종류, 표준 출력은 `run/e1-f1b-r0-trial/stdout-*.log`):
  - 키·`seconds`·`peak_mb`·`free_mb`만 읽는다.
  - 자 시장 만들기 시간과 짝·배치당 시간으로 전체 시간을 다시 추정한다.
  - 200시간을 넘으면 멈추고 보고한다.
- [ ] 5. 재등록 커밋:
  - 등록 문서 8절과 ADR-083 보강 6을 쓴다.
  - 새 문서 sha256을 상수에 넣는다.
  - operations §28의 리눅스 명령을 새 트리·`runuser`·예상 시간으로 고친다.
  - 게이트(선언 명령 그대로) → `code-reviewer`(이 diff만) → 커밋 → push → CI.
- [ ] 6. 새 고정 작업 트리 `code-e1-linux`:
  - `git worktree add --detach` 재등록 커밋 → `chown -R csh:csh` → csh로 `uv sync --frozen`.
  - `--check-only` exit 0, `git status` 깨끗함.
- [ ] 7. 신호 slow_reversion(씨앗 71): `signal --alpha slow_reversion --experiment e1 --root ... --max-hours 6`을 끝까지 반복한다(백그라운드, 끝나면 깨어나 다시 부름, `/watch-job`).
- [ ] 8. 신호 cross(씨앗 71): 같은 방식.
- [ ] 9. neutral(씨앗 71): `null --kind neutral` 같은 방식.
- [ ] 10. bootstrap(씨앗 72): `null --kind bootstrap` 같은 방식.
- [ ] 11. 단계마다 한 줄 진행 보고: 행 수 / 설계 키 수, 누적 시간, 최소 여유 메모리. 후보·판정 필드는 읽지 않는다.
- [ ] 12. `--experiment e1 --report` → `report.md`. 키 누락·중복·digest 불일치를 말하면 멈추고 보고한다.
- [ ] 13. `result-verifier`가 세 jsonl에서 독립적으로 다시 센다: (a) 귀무 관문, (b) 이득과 McNemar p, (c) 재현 점검, 보강 2의 두 비율.
- [ ] 14. 판정 문서 `docs/measurements/<끝난 날짜>-e1-verdict.md`:
  - 판정 원문과 잠정 표시(E3까지).
  - 행의 등록 sha·`code_sha`와 재등록 커밋 대조, 설정 파일 sha가 측정 뒤에도 같은지.
  - 실측 시간과 장비.
  - 관문 검정력 주의.
  - "[사후] 판정 아님" 절은 따로 둔다.
- [ ] 15. decisions.md "ADR-083 보강 4: E1 잠정 판정", operations §28에 실측 시간 한 줄, progress, CLAUDE.md 지도 한 줄.
  - 게이트 → `code-reviewer` → 커밋 → push → CI.
- [ ] 16. P2(`done`, "7~11단계는 P2c가 수행")와 P2b(`done`, "P2c가 리눅스 재등록으로 대신함")를 닫는다. 마지막으로 이 계획을 닫고 커밋 → push → CI.

## 멈춤 조건
- 재등록 전 점검이 하나라도 다르다(digest, 설정 sha, 트리 상태).
- 시험 추정이 200시간을 넘는다.
- 본 측정이 재등록 문서의 예상을 1.5배 넘는다. 보고하고 계속할지 묻는다.
- 도구 exit 3:
  - 여유 메모리 부족이면 기다렸다 같은 명령으로 재개한다. 같은 원인이 2회 연속이면 보고한다. 수집기를 멈출지는 사용자 몫이다.
  - 그 밖의 exit 3은 즉시 보고한다.
- 키 누락·중복·digest 불일치, (c) 불일치("판정 보류"): 원인 조사 계획을 따로 제시한다.
- 고정 트리 `git status`가 깨끗하지 않다.

## 리스크
- **장비가 느리다.** 4코어라 Windows보다 오래 걸릴 수 있다. 시험으로 먼저 재고, 200시간 기준으로 미리 멈춘다.
- **메모리가 빠듯하다.** 수집기가 함께 돈다. 3,000 MB 문턱과 리눅스 `MemAvailable`의 관계는 시험의 `free_mb`로 본다.
- **세션이 끊기면** 사용자가 `task:powerplan`으로 다시 시작한다. 재개는 같은 명령이고, 끝난 키는 건너뛴다.
- **E1이 실패할 수 있다.** 관문 검정력이 낮다. 기준은 고치지 않고, ADR-085대로 처리한다.
- **사후 분석의 유혹.** 등록 규칙의 결과만 판정으로 적는다.

## 검증
- 재등록 커밋: 게이트 통과, CI run id. `--check-only` exit 0. 새 트리 HEAD가 재등록 커밋이고 깨끗하다.
- 키 집합 2,034개 완결(`report_problems` 없음). 모든 행의 `code_sha`가 재등록 커밋이고 `registration_sha256`이 새 sha다.
- `result-verifier` 재계수가 일치한다.
- 측정 뒤 설정 파일 sha와 고정 트리 상태가 그대로다.
- 문서 커밋들의 CI run id.
