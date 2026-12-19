---
status: in-progress
task: powerplan
---

# powerplan P4b-2: 코드 묶음 B2 — 시장 수준 열 장치, ⑤ 스테이블코인 계열, 하네스 시장 수준 신호와 ⑤ 측정 도구

## Context
P4b-1(등록 전 점검 도구, 정보원 상수, direction_change)이 끝났다(main `ff5bfd8`, CI run 50429399088). ADR-084 결정 3은 v6의 4번째 정보원 ⑤(스테이블코인 자본 유입)를 세기 전에 다음 세 가지를 먼저 만들라고 정했다.
1. 시장 수준 열 장치
2. ⑤ 계열
3. 하네스의 시장 수준 신호 측정(씨앗 79/80)

⑤가 측정 하한을 넘지 못하면 찾는 눈 (ii)를 채우지 못해 v6가 실패 경로로 간다. 그래서 이 묶음이 v6 후보 탐색의 선행 조건이다. 이 계획은 구현만 한다. 등록, 측정, 실데이터 실행은 하지 않는다.

사용자 결정:
- 2026-12-19 [1/3] B2는 P4b-2로 한다.
- 2026-12-19: 결함 유형 코드는 **따로 P4b-3**으로 한다.
- 2026-12-18: "테스트(측정)는 마지막, 구현 먼저".
- "조건 완화 없음".

이 승인에 포함되는 것: 작업 트리 커밋, main ff 병합, push, CI 확인.

| 순번 | 내용 | 상태 |
|---|---|---|
| P4b-1 | 등록 전 점검, 정보원 상수, direction_change | 끝 |
| **P4b-2** | 시장 수준 열 장치, ⑤ 계열, 하네스 시장 신호, ⑤ 측정 도구 | **여기** |
| P4b-3 | 결함 유형 코드(펀딩 현금흐름 누락·비용 과소, ADR-084 의심 ≥ 8) | 다음 |
| dashblock2 | dashboard 저장소 | v6 등록 전 |
| 측정 | E1 → E3 → E2 → E7 → ⑤(79/80) → v6 등록 | 마지막 |

## 조사 결과 (main `ff5bfd8`)

**DefiLlama 데이터**
- 데이터셋은 `defillama.stablecoins_1d`다.
- 파서는 `bulk/external.py:659-673`이고 열은 `event_ns`(그날 00:00 UTC), `pegged_usd`, `total_usd`다.
- 합계는 lake 심볼 `ALL`이다(`tools/fetch_external.py:204-217`).
- lag D+2는 이미 등록돼 있다: `catalog/bootstrap.py:274` `EXPANSION_1_LAG_NS`. 실행 시 `Catalog.lag_ns`가 읽고 `PointInTime.rows_visible`(`data/access.py:112`)가 적용한다. 새 lag 상수는 필요 없다.

**패널 조인**
- `backtest/panel.py` `load_panel`(:297-377)은 심볼마다 데이터셋을 읽는다.
- 모든 조인은 `_asof`(:94-103, `by="symbol"`)를 거친다.
- 시장 전체 시계열을 붙이는 경로는 없다.
- `PanelStore.key`(`panel_store.py:211-265`)는 `bulk_source(symbol, ds)`로 파일을 찾는다. 그래서 시장 데이터셋은 지금 키에 들어가지 못한다.

**계열 정의와 입력 연결**
- `strategy/templates.py`: `REQUIRED_DATA`(:93-111), `build`(:178-302), `_ranked`(:408-417).
- `search/pipeline.py`: `DATA_COLUMNS`(:154-164), `missing_inputs`(:185-201).
- `strategy/ops.py:40-56` `_data`.
- 선례: `strategy/compile.py:141-150` `ref_quantile`(한 기준 시계열을 `decision_ns`로 모든 심볼에 방송)과 `space.py:463-479` `taker_share@1d/v5`(`ALL_FAMILIES` 밖, `SPACES_V5`에만 등록).
- 베타 연산과 동일가중 시장 수익률 연산은 없다. `search/residual.py:46-55`의 베타는 지표용이다.

**하네스**
- `validator/null_pipeline.py`: `PlantShape`(:76), `INPUT_SHAPES`, `PLANT_WARMUP`, `_raw_tilt`(:306-330, 순위 기울기, 행 합 0, k보다 앞 행만 읽음), `null_inputs`(:1130-1183, rng `[seed, 1]`), `PlantInputs`(:120), `synthetic_panel`(:1240-1329).
- 시장 입력은 없다.
- 측정 도구의 틀은 E7을 따른다: `validator/e7_realistic.py` `SPEC = None` → exit 3, `REGISTRATION_SHA256`, `funnel_power.oracle_stage`, `paired_harness.run_arm`.

