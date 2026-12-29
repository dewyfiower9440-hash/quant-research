---
status: in-progress
task: tradepath2b
---

# tradepath2b: 모의매매가 백테스트와 같은 자료로 결정한다 — D0 1분봉 읽기, 1h / 4h / 1d, 유니버스 v2와 상위 M, 죽은 봉·묵은 봉 (매매 경로 둘째 계획의 뒤 절반 중 앞부분)

## Context
- `tradepath2a`(닫음, 커밋 `89af4b3` / `ae76433` / `b044783`)로 D0가 유니버스 v2 구성원의 체결 1분봉을 매시간 받고 150일을
  소급한다(자료는 모의매매 전용·미등록, ADR-089). 모의매매는 아직 그것을 읽지 않는다.
- 조사(2026-12-28, Explore + 코드): 모의매매와 백테스트·validator 사이의 차이 15가지. 통과한 전략이 모의매매에서 다른
  자료로 다른 결정을 한다:
  1. 봉: 모의매매는 호가 중간값 1분봉(`paper/feed.py:88-104`, volume = 표본 수), 백테스트는 체결 1분봉의 집계
     (`backtest/panel.py:74-102`).
  2. 주기와 결정 시각: 모의매매는 1h 고정·`decision_delay` 0·한 시간 늦은 결정(`paper/run.py:381-383`), 백테스트는
     전략의 주기와 `decision_delay` 1분(`backtest/panel.py:54`).
  3. 종목: CLI의 8종목(`paper/run.py:544`), validator는 유니버스 v2 구성원과 셀의 상위 M
     (`validator/process.py:99-119`, `backtest/panel_store.py:132-186`).
  4. 유동성 순위: 한 달 묵은 벌크 월 값(`paper/feed.py:238-264`), 백테스트는 30일 거래대금의 일별 순위
     (`backtest/panel.py:305-389`).
  5. 죽은 봉·묵은 봉 규칙(ADR-087)이 없다(`prepare(..., dead_bars=)`를 켜지 않고 `mark_stale`도 없다).
  6. 준비 구간: 45일(`paper/run.py:99`), 탐색 공간의 창 상한은 90일(`strategy/space.py:204-219`). 신호 창은 지원
     판정에서 보지 않는다(`paper/support.py:47-58`은 변동성 창만).
  7. 지원 판정이 시간 손절·ATR 손절을 보지 않는다: 손절이 있는 전략이 손절 없이 거래된다(`paper/support.py:31-59`).
     v5 공간에는 시간 손절 축이 있다(`strategy/space.py:238`).
  8. 그 밖(이 계획 밖, `tradepath2c`): 재조정 주기, 거래 밴드, 손절의 구현, 자기자본 기준 비중, 수수료·비용.
- 사용자 결정(2026-12-28): 둘째 계획의 뒤 절반을 **2b(자료 일치와 명시적 거부)** 와 **2c(실행 규칙 구현)** 로 나눈다.
- 제약: `Market.tradable`의 가장 새 행은 항상 False다(실행 구간이 미래라 `complete`가 False, `backtest/market.py:227-234`):
  모의매매는 가장 새 결정 행에 자기 규칙(묵지 않음·죽지 않음)이 필요하다. 소급한 행의 `recv_ns`는 사건보다 한참 뒤라
  `available_ns`로 쓸 수 없다. D0 일별 파일은 gzip 멤버를 이어 붙인 것이고(헤더 줄 여러 개), 압축 중에 부분 파일이
  사라질 수 있으며, 커서가 파일 뒤에 저장되므로 같은 봉이 두 번 있을 수 있다(`d0/store.py:183-260`).

