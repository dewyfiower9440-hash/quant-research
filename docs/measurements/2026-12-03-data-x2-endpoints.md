# Data expansion 2 — endpoint check (2026-12-03, plan `docs/plans/2026-12-03-data-expansion-2.md` step 1)

One call per endpoint unless noted; nothing was saved. The keys were read by the probe program from
`C:/dev/secrets/*.env` and never printed (only variable names and lengths: `COINALYZE_API_KEY` 36,
`UPBIT_ACCESS_KEY` 40, `UPBIT_SECRET_KEY` 40). Coinalyze facts come from its OpenAPI spec embedded in
https://api.coinalyze.net/v1/doc/ (Redoc page, read 2026-12-03).

## Coinalyze

| Item | Value | Source |
|---|---|---|
| Base URL | `https://api.coinalyze.net/v1` | spec `servers` |
| Auth | API key in header **`api_key`** (or query `api_key`; this repository uses the header only, never the URL) | spec description |
| Rate limit | **40 calls / minute per key**; 429 with `Retry-After` (seconds) | spec description |
| Cost | `/liquidation-history`: **each symbol in `symbols` (max 20, comma separated) counts as one call** | spec parameter text |
| Intervals | `1min, 5min, 15min, 30min, 1hour, 2hour, 4hour, 6hour, 12hour, daily` | spec enum |
| Retention | intraday (1 min .. 12 h): **1500-2000 points**, deleted daily; daily: not deleted | spec description |
| Time | `from` / `to` inclusive, UNIX **seconds**; history ascending | spec |
| Response | `[{symbol, history: [{t (s), l (long liquidations), s (short liquidations)}]}]`; `convert_to_usd=true` gives USD | call |
| Symbols | `<market>.<exchange code>`: Binance `A` (`BTCUSDT_PERP.A`), Bybit `6` (`BTCUSDT.6`), OKX `3` (`BTCUSDT_PERP.3`), Deribit `2`, Huobi `4`, Hyperliquid `H` (28 exchanges in `/exchanges`; 5823 futures markets in `/future-markets` with `base_asset`, `quote_asset`, `is_perpetual`, `margined`, `oi_lq_vol_denominated_in`) | calls |
| Bad key | 401 `{"message":"Invalid/Missing API key"}` | call |

Observed history (calls of 2026-12-03, `convert_to_usd=true`):

| Symbol | Daily rows | First day | Note |
|---|---|---|---|
| `BTCUSDT_PERP.A` (Binance) | 1502 | **2022-10-24** | a request ending 2022-11-01 returns 5 rows from 2022-10-24: not a page cap, the history starts there |
| `BTCUSDT.6` (Bybit) | 1509 | 2022-10-16 | |
| `BTCUSDT_PERP.3` (OKX) | 1505 | 2022-10-19 | |
| `BTCUSDT.6`, 1 min | 1128 points spanning 110.9 h | — | minutes without liquidations have no point, so the window in time is longer than 1500 minutes for quieter symbols; for busy minutes it is ~25 h |

**Consequence:** the daily liquidations cover H_hist [2023-01, 2024-12) and later, **not** the research window
[2020-01, 2023-01). The OI proxy of report §19.8 ① remains the only liquidation material before 2022-10.

Budget at half the limit (20 calls / minute, one call per symbol):

| Use | Symbols | Calls per run | Runs | Calls per day |
|---|---|---|---|---|
| external daily (whole history in one request per symbol: < 1500 rows) | 6 bases (BTC, ETH, SOL, XRP, DOGE, BNB) x 3 exchanges (A, 6, 3), USDT perps = 18 | 18 | on demand | 18 |
| D0 1 min (every 6 h, main) | 18 | 18 | 4 / day | 72 |
| D0 5 min (once a day, backup) | 18 | 18 | 1 / day | 18 |

Each run sends at most one call per 3 s (20 / minute): 18 calls take ~54 s, inside the 120 s budget of a sub-job.
The 1 min and 5 min runs never fall in the same `ext` run (the 5 min run has its own hour), so no minute holds more
than 20 calls of D0. **Both fit at half the limit with the 18 symbols** (no reduction needed).

## Upbit `GET /v1/status/wallet` (keyed)

| Item | Value |
|---|---|
| Auth | `Authorization: Bearer <JWT>`, HS256, payload `access_key`, `nonce` (uuid4); no query, so no `query_hash` |
| Rate group | `Remaining-Req: group=default; min=1800; sec=29` → default group 30 / s; D0 uses 1 call per hour |
| Result of the call | **401 `no_authorization_ip`**: the key's allowed IP list does not contain this PC's current IP (the address is not recorded here). This is the expected path for an IP change while away: an `upbit-wallet` cooldown and one warn line |
| Response shape on success | not observed (401); per the Upbit docs a list of `{currency, wallet_state, block_state, block_height, block_updated_at, block_elapsed_minutes, net_type, network_name}` — **미확인** until the first run from an allowed IP |
| Other auth errors (docs) | `invalid_access_key`, `jwt_verification`, `expired_access_key`, `nonce_used`, `out_of_scope` (401): handled the same way (`upbit-wallet` cooldown) |

