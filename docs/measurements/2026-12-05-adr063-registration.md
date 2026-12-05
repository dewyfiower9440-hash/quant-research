# ADR-063 등록 기록 (2026-12-05, task `adr063reg`)

- 계획: `docs/plans/2026-12-05-adr063-registration.md`.
- 도구: `tools/register_expansion_1.py`(커밋 `9b95ae7`).
  - 기본은 dry-run이다. 운영 카탈로그는 읽기 전용으로만 열고, 임시 사본에서 등록을 실제로 실행한다.
  - `--apply --downloads-stopped`는 백업한 뒤 운영 카탈로그에 등록한다.
- 대상: `catalog/bootstrap.py` `EXPANSION_1_DATASETS` 22개(1차 19 + 2차 4, `deribit.realized_vol_1h`는 둘 다에 있음).
  - 등록 순서: dataset 행 → lag 사전값 → seal epoch 1(ADR-013) → epoch 2(ADR-040 창) → epoch 3(ADR-065 공동 달력).
- 바꾸지 않은 것:
  - 데이터셋 정의와 lag 값(ADR-063 결정 1·2).
  - `bootstrap()`. 모든 도구가 부르므로 넣지 않는다(ADR-063 결정 3).
  - 다운로드·D0 코드, 예약 작업.
  - lag 정책의 rationale 문자열은 등록 함수 그대로 "ADR-063 draft: data expansion 1 prior"로 남는다. 코드 값을 바꾸지 않으려는 것이다.

## 1. dry-run (2026-12-05 12:30Z, 운영 카탈로그 `C:\dev\qr-data\meta\catalog.db`)

- 운영 파일은 바뀌지 않았다.
  - 실행 전후 수정 시각(2026-12-05 21:30:29 KST)과 크기(245,514,240 B)가 같다.
  - 백업 파일은 만들어지지 않았다.
- holdout 질의: used 0, access_log 0, verdicts 0.
- 다른 쓰기 주체의 최근 활동(`catalog_activity`): `bulk_file` 마지막 기록 2026-12-04 13:24:49Z, gap 마지막 기록 2026-12-05 02:10:50Z.
- 행 수:

  | 표 | 등록 전 | 추가(예상) | 추가(사본 실제) |
  |---|---|---|---|
  | dataset | 29 | 22 | 22 |
  | lag_policy | 29 | 22 | 22 |
  | seal_policy | 71 | 66 | 66 |
  | seal_window | 742 | 660 | 660 |

- 등록 함수 결과: datasets 22, lag 22, seal epoch(1·2) 44, 공동 달력 이동 22.
- 검사 5개 모두 참:
  - 기존 seal 행 digest 불변
  - 추가 행 수 일치
  - 22개 모두 공동 달력(ADR-065 rationale)
  - 연구 창 = epoch 2 연구 창 2개 + 공동 달력 연구 블록 11개
  - holdout 질의 0
- 연구 창: 22개 모두 13개다. 첫 창은 [2020-01-01, 2023-01-01), 마지막 창은 [2029-04-26 10:21:50Z, 2029-05-26 10:21:50Z)다.
- 데이터셋별 결과(lag 사전값은 시간 단위, 벌크 파일은 이미 받아 둔 `bulk_file` 행 수):

  | 데이터셋 | lag(시간) | 벌크 파일 |
  |---|---|---|
  | binance.cm.bulk.liquidation_snapshot | 0.017(1분) | 17,182 |
  | binance.cm.bulk.klines | 0.017 | 2,649 |
  | binance.cm.bulk.funding | 0.017 | 2,105 |
  | binance.um.bulk.delivery_klines | 1 | 278 |
  | binance.cm.bulk.delivery_klines | 1 | 366 |
  | binance.um.bulk.book_ticker | 0.017 | 0 |
  | binance.option.bulk.bvol_index | 0.017 | 1,366 |
  | binance.option.bulk.eoh_summary | 2 | 0 |
  | coinbase.candles_1m | 0.017 | 0 |
  | deribit.trades_flow_1h | 1 | 0 |
  | deribit.funding_1h | 0.083(5분) | 0 |
  | deribit.index_1h | 0.083 | 0 |
  | deribit.realized_vol_1h | 0.083 | 0 |
  | bybit.trading_flow_1m | 0.017 | 0 |
  | defillama.stablecoins_1d | 48(D+2) | 995 |
  | exchange.announcements | 0.017 | 0 |
  | bithumb.wallet_status | 0 | 0 |
  | binance.um.contract_long_short | 1 | 0 |
  | coinalyze.liquidations_1d | 25(하루 + 1시간) | 315 |
  | coinalyze.liquidations_1m | 0.1(1분 + 5분) | 0 |
  | coinalyze.liquidations_5m | 0.167(5분 + 5분) | 0 |
  | upbit.wallet_status | 0 | 0 |

