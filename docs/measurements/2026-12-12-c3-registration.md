# 캠페인 c3 등록 (ADR-081, c3reg i단계; 사용자 확정 2026-12-12)

이 문서는 c3의 첫 틱 전에 고정한다. 첫 틱의 `campaign-c3.json` `settings`가 2절의 값과 같아야 한다(l단계 점검).
여기 적은 값을 바꾸면 `CampaignConfig.identity()`가 달라져 재개가 거부된다. 그때는 새 run id와 새 등록이 필요하다.
예외: `--harness-recovery 2/60`은 identity와 settings 밖이라(`tools/run_campaign.py:288,377,572`에서만 쓴다) 다른 값으로 재개해도 거부되지 않는다. 이 값은 예약 인자로만 지켜지므로, 예약을 다시 등록할 때마다 `-WhatIf`로 `--harness-recovery 2/60`을 확인한다(추가 2026-12-12, c3 시작 점검 C2; identity화는 c3 뒤 후속 과제).

## 1. 무엇을 하나

- v3.1 계획의 c3다. 기본값 A(사용자 결정 2026-12-11, ADR-079 보강 2): 깔때기(funnel) + 1단 R0 + 잔차 선택(ADR-078).
- 미리 정해 둔 회차 그룹(`--grid preregistered`, ADR-055 순서, v3 이상 `preregistered_groups_v3`)을 v5 공간에서 돈다.
- 첫 회차는 G1′(w2, 4h·1d, 상위 100)이다. 상위 30은 G4 회차에서야 열린다.

## 2. 고정 값

- 공통 인자
  - `--run-id c3 --grid preregistered --space-version 5`
  - `--selection-sr residual --stage1-rule r0 --selection-rule funnel --universe v2`
  - `--n-cap 957 --family-budget 1.5`
  - `--cost-calibration cost-cal-v1:ecb38effb8f1 --s1-calibrated`
  - `--harness-recovery 2/60`
  - `--max-hours 6 --polars-threads 2`(틱 단위, identity에 들어가지 않음)
- `--families`는 기본값이다(`ALL_FAMILIES`). 방향성 공간(`<계열>~long`)은 닫혀 있다(ADR-061 결정 4). `taker_share`는
  `ALL_FAMILIES` 밖이라 열리지 않는다.
- 예약: `register_campaign_task.ps1 -Project C:\dev\auto\code-c3 -RunId c3 -SpaceVersion 5 -SelectionSr residual
  -Universe v2 -NCap 957 -FamilyBudget 1.5 -CostCalibration cost-cal-v1:ecb38effb8f1 -S1Calibrated -HarnessRecovery
  2/60`. 반복 60분, 30일, MaxHours 6.

## 3. 값의 근거

| 값 | 근거 |
|---|---|
| A(funnel + r0 + residual) | ADR-078 결정 3, c3 준비 보강의 선택지 A. F1b 확인 측정 "아니오"(ADR-079 보강 2)로 선택지 B가 사라졌다 |
| n_cap 957 | 상한 1000(ADR-072 결정 1)에서 T5 2회차 몫 43(사전 점검 1회 상한, ADR-073)을 뗐다(사용자 결정 2026-12-11). 다음 배치 pooled N이 상한을 넘으면 멈춘다(`campaign_runner.py:1017`). c3 첫 배치의 pooled N은 약 494다(c1 + c2 466, 사전 점검 26: t5-r1 13 + t5-r1b 13). c3 몫은 약 463, 배치당 약 1.42면 약 326배치다 [추론]. **이 상한은 pooled N 기준이다.** c3 도중에 돈 T5 2회차의 trial도 같은 pooled N에 들어가므로, 그 몫만큼 c3가 더 일찍 멈춘다(7절 참고) |
| family_budget 1.5 | ADR-072 결정 2 |
| cost `cost-cal-v1:ecb38effb8f1`, `--s1-calibrated` | ADR-077 결정 6·9, 검증기 고정 표와 같다 |
| harness-recovery 2/60 | M2 씨앗 68(현행 C4 규칙)의 규칙 셀 z 4 회수다. 원자료 `run/funnel-power-m2-v4.jsonl` 344행 중 z = 4이고 결함이 없는 60행(slow_reversion 30, cross 30)에서 `validated` = slow_reversion 1, cross 1. 2026-12-11에 원 행에서 다시 셌다. 문서 근거는 `docs/measurements/2026-12-08-m2v4-verdict.md:224`. 행의 n_rule은 raw, role은 expressible |
| universe v2 | 사용자 결정 2026-12-11. 4절 |

## 4. 유니버스 v2

