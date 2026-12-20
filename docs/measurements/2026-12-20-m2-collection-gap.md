# 2026-12-20 M2 수집 공백: Windows 마지막 복사본과 리눅스 첫 가동 사이

계획 `docs/plans/2026-12-20-migrate-m2.md` 12단계. 데이터셋마다 리눅스 사본에 있는 Windows 쪽 마지막 파일과 리눅스 가동 뒤 첫 파일 사이의 공백을 적는다. 공백 구간의 Windows 데이터는 합치지 않는다(계획의 비목표).

## 기준
- 컷오버(리눅스 첫 가동): 2026-12-20 18:48:30 KST. D0 첫 작업 18:48:34, T0 supervisor 18:52:39.
- Windows 중지 시각: 받지 못했다. 사용자 확인(18:48 KST 무렵)은 "윈도우 꺼져있어"뿐이다. 그래서 공백의 시작은 복사본의 마지막 기록으로 잰다. 그 뒤에 Windows가 더 수집했을 수 있지만, 그 데이터는 이 장비에 없다.
- 도구: `tools/collection_gap.py --root /home/csh/dev/qr-data --cutover 2026-12-20T18:48:30+09:00`(커밋 `fc9d13a`). 파일 이름과 수정 시각만 읽고, 기록 내용은 읽지 않는다.
  - `last_before`: 컷오버 전에 시작한 파일 가운데 가장 늦게 끝난 것. raw 세그먼트의 끝은 그 UTC 시간대의 끝을 넘지 않는다. 수정 시각이 압축 시각이기 때문이다. 그래서 이 값은 마지막 기록의 상한이고, 공백은 하한이다.
  - `first_after`: 컷오버 뒤 첫 파일의 시작(파일 이름의 ns).
- 측정 두 번:
  - 18:59 KST: 첫 1d 실행(19:03) 전. 1d 작업이 D0 조각 파일을 합치므로, D0는 이 측정만 유효하다.
  - 20:05 KST: 18:59에는 리눅스 파일이 아직 없던 raw 데이터셋만 이 측정에서 가져왔다(표의 "측정" 열).
- 원자료(JSON lines, 40줄)는 세션 임시 폴더에 있었고 커밋하지 않았다. 같은 명령으로 다시 만들 수 있다. 단, D0 값은 1d 압축 뒤라 다시 만들 수 없다.

## 결과 (시각은 KST, 공백은 시간)

