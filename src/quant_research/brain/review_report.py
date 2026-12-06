"""Weekly self-review report (design v3.1 section 8; user decision D-36: research.db / state files are the source,
the Obsidian vault gets a READ-ONLY copy for people, never an input of the AI).

`build_report` is pure (inputs -> markdown). `write_copy` is the only writer: one file into a folder the caller
names. Measurement state files are summarised blinded (batches, failures, seconds) unless the caller marks the
run complete, the same rule as the dashboard (ADR-060 / ADR-062: no pass counts before a run ends).
"""

from __future__ import annotations

import re
import statistics
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from quant_research.brain import balance
from quant_research.brain.absence_ledger import Entry, LedgerDiff
from quant_research.brain.failure_types import Finding
from quant_research.brain.replay import ReplayResult


@dataclass(frozen=True, slots=True)
class CampaignView:
    name: str
    batches: int
    candidates: int
    causes: Mapping[str, int]
    fine_types: Mapping[str, int]  # recurrence of primary fine types (brain.failure_types.recurrence)


@dataclass(frozen=True, slots=True)
class MeasurementView:
    name: str
    batches: int
    target: int | None
    failures: int
    seconds_per_batch: float | None
    complete: bool
    report_path: str | None  # the tool's own report, once the run is complete


@dataclass(frozen=True, slots=True)
class Recurring:
    fine: str
    this_week: int
    last_week: int


def recurring(this_week: Mapping[str, int], last_week: Mapping[str, int]) -> list[Recurring]:
    """Fine types seen in both weeks, most frequent first (the 'same failure again' ledger)."""
    keys = [k for k in this_week if last_week.get(k, 0) > 0]
    keys.sort(key=lambda k: (-this_week[k], k))
    return [Recurring(k, this_week[k], last_week[k]) for k in keys]


def primary_counts(findings_by_batch: Sequence[Sequence[Finding]]) -> dict[str, int]:
    c: Counter[str] = Counter(fs[0].fine for fs in findings_by_batch if fs)
    return dict(c.most_common())


def _table(head: Sequence[str], rows: Sequence[Sequence[object]]) -> list[str]:
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    out += ["| " + " | ".join("-" if v is None else str(v) for v in r) + " |" for r in rows]
    return out


def _unmeasured_balance() -> list[balance.Row]:
    empty = balance.FunnelFacts(None, None, None, None)
    return balance.table(empty, balance.OtherFacts(), {})


def replay_lines(replays: Sequence[tuple[str, ReplayResult]]) -> list[str]:
    """Counterfactual replay summary: one row per replayed batch, then the median selection efficiency."""
    if not replays:
        return ["이번 주 반사실 재생 없음."]
    rows: list[list[object]] = []
    effs: list[float] = []
    for label, r in replays:
        if r.selection_efficiency is not None:
            effs.append(r.selection_efficiency)
        rows.append(
            [
                label,
                r.eligible,
                None if r.pool_best is None else f"{r.pool_best:.3f}",
                None if r.chosen is None else f"{r.chosen:.3f}",
                r.chosen_rank,
                None if r.selection_efficiency is None else f"{r.selection_efficiency:.2f}",
            ]
        )
    out = _table(["배치", "적격 풀", "풀 최고 SR", "고른 spec SR", "고른 순위", "선택 효율"], rows)
    med = statistics.median(effs) if effs else None
    out += [
        "",
        f"선택 효율 중앙값: {'-' if med is None else f'{med:.2f}'} (재생 {len(replays)}건, 값 있는 {len(effs)}건)",
    ]
    return out


def absence_lines(d: LedgerDiff | None) -> list[str]:
    if d is None or not (d.added or d.reopened or d.removed):
        return ["변경 없음."]

    def basis(e: Entry) -> str:
        if e.status == "exhausted":  # ADR-072 decision 3: not an absence; always with its power interval
            lo = "-" if e.power_lower is None else f"{e.power_lower:.0%}"
            hi = "-" if e.power_upper is None else f"{e.power_upper:.0%}"
            return f"z ≥ {e.min_detectable_z:g}, 검정력 [{lo}, {hi}], {e.k_batches}배치 (없음 결론 아님)"
        return f"z ≥ {e.min_detectable_z:g}, 검정력 {e.power:.0%}"

    rows: list[Sequence[object]] = [
        [e.id, "소진" if e.status == "exhausted" else "추가", e.scope, basis(e), e.recorded.isoformat()]
        for e in d.added
    ]
    rows += [[e.id, "재개", e.scope, e.reopen_reason, e.recorded.isoformat()] for e in d.reopened]
    rows += [[i, "사라짐(장부는 줄면 안 됨)", "-", "-", "-"] for i in d.removed]
    return _table(["항목", "변경", "범위", "근거 / 재개 이유", "기록일"], rows)


