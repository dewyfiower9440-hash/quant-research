---
status: done
task: data-x2
---

# 데이터 확장 2차: 키가 필요한 무료 소스 + data-x1 남은 결함 (구현까지만)

(저장소 사본: `C:/dev/auto/code/docs/plans/2026-12-03-data-expansion-2.md` — 승인 뒤 그대로 저장)

## 목표
1. D0 job `upbit-wallet`: Upbit `GET /v1/status/wallet`(인증) 1시간마다 응답 전체를 기록한다.
2. Coinalyze 청산 두 경로를 만든다.
   - external `coinalyze.liquidations_1d`: 일 단위 과거 전체를 받는다(거래소별·합산, BTC·ETH와 고정 주요 종목).
   - D0 job `coinalyze-liq`: 분 단위를 겹치게 받아 누적한다. 커서는 데이터를 기록한 뒤 저장한다.
3. D0 job `deribit-rv`: 약 16일 롤링 실현변동성을 하루 1회 받아 누적한다.
4. data-x1 남은 결함 2건을 테스트로 먼저 재현한 뒤 고친다.
   - [medium] Bybit 빠진 날이 있는 달이 완료로 기록된다.
   - [low] Upbit 백필이 D0 잠금을 못 읽으면 무한 대기한다.
5. 엔드포인트를 1회씩 확인한다(저장 없음). 대상은 새 소스, 분기물 심볼 롱숏 3종, Binance CMS `releaseDate`, DefiLlama 목록 형식이다.
6. D12 Bybit 30종목 목록을 만든다. 기준은 2021-01-01 직전 30일 거래대금이고 미래 정보를 쓰지 않는다.

비목표:
- 실행하지 않는 것: 다운로드(파일럿 포함), catalog.db 쓰기·bootstrap 실행, 예약 작업 등록·변경, `C:/dev/qr-d0-env` 변경·재설치, 데이터 큐 상태 변경.
- 바꾸지 않는 것: T0(`capture/`), 의존성(`pyproject.toml`·`uv.lock`), 테스트 삭제·완화, holdout 질의.
- 이번에 안 하는 것: Deribit 체결 메모리 문제(D10 파일럿 뒤 결정), 연구 경로가 새 데이터셋을 읽게 하는 변경.

## 승인 근거
- 사용자 지시(2026-12-03, `task:data-x2`): 범위 1~5와 추가 항목(D12), 키 처리·격리·절대 규칙, 단계 0~6, 한 턴 파일 5개 이내.
- 사용자 승인 메모(2026-12-03): 설계 선택 1·3·4·5·6은 권장안. 설계 선택 2는 1분(6시간마다, 주)과 5분(하루 1회, 보조)을 둘 다 하고 이름을 나눈다.
- data-x1 계획(닫힘)과 엔드포인트 문서, ADR-063(제안), 최종 보고서 §19.8(청산 재료 정정: OI 대리 + Coinalyze 일간 + 분 단위 누적).
- push: 사용자 지시 6단계가 "커밋·push·CI·`git fsck --no-dangling`·HEAD == origin/main"을 명시했다. **이 계획을 승인하면 9단계의 `git push origin main`을 허용한 것으로 기록한다.** 그 밖의 push는 없다.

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
- `tools/fetch_external.py`
- `tools/upbit_candles_backfill.py`
- `tools/register_d0_task.ps1`
- `docs/**`
- `CLAUDE.md`

## 데이터 변경 범위
- 쓰기: 없음(엔드포인트 응답은 화면으로만 보고, 키 값은 화면에도 내지 않는다).
- 읽기만: `C:/dev/qr-data/lake/binance.um.bulk.klines_1m/2020-12/**`(D12 순위), `C:/dev/secrets/upbit.env`·`coinalyze.env`(1단계 1회 확인에서 프로그램이 읽음, 값은 출력하지 않음).
- 건드리지 않음: `C:/dev/qr-data/**`의 나머지, catalog.db, `C:/dev/qr-d0-env`, 예약 작업.

