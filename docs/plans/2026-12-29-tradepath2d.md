---
status: in-progress
task: tradepath2d
---

# tradepath2d: 모의매매가 시간 손절·ATR 손절·재진입 차단을 백테스트 엔진의 규칙으로 따른다

## Context
- `tradepath2c`(닫음, 커밋 `b303496` / `8fc538c`)로 모의매매의 재조정 주기·밴드·자기자본 비중·강제 청산이 엔진과 같아졌다.
  손절이 있는 전략은 아직 `paper/support.py:84-87`이 거부한다(통과해도 모의매매로 가지 못한다). 탐색 공간은 시간 손절
  축을 실제로 만든다(`strategy/space.py:589-590` `time_stop`); ATR 손절은 사양에 있으나 공간이 만들지 않는다.
- 엔진의 규칙(`backtest/engines.py:183-316` `run_event`, 2026-12-29 코드 확인):
  1. 포지션별 상태 `_Position`: `side`, `entry_t`, `entry_price`, `stop`, `liq`, `blocked`.
  2. 차단: 거래 가능한 봉마다(주기 밖에서도) `blocked`와 `desire`가 같으면 `desire = 0`, 다르면 `blocked = 0`(`257-260`).
  3. 시간 손절: 매 봉 `t - entry_t >= time_stop_bars`이고 (`desire == side` 또는 주기 행이 아님)이면 닫고
     `blocked = side`(`263-269`). 주기 행에서 신호가 바뀌었으면 보통의 전환·청산이다(차단 없음).
  4. ATR 손절: 진입 때 `stop = fill - side * k * atr`(`285`); 진입 때 ATR이 NaN이면 새 포지션 없음(`273-274`); 그
     구간의 저가(롱) / 고가(숏)가 손절가를 건드리면 **손절가에** 닫고 `blocked = side`(`311-315`).
  5. 진입 시각은 방향이 바뀐 결정(`283`)이다. 같은 방향의 재조정은 `entry_t`와 `stop`을 바꾸지 않는다.
  6. 청산가(`liq`): 격리 증거금 자기자본 / n, 유효 레버리지 = |비중| × n(`83-85`), **마크** 고저로 판정(`300-310`).
- 모의매매 쪽 사실: 장부에 포지션별 상태가 없다(`position`은 종목별 합계). 결정 창의 시간 봉에는 고가·저가가 있다
  (`paper/klines.py`). 마크 가격 봉은 D0가 모으지 않는다. 주문은 호가에 체결되고 체결 없이 취소될 수 있다(진입이
  실제로 일어났는지는 체결로만 안다).
- `tradepath2c` 리뷰의 남은 낮은 지적: `must_close_pending`은 결정한 tick에만 실린다는 문서 한 줄, 4h / 1d 강제 청산
  테스트 없음, `run_health_check`는 자본을 전체 전략 수로 나누고 tick은 지원 전략 수로 나눈다.

## 목표
손절이 있는 통과 전략(1h / 4h / 1d)에 대해 모의매매가 (1) 엔진과 같은 조건에서 시간 손절을 내고, (2) 진입 때의 ATR로
손절가를 정해 그 뒤 봉의 고저가 건드리면 닫으며, (3) 손절 뒤 같은 방향의 재진입을 신호가 바뀔 때까지 막는다.
`support.py`의 손절 거부 두 줄이 사라진다.
비목표: 청산가(`liq`)의 판정(마크 봉이 없다 → `tradepath3`의 추가 열과 함께; 남은 차이로 적는다); 전략별 시작 자본의
고정(`tradepath2c` 계획이 `tradepath4`로 넘긴 그대로: 사용자 결정이 필요하다); 강제 청산 허용 폭의 실측 근거(실제
수집 지연을 읽어야 한다 → `tradepath4`의 괴리 기록); 펀딩·추가 열·조합(`tradepath3`); 유닛 설치·시작, 정책 키, 실제
ledger.db / validator.db / research.db 열기; 연구 경로(`backtest/**`, `validator/**`, `strategy/**`) 수정.