**씨앗**
- `REGISTERED_SEEDS = range(56, 91)`(`funnel_power.py:1979`)이다.
- 79/80은 ⑤용으로 예약돼 있다(:1968-1970).

## 설계

### 1. 시장 수준 열 장치 (`backtest/panel.py`, `backtest/panel_store.py`, `search/pipeline.py`)
- 모듈 상수 `MARKET_DATASETS = {"defillama.stablecoins_1d": MarketSource(lake_symbol="ALL", columns={"pegged_usd": "stable_usd"})}`를 둔다.
- `load_panel`은 시장 데이터셋을 심볼 루프 밖에서 한 번 읽는다. 읽는 경로는 `load_bulk` → `check_span` → `rows_visible`로, 다른 데이터셋과 같은 PIT 경로다.
- `assemble`에 `_asof_market`(`by` 없는 backward `join_asof`, `decision_ns` 대 `available_ns`)을 추가한다. 결과 열은 모든 구성원 행에 같은 값이 붙는다.
- `bulk_source`와 `PanelStore.key`는 시장 데이터셋을 `ALL` 파일로 찾는다. 그래서 shard 키에 그 파일 목록과 lag가 들어간다.
- 시장 데이터셋이 없는 기존 패널은 키와 열이 바이트 단위로 같아야 한다(테스트로 고정).
- `DATA_COLUMNS["stablecoin_supply"] = ("stable_usd", "defillama.stablecoins_1d")`를 추가한다. 커버리지는 `missing_inputs`의 기존 정의 그대로다(구성원 행 중 값이 있는 비율).
- 미래 정보 금지 테스트: 경계 바로 앞과 뒤를 둘 다 시험한다. **개정 1:** 등록된 카탈로그는 `interval_start` + 1일 간격 + lag 2일을 쓴다. 그래서 D일 값은 **D+3 00:00**부터 보인다. 이는 계획 문구(D+2)보다 보수적이다. 등록된 lag는 바꾸지 않고, 테스트는 카탈로그가 실제로 주는 경계를 고정한다. 구현 메모에 공개한다.
- 하루보다 오래된 값은 null이다(`max_age_ns = 1일`). 마지막 값을 끌어오지 않는다.

### 2. ⑤ 계열 `stable_beta` (`strategy/ops.py`, `strategy/compile.py`, `strategy/templates.py`, `strategy/space.py`)
- 새 연산 세 개:
  - `xs_mean(x)`: 같은 `decision_ns`의 단면 평균(동일가중 시장 수익률).
  - `beta(x, m, w)`: 롤링 cov/var, 그 봉까지만 사용.
  - `ts_diff`/`zscore`: 이미 있으면 재사용한다.
- 신호:
  - g = sign(zscore(Δ_k stable_usd, L_z)).
  - g > 0이면 `rank(beta)` 상위 롱·하위 숏, g < 0이면 반대.
  - g = 0이거나 null이면 포지션이 없다.
  - 방향은 결과 전에 고정한다: "순발행 증가 → 위험선호"(ADR-084 결정 3).
- 격자는 결과 전 사전값이고, v5 1d의 워밍업 한도(`s0.py:194`: 필요 봉 < 90, 중첩 창은 더해짐) 안에 둔다. **개정 1(2026-12-19, 사용자 결정 "z 60, 베타 30/60 (권장)", 실데이터를 보기 전):** 처음 계획의 z 90·베타 60/90은 모든 점이 S0에서 거부돼 바꿨다. k 30 + z 60 = 90은 경계에 걸려 거부되므로 z는 55로 맞춘다:
  - Δ 창 k ∈ {7, 30}일
  - z 창 L_z = 55일
  - 베타 창 ∈ {30, 60}일
  - 분위는 형제 계열(`low_vol` 1d)의 v5 값 그대로
  - 격자의 모든 점이 S0를 통과함을 테스트로 고정한다.