## 조사 결과 (2026-12-03, 읽기만)
- 키 파일 `C:/dev/secrets/upbit.env`·`coinalyze.env`가 있다(이름만 확인, 내용은 읽지 않음).
- lake에는 Binance USDT-M **일봉 벌크가 없고 1분봉**(`binance.um.bulk.klines_1m`)이 있다. → D12 순위는 2020-12-02 ~ 2020-12-31(30일) 1분봉 `quote_volume` 합으로 매긴다. 유니버스는 그 달에 lake 파일이 있는 심볼이다.
- D0 venue 규칙은 `budget.classify`에 있다. Bithumb의 전용 쿨다운 분기를 일반화하면 Coinalyze·Deribit에 그대로 쓸 수 있다. 쿨다운 상태 파일은 `_state/cooldown-<venue>.json`(`net.Guard`)이다.
- D0 job은 `--once <job>` 하나가 예약 작업 하나다(`register_d0_task.ps1`). data-x1의 `qr-d0-bithumb-wallet`은 **아직 등록 전**(재설치 대기)이라 이름을 바꿔도 운영에 영향이 없다.
- Bybit 일 파일은 `external.fetch_bybit_day`가 404면 None을 돌려준다. 그리고 `tools/fetch_external.py` bybit 루프는 그 달 전체를 fetch log에 기록한다 → 결함의 위치.
- Upbit 백필 대기는 `tools/upbit_candles_backfill.py` `throttle()`의 `while True` 루프다(상한 없음).
- `d0.cli --probe`는 엔드포인트마다 1회 호출하고 데이터를 쓰지 않는다(`cli.py:148`).

## 설계 선택
1. **예약 작업 수 (사용자 권장: 늘리지 않음)**
   - (A, 권장) data-x1의 `bithumb-wallet` 작업을 묶음 job `ext`로 바꾼다(작업 `qr-d0-ext`, 매시 hh:22:15).
     - `ext`는 매시 `bithumb-wallet`·`upbit-wallet`을 돌린다.
     - `deribit-rv`는 하루 1회(마지막 성공 UTC 날짜가 오늘이 아니면), `coinalyze-liq`는 1분 간격을 6시간마다, 5분 간격을 하루 1회 돌린다(각각 마지막 성공 기준).
     - 하위 job은 서로 격리한다: 한 job의 실패·건너뜀·쿨다운이 다른 job을 막지 않는다. 각자 잠금 대신 `ext` 잠금 하나를 쓴다.
     - 결과: 작업은 6개 그대로다(1m, 1h, 1d, upbit-sec, contract-ls, ext). 하위 job은 `--once <이름>`으로 따로도 돌릴 수 있다.
   - (B) job마다 작업 하나: 작업 9개. 권장하지 않음.
2. **Coinalyze 분 단위 주기 (사용자 결정 2026-12-03: A와 B를 둘 다 한다):**
   - 주 데이터 `coinalyze.liquidations_1m`: 1분 간격을 6시간마다 받는다. 보관 1,500~2,000점은 약 25시간이므로 19시간 이상 겹친다.
   - 보조 `coinalyze.liquidations_5m`: 5분 간격을 하루 1회 받는다. 보관은 약 5일이다. 노트북이 25시간 넘게 꺼져 1분 데이터가 영구 손실될 때 최대 약 5일 공백을 메운다.
   - 데이터셋(D0 source·카탈로그 항목)과 커서를 따로 둔다.
   - 1단계 표에 두 주기 합계가 한도의 절반 안에 드는지 적는다. 안 들어가면 대상 종목을 줄이고 보고한다.
3. **키 처리:**
   - 새 모듈 `d0/keys.py`를 만든다(표준 라이브러리만).
   - env 파일 파서: 값은 `Secret` 래퍼에 담고, `repr`·`str`은 `***`로 표시한다.
   - `redact()`: 오류 문자열에서 키 값, `Bearer …`, JWT 모양 토큰, `Authorization`·`api_key` 헤더 값을 지운다.
   - Upbit JWT: HS256. payload는 `access_key`와 `nonce`(uuid4)이고, 쿼리가 있으면 `query_hash`(SHA512)와 `query_hash_alg`를 넣는다. 공식 문서 방식대로 구현하고 고정 nonce 테스트 벡터로 검증한다.
   - Fetcher가 남기는 모든 오류·로그 문자열은 `redact()`를 거친다.
   - 키 파일이 없거나 변수가 비면 그 job만 `skipped` 경고 한 줄을 남기고, 종료 코드는 0이다.
4. **venue 격리:**
   - Coinalyze·Deribit을 Bithumb처럼 격리 venue로 둔다: 418·403·429·5xx는 venue 전용 쿨다운, 전역 STOP 없음, Binance 원장 밖.
   - Upbit 418은 기존대로 전역 정지다.
   - `upbit-wallet`의 인증 실패(401과 문서의 오류 이름: IP 불일치, 잘못된 키, 만료 등, 1단계에서 확인)는 쿨다운 키 `upbit-wallet`만 걸고 warn 한 줄을 남긴다. 공개 초봉·분봉 job에는 영향이 없다.
   - 구현: `Endpoint`에 `cooldown_key` 필드(기본은 venue)와 `private` 표시를 더한다.
   - 요청 한도는 각 문서 값의 절반 이하로 둔다.
