"""Weekly self-review report into a read-only Obsidian copy folder (user decision D-36).

    uv run python tools/brain_weekly_report.py --run C:/dev/qr-data/run --out "<obsidian vault>/quant-research" \
        [--direction-share-min 0.3] [--target funnel-power-3.jsonl=960 ...] [--complete funnel-power-3.jsonl ...]

Reads campaign state files and measurement state files of the run folder (read-only) and writes ONE markdown file
into --out. Measurement pass counts are never read; a run is shown as complete only when listed with --complete
AND it has reached its --target. No research.db writes, no holdout data.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from quant_research.brain.failure_types import ExtraEvidence, classify_batch
from quant_research.brain.review_report import (
    CampaignView,
    MeasurementView,
    build_report,
    primary_counts,
    recurring,
    write_copy,
)


def iso_week(t: datetime) -> str:
    y, w, _ = t.isocalendar()
    return f"{y}-W{w:02d}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--direction-share-min", type=float, required=True)
    ap.add_argument("--target", action="append", default=[], help="file=batches")
    ap.add_argument("--complete", action="append", default=[])
    a = ap.parse_args()
    run = Path(a.run)
    now = datetime.now(UTC)
    week, last = iso_week(now), now.timestamp() - 7 * 86400
    campaigns: list[CampaignView] = []
    this_types: Counter[str] = Counter()
    for f in sorted(run.glob("campaign-c*.json")):
        raw = cast(Mapping[str, object], json.loads(f.read_text(encoding="utf-8")))
        state = cast(Mapping[str, object], raw.get("state", raw))
        hist = cast(list[Mapping[str, object]], state.get("history", []))
        findings = [
            classify_batch(
                str(h.get("cause")),
                cast(Mapping[str, object], h.get("summary", {})),
                ExtraEvidence(),
                direction_share_min=a.direction_share_min,
            )
            for h in hist
        ]
        fine = primary_counts(findings)
        this_types.update(fine)
        causes = Counter(str(h.get("cause")) for h in hist)
        campaigns.append(
            CampaignView(
                f.stem,
                len(hist),
                len(cast(list[object], state.get("candidates", []))),
                dict(causes.most_common()),
                fine,
            )
        )
    targets = {k: int(v) for k, v in (t.split("=", 1) for t in a.target)}
    measurements: list[MeasurementView] = []
    for f in sorted(run.glob("funnel-power*.jsonl")):
        rows = fails = 0
        secs = 0.0
        for line in f.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            rows += 1
            r = cast(Mapping[str, object], json.loads(line))
            fails += 1 if r.get("error") else 0
            s = r.get("seconds")
            secs += float(s) if isinstance(s, int | float) else 0.0
        tgt = targets.get(f.name)
        complete = f.name in a.complete and tgt is not None and rows >= tgt
        report = f.with_suffix(".md")
        measurements.append(
            MeasurementView(
                f.name,
                rows,
                tgt,
                fails,
                secs / rows if rows else None,
                complete,
                str(report) if report.exists() else None,
            )
        )
    prev = Path(a.out) / f"{iso_week(datetime.fromtimestamp(last, UTC))}-research-review.json"
    last_types = cast(dict[str, int], json.loads(prev.read_text(encoding="utf-8"))) if prev.exists() else {}
    text = build_report(
        week=week,
        campaigns=campaigns,
        measurements=measurements,
        recurring_types=recurring(dict(this_types), last_types),
    )
    p = write_copy(text, Path(a.out), week=week)
    (Path(a.out) / f"{week}-research-review.json").write_text(json.dumps(dict(this_types)), encoding="utf-8")
    print(p)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
