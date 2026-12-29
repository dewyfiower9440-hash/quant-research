---
status: in-progress
task: tradepath2c
---

# tradepath2c: 모의매매가 백테스트의 실행 규칙으로 주문한다 — 재조정 주기, 거래 밴드, 복리 자기자본 비중, 수수료 상수, 죽은 봉·떠난 종목의 청산

## Context
- `tradepath2b`(닫음, 커밋 `c10a0ee` / `223c219` / `d6b48a4`)로 모의매매의 **가장 새 결정 행의 목표 비중**이 백테스트와 같아졌다.
  그 비중을 **주문으로 바꾸는 규칙**은 아직 다르다. 그래서 `paper/support.py`가 `rebalance_bars != 1`과
  `min_trade_weight != 0`인 전략을 거부한다(통과해도 모의매매로 가지 못한다).
- 조사(2026-12-29, Explore + 코드 확인):
  1. 재조정 주기: `backtest/engines.py:95-104` `rebalance_schedule` = `(decision_ns // bar) % k == 0`(절대 시각 기준, 주석이
     "paper도 같은 봉에서"라고 적는다). 주기 행이 아니면 포지션을 그대로 둔다(`engines.py:270-271`). 모의매매는 매 결정마다
     주문한다.
  2. 거래 밴드: 같은 방향일 때만 `abs(w - q*price/equity) >= min_trade_weight`이면 거래(`engines.py:286-287`). 진입·청산·
     방향 전환은 밴드를 거치지 않는다(`277-285`). 모의매매에는 없다.
  3. 비중의 기준: 엔진은 **복리 자기자본**(`target_q = w*equity/fill`, `engines.py:239, 276`). 모의매매는 고정 명목
     (`capital_each = cfg.capital / len(kept)`, `paper/run.py:565, 582`).
  4. 수수료: 모의매매는 `0.0005`가 코드에 박혀 있다(`paper/run.py:455`); 백테스트는 `CostModel.fee`(기본 0.0005).
  5. 죽은 봉: 엔진은 이월 가격에 `forced_exit_rate` = stress × (fee + 사전 half spread)로 닫는다(`engines.py:75-80, 249-253`).
     모의매매는 목표 0의 보통 주문을 호가에 낸다: 호가가 없으면 체결되지 않고 포지션이 남는다.
  6. 유니버스를 떠나 봉이 끊긴 보유 종목은 `held_without_price`로 이름만 실리고 닫히지 않는다(2b의 남은 차이 (9)).
  7. `loop`의 건강 점검 블록(`paper/run.py:675-685`)은 테스트가 없다(2b 재리뷰의 낮은 지적).
  8. 아무도 부르지 않는 것: `LakeFeed.liquidity`, `select_by_liquidity`, `panel_from_bars`, `panel_from_quotes`,
     `mid_minute_bars`, `plan_portfolio`, `DEFAULT_LIMITS`(테스트만 부른다).
- 사용자 결정(2026-12-29): 시간 손절·ATR 손절은 **`tradepath2d`로 분리**(장부에 포지션별 상태가 필요하다). 그때까지 손절이
  있는 전략은 계속 거부된다.
- 첫 승인 뒤 1단계에서 멈춤 조건에 걸려 다시 제시한다(2026-12-29): 장부의 `fill.liquidity`는 `taker` / `maker`만 받는다
  (`paper/migrations/0001_ledger.sql:45`의 check). 사용자 결정: **열 추가 마이그레이션**(`fill.forced`). 그 밖의 확인은
  조사와 같았다(`rebalance_schedule(market.decisions, k)`, `strategy_fills`의 열, 호가가 없으면 `simulate_fills`는 빈
  목록).

## 목표
통과한 전략(1h / 4h / 1d, 손절 없음)에 대해 모의매매가 (1) 엔진과 같은 봉에서만 재조정하고, (2) 같은 밴드 규칙으로 거래를
건너뛰며, (3) 전략별 복리 자기자본으로 수량을 정하고, (4) 죽은 봉과 유니버스를 떠난 종목의 포지션을 닫는다.
`rebalance_bars`와 `min_trade_weight`의 거부가 사라진다.
비목표: 시간 손절·ATR 손절과 재진입 차단, 청산가(`liq`)(모두 `tradepath2d`); 펀딩 현금흐름·추가 열·조합(`tradepath3`);
괴리·슬리피지 기록, 보정 비용표와 실제 체결의 대조(`tradepath4`); 모의매매 유닛의 설치·시작, 정책 키, 실제 ledger.db /
validator.db / research.db 열기; D0·수집기 변경; `hours()` 호출 비용(4.5초) 줄이기(제안만).

