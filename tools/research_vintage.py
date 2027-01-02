"""Pin the file versions research reads (task `vintage`, ADR-097; runbook docs/operations.md §53).

    uv run python tools/research_vintage.py --root /home/csh/dev/qr-data            # dry run: counts only
    uv run python tools/research_vintage.py --root /home/csh/dev/qr-data --write    # pin the months that are ready

Sources written by `bulk.external.write_monthly` stamp a file version with the fetch time and revise old days.
`<root>/run/research-vintage.json` pins one version per (dataset, symbol, month): `data.lake.bulk_files` gives a
reader that version for good, and the newest one of a month that is not pinned. This tool pins a month once the
fetch log (`run/external-fetched.json`) says it is whole and settled (`bulk.external.pin_eligible`), at the newest
version of that moment. The record only grows: a pinned file that is gone or has other bytes is exit 3 and nothing
is written. It reads file names, sizes and bytes and the fetch log; it never reads a value. Run as csh.
Exit 0 = nothing wrong, 3 = a problem (printed under `problems`)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from pathlib import Path

from quant_research.bulk.external import pin_eligible, read_fetch_log
from quant_research.data.vintage import RECORD_NAME, Entry, plan_pins, read_record, render_record
from quant_research.errors import AppError


def _counts(entries: list[Entry]) -> dict[str, int]:
    return dict(sorted(Counter(e.dataset for e in entries).items()))


def run(root: Path, *, write: bool) -> tuple[dict[str, object], int]:
    """(the summary, exit code). Nothing is written without `write`, or with any problem."""
    recorded = read_record(root)
    fetched = read_fetch_log(root / "run" / "external-fetched.json")
    plan = plan_pins(root, recorded, lambda dataset, symbol, month: pin_eligible(fetched, dataset, symbol, month))
    path = root / "run" / RECORD_NAME
    out: dict[str, object] = {
        "record": str(path),
        "pinned_before": len(recorded),
        "added": len(plan.added),
        "added_by_dataset": _counts(plan.added),
        "waiting": len(plan.waiting),
        "waiting_by_dataset": _counts(plan.waiting),
        "written": False,
        "problems": plan.problems[:20],
        "problem_count": len(plan.problems),
    }
    if plan.problems:
        return out, 3
    if write and plan.added:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_text(render_record(plan.record), encoding="utf-8")
        os.replace(tmp, path)  # whole or not at all: a reader never sees half a record
        out["written"] = True
    return out, 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", type=Path, required=True, help="the data root (never a default)")
    ap.add_argument("--write", action="store_true", help="pin the months that are ready (default: dry run)")
    a = ap.parse_args()
    try:
        out, code = run(a.root, write=a.write)
    except (AppError, OSError) as e:
        print(json.dumps({"problems": [f"{type(e).__name__}: {e}"]}, ensure_ascii=False))
        return 3
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return code


if __name__ == "__main__":
    sys.exit(main())
