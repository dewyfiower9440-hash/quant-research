---
status: in-progress
task: data-x1
---

> 재승인용 개정(2026-12-03): 첫 승인 뒤 저장본의 승인 기록을 hook이 신뢰하지 않아(유효한 v2 승인 없음) 다시 제시한다.
> 1단계 결과(`docs/measurements/2026-12-03-data-x1-endpoints.md`)와 사용자 결정을 반영: **D1 제외**(USDT-M 청산 벌크 없음),
> **D2는 있는 구간만**(CM 2023-06-25 ~ 2024-10-14), **D13 제외**(키 없는 공개 경로 미확인), L2는 `contractType` 대신 분기물
> 심볼(`BTCUSDT_<YYMMDD>`)로 조회(파라미터가 무시됨을 확인), `deribit.index_1h`는 펀딩 이력의 시간별 `index_price`,
> `deribit.realized_vol_1h`는 최근 약 16일 롤링 조회를 시간 단위로 병합, EOHSummary는 있는 5개월 그대로.

# 데이터 확장 1차 (무료·키 없음, 구현까지만)

(저장소 사본: `C:/dev/auto/code/docs/plans/2026-12-03-data-expansion-1.md` — 내용 동일)

## 목표
`C:/dev/auto/working/2026-12-03-data-expansion-plan.md`(기준 문서) §1의 D1~D15, L1·L2를 기존 틀(벌크 extras·tiers,
external, Upbit 분봉 백필, D0 job)에 붙여 **구현과 테스트까지** 한다. 실행(다운로드·등록·예약 작업)은 사용자가 나중에 한다.

비목표: 다운로드(파일럿 포함) 실행, catalog.db 쓰기·`bootstrap` 실행, 예약 작업 등록·변경(qr-d0-* 포함),
`C:/dev/qr-d0-env` 변경·재설치, 데이터 큐 상태(`run/data-queue*.json`) 변경, T0(`capture/`) 변경, 키가 필요한 항목
(Upbit 입출금 상태, FRED, ECOS, SoSoValue, Binance histDataLink), 새 도구(`tools/*.py` 새 파일), 연구 경로가 새 데이터셋을
읽게 하는 변경, holdout 질의, 테스트 삭제·완화, L3(Bybit 청산 WebSocket — 기준 문서에서 선택, 이번 제외).

## 승인 근거
- 사용자 지시(2026-12-03, `task:data-x1`): 단계 0~4, 절대 규칙 1~6, 파일 수 hook(한 턴 5개 이내).
- 사용자 승인 메모(2026-12-03): 설계 선택 1~4 모두 A. (1) Bithumb 격리 — venue `bithumb`의 418·403·429·5xx는 bithumb
  전용 쿨다운으로만 처리, 전역 STOP-418 파일을 만들지 않고 Binance weight 원장에 넣지 않으며 다른 job을 멈추지 않음(테스트로
  묶음). Binance·Upbit의 기존 418 전역 정지는 그대로. (2) D11에 `deribit.index_1h`·`deribit.realized_vol_1h` 포함.
  (3) 1단계에 Upbit 공지(상장·유의종목 지정·거래지원 종료) 이력의 공개 경로 확인 추가 — 공식 문서에 없는 경로면 Binance CMS처럼
  낮은 빈도·실패 허용·실패는 기록만으로 `exchange.announcements`에 넣고, 경로가 없으면 표에 "없음".
- 기준 문서: `working/2026-12-03-data-expansion-plan.md`, `working/2026-12-03-data-source-inventory.md`,
  최종 보고서 §13·§17(결정 5·7)·§18.
- push: 사용자 지시 4단계가 "CI·커밋 뒤 `git fsck`와 HEAD == origin/main 확인"을 명시했다. **이 계획을 승인하면
  8단계의 `git push origin main`을 허용한 것으로 기록한다.** 그 밖의 push는 없다.

## 변경 범위
- `src/quant_research/bulk/**`
- `src/quant_research/backfill/**`
- `src/quant_research/catalog/bootstrap.py`
- `src/quant_research/d0/**`
- `tests/bulk/**`
- `tests/backfill/**`
- `tests/catalog/**`
- `tests/d0/**`
- `tests/powershell/**`
- `tools/bulk_extras.py`
- `tools/fetch_external.py`
- `tools/upbit_candles_backfill.py`
- `tools/run_data_queue.py`
- `tools/register_d0_task.ps1`
- `docs/**`
- `CLAUDE.md`

## 데이터 변경 범위
- 없음. 엔드포인트 확인은 응답을 화면으로만 본다(파일·lake·catalog에 쓰지 않음).
- 건드리지 않음: `C:/dev/qr-data/**`(lake, catalog.db, run/, d0/), `C:/dev/qr-d0-env`, 예약 작업.