## 선택한 접근
- **순수 규칙 모듈 `paper/rules.py`(새 파일).** I/O 없이 세 함수:
  - `on_schedule(decisions, rebalance_bars) -> bool`: `backtest.engines.rebalance_schedule`을 **그대로 불러** 마지막 값을
    읽는다(식을 복사하지 않는다).
  - `strategy_equity(capital, fills, marks) -> float | None`: 시작 자본 + 체결의 현금흐름(−수량×가격 − 수수료) + 보유 수량 ×
    평가 가격. 보유 종목의 평가 가격이 없으면 `None`(그 전략은 결정하지 않고 요약에 싣는다).
  - `band_holds(weight, held_qty, price, equity, band) -> bool`: 엔진의 조건 그대로(같은 방향이고
    `abs(w - q*price/equity) < band`일 때만 참). 진입·청산·전환은 거짓.
- **tick의 변화(`paper/run.py`).** `target_weights`가 그 결정이 주기 행인지 함께 돌려준다. 주기 행이 아니면 그 전략은
  주문을 내지 않는다(예외: 죽은 봉의 청산은 주기와 무관: 엔진과 같다). 목표 명목 = 비중 × **그 전략의 자기자본**.
  밴드가 잡은 종목은 목표를 지금 수량으로 둔다(주문 없음). 자기자본이 0 이하이면 목표를 모두 0으로 하고 요약
  `equity_exhausted`에 싣는다. 요약에 `off_schedule`, `band_held`, `equity`(전략별)를 더한다.
- **수수료.** `0.0005` 리터럴을 `CostModel().fee`로 바꾼다(값은 같다; 테스트로 묶는다). 모의매매는 **실제 호가에 체결**하므로
  모형의 스프레드·충격 비용을 더 얹지 않는다(이중 계산이 된다). 보정 비용표와의 대조는 `tradepath4`의 괴리 기록이다.
- **강제 청산.** 닫아야 하는데 호가로 체결할 수 없는 포지션(죽은 봉에서 `max_wait` 안에 체결 없음; 유니버스를 떠나 봉과
  호가가 끊긴 종목)은 **마지막으로 알려진 봉 종가**에 `forced_exit_rate(CostModel(), "L1")` × 명목의 비용으로 장부에 닫는다.
  새 마이그레이션 `paper/migrations/0002_fill_forced.sql`이 `fill`에 `forced` 열(0 / 1, 기본 0)을 더한다(열 추가만: 표를
  다시 만들지 않고 기존 행·저널 해시는 그대로다). 강제 체결은 `liquidity` `taker`, `forced` 1로 적고 저널의 fill
  payload에도 `forced`를 싣는다(강제일 때만: 보통 체결의 payload와 해시는 바뀌지 않는다). 요약 `forced_exits`에 센다. 호가가 있으면 지금처럼
  호가에 체결한다(강제 청산은 마지막 수단이다). 마지막 종가조차 없으면(창 안에 봉이 하나도 없음) 닫지 않고
  `held_without_price`에 남긴다.
- **지원 판정.** `rebalance_bars`와 `min_trade_weight`의 거부 두 줄을 지운다. 손절 거부는 그대로.
- **정리.** 건강 점검 블록을 `run_health_check(...) -> int | None`(새 `health_day`)로 떼고 테스트한다. 부르는 곳이 없는
  함수 일곱 개와 그것만 시험하는 테스트를 지운다(**테스트 삭제이므로 훅이 사용자에게 묻는다: 이 계획의 승인에 포함**;
  지우는 테스트 목록을 진행 기록에 적는다. 다른 테스트의 단언은 약하게 하지 않는다).

