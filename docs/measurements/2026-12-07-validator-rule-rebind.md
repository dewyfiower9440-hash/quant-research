# 검증기 epoch 2 예산의 규칙 재묶기 기록 (2026-12-07, task `rebindrec`)

- 성격: 운영 기록이다. 측정이나 판정이 아니다. `docs/operations.md` §24의 절차(ADR-076 보강 2, 사용자 결정 2026-12-07: DB 구조는 그대로 두고 기록은 저장소에 남긴다)에 따라 적는다.
- 실행한 사람: 사용자(`C:/dev/auto/code`, main). 아래 출력과 값은 사용자가 전달한 그대로다. 이 기록을 쓴 세션이 직접 확인한 것은 "기록 시점의 확인" 절에 따로 적었다.
- 한 일: 운영 `validator.db`의 epoch 2 예산을 옛 규칙 해시 `9755de81…ad5c`(ADR-042, `STRESS_VERSION` 2)에서 새 규칙 해시 `6f442c6d…cb8f`(ADR-076 안 B: lag 스트레스도 H0 기각, `STRESS_VERSION` 3)로 다시 묶었다. 예산은 쓰인 적이 없다(used 0, 제출 0, 판정 0).

## 1. 실행 시각과 커밋
- 실행 시각: **2026-12-07 05:39Z**(14:39 KST). 백업 파일 이름의 시각은 `20261207T053911Z`다.
- 그때의 main 커밋: **`679d32299374772df20968a94e767107ef723545`**(`679d322`). 사용자가 그 폴더에서 게이트를 통과시키고(2098 passed, 커버리지 95.31%) push한 뒤다. 재묶기는 main 반영 직후에 했다(§24의 순서).

## 2. 사전 확인
- 보정표: `uv run python tools/run_validator.py --check-calibration`의 출력
  ```
  {"calibration": "cost-cal-v1:ecb38effb8f1", "symbols": 102, "cells": 1435, "impact_k": 74}
  ```
- **재묶기 전에 확인한 대기 검증 요청 수: 0.** §24의 읽기 전용 명령(research.db `validation_request`의 행 수와 서로 다른 규칙 해시 수)의 출력은 `(0, 0)`이다.

## 3. dry-run 출력 (`uv run python tools/rebind_validator_rule.py`, 한 줄 그대로)
```
{"db": "C:\\dev\\qr-data\\meta\\validator.db", "epoch": 2, "expected_old": "9755de81269ab9340f2a49378b2700080cadb21e10b23b2f822f1a8bdc87ad5c", "new": "6f442c6dd2a6c0d492b1982527f0f03cc79779f270acd957e456b0e4b0decb8f", "state": {"epoch": 2, "k": 20, "used": 0, "rule_hash": "9755de81269ab9340f2a49378b2700080cadb21e10b23b2f822f1a8bdc87ad5c", "submissions": 0, "verdicts": 0}, "would_change": true, "problem": null, "applied": false, "backup": null}
```
- `state.rule_hash`는 `expected_old`와 같은 값이다(터미널 원본 출력 기준. 처음 전달받은 문자열에는 `9755de81…`로 줄여져 있었고, 사용자가 전체 값을 다시 알려 줘 바로잡았다).

## 4. `--apply` 출력 (`uv run python tools/rebind_validator_rule.py --apply`, 한 줄 그대로)
```
{"db": "C:\\dev\\qr-data\\meta\\validator.db", "epoch": 2, "expected_old": "9755de81269ab9340f2a49378b2700080cadb21e10b23b2f822f1a8bdc87ad5c", "new": "6f442c6dd2a6c0d492b1982527f0f03cc79779f270acd957e456b0e4b0decb8f", "state": {"epoch": 2, "k": 20, "used": 0, "rule_hash": "6f442c6dd2a6c0d492b1982527f0f03cc79779f270acd957e456b0e4b0decb8f", "submissions": 0, "verdicts": 0}, "would_change": true, "problem": null, "applied": true, "backup": "C:\\dev\\qr-data\\backups\\validator\\validator-20261207T053911Z-pre-rebind.db"}
```
- `applied: true`, 적용 뒤 `state.rule_hash`가 새 해시다. k 20·used 0·제출 0·판정 0은 그대로다.

## 5. 백업
- 전체 경로: `C:\dev\qr-data\backups\validator\validator-20261207T053911Z-pre-rebind.db`(변경 전 사본)
- SHA-256: `94EC68122121AC324B689189ACD1BE6C33ACA92526521C0A470517877686C48B`
- 백업 파일은 커밋하지 않는다(데이터는 저장소 밖).

## 기록 시점의 확인 (이 기록을 쓴 세션, 읽기만)
- 백업 파일이 그 경로에 있다(65,536바이트, 수정 시각 2026-12-07 14:39:11 KST). `sha256sum`으로 다시 계산한 값이 위 SHA-256과 같다(대소문자만 다름).
- `C:/dev/auto/code`의 main과 `origin/main`은 둘 다 `679d322`다. 그 폴더의 미커밋은 `docs/plans/2026-12-07-causesim.md`(추적 안 됨) 하나다.
- 운영 `validator.db`는 이 세션에서 열지 않았다. 적용 뒤 상태는 `--apply` 출력으로만 안다.

## 다음
- M2 재확인(씨앗 67, `--strength-zero` 먼저) → 탐침(씨앗 64). 절차는 `docs/operations.md` §24.