## 목표
통과한 전략(주기 1h / 4h / 1d, 손절 없음·재조정 1봉·밴드 0)에 대해 모의매매의 **가장 새 결정 행의 목표 비중**이, 같은
1분봉으로 만든 백테스트 패널에서 `prepare`가 내는 그 행의 목표 비중과 같다(테스트로 고정). 그 밖의 전략은 이유와 함께
거부된다(조용히 다르게 거래되지 않는다).
비목표: 재조정 주기·밴드·시간 손절·ATR 손절의 구현, 자기자본 기준 비중, 수수료·비용 모형(모두 `tradepath2c`); 펀딩 현금
흐름·추가 열·조합(`tradepath3`); 모의매매 유닛의 설치·시작, 정책 키, 실제 ledger.db / validator.db / research.db 열기;
벌크 유니버스 수집의 이식(자기 계획); 연구·validator가 D0 자료를 읽는 것; 체결(호가 표본) 쪽의 변경.

## 선택한 접근
- **D0 1분봉 읽기 `paper/klines.py`(새 모듈).** `<data root>/d0/binance.klines_1m{,_backfill}`의 일별 파일과 `_parts`를
  읽는다(`d0.store.read_records` 재사용: paper → d0 가져오기는 금지돼 있지 않다). (종목, open_time)으로 중복 제거,
  문자열 값을 수로, 닫힌 봉만, `recv_ns <= now`인 레코드만. `available_ns = open + 2분`(벌크 klines의 지연 규칙과 같다:
  `data/access.py:96-99`). 읽는 중 사라진 부분 파일은 일별 파일에서 다시 읽는다. 바뀌지 않는 일별 파일은
  (경로, 크기)로 캐시한다. 열: open / high / low / close / volume / quote_volume / taker_buy_quote_volume.
  경계 검사: 열 목록이 `KLINE_COLUMNS`와 다르거나 행 길이가 맞지 않는 레코드는 버리고 센다(요약에 싣는다).
- **피드.** `MarketFeed`에 `klines(symbols, window)`를 더하고 `LakeFeed`가 위 모듈로 구현한다. 호가 쪽
  (`quotes`, `covers`, 체결)은 그대로다. 월 값 `liquidity()` 경로는 쓰지 않게 된다(지우는 범위는 구현에서 최소로).
- **패널.** 전략의 주기로 `PanelConfig(TIMEFRAME_NS[tf])`(기본 `decision_delay` 1분) → `backtest.panel.bars` /
  `decision_grid` / `assemble(..., members=, mark_stale=True)`를 그대로 재사용한다. 가장 새 결정 = 그 주기의 결정 시각 중
  `now` 이하이고 그 봉의 마지막 1분봉이 닿은 것(종목별로 판단: 닿지 않은 종목은 그 tick에서 주문 없음, 지금의
  "fresh" 규칙과 같은 뜻). 자료는 정시 뒤 약 125초에 닿으므로(배포 실측) 1h 결정은 hh:02~03에 난다.
- **준비 구간.** `lookback_days`를 주기별 값으로(창 상한 90일 + 변동성 준비, 소급 150일 안). 지원 판정에
  `s0.warmup_bars`(신호 창)와 변동성 준비의 합을 넣는다. EMA 계열은 시작점에 따라 값이 달라지므로, 패널 길이가 validator의
  준비 구간과 다를 때의 차이를 테스트에서 재고 기록한다(허용 폭을 새로 정하지 않는다: 차이가 있으면 그대로 적는다).
- **유니버스와 상위 M.** 구성원은 catalog의 v2 구성원 구간(`backtest.panel.membership_spans`, 읽기 전용; `LakeFeed.covers`가
  이미 catalog를 읽는다)으로 `assemble`에 넘긴다. 통과한 요청의 종류·fold에서 M을 읽는다
  (`validator.process.holdout_top_m`와 같은 규칙; 모의매매가 validator 모듈을 가져오지 않게 같은 식을 두고 테스트로
  원본에 묶는다). 상위 M은 `backtest/panel_store.py`의 `top_m_by_month` / `rank_volumes`를 재사용한다. 일별 순위는
  `select_top_liquidity`(지금도 `liquidity`가 없을 때 쓰는 경로)만 쓴다. CLI `--symbols`는 시험용으로 남기고 기본은
  구성원이다. **구성원인데 D0 자료가 없는 종목**은 tick 요약의 `no_data`에 이름을 싣고, 그 종목이 선택 대상에 들면 그
  전략의 결정을 건너뛴다(없는 채로 순위를 매기지 않는다).
