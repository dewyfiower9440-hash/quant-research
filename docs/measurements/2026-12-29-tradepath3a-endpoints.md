# tradepath3a: 마크 1분봉과 펀딩 정산 엔드포인트 확인 (2026-12-29)

계획 `docs/plans/2026-12-29-tradepath3a.md` 1단계. 공개 엔드포인트(키 없음)에 시험 호출 4회(마크 봉 1, 펀딩 이력 3).
값은 기록하지 않고 모양과 헤더만 적는다. 공식 문서는 같은 날 조회했다(`docs/d0.md`의 표에 주소).

## `GET /fapi/v1/markPriceKlines` (BTCUSDT, 1m, limit 3)
- 200, 행 3개, 각 12칸. 칸의 형: 0 정수(시작 시각), 1~4 문자열(시·고·저·종), 5 문자열 `"0"`, 6 정수(끝 시각 =
  시작 + 59,999 ms), 7 문자열 `"0"`, 8 정수 60, 9~11 문자열 `"0"`. 시작 시각은 분 경계다.
- 체결 1분봉(`/fapi/v1/klines`)과 같은 12칸이므로 D0의 `kline_rows`(닫힌 봉만, 분 경계만)를 그대로 쓴다. 거래량
  칸은 뜻이 없다(읽는 쪽은 1~4만 쓴다).
- 응답 헤더 `x-mbx-used-weight-1m`이 있다(가중치 엔드포인트). 가중치는 문서 값(limit < 100: 1, < 500: 2)을 쓴다;
  이 한 번의 호출로 증가분을 재지는 않았다(다른 수집기와 IP를 같이 쓴다).

## `GET /fapi/v1/fundingRate`
- `symbol=BTCUSDT&limit=3`: 200, 행 3개, 필드 `symbol`, `fundingTime`(정수 ms), `fundingRate`(문자열),
  `markPrice`(문자열), `rateType`(문자열). **`fundingTime`은 8시간 격자에서 0 또는 1 ms 뒤**였다(세 행 가운데 하나가
  +1 ms). 응답에 `x-mbx-used-weight-1m` 헤더가 **없다**(가중치가 아닌 IP 한도 엔드포인트: 문서의 500 / 5분 공유와
  맞는다).
- `symbol` 없이 `limit=5`: 200, 서로 다른 5종목의 행 5개. `symbol` 없이 `startTime`(9시간 전) + `limit=1000`: 행
  1,000개(잘림), 841종목, `fundingTime` 오름차순, 전부 `startTime` 이후; 시각의 시간 안 오프셋은 0 ms 417행, 1 ms
  582행, 1,001 ms 1행; `rateType`은 Regular 999, Special 1.
- **쓰지 않기로 한 것:** `symbol` 없는 호출은 한 시간에 2~3회로 전 종목을 받을 수 있지만 문서에 없는 동작이다. D0
  작업은 문서에 있는 종목별 호출(limit 100, 한 시간에 종목당 1회)을 쓴다: 100종목이면 5분 한도 500의 20 %다.
- `markPrice`가 정산에 쓰인 마크 가격인지, 어느 시점의 값인지는 문서에 없다(미확인). 모의매매는 엔진의 규칙(정산이 든
  분의 마크 1분봉 시가)을 먼저 쓰고, 그 봉이 없을 때만 이 필드를 쓴다(계획의 남는 차이 3).

## D0의 분 배정 (`d0/budget.py` `kline_share`)
| 분 (매시) | 쓰는 작업 | 몫 |
|---|---|---|
| 01~04 | `binance-klines-1m` | 50 |
| 05, 06, 09, 10 | `binance-mark-klines-1m` (새로) | 50 |
| 07, 08 | 없음(1h 작업의 분) | 0 |
| 11, 12, 13 | `binance-funding-settled` (새로) | 50 |
| 37, 38 | `binance-klines-backfill` | 40 |
| 그 밖 | `binance-klines-backfill` | 50 |

- 어느 분에도 두 작업이 함께 몫을 갖지 않는다. 가장 큰 분은 그대로다(hh:37 = 1m 11 + contract-ls 61 + 40 = 112,
  상한 120). 새 분들은 1m 11 + 50 = 61.
- 소급 작업은 hh:05, 06, 09~13에 더는 묻지 않는다: hh:06:40에 시작하는 실행은 hh:14부터 묻는다(그 실행의 시간
  예산 540초 가운데 약 100초만 남는다). 다른 다섯 번의 실행은 그대로다.

## 첫 실행 (3단계에서 채운다)

배포(csh로, 2026-12-29): `qr-d0-env`를 커밋 `608a72d`에서 재빌드, 유닛 15개 설치, D0 타이머 열 개를 19:09:01 KST에
다시 시작(멈춘 동안 놓친 1분 주기 없음). Claude가 본 것은 파일 이름·크기·줄 수와 D0 로그의 `d0.run_done` 필드뿐이다
(값은 읽지 않았다).

| 실행 (KST) | 작업 | 호출 | `ip_used_1m_max` | 걸린 시간 | 쓴 것 |
|---|---|---|---|---|---|
| 19:11:20 | `binance-funding-settled` | `fapi_time` 1 + `funding_rate` 64 | 12 | 44.8 s | 종목 63개의 기록(파일 4개), 커서 63개 |
| 20:05:20 | `binance-mark-klines-1m` | `fapi_time` 1 + `mark_klines_page` 64 | 61 | 224.6 s | 종목 64개의 묶음(파일 4개), 커서 64개 |
| 20:11:20 | `binance-funding-settled` | `fapi_time` 1 + `funding_rate` 64 | 12 | 44.4 s | 종목 1개의 기록(파일 1개) |

- 마크 작업의 `ip_used_1m_max` 61은 위 표의 예상(1m 11 + 몫 50)과 같다. 재배포 뒤 모든 D0 작업의 `d0.run_done`
  가운데 가장 큰 값은 62, 재배포 전 같은 날의 가장 큰 값은 61이다(상한 120).
- 재배포 뒤 D0 로그에 warning·error 수준의 줄이 없고 `alerts.log`에 새 줄이 없다. 기존 작업(`1m`, `1h`,
  `binance-klines-1m`, `binance-klines-backfill`, `binance-contract-ls`, `ext`, `upbit-sec`)은 모두 `d0.run_done`으로 끝났다.
- 정산 작업의 로그 필드 `weight`는 1이다(엔드포인트 가중치가 0이라 서버 시각 호출만 보인다): 호출 수는 `calls`로 본다.
- 첫 정산 실행에서 64종목 가운데 63종목만 기록이 있었다(한 종목은 지난 하루에 정산이 없었거나 응답이 비었다:
  값을 읽지 않아 구별하지 않았다, 미확인).
- 둘째 주기(로그의 실행 필드만): 마크 21:05:20 KST는 `fapi_time` 1 + `mark_klines_recent` 64, `ip_used_1m_max` 62,
  44.6 s, 종목 64개의 묶음(커서 뒤의 새 봉만이라 가벼운 엔드포인트를 쓴다); 정산 21:11:20 KST는 호출 65,
  `ip_used_1m_max` 12, 44.7 s, 종목 32개의 기록. 21:37 KST까지 재배포 뒤 warning·error 줄 없음, 모든 작업의
  `ip_used_1m_max` 최대 62, `alerts.log`에 새 줄 없음.
