from datetime import timedelta

from conftest import ms

from finops import rules


# ---------------------------------------------------------------- compute


def dp_cluster(now, **over):
    rec = {
        "platform": "dataproc",
        "cluster_id": "uuid-1",
        "cluster_name": "etl-sandbox",
        "state": "RUNNING",
        "state_start_time": (now - timedelta(minutes=30)).isoformat().replace("+00:00", "Z"),
        "num_workers": 2,
        "master_machine_type": "n2-standard-4",
        "worker_machine_type": "n2-standard-4",
        "idle_delete_ttl": "3600s",
    }
    rec.update(over)
    return rec


def dp_batch(now, **over):
    rec = {
        "platform": "dataproc-serverless",
        "cluster_id": "batch-1",
        "cluster_name": "lakehouse-silver-20261014",
        "state": "SUCCEEDED",
        "create_time": (now - timedelta(hours=2)).isoformat().replace("+00:00", "Z"),
        "state_time": (now - timedelta(hours=1, minutes=55)).isoformat().replace("+00:00", "Z"),
        "milli_dcu_seconds": 740_000,
        "shuffle_gb_seconds": 75_000,
    }
    rec.update(over)
    return rec


def gce_vm(now, **over):
    rec = {
        "platform": "gce",
        "zone": "asia-southeast1-a",
        "cluster_id": "vm-1",
        "cluster_name": "dev-box",
        "state": "RUNNING",
        "machine_type": "n2-standard-4",
        "last_start_timestamp": (now - timedelta(minutes=30)).isoformat().replace("+00:00", "Z"),
        "creation_timestamp": (now - timedelta(days=10)).isoformat().replace("+00:00", "Z"),
    }
    rec.update(over)
    return rec


def test_healthy_dataproc_cluster_not_flagged(cfg, now):
    assert rules.evaluate_compute(dp_cluster(now), now, cfg) is None


def test_dataproc_rules_all_violations(cfg, now):
    rec = dp_cluster(
        now,
        state_start_time=(now - timedelta(hours=6)).isoformat().replace("+00:00", "Z"),
        num_workers=0,
        master_machine_type="n2-standard-16",
        worker_machine_type=None,
        idle_delete_ttl=None,
    )
    f = rules.evaluate_compute(rec, now, cfg)
    assert f.violations == [rules.DATAPROC_NO_IDLE_TTL, rules.IDLE_TIMEOUT, rules.OVERSIZED_DEV, rules.OFF_HOURS]
    assert f.alert and f.driver_cores == 16


def test_off_hours_overlap_and_waste_cap(cfg, now):
    # now = 08:00 Bangkok; running since 18:00 yesterday -> 18:00-19:00 business, 19:00-08:00 = 13h off-hours
    start = now - timedelta(hours=14)
    assert rules.off_hours_overlap(start, now, cfg) == 13.0
    f = rules.evaluate_compute(dp_cluster(now, state_start_time=start.isoformat()), now, cfg)
    assert f.violations == [rules.OFF_HOURS]
    hourly = round(3 * cfg.rates.node_hourly("n2-standard-4"), 4)
    assert f.hourly_rate_usd == hourly
    assert f.est_daily_waste_usd == round(hourly * 13, 2)

    long_running = dp_cluster(now, state_start_time=(now - timedelta(days=3)).isoformat(), idle_delete_ttl=None)
    f2 = rules.evaluate_compute(long_running, now, cfg)
    assert f2.est_daily_waste_usd == round(hourly * 24, 2)


def test_dataproc_serverless_batch_rules(cfg, now):
    assert rules.evaluate_compute(dp_batch(now), now, cfg) is None
    # Old completed batch outside lookback window is ignored
    old_failed = dp_batch(now, state="FAILED", create_time=(now - timedelta(days=5)).isoformat())
    assert rules.evaluate_compute(old_failed, now, cfg) is None
    assert rules.summarize_compute(old_failed, None, now, cfg) is None

    # Failed batch within lookback window flags waste
    failed = dp_batch(now, state="FAILED", milli_dcu_seconds=36_000_000)  # 10 DCU-hr => $0.72
    f = rules.evaluate_compute(failed, now, cfg)
    assert f.violations == [rules.BATCH_FAILED]
    assert f.est_daily_waste_usd >= 0.72

    # Long-running + high-cost batch alerts
    stuck = dp_batch(
        now,
        state="RUNNING",
        create_time=(now - timedelta(hours=5)).isoformat(),
        state_time=None,
        milli_dcu_seconds=360_000_000,  # 100 DCU-hr => $7.20
    )
    f2 = rules.evaluate_compute(stuck, now, cfg)
    assert rules.BATCH_LONG_RUNNING in f2.violations
    assert rules.BATCH_HIGH_COST in f2.violations
    assert f2.alert