- **해석**
  - 이미 받은 벌크 파일 6종(cm 청산·klines·funding, 분기물 2종, BVOL)과 외부 2종(DefiLlama, Coinalyze 일간)은 등록 즉시 연구 창 안에서 읽을 수 있게 된다. 다만 ADR-063 결정 5에 따라 셀은 VOI·가설로만 열고, 캠페인이 자동으로 읽지는 않는다.
  - D0 데이터셋(지갑 상태, 롱숏, Coinalyze 1m·5m)도 같은 epoch 3 블록을 받는다(ADR-063 결정 3, ADR-065 문구 그대로). 이 데이터는 2026-12 이후에만 있으므로, 실제로 읽을 수 있는 것은 J research 블록뿐이다.
- 원본 JSON: `C:\dev\auto\working\calc\adr063_dryrun.json`(저장소 밖).

## 2. 적용 (2026-12-05 12:39Z)

- **승인:** 사용자 `task:adr063reg 다운로드 멈췄음, --apply 진행`.
- **도구 코드:** 커밋 `9b95ae7`. CI run 47520316576 success.
- **적용 전 확인**
  - 예약 작업 `qr-bulk-download`와 `qr-data-queue`가 비활성이다(schtasks 조회).
  - 실시간 수집기 `qr-collector-supervisor`는 계속 돈다. 이 수집기는 카탈로그에 gap·incident 행을 쓴다(마지막 incident 2026-12-05 09:40Z). 그래서 백업에서 복원하면 백업 이후의 그 행을 잃는다. 복원은 검사가 실패할 때만 하는데, 검사는 실패하지 않았다.
- **명령:** `uv run python tools/register_expansion_1.py --apply --downloads-stopped` → 종료 코드 0.
- **백업:** `C:\dev\qr-data\backup\catalog-pre-adr063-20261205T123939Z.db`. 크기 245,514,240 B, sha256 `28b4249de92fb5141e316afce275f9d4fa83dae70ece3800304835633037204b`.
- **결과:**

  | 표 | 등록 전 | 추가 | 등록 뒤 |
  |---|---|---|---|
  | dataset | 29 | 22 | 51 |
  | lag_policy | 29 | 22 | 51 |
  | seal_policy | 71 | 66 | 137 |
  | seal_window | 742 | 660 | 1,402 |

  - 등록 함수 결과: datasets 22, lag 22, seal epoch(1·2) 44, 공동 달력 이동 22. dry-run과 같다.
  - 검사 5개 모두 참: 기존 seal 행 digest 불변, 추가 행 수, 공동 달력, 연구 창, holdout 질의 0.
- **적용 뒤 확인**
  - **멱등:** 다시 돌린 dry-run에서 추가할 데이터셋이 없고(`pending` 빈 목록), 추가 행은 모든 표에서 0이며, 검사 5개가 모두 참이다.
  - **운영 카탈로그를 읽기 전용으로 조회:**
    - 22개 모두 최신 epoch 3, rationale = ADR-065.
    - `PointInTime(role="research")`로 `binance.cm.bulk.klines`의 2021-01은 읽힌다.
    - 같은 데이터셋의 2023-06(H_hist)은 `SealViolationError`로 거부된다.
- **원본 JSON:** `C:\dev\auto\working\calc\adr063_apply.json`, `adr063_rerun.json`(저장소 밖).
- **다음(사용자):** 다운로드 작업(`qr-bulk-download`, `qr-data-queue`)을 다시 켠다. 예약 작업은 사용자만 바꾼다.
