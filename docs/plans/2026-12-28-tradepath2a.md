---
status: in-progress
task: tradepath2a
---

# tradepath2a: 모의매매가 백테스트와 같은 자료를 갖게 한다 — D0 1분봉 수집과 호가 범위 확대 (매매 경로 네 계획 중 둘째의 앞 절반)

## Context
- `tradepath1`(닫음, 커밋 `c2a9cac` / `75a7157`)로 통과 판정이 모의매매에 닿게 됐지만, 모의매매는 1h·봉 열·단일 전략만
  거래한다. 넓히려면(1d / 4h, 유니버스 v2와 상위 M, 죽은 봉 규칙) 먼저 **자료**가 있어야 한다. 조사(2026-12-28, 코드에서
  확인):
  1. 실시간 호가(`binance.um.book_ticker_1s`)는 T0 수집기가 시작할 때 고른 상위 50종목뿐이다
     (`src/quant_research/config.py:29` `binance_top_n` 50, `capture/run.py:350`: 목록은 시작 때 한 번 정해지고
     갱신되지 않는다). validator는 유니버스 v2(상위 100)에서 판정한다.
  2. 체결가 1분봉과 거래대금은 실시간으로 없다(`paper/run.py:240` "Live 1m klines are not collected"). 백테스트의 죽은 봉
     규칙(ADR-087: 거래대금 0), 상위 M 순위, 신호·변동성은 모두 klines로 계산된다. 모의매매는 호가 중간값 봉으로
     계산한다(다른 양).
  3. 1d 전략은 신호 창 최대 89일 + 변동성 준비 구간이 필요한데 피드는 45일이다(호가 45일에 237 MB).
- 사용자 결정(2026-12-28, 세 질문): ① T0 수집기를 **상위 100으로 확대**, ② **D0에 1분봉 수집 추가**, ③ **신호는 1분봉,
  체결은 호가**.
- 이 계획은 수집만 만든다. 모의매매가 그 자료를 읽어 쓰는 것은 다음 계획 `tradepath2b`다(아래 "뒤의 계획").
- 조사에서 나온 제약:
  - D0의 분당 가중치 상한은 120(IP 한도 2400의 5 %, `d0/budget.py:37-40`)이다. 100종목을 매분 받으면 넘는다. 모의매매의
    가장 짧은 결정 주기는 1h이므로 **매시간 한 번** 받으면 상한을 바꾸지 않고 들어간다(상한은 바꾸지 않는다).
  - `/fapi/v1/klines`의 가중치는 저장소 문서에 없다(기억으로는 limit < 100 = 1, < 500 = 2: **미확인**, 1단계에서 공식
    문서와 응답 헤더로 확인한다).
  - D0는 catalog.db를 열지 않고 `capture/`를 가져오지 않는다(`docs/d0.md:8-9`). 유니버스 v2 구성원은 catalog에만 있다.
  - `docs/d0.md:3`: 연구는 지연 정책과 `seal_window`가 등록되기 전에는 D0 자료를 읽지 않는다.
  - catalog의 유니버스는 마지막으로 불러온 유니버스 보고서만큼만 최신이다(리눅스에서 벌크 유니버스 도구 미이식,
    2026-12-05부터 벌크 수집 정지).

## 목표
(1) D0가 유니버스 v2 현재 구성원의 Binance 선물 1분봉(거래대금 포함)을 매시간 받고, 과거 150일을 한 번 소급해 채운다.
(2) T0 수집기가 그 구성원의 호가를 받는다(상위 100 ∪ 구성원 파일). (3) 두 수집기가 같은 종목 파일을 본다.
(4) 요청 가중치·저장량·메모리를 실측해 기록한다.
비목표: 모의매매 코드의 변경(`tradepath2b`), 연구·validator가 이 자료를 읽는 것(읽지 않는다: 등록하지 않는다), D0 가중치
상한의 변경, 벌크 수집의 재개와 `tools/bulk_universe.py` 이식(자기 계획), 유니버스 규칙의 변경, 기존 1분봉 벌크 자료
(`binance.um.bulk.klines_1m`)에 REST 행을 섞는 것(하지 않는다).