- 규칙 `binance.um.pit_top100.v2`: v1 구성원에서 비크립토를 뺀 것이다. 제외 대상은 다음과 같다.
  - 거래소 분류 TradFi·지수
  - 금 토큰 PAXG·XAUT
  - 스테이블코인 USDC
  - 상장폐지된 지수 FOOTBALL
- 제외는 그 상품의 onboardDate부터만 적용한다. 고정 목록은 `docs/universe/pit_top100-v2-exclusions.json`(sha256
  `404ddc63d8cf8d5f26eebd31b13a59af90bbe0c342acf8ebfa66ce40936cf178`, 263건, 스냅숏
  `binance.um.exchange_info_20261210T23_1796946886881586100.jsonl.gz`)이다.
- v1 구성원에 실제로 걸리는 제외 종목은 44개다. 데이터 감사의 22종 중 21종에 23종이 추가됐다. v1 1,507행이 v2 1,454행이 된다.
- 사례(사용자 결정 2026-12-11) — 감사 분류와 거래소 분류가 다를 때는 규칙이 우선한다.
  - CHIPUSDT: 감사는 지수형으로 봤다. 거래소 스냅숏은 `contractType` PERPETUAL, `underlyingType` COIN,
    `underlyingSubType` [DeFi, Crypto], onboardDate 2026-04-16이다. 규칙상 크립토라 제외하지 않는다(수동 목록에 넣지 않음).
  - DEFIUSDT·FOOTBALLUSDT: 크립토 바스켓 지수다. 그래도 "지수" 규칙으로 제외했다.
  - ANTUSDT·NUUSDT: 지금 티커는 TradFi다. 하지만 onboardDate 이전(2021~2023)에는 크립토였으므로 그때의 구성은 유지한다.
- 상위 M의 정의
  - 상위 30은 v2 구성원 안에서 전월 거래대금 순으로 다시 채운다(`top_m_by_month`).
  - 상위 100은 빈자리를 채우지 않는다. 101위 밖의 크립토 데이터가 없어서 채우려면 규칙을 다시 정의해야 한다. v3 후보로 둔다.
- 월별 구성원 수(1d, 각 달 첫 결정)

  | 구간 | 상위 30 | 상위 100 |
  |---|---|---|
  | w1(연구) 2020-02~06 | 11·24·24·24·25 | 같음 |
  | w1 2020-07~2022-12 | 30(2022-06만 29) | 30 → 2021-05부터 99~100(2022-06은 97) |
  | w2(연구) 2025-01~2026-01 | 30 | 99~100 |
  | w2 2026-02~06 | 30 | 97·96·94·90·86 |
  | H_fwd(holdout) 2026-07~11 | — | 76·70·66·68·64(규칙 행 기준) |

  - 상위 30이 30 미만인 달(w1 2020-02~06, 2022-06)은 v1에서도 같다. 원인은 `docs/measurements/2026-12-12-adr059-warmup-check.md` §3에 있다. 사용자 결정 2026-12-11로 받아들인다.
  - **holdout에서는 상위 100의 폭이 줄어든다**(2026-11은 64). P14 = B(6절)에서 상위 100 셀과 셀이 아닌 요청은 이 줄어든 v2 구성원 전체로 판정된다.
- 검증기: holdout 패널은 v2다(`tools/run_validator.py`).
  - catalog의 v2 행이 지금의 v1 행과 고정 목록에서 나오는 값과 다르면 exit 3으로 멈춘다.
  - 실행마다 `validator.universe`(universe v2, rule, exclusions_sha256)를 로그에 남기고 요약 줄에도 넣는다.
  - validator.db 행에는 넣지 않는다. 스키마 마이그레이션과 판정 경로 변경이 필요하기 때문이다. rule hash `cd87ba40…`는 그대로다.
- 실험 키: v2 패널은 `universe: v2`를 키에 넣는다(`backtest/run.py`). v1 결과가 c3에 재사용되지 않는다.

## 5. 검정력 진술 (ADR-075)

- c3는 채택 스위치가 아니다. P(채택 | 이득) 표 대신 회수율로 적는다.
- 하네스 z 4 회수는 2/60 = 0.033, Wilson 95 % [0.009, 0.114]다.
  - 한 영역에서 "검정력 있는 없음"(0.8)에 필요한 유효 배치 수는 ln 0.2 / ln(1 − p)다. p 0.033이면 약 47, 하한 0.009이면 약 174다.
  - 영역당 예산은 1.5 × 남은 배치 / 영역 수다. 그래서 `absent_with_power`에는 사실상 도달하지 못하고, `exhausted`(소진) 경로만 작동한다(ADR-072 결정 3·6의 예상 그대로). 장부와 보고에 이를 숨기지 않는다.
