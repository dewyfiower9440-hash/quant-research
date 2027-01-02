# 붙일 열 목록 (srcloop1b 5단계, 2026-12-30 고정)

- 무엇을 보고 정했나: 대장(파일 이름·달 수), 기록 코드의 스키마(`bulk/external.py`, `bulk/flow.py`,
  `tools/fetch_external.py`), 카탈로그의 등록 지연. **받은 값은 읽지 않았다**: 어느 열이 수익과 관계가 있는지는 보지
  않았고, 이 목록은 그런 근거로 고른 것이 아니다.
- 기준(계획): w1(2020-01..2022-12)과 w2(2024-12..2026-06) **모두**에 달이 있는 자료만 붙인다. 한 창에만 있는 자료는
  적기만 하고 붙이지 않는다.
- 이 목록은 "전략이 읽을 수 있는 열"이지 "탐색할 계열"이 아니다. 계열·가설·하네스 측정은 `srcloop2`의 일이고, 열이
  붙었다고 칸이 열리지 않는다(ADR-063 결정 5).
- 열 이름과 규칙은 6~8단계의 구현에서 그대로 쓴다. 구현 중 스키마가 이 표와 다르면 표를 고치지 않고 멈춘다.

## 1. 시장 수준 열 (모든 종목에 같은 값; `backtest/panel.py` `MARKET_DATASETS`)

규칙은 `stable_usd`와 같다: 결정 시각만으로 as-of(뒤로), 카탈로그의 등록 지연을 적용한 `available_ns` 기준,
`max_age`보다 오래된 값은 null, 연구 역할은 연구 창의 월만 연다, 읽기는 첫 봉의 7일 앞에서 시작한다.
`max_age`: 일간 자료 1일(기존 `stable_usd`와 같다), 시간 자료 2시간.

| 패널 열 | 데이터셋 | lake 종목 | lake 열 | 간격 | 지연 | w1 / w2 달 | 상태 |
|---|---|---|---|---|---|---|---|
| `fng` | `alternative.fng_1d` | `MARKET` | `value` | 1일 | 25시간 | 36 / 19 | 받음 |
| `cm_mvrv_btc` | `coinmetrics.asset_1d` | `BTC` | `CapMVRVCur` | 1일 | 24시간 | 36 / 19 | 받음 |
| `cm_mvrv_eth` | 같음 | `ETH` | `CapMVRVCur` | 1일 | 24시간 | 36 / 19 | 받음 |
| `cm_addr_btc` | 같음 | `BTC` | `AdrActCnt` | 1일 | 24시간 | 36 / 19 | 받음 |
| `cm_addr_eth` | 같음 | `ETH` | `AdrActCnt` | 1일 | 24시간 | 36 / 19 | 받음 |
| `cm_tx_btc` | 같음 | `BTC` | `TxCnt` | 1일 | 24시간 | 36 / 19 | 받음 |
| `cm_tx_eth` | 같음 | `ETH` | `TxCnt` | 1일 | 24시간 | 36 / 19 | 받음 |
| `dvol_btc` | `deribit.dvol_1h` | `BTC` | `close` | 1시간 | 5분 | 22 / 19 | 받음 (w1은 2021-03부터) |
| `dvol_eth` | 같음 | `ETH` | `close` | 1시간 | 5분 | 22 / 19 | 받음 (w1은 2021-03부터) |
| `deribit_funding_btc` | `deribit.funding_1h` | `BTC` | `interest_8h` | 1시간 | 5분 | 36 / 19 | 받음 |
| `deribit_funding_eth` | 같음 | `ETH` | `interest_8h` | 1시간 | 5분 | 36 / 19 | 받음 |
| `deribit_opt_call_btc` | `deribit.trades_flow_1h` | `BTC-OPTION` | `call_notional_usd` | 1시간 | 1시간 | 받는 중 | 받은 뒤 확인 |
| `deribit_opt_put_btc` | 같음 | `BTC-OPTION` | `put_notional_usd` | 1시간 | 1시간 | 받는 중 | 받은 뒤 확인 |
| `deribit_opt_call_eth` | 같음 | `ETH-OPTION` | `call_notional_usd` | 1시간 | 1시간 | 받는 중 | 받은 뒤 확인 |
| `deribit_opt_put_eth` | 같음 | `ETH-OPTION` | `put_notional_usd` | 1시간 | 1시간 | 받는 중 | 받은 뒤 확인 |