5. **Bybit 일 파일 판정:**
   - 심볼 폴더 목록(`public.bybit.com/trading/<SYM>/`)을 심볼마다 1회 읽어, 게시된 첫 날·마지막 날과 날짜 집합을 얻는다.
   - 영구 없음: 첫 날 이전, 마지막 날 이후 중 달이 끝나기 전 날짜.
   - 일시 실패: 범위 안인데 목록에 없거나 404·5xx인 날.
   - 달은 그 달의 범위 안 날짜를 모두 받았고, 마지막 게시일이 그 달 말일 이후일 때만 완료로 기록한다.
   - 받은 날은 일 단위로 fetch log에 남긴다. 다음 실행은 빠진 날만 다시 받는다(순수 함수 `bybit_month_plan`).
6. **Upbit 백필 대기 상한:** D0 잠금 대기가 `D0_MAX_WAIT_S`(1800 s, D0 1회 실행 예산 600 s의 3배)를 넘으면 경고하고, 새 종료 코드 6(`EXIT_D0_BUSY`)으로 끝낸다. 도구 docstring에 적는다.

## 단계
턴마다 파일 5개 이내. 각 턴 끝에 관련 테스트를 돌리고, 선언 게이트는 8단계와 턴 끝마다 돌린다.

- [x] 1. 엔드포인트 1회 확인(저장 없음)과 D12 목록 → `docs/measurements/2026-12-03-data-x2-endpoints.md`.
  - Coinalyze 문서(api.coinalyze.net/v1/doc): 엔드포인트, 심볼 표기, 인증 헤더, 한도, 보관 점수. 실제 키로 1회씩 호출한다(거래소 목록, 시장 목록, 일간 청산 BTC).
  - Upbit `/v1/status/wallet` 문서와 실제 키 1회 호출: 응답 형식, 인증 오류 이름, 요청 그룹·한도.
  - Deribit `get_historical_volatility` 1회. 분기물 심볼로 `topLongShortAccountRatio`·`topLongShortPositionRatio`·`globalLongShortAccountRatio` 각 1회. Binance CMS 1페이지(`releaseDate`). DefiLlama `/stablecoins`.
  - 키 값은 어디에도 출력하지 않고, 응답은 형식과 일부 필드만 적는다.
  - **분기물 롱숏이 응답하지 않으면 `binance-contract-ls`의 대안을 문서에 적고 멈춘다(사용자 결정).**
  - D12: lake 1분봉 2020-12-02 ~ 12-31 `quote_volume` 합으로 순위를 매긴다(읽기만). 상위부터 Bybit 폴더 목록 1회로 2021-01-01 이전 첫 파일이 있는지 확인하고, 없으면 다음 순위로 채워 30개를 만든다. 기준일·창·순위·제외 이유를 표로 적는다.
- [x] 2. Bybit 빠진 날 결함(턴 A): `bulk/external.py`(폴더 목록 파서, `bybit_month_plan`, 일 단위 fetch log), `tools/fetch_external.py`(bybit 루프), `tests/bulk/test_external.py`.
  - 검증: 수정 전 실패 테스트를 먼저 쓴다(빠진 날이 있는 달이 완료로 남음). 영구 404와 일시 404를 구분하는 테스트, 빠진 날만 다시 받는 테스트를 둔다.
- [x] 3. Upbit 백필 무한 대기(턴 A 또는 B): `backfill/upbit_markets.py`(대기 상한 판정 순수 함수), `tools/upbit_candles_backfill.py`(종료 코드 6), `tests/backfill/test_upbit_markets.py`.
  - 검증: 상한 전과 후의 판정을 테스트한다. `uv run pyright tools/upbit_candles_backfill.py`.
- [x] 4. Coinalyze 일간(턴 B): `bulk/external.py`(파서·fetch·키 헤더·한도 절반 페이싱·redaction 적용), `tools/fetch_external.py`(`--sources coinalyze`, 키 경로 인자, 키가 없으면 그 소스만 건너뜀), `tests/bulk/test_external.py`, `catalog/bootstrap.py`(새 데이터셋을 `EXPANSION_1_DATASETS` 쪽 미호출 등록 함수에 추가), `tests/catalog/test_catalog.py`.
  - 검증: 가짜 키 MockTransport, 페이지·거래소별·합산 행, 418·429 정지, 키가 오류에 나오지 않음, 키 없음은 건너뜀.
- [x] 5. 키 모듈(턴 C): `d0/keys.py`(env 파서, `Secret`, `redact`, Upbit JWT), `tests/d0/test_keys.py`.
  - 검증: JWT 테스트 벡터(고정 nonce, 쿼리 있음·없음), redaction(키·서명·Bearer·Authorization), `repr`에 값이 없음, 파일 없음·변수 빔.
