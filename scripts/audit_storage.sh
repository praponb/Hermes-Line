#!/usr/bin/env bash
# Module B collector: GCP storage hygiene (BigQuery table metadata via REST API + Cloud Storage bucket policies).
# Writes $RUN_DIR/storage_*.json. Strictly read-only, zero BigQuery scan cost.
# Usage:
#   audit_storage.sh bigquery PROJECT "dataset1 dataset2 ..." (or "-" for all datasets)
#   audit_storage.sh gcs      PROJECT
set -euo pipefail
. "$(dirname "$0")/lib.sh"

case "$1" in
bigquery)
  project=$2 datasets=$3
  target="bigquery:$project"
  if [ "$datasets" = "-" ]; then
    ds_raw="$RUN_DIR/bq_datasets.raw.json"
    if ! gcp_get "https://bigquery.googleapis.com/bigquery/v2/projects/$project/datasets?maxResults=500" \
      >"$ds_raw" 2>"$RUN_DIR/err"; then
      note warn "$target" "datasets list failed: $(err_summary "$RUN_DIR/err")"
      exit 0
    fi
    datasets=$(jq -r '[(.datasets // [])[] | .datasetReference.datasetId] | join(" ")' "$ds_raw")
  fi
  rows="$RUN_DIR/storage_bq_$project.jsonl"
  : >"$rows"
  for ds in $datasets; do
    if past_deadline; then
      note warn "$target" "time limit reached; remaining datasets skipped"
      break
    fi
    tbl_list="$RUN_DIR/bq_tables_$ds.raw.json"
    if ! gcp_get "https://bigquery.googleapis.com/bigquery/v2/projects/$project/datasets/$ds/tables?maxResults=500" \
      >"$tbl_list" 2>"$RUN_DIR/err"; then
      note warn "$target" "tables list $ds failed: $(err_summary "$RUN_DIR/err")"
      continue
    fi
    jq -r '(.tables // [])[] | select(.type == "TABLE" or .type == "EXTERNAL") | .tableReference.tableId' \
      "$tbl_list" >"$RUN_DIR/bq_names"
    while read -r tbl; do
      [ -n "$tbl" ] || continue
      if past_deadline; then
        note warn "$target" "time limit reached; remaining tables skipped"
        break 2
      fi
      detail="$RUN_DIR/bq_detail.raw.json"
      if ! gcp_get "https://bigquery.googleapis.com/bigquery/v2/projects/$project/datasets/$ds/tables/$tbl" \
        >"$detail" 2>"$RUN_DIR/err"; then
        note warn "$target" "table metadata $ds.$tbl failed: $(err_summary "$RUN_DIR/err")"
        continue
      fi
      jq -nc --arg p "$project" --arg d "$ds" --arg t "$tbl" --slurpfile m "$detail" '
        ($m[0] // {}) as $r | {
          platform: "bigquery",
          resource_type: "table",
          project: $p,
          dataset: $d,
          table: "\($p).\($d).\($t)",
          table_type: ($r.type // "TABLE"),
          location: ($r.location // ""),
          num_bytes: (($r.numBytes // "0") | tonumber),
          num_long_term_bytes: (($r.numLongTermBytes // "0") | tonumber),
          num_rows: (($r.numRows // "0") | tonumber),
          last_modified_ms: (if $r.lastModifiedTime then ($r.lastModifiedTime | tonumber) else null end),
          partition_field: ($r.timePartitioning.field // $r.rangePartitioning.field // (if $r.timePartitioning then "_PARTITIONTIME" else null end)),
          partition_type: ($r.timePartitioning.type // (if $r.rangePartitioning then "RANGE" else null end)),
          clustering_fields: ($r.clustering.fields // [])
        }' >>"$rows"
    done <"$RUN_DIR/bq_names"
  done
  jq -s '.' "$rows" >"$RUN_DIR/storage_bigquery_$project.json"
  log "$target: $(jq length "$RUN_DIR/storage_bigquery_$project.json") tables"
  ;;
gcs)
  project=$2
  target="gcs:$project"
  raw="$RUN_DIR/gcs_buckets_$project.raw.json"
  if ! with_timeout "$CLI_TIMEOUT" gcloud storage buckets list --project "$project" \
    --format="json(name,location,storage_class,versioning_enabled,lifecycle_config,soft_delete_policy)" \
    --quiet >"$raw" 2>"$RUN_DIR/err"; then
    note warn "$target" "storage buckets list failed: $(err_summary "$RUN_DIR/err")"
    exit 0
  fi
  jq --arg p "$project" '[.[] | {
      platform: "gcs",
      resource_type: "bucket",
      project: $p,
      bucket_name: .name,
      table: ("gs://" + .name),
      location: (.location // ""),
      storage_class: (.storage_class // "STANDARD"),
      versioning_enabled: (.versioning_enabled // false),
      lifecycle_rules: ((.lifecycle_config.rule // []) | length),
      soft_delete_seconds: ((.soft_delete_policy.retentionDurationSeconds // "0") | tonumber)
    }]' "$raw" >"$RUN_DIR/storage_gcs_$project.json"
  log "$target: $(jq length "$RUN_DIR/storage_gcs_$project.json") buckets"
  ;;
*)
  echo "usage: audit_storage.sh bigquery PROJECT \"ds1 ds2\" | gcs PROJECT" >&2
  exit 64
  ;;
esac