## 조사 결과 (2026-12-03, 읽기만)
- 벌크 kind 표는 `tools/bulk_extras.py:96-113`의 `kinds` 사전(데이터셋, `data/futures/um/...` 접두, 일/월, 파서, 격자)이다.
  경로가 `futures/um`으로 고정돼 있어 cm·option 시장 경로를 넣어야 한다. "받을 수 없는 달"은
  `checked.note_unavailable`(`tools/bulk_extras.py:340`)이 이미 기록한다. 월 묶음 다운로드·체크섬·lake 쓰기는
  `bulk/extras.py:95-171`(`download_month_group`).
- tier 표는 `bulk/tiers.py:40-49`, 키가 dataset id다. `agg_flow_1m`은 `top=10`. 파일럿 → 투영 → `decide`(상한 200GB, 여유
  50GB)는 `tiers.py:131-146`.
- external은 소스별 `parse_*`(순수) + `fetch_*`(httpx, 페이지 상한 `MAX_PAGES`) + `write_monthly`(월 단위 버전 파일,
  `bulk_file` 기록) 구조(`bulk/external.py`). 도구는 `tools/fetch_external.py`의 `SOURCES`.
- Upbit 분봉 백필(`tools/upbit_candles_backfill.py`)은 잠금 `run/upbit-backfill.lock`, 418 즉시 정지(exit 5), 게이트(exit 3),
  첫 실행에 종목·끝 시각 고정, `--rate` 기본 6/s. D0 초봉은 같은 candle 그룹을 ≤ 5/s로 쓴다(`d0/jobs.py:50`). 합이 10/s를
  넘을 수 있다 → 백필 ≤ 4/s + D0 잠금이 잡혀 있으면 양보.
- D0: job 이름은 `jobs.py:29-31`(`JobName`, `JOBS`, `STALE_LOCK_S`)과 `RUNNERS`(`jobs.py:492`), 엔드포인트·weight는
  `budget.ENDPOINTS`, `Venue = Literal["binance", "upbit"]`(`budget.py:23`, `net.py` `BASE`). hh:07 분의 계획 weight는 이미
  108/120(`jobs.py:9`) → 새 Binance job은 다른 분에 둔다.
- 부재 규칙: `select_upbit_targets`가 UTC 날짜 문자열(`absent_day`)로 하루 1회만 센다(`jobs.py:247-251`). docs/d0.md
  Open items 첫 항목의 틈(밀린 1d 실행 + 다음 정시 실행이 서로 다른 날)이 남아 있다.
- **카탈로그 위험:** `bootstrap()`은 `tools/bulk_extras.py:202`, `fetch_external.py:49`, `upbit_candles_backfill.py:105`,
  측정 도구 4개 등에서 매번 불린다. 새 데이터셋을 기존 `DATASETS`에 넣으면 다음 예약 다운로드·측정 실행 때 **자동으로
  등록이 실행된다**(규칙 1·4 위반). → 새 항목은 별도 상수 `EXPANSION_1_DATASETS`와 `bootstrap()`이 부르지 않는 함수
  `bootstrap_expansion_1(c)`에 두고, ADR 승인 뒤 사용자가 연결한다.
- `tools/*.py`는 게이트의 pyright·테스트 밖이다(Gotchas) → 새 판단 로직은 `src`의 순수 함수로 두고 테스트하며, 바꾼 도구는
  `uv run pyright tools/<file>.py`로 따로 본다.
- 마지막 ADR은 ADR-062(`docs/decisions.md:760`) → 초안은 ADR-063(제안).

## 설계 선택
1. **새 데이터셋의 카탈로그 항목:** (A, 권장) 별도 상수 + 호출되지 않는 등록 함수 / (B) 기존 `DATASETS`에 추가 — 다음
   실행 때 자동 등록되므로 기각 / (C) ADR만 쓰고 코드 없음 — 지시("bootstrap 항목까지")와 다름.
2. **D5 top 30:** (A, 권장) 데이터셋은 그대로 `binance.um.bulk.agg_flow_1m`, 큐 요청 키 `binance.um.bulk.agg_flow_1m@top30`
   (Tier top=30)를 추가하되 기본 큐에는 넣지 않음 / (B) 별도 데이터셋 id — 같은 집계를 두 이름으로 나눠 불필요.
3. **D0 새 job의 예약:** (A, 권장) 새 job 2개(`bithumb-wallet`, `binance-contract-ls`)를 `register_d0_task.ps1`에 작업 2개로
   추가(hh:22·hh:37, 1m과만 겹침: 11 + contract-ls ≤ 60 ≤ 120) / (B) 기존 1h job 안에 넣기 — hh:07 분이 108/120이라 불가.
