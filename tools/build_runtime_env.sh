#!/usr/bin/env bash
# Builds the environment a scheduled job runs in, apart from the project's .venv (v2.5 N01: a dependency added
# to .venv broke the running collectors for 53 hours). The Linux form of tools/build_collector_env.ps1 and of
# the D0 environment steps of docs/d0.md:
#   collector  <projects>/qr-collector-env: dependencies pinned by uv.lock plus an EDITABLE install of the
#              project (the collector code is this checkout's; capture.run takes git_sha from it)
#   d0         <projects>/qr-d0-env: the same dependencies plus a COPY of the project, and _build_sha.txt
#              with the commit it was built from (the D0 part headers read it)
#   paper      <projects>/qr-paper-env: like d0, a COPY of the project with _build_sha.txt (tradepath1; the unit
#              deploy/systemd/qr-paper.service runs from it)
# The new environment is built beside the target (<env>.new) and swapped in at the end; the old one is kept
# as <env>.old until the next build. After the move the console scripts in bin/ point at <env>.new: the units
# run `<env>/bin/python -m ...`, which does not use them. Dry run by default: prints what it would do. --apply builds.
# Run it as the user the jobs run as (csh), with the jobs stopped; it asks that user's systemd manager, so from
# root: runuser -u csh -- env XDG_RUNTIME_DIR=/run/user/$(id -u csh) tools/build_runtime_env.sh ...
# As csh:
#   systemctl --user stop qr-collector-supervisor; tools/build_runtime_env.sh collector --apply
#   systemctl --user stop 'qr-d0-*.timer'; (wait for running qr-d0@ jobs) tools/build_runtime_env.sh d0 --apply
#   systemctl --user stop qr-paper.service; tools/build_runtime_env.sh paper --apply
# A d0 or paper build refuses uncommitted changes under src, pyproject.toml or uv.lock (_build_sha.txt names HEAD).
set -euo pipefail

usage() { echo "usage: $0 collector|d0|paper [--project DIR] [--env-dir DIR] [--data-root DIR] [--apply]" >&2; exit 2; }
[[ $# -ge 1 ]] || usage
kind=$1; shift
[[ $kind == collector || $kind == d0 || $kind == paper ]] || usage
project=$(cd "$(dirname "$0")/.." && pwd)
projects=$(dirname "$(dirname "$project")")  # <projects>/auto/code -> <projects>
env_dir="$projects/qr-$kind-env"
data_root=${DATA_ROOT:-$projects/qr-data}
apply=0
while [[ $# -gt 0 ]]; do
    case $1 in
        --project) project=$2; shift 2 ;;
        --env-dir) env_dir=$2; shift 2 ;;
        --data-root) data_root=$2; shift 2 ;;
        --apply) apply=1; shift ;;
        *) usage ;;
    esac
done
[[ -f $project/uv.lock ]] || { echo "no uv.lock in $project" >&2; exit 2; }