| 데이터셋 | 파일 수 | 마지막(Windows) | 첫(리눅스) | 공백 h | 측정 |
|---|---:|---|---|---:|---|
| raw/binance.server_time | 1414 | 12-20 09:00 | 12-20 18:52 | 9.88 | 18:59 |
| raw/binance.spot.exchange_info | 67 | 12-20 03:00 | 12-20 18:52 | 15.88 | 18:59 |
| raw/binance.spot.ticker_24h | 67 | 12-20 03:00 | 12-20 18:52 | 15.88 | 18:59 |
| raw/binance.um.basis | 718 | 12-20 09:00 | 12-20 19:09 | 10.16 | 20:05 |
| raw/binance.um.book_ticker_1s | 778 | 12-20 09:00 | 12-20 18:52 | 9.88 | 18:59 |
| raw/binance.um.exchange_info | 67 | 12-20 03:00 | 12-20 18:52 | 15.88 | 18:59 |
| raw/binance.um.force_order | 639 | 12-20 09:00 | 12-20 18:52 | 9.88 | 18:59 |
| raw/binance.um.global_ls_account | 720 | 12-20 09:00 | 12-20 19:08 | 10.14 | 20:05 |
| raw/binance.um.oi_hist | 730 | 12-20 09:00 | 12-20 18:53 | 9.89 | 18:59 |
| raw/binance.um.taker_ls | 719 | 12-20 09:00 | 12-20 19:09 | 10.15 | 20:05 |
| raw/binance.um.ticker_24h | 67 | 12-20 03:00 | 12-20 18:52 | 15.88 | 18:59 |
| raw/binance.um.top_ls_account | 718 | 12-20 09:00 | 12-20 18:59 | 9.99 | 18:59 |
| raw/binance.um.top_ls_position | 718 | 12-20 09:00 | 12-20 19:05 | 10.09 | 20:05 |
| raw/collector.backup | 749 | 12-20 09:00 | 12-20 19:12 | 10.21 | 20:05 |
| raw/collector.compaction | 780 | 12-20 09:00 | 12-20 18:57 | 9.97 | 18:59 |
| raw/collector.gapscan | 770 | 12-20 09:00 | 12-20 18:57 | 9.97 | 18:59 |
| raw/collector.incidents.monitor | 88 | 12-20 03:00 | 12-20 18:54 | 15.90 | 18:59 |
| raw/collector.incidents.rest | 301 | 12-20 03:00 | 12-20 19:09 | 16.16 | 20:05 |
| raw/collector.universe | 57 | 12-20 03:00 | 12-20 18:52 | 15.88 | 18:59 |
| raw/upbit.markets | 67 | 12-20 03:00 | 12-20 18:52 | 15.88 | 18:59 |
| raw/upbit.orderbook_l1_1s | 704 | 12-20 09:00 | 12-20 18:52 | 9.88 | 18:59 |
| raw/upbit.trades | 760 | 12-20 09:00 | 12-20 18:52 | 9.88 | 18:59 |
| d0/binance.adl_risk | 19 | 12-20 02:07 | 12-20 18:48 | 16.69 | 18:59 |
| d0/binance.contract_ls | 19 | 12-20 02:37 | 12-20 18:52 | 16.25 | 18:59 |
| d0/binance.insurance_balance | 19 | 12-20 02:07 | 12-20 18:48 | 16.69 | 18:59 |
| d0/binance.option_mark | 19 | 12-20 02:07 | 12-20 18:48 | 16.69 | 18:59 |
| d0/binance.option_oi | 19 | 12-20 02:07 | 12-20 18:48 | 16.69 | 18:59 |
| d0/binance.premium_index | 1075 | 12-20 03:01 | 12-20 18:48 | 15.79 | 18:59 |
| d0/bithumb.wallet_status | 19 | 12-20 02:22 | 12-20 18:51 | 16.48 | 18:59 |
| d0/coinalyze.liquidations_1m | 4 | 12-20 01:23 | 12-20 18:52 | 17.48 | 18:59 |
| d0/deribit.realized_vol_1h | 2 | 12-19 09:22 | 12-20 18:51 | 33.48 | 18:59 |
| d0/upbit.candles_1s | 2038 | 12-20 03:00 | 12-20 18:48 | 15.81 | 18:59 |
| d0/upbit.wallet_status | 19 | 12-20 02:22 | 12-20 18:51 | 16.48 | 18:59 |

공백을 재지 않은 데이터셋:
- 하루 한 번 쓰는 D0 데이터셋 `binance.constituents`, `binance.funding_info`, `upbit.orderbook_instruments`:
  - Windows 쪽 마지막 파일은 12-19 09:17 실행분이다.
  - 리눅스 첫 실행은 12-20 19:03의 1d 시험 실행이다(20:05 측정의 `first_after`).
  - 따라서 12-20 09:17 실행 한 번이 빠졌다.
- `d0/coinalyze.liquidations_5m`: Windows 쪽 마지막 파일은 12-19 09:23, 리눅스 첫 파일은 12-20 19:23이다(`ext` 작업).
- `raw/collector.incidents`(파일 1개, 2026-11-08)와 `raw/collector.incidents.ws`: 사건이 있을 때만 쓴다. 컷오버 뒤 파일이 없다.
- `d0/logs`: 세그먼트가 아닌 로그 폴더다.

