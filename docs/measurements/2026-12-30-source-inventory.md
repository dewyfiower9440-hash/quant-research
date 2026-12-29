# 자료 대장 (srcloop1 2단계, 2026-12-29 실행)

- 도구: `tools/source_inventory.py --root /home/csh/dev/qr-data --write` (csh로 한 번 실행, exit 0).
  결과 행: `qr-data/run/source-inventory/rows.jsonl` (데이터셋당 한 행, 51행).
- 읽은 것: lake의 폴더·파일 **이름**과 카탈로그(읽기 전용). 파일은 하나도 열지 않았고 값은 읽지 않았다.
  따라서 이 문서는 어떤 자료가 수익과 관계가 있는지에 대해 아무것도 말하지 않는다.
- 창: w1 = 2020-01..2022-12(36개월), w2 = 2024-12..2026-06(19개월). `사이` = 두 창 사이(H_hist, 연구가 읽을 수 없음).
- 커버리지 = 유니버스 v2 구성원-월 가운데 그 계약 이름으로 파일이 있는 비율. 계약 이름으로 저장되지 않은 자료
  (시장 수준, 다른 거래소·통화)는 0이 정상이다. ADR-084 결정 6의 커버리지 판정(C 점검)과 같은 수가 아니다:
  그 판정은 등록 전 점검 도구가 한다.

## 1. 조사와 어긋난 점 (가장 중요)

계획의 조사는 코드와 카탈로그만 보고 "받아 둔 자료"를 적었다. 대장으로 보니 **카탈로그에 등록만 되어 있고 lake에
폴더가 없는** 자료가 많다(파일 0개):

| 데이터셋 | 등록 | lake 폴더 |
|---|---|---|
| `alternative.fng_1d` | 예 | 없음 |
| `coinmetrics.asset_1d` | 예 | 없음 |
| `deribit.dvol_1h` | 예 | 없음 |
| `deribit.trades_flow_1h` | 예 | 없음 |
| `deribit.funding_1h` | 예 | 없음 |
| `deribit.index_1h` | 예 | 없음 |
| `coinbase.candles_1m` | 예 | 없음 |
| `bybit.trading_flow_1m` | 예 | 없음 |
| `exchange.announcements` | 예 | 없음 |
| `binance.um.bulk.book_ticker` | 예 | 없음 |
| `binance.option.bulk.eoh_summary` | 예 | 없음 |

- `run/external-fetched.json`(외부 자료 받기의 이어받기 기록)도 없다. 이 자료들이 한 번도 받아지지 않았는지,
  Windows에만 있었고 옮겨지지 않았는지는 **미확인**이다.
- 계획이 "시장 수준 후보"로 든 아홉 가운데 lake에 있는 것은 `coinalyze.liquidations_1d`와
  `binance.option.bulk.bvol_index` 둘뿐이다. 계획 3단계의 멈춤 조건("목록이 조사와 크게 다르다")에 해당한다.

## 2. lake에 파일이 있는 자료 (월 단위 저장)

