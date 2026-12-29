---
status: in-progress
task: tradepath3a
---

# tradepath3a: 모의매매가 엔진의 청산과 펀딩 현금흐름을 따른다 (마크 1분봉·펀딩 정산 수집 포함)

## Context
- `tradepath2d`(닫음, 커밋 `4015fa8` / `6b5c932`)까지로 모의매매는 목표 비중·주기·밴드·자기자본·죽은 봉·강제 청산·손절을
  엔진의 규칙으로 따른다. 남은 실질 차이 둘(ADR-092 남는 차이 3, ADR-091): **엔진의 청산이 없다**(백테스트가 청산했을
  포지션을 계속 든다)와 **펀딩 현금흐름이 없다**(`paper/run.py` `_empty_funding()`; 자기자본에 펀딩이 빠진다).
- 사용자 결정(2026-12-29): `tradepath3`는 나눈다. 이 계획 `3a` = 청산 + 펀딩. 추가 열 = `3b`, 조합 = `3c`(각자 계획).
- 엔진의 규칙(코드 확인, 2026-12-29):
  1. 청산가: `costs.liquidation_price(entry, side, leverage, maintenance_margin)`(`backtest/costs.py:133-137`),
     레버리지 `max(|w| * n_universe, 1e-12)`(`engines.py:83-85`, `n_universe = spec.universe.n`), 유지 증거금 0.01,
     청산 수수료 0.005(`costs.py:41-42`). 진입·전환 때만 정한다(`engines.py:284`; 같은 방향 재조정은 그대로).
  2. 판정: 펀딩 뒤, 매 구간(주기 밖 포함), L1에서만, **마크** 고저로(`engines.py:300-310`): 롱 `mark_low <= liq`,
     숏 `mark_high >= liq`. 적중: 청산가에 체결, 수수료 = 0.005 × |q| × liq, `blocked = side`, 그 구간의 ATR 손절은
     건너뛴다. 마크가 NaN이면 청산 없음.
  3. 마크 고저는 1분 마크 봉을 실행 구간 [결정 + 지연, 다음 결정 + 지연)으로 모은 것(`backtest/panel.py:188-197`).
  4. 펀딩: 정산마다 `funding_payment(q, mark, rate) = -q * mark * rate`(`costs.py:128-130`, `engines.py:295-299`),
     가격은 **정산이 든 분의 마크 시가**, 없으면 지수, 없으면 선물 시가(`panel.py:650-680` `settlement_prices`),
     정산은 그 시각이 든 구간의 포지션에 적용(`market.py:308-343`).
- 실시간 자료의 사실: D0·T0 어디에도 마크 고저와 정산 기록이 없다. D0 `1m`의 `premiumIndex`는 분당 한 점이고 저장만
  된다. 공식 문서(2026-12-29 조회): `GET /fapi/v1/markPriceKlines`는 가중치 1(limit < 100) / 2 / 5 / 10, 응답 12칸에서
  1~4가 시·고·저·종이고 거래량 칸은 "Ignore"; `GET /fapi/v1/fundingRate`는 가중치가 아닌 IP 한도(limit <= 200이면
  `fundingInfo`와 공유 500 / 5분), 필드 `fundingTime`·`fundingRate`·`markPrice`. `symbol` 생략 동작과 `markPrice`의
  정확한 시점은 문서에 없다(미확인).
- 장부의 사실: `fill.forced`는 `check (forced in (0, 1))`(`paper/migrations/0002_fill_forced.sql`), 저널 kind는
  check 제약(`note` 사용 가능), 현금흐름 표는 없다. `stop_state`는 손절이 있는 전략에만 쓰인다.