- [x] 6. D0 job 3개와 venue(턴 D, 두 번에 나눔): `d0/budget.py`(venue, 엔드포인트, `cooldown_key`, 격리 분류), `d0/net.py`(base, 인증 헤더 주입, 오류 redaction), `d0/jobs.py`(`upbit-wallet`, `coinalyze-liq`, `deribit-rv`, 묶음 `ext`), `d0/cli.py`(`--loop` 일정, 키 경로 인자, probe 대상), `tests/d0/test_d0.py`.
  - 검증:
    - 격리: Coinalyze·Deribit 418·403·429·5xx 뒤 STOP 없음, 원장 불변, 다른 job 계속.
    - Upbit 401 계열은 `upbit-wallet`만 쿨다운하고 초봉은 계속된다. Upbit 418은 여전히 전역 정지다.
    - 키 없음은 그 job만 건너뛰고 종료 코드는 0이다.
    - Coinalyze 1m·5m 커서는 따로이고 쓰기 성공 뒤 저장되며, 창이 겹쳐도 중복이 없다.
    - `deribit-rv`는 하루 1회, Coinalyze 1m은 6시간, 5m은 하루 1회 주기를 지킨다. `ext` 하위 job 실패가 서로 격리된다.
    - 기존 job은 그대로다.
- [x] 7. 운영 문서(턴 E): `tools/register_d0_task.ps1`(`bithumb-wallet` 작업을 `qr-d0-ext`로, 작업 수 6 유지, Rollback 처리), `tests/powershell/RegisterTasks.Tests.ps1`, `docs/d0.md`(새 job·키 파일·쿨다운 규칙·재설치 절차), `docs/decisions.md`(ADR-063 덧붙임 — 제안 상태), `docs/progress.md`, `CLAUDE.md`(지도 한 줄 + Gotchas).
  - 검증: `Invoke-Pester -Path tests/powershell`(게이트·CI 밖), PSScriptAnalyzer.
- [x] 8. 리뷰·게이트: code-reviewer 1회와 **security-auditor 1회(키 처리)**를 한다. CONFIRMED high/medium만 테스트로 재현해 반영하고, 반영분만 재리뷰한다. 선언 게이트를 그대로 포그라운드로 돌린다. 리뷰 보고 뒤 승인이 풀리면 `task:data-x2` 첫 줄을 요청한다.
- [x] 9. 커밋·push: `/commit`으로 논리 단위 커밋, `git push origin main`, CI(`event == push`, `workflowName == ci`) 끝까지, `git fsck --no-dangling`, HEAD == origin/main. 계획 닫기(`status: done`)는 마지막 편집이다.

## 위험
- Coinalyze 무료 한도와 보관 점수가 기억과 다를 수 있다 → 1단계 문서 값을 기준으로 한다. 한도의 절반 안에 못 들어가면 대상 종목을 줄이고 보고한다.
- Upbit 허용 IP가 지금 IP와 다르면 1단계 호출이 401이다 → 정상 경로(쿨다운) 확인으로 기록하고, 응답 형식은 문서 기준으로 둔다(미확인 표시).
- 분기물 롱숏이 응답하지 않으면 6단계 전에 멈춘다.
- D12의 유니버스는 lake에 있는 심볼뿐이다(그 시점 상장 심볼 중 lake에 없는 것은 빠진다) → 문서에 적는다.
- `ext` 묶음은 하위 job 하나가 오래 걸리면 뒤 job이 늦어진다 → 하위 job마다 시간 예산을 둔다(Coinalyze 120 s, 나머지 60 s).
- 키 노출: 테스트는 가짜 키만 쓰고, 실제 키 호출은 1단계의 1회 확인뿐이며 응답·헤더를 저장하지 않는다. security-auditor로 확인한다.
- 파일 수: 약 20개, 6턴 이상. 턴마다 `task:data-x2` 첫 줄이 필요하다.

## 완료 기준
- 선언 게이트 통과(포그라운드, 종료 0), CI 통과(run id), `git fsck` 이상 없음, HEAD == origin/main.
- security-auditor에서 CONFIRMED high/medium이 없거나, 모두 반영한 뒤 재확인한다.
- 최종 보고 8절:
  - 한 줄 결론
  - 엔드포인트 표
  - 바꾼 파일
  - 검증(게이트·CI·fsck·보안 감사)
  - D0 재설치 절차(data-x1 + data-x2 한 번에, 관리자 PowerShell, 새 커밋 기준, 작업 목록과 확인 방법)
  - 다운로드 실행 명령(빈자리 없이 복사 가능, D12 30종목 포함)
  - 미완료·리스크
  - 정할 것
