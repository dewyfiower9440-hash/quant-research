# 환경 버전 기록 (프로젝트 코드 버전과 별도 관리)

환경 버전은 코드 버전(`pyproject.toml`의 `version`, git SHA·태그)과 **따로** 관리합니다. 환경이 바뀌면(OS 빌드, Python, uv, 핵심 라이브러리, 런너) 새 ENV 항목을 추가하고, 그 이후의 실험과 trial 기록에는 환경 ID를 남깁니다(Phase 2 `research.db`의 `env_id`).

## ENV-2026.12.20-linux (이전 중, 계획 `docs/plans/2026-12-20-migrate-linux.md`)
| 항목 | 값 | 확인 방법 |
|---|---|---|
| OS | Fedora Linux 45 Server, 커널 7.2.11-300.fc45.x86_64 | `uname -r`, `/etc/os-release` |
| Python | 3.13.18 (uv 관리) | `uv run python -c "import sys; print(sys.version)"` |
| uv | 0.14.0 | `uv --version` |
| polars / numpy | 2.1.0 / 2.5.4 (Windows와 같음, `uv.lock`) | `uv.lock` |
| 하드웨어 | i5-1035G4 4코어 8스레드, RAM 7.7 GB + zram 7.5 GB, NVMe 238 GB(xfs) | `lscpu`, `free -m`, `df -h` |
| 위치 | 저장소 `/home/csh/dev/auto/code`, 데이터 `/home/csh/dev/qr-data`(설정은 환경변수 `DATA_ROOT`, 도구는 `--root`) | - |
| 게이트 | 3,135 passed, 커버리지 95.53 %, 4분 58초(2026-12-20) | 선언 게이트 |

- 수집기(`qr-collector-supervisor`, `qr-d0-*`)와 Claude Code 훅은 이전 2단계(M2·M3)까지 Windows(ENV-2026.11.09)에 남는다.
- E1은 이 환경에서 처음부터 다시 돈다(ADR-083 보강 5).

## ENV-2026.11.09 (Windows, 이전 전까지 현재)
| 항목 | 값 | 확인 방법 |
|---|---|---|
| OS | Windows 11 Home 10.0.26200.9711 | `ver` |
| Python | 3.13.5 (MSC v.1943 64 bit) | `uv run python -c "import sys; print(sys.version)"` |
| uv | 0.13.7 (2026-11-03) | `uv --version` |
| polars | 2.1.0 | `uv.lock` |
| pydantic | 2.14.3 | `uv.lock` |
| duckdb | 2.0.0 | `uv.lock` |
| numba | ≥ 0.68.1 (`uv.lock` 고정) | `uv.lock` |
| hypothesis | 6.170.15 | `uv.lock` |
| optuna | 5.1.0 (고정, 2026-11-19 사용자 승인; alembic·sqlalchemy·colorlog·pyyaml·tqdm 동반) | `pyproject.toml`, `uv.lock` |
| cryptography | 50.0.2 (고정, 2026-11-19 승인된 계획의 Phase 7 의존성; pycparser 동반) | `pyproject.toml`, `uv.lock` |
| CI 런너 | GitHub Actions `ubuntu-latest`(SHA 고정 actions) | `.github/workflows/ci.yml` |
| 하드웨어 | RAM 16GB, SSD KLEVV C710(과열 이력) | - |

## 코드 버전
| 코드 버전 | git | 의미 |
|---|---|---|
| 0.1.0 | `e1bac5c` 이전 | Phase 0~1 구현 |
| 0.2.0 | Phase 2 착수 커밋부터 | Phase 1 상태 IMPLEMENTED / OPERATIONAL_VALIDATION_PENDING. Phase 2(DSL·백테스트) 개발 |