## 목표
(1) D0가 현재 유니버스 종목의 마크 1분봉과 펀딩 정산 기록을 모은다(등록하지 않는 소스: 연구·validator는 읽지 않는다).
(2) 모의매매가 모든 전략의 포지션에 엔진과 같은 식의 청산가를 두고, 진입 뒤의 마크 1분봉이 건드리면 장부에서 청산가에
닫고 그 방향을 차단한다. (3) 모의매매가 정산마다 엔진과 같은 식의 펀딩 현금흐름을 장부에 적고 전략 자기자본에 넣는다.
비목표: 펀딩 **신호** 열(`funding_rate`)과 그 밖의 추가 열(`3b`); 조합(`3c`); 전략별 시작 자본 고정·괴리 기록
(`tradepath4`); 마크 봉의 과거 소급(진입 뒤 구간만 필요하다); 모의매매 유닛 설치·시작, 정책 키, 실제
ledger.db / validator.db / research.db 열기; 연구 경로(`backtest/**`, `validator/**`, `strategy/**`,
`data/access.py`, `data/lake.py`) 수정.

## 선택한 접근
- **수집(D0).** 기존 `binance-klines-1m` 작업의 구조(`d0/jobs.py` `job_binance_klines_1m`, `_KlineSink`, `_KlinePace`,
  종목별 커서, `run/universe-symbols.json`)를 그대로 따른 작업 둘:
  - `binance-mark-klines-1m`: 소스 `binance.mark_klines_1m`, 종목별 커서 뒤의 닫힌 1분봉(첫 실행은 시작 시각 − 2시간부터;
    소급 없음). 매시 한 번, **자기 분**(정방향 체결봉의 hh:01~04 뒤; 1단계에서 `d0/budget.py`의 표로 분을 정한다)에
    `kline_share`와 같은 방식의 몫만 쓴다. D0 상한 120은 그대로.
  - `binance-funding-settled`: 소스 `binance.funding_settled`, 종목별 `fundingRate`(커서 뒤, limit 100 이하), 매시 한 번.
    공유 한도 500 / 5분에 대해 자기 장부로 5분당 호출 수를 센다(1단계에서 정한 값, 한도의 절반 이하).
  - 두 작업 모두 자기 타이머로만 돈다(`--loop`에 넣지 않는다), 실패 3회 연속이면 그 주기를 끝낸다(기존 `_KlinePace`).
- **읽기(모의매매).** `paper/klines.py`의 파일 읽기를 소스 이름을 받는 형태로 일반화해 마크 1분봉을 **분 단위로**
  읽는다(시간 봉으로 모으지 않는다: 엔진의 구간은 결정 + 지연 기준이라 시간 봉과 어긋난다). 정산 기록은 작은 JSONL
  읽기(`paper/feed.py`). `MarketFeed`에 `mark_minutes` / `settlements`를 더한다(테스트 피드는 빈 것을 준다).
- **순수 규칙(`paper/rules.py`).** 엔진의 함수를 **가져다 쓴다**(`backtest.costs.liquidation_price`,
  `funding_payment`, `CostModel().maintenance_margin` / `liquidation_fee`): 식을 다시 쓰지 않는다.
  `liq_price(entry_price, side, weight, n_universe)`, `liquidated(side, liq, lows, highs)`,
  `funding_cash(fills, settlement)`(정산 시각의 보유 수량 × 마크 × 비율).
- **상태(장부, 마이그레이션 0004; 열·표 추가만).** `stop_state`에 `liq_price`와 `liq_evaluated_ns`(분 커서) 열,
  `fill`에 `liquidated integer not null default 0 check (liquidated in (0, 1))` 열, 새 표
  `funding_payment(spec_hash, symbol, event_ns, rate, price, price_source, qty, amount, 기본 키 (spec_hash, symbol,
  event_ns))`. 바뀔 때 저널은 기존 kind `note`(ref `liq:...` / `funding:...`). `stop_state`는 이제 **모든 전략**에 쓴다
  (손절 없는 전략은 청산가와 차단만).
