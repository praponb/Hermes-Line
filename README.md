# Hermes-Line: GCP Lakehouse FinOps & Storage Hygiene Auditor

A read-only auditor that inspects Google Cloud Platform lakehouse compute
(Dataproc Clusters, Dataproc Serverless Spark batches, Compute Engine VMs) and
storage hygiene (BigQuery tables and Cloud Storage buckets), stores each run
and checked inventory in SQLite, and prints a short triage report. The Hermes
agent runtime runs it on a schedule and delivers the report to LINE.

```text
Hermes cron (weekdays 08:00 Bangkok)
  └─ ~/.hermes/scripts/lakehouse_finops.sh  (generated wrapper, pins PATH)
       └─ scripts/run_audit.sh
            ├─ preflight.sh       check gcloud credentials
            ├─ audit_compute.sh   Module A: Dataproc clusters, Serverless Spark, GCE VMs → JSON
            ├─ audit_storage.sh   Module B: BigQuery metadata REST API + GCS buckets → JSON
            └─ python3 -m finops run
                 rules → SQLite history + inventory → trend → report on stdout
Hermes delivers stdout to LINE verbatim; a non-zero exit becomes a
failure alert.
```

## Where it runs

Production runs in Docker on the Ubuntu server `192.168.1.49`
(`ssh prapon@192.168.1.49`, stack in `~/Hermes-Line/deploy`).
See [Deploy with Docker](#deploy-with-docker-ubuntu-server).

- Schedule: weekdays 08:00 Bangkok time, job `27f143f1b1ae`, report pushed
  to LINE.
- LINE chat: the channel's webhook stays with the OpenClaw demo (both bots
  share one channel), so Hermes only pushes reports. Its webhook isn't
  published.
- The MacBook is retired: its Hermes gateway is uninstalled and the job is
  paused there. Use it only for development (tests, dry runs).

Open follow-ups are tracked in [PENDING.md](PENDING.md).

## URLs

| What | URL | Notes |
| --- | --- | --- |
| FinOps dashboard | <https://finops.praponb.com> | Cloudflare Access login (live GCP data) |
| Hermes dashboard | <http://localhost:9119> | Through an SSH tunnel |
| Code on GitHub | <https://github.com/praponb/Hermes-Line> | Private |
| GCP Console | <https://console.cloud.google.com/home/dashboard?project=moukda-lakehouse> | Project `moukda-lakehouse` |
| LINE console | <https://developers.line.biz/console/> | Webhook settings |

- **FinOps dashboard:** charts, checked inventory (BigQuery tables, Cloud
  Storage buckets, Dataproc clusters, Serverless Spark batches, and Compute
  Engine VMs), and findings from the audit history (last 30 days, Bangkok
  time). Cloudflare Access app `finops` (policy "Owner only") lets only
  prapon@gmail.com in. Also reachable over SSH tunnel:
  `ssh -L 8650:localhost:8650 prapon@192.168.1.49`, then
  <http://localhost:8650>.
- **Hermes dashboard:** listens on the server only (`127.0.0.1:9119`) because
  it stores API keys. Open the tunnel first:
  `ssh -L 9119:localhost:9119 prapon@192.168.1.49`.
- **Code:** production runs from `main`; work happens on `b_pbv_main`.
- **Reports:** arrive in LINE, and past reports are saved on the server in
  `~/.hermes/cron/output/27f143f1b1ae/`.

## What it checks

### Compute (Module A)

| Platform | Rule | Meaning |
| --- | --- | --- |
| Dataproc Clusters | `DATAPROC_NO_IDLE_TTL` | Cluster without an idle-delete TTL (alert when running) |
| Dataproc Clusters | `IDLE_TIMEOUT` | Running without idle TTL longer than `idle_flag_hours` |
| Dataproc / GCE | `OVERSIZED_DEV` | Single-node / VM with ≥ `oversized_driver_cores` vCPUs |
| Dataproc / GCE | `OFF_HOURS` | Ran ≥ `off_hours_flag_hours` outside business hours (24 h) |
| Serverless Spark | `BATCH_FAILED` | Failed Dataproc Serverless batch within lookback window |
| Serverless Spark | `BATCH_LONG_RUNNING` | Running/pending batch exceeding `batch_max_hours` |
| Serverless Spark | `BATCH_HIGH_COST` | Single batch exceeding `batch_high_cost_usd` |

