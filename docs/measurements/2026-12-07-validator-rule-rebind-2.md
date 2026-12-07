# 검증기 epoch 2 예산의 규칙 재묶기 기록, 두 번째 (2026-12-07, task `adr076c4`)

- 성격: 운영 기록이다. 측정이나 판정이 아니다. `docs/operations.md` §24의 절차(ADR-076 보강 2·3; DB 구조는 그대로 두고 기록은 저장소에 남긴다)에 따라 적는다.
- 실행한 사람: 사용자(`C:/dev/auto/code`, main). 아래 출력과 값은 사용자가 전달한 그대로다. 이 기록을 쓴 세션은 운영 `validator.db`와 백업 파일을 열지 않았다.
- 한 일: 운영 `validator.db`의 epoch 2 예산을 다시 묶었다.
  - 옛 규칙: `6f442c6dd2a6c0d492b1982527f0f03cc79779f270acd957e456b0e4b0decb8f`(ADR-076 보강 2, 안 B, `STRESS_VERSION` 3)
  - 새 규칙: `cd87ba40a31843a377ddbf6f5e52a1e9328f82e0b83b42b24b04071bdecfce09`(ADR-076 보강 3, C4(0.25), `STRESS_VERSION` 4)
  - 예산은 쓰인 적이 없다(used 0, 제출 0, 판정 0).
- 이 예산의 이력:
  - 첫 재묶기: `9755de81269ab9340f2a49378b2700080cadb21e10b23b2f822f1a8bdc87ad5c`(ADR-042) → `6f442c6dd2a6c0d492b1982527f0f03cc79779f270acd957e456b0e4b0decb8f`, 2026-12-07 05:39Z(`docs/measurements/2026-12-07-validator-rule-rebind.md`).
  - 두 번째: 이 기록.

## 1. 실행 시각과 커밋
- 실행 시각: **2026-12-07 12:47Z**(21:47 KST). 백업 파일 이름의 시각은 `20261207T124742Z`다.
- 그때의 main 커밋: **`127216699a155122ac1dcc3d436e7fd588314dfb`**(`1272166`). 사용자가 `adr076c4`를 fast-forward로 반영하고, 그 폴더에서 게이트를 통과시키고(2211 passed, 커버리지 95.35%) push한 뒤다. 같은 커밋의 CI는 run 47821368510 success다(브랜치 push).

## 2. 사전 확인
- 보정표: `uv run python tools/run_validator.py --check-calibration`의 출력
  ```
  {"calibration": "cost-cal-v1:ecb38effb8f1", "symbols": 102, "cells": 1435, "impact_k": 74}
  ```
- **재묶기 전에 확인한 대기 검증 요청 수: 0.** §24의 읽기 전용 명령(research.db `validation_request`의 행 수와 서로 다른 규칙 해시 수)의 출력은 `(0, 0)`이다.

## 3. dry-run 출력 (`uv run python tools/rebind_validator_rule.py`, 한 줄 그대로)
```
{"db": "C:\\dev\\qr-data\\meta\\validator.db", "epoch": 2, "expected_old": "6f442c6dd2a6c0d492b1982527f0f03cc79779f270acd957e456b0e4b0decb8f", "new": "cd87ba40a31843a377ddbf6f5e52a1e9328f82e0b83b42b24b04071bdecfce09", "state": {"epoch": 2, "k": 20, "used": 0, "rule_hash": "6f442c6dd2a6c0d492b1982527f0f03cc79779f270acd957e456b0e4b0decb8f", "submissions": 0, "verdicts": 0}, "would_change": true, "problem": null, "applied": false, "backup": null}
```
- `state.rule_hash`는 `expected_old`와 같다. `new`는 이 커밋의 `DecisionRule().hash()`(테스트 고정값)와 같다.

## 4. `--apply` 출력 (`uv run python tools/rebind_validator_rule.py --apply`, 한 줄 그대로)
```
{"db": "C:\\dev\\qr-data\\meta\\validator.db", "epoch": 2, "expected_old": "6f442c6dd2a6c0d492b1982527f0f03cc79779f270acd957e456b0e4b0decb8f", "new": "cd87ba40a31843a377ddbf6f5e52a1e9328f82e0b83b42b24b04071bdecfce09", "state": {"epoch": 2, "k": 20, "used": 0, "rule_hash": "cd87ba40a31843a377ddbf6f5e52a1e9328f82e0b83b42b24b04071bdecfce09", "submissions": 0, "verdicts": 0}, "would_change": true, "problem": null, "applied": true, "backup": "C:\\dev\\qr-data\\backups\\validator\\validator-20261207T124742Z-pre-rebind.db"}
```
- `applied: true`이고, 적용 뒤 `state.rule_hash`는 새 해시다. k 20, used 0, 제출 0, 판정 0은 그대로다.

## 5. 백업
- 전체 경로: `C:\dev\qr-data\backups\validator\validator-20261207T124742Z-pre-rebind.db`(변경 전 사본, 예산이 `6f442c6dd2a6c0d492b1982527f0f03cc79779f270acd957e456b0e4b0decb8f`에 묶인 상태)
- SHA-256: `E048E3EA7E71651115717F5D784FB13C29FC8C0892B783985B1C8C80490ACBB2`. 사용자가 `certutil -hashfile … SHA256`로 계산해 전달한 값이고, 이 세션은 다시 계산하지 않았다.
- 백업 파일은 커밋하지 않는다(데이터는 저장소 밖).

## 다음
- M2 재확인(씨앗 68, 새 상태 파일 `funnel-power-m2-v4.jsonl`, `--strength-zero` 먼저). 절차는 `docs/operations.md` §24다.
- 탐침(씨앗 64)은 다시 돌리지 않는다. 이미 끝났고(not_reproduced, 사용자 전달), 탐침은 검증기 판정을 쓰지 않아 규칙 변경과 무관하다.