- **tick.**
  - 청산가: 새 진입(체결에서 읽은 진입, `rules.entries`)의 청산가 = 진입 주문의 평균 체결가와 **진입 결정 행의 목표
    비중**(`targets.weight`, 창 안)으로. 비중 행이 창에 없으면 `liq_unplaced`에 이름을 싣는다(손절가와 같은 규약).
  - 판정: 매 tick(결정이 같아도), 진입 결정 뒤이고 분 커서 뒤인 마크 1분봉의 고저로. 늦게 온 분은 뒤 tick이 읽는다.
    엔진의 순서대로 **청산이 ATR 손절보다 먼저**다. 적중하면 장부에서 닫는다: 가격 = 청산가, 수수료 = 0.005 × 명목,
    `fill.liquidated = 1`, `blocked = side`(차단 해제는 2d의 경로 그대로). 호가 주문으로 내지 않는다: 청산은 전략의
    주문이 아니라 거래소가 하는 것이고 엔진도 청산가에 체결한다(가상의 체결임을 장부와 요약이 말한다).
  - 펀딩: 매 tick, 아직 적지 않은 정산마다 그 시각의 전략별 보유 수량으로 현금흐름을 적는다. 가격은 엔진의 규칙대로
    그 분의 마크 시가, 없으면 정산 기록의 `markPrice`(모의매매만의 대체, `price_source`에 적는다; 지수 봉은 모으지
    않는다). `rules.strategy_equity`가 그 합을 더한다.
  - 요약: `liquidations`, `liq_unplaced`, `liq_unevaluated`(보유 중인데 마크 분이 결정 뒤 일정 시간 넘게 없는 종목),
    `funding`(전략별 이번 tick에 적은 금액), `funding_missing`(정산 기록이 있어야 할 시각을 지났는데 없는 보유 종목).
- **지원 판정은 바꾸지 않는다**(추가 열·조합은 계속 거부).

## 남는 차이(ADR-093에 적는다; 허용 폭으로 덮지 않는다)
1. 청산의 시점: 엔진은 건드린 구간 안, 모의매매는 그 분이 수집된 뒤의 tick(마크 봉은 시간당 한 번 온다: 최대 한 시간
   남짓 늦다). 그 사이의 주문·손익은 엔진과 다르다.
2. 청산가의 기준: 엔진은 결정 가격과 그 결정의 비중, 모의매매는 실제 체결 평균과 진입 결정 행의 비중. 실제 계정의
   증거금 방식(격리 / 교차)은 실거래 리허설의 결정이고 여기서는 엔진의 모델(격리, 자기자본 / n)을 따른다.
3. 펀딩 가격: 마크 시가가 없을 때의 대체가 엔진(지수 → 선물 시가)과 다르다(정산 기록의 `markPrice`).
4. REST 마크 봉 대 벌크 마크 봉의 값 일치는 확인하지 않는다(겹치는 구간이 보류 구간이다; ADR-090과 같다).
5. 정산 시각의 보유 수량은 체결 시각 기준이다(엔진은 구간 기준).