- 실데이터 신호의 크기에 대한 검출력은 이 회수율이 말하지 않는다. 회수율은 합성 하네스의 z 4다.

## 6. 정지·보고 규칙

- 다음 배치의 pooled N이 957을 넘으면 `n_cap`으로 멈춘다.
- ADR-072 결정 4
  - (a) N 상한에 닿으면 정지한다.
  - (b) 정보원(공간 버전 또는 정보원 분류) 3개가 연속으로 `exhausted` 또는 `absent_with_power`면 사람이 다시 본다.
  - (c) R0 후보가 0인 채로 예산의 50%를 쓰면 중간 보고를 한다(정지 아님).
- ADR-075 α 재검토: 첫 R0 후보가 질의 대기에 들어가면 시작한다. 질의는 재검토가 끝날 때까지 미루고, 대기 상한은 14일이다.
- **P14(상위 30 셀의 검증 유니버스) = B**(사용자 결정 2026-12-12, ADR-081 보강 1).
  - 내용: 검증기는 셀의 top_m을 따른다.
    - 상위 30 셀의 후보는 holdout의 상위 30으로 판정한다. 고르는 방법은 연구와 같은 `top_m_by_month`다(전월 거래대금, v2 구성원).
    - 상위 100 셀과 셀이 아닌 요청은 v2 구성원 전체로 판정한다.
  - 이유: 연구와 검증의 유니버스 일치. 제출이 0건이라 변경 전 판정이 없다.
  - top_m은 셀 요청의 fold(`<run id>:<cell key>:<pull>`)에서만 읽는다.
    - 요청 종류는 제출할 때 명시한다. research 마이그레이션 0005의 `validation_request.kind`이고, 캠페인은 `cell`로 제출한다.
    - 종류가 없거나, 셀 요청의 fold가 셀을 가리키지 않으면 검증기는 아무 요청도 처리하지 않고 exit 3으로 멈춘다. 전체 패널로 대신 돌지 않는다.
  - rule hash `cd87ba40…`와 validator.db 스키마는 바뀌지 않는다. 둘 다 테스트로 고정했다.
  - 검증기는 main 트리에서 돈다. 그래서 이 변경은 **c3 첫 틱 전에 병합되어야 한다**(operations §27.1).
  - 참고: G4는 v3 회차 그룹의 여섯 번째(`preregistered_groups_v3`: 셀 26 · 26 · 4 · 4 · 32 · **92** · …)이고, c2 비율로 약 230번째 배치에서 열린다 [추론]. P14가 정해졌으므로 이 시점은 더 이상 결정 기한이 아니다.
- 주간 복기(H7): `register_weekly_review_task.ps1`. `--direction-share-min`은 7절에 있다.

## 7. 운영 원칙

- **고정 작업 트리**
  - c3는 병합 sha의 detached 작업 트리 `C:\dev\auto\code-c3`에서만 돈다(`-Project`).
  - main 트리는 편집하지 않는다. 측정은 각자의 고정 작업 트리에서 한다.
  - c3 코드를 바꿔야 하면 c3 정지 → ADR → 새 sha로 트리 교체 → 재등록 순서로만 한다.
  - 검증기는 main 트리에서 돈다. c3 기간의 main 병합은 ADR에 기록한다.
- c1·c2는 이어 돌리지 않는다(ADR-080 정책 5).
- **T5 2회차와 N**
  - T5 2회차는 c3 틱 사이에 돌려도 된다. 그 몫만큼 c3 예산이 준다.
  - research.lock은 캠페인과 사전 점검이 함께 쓴다(잠겨 있으면 exit 2).
  - 사전 점검 도구는 1000 상한을 **스스로 검사하지 않는다**.
    - 목록 파일이 `n_cap`을 적어 둔 경우에만 "pooled N + 계획 trial > n_cap"을 거부한다(`search/precheck.py:229-236` `check_budget`).
    - pooled N에는 c3를 포함한 모든 캠페인과 이전 사전 점검이 들어간다(`tools/precheck_ingredients.py:183-195`, `:320`).
    - t5-r1 목록에는 `n_cap`이 없었다.
  - **T5 2회차 목록은 `n_cap: 1000`을 등록한다**(이 문서의 운영 원칙). 그래야 c3와 합쳐서도 1000을 넘지 않는다.
  - T5 2회차 재료(업비트·코인베이스 교차 거래소 등)는 아직 구현되지 않았다. 그래서 사실상 c3 이후에 실행된다.
  - **T5 2회차 계획의 첫 항목은 precheck 코드에서 pooled N ≤ 1000을 검사하는 것이다.** 목록의 `n_cap`에 기대지 않는다(사용자 결정 2026-12-12).