4. **Bybit 소스:** external에 둔다(지시대로). 공개 파일에는 체크섬이 없으므로 sha256을 직접 기록하고, 원본은 메모리에서
   집계 후 버린다(`bulk/flow.py`의 1분 집계 재사용).

## 단계
턴마다 파일 5개 이내. 각 턴 끝에 해당 테스트만 돌려 확인하고, 선언 게이트는 7단계에서 1회.

- [x] 1. 엔드포인트 1회 조회(저장 없음). 첫 항목 COIN-M `liquidationSnapshot` 최신 달, USDT-M이 2024-03-31에서 끝나는지.
  그다음 CM klines·펀딩, 분기물 심볼 목록, bookTicker 범위, 옵션 BVOLIndex·EOHSummary 시작일, Upbit 분봉 최장 과거
  (KRW-BTC), Coinbase 캔들, Deribit history 체결 조회, Deribit 펀딩·지수·실현 변동성, Bybit 공개 파일 경로(체결·호가),
  DefiLlama 스테이블코인, Binance CMS·Bitget 공지, Upbit 공지(상장·유의종목 지정·거래지원 종료) 이력의 공개 경로(없으면
  "없음"), Bithumb 공개 자산 상태, Binance `/futures/data/*`의 `contractType`. 결과 표(존재, 시작일, 형식, 한도)는
  `docs/measurements/2026-12-03-data-x1-endpoints.md`에 쓴다(이 계획 파일은 고치지 않는다 — 고치면 승인이 풀림).
  계획과 다르면 그 문서에 차이와 영향을 적고, 구현 범위가 바뀌는 차이면 멈추고 묻는다.
  검증: 소스마다 1행, 출처 URL·응답 일부 인용.
- [x] 2. Binance 벌크(턴 A): `bulk/extras.py`(파서: liquidationSnapshot(cm만), bookTicker, BVOLIndex, EOHSummary;
  cm·delivery klines는 기존 klines 파서 재사용), `tools/bulk_extras.py`(시장 경로 um·cm·option, 새 kind, cm 심볼·분기물
  심볼 목록; cm 청산 2024-10-14 이후 달은 기존 "받을 수 없는 달" 기록 경로로; USDT-M 청산 kind는 만들지 않음), `bulk/tiers.py`(새 tier, `agg_flow_1m@top30` 기본 끔),
  `tests/bulk/test_extras.py`, `tests/bulk/test_tiers.py`.
  검증: 파서 고정 샘플(스키마·시각·중복), 경로 생성, 받을 수 없는 달 판정, tier 파일럿 → 투영 → 상한 경로.
  `uv run pyright tools/bulk_extras.py`.
- [x] 3. external(턴 B): `bulk/external.py`(coinbase.candles_1m, deribit.trades_flow_1h, deribit.funding_1h,
  deribit.index_1h, deribit.realized_vol_1h, bybit.trading_flow_1m, defillama.stablecoins_1d, exchange.announcements(Binance CMS·Bitget, 1단계에서 경로가 확인되면 Upbit 공지 —
  비공식 경로는 낮은 빈도·실패 허용·실패는 기록만)), `bulk/flow.py`(체결 → 1분/1시간 집계 공용), `tools/fetch_external.py`(새 소스, 속도 상한,
  418·429 즉시 정지), `tests/bulk/test_external.py`, `tests/bulk/test_flow.py`.
  검증: 가짜 HTTP(`httpx.MockTransport`)로 페이지·이어받기·418·429, 집계 합계 보존(원본 거래대금 = 집계 합), 경계 분,
  공지 범주 분류. `uv run pyright tools/fetch_external.py`.
- [x] 4. Upbit 분봉·카탈로그(턴 C): `src/quant_research/backfill/`에 시장 목록 규칙(결정 7: `UPBIT_FIXED` + 장기 거래대금
  상위, 총 50, 첫 실행에 고정)과 candle 그룹 공유 속도 규칙(≤ 4/s, D0 `upbit-sec` 잠금이 잡혀 있으면 대기)을 순수 함수로,
  `tools/upbit_candles_backfill.py`가 그것을 씀, `catalog/bootstrap.py`(`EXPANSION_1_DATASETS`, lag 사전값,
  `bootstrap_expansion_1` — 호출처 없음), 테스트(`tests/backfill/`, `tests/catalog/`).
  검증: 50개 선택(고정 포함·중복 없음·상장 폐지 제외), 속도 상한, 잠금 양보, 새 항목이 `bootstrap()` 결과에 없다는 테스트,
  `bootstrap_expansion_1`이 epoch 2 봉인 창을 붙인다는 테스트(메모리 catalog).
