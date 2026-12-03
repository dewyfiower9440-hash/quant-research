# Data expansion 1 — endpoint check (2026-12-03, plan `docs/plans/2026-12-03-data-expansion-1.md` step 1)

One read-only request per source (a few sources needed a second listing page to find the last file); nothing was
saved. S3 listings are `https://s3-ap-northeast-1.amazonaws.com/data.binance.vision?prefix=...` (the bucket behind
data.binance.vision). Rate limits marked 미확인 were not read from the provider's documentation in this step.

| # | Source | Exists | Range seen | Format | Limit | Differs from the plan |
|---|---|---|---|---|---|---|
| D2 | CM `liquidationSnapshot` (daily) | yes | BTCUSD_PERP and ETHUSD_PERP **2023-06-25 .. 2024-10-14**; listing not truncated (944 keys), no key after 2024-10-14 | zip + CHECKSUM per day; perps and quarterlies (e.g. ADAUSD_250328) | S3, no IP weight | **yes: ends 2024-10-14, not "up to the latest month"** |
| D1 | UM `liquidationSnapshot` | **no** | the prefix does not exist under `data/futures/um/daily/` or `monthly/` (kinds there: aggTrades, bookDepth, bookTicker, index/mark/premium klines, klines, metrics, trades, fundingRate) | — | — | **yes: no USDT-M liquidation files at all** |
| D3 | CM klines / funding | yes | `BTCUSD_PERP` 1h monthly 2020-08 .. 2026-11; fundingRate monthly 2022-07 .. 2026-06 | same CSV formats as UM | S3 | funding monthly files stop at 2026-06 (later months 미확인: maybe daily only) |
| D4 | delivery klines | yes | UM `BTCUSDT_210326` .. `BTCUSDT_270326`; CM `BTCUSD_200925` .. `BTCUSD_261225` (+ ETH, others) | klines layout, symbol = `<pair>_<YYMMDD>` | S3 | no |
| D6 | UM `bookTicker` | yes | BTCUSDT daily 2024-01-01 .. 2024-03-30, monthly 2023-05 .. 2024-04 | zip CSV | S3 | starts 2023-05 (plan said "start") |
| D7 | option `BVOLIndex` | yes | BTCBVOLUSDT, ETHBVOLUSDT 2023-06-20 .. 2026-12-02 (daily) | zip CSV | S3 | no |
| D7 | option `EOHSummary` | yes | BNB, BTC, DOGE, ETH, XRP; BTCUSDT **2023-05-18 .. 2023-10-23** | zip CSV | S3 | short: 5 months only |
| D8 | Upbit `/v1/candles/minutes/1` KRW-BTC | yes | `to=2017-09-26T00:00:00Z` returns 2017-09-25T23:59 rows | JSON list, `candle_date_time_utc`, `candle_acc_trade_price` | candle group 10/s (shared with D0 seconds candles) | no |
| D9 | Coinbase `/products/BTC-USD/candles?granularity=60` | yes | 2020-01-01 rows | `[[time s, low, high, open, close, volume], ...]` newest first | 300 rows/request; public rate 미확인 (plan: ≤ 5/s) | no |
| D10 | Deribit history `get_last_trades_by_currency_and_time` (kind=option) | yes | 2020-01-01 trades, `has_more` paging | JSON trades: timestamp, instrument_name, direction, amount, price, index_price, iv (block_trade_id when a block trade, 미확인 in this sample) | count ≤ 1000/request (미확인), rate 미확인 | no |
| D11 | Deribit `get_funding_rate_history` | yes | 2020-01-01 hourly rows | `{timestamp, index_price, prev_index_price, interest_1h, interest_8h}` | 미확인 | **index_1h comes from this response** (hourly `index_price`) — no separate index history endpoint needed |
| D11 | Deribit `get_historical_volatility` | yes | **only the last ~16 days** (384 hourly points, 2026-11-17 .. 2026-12-03) | `[[ts ms, vol], ...]` | — | **rolling, not canned**: history accumulates only by repeated fetches (merge by `event_ns`) |
| D12 | Bybit `public.bybit.com/trading/BTCUSDT/` | yes | `BTCUSDT2020-03-25.csv.gz` .. `BTCUSDT2026-12-02.csv.gz` | daily csv.gz, no checksum file | plain HTTP listing | no |
| D13 | Bybit L2 order book snapshots | **not found** | `public.bybit.com` root holds only kline_for_metatrader4, premium_index, spot_index, trading, spot; the history-data page API (`www.bybit.com/x-api/quote/public/support/download/list-files`) answered 403 Access Denied; `quote-saver.bycsi.com/orderbook/linear/...` 404 | — | — | **yes: no public key-less path confirmed** |
| D14 | DefiLlama `stablecoins.llama.fi/stablecoincharts/all` | yes | from 2017-11-29 (unix 1511913600) | `[{date (s), totalCirculating{peggedUSD}, totalCirculatingUSD{...}}]` | free, no key | no |
| D15 | Binance CMS `bapi/composite/v1/public/cms/article/list/query?type=1&catalogId=48` | yes | catalog 48 "New Cryptocurrency Listing", total 2312 articles | JSON, paged | unofficial path | no |
| D15 | Bitget `api/v2/public/annoucements` (sic) | yes | latest items | JSON `{annId, annType, annSubType, annTitle, cTime ms}` | official; history depth 미확인 | no |
| D15 | Upbit notices `api-manager.upbit.com/api/v1/announcements?os=web&page&per_page&category` | yes (**unofficial**, not in the developer docs) | `total_count` 6073 notices, paged | JSON `{listed_at, first_listed_at, id, title, category}` | unofficial: low frequency, failures recorded only (user memo 3) | added per user memo 3 |
| L1 | Bithumb `public/assetsstatus/multichain/ALL` | yes | now | JSON `{status: "0000", data: [{currency, net_type, deposit_status, withdrawal_status}]}` | no key | no |
| L2 | Binance `/futures/data/openInterestHist` with `contractType` | 200, **parameter ignored** | `contractType=CURRENT_QUARTER` and `PERPETUAL` on `symbol=BTCUSDT` returned the same OI (110534.167 BTC); `symbol=BTCUSDT_261225` returned the quarterly's own OI (369.891 BTC) | JSON list | weight per call (shared D0 ledger) | **yes: per-quarter series come from the delivery symbol, not from `contractType`** |

## Consequences for the implementation (user decisions 2026-12-03, after this check)
- **D1 dropped** (no files exist). The plan's "USDT-M months from 2024-04 recorded as unavailable" becomes: the kind
  is not implemented; the ADR draft records that no USDT-M liquidation bulk exists.
- **D2 kept** for the range that exists (CM, every symbol, 2023-06-25 .. 2024-10-14). The ADR draft states that it
  cannot stand in for USDT-M after 2024-10 and that decision 5 ("no data = signal 0") covers the rest of H_hist.
- **D13 dropped** from round 1 (no key-less public path confirmed); D12 (Bybit trades -> 1-minute flow) stays.
- Without a user decision (same goal, different mechanics): L2 reads per-quarter series by delivery symbol
  (`BTCUSDT_<YYMMDD>`, `ETHUSDT_<YYMMDD>`) instead of `contractType`; `deribit.index_1h` is taken from the
  hourly `index_price` of the funding history; `deribit.realized_vol_1h` is a rolling 16-day fetch merged per hour
  (it grows only when fetched regularly); EOHSummary is implemented as is (5 months).
