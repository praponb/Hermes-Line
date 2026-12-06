import json
from datetime import timedelta

from finops import db, report, rules, trends
from finops.__main__ import RunRecord, main


def run(run_id, ts, waste, env="Production-Lakehouse"):
    return RunRecord(run_id, ts.strftime(trends.TS_FORMAT), env, 1, 0.0, waste, 1.0)


def test_schema_and_save(now):
    conn = db.connect(":memory:")
    cf = rules.ComputeFlag("dataproc", "c1", "spark-adhoc", "RUNNING", [rules.DATAPROC_NO_IDLE_TTL, rules.IDLE_TIMEOUT],
                           True, 2.7, 5, 5, False, 0, 4, False, 13.5)
    sf = rules.StorageFlag("gs://staging", 0, 0.0, 0.0, 0, 0.0, "LIFECYCLE", False,
                           ["gcloud storage buckets update gs://staging --lifecycle-file=lifecycle.json"],
                           resource_kind="gcs")
    db.save_run(conn, run("r1", now, 13.5), [cf], [sf])
    assert conn.execute("SELECT COUNT(*) FROM compute_anomalies WHERE run_id='r1'").fetchone()[0] == 2
    assert conn.execute("SELECT recommended_action FROM storage_hygiene_flags").fetchone()[0] == "LIFECYCLE"
    assert db.unique_run_id(conn, "r1") == "r1_2"
    assert db.unique_run_id(conn, "r9") == "r9"


def test_trend_runaway_and_budget(cfg, now):
    conn = db.connect(":memory:")
    for i, w in enumerate([100, 120, 140]):
        db.save_run(conn, run(f"r{i}", now - timedelta(days=i + 1), w), [], [])
    db.save_run(conn, run("old", now - timedelta(days=30), 9999), [], [])
    db.save_run(conn, run("other-env", now - timedelta(days=1), 9999, env="x"), [], [])
    t = trends.compute(conn, cfg, "cur", 184.2, now)
    assert t.baseline_usd == 120 and t.baseline_runs == 3
    assert t.pct_change == 53.5
    assert t.runaway and t.over_budget
    t = trends.compute(conn, cfg, "cur", 50, now)
    assert not t.runaway and not t.over_budget and t.pct_change < 0


def test_trend_without_baseline(cfg, now):
    t = trends.compute(db.connect(":memory:"), cfg, "cur", 10, now)
    assert t.baseline_usd is None and t.pct_change is None and not t.runaway


def _input(compute=(), storage=(), notes=(), waste=0.0):
    trend = trends.Trend(waste, None, 0, None, False, False)
    return report.ReportInput("Production-Lakehouse", "x86_64", "run_20261014_0800_x86_64", "Tue 14 Oct 08:00",
                              3, 5, list(compute), list(storage), trend, list(notes))


def test_all_clear_is_one_line_plus_notes():
    text = report.render(_input(notes=[report.Note("info", "dataproc:p", "API disabled")]))
    assert text.splitlines()[0].startswith("✅")
    assert "ℹ️ dataproc:p: API disabled" in text


def test_report_content_and_truncation():
    cf = rules.ComputeFlag("dataproc", "c1", "spark-adhoc", "RUNNING", [rules.DATAPROC_NO_IDLE_TTL], True,
                           2.0, 21, 21, False, 13, 16, True, 42.0)
    sf = rules.StorageFlag("gs://dataproc-staging", 0, 0.0, 0.0, 0, 0.0, "LIFECYCLE", True,
                           ["gcloud storage buckets update gs://dataproc-staging --lifecycle-file=lifecycle.json"],
                           resource_kind="gcs", details="ASIA-SOUTHEAST1 · STANDARD")
    text = report.render(_input([cf], [sf], waste=42.0))
    assert text.startswith("🚨")
    assert "🔴 spark-adhoc (Dataproc) | Single-Node (16 vCPU) | RUNNING (up 21.0h) | No idle-delete TTL" in text
    assert "gs://dataproc-staging | LIFECYCLE | 0 lifecycle rules" in text
    assert "↳ gcloud storage buckets update gs://dataproc-staging" in text
    many = report.render(_input([cf] * 200, [sf] * 200, waste=42.0))
    assert len(many) <= report.MAX_CHARS
    assert "more in DB" in many


def test_cli_run_end_to_end(tmp_path, cfg, now):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "compute_dataproc_clusters_asia-southeast1.json").write_text("[]")
    (run_dir / "compute_dataproc_batches_asia-southeast1.json").write_text(json.dumps([
        {"platform": "dataproc-serverless", "cluster_id": "b1", "cluster_name": "lakehouse-gold",
         "state": "SUCCEEDED", "create_time": "2026-12-06T01:00:00.000Z", "state_time": "2026-12-06T01:05:00.000Z",
         "milli_dcu_seconds": 734700, "shuffle_gb_seconds": 74400}
    ]))
    (run_dir / "storage_bigquery_moukda-lakehouse.json").write_text(json.dumps([
        {"platform": "bigquery", "resource_type": "table", "table": "moukda-lakehouse.bronze_revenue.stripe_events",
         "num_bytes": 146229, "num_long_term_bytes": 0, "num_rows": 639, "last_modified_ms": 1796370910503,
         "partition_field": "_ingested_at", "partition_type": "DAY", "clustering_fields": ["file_date"]}
    ]))
    (run_dir / "storage_gcs_moukda-lakehouse.json").write_text(json.dumps([
        {"platform": "gcs", "resource_type": "bucket", "bucket_name": "dataproc-staging", "table": "gs://dataproc-staging",
         "location": "ASIA-SOUTHEAST1", "storage_class": "STANDARD", "versioning_enabled": False,
         "lifecycle_rules": 0, "soft_delete_seconds": 0}
    ]))
    (run_dir / "errors.jsonl").write_text(json.dumps({"level": "info", "target": "gce:x", "message": "none"}) + "\n")
    dbp = tmp_path / "a.db"
    assert main(["run", "--run-dir", str(run_dir), "--db", str(dbp), "--run-id", "run_test"]) == 0
    conn = db.connect(dbp)
    assert conn.execute("SELECT recommended_action FROM storage_hygiene_flags").fetchone()[0] == "LIFECYCLE"
    assert conn.execute("SELECT COUNT(*) FROM table_inventory").fetchone()[0] == 2
    assert conn.execute(
        "SELECT status, resource_kind FROM table_inventory WHERE table_identifier='gs://dataproc-staging'"
    ).fetchone() == ("LIFECYCLE", "gcs")


def test_cli_run_fails_when_nothing_collected(tmp_path, capsys):
    (tmp_path / "errors.jsonl").write_text(json.dumps({"target": "gcp", "message": "auth"}) + "\n")
    assert main(["run", "--run-dir", str(tmp_path), "--db", str(tmp_path / "a.db")]) == 2
    assert "gcp: auth" in capsys.readouterr().err


def test_targets_tsv(capsys):
    assert main(["targets"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert "dataproc_clusters\tmoukda-lakehouse\tasia-southeast1" in lines
    assert "dataproc_batches\tmoukda-lakehouse\tasia-southeast1" in lines
    assert "gce\tmoukda-lakehouse" in lines
    assert "bigquery\tmoukda-lakehouse\tbronze_revenue silver_revenue gold_revenue" in lines
    assert "gcs\tmoukda-lakehouse" in lines
