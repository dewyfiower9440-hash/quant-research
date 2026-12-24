# ⑤ 스테이블코인 정보원 측정: 시험 setup과 실행 시간 시험 (2026-12-25, task `s5spec`)

등록 전의 시험이다. 판정이 아니고, 등록 씨앗(79, 80)은 쓰지 않았다. 사양은 "ADR-084 보강: ⑤ 사양 고정"
(`docs/decisions.md`)이 고정한 것이고(설정 digest `be83734c…`), 절차는 `docs/operations.md` §33의 2~3이다.

## 0. 무엇을 돌렸나

- 커밋 `ae19261`(사양 커밋), 본 저장소 작업 트리, 사용자 csh, 씨앗 9, Polars 2스레드(도구가 스스로 건다).
- 명령(모두 `--trial`, `--root /home/csh/dev/qr-data`; 한 번에 하나, 그동안 게이트·다른 측정 없음):
  1. `tools/measure_source5.py --check-only --trial` → exit 0("trial: no start checks").
  2. `tools/measure_source5.py setup --trial --draws 256 --iters 20 --zero-draws 4000` → exit 0, 486초.
  3. `tools/measure_source5.py signal --condition z4 --trial` → exit 0, 20행, 189초.
  4. `tools/measure_source5.py null --kind neutral --trial` → exit 0, 20행, 177초.
- 쓴 곳: `qr-data/run/source5-recovery-trial/`(`setup.json`, `signal-z4.jsonl`, `null-neutral.jsonl`, stdout 파일 셋).
  등록용 경로(`run/source5-recovery/`, `run/source5-recovery.setup.json`)에는 아무것도 쓰지 않았다.

## 1. 읽은 것과 읽지 않은 것

- 읽은 것: `setup.json`의 `strengths`·`zero`·`fit`(과 `trial`·`seed`), 행의 `key`·`seconds`·`peak_mb`·`free_mb`,
  첫 행의 필드 이름 목록.
- 읽지 않은 것: 시험 행의 `arm`(후보·판정)과 `oracle_*` 필드의 값, stdout 파일 셋의 내용, 그 밖의 측정의 stdout.

## 2. 시험 setup의 적합 (확인 기준은 시험 전에 고정)

| 항목 | 값 |
|---|---|
| z4 강도 | 0.005147 |
| z6 강도 | 0.007811 |
| 강도 0 점검 | 평균 +0.0133, se 0.0157, 4,000회 |
| 강도 0의 99 % 구간(평균 ± 2.576 se) | −0.0271 ~ +0.0538 |
| 적합 설정 | holdout 700일, 256회, 20번 이분 |

- 기준 1(하네스 v2.1의 강도 0 규칙, ADR-071 보강 4: 4,000회, 99 % 구간이 ±0.2 안): **충족**.
- 기준 2(두 강도가 양수이고 z6 > z4): **충족**(비 1.52; 목표 z의 비는 1.5).
- 한계: 이것은 씨앗 9의 적합이다. 등록용 setup은 등록 씨앗으로 다시 적합하므로 값이 다르다. 도구의 setup은
  이 값을 기록만 하고 스스로 거부하지 않는다(E7의 `setup_fit_problems` 같은 검사가 없다). 이 시험은 "적합이 되는
  사양"이라는 것까지만 보인다. 강도가 맞는지(목표 z에 대한 점검 표본의 비)는 setup이 재지 않는다.

## 3. 실행 시간과 메모리

| 실행 | 행 | 배치당 초(평균, 최소 ~ 최대) | 프로세스 최대 메모리 | 최소 여유 메모리 |
|---|---|---|---|---|
| signal z4 | 20 | 8.6 (7.8 ~ 11.9) | 359 MB | 4,725 MB |
| null neutral | 20 | 7.9 (7.2 ~ 8.6) | 348 MB | 4,747 MB |

- 호출당 시작 비용은 약 18초였다(189 − 171.5, 177 − 158.5).
- 등록 설계 1,969배치(z4 129 + z6 64 + neutral 888 + bootstrap 888)의 예상: 신호 193 × 8.6초 ≈ 28분, 귀무
  1,776 × 7.9초 ≈ 3.9시간, 합 **약 4.4시간**[추정]. bootstrap 귀무와 z6은 재지 않았다(같은 크기의 시장이라
  비슷할 것으로 본다, 미확인). 등록용 setup은 이 시험과 같은 값이면 약 8분이다.
- 메모리: 프로세스 최대 359 MB, 여유 4.7 GB로 도구의 정지 기준(여유 3,000 MB 미만)과 거리가 있다.
  `peak_mb`는 Linux의 VmHWM(최대 RSS)이다(`paired_harness.peak_mb` → `memory_sample()["peak_working_set"]`).
  CLAUDE.md Gotchas의 RssAnon + VmSwap은 `private` 키 얘기이고 이 값이 아니다. 정지 기준은 `free_mb`(MemAvailable)로
  판단한다. [정정 2026-12-25: 처음에는 RssAnon + VmSwap이라고 잘못 적었다]

## 4. 귀결과 열린 항목

- 이 사양은 등록 절차로 넘어갈 수 있다: 적합이 기준 안이고, 시간(반나절 이내)과 메모리가 감당된다.
- 등록 계획(`s5reg`)이 등록용 setup **전에** 정할 것:
  - setup의 허용 폭 검사를 도구에 넣을지(지금은 기록만). 넣는다면 강도 0 규칙을 그대로 쓰고 새 숫자를 만들지 않는다.
  - 시험이 아닌 `setup`의 가드: 지금 코드 장벽은 하네스 setup 파일 검사 하나다(`--trial`을 빠뜨리면 등록 씨앗으로
    적합해 덮어쓸 수 없는 파일을 쓴다).
  - 가정에서 나오는 검정력 진술((a)(b)(c)와 귀무 관문의 통과 확률).
  - DefiLlama 수정 이력(vintage) 위험의 처리, 실데이터 lake의 `ALL` 파일 기간(미확인; 등록 전 점검 C1이 잰다).
  - 하네스 국면 모형에서 g가 국면 부호를 따르는 구간의 한계(P4b-2 구현 메모)를 결과 해석에 어떻게 적을지.
- 바꾸지 않은 것: 설계 숫자, 씨앗, 하한, 심기 상수, 계열 격자. 시험 결과로 고친 것이 없다.
