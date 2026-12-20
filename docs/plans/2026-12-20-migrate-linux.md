---
status: done
task: migrate
---

# migrate M1: C:\dev와 Claude Code 설정을 리눅스(192.168.200.145)로 옮기고 E1을 리눅스에서 처음부터 다시 시작

## Context
- 사용자 결정(2026-12-20):
  - "b로 간다": E1을 멈추고, 옮긴 뒤 리눅스에서 처음부터 다시 돌린다.
  - 리눅스 작업은 내가 SSH로 직접 한다.
  - 버릴 것은 버리고, 쓰는 것과 Claude Code 설정은 전부 옮긴다.
  - 범위는 "전부 리눅스로".
  - 백업(qr-backup, DB 백업)도 리눅스로 옮긴다.
- 방식: Docker나 쿠버네티스가 아니라 **직접 설치(uv) + systemd**로 한다. 컨테이너로 디스크나 메모리가 줄지 않고, 쿠버네티스는 메모리를 더 쓴다(앞서 보고함).
- 목표: 리눅스에서 quant-research 게이트가 통과하고, E1이 등록 커밋 `3fab4ff` 그대로 리눅스에서 돌기 시작하는 것.
- 이 계획(M1)에서 하지 않는 것. 둘 다 Windows API와 경로를 건드리는 코드 작업이라 계획을 따로 받는다.
  - 수집기 이식: M2, 이 저장소.
  - Claude Code 훅 이식: M3, claude-config 저장소. 저장소마다 계획을 따로 받는다는 규칙 때문이다.
  - 그때까지 수집기(`qr-collector-supervisor`, `qr-d0-*`)는 이 PC에서 계속 돈다.

## 확인한 사실 (2026-12-20, 읽기만 함)
- **리눅스:** Fedora 45 Server, 커널 7.2.
  - 하드웨어: i5-1035G4(4코어 8스레드), RAM 7.7 GB와 zram 7.5 GB, 디스크 `/` xfs 230 GB 여유.
  - 설치된 것: python3 3.15, rsync, podman.
  - 없는 것: git, uv, node, gh, claude. sudo에는 비밀번호가 필요하다.
- **E1:** 멈춰 있다. 신호 118행, 2026-12-20 01:13에 마지막으로 기록됐다. 도구는 `--root`를 받고(`tools/measure_f1b_confirm.py:767`), `REPO`는 파일 위치에서 구한다(`:104`). 그래서 **코드를 고치지 않고 리눅스에서 돌릴 수 있다.**
  - 설정 `Settings.data_root`는 환경변수 `DATA_ROOT`로 바꿀 수 있다(`src/quant_research/config.py:17`, pydantic-settings).
- **C:\dev 162 GB의 내역:**
  - qr-data 118.8 GB: lake 104 GB, raw 7.5 GB, cache 3.4 GB, logs 1.9 GB, d0 1.2 GB, backup과 backups 1.7 GB, meta 0.6 GB.
  - qr-backup 28.6 GB.
  - auto: 실제 크기는 수 GB다. PowerShell 합계 12.3 GB는 uv 하드링크를 중복으로 센 값이다.
  - 수집기 환경 2 GB. 나머지는 1 GB 미만이다.
- **auto의 작업 트리 24개:** 모두 main 이력 안에 있고, 수정된 파일이 없다. 그래서 git으로 다시 만들 수 있다.
  - 예외: `code-t5v`에 추적 안 하는 계획 파일 2개가 있다.
  - `code-brain`, `code-d0`, `code-f1bimpl`은 git이 아닌 옛 복사본이다.
- **원격이 없는 저장소:** `auto/dashboard`(main `16d2eeb`, 추적 안 하는 `docs/plans/2026-12-17-dashblock2.md`)와 `vault`(브랜치 `devenv-final`). 폴더째 `.git`과 함께 옮겨야 한다.
- **원격이 있는 저장소:** `tools`(dev-tools), `memo-board`, `_wt/claude-config`, `~/.claude`(claude-config). `~/.claude`는 main과 같고, 추적 안 하는 `skills/.trash/`만 있다.
- **~/.claude:** projects 1.5 GB(대화 기록과 기억), file-history 142 MB, plugins 27 MB, skills 11 MB, 나머지는 작다. claude-config CI는 `windows-latest`이고, 훅은 Windows를 전제로 한다.

## 옮길 것 / 버릴 것
리눅스 쪽 경로는 `/home/csh/dev/...`이며 이름은 그대로 둔다. 이 PC에서는 아무것도 지우지 않는다. 지우는 일은 M2와 M3가 끝난 뒤 따로 확인받는다.