- [x] 5. D0(턴 D, 두 번에 나눔): (5a) 부재 규칙 보완 — 덧붙임 종목의 부재 횟수는 마지막으로 센 순위에서 12시간 이상
  지났을 때만 올림(`absent_at_ns`; 예전 상태의 `absent_day`는 그대로 읽음), `tests/d0/test_upbit_markets.py`에 밀린 1d +
  정시 실행 회귀 테스트(먼저 실패 확인). (5b) job `bithumb-wallet`(1시간, Bithumb 공개 자산 상태, venue `bithumb`),
  job `binance-contract-ls`(BTC·ETH × 현재·다음 분기물 심볼, 분기물별 롱숏·OI, 1시간, 30일 롤링 백필, 실행당 호출 상한으로 분당
  weight ≤ 1m 11 + 이 job ≤ 120), `budget.ENDPOINTS` 등록, `check_plan` 테스트, 실패 격리(한 소스 실패가 다른 소스를
  막지 않음). **Bithumb 격리**(`budget.classify`·`net.Fetcher`): venue `bithumb`의 418·403·429·5xx는 bithumb 전용
  쿨다운으로만 처리 — 전역 STOP-418 파일 없음, Binance weight 원장 기록 없음, 다른 job·venue 정지 없음. 테스트: bithumb
  418/403/429/5xx 뒤 STOP 파일 부재·원장 불변·같은 Fetcher의 Binance·Upbit 호출 계속, 그리고 Binance·Upbit 418은 여전히
  전역 정지. 기존 job 4개의 동작·weight는 그대로(기존 테스트 무수정 통과).
- [x] 6. 운영 문서(턴 E): `tools/register_d0_task.ps1`(작업 2개 추가, 실행 안 함, `-WhatIf` Pester만),
  `tests/powershell/RegisterTasks.Tests.ps1`, `docs/d0.md`(새 job, 재설치 절차를 새 커밋 기준으로, Open items 갱신),
  `docs/decisions.md`(ADR-063 초안 — 제안 상태: 데이터셋, lag, epoch 2 봉인 창, 용량 상한, "받는 것은 전부, 쓰는 것은
  VOI·가설로"), `docs/progress.md`, `CLAUDE.md` 프로젝트 지도 한 줄.
  검증: `Invoke-Pester -Path tests/powershell`(게이트·CI 밖).
- [x] 7. 리뷰·게이트: code-reviewer 1회, CONFIRMED high/medium만 반영(반영분만 재리뷰). 선언 게이트를 그대로 포그라운드로
  실행. (리뷰 보고 뒤 승인이 풀리면 `task:data-x1` 첫 줄을 요청한다.)
- [ ] 8. 커밋·push: `/commit`으로 논리 단위 커밋, `git push origin main`, CI(`event == push`, `workflowName == ci`) 끝까지,
  `git fsck --no-dangling`, `git rev-parse HEAD` == `origin/main`. 계획 닫기(`status: done`)는 마지막 편집.

## 위험
- 엔드포인트가 기준 문서와 다를 수 있음(특히 COIN-M 청산 최신 달, `contractType`, Bybit 호가 경로, Bithumb 공개 상태의
  현재 버전) → 1단계에서 확인, 범위가 바뀌면 멈춤.
- Upbit 장기 거래대금 상위는 지금 상장된 종목에서만 고를 수 있다(상장 폐지 종목의 과거 분봉 조회 가능 여부 미확인) →
  생존 편향. 데이터 수집 목록일 뿐 연구 유니버스가 아니라고 ADR에 적는다.
- `agg_flow_1m@top30`은 ADR-049 보강 2의 `--top` 미래 정보 문제를 그대로 가진다 → 기본 끔, 연구에 쓸 때 ADR에서 다룸.
- Binance CMS 공지 경로는 공식 비권장 → 낮은 빈도, 실패 허용, 실패는 기록만.
- D0 코드 변경은 재설치 전까지 예약 작업에 반영되지 않는다(사용자가 관리자 PowerShell로 재설치).
- 파일 수: 전체 약 22개 → 5턴 이상. 턴마다 "계속"이 필요하다.

## 완료 기준
- 선언 게이트 통과(포그라운드, 종료 코드 0), CI 통과(run id), `git fsck` 이상 없음, HEAD == origin/main.
- 엔드포인트 확인 표(1단계), 실행 명령 목록(기준 문서 §2 순서)과 소스별 예상 시간·용량표, 파일럿이 필요한 것(D5 top 30,
  D10), 재설치 절차(새 커밋 기준)를 보고서에 담는다. 실행은 하지 않는다.
