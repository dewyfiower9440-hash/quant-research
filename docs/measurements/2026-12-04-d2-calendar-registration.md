# D2 공동 달력 등록 결과 (2026-12-04, ADR-065, task `d2cal`)

운영 catalog.db에 한 번만 쓴 기록이다. 도구는 `tools/register_joint_calendar.py`이고, 커밋 `7ea882a` 시점의 코드로 실행했다.

## 순서
1. 08:37Z dry-run(읽기만): 행 수, 블록 표, 질의 0건, 기존 행 해시를 사용자에게 보고했다.
2. 사용자 승인. `qr-data-queue`·`qr-validator`를 사용자가 Disable했고, `qr-bulk-download`는 원래 Disabled였다. 실행 직전에 다운로드 프로세스가 없음을 조회로 확인했다. D0 작업과 수집기는 켜진 채로 두었다(이들은 seal 표를 쓰지 않는다).
3. 08:42:25Z에 `uv run python tools/register_joint_calendar.py --apply --downloads-stopped`를 1회 실행했다. **exit 0.**

## 등록 직전 활동 (`activity_before`)
| 항목 | UTC |
|---|---|
| catalog.db 수정 | 2026-12-04 08:39:13 |
| -wal 수정 | 2026-12-04 08:42:25 (도구 자신이 연 시각) |
| `bulk_file.fetched_ns` 최댓값 | 2026-12-04 08:01:33 |
| `gap.recorded_ns` 최댓값 | 2026-12-04 05:58:42 |

## 백업
- 경로: `C:\dev\qr-data\backup\catalog-pre-d2-20261204T084225Z.db`
- 크기: 228,024,320 바이트
- sha256: `781fcf62e16280ff533aaeb90ac559d2b7107f74e14ed68991c141c7eea30bdd`
  - 도구가 계산한 값과 `sha256sum`으로 다시 잰 값이 같다. 백업을 읽기 전용으로 연 뒤에도 값은 그대로다.
- 백업 옆에 `-wal`(0바이트)과 `-shm` 파일이 함께 생겼다.
- 되돌리는 방법은 이 파일로 복원하는 것뿐이다. 복원하면 08:42Z 이후 다른 프로세스가 쓴 catalog 행이 사라진다.

## 결과
| 항목 | 값 |
|---|---|
| 기존 행 해시(등록 전 = 등록 뒤) | `05d3cdb403ea60f285fe452dd0fa851cc36f281c1c26d046fb24c2308486f0de` |
| `seal_policy` / `seal_window` 행 | 42 / 52 → **71 / 742** (+29 / +690) |
| 옮긴 데이터셋 | 29개: 벌크 13개는 epoch 3, T0 16개는 epoch 2 |
| holdout 질의(전 / 후) | used 0, access_log 0, verdicts 0 / 같음 |

도구 검사 5개(`existing_rows_unchanged`, `rows_added`, `all_moved`, `epoch2_research_kept`, `still_no_queries`)는 모두 True였다. 재실행 dry-run의 `would_append`는 [0, 0]이다.

## 도구와 별개로 다시 센 값
도구 코드를 쓰지 않고 SQL로 직접 셌다. 운영 DB와 백업은 모두 `mode=ro`로 열었다.
- `seal_policy`의 epoch별 행 수는 epoch 1: 29, epoch 2: 29, epoch 3: 13이다.
  - epoch 2의 29행 = 벌크 기존 13 + T0 신규 16.
- `seal_window`의 epoch별 행 수는 epoch 2: 404, epoch 3: 338이다.
  - epoch 2의 404행 = 벌크 기존 52 + T0 16 × 22.
  - epoch 3의 338행 = 13 × 26.
- 백업의 `seal_policy` 42행과 `seal_window` 52행은 운영 DB의 같은 키 행과 하나도 빠짐없이 같다.
- T0_START 이후 holdout_fwd 블록의 범위는 [1799317310767502700, 1879669310767502700)이다. 이는 2027-01-07 10:21:50Z ~ 2029-07-25 10:21:50Z로, ADR-065 표의 J0h 시작과 J10h 끝과 맞는다.

## 남은 일
- 사용자는 `qr-data-queue`·`qr-validator`를 다시 켠다(`Enable-ScheduledTask`).
- 검증기는 아직 epoch 2의 코드 상수를 쓴다. J 블록을 쓰는 코드 변경은 T1에서 한다(ADR-065).
- 벌크 패널 캐시는 identity가 바뀌어 첫 실행 때 다시 만들어진다.