## 선택한 접근
- **종목 파일.** 새 도구 `tools/export_universe_symbols.py`(D0도 capture도 아닌 쪽): catalog.db를 읽기 전용으로 열어 규칙
  v2의 **가장 최근 달 구성원**을 `<data root>/run/universe-symbols.json`에 쓴다(dry run 기본, `--write`; 규칙, 달, 종목 수,
  내보낸 시각, catalog가 덮는 마지막 달을 싣는다; 원자적 쓰기). 구성원이 한 달 넘게 묵었으면 그 사실을 출력한다(거부하지
  않는다: 고치는 것은 벌크 유니버스 계획이다).
- **D0 작업 `binance-klines-1m`**(틀: `d0/jobs.py` `job_binance_contract_ls`의 종목별 커서·호출 상한, `_job_coinalyze`의
  실행 시간 예산). 매시 실행: 종목 파일의 종목마다 커서 뒤의 **닫힌** 1분봉만 받는다(한 시간 = 60봉, limit 99 이하).
  분당 예약은 기존 `net.Fetcher`의 가중치 장부를 그대로 쓰고, 한 분에 쓰는 몫에 작업 자체의 상한을 둔다(다른 작업과
  겹치는 분에도 120 안에 들어가게: 값은 1단계의 실측과 예산표로 정한다). 종목 파일이 없으면 아무것도 하지 않고 로그만
  남긴다. 레코드 형식·부분 파일·헤더는 D0의 기존 형식 그대로다. 저장 열은 `bulk/klines.py`의 열과 같은 이름으로 둔다
  (D0는 그 모듈을 가져오지 않고 이름만 맞춘다).
- **소급 작업 `binance-klines-backfill`.** 종목마다 뒤로 가는 커서로 150일까지(limit 499). 한 번 실행에 쓰는 가중치와
  시간에 상한을 두고, 다 채우면 아무것도 하지 않는다. 새 구성원이 종목 파일에 들어오면 그 종목만 다시 채운다. 예상:
  약 8.7만 가중치(추정, 1단계에서 다시 계산).
- **타이머.** 새 타이머 둘(`qr-d0-binance-klines-1m.timer` 매시, `qr-d0-binance-klines-backfill.timer` 10분마다)을 기존
  `qr-d0@.service` 틀로 둔다. `JOB_PERIOD_S`에 매시 작업을 넣어 빠진 시간이 공백으로 기록되게 한다.
- **T0.** Binance 선물 종목 = 시작 때의 상위 `binance_top_n` ∪ 종목 파일(있을 때). 유닛에 `BINANCE_TOP_N=100`. 종목 목록을
  **하루 한 번 다시 계산**한다(지금은 시작 때 한 번뿐이라 구성원이 바뀌어도 따라가지 않는다; Upbit 쪽의 일별 갱신과
  같은 방식). `metrics_refetch`의 호출 수가 종목 수에 비례하므로(시간당 약 600회, 일별 약 1만 회 추정) 1단계에서 세고,
  문서의 한도에 가까우면 호가만 넓히고 metrics는 상위 50으로 둔다(그 판단을 기록한다).
- **자료의 지위.** 새 D0 소스는 catalog에 등록하지 않는다. ADR로 "모의매매 전용, 연구·validator는 읽지 않는다"를 적는다
  (`docs/d0.md:3`을 지킨다).