## 변경 범위
- /home/csh/dev/auto/code/docs/plans/2026-12-29-tradepath3a.md
- /home/csh/dev/auto/code/src/quant_research/d0/jobs.py
- /home/csh/dev/auto/code/src/quant_research/d0/budget.py
- /home/csh/dev/auto/code/src/quant_research/d0/cli.py
- /home/csh/dev/auto/code/src/quant_research/d0/store.py
- /home/csh/dev/auto/code/src/quant_research/paper/klines.py
- /home/csh/dev/auto/code/src/quant_research/paper/feed.py
- /home/csh/dev/auto/code/src/quant_research/paper/rules.py
- /home/csh/dev/auto/code/src/quant_research/paper/run.py
- /home/csh/dev/auto/code/src/quant_research/paper/ledger.py
- /home/csh/dev/auto/code/src/quant_research/paper/migrations/0004_liquidation_funding.sql
- /home/csh/dev/auto/code/deploy/systemd/qr-d0-binance-mark-klines-1m.timer
- /home/csh/dev/auto/code/deploy/systemd/qr-d0-binance-funding-settled.timer
- /home/csh/dev/auto/code/tools/install_systemd_units.sh
- /home/csh/dev/auto/code/tools/paper_smoke.py
- /home/csh/dev/auto/code/tests/d0/*.py
- /home/csh/dev/auto/code/tests/paper/*.py
- /home/csh/dev/auto/code/tests/deploy/*.py
- /home/csh/dev/auto/code/docs/d0.md
- /home/csh/dev/auto/code/docs/decisions.md
- /home/csh/dev/auto/code/docs/operations.md
- /home/csh/dev/auto/code/docs/failures.md
- /home/csh/dev/auto/code/docs/progress.md
- /home/csh/dev/auto/code/docs/measurements/2026-12-29-tradepath3a-endpoints.md
- /home/csh/dev/auto/code/CLAUDE.md

## 데이터 변경 범위
- /home/csh/dev/qr-d0-env (재빌드: `tools/build_runtime_env.sh d0`, csh로)
- /home/csh/.config/systemd/user/qr-d0-binance-mark-klines-1m.timer (설치, csh의 유닛)
- /home/csh/.config/systemd/user/qr-d0-binance-funding-settled.timer (설치, csh의 유닛)
- /home/csh/dev/qr-data 아래 D0의 새 소스 두 개의 파일과 커서 상태(D0 작업이 쓴다; Claude는 파일 이름·크기·행 수만 본다)
- 외부 요청: Binance 공개 엔드포인트 둘(키 없음). 1단계의 시험 호출은 종목 하나씩, 각 3회 이하.

## 가정
- 통과 전략이 없어 모의매매는 돌고 있지 않다. 마이그레이션 0004는 프로세스가 다음에 장부를 열 때 적용된다.
- D0 환경 재빌드와 새 타이머 두 개의 설치·시작은 이 승인에 포함된다(`tradepath2a`와 같은 절차). 기존 D0 타이머는
  재빌드 동안만 멈췄다 다시 켠다(이 계획이 이름으로 든 유닛: `qr-d0-*.timer`). T0 수집기는 건드리지 않는다.
- push는 이 승인에 포함된다. 리뷰 보고가 승인을 끊으므로 `task:tradepath3a` 줄이 몇 번 필요하다. 계획은 마지막 리뷰
  반영 뒤 마지막 편집으로 닫는다.

## 단계
- [x] 1. 계획 저장(`in-progress`). 확인: (a) 두 엔드포인트의 실제 응답 한 건씩(마크 봉의 거래량 칸 값, `fundingRate`의
  `fundingTime` 밀리초·`markPrice`·`symbol` 필수 여부)과 가중치 헤더 → `docs/measurements/2026-12-29-tradepath3a-endpoints.md`;
  (b) `d0/budget.py`에서 두 작업의 분과 몫; (c) `prepare`의 목표 비중이 `_empty_funding()`에 달려 있지 않음;
  (d) `strategy_equity`·건강 점검·모니터에서 현금을 읽는 곳 전부. 어긋나면 멈추고 다시 제시한다.
- [x] 2. D0 작업 둘(테스트 먼저: 커서, 닫힌 봉만, 몫과 한도, 3회 실패, 다른 작업이 도는 분에는 묻지 않음, 응답 형식
  오류), 타이머 유닛과 설치 스크립트, `docs/d0.md`. 게이트 → `code-reviewer` → 반영 → 커밋 → push → CI.
- [ ] 3. 배포: `qr-d0-env` 재빌드, 타이머 설치·시작, 첫 두 주기의 파일 이름·행 수·`ip_used_1m_max` 확인(값은 읽지
  않는다), 결과를 측정 문서에.
- [ ] 4. `paper/rules.py`의 세 함수. 테스트 먼저, **엔진과 묶는다**: 마크가 청산가에 닿는 무작위 시장에서
  `run_event`의 `liquidations`·`stops`·`entries`·`position_bars`와 펀딩 합계가 규칙 함수의 걷기와 같음(신호를 봉마다
  새로 뽑는 경우 포함: 2d 재리뷰의 교훈).
- [ ] 5. 장부: 마이그레이션 0004, 읽기·쓰기, 저널. 테스트: 0003까지의 행 있는 장부에 적용, `verify_chain`,
  같은 정산을 두 번 적지 않음.
- [ ] 6. 읽기: 마크 분과 정산 기록(`klines.py` 일반화, `feed.py`). 테스트: 깨진 파일·중복·빈 소스.
- [ ] 7. tick: 청산가 → 청산 판정(ATR보다 먼저) → 펀딩 → 자기자본. 테스트 먼저(실패 확인): 청산이 장부에서 닫히고
  차단됨, 재시작 뒤 유지, 늦게 온 마크 분, 마크 없음(청산 없음·`liq_unevaluated`), 정산 한 번만, 정산 시각의 수량,
  손절 없는 전략의 상태, `stop_step` 전체를 엔진과 걷기.
- [ ] 8. 기록: ADR-093, `docs/operations.md` §46, `CLAUDE.md`, `docs/progress.md`. 게이트 → `code-reviewer` →
  `docs-drift` → 반영 → 게이트 → 재리뷰 → 커밋 → push → CI.
- [ ] 9. 계획 닫기(마지막 편집) → 게이트 → 커밋 → push → CI → 보고와 `tradepath3b` 제시.

## 멈춤 조건
- 1단계의 응답·한도·코드가 조사와 어긋난다(예: `fundingRate`를 이 한도 안에서 종목별로 받을 수 없다).
- D0의 분당 상한 120 안에 두 작업의 자리가 없다. 3단계에서 기존 D0 작업의 실패나 `ip_used_1m_max`의 상승이 보인다
  (그러면 새 타이머 둘을 멈추고 보고한다).
- 열·표 추가로 끝나지 않는 장부 변경이 필요하다. 연구 경로 수정이 필요하다. 같은 게이트 실패 2회.
- 엔진의 청산·펀딩을 같은 뜻으로 구현할 수 없는 차이가 위 1~5 밖에서 드러난다.

## 리스크와 대응
- **D0 한도**: 새 작업은 자기 분과 자기 몫만 쓴다; 3단계에서 실측으로 확인하고, 문제가 보이면 새 타이머만 멈춘다
  (되돌리기 = 타이머 두 개 disable; 기존 수집은 그대로).
- **청산은 가상의 체결이다**: `fill.liquidated`로 표시하고 손익 보고에서 나눠 읽게 한다(강제 청산과 같다).
- **마크 봉이 늦거나 끊기면 청산이 늦거나 꺼진다**: `liq_unevaluated`로 이름을 싣는다(말없이 꺼지지 않는다).
- 경로 전체의 동등성은 여전히 증명하지 않는다(`tradepath4`의 괴리 기록).
- 코드 되돌리기 = 커밋 되돌림. 장부는 열·표 추가만이라 옛 코드가 읽는 데 지장 없다.

## 영향 범위
- D0의 작업 목록·타이머·예산 표, 모의매매의 피드·장부(열 3, 표 1)·요약 필드·자기자본. 연구·validator 경로, 실험 키,
  N, 판정, catalog 등록은 그대로.

## 검증
- 테스트가 먼저 실패하고 구현 뒤 통과. 규칙과 `stop_step`은 `run_event`의 결과와 같은 입력에서 묶는다.
- 게이트 전체(커밋마다, 그대로·단독·전면 실행), `uv run pyright tools/paper_smoke.py`, push로 시작된 `ci` run id.
- 배포: 타이머 상태, 새 소스의 파일 이름·행 수, `d0.run_done`의 `ip_used_1m_max`.

## 뒤의 계획(이 승인에 들어 있지 않다)
- `tradepath3b`(추가 열: 펀딩 신호, 프리미엄, OI·롱숏, 현물, 스테이블코인), `tradepath3c`(조합), `tradepath4`,
  벌크 유니버스 이식.

## 진행 기록
