#!/usr/bin/env bash
# Hermes cron entrypoint: preflight → GCP collect → evaluate/persist → triage report on stdout.
# Hermes (--no-agent) delivers stdout to LINE verbatim; a non-zero exit becomes a failure alert.
# Usage: scripts/run_audit.sh [--dry-run]    (--dry-run persists to /tmp/finops/dry-run.db instead)
set -euo pipefail

REPO=$(cd "$(dirname "$0")/.." && pwd)
SCRIPTS="$REPO/scripts"
. "$SCRIPTS/lib.sh"
cd "$REPO"

DB_PATH=$(python3 -m finops get db_path)
if [ "${1:-}" = "--dry-run" ]; then
  DB_PATH=/tmp/finops/dry-run.db
fi

STARTED=$(date +%s)
TIMEOUT=$(python3 -m finops get timeout_sec)
# Collectors stop starting new work a minute before the hard limit to leave time for the report.
export FINOPS_DEADLINE=$((STARTED + TIMEOUT - 60))
export RUN_DIR="/tmp/finops/$(date +%Y%m%d_%H%M%S)_$$"
mkdir -p "$RUN_DIR"
chmod 700 "$RUN_DIR"
trap 'rm -rf "$RUN_DIR"' EXIT

python3 -m finops targets >"$RUN_DIR/targets.tsv"
if "$SCRIPTS/preflight.sh" gcloud; then
  while IFS=$'\t' read -r kind a b c; do
    case "$kind" in
    dataproc_clusters)
      "$SCRIPTS/audit_compute.sh" dataproc_clusters "$a" "$b" || note warn "dataproc:$a/$b" "cluster collector crashed"
      ;;
    dataproc_batches)
      "$SCRIPTS/audit_compute.sh" dataproc_batches "$a" "$b" || note warn "dataproc-serverless:$a/$b" "batch collector crashed"
      ;;
    gce)
      "$SCRIPTS/audit_compute.sh" gce "$a" || note warn "gce:$a" "compute collector crashed"
      ;;
    bigquery)
      "$SCRIPTS/audit_storage.sh" bigquery "$a" "$b" || note warn "bigquery:$a" "storage collector crashed"
      ;;
    gcs)
      "$SCRIPTS/audit_storage.sh" gcs "$a" || note warn "gcs:$a" "bucket collector crashed"
      ;;
    esac
  done <"$RUN_DIR/targets.tsv"
fi

python3 -m finops run --run-dir "$RUN_DIR" --db "$DB_PATH" --started-at "$STARTED"