| 대상 | 처리 |
|---|---|
| `qr-data`(전부) | 옮김. 단 `run/e1-f1b-r0/`은 `run/e1-f1b-r0-win-aborted/`로 이름을 바꿔 보관만 하고 읽지 않는다(정보 차단). |
| `qr-backup` | 옮김(사용자 결정) |
| `auto/code` | `.git` 포함 옮김. `.venv`, `.pytest_cache`, `.ruff_cache`, `.coverage`, `ilorest_logs/`(HP iLO 로그, 이 프로젝트와 무관)는 빼고 옮긴다. `code-t5v`의 계획 파일 2개를 `docs/plans/`에 추적 안 하는 파일로 넣는다. 리눅스에서 `git worktree prune`을 한다. |
| `auto/code-e1` | 리눅스에서 `git worktree add --detach ~/dev/auto/code-e1 3fab4ff`로 새로 만든다. |
| 나머지 작업 트리 23개 | 버림. 모두 main 안에 있어 필요하면 다시 만들 수 있다. `code-c3`(11ea743)와 `code-f1bconfirm`(3ca43de)도 포함한다. |
| `auto/dashboard`, `vault` | `.git` 포함 옮김. `node_modules`, `.venv`, 캐시는 뺀다. |
| `tools`, `memo-board`, `_wt/claude-config` | `.git` 포함 옮김. 캐시와 가상환경은 뺀다. |
| `auto/working`, `work`, `_reports`, `_review`, `docs`, `audit-tmp`, `_eval-dryrun`, `code-brain`, `code-d0`, `code-f1bimpl` | 기록 보관용으로 `~/dev/archive/<이름>.tar.gz`에 넣는다. 작다. |
| `auto/plan`, `auto/report`(junction), `auto/README.md` | junction은 따라가지 않고 리눅스에서 심볼릭 링크로 다시 만든다. README는 복사한다. |
| `qr-*-env` 4개, 모든 `.venv`와 `node_modules` | 버리고 리눅스에서 `uv sync`나 `pnpm install`로 새로 만든다. |
| `.playwright-mcp`, `.ruff_cache`, `_iso_trial`, `_commit_review_proj`, `C:\dev\.claude` | 버림. 시험용 잔여물과 캐시다. |
| `secrets`(2개 파일) | **사용자가 직접** 복사한다. 나는 내용을 읽거나 출력하지 않는다. |
| `~/.claude` | 리눅스 `~/dev/_migrate/claude-home/`에 **보관만** 한다. 지금 `~/.claude`로 켜면 Windows용 훅이 리눅스 Claude Code를 막을 수 있어서, 켜는 일은 M3에서 한다. 포함: git 추적 파일 전체(hooks, rules, skills, agents, settings.json, CLAUDE.md), `projects/`(기억과 대화 기록), `plans/`, `docs/`, `backups/`, `settings.local.json`. 제외: `.credentials.json`(리눅스에서 다시 로그인), `discipline/`과 `state/`(훅 런타임 상태, 읽기 금지), `cache`, `shell-snapshots`, `session-env`, `telemetry`, `debug`, `paste-cache`, `file-history`, `plugins`(다시 설치). |
| Windows 자격 증명 관리자의 토큰(gh 등) | 리눅스에서 사용자가 `gh auth login`으로 다시 등록한다. |

## 단계
- [x] 1. 이 계획을 `C:/dev/auto/code/docs/plans/2026-12-20-migrate-linux.md`에 저장한다(`in-progress`).
- [x] 2. **사용자 실행(sudo):** 리눅스에서 아래를 실행한다. 이어서 내가 uv를 사용자 영역에 설치한다(`curl -LsSf https://astral.sh/uv/install.sh | sh`, sudo 없이).
  ```
  sudo dnf install -y git gh nodejs zstd sqlite
  ```
- [x] 3. 전송 속도 측정: 1 GB 시험 전송(`tar | ssh tar -x`)을 하고, 전체 예상 시간을 보고한다.
- [x] 4. 작은 것부터 옮긴다: code(제외 규칙 적용), dashboard, vault, tools, memo-board, `_wt/claude-config`, 보관 tar.gz들, `~/.claude` 보관본.
  - 확인: 각 저장소에서 `git fsck --no-dangling`, `git status`, HEAD가 Windows와 같은지.
- [x] 5. qr-data를 옮긴다(E1 폴더는 이름을 바꿔서). 그다음 qr-backup을 옮긴다.
  - 전송은 tar 스트림으로 하고, 끊기면 다시 시작할 수 있도록 하위 폴더 단위로 나눈다.
  - 수집기가 이 PC에서 계속 쓰고 있으므로 이 복사본은 시점 사본이다. 최종 차이분은 M2 전환 때 맞춘다.
- [x] 6. 무결성 검사:
  - 폴더별 파일 수와 바이트 합계를 양쪽에서 비교한다.
  - `meta/*.db`와 `run/funnel-power-m4v21.setup.json`의 sha256을 비교한다.
  - `catalog.db`와 `research.db`에 `mode=ro`로 `PRAGMA integrity_check`를 한다. validator.db는 열지 않고 sha256만 비교한다.