- `strategy/spec.py`의 `StrategySpec.family` Literal에 `"stable_beta"`를 추가한다(`taker_share`와 같은 한 줄). 개정 1에서 범위에 넣었다.
- `REQUIRED_DATA["stable_beta"] = ("stablecoin_supply",)`.
- 등록은 `taker_share` 선례대로 한다: `stable_beta@1d/v5`, `ALL_FAMILIES` 밖, 롱숏, 1d만. 캠페인은 이 계열을 뽑지 않는다. v6 공간에 넣는 일은 v6 등록 문서가 한다.
- 기존 spec 해시, `SPACES_V5`의 기존 키, `ALL_FAMILIES`는 바뀌지 않아야 한다(테스트로 고정).
- 정보원 분류: `brain/sources.py`의 `C3_SOURCES`는 그대로 둔다. ⑤ 이름 `stablecoin_flow` → `stable_beta`의 대응은 V6 등록 때 채운다(`V6_SOURCES = None` 유지).

### 3. 하네스 시장 수준 신호 (`validator/null_pipeline.py`)
- 시장 입력 열 `stable_usd`를 만든다.
  - 생성원: 별도 rng `[seed, 2]`. 기존 `[seed, 1]` 흐름은 건드리지 않는다.
  - 국면 길이는 20~60일 균등이고, 국면마다 순발행 부호가 정해진다(ADR-084 결정 3의 "국면 길이 20~60일 고정").
  - 수준 시계열은 그 부호의 추세에 잡음을 더한 누적 공급이다.
- 새 `PlantShape` `"stable_beta"`:
  - 기울기 = sign(z(Δ stable)) × rank(beta to the equal-weight market).
  - k보다 앞 행만 읽고, 순위 기반이라 행 합은 0이다.
  - `INPUT_SHAPES`와 `PLANT_WARMUP`에 추가한다.
- `SyntheticSpec.market_inputs: bool = False`를 추가한다.
  - 꺼져 있으면 기존 시장이 바이트 단위로 같다(태그 포함, 테스트로 고정).
  - 켜면 태그에 표시한다.
- 오라클: 기존 `plant_oracle_pnl` 경로로 심은 계열의 오라클을 계산한다.

### 4. ⑤ 측정 도구 (`validator/source5_recovery.py` + `tools/measure_source5.py`)
- 설계는 ADR-084 결정 3을 코드 상수로 옮긴다.
  - 신호: z4 129배치 + z6 64배치(씨앗 79).
  - 귀무: neutral 888(씨앗 79), bootstrap 888(씨앗 80).
- 판정 함수:
  - (a) z4 회수 / 같은 문턱 오라클 ≥ 0.12(점추정)
  - (b) z4 절대 회수의 Wilson 95 % 하한 > 0.01
  - (c) z4 오라클 통과율 ≥ 0.30
  - 귀무 관문: 각 귀무에서 거짓 후보 ≤ 3/888, 최종 통과 ≤ 1
  - 셋과 관문을 모두 충족해야 "시험 가능한 정보원"이다.
- 깔때기 팔(채택 규칙)은 E1·E2 결과 뒤에 정해진다. 그래서 E7처럼 `SPEC: Source5Spec | None = None`으로 둔다.
  - `SPEC`이 None이면 모든 호출이 exit 3이다.
  - 비시험 호출은 `REGISTRATION_SHA256`과 `SETUP_SHA256`이 설정될 때까지 exit 3이다.
  - `--trial`은 씨앗 9로 20행이다.
- 상태 파일은 `run/source5-recovery`다.
- 완료는 등록 설계의 키 집합으로 판정한다(`funnel_power.report_problems` 방식).
- stdout에는 키와 초만 낸다(정보 차단).
- 하네스의 `paired_harness.run_arm`은 재사용하고, 계열 `stable_beta@1d/v5`를 허용한다(`arm_family_problem`).

### 5. 문서
- `docs/decisions.md`: "ADR-084 구현 메모: 시장 수준 열 장치와 ⑤ 계열". 다음을 적는다.
  - 격자 사전값과 그 근거
  - 국면 생성 방식
  - 해석이 들어간 곳
- `docs/operations.md` §33: ⑤ 측정 순서(시험 실행 → 등록 → 79/80).
- `CLAUDE.md` 지도와 `docs/progress.md`.

