"""GCP Lakehouse compute (Module A) and storage (Module B) audit rules.

Inputs are the normalized JSON records written by scripts/audit_compute.sh
(Dataproc clusters, Dataproc Serverless Spark batches, Compute Engine VMs) and
scripts/audit_storage.sh (BigQuery tables, Cloud Storage buckets).
All rules are pure functions of (record, now, config).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from finops.config import Config

MB = 1024 * 1024
GB = 1024 * MB

# Compute violations
DATAPROC_NO_IDLE_TTL = "DATAPROC_NO_IDLE_TTL"
IDLE_TIMEOUT = "IDLE_TIMEOUT"
OVERSIZED_DEV = "OVERSIZED_DEV"
OFF_HOURS = "OFF_HOURS"
BATCH_FAILED = "BATCH_FAILED"
BATCH_LONG_RUNNING = "BATCH_LONG_RUNNING"
BATCH_HIGH_COST = "BATCH_HIGH_COST"

# Storage violations
BQ_UNPARTITIONED = "BQ_UNPARTITIONED"
BQ_UNCLUSTERED = "BQ_UNCLUSTERED"
BQ_STALE_TABLE = "BQ_STALE_TABLE"
GCS_NO_LIFECYCLE = "GCS_NO_LIFECYCLE"
GCS_VERSIONING_NO_LIFECYCLE = "GCS_VERSIONING_NO_LIFECYCLE"

RUNNING_STATES = {"RUNNING", "UPDATING", "RESIZING", "PENDING", "CREATING"}


@dataclass
class ComputeFlag:
    platform: str  # "dataproc" | "dataproc-serverless" | "gce"
    cluster_id: str
    cluster_name: str
    state: str
    violations: list[str]
    alert: bool
    hourly_rate_usd: float
    runtime_hours: float
    idle_hours: float
    idle_is_activity_based: bool
    off_hours_24h: float
    driver_cores: int | None
    single_node: bool
    est_daily_waste_usd: float


@dataclass
class StorageFlag:
    table: str
    file_count: int  # BQ row count or GCS lifecycle rule count
    size_gb: float
    avg_file_size_mb: float
    stale_snapshots_count: int  # days stale for BQ tables, 0 for GCS buckets
    reclaimable_space_gb: float
    recommended_action: str
    alert: bool
    remediation: list[str] = field(default_factory=list)
    resource_kind: str = "bigquery"  # "bigquery" | "gcs"
    details: str = ""


@dataclass
class ComputeInventory:
    platform: str  # "dataproc" | "dataproc-serverless" | "gce"
    resource_type: str  # "cluster" | "batch" | "vm"
    resource_id: str
    resource_name: str
    state: str
    size_label: str
    auto_stop_mins: int | None
    status: str  # "HEALTHY" | "FLAGGED" | "ALERT"
    violations: list[str] = field(default_factory=list)


@dataclass
class TableInventory:
    table: str
    file_count: int  # BQ rows or GCS lifecycle rule count
    size_gb: float
    avg_file_size_mb: float
    stale_snapshots_count: int
    reclaimable_space_gb: float
    status: str  # "HEALTHY" | action
    last_commit_utc: str | None = None
    resource_kind: str = "bigquery"  # "bigquery" | "gcs"
    details: str = ""


# ---------------------------------------------------------------- helpers


def _ms_to_dt(ms) -> datetime | None:
    if not ms:
        return None
    return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc)


def _iso_to_dt(s) -> datetime | None:
    if not s:
        return None
    dt = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _hours(delta: timedelta) -> float:
    return max(delta.total_seconds() / 3600, 0.0)


def off_hours_overlap(start: datetime, now: datetime, cfg: Config, window_hours: float = 24) -> float:
    """Hours of [start, now] (clipped to the last `window_hours`) outside local business hours."""
    t = cfg.thresholds
    begin = max(start, now - timedelta(hours=window_hours))
    step = timedelta(minutes=5)
    total = timedelta()
    cur = begin
    while cur < now:
        nxt = min(cur + step, now)
        local_hour = cur.astimezone(cfg.tz).hour
        if not (t.business_hours_start <= local_hour < t.business_hours_end):
            total += nxt - cur
        cur = nxt
    return _hours(total)


def machine_cores(machine_type: str | None) -> int | None:
    """vCPUs from a GCE machine type such as 'n2-highmem-16' (custom types: 'n2-custom-16-65536')."""
    if not machine_type:
        return None
    m = re.search(r"-(?:custom-)?(\d+)(?:-\d+)?$", machine_type)
    return int(m.group(1)) if m else None


def _ttl_to_mins(ttl: str | None) -> int | None:
    if not ttl:
        return None
    m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*s\s*$", str(ttl))
    return round(float(m.group(1)) / 60) if m else None


def _batch_metrics(r: dict, now: datetime, cfg: Config) -> tuple[bool, float, float, float]:
    """Return (in_window, runtime_hours, dcu_hours, est_cost_usd) for a Dataproc Serverless batch."""
    state = (r.get("state") or "UNKNOWN").upper()
    created = _iso_to_dt(r.get("create_time"))
    ended = _iso_to_dt(r.get("state_time"))
    running = state in RUNNING_STATES
    cutoff = now - timedelta(hours=cfg.gcp.batch_lookback_hours)
    in_window = running or (created is not None and created >= cutoff)
    if created is None:
        runtime_hours = 0.0
    elif running or ended is None:
        runtime_hours = _hours(now - created)
    else:
        runtime_hours = _hours(ended - created)
    dcu_hours = float(r.get("milli_dcu_seconds") or 0) / 1000.0 / 3600.0
    shuffle_gb_hours = float(r.get("shuffle_gb_seconds") or 0) / 3600.0
    cost = (
        dcu_hours * cfg.rates.dataproc_dcu_hourly_usd
        + shuffle_gb_hours * cfg.rates.dataproc_shuffle_gb_hourly_usd
    )
    return in_window, runtime_hours, dcu_hours, cost


# ---------------------------------------------------------------- compute


def evaluate_compute(record: dict, now: datetime, cfg: Config) -> ComputeFlag | None:
    platform = record.get("platform")
    if platform == "dataproc-serverless":
        return _evaluate_dataproc_batch(record, now, cfg)
    if platform == "gce":
        return _evaluate_gce(record, now, cfg)
    return _evaluate_dataproc(record, now, cfg)


def _evaluate_dataproc(r: dict, now: datetime, cfg: Config) -> ComputeFlag | None:
    t = cfg.thresholds
    state = r.get("state") or "UNKNOWN"
    running = state in RUNNING_STATES
    started = _iso_to_dt(r.get("state_start_time"))
    runtime_hours = _hours(now - started) if running and started else 0.0
    workers = r.get("num_workers") or 0
    single_node = workers == 0
    driver_cores = machine_cores(r.get("master_machine_type"))

    violations: list[str] = []
    alert = False
    if not r.get("idle_delete_ttl"):
        violations.append(DATAPROC_NO_IDLE_TTL)
        alert |= running
    # Dataproc exposes no activity timestamp; uptime is the idle proxy.
    if running and runtime_hours > t.idle_flag_hours and not r.get("idle_delete_ttl"):
        violations.append(IDLE_TIMEOUT)
        alert |= runtime_hours > t.idle_alert_hours
    if single_node and driver_cores is not None and driver_cores >= t.oversized_driver_cores:
        violations.append(OVERSIZED_DEV)
    off_hours = off_hours_overlap(started, now, cfg) if running and started else 0.0
    if running and off_hours >= t.off_hours_flag_hours:
        violations.append(OFF_HOURS)
    if not violations:
        return None

    rates = cfg.rates
    hourly = rates.node_hourly(r.get("master_machine_type")) + workers * rates.node_hourly(
        r.get("worker_machine_type")
    )
    return _flag(
        "dataproc", r, state, violations, alert, hourly, runtime_hours, runtime_hours,
        False, off_hours, driver_cores, single_node, running, cfg,
    )


def _evaluate_dataproc_batch(r: dict, now: datetime, cfg: Config) -> ComputeFlag | None:
    t = cfg.thresholds
    state = (r.get("state") or "UNKNOWN").upper()
    in_window, runtime_hours, _dcu_hours, cost = _batch_metrics(r, now, cfg)
    if not in_window:
        return None

    violations: list[str] = []
    alert = False
    waste = 0.0
    if state == "FAILED":
        violations.append(BATCH_FAILED)
        waste = cost
    if state in RUNNING_STATES and runtime_hours > t.batch_max_hours:
        violations.append(BATCH_LONG_RUNNING)
        alert |= runtime_hours > t.batch_max_hours * 2
        waste = max(waste, cost)
    if cost > t.batch_high_cost_usd:
        violations.append(BATCH_HIGH_COST)
        alert = True
        waste = max(waste, cost)
    if not violations:
        return None

    hourly = (cost / runtime_hours) if runtime_hours > 0 else 0.0
    return ComputeFlag(
        platform="dataproc-serverless",
        cluster_id=r.get("cluster_id") or "",
        cluster_name=r.get("cluster_name") or r.get("cluster_id") or "?",
        state=state,
        violations=violations,
        alert=alert,
        hourly_rate_usd=round(hourly, 4),
        runtime_hours=round(runtime_hours, 2),
        idle_hours=0.0,
        idle_is_activity_based=False,
        off_hours_24h=0.0,
        driver_cores=None,
        single_node=False,
        est_daily_waste_usd=round(waste, 2),
    )


def _evaluate_gce(r: dict, now: datetime, cfg: Config) -> ComputeFlag | None:
    t = cfg.thresholds
    state = (r.get("state") or "UNKNOWN").upper()
    running = state == "RUNNING"
    if not running:
        return None
    started = _iso_to_dt(r.get("last_start_timestamp")) or _iso_to_dt(r.get("creation_timestamp"))
    runtime_hours = _hours(now - started) if started else 0.0
    cores = machine_cores(r.get("machine_type"))
    off_hours = off_hours_overlap(started, now, cfg) if started else 0.0

    violations: list[str] = []
    alert = False
    if cores is not None and cores >= t.oversized_driver_cores:
        violations.append(OVERSIZED_DEV)
    if off_hours >= t.off_hours_flag_hours:
        violations.append(OFF_HOURS)
    if not violations:
        return None

    hourly = cfg.rates.node_hourly(r.get("machine_type"))
    wasted_hours = min(24.0, off_hours)
    return ComputeFlag(
        platform="gce",
        cluster_id=r.get("cluster_id") or "",
        cluster_name=r.get("cluster_name") or r.get("cluster_id") or "?",
        state=state,
        violations=violations,
        alert=alert,
        hourly_rate_usd=round(hourly, 4),
        runtime_hours=round(runtime_hours, 2),
        idle_hours=round(runtime_hours, 2),
        idle_is_activity_based=False,
        off_hours_24h=round(off_hours, 2),
        driver_cores=cores,
        single_node=True,
        est_daily_waste_usd=round(hourly * wasted_hours, 2),
    )


def _flag(
    platform, r, state, violations, alert, hourly, runtime_hours, idle_hours, activity_based,
    off_hours, driver_cores, single_node, running, cfg: Config,
) -> ComputeFlag:
    wasted = 0.0
    if running:
        idle_part = idle_hours if IDLE_TIMEOUT in violations else 0.0
        wasted = min(24.0, max(idle_part, off_hours))
    return ComputeFlag(
        platform=platform,
        cluster_id=r.get("cluster_id") or "",
        cluster_name=r.get("cluster_name") or r.get("cluster_id") or "?",
        state=state,
        violations=violations,
        alert=alert,
        hourly_rate_usd=round(hourly, 4),
        runtime_hours=round(runtime_hours, 2),
        idle_hours=round(idle_hours, 2),
        idle_is_activity_based=activity_based,
        off_hours_24h=round(off_hours, 2),
        driver_cores=driver_cores,
        single_node=single_node,
        est_daily_waste_usd=round(hourly * wasted, 2),
    )


# ---------------------------------------------------------------- storage


def _bq_layout_summary(r: dict) -> str:
    parts: list[str] = []
    pf = r.get("partition_field")
    pt = r.get("partition_type")
    if pf:
        parts.append(f"{pt}({pf})" if pt else pf)
    else:
        parts.append("No partition")
    cf = r.get("clustering_fields") or []
    if cf:
        parts.append(f"cluster({', '.join(cf)})")
    return " · ".join(parts)


def evaluate_storage(record: dict, now: datetime, cfg: Config) -> StorageFlag | None:
    if record.get("platform") == "gcs":
        return _evaluate_gcs(record, cfg)
    return _evaluate_bigquery(record, now, cfg)


def _evaluate_bigquery(r: dict, now: datetime, cfg: Config) -> StorageFlag | None:
    t = cfg.thresholds
    table = r.get("table") or "?"
    size_bytes = int(r.get("num_bytes") or 0)
    size_gb = size_bytes / GB
    num_rows = int(r.get("num_rows") or 0)
    last_mod = _ms_to_dt(r.get("last_modified_ms"))
    days_stale = int((now - last_mod).total_seconds() // 86400) if last_mod else 0

    actions: list[str] = []
    remediation: list[str] = []
    alert = False

    if size_gb >= t.bq_partition_min_gb and not r.get("partition_field"):
        actions.append("PARTITION")
        remediation.append(f"-- Recreate `{table}` with PARTITION BY <date_col>")
        alert |= size_gb >= t.bq_partition_min_gb * 10
    if size_gb >= t.bq_cluster_min_gb and not (r.get("clustering_fields") or []):
        actions.append("CLUSTER")
        remediation.append(f"-- Add CLUSTER BY <key_cols> on `{table}`")
    reclaimable = 0.0
    if size_gb >= t.bq_stale_min_gb and last_mod and days_stale >= t.bq_stale_days:
        actions.append("ARCHIVE")
        reclaimable = round(size_gb, 3)
        remediation.append(f"-- Review/archive `{table}` (unmodified {days_stale}d, {size_gb:,.2f} GB)")

    if not actions:
        return None
    return StorageFlag(
        table=table,
        file_count=num_rows,
        size_gb=round(size_gb, 3),
        avg_file_size_mb=0.0,
        stale_snapshots_count=days_stale if "ARCHIVE" in actions else 0,
        reclaimable_space_gb=reclaimable,
        recommended_action="+".join(actions),
        alert=alert,
        remediation=remediation,
        resource_kind="bigquery",
        details=_bq_layout_summary(r),
    )


def _evaluate_gcs(r: dict, cfg: Config) -> StorageFlag | None:
    t = cfg.thresholds
    bucket = r.get("table") or f"gs://{r.get('bucket_name', '?')}"
    rules_count = int(r.get("lifecycle_rules") or 0)
    versioning = bool(r.get("versioning_enabled"))
    if not t.gcs_require_lifecycle or rules_count > 0:
        return None
    action = "LIFECYCLE"
    alert = versioning
    remediation = [f"gcloud storage buckets update {bucket} --lifecycle-file=lifecycle.json"]
    soft_days = round(int(r.get("soft_delete_seconds") or 0) / 86400)
    loc = r.get("location") or ""
    cls = r.get("storage_class") or "STANDARD"
    details = f"{loc} · {cls} · {'versioning on · ' if versioning else ''}soft-delete {soft_days}d"
    return StorageFlag(
        table=bucket,
        file_count=rules_count,
        size_gb=0.0,
        avg_file_size_mb=0.0,
        stale_snapshots_count=0,
        reclaimable_space_gb=0.0,
        recommended_action=action,
        alert=alert,
        remediation=remediation,
        resource_kind="gcs",
        details=details,
    )


# ---------------------------------------------------------------- inventory


def summarize_compute(
    record: dict, flag: ComputeFlag | None, now: datetime, cfg: Config
) -> ComputeInventory | None:
    platform = record.get("platform") or "dataproc"
    state = (record.get("state") or "UNKNOWN").upper()
    status = "HEALTHY" if flag is None else ("ALERT" if flag.alert else "FLAGGED")
    violations = list(flag.violations) if flag else []

    if platform == "dataproc-serverless":
        in_window, runtime_hours, dcu_hours, cost = _batch_metrics(record, now, cfg)
        if not in_window:
            return None
        size_label = f"{dcu_hours:.2f} DCU-h (~${cost:.2f})"
        runtime_mins = round(runtime_hours * 60)
        return ComputeInventory(
            platform="dataproc-serverless",
            resource_type="batch",
            resource_id=record.get("cluster_id") or "",
            resource_name=record.get("cluster_name") or record.get("cluster_id") or "?",
            state=state,
            size_label=size_label,
            auto_stop_mins=runtime_mins,
            status=status,
            violations=violations,
        )

    if platform == "gce":
        mtype = record.get("machine_type") or "unknown"
        zone = record.get("zone") or ""
        size_label = f"{mtype} ({zone})" if zone else mtype
        return ComputeInventory(
            platform="gce",
            resource_type="vm",
            resource_id=record.get("cluster_id") or "",
            resource_name=record.get("cluster_name") or record.get("cluster_id") or "?",
            state=state,
            size_label=size_label,
            auto_stop_mins=None,
            status=status,
            violations=violations,
        )

    workers = record.get("num_workers") or 0
    node = record.get("master_machine_type") or "unknown"
    size_label = f"Single-Node ({node})" if workers == 0 else f"1+{workers}× {node}"
    return ComputeInventory(
        platform="dataproc",
        resource_type="cluster",
        resource_id=record.get("cluster_id") or "",
        resource_name=record.get("cluster_name") or record.get("cluster_id") or "?",
        state=state,
        size_label=size_label,
        auto_stop_mins=_ttl_to_mins(record.get("idle_delete_ttl")),
        status=status,
        violations=violations,
    )


def summarize_storage(record: dict, flag: StorageFlag | None, now: datetime, cfg: Config) -> TableInventory:
    if record.get("platform") == "gcs":
        bucket = record.get("table") or f"gs://{record.get('bucket_name', '?')}"
        rules_count = int(record.get("lifecycle_rules") or 0)
        soft_days = round(int(record.get("soft_delete_seconds") or 0) / 86400)
        loc = record.get("location") or ""
        cls = record.get("storage_class") or "STANDARD"
        ver = "versioning on · " if record.get("versioning_enabled") else ""
        details = f"{loc} · {cls} · {ver}soft-delete {soft_days}d"
        return TableInventory(
            table=bucket,
            file_count=rules_count,
            size_gb=0.0,
            avg_file_size_mb=0.0,
            stale_snapshots_count=0,
            reclaimable_space_gb=0.0,
            status=flag.recommended_action if flag else "HEALTHY",
            last_commit_utc=None,
            resource_kind="gcs",
            details=details,
        )

    table = record.get("table") or "?"
    size_bytes = int(record.get("num_bytes") or 0)
    num_rows = int(record.get("num_rows") or 0)
    last_mod = _ms_to_dt(record.get("last_modified_ms"))
    last_commit_utc = last_mod.strftime("%Y-%m-%d %H:%M:%S") if last_mod else None
    return TableInventory(
        table=table,
        file_count=num_rows,
        size_gb=round(size_bytes / GB, 6),
        avg_file_size_mb=0.0,
        stale_snapshots_count=flag.stale_snapshots_count if flag else 0,
        reclaimable_space_gb=flag.reclaimable_space_gb if flag else 0.0,
        status=flag.recommended_action if flag else "HEALTHY",
        last_commit_utc=last_commit_utc,
        resource_kind="bigquery",
        details=_bq_layout_summary(record),
    )
