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
import shutil
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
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


def precheck_calibration(
    run: Path,
    *,
    n_bins: int | None,
    min_count: int | None,
    max_ece_pp: float | None,
    min_dense_share: float | None,
) -> str:
    """The calibration of the registered T5 pre-check predictions (ADR-073 :1117, ADR-075; audit §2d-6): the
    points of every `precheck-*.json` record (trial records are `trial-precheck-*`, never read), one curve per kind
    (eligibility and R0 live on different scales). The curve's numbers are arguments with no default (brain rule):
    without them the section lists the points only. An unreadable record is an error, never skipped."""
    from quant_research.brain.calibration_curve import calibrate, points_of_precheck, points_of_prechecks, to_markdown

    records: list[Mapping[str, object]] = []
    for f in sorted(run.glob("precheck-*.json")):
        try:
            record = cast(Mapping[str, object], json.loads(f.read_text(encoding="utf-8")))
            points_of_precheck(record)  # each record is checked on its own (a bad one is named)
        except (ValueError, OSError) as e:
            raise ValueError(f"unreadable pre-check record {f.name}: {e}") from e
        records.append(record)
    # c3fix2 (ADR-080 addendum 2): a re-run replaces the record it repeats (judged before funding_rule 2)
    points, superseded = points_of_prechecks(records)
    sources = sorted({p.precheck_id for p in points})
    lines = ["## 사전 점검 예측의 보정 (ADR-075)", "", f"- 기록: {', '.join(sources) or '없음'}, 예측 {len(points)}개"]
    lines += [f"- {old}: superseded_by {new} (재실행만 센다)" for old, new in sorted(superseded.items())]
    numbers = (n_bins, min_count, max_ece_pp, min_dense_share)
    if any(x is None for x in numbers):
        lines.append("- 보정 곡선 수치(구간 수, 최소 표본, ECE 상한, 조밀 비율): 인자 없음 (미등록 수치), 점만 센다")
        return "\n".join(lines) + "\n"
    for kind in ("eligible", "r0"):
        mine = [p.prediction for p in points if p.kind == kind]
        lines += ["", f"### {kind}: 예측 {len(mine)}개", ""]
        lines.append(
            to_markdown(
                calibrate(
                    mine,
                    n_bins=int(cast(int, n_bins)),
                    min_count=int(cast(int, min_count)),
                    max_ece_pp=float(cast(float, max_ece_pp)),
                    min_dense_share=float(cast(float, min_dense_share)),
                )
            )
        )
    return "\n".join(lines) + "\n"


def cause_label(entry: Mapping[str, object]) -> str:
    """A batch's cause in the cause distribution; a below_bar batch with its sub-reason (P1a), so that no_cross
    (the cross run never happened) stands apart from the batches a cross run judged. Entries saved before the
    `below_bar_reason` key existed are read from their summary (`search.campaign.recorded_reason`)."""
    from quant_research.search.campaign import recorded_reason

    reason = recorded_reason(entry)
    return str(entry.get("cause")) if reason is None else f"{entry.get('cause')}({reason})"


MIN_FREE_BYTES = 50 * 10**9  # c3reg (user decision 2026-12-11): warn below 50 GB free on the backups' drive


def backup_section(backups: Sequence[tuple[str, int]], free_bytes: int) -> str:
    """The research.db backups (H6, user decision 2026-12-11): count, total size and the drive's free space, with a
    warning under `MIN_FREE_BYTES`. Nothing is ever deleted automatically (the k2 backup is kept for good)."""
    total = sum(size for _name, size in backups)
    lines = ["## research.db 백업", ""]
    lines.append(f"- 파일 {len(backups)}개, 합계 {total / 10**9:.2f} GB, 드라이브 여유 {free_bytes / 10**9:.1f} GB")
    if backups:
        lines.append(f"- 최신: {max(name for name, _size in backups)}")
    if free_bytes < MIN_FREE_BYTES:
        free, floor = free_bytes / 10**9, MIN_FREE_BYTES / 10**9
        lines.append(f"- **경고: 여유 공간 {free:.1f} GB < {floor:.0f} GB** (자동 삭제 없음)")
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--direction-share-min", type=float, required=True)
    ap.add_argument("--target", action="append", default=[], help="file=batches")
    ap.add_argument("--complete", action="append", default=[])
    # the calibration curve of the pre-check predictions (c3prep, audit §2d-6): no defaults (brain rule)
    ap.add_argument("--calibration-bins", type=int, default=None)
    ap.add_argument("--calibration-min-count", type=int, default=None)
    ap.add_argument("--calibration-max-ece-pp", type=float, default=None)
    ap.add_argument("--calibration-min-dense-share", type=float, default=None)
    # c3reg (H7): the weekly task runs under pythonw, which has no console: its output and tracebacks go here
    ap.add_argument("--log-file", type=Path, default=None, help="append stdout and stderr here (pythonw has none)")
    ap.add_argument("--backups", type=Path, default=None, help="H6: show research-*.db backups and the free space")
    a = ap.parse_args()
    if a.log_file is not None:
        a.log_file.parent.mkdir(parents=True, exist_ok=True)
        sink = a.log_file.open("a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = sink
        print(json.dumps({"start": datetime.now(UTC).isoformat(timespec="seconds")}))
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
        causes = Counter(cause_label(h) for h in hist)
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
    if a.backups is not None:
        found = sorted((p.name, p.stat().st_size) for p in a.backups.glob("research-*.db"))
        text += "\n" + backup_section(found, shutil.disk_usage(a.backups).free)
    text += "\n" + precheck_calibration(
        run,
        n_bins=a.calibration_bins,
        min_count=a.calibration_min_count,
        max_ece_pp=a.calibration_max_ece_pp,
        min_dense_share=a.calibration_min_dense_share,
    )
    p = write_copy(text, Path(a.out), week=week)
    (Path(a.out) / f"{week}-research-review.json").write_text(json.dumps(dict(this_types)), encoding="utf-8")
    print(p)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