## 변경 범위
- /home/csh/dev/auto/code/docs/plans/2026-12-29-tradepath2c.md
- /home/csh/dev/auto/code/src/quant_research/paper/rules.py
- /home/csh/dev/auto/code/src/quant_research/paper/run.py
- /home/csh/dev/auto/code/src/quant_research/paper/engine.py
- /home/csh/dev/auto/code/src/quant_research/paper/support.py
- /home/csh/dev/auto/code/src/quant_research/paper/feed.py
- /home/csh/dev/auto/code/src/quant_research/paper/ledger.py
- /home/csh/dev/auto/code/src/quant_research/paper/migrations/0002_fill_forced.sql
- /home/csh/dev/auto/code/tools/paper_smoke.py
- /home/csh/dev/auto/code/tests/paper/*.py
- /home/csh/dev/auto/code/docs/decisions.md
- /home/csh/dev/auto/code/docs/operations.md
- /home/csh/dev/auto/code/docs/failures.md
- /home/csh/dev/auto/code/docs/progress.md
- /home/csh/dev/auto/code/CLAUDE.md

## 데이터 변경 범위
- 없음. 실제 자료·DB를 읽거나 쓰지 않는다(테스트는 임시 폴더). 배포 없음(모의매매 유닛은 설치돼 있지 않다). 외부 요청 없음.

## 가정
- 통과 전략이 없어 모의매매는 돌고 있지 않다: 돌고 있는 것을 바꾸지 않는다.
- 실제 ledger.db가 있더라도 이 계획은 열지 않는다: 마이그레이션은 모의매매 프로세스가 다음에 장부를 열 때
  (`PaperLedger.open` → `adapters.sqlite.migrate`) 적용된다. 열 추가는 되돌릴 필요가 없는 변경이다(옛 코드는 그 열을
  읽지 않는다).
- 전략별 시작 자본은 지금처럼 `cfg.capital / 승인 전략 수`다. 전략 수가 바뀌면 기존 전략의 시작 자본도 바뀐다(기존 동작;
  고정은 `tradepath4`의 장부 작업으로 넘기고 ADR에 남은 차이로 적는다).
- push는 이 승인에 포함된다. 리뷰 보고가 승인을 끊으므로 `task:tradepath2c` 줄이 몇 번 필요하다. 계획은 마지막 편집으로
  닫는다.

## 단계
- [x] 1. 이 계획을 `docs/plans/2026-12-29-tradepath2c.md`로 저장한다(`in-progress`). 조사 보고의 핵심을 코드에서 다시
  확인한다(`rebalance_schedule`의 입력이 `Market.decisions`인지, `ledger.fill`의 `liquidity` 타입과 스키마 제약,
  `strategy_fills`의 열, `simulate_fills`가 호가 없을 때 내는 것). 어긋나면 멈추고 계획을 다시 제시한다.
- [x] 2. `paper/rules.py`. 테스트 먼저: 주기(1h / 4h / 1d × k 1, 2, 6, 24: 엔진의 `rebalance_schedule` 전체 배열의 마지막
  값과 같음), 자기자본(체결 없음 = 시작 자본, 이익·손실·수수료, 평가 가격 없음 = None), 밴드(엔진 조건의 경우표: 같은
  방향 안·밖·경계, 진입, 청산, 전환, 밴드 0). 구현 → 대상 테스트.
- [x] 3. tick: 주기 행이 아니면 주문 없음, 자기자본 기준 수량, 밴드, 요약 필드. 테스트 먼저(지금 실패를 확인): k = 2인
  전략이 홀수 봉에 주문하지 않음, 이익이 난 뒤 같은 비중의 수량이 커짐, 밴드 안의 변화에 주문 없음·청산은 밴드 무시,
  자기자본 0 이하, 평가 가격 없는 보유. 수수료 상수(테스트: `CostModel().fee`와 같음).
- [x] 4. 강제 청산: 죽은 봉에서 호가 체결이 없을 때와 떠난 종목. 테스트 먼저: 호가가 있으면 호가 체결(강제 아님), 없으면
  마지막 종가에 `forced`로 닫히고 비용 = `forced_exit_rate` × 명목, `forced_exits` 집계, 종가조차 없으면 남고 이름이 실림,
  다음 tick에 다시 닫으려 하지 않음(이미 0). 마이그레이션: 0001만 적용된 장부(행이 있는 상태)에 0002가 적용되고 옛 행은
  `forced` 0, 저널 사슬 검증(`verify_chain`) 통과, `fill`의 불변 트리거는 그대로.
- [x] 5. 지원 판정에서 두 거부 삭제(테스트 갱신: 그 전략들이 이제 지원됨; 손절 거부는 그대로). 건강 점검 블록 추출과
  테스트. 안 쓰는 함수 일곱 개와 그 전용 테스트 삭제. `tools/paper_smoke.py` 맞춤(`uv run pyright tools/paper_smoke.py`).
- [x] 6. 기록: ADR-091(모의매매의 실행 규약: 주기·밴드·자기자본·수수료·강제 청산, 남은 차이 = 체결 가격(호가 vs
  `exec_open`), 평가 가격(가장 새 시간 봉 종가), 시작 자본의 재분배, 손절 = 2d), `docs/operations.md` §44(요약의 새 필드와
  대응), `docs/failures.md`(필요하면), `CLAUDE.md` 항목, `docs/progress.md`.
- [ ] 7. 게이트 → `code-reviewer`(2~5단계) → `docs-drift` → 반영(`task:tradepath2c` 줄 뒤) → 게이트 → 커밋 → push → CI.
- [ ] 8. 계획 닫기(`status: done`, 마지막 편집; `docs/progress.md` 먼저) → 게이트 → 커밋 → push → CI → 보고와
  `tradepath2d` 제시.

## 멈춤 조건
- 1단계에서 조사 보고가 코드와 어긋난다. 열 추가로 끝나지 않는 장부 변경(표 다시 만들기, 저널 형식 변경)이 필요하다.
- 엔진의 규칙을 모의매매에서 같은 뜻으로 구현할 수 없는 차이가 드러난다: 차이를 적고 계획을 다시 제시한다(허용 폭이나
  예외를 넣어 통과시키지 않는다).
- 같은 게이트 실패 2회. 범위 밖 파일(특히 `backtest/**`, `validator/**`, `strategy/**`: 연구 경로)의 수정이 필요하다.

## 리스크와 대응
- **강제 청산은 가상의 체결이다.** 실제 호가 없이 장부에 닫는다. 백테스트와 같은 규칙이고, `forced`로 표시·집계해 실제
  체결과 섞이지 않게 한다. 호가가 있으면 쓰지 않는다.
- **경로 전체의 동등성은 증명하지 않는다.** 규칙 단위(주기·밴드·수량 식)는 엔진과 같음을 테스트로 묶지만, 체결 가격이
  다르므로(호가 vs 다음 구간 시가) 포지션 경로는 백테스트와 벌어진다: ADR-091의 남은 차이로 적고 `tradepath4`의 괴리
  기록으로 잰다.
- **연구 경로를 건드리지 않는다.** `backtest.engines`의 함수는 가져다 쓰기만 한다. 실험 키·N·판정에 영향 없음.
- **테스트 삭제.** 지우는 것은 지우는 함수만 시험하는 테스트다. 목록을 기록하고 보고에 싣는다.
- 되돌리기 = 커밋 되돌림(돌고 있는 유닛·자료 변경 없음).

## 영향 범위
- 모의매매의 주문 시점·수량·거부 목록·요약 필드, 장부 스키마의 열 하나(`fill.forced`, 마이그레이션 0002). 공개 API·catalog·연구와
  validator의 경로는 바뀌지 않는다.

## 검증
- 테스트가 먼저 실패하고 구현 뒤 통과한다. 주기는 엔진의 함수 값과, 밴드는 엔진 조건의 경우표와, 수수료와 강제 청산
  비용은 `CostModel` / `forced_exit_rate`의 값과 같음을 테스트가 묶는다.
- 게이트 전체(커밋마다, 그대로·단독·전면 실행), `uv run pyright tools/paper_smoke.py`, push로 시작된 `ci` run id.

## 뒤의 계획(이 승인에 들어 있지 않다)
- `tradepath2d`: 시간 손절·ATR 손절·재진입 차단(장부에 포지션별 상태). `tradepath3`, `tradepath4`, 벌크 유니버스 이식:
  앞 계획에 적은 그대로.

## 진행 기록