- Coin Metrics의 `PriceUSD`와 `CapMrktCurUSD`는 붙이지 않는다(가격·시가총액: 이미 있는 가격 열과 겹친다).
- `deribit.index_1h`는 붙이지 않는다(지수 가격: 같은 이유).
- 옵션 체결 흐름의 시간 값은 **그 시간의 합**이다. 패널에는 결정 시각에 보이는 가장 새 한 시간의 값이 붙는다
  (정정 2026-12-30: 1시간 패널에서는 `sma` 같은 연산자로 여러 시간을 모을 수 있지만, 4h / 1d 패널에는 결정마다
  가장 새 **한 시간**의 값만 붙는다: 하루치 합은 패널에 없다. 봉 단위 합이 필요하면 `srcloop2`에서 따로 정한다). 선물 쪽(`BTC-FUTURE` 등)과 매수·매도, 블록 체결
  열은 이번 목록에 넣지 않는다: 열을 늘리는 것은 `srcloop2`의 정보원 카드에서 가설과 함께 정한다.

## 2. 종목별 열 (`assemble`의 종목별 결합)

규칙: 종목의 1분 자료를 **그 결정의 자기 봉**으로 모아 붙인다. 봉 안에서 가장 늦게 알려진 분의 `available_ns`(등록
지연 적용)가 결정 시각 이하일 때만 값이 있고, 앞 봉의 값은 끌어오지 않는다(이월 없음; 7단계 리뷰 반영: 처음에는
'뒤로 as-of'로 적었다).
자료가 없는 종목·봉은 null이다(0으로 채우지 않는다). 다른 이름으로 저장된 자료는 계약 이름에서 lake 종목을 한
곳에서 정한다: **7단계에서 `bulk_source`를 넓혀** 만든다(5단계 당시의 `bulk_source`는 현물만 이름을 바꾼다; 가격 배수는
현물과 같은 규칙, `1000SHIBUSDT` ↔ `SHIB…` × 1000). 시장 수준 쪽도 5단계 당시의 `MarketSource`는 데이터셋당 lake 종목
하나만 담는다: **6단계에서 넓힌다**(리뷰 2026-12-30: 로더가 여는 파일과 shard 키의 파일 목록이 같아야 한다). 6·7단계에서 넓혔다: `MarketSource.series`, `lake_symbols`, `bulk_source`.

| 패널 열 | 데이터셋 | lake 종목 (계약 `XUSDT`에 대해) | lake 열 → 봉 | 지연 | w1 / w2 달 | 종목 수 | 상태 |
|---|---|---|---|---|---|---|---|
| `cm_close` | `binance.cm.bulk.klines` | `XUSD_PERP` | `close` → 봉의 종가 | 1분 | 29 / 19 | 50 | 있음 (w1은 2020-08부터) |
| `flow_buy_quote` | `binance.um.bulk.agg_flow_1m` | `XUSDT` | `buy_quote` → 봉의 합 | 1분 | 36 / 19 | 5 | 있음 |
| `flow_sell_quote` | 같음 | `XUSDT` | `sell_quote` → 봉의 합 | 1분 | 36 / 19 | 5 | 있음 |
| `flow_large_buy_quote` | 같음 | `XUSDT` | `large_buy_quote` → 봉의 합 | 1분 | 36 / 19 | 5 | 있음 |
| `flow_large_sell_quote` | 같음 | `XUSDT` | `large_sell_quote` → 봉의 합 | 1분 | 36 / 19 | 5 | 있음 |
| `coinbase_close` | `coinbase.candles_1m` | `X-USD` | `close` → 봉의 종가 | 1분 | 받는 중 | 10 | 받은 뒤 확인 |
| `bybit_buy_quote` | `bybit.trading_flow_1m` | `XUSDT` | `buy_quote` → 봉의 합 | 1분 | 받는 중 | 2 | 받은 뒤 확인 |
| `bybit_sell_quote` | 같음 | `XUSDT` | `sell_quote` → 봉의 합 | 1분 | 받는 중 | 2 | 받은 뒤 확인 |

- 합으로 모으는 열은 봉 안의 분이 **하나도 없으면** null이다. 일부만 있는 봉은 있는 분의 합이다(1분 자료에 거래가
  없는 분은 행이 없을 수 있어 "분 수가 모자라면 null"로 하면 한산한 봉이 모두 비게 된다).
- 종목 수가 적다: 체결 흐름 5, Bybit 2, Coinbase 10, COIN-M 50. 유니버스 대비 커버리지는 낮고
  (`agg_flow_1m` 0.04~0.06), 전 종목 계열의 정보원으로는 ADR-084 결정 6의 0.8을 넘기 어렵다. 조건은 낮추지 않는다.
  이 열들은 (가) 자료가 있는 종목만의 공간이나 (나) BTC·ETH의 값을 시장 수준 신호로 쓰는 길에서만 쓸모가 있고,
  어느 쪽인지는 `srcloop2`의 정보원 카드에서 정한다.