# never swap the environment under a running job: a job holds its lock (collector: an flock on run/<role>.lock,
# D0: <root>/d0/_state/locks/<job>.lock while it runs), and an active unit may start one at any moment
refuse_running() {
    local held=() stale=() lock role pid units pattern
    if [[ $kind == collector ]]; then
        for role in supervisor rest ws; do
            lock="$data_root/run/$role.lock"
            if [[ -e $lock ]] && ! flock -n "$lock" true; then held+=("$role"); fi
        done
        pattern='qr-collector-supervisor.service'
    elif [[ $kind == paper ]]; then
        lock="$data_root/run/paper.lock"  # the paper process's instance lock (paper/run.py)
        if [[ -e $lock ]] && ! flock -n "$lock" true; then held+=("paper"); fi
        pattern='qr-paper.service'
    else
        # a D0 lock holds "<ns> <pid>"; a crashed or killed run leaves it behind (the next run takes it over)
        for lock in "$data_root"/d0/_state/locks/*.lock; do
            [[ -e $lock ]] || continue
            pid=$(awk 'NR == 1 {print $2}' "$lock")
            if [[ $pid =~ ^[0-9]+$ ]] && kill -0 "$pid" 2>/dev/null; then
                held+=("$(basename "$lock" .lock)")
            else
                stale+=("$lock")
            fi
        done
        pattern='qr-d0-*.timer'
    fi
    # an active unit may start a job at any moment; a manager that cannot be asked is a refusal, not a pass
    if ! units=$(systemctl --user list-units --state=active --no-legend --plain "$pattern" 2>&1); then
        echo "refused: cannot ask the user manager: $units" >&2
        echo "  run as the job user with its runtime dir:" >&2
        echo "  runuser -u csh -- env XDG_RUNTIME_DIR=/run/user/\$(id -u csh) $0 $kind ..." >&2
        exit 3
    fi
    while read -r unit _; do
        if [[ -n $unit ]]; then held+=("$unit"); fi
    done <<< "$units"
    if [[ ${#stale[@]} -gt 0 ]]; then
        echo "refused: stale D0 locks of runs that are gone (remove them after checking): ${stale[*]}" >&2
        exit 3
    fi
    if [[ ${#held[@]} -gt 0 ]]; then
        echo "refused: running or locked jobs or active units (${held[*]}); stop them first:" >&2
        if [[ $kind == collector ]]; then
            echo "  systemctl --user stop qr-collector-supervisor.service" >&2
        elif [[ $kind == paper ]]; then
            echo "  systemctl --user stop qr-paper.service" >&2
        else
            echo "  systemctl --user stop 'qr-d0-*.timer'  (then wait for running qr-d0@ jobs)" >&2
        fi
        exit 3
    fi
}
refuse_running

new="$env_dir.new"
if [[ $apply -eq 0 ]]; then
    sha=$(git -C "$project" rev-parse HEAD 2>/dev/null || echo unknown)
    echo "kind=$kind project=$project env=$env_dir commit=$sha apply=0"
    echo "dry run: would build $new (python 3.13, uv.lock without dev tools, the project $([[ $kind == collector ]] && echo editable || echo copied)) and swap it in"
    exit 0
fi
sha=$(git -C "$project" rev-parse HEAD)
echo "kind=$kind project=$project env=$env_dir commit=$sha apply=1"
if [[ $kind != collector ]]; then
    # a copied install takes the working tree while _build_sha.txt names HEAD: they must be the same code
    dirty=$(git -C "$project" status --porcelain -- src pyproject.toml uv.lock)
    if [[ -n $dirty ]]; then
        echo "refused: uncommitted changes under src, pyproject.toml or uv.lock (commit them first):" >&2
        echo "$dirty" >&2
        exit 3
    fi
fi
uv=$(command -v uv || true)
[[ -n $uv ]] || { echo "uv not found on PATH" >&2; exit 2; }

rm -rf "$new"
req=$(mktemp)
trap 'rm -f "$req"' EXIT
"$uv" venv --quiet "$new" --python 3.13
"$uv" export --quiet --project "$project" --frozen --no-dev --no-hashes --no-emit-project --output-file "$req"
"$uv" pip install --quiet --python "$new/bin/python" --requirement "$req"
if [[ $kind == collector ]]; then
    "$uv" pip install --quiet --python "$new/bin/python" --no-deps --editable "$project"
else
    "$uv" pip install --quiet --python "$new/bin/python" --no-deps "$project"
    printf '%s\n' "$sha" > "$new/_build_sha.txt"
fi
"$new/bin/python" -c "import quant_research.capture.run, quant_research.d0.cli, quant_research.paper.run"
refuse_running  # again: a unit may have been started during the build
rm -rf "$env_dir.old"
if [[ -e $env_dir ]]; then mv "$env_dir" "$env_dir.old"; fi
mv "$new" "$env_dir"
echo "built $env_dir from $sha"
