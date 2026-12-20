---
status: blocked
blocked_reason: E1 must be re-registered on a commit with the Linux fixes (memory_sample); presented again after migrate M2 (user decision 2026-12-20)
task: powerplan
---

# powerplan P2b: E1(F1b + R0) 본 측정과 잠정 판정 (막힌 P2의 7~11단계를 다시 제시)

## Context
- **왜 지금인가.**
  - 구현은 P4b-3까지 끝났다(main `5eba375`, CI run 50473589722).
  - 남은 구현은 dashboard 저장소의 dashblock2뿐이다. 그 일은 그 저장소에서 시작한 세션에서 따로 승인받는다. dashblock2는 v6 등록 전에만 끝나면 되고, 측정을 막지 않는다.
  - 사용자 결정 "테스트(측정)는 마지막"에 따라 이제 측정 단계다. 순서는 E1 → E3 → E2 → E7 → ⑤ → 결함 91 → v6 등록이다(ADR-085, ADR-083 보강 2).
- **왜 다시 제시하는가.** P2(`docs/plans/2026-12-18-powerplan-p2.md`)는 2026-12-18에 `blocked`로 멈췄다("측정을 구현 뒤로 미룸, 8단계부터 다시 승인받는다"). 막힌 계획은 다시 승인받아야만 이어 갈 수 있다.
- **이 계획을 승인하는 것 = P2의 8단계 "멈춤(사용자 확인)"에 답하는 것이다.** 즉 본 측정 시작을 승인한다. 노트북을 약 4일 점유한다.
- 목표는 E1 판정이다. E1이 채택되면 v6의 선택 규칙이 F1b가 되고, 그 결과가 E7의 팔 구성을 정한다. 최종 목적은 v6에서 거짓 통제를 유지한 R0 후보를 찾는 것이다.

## 지금 상태 (확인함, 2026-12-19)
- 등록 커밋은 `3fab4ff`이고 main 이력 안에 있다. 등록 문서는 `docs/measurements/2026-12-18-e1-registration.md`(sha256 `897eca7d…`)다.
- 고정 작업 트리 `C:/dev/auto/code-e1`의 HEAD는 `3fab4ff`이고 깨끗하다.
  - `uv run python tools/measure_f1b_confirm.py --experiment e1 --check-only` → **"start checks passed", exit 0**.
  - 그래서 P2의 7단계는 사실상 끝났다.
- 시험 실행(씨앗 9)은 2026-12-17~18에 끝났다(`qr-data/run/e1-f1b-r0-trial/`). 본 측정 폴더 `run/e1-f1b-r0/`은 아직 없다.
- 예상 시간(등록 문서 6절): **약 95~100시간**. 내역은 신호 약 14.6시간, neutral 약 30시간, bootstrap 30~51시간이다. F1b 때의 속도라면 약 41시간이다.
- 시스템 상태
  - 여유 메모리 6,933 MB. 도구는 3,000 MB 미만이면 exit 3으로 멈춘다.
  - 전원 구성표 "균형 조정", CPU i5-1340P. 시험 때 CPU가 최대 주파수의 약 53 %로 돌았다.
  - 돌고 있는 작업: `qr-collector-supervisor`(Running), `qr-d0-*`·`qr-weekly-review`(Ready)는 계속 돈다. `qr-campaign`·`qr-validator`·`qr-data-queue`·`qr-bulk-download`는 Disabled다.

## 결정 사항
- **전원 모드는 사용자 몫이다.**
  - "최고 성능"(또는 플러그 연결 + 고성능)으로 바꾸면 시간이 41시간 쪽으로 줄 수 있다. 다만 효과는 미확인이다.
  - 나는 바꾸지 않는다(시스템 설정). 시작 보고에 현재 모드를 적는다.
- **측정 실행 방식.**
  - 고정 트리에서 Git Bash 백그라운드로 하나씩, `--max-hours 6`으로 나눠 돌린다.
  - 끝날 때마다 깨어나 이어 돌린다(`/watch-job`).
  - 백그라운드 셸이 메모리 부족으로 죽어도 키 단위로 재개되므로, 같은 명령을 다시 부르면 된다.
  - 표준 출력은 `run/e1-f1b-r0/stdout-*.log`로 보내고 읽지 않는다(정보 차단).
  - 진행은 행 파일의 줄 수와 `seconds`·`peak_mb`·`free_mb`로만 본다.
- **측정 중 금지.** 게이트, 다른 측정, 캠페인, 무거운 에이전트 작업을 하지 않는다. 그래서 그동안 이 저장소의 코드 작업은 멈춘다.
  - 문서만 바꾸는 작업이나, 다른 세션의 dashboard 작업은 가볍다면 할 수 있다. 그 dashboard 게이트도 측정과 겹치지 않게 한다.
- 판정 문서와 기록은 문서만 바뀐다. 그래서 작업 트리 없이 main 트리에서 고친다. 게이트는 승인된 P2 11단계 문구대로 문서만이면 생략할 수 있지만, CI는 push 뒤 확인한다.

## 변경 범위
- C:/dev/auto/code/docs/plans/2026-12-19-powerplan-p2b.md
- C:/dev/auto/code/docs/plans/2026-12-18-powerplan-p2.md
- C:/dev/auto/code/docs/measurements/2026-12-20-e1-verdict.md
- C:/dev/auto/code/docs/decisions.md
- C:/dev/auto/code/docs/operations.md
- C:/dev/auto/code/docs/progress.md
- C:/dev/auto/code/CLAUDE.md