## 선택한 접근
- **상태는 장부의 새 표 하나**(마이그레이션 `0003_stop_state.sql`): `stop_state(spec_hash, symbol, side, entry_decision_ns,
  entry_price, stop_price, stop_hit, blocked, evaluated_ns)`, 기본 키 (spec_hash, symbol). 바뀔 때마다 저널에
  항목을 남긴다: **이미 있는 kind `note`**(지금 쓰는 곳이 없다)로, ref `stop:<spec_hash>:<symbol>`, payload에 바뀐
  상태. 기존 표는 건드리지 않는다. 근거: 차단은 손절 뒤 결정마다의 신호 이력에 달려 있어 체결만으로는 되살릴 수 없다.
  (첫 승인 뒤 1단계에서 멈춤 조건에 걸려 다시 제시한다, 2026-12-29: `journal.kind`에는 check 제약이 있어
  (`paper/migrations/0001_ledger.sql:5`) 새 kind는 저널 표를 다시 만들어야 한다. 표를 다시 만들지 않고 `note`를 쓴다.
  그 밖의 확인은 조사와 같았다: `targets.desire` / `market.atr`는 `market.decisions`와 같은 행이다.)
- **진입은 체결에서 읽는다.** 주문을 낼 때가 아니라, 그 전략·종목의 체결 누적 수량이 0(또는 반대 부호)에서 그 방향이 된
  체결이 속한 주문의 `decision_ns`가 진입 결정이다(`ledger`에 체결과 주문 결정 시각을 함께 주는 조회를 더한다).
  취소된 진입 주문은 진입이 아니다. 진입가는 그 주문 체결의 수량 가중 평균, 손절가 = 진입가 − side × k × (그 진입
  결정 행의 ATR; 창 안에서 `prepare`의 `market.atr`로 읽는다). 엔진은 결정 가격을 진입가로 쓴다: 남은 차이로 적는다.
- **순수 규칙은 `paper/rules.py`에 더한다**(I/O 없음, 엔진의 조건식 그대로):
  - `unblock(blocked, desires) -> int`: 마지막으로 평가한 결정 뒤의 `desire` 행들을 차례로 보아 엔진의 `257-260`을
    되풀이한다(프로세스가 쉰 동안의 행도 창에서 다시 읽는다).
  - `time_stop_due(decision_ns, entry_decision_ns, bar_ns, time_stop_bars, desire, side, on_schedule) -> bool`.
  - `atr_stop_hit(side, stop_price, lows, highs) -> bool`: 진입 결정 뒤(평가한 곳 뒤)의 봉 고저.
- **tick의 변화(`paper/run.py`).** `Decision`이 가장 새 결정까지의 `desire` 행, 가장 새 행의 ATR, 진입 결정 행의 ATR을
  함께 준다(`newest_decision`이 이미 부르는 `prepare`의 결과에서). 전략마다: 상태를 체결과 맞춘다(진입·청산 반영) →
  차단 갱신 → 손절 판정(시간, ATR; 한 번 걸린 손절은 `stop_hit`로 남아 포지션이 0이 될 때까지 매 결정 목표 0) →
  손절 종목은 **주기 밖에서도** 목표 0(엔진과 같다), `blocked = side` → 차단된 방향의 목표는 0 → 새 진입인데 ATR이
  없으면 목표 0. 손절 청산은 보통의 reduce-only 주문으로 **호가에** 낸다(가상의 손절가 체결을 만들지 않는다: 강제
  청산 경로에 넣지 않는다). 요약 `stops`(전략별 종목과 종류 `time` / `atr`), `blocked`, `stop_pending`(걸렸는데 아직
  보유).
- **작은 정리.** `run_health_check`의 자본 분모를 tick과 같은 수(지원 전략)로 맞춘다. `docs/operations.md` §44에
  `must_close_pending`은 결정한 tick에만 실린다는 한 줄. 4h / 1d 강제 청산 테스트.