- **남은 물음(7단계 리뷰, `srcloop2`에서 정한다)**: 종가로 모으는 열은 봉의 마지막 **저장된** 분의 값이다. 거래가 없는
  분에 행이 없는 자료(Coinbase)에서는 그 분이 봉의 끝보다 오래됐을 수 있고, 지금은 표시가 없다(낡은 종가와 선물
  종가의 차이가 가짜 베이시스로 보일 수 있다). 최소 신선도 조건은 값을 보지 않고 `srcloop2`에서 정한다.
- **8단계(전략이 읽는 길)**: 두 표의 열은 모두 같은 이름의 데이터 연산자(`strategy/ops.py`)이자 같은 이름의 자료
  요구(`search/pipeline.py` `DATA_COLUMNS`)다. 어느 계열도 아직 읽지 않는다(`REQUIRED_DATA`는 그대로).

## 3. 붙이지 않는 것

| 자료 | 이유 |
|---|---|
| `binance.option.bulk.bvol_index` | w2에만 있다(2023-06부터) |
| `binance.um.bulk.book_depth` | w2에만 있다(2023-01부터), 30종목 |
| `coinalyze.liquidations_1d` | w1에 8개월뿐(2022-05부터); 받는 쪽의 이력이 2022년부터라 더 받을 수 없다 |
| `binance.cm.bulk.funding` | w1에 6개월뿐(2022-07부터) |
| `binance.cm.bulk.liquidation_snapshot`, `binance.um.bulk.book_ticker`, `binance.option.bulk.eoh_summary` | 전부 H_hist 안 |
| `binance.um.bulk.delivery_klines`, `binance.cm.bulk.delivery_klines` | 두 창에 걸치지만 종목이 만기별 계약이다: 근월물 고르기 규칙이 따로 필요하다(자기 계획) |
| `defillama.stablecoins_1d`의 체인별·코인별 계열 | 계열마다의 기간을 대장이 세지 않았다(데이터셋 단위로만 센다). `ALL`은 이미 `stable_usd` |
| `deribit.realized_vol_1h`, `coinalyze.liquidations_1m` / `_5m`, wallet, `contract_long_short`, T0 수집 자료 | 연구 창(w1 / w2)에 이력이 없다 |
| `exchange.announcements` | 받지 않았다(비공식 경로, 사건 자료라 열로 붙이는 방식이 따로 필요하다) |

## 4. 구현에서 지킬 것 (6~8단계의 테스트가 묶는다)

1. 새 열을 요청하지 않는 전략의 패널 값, 실험 키, `PanelStore.key`, spec 해시는 그대로다.
2. 연구 역할은 새 데이터셋에서도 연구 창의 월만 연다. 창 밖의 달에 파일이 있으면 범위 검사는 하되 열지 않는다.
3. 시장 수준 열은 결정마다 모든 종목에 같은 값이다. `max_age`보다 오래되면 null이다.
4. 종목별 열은 자료 없는 종목·봉에서 null이고, 구성원이 아닌 종목에는 기존 규칙(`member`)이 그대로 적용된다.
5. 받는 중인 자료의 열은 코드와 합성 자료 테스트까지만 만든다. 실제 달 수는 2차 받기가 끝난 뒤 대장으로 확인하고,
   두 창에 걸치지 않으면 목록에서 "붙이지 않는 것"으로 옮긴다(코드의 항목도 뺀다).

## 보강 (2027-01-02, task `srcaudit` 5단계): 옵션 체결 흐름의 네 열을 뺐다

`deribit_opt_call_btc`, `deribit_opt_put_btc`, `deribit_opt_call_eth`, `deribit_opt_put_eth`는 이 목록의 기준("두 창
모두에 달이 있는 자료만")을 채우지 못한다. Deribit이 2026-12-10부터 공개 이력을 최근 2년으로 줄여서 w1은 다시 받을 수
없다(근거: `docs/measurements/2027-01-02-source-audit.md` 4절). `MARKET_DATASETS`, `strategy/ops.py`, `DATA_COLUMNS`에서
뺐다. 남은 열은 20개(시장 수준 12, 종목별 8)다. 어느 계열도 네 열을 읽지 않았으므로 spec 해시는 그대로다. 위의 표는
고정 당시의 기록이라 고치지 않는다.