def build_report(
    *,
    week: str,
    campaigns: Sequence[CampaignView],
    measurements: Sequence[MeasurementView],
    recurring_types: Sequence[Recurring],
    notes: Sequence[str] = (),
    generated: datetime | None = None,
    balance_rows: Sequence[balance.Row] | None = None,
    replays: Sequence[tuple[str, ReplayResult]] = (),
    absence_changes: LedgerDiff | None = None,
) -> str:
    """Section order (design v3.1 section 18: the balance table is always the first table): balance, recurring
    failures, counterfactual replay, absence-ledger changes, campaigns, measurements, notes. Without
    `balance_rows` the table is printed with every value "미측정" rather than left out."""
    when = (generated or datetime.now(UTC)).strftime("%Y-%m-%d %H:%M UTC")
    lines = [
        f"# 연구 복기 {week}",
        "",
        f"> 자동 생성({when}). 사람용 읽기 전용 사본이다.",
        "> 원본은 research.db와 run 폴더이고, AI는 이 문서를 입력으로 쓰지 않는다.",
        "",
        "## 균형표 (§18)",
        "",
        balance.to_markdown(list(balance_rows) if balance_rows is not None else _unmeasured_balance()),
        "",
        "## 되풀이된 실패 (지난주에도 있었던 유형)",
        "",
    ]
    if recurring_types:
        lines += _table(["유형", "이번 주", "지난주"], [[r.fine, r.this_week, r.last_week] for r in recurring_types])
    else:
        lines.append("없음.")
    lines += ["", "## 반사실 재생 요약", "", *replay_lines(replays)]
    lines += ["", "## 없음의 근거 장부 변경분", "", *absence_lines(absence_changes)]
    lines += ["", "## 캠페인", ""]
    if campaigns:
        lines += _table(
            ["캠페인", "배치", "후보", "원인(거친 분류)", "실패 유형(세분, 주 유형)"],
            [
                [
                    c.name,
                    c.batches,
                    c.candidates,
                    ", ".join(f"{k} {v}" for k, v in c.causes.items()) or "-",
                    ", ".join(f"{k} {v}" for k, v in c.fine_types.items()) or "-",
                ]
                for c in campaigns
            ],
        )
    else:
        lines.append("이번 주 캠페인 없음.")
    lines += ["", "## 측정", "결과 미리 보기 금지 규칙에 따라, 끝나지 않은 측정은 배치·실패·시간만 적는다.", ""]
    if measurements:
        lines += _table(
            ["측정", "배치", "실패", "배치당(초)", "상태", "보고서"],
            [
                [
                    m.name,
                    f"{m.batches}/{m.target}" if m.target else m.batches,
                    m.failures,
                    None if m.seconds_per_batch is None else round(m.seconds_per_batch, 1),
                    "완료" if m.complete else ("진행 중" if m.target else "목표 미등록"),
                    m.report_path if m.complete else "-",
                ]
                for m in measurements
            ],
        )
    else:
        lines.append("이번 주 측정 없음.")
    if notes:
        lines += ["", "## 메모", "", *[f"- {n}" for n in notes]]
    lines.append("")
    return "\n".join(lines)


_WEEK_LABEL = re.compile(r"[A-Za-z0-9._-]+")


def write_copy(text: str, dest_dir: Path, *, week: str) -> Path:
    """Write the report into `dest_dir` as `<week>-research-review.md` (overwrites only that file).

    `week` becomes part of a file name, so it must be a plain ASCII label (letters, digits, ".", "_", "-") without
    "..": path separators, drive colons and the characters Windows cannot store (< > " | ? * and control
    characters) are refused before anything is created, so the file never lands outside `dest_dir`."""
    if not _WEEK_LABEL.fullmatch(week) or ".." in week:
        raise ValueError(f"week must be a plain label without path characters, got {week!r}")
    dest_dir.mkdir(parents=True, exist_ok=True)
    p = dest_dir / f"{week}-research-review.md"
    p.write_text(text, encoding="utf-8")
    return p