def test_gce_vm_rules(cfg, now):
    assert rules.evaluate_compute(gce_vm(now), now, cfg) is None
    assert rules.evaluate_compute(gce_vm(now, state="TERMINATED", machine_type="n2-standard-16"), now, cfg) is None
    f = rules.evaluate_compute(
        gce_vm(now, machine_type="n2-standard-16", last_start_timestamp=(now - timedelta(hours=14)).isoformat()),
        now,
        cfg,
    )
    assert f.violations == [rules.OVERSIZED_DEV, rules.OFF_HOURS]
    assert f.est_daily_waste_usd == round(cfg.rates.node_hourly("n2-standard-16") * 13, 2)


def test_machine_cores():
    assert rules.machine_cores("n2-highmem-16") == 16
    assert rules.machine_cores("n2-custom-8-32768") == 8
    assert rules.machine_cores("e2-micro") is None


# ---------------------------------------------------------------- storage


def bq_table(now, size_gb=0.01, rows=100, days_ago=1, partition="_ingested_at", clustering=("currency",)):
    return {
        "platform": "bigquery",
        "resource_type": "table",
        "table": "moukda-lakehouse.bronze_revenue.stripe_events",
        "num_bytes": int(size_gb * rules.GB),
        "num_long_term_bytes": 0,
        "num_rows": rows,
        "last_modified_ms": ms(now - timedelta(days=days_ago)),
        "partition_field": partition,
        "partition_type": "DAY" if partition else None,
        "clustering_fields": list(clustering),
    }


def gcs_bucket(rules_count=1, versioning=False):
    return {
        "platform": "gcs",
        "resource_type": "bucket",
        "bucket_name": "dataproc-staging",
        "table": "gs://dataproc-staging",
        "location": "ASIA-SOUTHEAST1",
        "storage_class": "STANDARD",
        "versioning_enabled": versioning,
        "lifecycle_rules": rules_count,
        "soft_delete_seconds": 604800,
    }


def test_healthy_bigquery_table_not_flagged(cfg, now):
    assert rules.evaluate_storage(bq_table(now), now, cfg) is None
    # Small unpartitioned table below 1 GB threshold is not flagged
    assert rules.evaluate_storage(bq_table(now, size_gb=0.1, partition=None, clustering=()), now, cfg) is None


def test_bigquery_partition_cluster_and_stale_flags(cfg, now):
    f = rules.evaluate_storage(bq_table(now, size_gb=12.0, partition=None, clustering=()), now, cfg)
    assert f.recommended_action == "PARTITION+CLUSTER"
    assert f.alert  # >= 10x partition min GB
    assert len(f.remediation) == 2

    stale = rules.evaluate_storage(bq_table(now, size_gb=2.0, days_ago=120), now, cfg)
    assert stale.recommended_action == "ARCHIVE"
    assert stale.stale_snapshots_count == 120
    assert stale.reclaimable_space_gb == 2.0


def test_gcs_bucket_lifecycle_rules(cfg, now):
    assert rules.evaluate_storage(gcs_bucket(rules_count=2), now, cfg) is None
    f = rules.evaluate_storage(gcs_bucket(rules_count=0, versioning=False), now, cfg)
    assert f.recommended_action == "LIFECYCLE" and not f.alert
    assert "gcloud storage buckets update gs://dataproc-staging" in f.remediation[0]

    f_ver = rules.evaluate_storage(gcs_bucket(rules_count=0, versioning=True), now, cfg)
    assert f_ver.recommended_action == "LIFECYCLE" and f_ver.alert