- **죽은 봉·묵은 봉.** `Panel.universe`를 v2로 두어 `prepare(..., dead_bars=True)`가 켜지게 한다. 가장 새 행의 규칙:
  묵은 봉(`bar_stale`)이면 주문 없음(포지션 유지), 죽은 봉(거래대금 0)이면 목표 0(보유 중이면 청산 주문). 백테스트의
  강제 청산 비용은 `tradepath2c`(비용)에서 맞춘다: 여기서는 호가로 체결한다.
- **지원 판정.** 주기 1h / 4h / 1d 허용. 열에 volume / quote_volume / taker_buy_quote_volume 추가(체결 값이 됐다).
  `exit.time_stop_bars`와 `exit.stop_loss_atr`가 있으면 **거부**(지금은 보지 않는 결함: 테스트 먼저). 재조정 1봉·밴드 0
  조건은 그대로(구현은 2c). 조합 거부 그대로.
- **D0 실행 요약에 IP 사용량.** `d0.run_done`에 그 실행이 본 마지막 `X-MBX-USED-WEIGHT-1M` 값을 싣는다(2a에서 미확인으로
  남은 것; `net.Fetcher`가 이미 읽는 값). 배포 = `qr-d0-env` 재빌드 한 번.
- **REST 봉과 벌크 봉의 대조는 하지 않는다.** 겹치는 달(2026-08 이후)은 H_fwd holdout이라 그 값을 읽지 않는다. 미확인으로
  남긴다(같은 Binance 봉이라는 것이 근거의 전부다).