## 변경 범위
- C:/dev/auto/code-p4b2/src/quant_research/backtest/panel.py
- C:/dev/auto/code-p4b2/src/quant_research/backtest/panel_store.py
- C:/dev/auto/code-p4b2/src/quant_research/search/pipeline.py
- C:/dev/auto/code-p4b2/src/quant_research/strategy/spec.py
- C:/dev/auto/code-p4b2/src/quant_research/strategy/ops.py
- C:/dev/auto/code-p4b2/src/quant_research/strategy/compile.py
- C:/dev/auto/code-p4b2/src/quant_research/strategy/templates.py
- C:/dev/auto/code-p4b2/src/quant_research/strategy/space.py
- C:/dev/auto/code-p4b2/src/quant_research/validator/null_pipeline.py
- C:/dev/auto/code-p4b2/src/quant_research/validator/paired_harness.py
- C:/dev/auto/code-p4b2/src/quant_research/validator/source5_recovery.py
- C:/dev/auto/code-p4b2/tools/measure_source5.py
- C:/dev/auto/code-p4b2/tests/backtest/*.py
- C:/dev/auto/code-p4b2/tests/search/*.py
- C:/dev/auto/code-p4b2/tests/strategy/*.py
- C:/dev/auto/code-p4b2/tests/validator/*.py
- C:/dev/auto/code-p4b2/tests/tools/*.py
- C:/dev/auto/code-p4b2/docs/decisions.md
- C:/dev/auto/code-p4b2/docs/operations.md
- C:/dev/auto/code-p4b2/docs/progress.md
- C:/dev/auto/code-p4b2/CLAUDE.md
- C:/dev/auto/code-p4b2/docs/plans/2026-12-19-powerplan-p4b2.md
- C:/dev/auto/code/docs/plans/2026-12-19-powerplan-p4b2.md
- C:/dev/auto/code/src/quant_research/backtest/panel.py
- C:/dev/auto/code/src/quant_research/backtest/panel_store.py
- C:/dev/auto/code/src/quant_research/search/pipeline.py
- C:/dev/auto/code/src/quant_research/strategy/spec.py
- C:/dev/auto/code/src/quant_research/strategy/ops.py
- C:/dev/auto/code/src/quant_research/strategy/compile.py
- C:/dev/auto/code/src/quant_research/strategy/templates.py
- C:/dev/auto/code/src/quant_research/strategy/space.py
- C:/dev/auto/code/src/quant_research/validator/null_pipeline.py
- C:/dev/auto/code/src/quant_research/validator/paired_harness.py
- C:/dev/auto/code/src/quant_research/validator/source5_recovery.py
- C:/dev/auto/code/tools/measure_source5.py
- C:/dev/auto/code/tests/backtest/*.py
- C:/dev/auto/code/tests/search/*.py
- C:/dev/auto/code/tests/strategy/*.py
- C:/dev/auto/code/tests/validator/*.py
- C:/dev/auto/code/tests/tools/*.py
- C:/dev/auto/code/docs/decisions.md
- C:/dev/auto/code/docs/operations.md
- C:/dev/auto/code/docs/progress.md
- C:/dev/auto/code/CLAUDE.md

main 경로는 ff 병합으로 들어오는 자리다. 다음은 범위 밖이다:
- `validator/process.py`·`verdict.py`·`store.py`
- `search/campaign_runner.py`의 identity
- `funnel_power.py`의 씨앗 목록
- `brain/sources.py`
- `C:/dev/auto/code-c3`, `code-e1`, `code-f1bconfirm`, `C:/dev/auto/working`, `C:/dev/auto/dashboard`

## 데이터 변경 범위
- 없음. `C:/dev/qr-data`는 읽지도 쓰지도 않는다(도구를 실데이터에 돌리지 않고, 시험 실행도 하지 않는다). 테스트는 임시 폴더만 쓴다(`DATA_ROOT`를 빈 임시 폴더로 먼저 둔다).

## 분배
- 구현 에이전트 한 명이 작업 트리 `code-p4b2`에서 1 → 2 → 3 → 4 순서로 진행한다.
  - 테스트를 먼저 쓰고, 구현 전에 실패하는 것을 확인해 보고한다.
  - 소스 수정은 Edit/Write만 쓴다(heredoc·치환 스크립트·`git stash`/`checkout`/`add`/`commit` 금지).
- 덩어리마다 `code-reviewer`로 리뷰한다.
- 메인 세션이 직접 읽는 곳:
  - lag·미래 정보 경계
  - 기존 키·해시·시장 바이트 불변 테스트
  - ⑤ 판정 함수의 문턱
- 게이트는 혼자, 포그라운드로, 그대로 돌린다.

## 단계
- [x] 1. `git worktree add C:/dev/auto/code-p4b2 -b p4b2 main`, `uv sync`, 계획을 두 곳에 저장한다.
- [x] 2. 시장 수준 열 장치(테스트 먼저):
  - as-of D+2 경계(앞과 뒤)
  - 모든 구성원에 같은 값
  - 시장 데이터셋 없는 패널의 키·열 불변
  - shard 키에 `ALL` 파일과 lag 포함
  - `missing_inputs` 커버리지
  - 결손 구간은 null
- [x] 3. ⑤ 계열(테스트 먼저):
  - `xs_mean`, `beta`의 인과성(그 봉 뒤 값을 바꿔도 결과 불변)
  - 부호별 롱숏 방향과 g = 0일 때 무포지션
  - 격자 크기
  - 기존 spec 해시·`SPACES_V5` 기존 키·`ALL_FAMILIES` 불변
  - 합성 패널에서 백테스트 1회
- [x] 4. 하네스 시장 신호(테스트 먼저):
  - `market_inputs=False`면 바이트 동일
  - 국면 길이 20~60
  - 기울기의 인과성·행 합 0
  - 보정(`calibrate_plant`) 동작
  - 오라클 pnl > 0(강도 > 0)과 강도 0일 때 ≈ 0
- [x] 5. ⑤ 측정 도구(테스트 먼저):
  - `SPEC` None → exit 3
  - 비시험 호출은 sha 없으면 exit 3
  - 등록 씨앗을 쓴 시험은 거부
  - 판정 (a)(b)(c)와 귀무 관문의 경계(0.12, 0.01, 0.30, 3/888, 1)
  - 키 집합 완료 판정
  - stdout 키 제한
  - `uv run pyright tools/measure_source5.py`
- [x] 6. 덩어리마다 리뷰·반영, 게이트(그대로, 혼자), 논리 단위 커밋.
- [x] 7. 문서: decisions 구현 메모, operations §33, CLAUDE.md 지도, progress. 문서 리뷰.
- [ ] 8. main ff 병합 → main 게이트 → push → CI. 계획은 마지막에 닫는다.

## 해석이 들어간 곳 (구현 메모에 적는다)
- 순발행은 `pegged_usd`의 k일 차분으로 정의한다. `total_usd`는 쓰지 않는다. USD 페그가 자본 유입의 뜻에 맞기 때문이다.
- 격자 값(k 7/30, z 55, 베타 30/60; 개정 1)은 결과 전 경제적 사전값이다.
- 신호 형태는 `rank_xs(g × beta)`다. g = 0이면 모든 구성원이 순위 0.5로 같아 포지션이 없다. 깊이 한도 8 때문에 이 형태를 쓴다.
- `xs_mean`은 구성원 행의 평균을 그 결정 시점의 모든 행에 붙인다. 그래서 구성원이 바뀌어도 베타가 이어진다.
- 패널 소스 해시(`_source_hash`)가 panel.py를 포함한다. 그래서 실제 shard 키는 이번 변경으로 모두 한 번 바뀐다(이전 panel.py 변경 때와 같다). 불변 테스트는 소스 해시와 polars 버전을 고정한 키를 비교한다. 확정은 ⑤ 등록 문서가 한다.
- 시장 수익률은 그 봉 구성원의 동일가중 평균이다(유니버스 top-M 안).
- ⑤를 v5 공간 밖 등록(`taker_share` 선례)으로 두고, v6 공간 편입은 v6 등록이 한다.
- ⑤ 측정의 깔때기 팔은 E1·E2 채택 뒤 `SPEC`에서 정한다.

## 멈춤 조건
- 다음 중 하나가 변한다:
  - 기존 패널 shard 키(소스 해시·polars 버전을 고정한 비교 기준)
  - spec 해시
  - 등록 digest
  - 하네스 시장 바이트
- 시장 열 장치에 `campaign_runner` identity나 검증기 변경이 필요하다.
- 같은 게이트가 2회 실패한다.
- 계획에 없는 설계 결정이 필요하다(예: 1d 외 주기, 다른 스테이블 지표).

## 리스크
- `PanelStore.key` 변경은 시장 데이터셋이 있을 때만 키가 달라져야 한다. 실수하면 캐시가 전부 무효가 된다(불변 테스트로 막는다).
- 실데이터 DefiLlama lake에 `ALL` 파일이 있는지와 그 기간은 미확인이다. 이 계획에서는 읽지 않고, 등록 전 점검 C1이 잰다.
- 하네스 국면 모형이 실데이터의 국면 수(8~23)와 맞는지는 측정 전 미확인이다.

## 검증
- 게이트(선언 그대로)와 CI run id.
- `git diff main -- src/quant_research/validator/process.py src/quant_research/validator/verdict.py src/quant_research/search/campaign_runner.py src/quant_research/brain` 이 비어 있다.
- `uv run python tools/measure_source5.py --help`가 동작하고, 테스트로 `SPEC` None일 때 exit 3을 확인한다.