코드, 테스트, 고정 트리 `code-e1`의 파일은 바꾸지 않는다. `code-c3`, `code-f1bconfirm`, `C:/dev/auto/working`, `C:/dev/auto/dashboard`도 바꾸지 않는다.

## 데이터 변경 범위
- C:/dev/qr-data/run/e1-f1b-r0/ — 행 jsonl 세 개, 자 시장 캐시, `tmp/`, `stdout-*.log`, `report.md`.
- 기존 `run/f1b-confirm/`, `run/e1-f1b-r0-trial/`, 연구 장부, validator.db, holdout 데이터는 읽지도 쓰지도 않는다.
  - 예외: 시작 확인이 하네스 setup `run/funnel-power-m4v21.setup.json`의 sha를 읽는다.

## 단계
- [x] 1. 이 계획을 `docs/plans/2026-12-19-powerplan-p2b.md`에 저장한다(`in-progress`). P2 파일은 손대지 않는다(blocked 유지, 13단계에서 닫는다).
- [ ] 2. 시작 직전 점검(읽기만):
  - `--check-only` exit 0
  - 여유 메모리 ≥ 5,000 MB
  - 전원 모드 기록
  - `git -C C:/dev/auto/code-e1 status`가 깨끗함
  - `mkdir -p C:/dev/qr-data/run/e1-f1b-r0`
- [ ] 3. 신호 slow_reversion(씨앗 71): `signal --alpha slow_reversion --experiment e1 --max-hours 6`을 반복해 끝까지 돌린다.
- [ ] 4. 신호 cross(씨앗 71): 같은 방식.
- [ ] 5. neutral(씨앗 71): `null --kind neutral --experiment e1 --max-hours 6` 반복.
- [ ] 6. bootstrap(씨앗 72): 같은 방식.
- [ ] 7. 각 단계 사이에 한 줄 진행 보고를 한다(행 수 / 설계 키 수, 누적 시간, 최소 여유 메모리). 후보·판정 필드는 읽지 않는다.
- [ ] 8. `--experiment e1 --report` → `report.md`.
  - 보고서가 키 누락·중복·digest 불일치를 말하면 멈추고 보고한다.
- [ ] 9. `result-verifier`가 세 jsonl에서 판정 수치를 독립적으로 다시 센다: (a) 귀무 관문, (b) 이득과 McNemar p, (c) 재현 점검, 그리고 보강 2의 두 비율.
- [ ] 10. 판정 문서 `docs/measurements/2026-12-20-e1-verdict.md`:
  - 판정 원문과 잠정 표시(E3까지)
  - 행의 등록 sha와 설정 파일 sha 대조
  - 실측 시간과 전원 모드
  - 관문 검정력 주의(진짜 율 0.0045에서 통과 확률 0.43)
  - "[사후] 판정 아님" 절은 따로 둔다.
  - 날짜는 실제 끝난 날로 바꿔 파일 이름을 정한다(이 계획의 이름은 자리표시).
- [ ] 11. decisions.md "ADR-083 보강 4: E1 잠정 판정", operations §28에 실제 시간 한 줄, progress, CLAUDE.md 지도 한 줄.
- [ ] 12. 커밋(문서만) → push → CI 확인.
- [ ] 13. P2 파일을 닫는다(`status: done`, 비고 "7~11단계는 P2b가 수행"). 그다음 P2b를 마지막으로 닫는다 → 커밋 → push → CI.

## 멈춤 조건
- `--check-only`가 실패하거나, 도구가 exit 3을 낸다. 여유 메모리 부족이면 기다렸다 같은 명령으로 재개하고, 같은 원인으로 2회 연속이면 보고한다.
- 키 누락·중복·digest 불일치.
- (c) 불일치("판정 보류"): 원인 조사 계획을 따로 제시한다.
- 측정이 예상(100시간)의 1.5배를 넘긴다. 이때는 보고하고 계속할지 묻는다.
- 고정 트리 상태가 바뀐다(`git status`가 깨끗하지 않음).

## 리스크
- **노트북 약 4일 점유.** 재부팅하거나 로그오프해도 키 단위로 재개된다. 다만 세션이 끊기면 사용자가 `task:powerplan`으로 다시 시작해야 한다. 재개 명령은 operations §28에 있다.
- **E1이 실패할 수 있다.** 관문 검정력이 낮다. 실패해도 기준은 고치지 않고, ADR-085대로 E7에서 A1 팔을 뺀다.
- **판정 뒤 사후 분석의 유혹.** 등록 규칙의 결과만 판정으로 적는다.
- **판정 문서 날짜는 끝난 날짜다.** 파일 이름이 이 계획과 다를 수 있다. 같은 문서의 새 이름이면 범위 안으로 본다.

## 검증
- `--check-only` exit 0.
- 키 집합 2,034개 완결(`report_problems` 없음).
- `result-verifier`의 재계수가 일치.
- 측정 뒤 `git -C C:/dev/auto/code-e1 status`가 깨끗하고 HEAD가 `3fab4ff`.
- 문서 커밋의 CI run id.
