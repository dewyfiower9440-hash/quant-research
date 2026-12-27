#!/usr/bin/env bash
# Copies the unit files of deploy/systemd into the user's systemd folder (~/.config/systemd/user) and reloads
# the user manager. Starts and enables nothing: that is a separate, deliberate step (docs/operations.md).
# Also creates the folders the units write into (<data root>/logs, <data root>/run/weekly-review). --expect-paper
# writes <data root>/run/paper.expected, which makes the monitor watch the paper heartbeat from then on (the Windows
# task script did this at registration); pass it when the paper unit is about to be started.
# Dry run by default: prints what it would copy. --apply copies. Run it as the user the jobs run as (csh); from
# root: runuser -u csh -- env XDG_RUNTIME_DIR=/run/user/$(id -u csh) tools/install_systemd_units.sh --apply
set -euo pipefail

usage() { echo "usage: $0 [--target DIR] [--data-root DIR] [--expect-paper] [--apply]" >&2; exit 2; }
source_dir=$(cd "$(dirname "$0")/../deploy/systemd" && pwd)
target="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
data_root=${DATA_ROOT:-$HOME/dev/qr-data}
apply=0
expect_paper=0
while [[ $# -gt 0 ]]; do
    case $1 in
        --target) target=$2; shift 2 ;;
        --data-root) data_root=$2; shift 2 ;;
        --apply) apply=1; shift ;;
        --expect-paper) expect_paper=1; shift ;;
        *) usage ;;
    esac
done

units=()
for f in "$source_dir"/qr-*.service "$source_dir"/qr-*.timer; do units+=("$f"); done
for f in "${units[@]}"; do
    name=$(basename "$f")
    if [[ -e $target/$name ]] && cmp -s "$f" "$target/$name"; then state=same
    elif [[ -e $target/$name ]]; then state=changed
    else state=new; fi
    echo "$state $target/$name"
done
echo "folders: $data_root/logs $data_root/run/weekly-review"
if [[ $expect_paper -eq 1 ]]; then echo "marker: $data_root/run/paper.expected (the monitor then watches the paper heartbeat)"; fi
if [[ $apply -eq 0 ]]; then
    echo "dry run: nothing copied (--apply copies and runs systemctl --user daemon-reload)"
    exit 0
fi
mkdir -p "$target" "$data_root/logs" "$data_root/run/weekly-review"
install -m 0644 "${units[@]}" "$target/"
if [[ $expect_paper -eq 1 ]]; then printf "%s\n" "installed qr-paper.service" > "$data_root/run/paper.expected"; fi
systemctl --user daemon-reload
echo "installed ${#units[@]} units into $target; nothing enabled or started"