## 변경 범위
- /home/csh/dev/auto/code/docs/plans/2026-12-28-tradepath2a.md
- /home/csh/dev/auto/code/src/quant_research/d0/jobs.py
- /home/csh/dev/auto/code/src/quant_research/d0/budget.py
- /home/csh/dev/auto/code/src/quant_research/d0/cli.py
- /home/csh/dev/auto/code/src/quant_research/d0/store.py
- /home/csh/dev/auto/code/src/quant_research/capture/run.py
- /home/csh/dev/auto/code/src/quant_research/capture/binance.py
- /home/csh/dev/auto/code/src/quant_research/config.py
- /home/csh/dev/auto/code/src/quant_research/catalog/bootstrap.py
- /home/csh/dev/auto/code/tools/export_universe_symbols.py
- /home/csh/dev/auto/code/deploy/systemd/qr-d0-binance-klines-1m.timer
- /home/csh/dev/auto/code/deploy/systemd/qr-d0-binance-klines-backfill.timer
- /home/csh/dev/auto/code/deploy/systemd/qr-collector-supervisor.service
- /home/csh/dev/auto/code/tests/d0/*.py
- /home/csh/dev/auto/code/tests/capture/*.py
- /home/csh/dev/auto/code/tests/deploy/test_systemd_units.py
- /home/csh/dev/auto/code/tests/tools/test_export_universe_symbols.py
- /home/csh/dev/auto/code/docs/measurements/2026-12-28-tradepath2a-endpoints.md
- /home/csh/dev/auto/code/docs/measurements/2026-12-28-tradepath2a-deploy.md
- /home/csh/dev/auto/code/docs/d0.md
- /home/csh/dev/auto/code/docs/decisions.md
- /home/csh/dev/auto/code/docs/operations.md
- /home/csh/dev/auto/code/docs/failures.md
- /home/csh/dev/auto/code/docs/progress.md
- /home/csh/dev/auto/code/CLAUDE.md
- /home/csh/dev/auto/code/src/quant_research/paper/feed.py
- /home/csh/dev/auto/code/src/quant_research/catalog/universe_load.py
- /home/csh/dev/auto/code/src/quant_research/d0/net.py

## 데이터 변경 범위
- 읽기: `/home/csh/dev/qr-data/meta/catalog.db`를 읽기 전용으로, 유니버스 구성원 표만(내보내기 도구, csh로). validator.db,
  research.db, 비밀 파일은 열지 않는다.
- 쓰기(모두 csh로):
  - /home/csh/dev/qr-data/run/universe-symbols.json (새 파일, 내보내기 도구)
  - /home/csh/dev/qr-data/d0/** (D0 유닛 자신이 쓰는 새 소스의 부분 파일·커서·잠금; 기존 파일은 건드리지 않는다)
  - /home/csh/dev/qr-d0-env (복사 설치의 재빌드, `tools/build_runtime_env.sh d0 --apply`)
  - /home/csh/.config/systemd/user/ (유닛 파일 설치, `tools/install_systemd_units.sh --apply`)
- 실행 중인 것에 대한 조작(7단계에서만): D0 타이머 정지 → 재빌드 → 시작(새 타이머 둘 포함), T0 supervisor 재시작 한 번
  (수집 공백을 초 단위로 기록한다).
- 외부 요청: Binance 공개 REST(`/fapi/v1/klines`), D0의 가중치 장부 안에서만. 키가 필요 없다.

## 가정
- 모의매매의 가장 짧은 결정 주기는 1h이므로 1분봉은 매시간 받으면 충분하다. 정시 뒤 몇 분 안에 닿는지는 7단계에서 잰다.
- 닫히지 않은 봉은 저장하지 않는다(마지막 봉의 닫힘 시각이 서버 시각보다 앞일 때만).
- 종목 파일의 구성원은 catalog가 가진 가장 최근 달의 것이다. 그 달이 현재 달이 아니면 그 사실을 기록에 적는다.
- push는 이 승인에 포함된다. 7단계의 수집기 재시작과 D0 재빌드도 이 승인에 포함된다(되돌리는 법: 아래 리스크).
  리뷰 보고가 승인을 끊으므로 `task:tradepath2a` 줄이 몇 번 필요하다. 계획은 마지막 편집으로 닫는다.

## 단계
- [x] 1. 이 계획을 `docs/plans/2026-12-28-tradepath2a.md`로 저장한다(`in-progress`). 끝점 기록: `researcher`로 Binance 공식
  문서의 `/fapi/v1/klines` 가중치·limit·IP 한도와 `/futures/data` 한도를 확인하고, 분당 예산표(기존 작업과 겹치는 분 포함),
  소급의 총 가중치와 걸리는 시간, T0 `metrics_refetch`의 호출 수를 계산해
  `docs/measurements/2026-12-28-tradepath2a-endpoints.md`에 적는다. 예산이 상한 120 안에 들어가지 않으면 멈춘다.
- [x] 2. 종목 내보내기 도구. 테스트 먼저(임시 catalog): 가장 최근 달의 v2 구성원만, dry run은 쓰지 않음, 원자적 쓰기, 묵은
  달의 알림, catalog가 없거나 구성원이 0이면 exit 3. 구현 → `uv run pyright tools/export_universe_symbols.py`.
- [x] 3. D0 매시 작업. 테스트 먼저(가짜 전송·시계, 네트워크 없음): 닫힌 봉만 저장, 커서는 부분 파일을 쓴 뒤에만 움직임,
  겹쳐 받아도 중복 없음, 종목 파일 없음 = 아무것도 안 함, 분당 몫의 상한, 429 = 그 venue의 cooldown, 418 = D0 정지,
  예산 테스트(겹치는 모든 분이 120 이하). 구현 → 대상 테스트.
- [x] 4. D0 소급 작업과 타이머. 테스트 먼저: 뒤로 가는 커서, 150일에서 멈춤, 실행당 상한, 다 채우면 아무것도 안 함,
  새 종목만 다시 채움, 타이머 집합 테스트(`tests/deploy/test_systemd_units.py` `D0_SCHEDULE`). 구현 → 대상 테스트.
- [x] 5. T0. 테스트 먼저: 종목 = 상위 N ∪ 파일, 파일이 없으면 지금과 같음, 하루 한 번 다시 계산, 유닛의
  `BINANCE_TOP_N=100`. 1단계의 판단에 따라 metrics의 범위. 구현 → 게이트 → `code-reviewer`와 `security-auditor`(2~5단계)
  → 반영 → 게이트 → 커밋 → push → CI.
- [x] 6. 기록(배포 전): ADR(새 D0 소스의 지위 = 모의매매 전용·미등록, T0 종목 규칙, 가중치 예산), `docs/d0.md`(수집 표,
  예산표, 타이머), `docs/operations.md`(§35의 타이머 목록과 절차, 종목 파일의 갱신 절차), `CLAUDE.md` → 게이트 →
  `docs-drift` → 반영 → 게이트 → 커밋 → push → CI.
- [ ] 7. 배포와 실측(csh, 다른 측정·게이트와 겹치지 않게): 종목 파일 `--write` → D0 타이머 정지 → `build_runtime_env.sh d0
  --apply` → `install_systemd_units.sh --apply` → 타이머 시작(새 둘 포함) → T0 supervisor 재시작(공백 기록). 확인: 매시
  작업 두 번의 가중치 장부와 `X-MBX-USED-WEIGHT-1M`, 정시 뒤 자료가 닿는 시각, 소급의 진행 속도, T0의 종목 수·프로세스
  메모리·하루 저장량의 추정, 기존 D0 작업의 공백 없음. 결과를 `docs/measurements/2026-12-28-tradepath2a-deploy.md`에
  적는다(수치는 `result-verifier`로 다시 센다) → 게이트 → 커밋 → push → CI.
- [ ] 8. 계획 닫기(`status: done`, 마지막 편집; `docs/progress.md`와 Gotchas 먼저) → 게이트 → 커밋 → push → CI → 보고와
  `tradepath2b` 제시.

## 리뷰 반영 (2026-12-28 다시 제시: 1~4단계와 5·6단계의 구현·문서는 작업 트리에 있고 커밋 전이다)
세 리뷰가 끝났다(`code-reviewer` fix first, `security-auditor` 수정 후 통과, `docs-drift` 9건). 5단계의 "반영"에서 아래를
고친다(테스트 먼저). 단계와 순서는 그대로다.
- **분당 몫의 결함(높음, 재현됨).** 새 작업이 호출당 한 번만 자기 몫에서 빼는데 `Fetcher`는 5xx·전송 오류에서 시도마다
  다시 예약한다: klines만 503일 때 소급 혼자 장부를 120까지 채워 `1m`·`1d`·`binance-contract-ls`가 건너뛴다. 또 `1h`·
  `1d`·`contract-ls`가 `Persistent=true`로 다른 분에 따라잡기 실행을 하면 그 분에 소급 50이 겹쳐 120을 넘는다. 고침:
  새 작업은 **공유 장부의 그 분 합계**(`guard.minute_weight`)를 보고, 자기 몫 이하이면서 다른 작업의 자리(가장 큰 기존
  실행 97 + `1m` 11)를 남기는 여유가 있을 때만 쓴다. 실제 예약량(재시도 포함)을 자기 몫에 반영하고, 호출 실패가 잇달아
  나면 그 실행을 끝낸다. 테스트: 503 재시도, 따라잡기 실행이 같은 분에 있을 때.
- **`--loop`(중간).** 두 작업을 `due_jobs`에서 빼고 타이머 전용으로 둔다(한 프로세스가 차례로 도는 `--loop`에서는 소급
  540초 동안 `1m`이 빠진다). 늘렸던 기존 테스트 기대값은 원래대로 돌린다.
- **보안 low 5건.** 내보내기 도구의 sqlite URI(`as_uri()`)와 임시 파일(배타·링크 미추종); 커서 파일 이름의 길이 상한과
  충돌 없는 접두사; 종목 파일의 크기 상한과 `RecursionError`; T0와 D0에 같은 이름·개수 검사.
- **테스트 보강(낮음).** IP 사용량 60 % 초과 응답의 봉이 저장되고 커서가 그만큼만 움직이는지.
- **문서 9건**(`docs-drift`)과, 범위에 더한 두 파일의 낡은 주석 한 줄씩(`paper/feed.py` "Live 1m klines are not
  collected", `catalog/universe_load.py`의 `collector.universe` 설명). 두 파일의 동작은 바꾸지 않는다.
- 고친 뒤 게이트 → 고친 부분만 `code-reviewer` 재리뷰 → 커밋.

### 재리뷰 반영 (2026-12-28, 두 번째 제시: 위 항목은 작업 트리에 반영됐고 재리뷰가 "fix first"를 냈다)
- **연속 실패 종료가 너무 넓다(중간, 재현됨).** 위에서 넣은 "호출 실패 3회면 실행 종료"가 종목 고유의 4xx까지 센다:
  이웃한 세 종목이 400을 주면 뒤의 정상 종목이 매시간 조회되지 않고 공백도 남지 않는다. 고침: 재시도를 다 쓴 5xx·전송
  오류만 연속 실패로 세고, 그 밖의 실패(4xx, 읽을 수 없는 응답)는 그 종목만 건너뛴다. 구분은 `d0/net.py`의
  `CallFailedError`에 필드를 더하거나 kline 쪽에서 가른다(더 작은 쪽). 테스트 먼저: 400 세 개 뒤의 정상 종목이 저장된다.
- **죽은 실행의 잠금(낮음).** 잠금 판정에 `store.job_lock`과 같은 부팅 시각 조건을 넣는다(부팅 이전의 잠금은 낡은 것).
- **문서(낮음).** "어느 분에 돌든 다른 작업의 몫을 가져가지 않는다"는 과장이다: 소급이 이미 쓴 분에 `1h`의 따라잡기가
  시작되면 그 `1h` 한 번이 건너뛸 수 있다(부팅·복귀 직후에만, 공백으로 기록된다). 그 한계를 그대로 적는다.
- 범위에 `src/quant_research/d0/net.py`를 더한다. 고친 뒤 게이트 → 이 부분만 재리뷰 → 커밋.

## 멈춤 조건
- 1단계의 예산표가 상한 120 안에 들어가지 않는다(상한을 올리지 않는다: 설계를 바꿔 다시 제시한다).
- 배포 뒤 429 또는 418이 한 번이라도 난다, IP 사용량 헤더가 60 %를 넘는다, 기존 D0 작업에 공백이 생긴다, T0 수집기가
  다시 시작하지 않는다: 되돌리고(아래) 원인을 찾는다.
- T0 프로세스 메모리나 저장량이 실측에서 감당할 수 없다(디스크 여유와 함께 보고하고 묻는다).
- 같은 게이트 실패 2회. 범위 밖 파일의 수정이 필요하다.

## 리스크와 대응
- **돌고 있는 수집기를 건드린다.** T0 재시작은 한 번, 1~2분의 호가 공백이다(기록한다). D0 재빌드는 타이머를 멈춘 사이의
  작업 한두 번이 빠진다(공백으로 기록된다). 되돌리기: 새 타이머 둘을 `disable --now`, 유닛의 `BINANCE_TOP_N` 줄을 빼고
  재설치·재시작, D0 환경을 앞 커밋에서 다시 빌드. 새 소스의 파일은 지우지 않는다(D0는 지우지 않는다).
- **가중치.** D0의 장부가 보내기 전에 예약하므로 상한을 넘는 요청은 나가지 않는다. T0와 같은 IP를 쓴다: T0의 실제
  사용량은 헤더로만 보인다(7단계에서 기록).
- **종목 파일이 묵는다.** catalog의 유니버스가 갱신되지 않으면 구성원이 실제와 벌어진다. 이 계획은 그 사실을 드러내기만
  한다(벌크 유니버스 이식은 자기 계획이고, `tradepath2b`의 모의매매는 "구성원인데 자료 없음"을 거부 이유로 낸다).
- **REST 봉과 벌크 봉의 차이.** 같은 종목·분의 값이 벌크 파일과 같은지는 이 계획에서 재지 않는다(벌크가 멈춰 겹치는
  기간이 없다). `tradepath2b`에서 겹치는 달이 생기면 대조한다: 미확인으로 적는다.
- **연구 봉인.** 새 소스는 등록하지 않으므로 연구·validator 경로(`PointInTime`)에서 보이지 않는다. holdout 날의 값을 연구가
  읽을 길이 생기지 않는다.

## 영향 범위
- D0에 작업 둘과 타이머 둘, 종목 파일 하나, T0의 종목 선택 규칙과 일별 갱신, 유닛 환경 한 줄. 공개 API·스키마·catalog의
  등록은 바뀌지 않는다(`catalog/bootstrap.py`는 bookTicker 자료 설명의 "top-50" 문구만).

## 검증
- 테스트가 먼저 실패하고 구현 뒤 통과한다. 게이트 전체(커밋마다, 그대로·단독·전면 실행), 손댄 도구의 pyright.
- 배포 뒤 실측(7단계): 가중치 장부, 사용량 헤더, 도착 시각, 소급 속도, 메모리, 저장량, 공백. 수치는 독립 재계산.
- push로 시작된 `ci` run id.

## 뒤의 계획(이 승인에 들어 있지 않다)
- `tradepath2b`: 모의매매가 D0 1분봉으로 신호·변동성·순위·죽은 봉을 계산하고 호가로 체결한다. 1d / 4h 결정, 유니버스 v2
  구성원과 상위 M, 죽은 봉·묵은 봉 규칙, 수수료, 시간·ATR 손절의 거부 또는 구현, 신호 창의 지원 판정.
- `tradepath3`, `tradepath4`: 앞 계획에 적은 그대로.

## 진행 기록