| 데이터셋 | 월 수 (처음..끝) | 종목 수 | w1 월 / 커버리지 | w2 월 / 커버리지 | 사이 | 뒤 | 연구가 여는 월 | 지연(시간) |
|---|---|---|---|---|---|---|---|---|
| `binance.cm.bulk.delivery_klines` | 78 (2020-06..2026-11) | 52 | 31 / 0.000 | 19 / 0.000 | 23 | 5 | 51 | 1.00 |
| `binance.cm.bulk.funding` | 48 (2022-07..2026-06) | 49 | 6 / 0.000 | 19 / 0.000 | 23 | 0 | 25 | 0.02 |
| `binance.cm.bulk.klines` | 76 (2020-08..2026-11) | 50 | 29 / 0.000 | 19 / 0.000 | 23 | 5 | 49 | 0.02 |
| `binance.cm.bulk.liquidation_snapshot` | 17 (2023-06..2024-10) | 118 | 0 | 0 | 17 | 0 | 0 | 0.02 |
| `binance.option.bulk.bvol_index` | 42 (2023-06..2026-11) | 2 | 0 | 19 / 0.000 | 18 | 5 | 20 | 0.02 |
| `binance.spot.bulk.klines_1m` | 86 (2019-09..2026-10) | 428 | 36 / 0.986 | 19 / 0.759 | 23 | 4 | 55 | 0.02 |
| `binance.um.bulk.agg_flow_1m` | 83 (2020-01..2026-11) | 5 | 36 / 0.059 | 19 / 0.041 | 23 | 5 | 56 | 0.02 |
| `binance.um.bulk.book_depth` | 47 (2023-01..2026-11) | 30 | 0 | 19 / 0.301 | 23 | 5 | 20 | 0.02 |
| `binance.um.bulk.delivery_klines` | 70 (2021-02..2026-11) | 50 | 23 / 0.000 | 19 / 0.000 | 23 | 5 | 43 | 1.00 |
| `binance.um.bulk.funding` | 82 (2020-01..2026-10) | 632 | 36 / 0.997 | 19 / 0.998 | 23 | 4 | 55 | 0.02 |
| `binance.um.bulk.index_klines_1m` | 83 (2020-01..2026-11) | 630 | 36 / 1.000 | 19 / 0.996 | 23 | 5 | 56 | 0.02 |
| `binance.um.bulk.klines_1m` | 83 (2020-01..2026-11) | 632 | 36 / 0.997 | 19 / 0.999 | 23 | 5 | 56 | 0.02 |
| `binance.um.bulk.mark_klines_1m` | 83 (2020-01..2026-11) | 630 | 36 / 1.000 | 19 / 0.996 | 23 | 5 | 56 | 0.02 |
| `binance.um.bulk.metrics_5m` | 74 (2020-09..2026-10) | 627 | 28 / 0.473 | 19 / 1.000 | 23 | 4 | 47 | 0.02 |
| `binance.um.bulk.premium_klines_1m` | 83 (2020-01..2026-11) | 630 | 36 / 1.000 | 19 / 0.996 | 23 | 5 | 56 | 0.02 |
| `coinalyze.liquidations_1d` | 56 (2022-05..2026-12) | 6 | 8 / 0.000 | 19 / 0.000 | 23 | 6 | 29 | 25.00 |
| `defillama.stablecoins_1d` | 110 (2017-11..2026-12) | 16 | 36 / 0.000 | 19 / 0.000 | 23 | 6 | 57 | 48.00 |

- 종목 이름(파일 이름에서): `agg_flow_1m` = ADAUSDT, BCHUSDT, BNBUSDT, BTCUSDT, ETHUSDT; `bvol_index` =
  BTCBVOLUSDT, ETHBVOLUSDT; `coinalyze.liquidations_1d` = BNB, BTC, DOGE, ETH, SOL, XRP; `cm.klines` =
  `<BASE>USD_PERP` 꼴 50개; `defillama` = ALL과 체인별(`CHAIN-…`)·코인별(`COIN-…`) 15개.
- "연구가 여는 월"은 w1 + w2 안의 월 수보다 많을 수 있다(리뷰에서 고침: 처음에는 "창이 한 달 넓다"고 잘못 적었다).
  결과 행으로 보면 남는 수는 자료의 끝 달을 따른다: 2026-10에 끝나는 자료는 +0, 2026-11에 끝나면 +1
  (`klines_1m` 56 = 36 + 19 + 1), 2026-12에 끝나면 +2(`coinalyze` 29 = 8 + 19 + 2, `defillama` 57 = 36 + 19 + 2).
  즉 카탈로그의 연구 창에는 w1 / w2 말고 2026-11과 2026-12에 걸치는 창이 있다. 공동 달력(ADR-065)의 전방
  연구 블록으로 보이나 이 도구는 어느 창인지 내지 않는다(**미확인**). 캠페인과 측정은 w1 / w2만 쓴다.
- 일 단위로 저장된 T0 수집 자료(`binance.um.basis`, `book_ticker_1s`, `force_order`, `oi_hist`, 롱숏 3종,
  `taker_ls`, `server_time`, `upbit.orderbook_l1_1s`, `upbit.trades`)는 모두 2026-11 이후라 w1 / w2 밖이다.
  다만 "연구가 여는 월"은 2다(2026-11, 2026-12): 위의 전방 창에 걸친다. 이 자료로 연구하려면 그 창 전용 공간
  (ADR-066)이 있어야 하고 지금은 없다.
- `upbit.candles_1m`은 폴더 모양이 다르다(시장 이름 폴더): 이 대장은 세지 못하고 `unplaced` 2로 적었다.