- [x] 7. 리눅스 환경을 구성한다.
  - `code`에서 `uv sync`를 하고, 게이트를 원문 그대로 실행한다. 메모리 때문에 실패하면 원인을 보고한다(게이트 수정은 금지).
  - `code-e1` 작업 트리를 만들고 `uv sync`를 한다.
  - `~/dev/auto/plan`과 `report` 심볼릭 링크를 만든다.
- [x] 8. E1 플랫폼 변경을 결과 전에 기록한다(문서만, main).
  - decisions.md에 "ADR-083 보강 5: E1 실행 환경 변경"을 쓴다.
    - Windows 실행은 118행에서 중단했고, 행은 읽지 않고 보관한다.
    - 리눅스에서 같은 커밋 `3fab4ff`, 같은 씨앗(71/71/72), 같은 설계로 처음부터 다시 돌린다.
    - 플랫폼 차이로 수치의 끝자리가 다를 수 있다(CI 기록).
  - operations §28에 리눅스 실행 명령(`--root /home/csh/dev/qr-data`)을 적는다.
  - `docs/environment.md`, progress, CLAUDE.md 지도에 한 줄씩 적는다.
  - 커밋 → push → CI. 리눅스 main도 pull한다.
- [ ] 9. P2b의 실행 위치를 리눅스로 바꾼 개정본을 다시 제시하고 승인받는다. P2b의 데이터 범위가 `C:/dev/qr-data`이기 때문이다. 승인 뒤 리눅스에서 `--check-only`를 하고 E1 1단계를 시작한다. 측정은 P2b가 맡는다.
- [x] 10. M2(수집기 이식과 전환)와 M3(claude-config 리눅스 이식, 그 저장소에서) 계획 초안을 쓰고 보고한다. 이 계획을 닫는다(`status: done`) → 커밋 → push → CI.

## 변경 범위
- C:/dev/auto/code/docs/plans/2026-12-20-migrate-linux.md
- C:/dev/auto/code/docs/decisions.md
- C:/dev/auto/code/docs/operations.md
- C:/dev/auto/code/docs/environment.md
- C:/dev/auto/code/docs/progress.md
- C:/dev/auto/code/CLAUDE.md

코드와 테스트는 바꾸지 않는다. 이 PC의 `C:\dev` 아래와 `~/.claude`에는 아무것도 쓰지 않고 지우지도 않는다. 전송은 읽기만 한다.

## 데이터 변경 범위
- 리눅스 `csh@192.168.200.145:/home/csh/dev/**`: 복사본, 보관 tar.gz, 가상환경, 작업 트리, `_migrate/claude-home`.
- 리눅스 `~/.local/bin`: uv 설치.
- 리눅스 `~/.claude`, systemd, `/etc`: 건드리지 않는다(M2, M3).

## 멈춤 조건
- 무결성 불일치(바이트, sha, integrity_check).
- 게이트 실패.
- 디스크 여유가 20 GB 아래로 내려감.
- 같은 전송이 2번 실패.
- 비밀 파일이나 자격 증명에 닿아야 하는 일. 이런 일은 사용자에게 넘긴다.

## 리스크
- **리눅스가 느리다.** RAM이 절반이고 CPU가 4코어다. E1이 1.5~2배 걸릴 수 있다(미확인). 게이트 `-n 4`와 수집기를 함께 돌리면 메모리가 빠듯하다.
- **이 PC가 계속 기준 장비로 남는다.** M2와 M3 전까지 수집과 Claude 훅은 이 PC에 있다. 리눅스 데이터는 전송 시점 사본이다.
- **디스크.** 리눅스 사용량은 약 151 GB, 여유는 약 79 GB 남는다. 백업이 같은 디스크에 있어 디스크 고장에는 대비가 안 된다. 이 PC의 원본이 남아 있는 동안만 이중화된다.
- **E1 재시작.** 결과를 보기 전의 재시작이고 설계와 씨앗이 같다. 그래도 문서로 남겨 사후 선택 의심을 막는다(8단계).

## 검증
- 저장소마다 HEAD와 `git fsck`가 일치한다.
- 데이터 폴더별 파일 수, 바이트, sha256이 일치한다.
- 리눅스에서 게이트가 통과한다(통과·실패 수, 커버리지).
- 리눅스에서 E1 `--check-only`가 exit 0이다.
- 문서 커밋의 CI run id.

## 진행 기록
- 2026-12-20: 8단계 = cd6f3a9(ADR-083 보강 5). 10단계: M3는 claude-config 저장소의 linux-port 계획으로 끝났고(main 29cfbbc, CI 50591198557), M2는 `2026-12-20-migrate-m2.md`가 이어받는다. 9단계(P2b를 리눅스 기준으로 다시 제시)는 사용자 결정(2026-12-20)으로 M2 뒤 3단계 E1 재등록 계획이 이어받는다. 이 계획은 여기서 닫는다.