- **지원 판정.** 손절 거부 두 줄 삭제. 대신 `time_stop_bars`가 결정 창을 넘는 경우는 거부하지 않는다(진입 시각은 장부에
  있어 창과 무관하다); ATR 손절은 진입 결정 행이 창 밖이면(재시작 뒤 140일 넘은 포지션) 이미 표에 손절가가 있으므로
  영향 없다.

## 남는 차이(ADR-092에 적는다; 허용 폭으로 덮지 않는다)
1. ATR 손절의 체결: 엔진은 건드린 구간 안에서 손절가에, 모의매매는 그 봉이 끝난 뒤의 결정에서 호가에(한 결정 늦고,
   갭만큼 다른 가격). 판정은 시간 봉(거래 가격)의 고저이고 엔진의 구간(결정 + 1분 기준)과 1분 어긋난다.
2. 진입가: 엔진은 결정 가격, 모의매매는 실제 체결 평균. 손절가가 그만큼 다르다.
3. 청산(`liq`)은 모의매매에 없다: 비중 0.10, n 100이면 유효 레버리지 10(약 10 % 역행에 청산). 엔진은 닫고 차단하지만
   모의매매는 계속 보유한다 → 마크 봉 수집과 함께 `tradepath3`. 그때까지 요약에 추정 청산가를 건드린 보유를 이름으로
   싣는 것은 넣지 않는다(마크가 아닌 가격으로 판정하면 거짓 동등이다).
4. 프로세스가 쉰 동안: 차단 해제는 창의 행으로 되풀이하지만, 엔진이 그 사이에 했을 재진입·손절은 가장 새 결정에서만
   따라간다.

