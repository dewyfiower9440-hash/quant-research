# 공개 자료 받기 (srcloop1b 2~4단계, 2026-12-30 KST)

- 받은 것은 lake에 저장된 파일이다. 이 기록은 도구의 보고(행 수·쓴 달 수·초)와 파일 **이름**만 본다. 받은 값은
  읽지 않았다: 어떤 자료가 수익과 관계가 있는지에 대해 아무것도 말하지 않는다.
- 도구: `tools/fetch_external.py`(csh, `DATA_ROOT=/home/csh/dev/qr-data`). 요청 머리말의 `User-Agent`는 이번에
  `external-fetch`로 바꿨다(전에는 프로젝트 이름이 들어 있었다). 키는 쓰지 않는다.
- 받는 달에는 H_hist(2023-01~2024-11)도 들어간다(기존 벌크와 같다). 연구 역할은 연구 창의 월만 연다.

## 1차 받기 (전면 실행, exit 0)

`uv run python tools/fetch_external.py --sources fng coinmetrics dvol deribit-funding`

| 소스 | 데이터셋 | 행 | 쓴 달 | 초 |
|---|---|---|---|---|
| `fng` | `alternative.fng_1d` | 3,250 | 107 | 2.2 |
| `coinmetrics` | `coinmetrics.asset_1d` | 5,108 | 168 | 1.7 |
| `dvol` | `deribit.dvol_1h` | 101,116 | 140 | 51.9 |
| `deribit-funding` | `deribit.funding_1h`, `deribit.index_1h` | 122,618 | 336 | 304.3 |

실패한 소스 없음. 418 / 429 없음.

## 1차 뒤의 대장 (`run/source-inventory/rows-20261229T153354Z.jsonl`)

| 데이터셋 | 월 수 (처음..끝) | lake 종목 수 | w1 월 | w2 월 | 사이 | 뒤 | 연구가 여는 월 |
|---|---|---|---|---|---|---|---|
| `alternative.fng_1d` | 107 (2018-02..2026-12) | 1 | 36 | 19 | 23 | 6 | 57 |
| `coinmetrics.asset_1d` | 84 (2020-01..2026-12) | 2 | 36 | 19 | 23 | 6 | 57 |
| `deribit.dvol_1h` | 70 (2021-03..2026-12) | 2 | 22 | 19 | 23 | 6 | 43 |
| `deribit.funding_1h` | 84 (2020-01..2026-12) | 2 | 36 | 19 | 23 | 6 | 57 |
| `deribit.index_1h` | 84 (2020-01..2026-12) | 2 | 36 | 19 | 23 | 6 | 57 |

- 다섯 데이터셋 모두 **w1과 w2에 걸친다**(`dvol`은 w1의 22개월: 2021-03부터). 모두 계약 이름으로 저장되지 않은
  자료라(시장 전체 또는 BTC·ETH) 구성원-월 커버리지는 0이 정상이다.
- lake 종목 이름(대장의 `symbol_sample`): `fng` = `MARKET`; `coinmetrics`, `dvol`, Deribit 펀딩·지수 = `BTC`, `ETH`.
- 등록된 지연(카탈로그): `fng` 25시간, `coinmetrics` 24시간, Deribit 세 자료 0.08시간(5분).

## 2차 받기 (csh 사용자 유닛 `qr-srcloop-fetch`, 진행 중)

- 스크립트 `/home/csh/dev/srcloop-fetch.sh`(저장소 밖): `coinbase` → `bybit` → `deribit-trades`를 차례로, 소스마다
  도구를 한 번 실행한다. 로그 `run/srcloop-fetch/fetch-20261229T152413Z.log`(시작·끝 줄과 도구의 보고).
  418 / 429로 멈추면 다음 소스로 가지 않는다. 이어받기는 `run/external-fetched.json`.
- 시작 2026-12-29 15:24 UTC. 15:33 UTC에 `coinbase.candles_1m`은 첫 페어의 2020-01..2020-07(7개월, 7.8 MB).
- **소요 추정(첫 구간의 속도에서)**: 한 페어의 한 달에 약 1.2~1.5분 → 10개 페어 × 84개월 ≈ 17~21시간(Coinbase만).
  크기는 한 페어의 한 달에 약 1.1 MB → 전체 약 1 GB(추정). `bybit`와 `deribit-trades`의 소요는 아직 모른다(**미확인**).
- 끝나면 대장을 다시 내고 이 문서의 "2차 결과"에 적는다.

## 검증

- 1차 뒤 대장의 재집계: `result-verifier`(아래 "재집계").

## 재집계

`result-verifier`가 lake의 파일 이름만으로 다시 셌다(값은 열지 않음): `alternative.fng_1d` 107개월(2018-02..2026-12),
`coinmetrics.asset_1d` 84, `deribit.dvol_1h` 70(2021-03부터), `deribit.funding_1h` 84, `deribit.index_1h` 84;
w1 / w2는 36 / 19(DVOL은 22 / 19), 사이 23, 뒤 6; 종목은 `MARKET` / `BTC`, `ETH`. 대장의 값과 모두 일치했다.
연구가 여는 월과 지연은 카탈로그가 필요해 재집계하지 않았다.

## 2차 결과

- **아직 끝나지 않았다**(2026-12-29 22:09 UTC, 시작 뒤 6.75시간): 유닛은 `active`, 로그는 `start coinbase` 한 줄.
  `coinbase.candles_1m`은 `BTC-USD` 84개월, `ETH-USD` 84, `SOL-USD` 67, `XRP-USD` 27개월째(파일 이름만 셈), 259 MB.
  속도는 추정(10개 페어에 17~21시간)과 맞는다: Coinbase만 약 13시간이 더 걸린다(추정). `bybit`와 `deribit-trades`는
  시작 전이고 소요는 **미확인**이다. 디스크 여유 63 GB(멈춤 기준 20 GB).
- 그래서 `coinbase_close`, `bybit_*`, `deribit_opt_*` 열은 '받은 뒤 확인'으로 남는다: 끝나면 대장을 다시 내어 두 창에
  걸치는지 재집계하고, 걸치지 않는 자료의 열은 목록과 코드에서 뺀다(`srcloop2`의 첫 단계).
