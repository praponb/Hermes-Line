"""Plain-text triage brief for LINE (LINE renders no markdown)."""

from __future__ import annotations

from dataclasses import dataclass, field

from finops.rules import (
    BATCH_FAILED,
    BATCH_HIGH_COST,
    BATCH_LONG_RUNNING,
    DATAPROC_NO_IDLE_TTL,
    IDLE_TIMEOUT,
    OFF_HOURS,
    OVERSIZED_DEV,
    ComputeFlag,
    StorageFlag,
)
from finops.trends import Trend

MAX_CHARS = 4500  # LINE text messages cap at 5,000 characters


@dataclass
class Note:
    level: str  # "warn" | "info"
    target: str
    message: str


@dataclass
class ReportInput:
    environment: str
    host: str
    run_id: str
    run_time_local: str
    clusters_checked: int
    tables_checked: int
    compute: list[ComputeFlag]
    storage: list[StorageFlag]
    trend: Trend
    notes: list[Note] = field(default_factory=list)


def _usd(v: float) -> str:
    return f"${v:,.2f}"


def _platform_tag(platform: str) -> str:
    return {
        "dataproc": "Dataproc",
        "dataproc-serverless": "Serverless Spark",
        "gce": "GCE",
    }.get(platform, platform)


def _compute_line(f: ComputeFlag) -> str:
    parts = [f"{f.cluster_name} ({_platform_tag(f.platform)})"]
    if f.single_node:
        parts.append(f"Single-Node ({f.driver_cores} vCPU)" if f.driver_cores else "Single-Node")
    state = f.state
    if f.state in {"RUNNING", "RESIZING", "UPDATING", "PENDING"} and f.runtime_hours:
        state += f" (up {f.runtime_hours:.1f}h)"
    parts.append(state)
    labels = {
        DATAPROC_NO_IDLE_TTL: "No idle-delete TTL",
        IDLE_TIMEOUT: "Idle timeout",
        OVERSIZED_DEV: "Oversized instance",
        OFF_HOURS: f"Off-hours {f.off_hours_24h:.1f}h/24h",
        BATCH_FAILED: "Batch failed",
        BATCH_LONG_RUNNING: f"Long running ({f.runtime_hours:.1f}h)",
        BATCH_HIGH_COST: "High batch cost",
    }
    parts.append(", ".join(labels.get(v, v) for v in f.violations))
    if f.est_daily_waste_usd:
        parts.append(f"Est. waste ~{_usd(f.est_daily_waste_usd)}")
    if f.alert and f.state == "RUNNING":
        parts.append("Action: terminate / add idle TTL")
    return f"{'🔴' if f.alert else '•'} " + " | ".join(parts)


def _storage_lines(f: StorageFlag) -> list[str]:
    parts = [f.table, f.recommended_action]
    if f.resource_kind == "gcs":
        parts.append("0 lifecycle rules")
        if f.details:
            parts.append(f.details)
    else:
        if f.size_gb:
            parts.append(f"{f.size_gb:,.2f} GB ({f.file_count:,} rows)")
        if f.stale_snapshots_count:
            parts.append(f"unmodified {f.stale_snapshots_count}d")
        if f.details:
            parts.append(f.details)
    lines = [f"{'🔴' if f.alert else '•'} " + " | ".join(parts)]
    lines += [f"   ↳ {cmd}" for cmd in f.remediation]
    return lines


def _trend_lines(r: ReportInput) -> list[str]:
    t = r.trend
    line = f"• Est. daily waste: {_usd(t.current_usd)}"
    if t.pct_change is not None:
        arrow = "▲" if t.pct_change > 0 else ("▼" if t.pct_change < 0 else "■")
        line += f" ({arrow} {t.pct_change:+.0f}% vs {t.baseline_runs}-run 7-day avg {_usd(t.baseline_usd)})"
    elif t.baseline_runs:
        line += f" (7-day avg {_usd(t.baseline_usd or 0)})"
    else:
        line += " (no 7-day baseline yet)"
    lines = [line]
    if t.runaway:
        lines.append(f"🔴 Cost runaway: above {t.runaway_ratio:.0%} of the 7-day baseline")
    if t.over_budget:
        lines.append(f"🔴 Daily waste above the {_usd(t.budget_usd)}/day alert threshold")
    lines.append(f"• Run ID: {r.run_id}")
    return lines


def _note_lines(r: ReportInput) -> list[str]:
    icon = {"warn": "⚠️", "info": "ℹ️"}
    return [f"{icon.get(n.level, '•')} {n.target}: {n.message}" for n in r.notes]


def has_alert(r: ReportInput) -> bool:
    return (
        any(f.alert for f in r.compute)
        or any(f.alert for f in r.storage)
        or r.trend.runaway
        or r.trend.over_budget
    )


def render(r: ReportInput) -> str:
    if not r.compute and not r.storage and not r.trend.runaway and not r.trend.over_budget:
        lines = [
            f"✅ GCP Lakehouse FinOps audit: all clear ({r.environment}, "
            f"{r.clusters_checked} compute / {r.tables_checked} storage checked, {r.run_id})"
        ]
        return "\n".join(lines + _note_lines(r))

    limit = max(len(r.compute), len(r.storage))
    while True:
        text = _render_full(r, limit)
        if len(text) <= MAX_CHARS or limit == 0:
            return text[:MAX_CHARS]
        limit -= 1


def _render_full(r: ReportInput, limit: int) -> str:
    icon = "🚨" if has_alert(r) else "⚠️"
    lines = [
        f"{icon} GCP Lakehouse FinOps & Storage Hygiene Audit",
        f"Host: {r.host} | {r.run_time_local} | Environment: {r.environment}",
    ]
    if r.compute:
        lines += ["", f"Compute inefficiencies ({len(r.compute)} of {r.clusters_checked} resources)"]
        ranked = sorted(r.compute, key=lambda f: (not f.alert, -f.est_daily_waste_usd))
        lines += [_compute_line(f) for f in ranked[:limit]]
        if len(ranked) > limit:
            lines.append(f"… +{len(ranked) - limit} more in DB")
    if r.storage:
        lines += ["", f"Storage hygiene ({len(r.storage)} of {r.tables_checked} resources)"]
        ranked = sorted(r.storage, key=lambda f: (not f.alert, -f.size_gb, f.table))
        for f in ranked[:limit]:
            lines += _storage_lines(f)
        if len(ranked) > limit:
            lines.append(f"… +{len(ranked) - limit} more in DB")
    lines += ["", "FinOps trend"] + _trend_lines(r)
    notes = _note_lines(r)
    if notes:
        lines += [""] + notes
    return "\n".join(lines)