## Data expansion 1 open items

| Item | Result |
|---|---|
| Quarterly long/short with the quarterly symbol | **all three answer**: `topLongShortAccountRatio`, `topLongShortPositionRatio`, `globalLongShortAccountRatio` with `symbol=BTCUSDT_261225`, `period=1h` returned 200 and a row of that symbol. `binance-contract-ls` stays as built |
| Binance CMS article fields | `code, id, releaseDate (ms), title, type`: `releaseDate` is present (the data-x1 parser holds) |
| DefiLlama `/stablecoins` | `{chains, peggedAssets: [{id, name, symbol, circulating: {peggedUSD}, ...}]}`: the data-x1 parser's shape (`id`, `symbol`, `circulating.peggedUSD`) holds |
| Deribit `get_historical_volatility` | read in data-x1: ~16 days of hourly points (384), `[[ts ms, vol]]` |

## D12: Bybit symbols by the Binance ranking before 2021-01-01

Ranking: Binance USDT-M symbols by quote volume over **2020-12-02 .. 2020-12-31** (the 30 days before 2021-01-01),
read from the lake's 1-minute klines (`binance.um.bulk.klines_1m/2020-12`, newest version of each symbol; the lake
has no daily bulk). Universe: the 78 symbols with a 2020-12 lake file. Then one listing of
`public.bybit.com/trading/<SYM>/` per symbol for its first public Bybit trade file.

Only 6 symbols had Bybit files before 2021-01-01 (BTC, ETH, LTC, LINK, BCH, XTZ), so the first rule (30 symbols
listed on Bybit before the reference date) cannot be filled. **User decision (2026-12-03): take the top 30 of
the 2021-01 ranking as they are, each from its Bybit listing day** (no look-ahead in the choice; a symbol listed
later simply starts later).

| Rank | Symbol | Quote volume 2020-12-02..31 (USDT) | First Bybit file |
|---|---|---|---|
| 1 | BTCUSDT | 212,938,237,673 | 2020-03-25 |
| 2 | ETHUSDT | 60,688,324,777 | 2020-10-21 |
| 3 | XRPUSDT | 40,171,768,448 | 2021-05-13 |
| 4 | LTCUSDT | 14,827,009,128 | 2020-10-21 |
| 5 | LINKUSDT | 8,024,176,324 | 2020-10-21 |
| 6 | BCHUSDT | 6,675,708,496 | 2020-12-14 |
| 7 | YFIUSDT | 4,250,997,411 | 2021-12-10 |
| 8 | SUSHIUSDT | 4,165,518,942 | 2021-05-13 |
| 9 | XLMUSDT | 3,299,972,816 | 2021-08-31 |
| 10 | GRTUSDT | 3,296,595,706 | 2021-12-06 |
| 11 | ADAUSDT | 3,079,685,596 | 2021-03-18 |
| 12 | EOSUSDT | 3,025,038,794 | 2021-06-29 |
| 13 | BNBUSDT | 2,887,999,016 | 2021-06-29 |
| 14 | DOTUSDT | 2,855,452,707 | 2021-03-18 |
| 15 | UNIUSDT | 1,953,018,137 | 2021-03-18 |
| 16 | ZILUSDT | 1,882,136,344 | 2022-01-30 |
| 17 | EGLDUSDT | 1,534,087,309 | 2021-11-23 |
| 18 | AAVEUSDT | 1,481,698,441 | 2021-05-13 |
| 19 | THETAUSDT | 1,389,942,067 | 2021-08-31 |
| 20 | COMPUSDT | 1,211,491,356 | 2021-08-31 |
| 21 | TRXUSDT | 1,210,208,243 | 2021-08-31 |
| 22 | ETCUSDT | 1,173,589,882 | 2021-06-29 |
| 23 | FILUSDT | 1,088,944,755 | 2021-06-29 |
| 24 | WAVESUSDT | 1,085,271,242 | 2022-01-05 |
| 25 | CRVUSDT | 1,048,311,724 | 2021-10-25 |
| 26 | VETUSDT | 986,940,540 | 2021-10-25 |
| 27 | YFIIUSDT | 914,956,521 | 2023-08-16 |
| 28 | XMRUSDT | 812,394,803 | 2022-01-14 |
| 29 | 1INCHUSDT | 809,568,196 | 2021-12-06 |
| 30 | SNXUSDT | 799,228,144 | 2021-12-13 |

Every one of the 30 has a Bybit folder (BZRX and DEFI, ranks 47 and 52, have none). YFIIUSDT (rank 27) starts on
Bybit only in 2023-08.

Command list (D12): `BTCUSDT ETHUSDT XRPUSDT LTCUSDT LINKUSDT BCHUSDT YFIUSDT SUSHIUSDT XLMUSDT GRTUSDT ADAUSDT
EOSUSDT BNBUSDT DOTUSDT UNIUSDT ZILUSDT EGLDUSDT AAVEUSDT THETAUSDT COMPUSDT TRXUSDT ETCUSDT FILUSDT WAVESUSDT
CRVUSDT VETUSDT YFIIUSDT XMRUSDT 1INCHUSDT SNXUSDT`