## 변경 범위
- /home/csh/dev/auto/code/docs/plans/2026-12-28-tradepath2b.md
- /home/csh/dev/auto/code/src/quant_research/paper/klines.py
- /home/csh/dev/auto/code/src/quant_research/paper/feed.py
- /home/csh/dev/auto/code/src/quant_research/paper/run.py
- /home/csh/dev/auto/code/src/quant_research/paper/support.py
- /home/csh/dev/auto/code/src/quant_research/d0/jobs.py
- /home/csh/dev/auto/code/src/quant_research/d0/cli.py
- /home/csh/dev/auto/code/src/quant_research/d0/net.py
- /home/csh/dev/auto/code/tools/paper_smoke.py
- /home/csh/dev/auto/code/tests/paper/*.py
- /home/csh/dev/auto/code/tests/d0/*.py
- /home/csh/dev/auto/code/docs/decisions.md
- /home/csh/dev/auto/code/docs/operations.md
- /home/csh/dev/auto/code/docs/d0.md
- /home/csh/dev/auto/code/docs/failures.md
- /home/csh/dev/auto/code/docs/progress.md
- /home/csh/dev/auto/code/docs/measurements/2026-12-28-tradepath2b-d0-check.md
- /home/csh/dev/auto/code/CLAUDE.md

## 데이터 변경 범위
- 읽기(8단계에서만, csh로): `/home/csh/dev/qr-data/d0/binance.klines_1m` / `binance.klines_1m_backfill`의 파일을 새 읽기
  모듈로 한 번 읽어 **개수만** 센다(종목 수, 봉 수, 중복 수, 버린 레코드 수, 종목별 범위; 가격 값은 출력하지 않는다).
  D0 로그의 `d0.run_done` 줄. validator.db, research.db, ledger.db, 정책 파일, 비밀, holdout 자료(lake의 2023-01~2024-11,
  2026-07 이후)는 열지 않는다.
- 쓰기(csh로): /home/csh/dev/qr-d0-env (복사 설치의 재빌드, `tools/build_runtime_env.sh d0 --apply`; D0 타이머를 멈췄다
  다시 켠다)
- 모의매매 유닛은 설치·시작하지 않는다. 외부 요청 없음(D0 유닛 자신의 요청 말고).

## 가정
- 통과 전략이 아직 없으므로 모의매매는 돌고 있지 않다: 이 변경은 돌고 있는 것을 바꾸지 않는다(D0 재빌드만 예외).
- Binance의 1분봉은 거래가 없는 분에도 봉을 준다(거래대금 0): 봉이 없으면 "닿지 않음"으로 본다. 1단계에서 문서로 확인하고,
  확인되지 않으면 미확인으로 적고 테스트에서 두 경우를 다 다룬다.
- catalog의 유니버스는 2026-11까지다(묵음). 모의매매는 그 구성원으로 판단하고 요약에 `universe_as_of`를 싣는다. 벌크
  유니버스 이식은 모의매매 유닛을 시작하기 전의 자기 계획이다(이 계획의 조건이 아니다).
- push는 이 승인에 포함된다. 8단계의 D0 재빌드도 포함된다. 리뷰 보고가 승인을 끊으므로 `task:tradepath2b` 줄이 몇 번
  필요하다. 계획은 마지막 편집으로 닫는다.

## 단계
- [x] 1. 이 계획을 `docs/plans/2026-12-28-tradepath2b.md`로 저장한다(`in-progress`). 조사 보고의 핵심 주장을 코드에서 다시
  확인한다(`Market.tradable[-1]`, `assemble`의 `members` / `mark_stale`, `top_m_by_month`의 입력, `read_records`의 헤더
  처리, `approved_strategies`가 읽는 열). 어긋나면 멈추고 계획을 다시 제시한다.
- [x] 2. D0 1분봉 읽기 `paper/klines.py`. 테스트 먼저(임시 폴더의 가짜 일별·부분 파일): 헤더 여러 개, 중복 제거, 문자열 값,
  닫힌 봉만, `recv_ns > now` 제외, `available_ns = open + 2분`, 소급 소스와 순방향 소스의 합침, 사라진 부분 파일, 잘못된
  레코드는 버리고 셈, 캐시. 구현 → 대상 테스트.
- [x] 3. 피드와 패널: `MarketFeed.klines`, 주기별 패널(`mark_stale`, 구성원). 테스트 먼저: 같은 1분봉으로 만든
  `backtest.panel.bars` + `assemble` 결과와 열·값이 같음(1h / 4h / 1d), 결정 시각 = 봉 끝 + 1분, 봉이 닿지 않은 종목.
- [x] 4. 결정: 가장 새 행의 목표 비중, 죽은 봉·묵은 봉 규칙, 유니버스 v2·상위 M·일별 순위, `no_data`. 테스트 먼저:
  **동등성**(모의매매의 목표 비중 == 같은 패널에서 `prepare(..., dead_bars=True)`의 마지막 결정 행, 사이징 네 가지와
  1h / 4h / 1d), 죽은 봉에서 목표 0과 청산 주문, 묵은 봉에서 주문 없음, 상위 30 셀의 구성원, M 규칙이
  `holdout_top_m`와 같음, 자료 없는 구성원. 기존 테스트 가운데 호가 봉을 전제한 것은 뜻을 지키며 고친다(약하게 하지
  않는다; 고친 목록을 기록한다).
- [x] 5. 지원 판정: 손절 거부, 주기, 열, 신호 창 + 변동성 준비. 테스트 먼저(손절이 있는 전략이 지금 통과하는 것을 실패로
  본다). 구현 → 게이트.
- [x] 6. D0 요약의 IP 사용량 값. 테스트 먼저 → 구현 → 게이트 → `code-reviewer`와 `security-auditor`(2~6단계) → 반영 →
  게이트 → 커밋 → push → CI.
- [x] 7. 기록: ADR-090(모의매매의 자료 규약: 체결 1분봉, 결정 시각, 유니버스와 상위 M, 죽은 봉·묵은 봉, 거부 목록, 남은
  차이 = 2c), F-035(손절이 조용히 무시되던 결함), `docs/operations.md`, `docs/d0.md`, `CLAUDE.md` → 게이트 → `docs-drift`
  → 반영 → 게이트 → 커밋 → push → CI.
- [x] 8. D0 재빌드(타이머 정지 → `build_runtime_env.sh d0 --apply` → 시작)와 확인(csh): 다음 매시 실행의 요약에 IP 사용량
  값이 실리는지, 소급의 완료 여부와 총 저장량, 새 읽기 모듈로 실제 D0 파일의 개수 확인(위 데이터 범위). 결과를
  `docs/measurements/2026-12-28-tradepath2b-d0-check.md`에 적는다(수치는 `result-verifier`로 다시 센다) → 게이트 → 커밋
  → push → CI.
- [ ] 9. 계획 닫기(`status: done`, 마지막 편집; `docs/progress.md` 먼저) → 게이트 → 커밋 → push → CI → 보고와
  `tradepath2c` 제시.

## 멈춤 조건
- 1단계에서 조사 보고가 코드와 어긋난다. 동등성 테스트가 설계로는 맞출 수 없는 차이를 드러낸다(예: `prepare`를 가장 새
  행에 쓸 수 없다): 차이를 적고 계획을 다시 제시한다(허용 폭을 넣어 통과시키지 않는다).
- 8단계에서 IP 사용량이 60 %를 넘거나 429 / 418이 난다, 기존 D0 작업에 공백이 생긴다: 앞 커밋으로 D0 환경을 되돌리고
  원인을 찾는다.
- 같은 게이트 실패 2회. 범위 밖 파일(특히 `backtest/panel.py`, `data/access.py`, `data/lake.py`, `backtest/panel_store.py`:
  조각 키 파일)의 수정이 필요하다.

## 리스크와 대응
- **모의매매 핵심 경로를 크게 바꾼다.** 통과 전략이 없어 돌고 있지 않다. 동등성 테스트가 기준이고, 기존 테스트는 뜻을
  지킨다. 되돌리기 = 커밋 되돌림.
- **조각 키 파일을 건드리지 않는다.** `bars` / `assemble` / `top_m_by_month`는 가져다 쓰기만 한다. 필요한 것이 그 파일
  안의 비공개 함수뿐이면 멈춘다.
- **validator와의 남은 차이를 숨기지 않는다.** 준비 구간 길이(EMA), 강제 청산 비용, 재조정·밴드·손절, 자기자본 기준,
  수수료는 ADR-090에 "남은 차이"로 적고 2c로 넘긴다.
- **묵은 유니버스.** 구성원이 실제와 벌어져 있다(2026-11). 요약에 드러내고, 유닛 시작 전의 조건으로 운영 문서에 적는다.
- **메모리.** 150일 × 종목 100여 개 × 1분봉을 tick마다 읽는다. 일별 파일 단위로 주기별 봉으로 줄여 캐시하고, 테스트
  크기에서 처리 시간을 재어 기록한다(실제 크기의 측정은 8단계의 개수 확인과 함께).
- **D0 재빌드.** 타이머를 멈춘 사이의 작업 한두 번이 빠질 수 있다(2a에서는 빠지지 않았다). 공백을 기록한다.

## 영향 범위
- 모의매매의 봉·결정 시각·종목·순위·죽은 봉 규칙과 지원 판정, D0 실행 요약의 필드 하나. 공개 API·스키마·catalog 등록·
  연구와 validator의 경로는 바뀌지 않는다. 연구 결과·실험 키·N에 영향 없음.

## 검증
- 테스트가 먼저 실패하고 구현 뒤 통과한다. 동등성 테스트(목표 비중이 `prepare`와 같음)가 이 계획의 합격선이다.
- 게이트 전체(커밋마다, 그대로·단독·전면 실행), 손댄 도구의 `uv run pyright tools/paper_smoke.py`.
- 8단계의 실측과 독립 재계산. push로 시작된 `ci` run id.

## 뒤의 계획(이 승인에 들어 있지 않다)
- `tradepath2c`: 재조정 주기(절대 시각), 거래 밴드, 시간 손절·ATR 손절, 자기자본 기준 비중, 수수료·보정 비용, 죽은 봉의
  강제 청산 비용.
- `tradepath3`, `tradepath4`, 벌크 유니버스 이식: 앞 계획에 적은 그대로.

## 진행 기록
