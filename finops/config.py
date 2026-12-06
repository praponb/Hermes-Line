"""Load config/auditor.toml."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

DEFAULT_CONFIG = Path(os.environ.get("FINOPS_CONFIG") or Path(__file__).resolve().parents[1] / "config" / "auditor.toml")


@dataclass(frozen=True)
class GcpTarget:
    enabled: bool = True
    project: str = ""
    regions: tuple[str, ...] = ()
    bigquery_datasets: tuple[str, ...] = ()
    audit_dataproc_clusters: bool = True
    audit_dataproc_batches: bool = True
    audit_gce: bool = True
    audit_bigquery: bool = True
    audit_gcs: bool = True
    batch_lookback_hours: float = 72.0


@dataclass(frozen=True)
class Thresholds:
    idle_flag_hours: float = 2.0
    idle_alert_hours: float = 4.0
    oversized_driver_cores: int = 16
    business_hours_start: int = 8
    business_hours_end: int = 19
    off_hours_flag_hours: float = 1.0
    batch_max_hours: float = 2.0
    batch_high_cost_usd: float = 5.0
    bq_partition_min_gb: float = 1.0
    bq_cluster_min_gb: float = 1.0
    bq_stale_days: float = 90.0
    bq_stale_min_gb: float = 0.5
    gcs_require_lifecycle: bool = True
    baseline_days: int = 7
    runaway_ratio: float = 1.5
    daily_waste_alert_usd: float = 100.0


@dataclass(frozen=True)
class Rates:
    default_node_hourly_usd: float = 0.25
    dataproc_dcu_hourly_usd: float = 0.072
    dataproc_shuffle_gb_hourly_usd: float = 0.0001
    node_types: dict[str, float] = field(default_factory=dict)

    def node_hourly(self, node_type: str | None) -> float:
        return self.node_types.get(node_type or "", self.default_node_hourly_usd)


@dataclass(frozen=True)
class Config:
    environment_name: str
    timezone: str
    db_path: Path
    timeout_sec: int
    gcp: GcpTarget
    thresholds: Thresholds
    rates: Rates

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


def load(path: Path | str = DEFAULT_CONFIG) -> Config:
    with open(path, "rb") as f:
        raw = tomllib.load(f)
    gcp = raw.get("gcp", {})
    rates = raw.get("rates", {})
    return Config(
        environment_name=raw.get("environment_name", "Lakehouse"),
        timezone=raw.get("timezone", "Asia/Bangkok"),
        # FINOPS_DB_PATH wins so the Docker deploy can point at /opt/data without a second config.
        db_path=Path(
            os.environ.get("FINOPS_DB_PATH") or raw.get("db_path", "~/.hermes/audit/lakehouse_finops.db")
        ).expanduser(),
        timeout_sec=int(raw.get("timeout_sec", 900)),
        gcp=GcpTarget(
            enabled=bool(gcp.get("enabled", True)),
            project=gcp.get("project", ""),
            regions=tuple(gcp.get("regions", ())),
            bigquery_datasets=tuple(gcp.get("bigquery_datasets", ())),
            audit_dataproc_clusters=bool(gcp.get("audit_dataproc_clusters", True)),
            audit_dataproc_batches=bool(gcp.get("audit_dataproc_batches", True)),
            audit_gce=bool(gcp.get("audit_gce", True)),
            audit_bigquery=bool(gcp.get("audit_bigquery", True)),
            audit_gcs=bool(gcp.get("audit_gcs", True)),
            batch_lookback_hours=float(gcp.get("batch_lookback_hours", 72.0)),
        ),
        thresholds=Thresholds(**raw.get("thresholds", {})),
        rates=Rates(
            default_node_hourly_usd=float(rates.get("default_node_hourly_usd", 0.25)),
            dataproc_dcu_hourly_usd=float(rates.get("dataproc_dcu_hourly_usd", 0.072)),
            dataproc_shuffle_gb_hourly_usd=float(rates.get("dataproc_shuffle_gb_hourly_usd", 0.0001)),
            node_types={k: float(v) for k, v in rates.get("node_types", {}).items()},
        ),
    )


def shell_targets(cfg: Config) -> list[str]:
    """Tab-separated target lines consumed by the shell collectors."""
    if not cfg.gcp.enabled or not cfg.gcp.project:
        return []
    p = cfg.gcp.project
    lines: list[str] = []
    if cfg.gcp.audit_dataproc_clusters:
        lines += ["\t".join(["dataproc_clusters", p, r]) for r in cfg.gcp.regions]
    if cfg.gcp.audit_dataproc_batches:
        lines += ["\t".join(["dataproc_batches", p, r]) for r in cfg.gcp.regions]
    if cfg.gcp.audit_gce:
        lines.append("\t".join(["gce", p]))
    if cfg.gcp.audit_bigquery:
        lines.append("\t".join(["bigquery", p, " ".join(cfg.gcp.bigquery_datasets) or "-"]))
    if cfg.gcp.audit_gcs:
        lines.append("\t".join(["gcs", p]))
    return lines
