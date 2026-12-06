#!/usr/bin/env bash
# Module A collector: GCP compute (Dataproc clusters, Dataproc Serverless Spark batches, GCE VMs).
# Normalizes into $RUN_DIR/compute_*.json. Read-only.
# Usage:
#   audit_compute.sh dataproc_clusters PROJECT REGION
#   audit_compute.sh dataproc_batches  PROJECT REGION
#   audit_compute.sh gce               PROJECT
set -euo pipefail
. "$(dirname "$0")/lib.sh"

case "$1" in
dataproc_clusters)
  project=$2 region=$3
  target="dataproc:$project/$region"
  raw="$RUN_DIR/dp_clusters_$region.raw.json"
  if ! with_timeout "$CLI_TIMEOUT" gcloud dataproc clusters list --project "$project" --region "$region" \
    --format=json --quiet >"$raw" 2>"$RUN_DIR/err"; then
    if grep -q SERVICE_DISABLED "$RUN_DIR/err"; then
      note info "$target" "Dataproc API not enabled; nothing to audit"
      echo '[]' >"$RUN_DIR/compute_dataproc_clusters_$region.json"
    else
      note warn "$target" "dataproc clusters list failed: $(err_summary "$RUN_DIR/err")"
    fi
    exit 0
  fi
  jq --arg p "$project" --arg r "$region" '[.[] | {
      platform: "dataproc",
      project: $p,
      region: $r,
      cluster_id: .clusterUuid,
      cluster_name: .clusterName,
      state: .status.state,
      state_start_time: .status.stateStartTime,
      num_workers: (.config.workerConfig.numInstances // 0),
      master_machine_type: (.config.masterConfig.machineTypeUri // "" | split("/") | last),
      worker_machine_type: (.config.workerConfig.machineTypeUri // "" | split("/") | last),
      idle_delete_ttl: .config.lifecycleConfig.idleDeleteTtl
    }]' "$raw" >"$RUN_DIR/compute_dataproc_clusters_$region.json"
  log "$target: $(jq length "$RUN_DIR/compute_dataproc_clusters_$region.json") clusters"
  ;;
dataproc_batches)
  project=$2 region=$3
  target="dataproc-serverless:$project/$region"
  raw="$RUN_DIR/dp_batches_$region.raw.json"
  if ! with_timeout "$CLI_TIMEOUT" gcloud dataproc batches list --project "$project" --region "$region" \
    --limit=50 --format=json --quiet >"$raw" 2>"$RUN_DIR/err"; then
    if grep -q SERVICE_DISABLED "$RUN_DIR/err"; then
      note info "$target" "Dataproc Serverless API not enabled; nothing to audit"
      echo '[]' >"$RUN_DIR/compute_dataproc_batches_$region.json"
    else
      note warn "$target" "dataproc batches list failed: $(err_summary "$RUN_DIR/err")"
    fi
    exit 0
  fi
  jq --arg p "$project" --arg r "$region" '[.[] | {
      platform: "dataproc-serverless",
      project: $p,
      region: $r,
      cluster_id: (.uuid // (.name | split("/") | last)),
      cluster_name: (.name | split("/") | last),
      state: (.state // "UNKNOWN"),
      create_time: .createTime,
      state_time: .stateTime,
      milli_dcu_seconds: ((.runtimeInfo.approximateUsage.milliDcuSeconds // "0") | tonumber),
      shuffle_gb_seconds: ((.runtimeInfo.approximateUsage.shuffleStorageGbSeconds // "0") | tonumber)
    }]' "$raw" >"$RUN_DIR/compute_dataproc_batches_$region.json"
  log "$target: $(jq length "$RUN_DIR/compute_dataproc_batches_$region.json") serverless batches"
  ;;
gce)
  project=$2
  target="gce:$project"
  raw="$RUN_DIR/gce_$project.raw.json"
  if ! with_timeout "$CLI_TIMEOUT" gcloud compute instances list --project "$project" \
    --format=json --quiet >"$raw" 2>"$RUN_DIR/err"; then
    if grep -qE 'SERVICE_DISABLED|accessNotConfigured' "$RUN_DIR/err"; then
      note info "$target" "Compute Engine API not enabled; nothing to audit"
      echo '[]' >"$RUN_DIR/compute_gce_$project.json"
    else
      note warn "$target" "compute instances list failed: $(err_summary "$RUN_DIR/err")"
    fi
    exit 0
  fi
  jq --arg p "$project" '[.[] | {
      platform: "gce",
      project: $p,
      zone: (.zone // "" | split("/") | last),
      cluster_id: (.id | tostring),
      cluster_name: .name,
      state: (.status // "UNKNOWN"),
      machine_type: (.machineType // "" | split("/") | last),
      last_start_timestamp: .lastStartTimestamp,
      creation_timestamp: .creationTimestamp
    }]' "$raw" >"$RUN_DIR/compute_gce_$project.json"
  log "$target: $(jq length "$RUN_DIR/compute_gce_$project.json") GCE instances"
  ;;
*)
  echo "usage: audit_compute.sh dataproc_clusters PROJECT REGION | dataproc_batches PROJECT REGION | gce PROJECT" >&2
  exit 64
  ;;
esac