## 변경 범위
- /home/csh/dev/auto/code/docs/plans/2026-12-29-tradepath2d.md
- /home/csh/dev/auto/code/src/quant_research/paper/rules.py
- /home/csh/dev/auto/code/src/quant_research/paper/run.py
- /home/csh/dev/auto/code/src/quant_research/paper/support.py
- /home/csh/dev/auto/code/src/quant_research/paper/ledger.py
- /home/csh/dev/auto/code/src/quant_research/paper/migrations/0003_stop_state.sql
- /home/csh/dev/auto/code/tools/paper_smoke.py
- /home/csh/dev/auto/code/tests/paper/*.py
- /home/csh/dev/auto/code/docs/decisions.md
- /home/csh/dev/auto/code/docs/operations.md
- /home/csh/dev/auto/code/docs/failures.md
- /home/csh/dev/auto/code/docs/progress.md
- /home/csh/dev/auto/code/CLAUDE.md

## 데이터 변경 범위
- 없음. 실제 자료·DB를 읽거나 쓰지 않는다(테스트는 임시 폴더). 배포 없음. 외부 요청 없음.

## 가정
- 통과 전략이 없어 모의매매는 돌고 있지 않다. 마이그레이션 0003은 프로세스가 다음에 장부를 열 때 적용된다(표 추가만).
- push는 이 승인에 포함된다. 리뷰 보고가 승인을 끊으므로 `task:tradepath2d` 줄이 몇 번 필요하다. 계획은 **마지막 리뷰
  반영 뒤** 마지막 편집으로 닫는다(2c에서 어긴 순서를 되풀이하지 않는다).

## 단계
- [x] 1. 이 계획을 `docs/plans/2026-12-29-tradepath2d.md`로 저장(`in-progress`). 코드 재확인: `prepare`가 돌려주는
  `targets.desire` / `market.atr`의 행이 `market.decisions`와 맞는지, `ledger._append`의 kind 제약, 마이그레이션 적용
  방식. 어긋나면 멈추고 다시 제시한다.
- [x] 2. `paper/rules.py`의 세 함수. 테스트 먼저, **엔진과 묶는다**: 작은 합성 시장에서 `run_event`를 돌려 얻은 손절
  횟수·차단 경로와 같은 입력에 대한 규칙 함수의 판정이 같음(시간 손절 경계 `==` / 하나 모자람, 주기 안·밖, 신호가
  바뀐 주기 행은 손절 아님, 차단 유지·해제·반대 방향, ATR 롱 / 숏 경계).
- [x] 3. 장부: 마이그레이션 0003, `stop_state` 읽기·쓰기(저널 포함), 체결 + 주문 결정 시각 조회. 테스트: 0002까지만
  적용된 행 있는 장부에 0003 적용, `verify_chain` 통과, 진입·부분 체결·전환·청산·취소된 진입의 상태.
- [x] 4. tick: 상태 맞춤 → 차단 → 손절 → 목표. 테스트 먼저(지금 실패 확인): 시간 손절이 주기 밖에서도 청산 주문을
  냄, 손절 뒤 같은 신호에 재진입 없음·신호가 바뀌면 풀림, ATR 손절이 다음 결정에 청산 주문, 손절 주문이 체결 없이
  취소되면 다음 결정에 다시(강제 청산 아님)·`stop_pending`, 같은 방향 재조정은 진입 시각·손절가를 안 바꿈, ATR 없는
  새 진입 없음, 재시작(새 프로세스, 같은 장부) 뒤 상태 유지, 쉰 동안의 차단 해제.
- [x] 5. 지원 판정의 손절 거부 삭제(테스트 갱신), `run_health_check` 분모, 4h / 1d 강제 청산 테스트,
  `tools/paper_smoke.py` 맞춤(`uv run pyright tools/paper_smoke.py`).
- [x] 6. 기록: ADR-092(규칙, 위 남는 차이 1~4), `docs/operations.md` §45와 §44의 한 줄, `CLAUDE.md` 항목,
  `docs/progress.md`, 필요하면 `docs/failures.md`.
- [ ] 7. 게이트 → `code-reviewer` → `docs-drift` → 반영(`task:tradepath2d` 줄 뒤) → 게이트 → 재리뷰(고친 부분) → 커밋 →
  push → CI.
- [ ] 8. 계획 닫기(`status: done`, 마지막 편집) → 게이트 → 커밋 → push → CI → 보고와 `tradepath3` 제시.

## 멈춤 조건
- 1단계에서 조사가 코드와 어긋난다. 표 추가로 끝나지 않는 장부 변경이 필요하다.
- 엔진의 손절 규칙을 같은 뜻으로 구현할 수 없는 차이가 위 1~4 밖에서 드러난다: 차이를 적고 다시 제시한다.
- 같은 게이트 실패 2회. 범위 밖 파일(특히 연구 경로) 수정이 필요하다.

## 리스크와 대응
- **경로 동등성은 여전히 증명하지 않는다**: 규칙 단위만 엔진과 묶는다. 손절의 체결 가격·시점 차이는 `tradepath4`의
  괴리 기록으로 잰다.
- **청산 미구현은 실질 차이다**(위 3): 숨기지 않고 ADR·runbook·보고에 싣고 `tradepath3`의 첫 항목으로 둔다.
- 상태 표와 체결이 어긋날 수 있다(중간에 죽음): 매 tick 체결에서 다시 맞추고(진입·청산은 체결이 진실), 표에만 있는
  것(`blocked`, `stop_hit`, `evaluated_ns`)은 같은 트랜잭션 안에서 쓴다.
- 되돌리기 = 커밋 되돌림(돌고 있는 유닛·자료 변경 없음).

## 영향 범위
- 모의매매의 지원 목록·주문·요약 필드, 장부의 표 하나(저널은 기존 kind `note`를 쓴다). 연구·validator 경로, 실험 키, N, 판정은 그대로.

## 검증
- 테스트가 먼저 실패하고 구현 뒤 통과. 규칙 함수는 `run_event`의 결과와 같은 입력에서 묶는다.
- 게이트 전체(커밋마다, 그대로·단독·전면 실행), `uv run pyright tools/paper_smoke.py`, push로 시작된 `ci` run id.

## 뒤의 계획(이 승인에 들어 있지 않다)
- `tradepath3`: 청산가(마크 봉 수집), 펀딩 현금흐름, 추가 열, 조합. `tradepath4`: 전략별 시작 자본 고정, 괴리·슬리피지
  기록과 강제 청산 허용 폭의 실측, 보류 일 가드, shadow. 그 뒤 벌크 유니버스 이식.

## 진행 기록
