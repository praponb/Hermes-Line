"""SQLite persistence."""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
-- Audit execution run records
CREATE TABLE IF NOT EXISTS audit_runs (
    run_id TEXT PRIMARY KEY,
    timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
    target_environment TEXT NOT NULL,
    total_compute_flagged INTEGER NOT NULL,
    total_storage_flagged_gb REAL NOT NULL,
    estimated_daily_waste_usd REAL NOT NULL,
    execution_duration_sec REAL NOT NULL
);

-- Historical snapshot of flagged compute resources
CREATE TABLE IF NOT EXISTS compute_anomalies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT,
    cluster_id TEXT NOT NULL,
    cluster_name TEXT NOT NULL,
    violation_type TEXT NOT NULL,
    hourly_rate_usd REAL,
    runtime_hours REAL,
    FOREIGN KEY(run_id) REFERENCES audit_runs(run_id)
);

-- Historical snapshot of flagged storage resources (BigQuery tables / GCS buckets)
CREATE TABLE IF NOT EXISTS storage_hygiene_flags (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT,
    table_identifier TEXT NOT NULL,
    file_count INTEGER NOT NULL,
    avg_file_size_mb REAL NOT NULL,
    stale_snapshots_count INTEGER,
    recommended_action TEXT NOT NULL,
    reclaimable_space_gb REAL,
    FOREIGN KEY(run_id) REFERENCES audit_runs(run_id)
);

-- Checked compute resources (Dataproc clusters, Serverless Spark batches, GCE VMs)
CREATE TABLE IF NOT EXISTS compute_inventory (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    platform TEXT NOT NULL,
    resource_type TEXT NOT NULL,
    resource_id TEXT NOT NULL,
    resource_name TEXT NOT NULL,
    state TEXT NOT NULL,
    size_label TEXT NOT NULL,
    auto_stop_mins INTEGER,
    status TEXT NOT NULL,
    violations TEXT NOT NULL,
    FOREIGN KEY(run_id) REFERENCES audit_runs(run_id)
);

-- Checked storage resources (BigQuery tables and Cloud Storage buckets)
CREATE TABLE IF NOT EXISTS table_inventory (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    table_identifier TEXT NOT NULL,
    file_count INTEGER NOT NULL,
    size_gb REAL NOT NULL,
    avg_file_size_mb REAL NOT NULL,
    stale_snapshots_count INTEGER NOT NULL,
    reclaimable_space_gb REAL NOT NULL,
    status TEXT NOT NULL,
    last_commit_utc TEXT,
    resource_kind TEXT NOT NULL DEFAULT 'bigquery',
    details TEXT NOT NULL DEFAULT '',
    FOREIGN KEY(run_id) REFERENCES audit_runs(run_id)
);

CREATE INDEX IF NOT EXISTS idx_audit_runs_env_ts ON audit_runs(target_environment, timestamp);
CREATE INDEX IF NOT EXISTS idx_compute_anomalies_run ON compute_anomalies(run_id);
CREATE INDEX IF NOT EXISTS idx_storage_flags_run ON storage_hygiene_flags(run_id);
CREATE INDEX IF NOT EXISTS idx_compute_inventory_run ON compute_inventory(run_id);
CREATE INDEX IF NOT EXISTS idx_table_inventory_run ON table_inventory(run_id);
"""


def _migrate(conn: sqlite3.Connection) -> None:
    cols = {row[1] for row in conn.execute("PRAGMA table_info(table_inventory)")}
    if "resource_kind" not in cols:
        conn.execute("ALTER TABLE table_inventory ADD COLUMN resource_kind TEXT NOT NULL DEFAULT 'bigquery'")
    if "details" not in cols:
        conn.execute("ALTER TABLE table_inventory ADD COLUMN details TEXT NOT NULL DEFAULT ''")


def connect(path: Path | str) -> sqlite3.Connection:
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


def connect_readonly(path: Path | str) -> sqlite3.Connection:
    """Open an existing DB without creating or migrating it (the web dashboard mounts it read-only)."""
    return sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True)


def unique_run_id(conn: sqlite3.Connection, run_id: str) -> str:
    """Suffix the run id when a run already exists for the same minute (e.g. a manual rerun)."""
    candidate, n = run_id, 1
    while conn.execute("SELECT 1 FROM audit_runs WHERE run_id = ?", (candidate,)).fetchone():
        n += 1
        candidate = f"{run_id}_{n}"
    return candidate


def save_run(
    conn: sqlite3.Connection,
    run,
    compute_flags,
    storage_flags,
    compute_inventory=(),
    table_inventory=(),
) -> None:
    """Persist one audit run, its findings, and its checked inventory in a single transaction."""
    with conn:
        conn.execute(
            "INSERT INTO audit_runs (run_id, timestamp, target_environment, total_compute_flagged,"
            " total_storage_flagged_gb, estimated_daily_waste_usd, execution_duration_sec)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                run.run_id,
                run.timestamp_utc,
                run.target_environment,
                run.total_compute_flagged,
                run.total_storage_flagged_gb,
                run.estimated_daily_waste_usd,
                run.execution_duration_sec,
            ),
        )
        conn.executemany(
            "INSERT INTO compute_anomalies (run_id, cluster_id, cluster_name, violation_type,"
            " hourly_rate_usd, runtime_hours) VALUES (?, ?, ?, ?, ?, ?)",
            [
                (run.run_id, f.cluster_id, f.cluster_name, v, f.hourly_rate_usd, f.runtime_hours)
                for f in compute_flags
                for v in f.violations
            ],
        )
        conn.executemany(
            "INSERT INTO storage_hygiene_flags (run_id, table_identifier, file_count, avg_file_size_mb,"
            " stale_snapshots_count, recommended_action, reclaimable_space_gb)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    run.run_id,
                    f.table,
                    f.file_count,
                    f.avg_file_size_mb,
                    f.stale_snapshots_count,
                    f.recommended_action,
                    f.reclaimable_space_gb,
                )
                for f in storage_flags
            ],
        )
        conn.executemany(
            "INSERT INTO compute_inventory (run_id, platform, resource_type, resource_id, resource_name,"
            " state, size_label, auto_stop_mins, status, violations) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    run.run_id,
                    c.platform,
                    c.resource_type,
                    c.resource_id,
                    c.resource_name,
                    c.state,
                    c.size_label,
                    c.auto_stop_mins,
                    c.status,
                    ", ".join(c.violations),
                )
                for c in compute_inventory
            ],
        )
        conn.executemany(
            "INSERT INTO table_inventory (run_id, table_identifier, file_count, size_gb, avg_file_size_mb,"
            " stale_snapshots_count, reclaimable_space_gb, status, last_commit_utc, resource_kind, details)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    run.run_id,
                    t.table,
                    t.file_count,
                    t.size_gb,
                    t.avg_file_size_mb,
                    t.stale_snapshots_count,
                    t.reclaimable_space_gb,
                    t.status,
                    t.last_commit_utc,
                    t.resource_kind,
                    t.details,
                )
                for t in table_inventory
            ],
        )