## 읽는 법
- 큰 묶음은 둘이다.
  - Windows가 12-20 09:00 KST 무렵까지 받은 T0 실시간·5분 데이터셋: 공백 약 9.9~10.2 h.
  - 그보다 앞서 끝난 D0와 시간 단위 데이터셋: 공백 15.8~17.5 h. Windows 쪽 마지막 파일이 01:23~03:01 KST이다.
  - 두 묶음의 끝 시각이 다른 이유는 이 문서로 확인하지 못했다(**미확인**). 복사 시점이 데이터 종류별로 달랐을 수 있다.
- `d0/deribit.realized_vol_1h`의 33.48 h는 Windows 쪽 마지막 파일이 12-19 09:22이기 때문이다.
- 파일 시각으로 잰 공백이다. 기록 공백과 같지 않다.
  - 과거 구간을 다시 내주는 API는 첫 리눅스 실행이 공백의 일부나 전부를 채웠을 수 있다. 해당 데이터셋:
    - metrics 6종(`binance.um.oi_hist`, `top_ls_*`, `global_ls_account`, `taker_ls`, `basis`): 30일 재다운로드(`capture/binance.py:85-121`).
    - coinalyze 시리즈: 커서에서 이어 받되 1m은 2일, 5m은 7일까지만 되돌아본다(`d0/jobs.py:758-759`, `:808`). 둘 다 공백보다 길다.
    - `d0/upbit.candles_1s`: `job_upbit_sec`(`d0/jobs.py:504-568`)가 Windows에서 복사된 커서(`_state/upbit-sec-<market>.json`)의 `newest_s`부터 앞으로 받는다.
      - 독립 재계산에 따르면 리눅스 첫 실행이 2026-12-19 18:00:30 UTC(Windows 마지막 03:00 KST 바로 뒤)부터 받기 시작했다.
      - KRW-BTC는 12-19 18시 ~ 12-20 09시 UTC의 모든 시간대에 캔들이 있다.
      - 시장 19개 전부가 1초 단위로 빠짐없이 메워졌는지는 확인하지 않았다(**미확인**).
  - metrics와 coinalyze가 기록 단위로 메워졌는지는 확인하지 않았다(**미확인**).
- 다시 받을 수 없는 실시간 스트림(`book_ticker_1s`, `force_order`, `upbit.trades`, `upbit.orderbook_l1_1s`)의 공백은 그대로 남는다.

## 독립 재계산 (result-verifier, 2026-12-20 22:21 KST)
- `collection_gap.py` 없이 파일 목록에서 다시 셌다.
- raw 22행:
  - 마지막·첫 시각과 공백이 모두 일치했다.
  - Windows T0의 마지막 세그먼트는 `_20261219T23_`(08~09 KST)이다. `_20261220T00_`인 Windows 파일은 없다.
- D0:
  - 1d 압축 뒤라 조각 이름으로는 `last_before`를 셀 수 없다. 그래서 압축 파일에 든 기록의 최대 `recv_ns`로 확인했고, 분 단위로 일치했다.
  - `first_after`는 아직 압축되지 않은 리눅스 조각 이름과 `d0.run_done` 로그로 확인했고, 일치했다.
  - 파일 수는 압축 헤더 수에 18:59 전에 시작한 리눅스 조각 수를 더한 값과 일치했다.
- 불일치:
  - raw 파일 수 10행에서 표가 1~2개 많다(보고서 요약은 9행이라 했으나 그 표의 불일치는 10행이다). 해당 데이터셋: `binance.server_time`, `basis`, `book_ticker_1s`, `force_order`, `global_ls_account`, `taker_ls`, `top_ls_account`, `top_ls_position`, `collector.backup`, `upbit.orderbook_l1_1s`.
    - 원인은 **미확인**이다. 측정 시점에 압축 중이던 세그먼트가 `.jsonl`과 `.jsonl.gz`로 함께 세어졌을 수 있다.
    - 공백 값에는 영향이 없다.
  - 처음 표에서 `d0/upbit.wallet_status` 행이 빠져 있었다. 지금은 추가했다.
  - 처음 글에서 `upbit.candles_1s`를 다시 받을 수 없는 스트림으로 잘못 적었다. 지금은 고쳤다.