- **백업(H6)**
  - 첫 틱 전에 `tools/backup_research_db.py`로 한 번 백업한다(k2). **이 k2 백업은 영구 보존한다.**
  - 주간 백업(사용자 결정 2026-12-11): 주간 복기 예약 앞에 백업을 붙인다. 같은 작업의 첫 동작이 백업이고, 둘째 동작이 복기다.
  - 자동 삭제는 없다. 도구에 삭제 기능도 없다.
  - 주간 복기에는 백업 파일 수, 총 용량, 드라이브 여유 공간을 표시한다. 여유가 50 GB 미만이면 경고한다(`brain_weekly_report.py --backups`).
  - research.db는 약 250 MB라 주당 약 0.25 GB씩 는다.
- **주간 복기 `--direction-share-min 0.3`**(사용자 확정 2026-12-12)
  - 이 값은 `brain/failure_types.classify_batch`의 방향성 분류 기준이다. 원래 SR이 0보다 크고 잔차/원래 SR 비가 이 값보다 작으면 "방향성"으로 분류한다.
  - 이 분류를 쓰는 곳은 `tools/brain_weekly_report.py`의 `classify_batch(..., direction_share_min=...)` 호출 하나뿐이다. c3의 탐색·판정·정지에는 영향이 없다(저장소 검색 2026-12-12).
  - **근거가 없는 시험값(brain README의 0.3)을 등록값으로 채택했다. 결과를 본 뒤에는 바꾸지 않는다.**
- **예약 만료와 c3 소요**
  - `qr-campaign`은 반복 60분, 30일(`-Days 30`), 틱당 최대 6시간이다.
  - c2 실측: 450배치에 벽시계 8.85일, 배치(fold) 실행 시간 합 184시간(배치당 약 24.5분, 교차 확인 포함). research.db trial `started_ns`·`finished_ns`, fold `c2:%`로 계산했다.
  - c3 약 326배치는 c2 속도로 벽시계 약 6.4일, 연속 실행이면 약 5.6일이다 [추론]. v5·잔차·보정 비용으로 배치가 느려질 수 있으나, 30일 안에 끝날 여유가 약 4.7배다.
  - **그래서 만료 연장 절차와 만료 경고는 두지 않는다**(사용자 지시 3의 조건 "30일을 넘기면"에 해당하지 않음). 주간 복기에서 배치 진행이 c2 속도의 1/4보다 느리면 그때 연장을 정한다.
- **sha**(k단계 뒤에 채운다)
  - 제외 목록 sha256: `404ddc63d8cf8d5f26eebd31b13a59af90bbe0c342acf8ebfa66ce40936cf178`
  - main 병합 sha: `11ea743e69e3263707ed17da9dd7f553b69f93c8`(2026-12-12 ff 병합, push 599229e..11ea743, CI run 48923526537)
  - `C:\dev\auto\code-c3` 트리 HEAD: `11ea743e69e3263707ed17da9dd7f553b69f93c8`(detached, `uv sync` 완료, `git_sha` 같음). 이 sha를 기록한 커밋 자체는 문서뿐이라 c3 트리를 옮기지 않는다
  - catalog v2 적재 전 백업: `C:\dev\qr-data\backups\catalog-before-universe-v2-20261212T004710Z.db`, sha256 `83cb9f4cd2c2c84c248292992f6d076d8cc52170b7530983cfca3fa72c947008`(247,033,856 바이트). 적재 결과: v2 1,454행, v1 1,507행 그대로, 재실행 dry run의 `would_insert` 0
  - research.db k2 백업: `C:\dev\qr-data\backups\research-20261212T024847Z.db`, sha256 `05ca16213b300f999d541d32f365f6f62b346c7a122272df38a9b67915f32a6b`(248,213,504 바이트), trial 85,649. 영구 보존. 직후 마이그레이션 0005 적용: user_version 4 → 5, `validation_request` 0행, `kind` TEXT 열 추가, trial 85,649 그대로. 적용 전 확인(2026-12-12): research.db 사본에 0005를 얹고 옛 main(599229e) 코드의 validator·research·search 테스트를 돌린 결과 898 통과, 실패 5건(모두 사본에 `.git`이 없어 생긴 실패로 스키마와 무관). 같은 사본으로 옛 run_validator 1회: exit 0, processed 0. 대시보드는 user_version이나 열 목록을 검사하지 않음

## 8. 바꾸지 않는 것

- 첫 틱 뒤에는 2절의 값을 바꾸지 않는다. 바꾸려면 새 run id와 새 등록이 필요하다.
- 결과를 본 뒤의 규칙 변경(F1b + R0 등)은 새 등록으로만 한다(ADR-079 보강 2).