Estimated daily waste uses the GCP on-demand rates in `[rates]`.

### Storage & Table Hygiene (Module B)

| Platform | Action | Meaning |
| --- | --- | --- |
| BigQuery | `PARTITION` | Table ≥ `bq_partition_min_gb` with no partitioning |
| BigQuery | `CLUSTER` | Table ≥ `bq_cluster_min_gb` with no clustering |
| BigQuery | `ARCHIVE` | Table ≥ `bq_stale_min_gb` unmodified for ≥ `bq_stale_days` |
| Cloud Storage | `LIFECYCLE` | Bucket with 0 lifecycle rules (alert if versioning is on) |

BigQuery metadata is fetched via the read-only BigQuery REST API (`$0.00` scan
cost). Remediation commands are printed only; the auditor never mutates
resources.

### Trend

Compares today's estimated waste against the average over `baseline_days`,
alerting on a runaway ratio or when waste exceeds `daily_waste_alert_usd`.

## Requirements

- Python ≥ 3.11 (standard library only at runtime)
- [uv](https://docs.astral.sh/uv/) for tests
- `gcloud` (Google Cloud SDK), `jq`, `perl`, `curl`

No credentials live in this repo. GCP uses `gcloud` ADC locally and a
read-only service account on the server.

## Configuration

Everything is in `config/auditor.toml`: environment name, timezone, DB path,
the 15-minute run limit, GCP project/regions/BigQuery datasets/feature flags,
thresholds and cost rates. Set `FINOPS_CONFIG=/path/to/other.toml` to use a
different file.

## Commands

### Setup

```bash
# Create .venv with dev dependencies (pytest)
uv sync
# (Re)generate ~/.hermes/scripts/lakehouse_finops.sh
scripts/install_hermes.sh
# Set up GCP ADC locally
gcloud auth application-default login
```

### Tests

```bash
uv run pytest                          # full suite
uv run pytest tests/test_rules.py -v   # just the rule tests
```

### Run the audit manually

```bash
# Full audit, saved to /tmp/finops/dry-run.db instead of the real DB
scripts/run_audit.sh --dry-run
# Same, with collector progress on stderr
FINOPS_VERBOSE=1 scripts/run_audit.sh --dry-run
# Full audit, saved to the real history DB
scripts/run_audit.sh
```

### `finops` CLI

```bash
# Collector targets as TSV
python3 -m finops targets
# One config value: db_path | environment_name | timezone | timeout_sec
python3 -m finops get db_path
# Evaluate collected JSON, save it and print the report
python3 -m finops run --run-dir DIR [--db PATH] [--run-id ID] [--started-at EPOCH]
# Read-only dashboard over the history DB (default 127.0.0.1:8650)
python3 -m finops web [--host HOST] [--port PORT] [--db PATH]
```

### Individual collectors (debugging)

```bash
export RUN_DIR=$(mktemp -d)
scripts/preflight.sh gcloud
scripts/audit_compute.sh dataproc_clusters moukda-lakehouse asia-southeast1
scripts/audit_compute.sh dataproc_batches  moukda-lakehouse asia-southeast1
scripts/audit_compute.sh gce               moukda-lakehouse
scripts/audit_storage.sh bigquery          moukda-lakehouse "bronze_revenue silver_revenue gold_revenue"
scripts/audit_storage.sh gcs               moukda-lakehouse
python3 -m finops run --run-dir "$RUN_DIR" --db /tmp/finops/debug.db
cat "$RUN_DIR/errors.jsonl"
```

### Hermes schedule

The job is `lakehouse-finops-auditor`, id `27f143f1b1ae`. On the server,
prefix each `hermes` command with `docker compose exec gateway` (from
`~/Hermes-Line/deploy`).

```bash
hermes cron list                          # show jobs and next run
hermes cron status                        # is the scheduler running?
hermes cron runs 27f143f1b1ae --limit 10  # recent executions
hermes cron run 27f143f1b1ae              # run now (sends a real LINE message)
hermes cron pause 27f143f1b1ae
hermes cron resume 27f143f1b1ae
hermes cron doctor                        # health check for scheduled jobs
ls ~/.hermes/cron/output/27f143f1b1ae/    # saved reports from past runs
```

## Deploy with Docker (Ubuntu server)

Hermes and the auditor run together in Docker on `192.168.1.49` (user
`prapon`). `deploy/docker-compose.yml` starts:

- `gateway`: Hermes (cron + LINE) with the auditor at `/opt/hermes-line`
- `dashboard`: Hermes dashboard on `127.0.0.1:9119` only
- `finops-web`: FinOps dashboard on `127.0.0.1:8650`, with only
  `~/.hermes/audit` mounted, read-only
- `finops-tunnel`: tunnel `hermes-finops`, `finops.praponb.com` →
  `localhost:8650` (`deploy/finops-tunnel.yml`), protected by Cloudflare
  Access app `finops` (`prapon@gmail.com`).

Hermes data lives in `/home/prapon/.hermes` (mounted at `/opt/data`).
Secrets go in `deploy/secrets/` and `deploy/.env`, both git-ignored:

| File | Contents |
| --- | --- |
| `deploy/.env` | copy of `.env.example` with the `hermes-finops` tunnel token |
| `deploy/secrets/gcp-sa.json` | key of `hermes-finops-auditor@moukda-lakehouse.iam.gserviceaccount.com` |

Least-privilege read-only IAM roles on project `moukda-lakehouse`:

- `roles/dataproc.viewer` (Dataproc clusters + Serverless Spark batches)
- `roles/bigquery.metadataViewer` (BigQuery dataset/table metadata, `$0` scan cost)
- `roles/storage.bucketViewer` (GCS bucket metadata & lifecycle policies)
- `roles/compute.viewer` (Compute Engine VM inventory)

### Operate

```bash
cd ~/Hermes-Line/deploy
docker compose ps
docker compose logs -f gateway
docker compose exec -u 1000:1000 gateway hermes cron list
docker compose exec -u 1000:1000 gateway /opt/hermes-line/scripts/run_audit.sh --dry-run
# Real run saved to the history DB, as the scheduler runs it, without LINE
docker compose exec -T -u hermes -e HOME=/opt/data gateway /opt/data/scripts/lakehouse_finops.sh
```

### Demo dashboard

An optional GCP demo dashboard (`Demo-Lakehouse`) can be built and run
separately from production using `demo/make_demo.py`:

```bash
uv run python demo/make_demo.py
```

### Backups

`deploy/backup.sh` runs `hermes backup` daily at 03:00 (host crontab) and
keeps the newest 7 zips in `/home/prapon/hermes-backups`.

## Project layout

```text
config/auditor.toml        GCP targets, thresholds, cost rates
finops/__main__.py         CLI (targets | get | run | web)
finops/config.py           TOML loader
finops/rules.py            GCP compute and storage rules + inventory summaries
finops/trends.py           rolling-baseline waste comparison
finops/report.py           LINE-sized report rendering
finops/web.py              read-only web dashboard (finops-web)
finops/db.py               SQLite schema and persistence
demo/make_demo.py          synthetic GCP data generator for demo mode
scripts/run_audit.sh       entrypoint: preflight → collect → evaluate → report
scripts/preflight.sh       gcloud credential check
scripts/audit_compute.sh   Module A collector (Dataproc, Serverless Spark, GCE)
scripts/audit_storage.sh   Module B collector (BigQuery metadata, GCS buckets)
scripts/lib.sh             shared shell helpers (timeouts, GCP REST GET)
scripts/install_hermes.sh  installs the Hermes wrapper script
deploy/                    Dockerfile + compose for the Ubuntu server
tests/                     pytest suite
```