## 3. 읽기

1. **지금 lake에 있고 연구 창에 걸치며 아직 전략이 읽지 못하는 자료**
   - 시장 수준: `bvol_index`(BTC·ETH 내재 변동성 지수, w2만), `coinalyze.liquidations_1d`(청산, 6개 통화;
     w1은 8개월뿐), `defillama`의 체인별·코인별 계열(ALL은 이미 `stable_usd`), COIN-M 무기한·분기물과
     USDT-M 분기물(BTC·ETH의 기간 구조와 COIN-M 베이시스·펀딩; `cm.funding`은 w1에 6개월뿐).
   - 종목별: `agg_flow_1m`(5종목, 커버리지 0.06 / 0.04), `book_depth`(30종목, w2만, 0.30),
     COIN-M 계열(기초자산 이름으로 맞추면 50종목; 맞춘 커버리지는 이 대장이 세지 않았다).
2. **종목별 자료의 커버리지는 낮다.** `agg_flow_1m` 0.04~0.06, `book_depth` 0.30은 ADR-084 결정 6의 0.8과 거리가
   멀다(같은 정의의 수는 아니다). 조건은 낮추지 않는다: 이 자료를 전 종목 계열의 정보원으로 쓰려면 자료를 더 받아야
   한다(`agg_flow_1m`은 원본이 큰 체결 파일이라 받는 비용이 크다).
3. **w1과 w2에 모두 걸치는 새 시장 수준 자료는 사실상 없다.** `bvol_index`는 w2만, 청산은 w1에 8개월, `cm.funding`은
   6개월이다. 두 창 교차 확인(own / cross S3)이 판정 규칙이므로 한 창에만 있는 자료는 그대로는 후보가 될 수 없다.
   두 창에 걸치는 것은 COIN-M 무기한 klines(2020-08부터)와 분기물 klines다.
4. **받지 않은 공개 자료가 본론이다.** 공포탐욕지수(2018-02부터), CoinMetrics 온체인 일간, Deribit DVOL
   (2021-03부터)·펀딩·지수·체결 흐름(2020-01부터), Coinbase 1분봉(2020-01부터), Bybit 체결 흐름(2020-03부터)은
   기록 코드(`bulk/external.py`)와 등록은 있으나 파일이 없다(기간은 `docs/measurements/2026-12-03-data-x1-endpoints.md`).
   모두 키 없는 공개 API이고 두 창에 걸친다.

## 4. 결론 (계획의 멈춤 조건)

- 계획 3단계의 "붙일 목록"은 조사 때의 목록과 크게 다르다. 결합 코드(4~6단계)를 지금 lake에 있는 것만으로 만들면
  두 창에 걸치는 새 시장 수준 자료가 거의 없어 헛일이 될 수 있다.
- 따라서 4단계 앞에 **받기**가 와야 한다: `tools/fetch_external.py --sources …`로 위 4의 공개 자료를 받는 일이며,
  이 계획의 비목표("새 자료 내려받기")였으므로 계획을 고쳐 다시 승인받는다.

## 5. 검증

- 독립 재집계: `result-verifier` (아래 "재집계"에 결과를 적는다).

## 재집계

- `result-verifier`(2026-12-29, root에서 폴더·파일 이름만 나열, 도구·모듈·결과 행을 쓰지 않음): 1의 폴더 없음 11건,
  2의 13개 데이터셋(um klines / metrics / agg_flow / book_depth / delivery, cm klines / funding / delivery /
  liquidation, bvol, coinalyze, defillama, spot)의 월 수·처음·끝·종목 수·w1·w2·사이·뒤, 종목 이름 3건이 **모두 일치**.
- 재집계하지 않은 것: 커버리지, 등록 여부, "연구가 여는 월", 지연(카탈로그가 필요하다); um funding / index / mark /
  premium의 네 행; `cm.klines`와 `defillama`의 이름 꼴(개수만 확인).
- 표의 수는 리뷰 수정 전의 실행에서 나왔다. 수정(출력 표의 열, 종목 없는 달의 창별 종목 수)은 저장된 행의 값을
  바꾸지 않는다: 창 안에 일 단위 자료가 없기 때문이다(행의 `days`가 있는 데이터셋은 모두 w1 / w2의 `with_files`가 0).
