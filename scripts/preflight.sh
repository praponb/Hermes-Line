#!/usr/bin/env bash
# Verify ambient gcloud credentials before collecting.
# Usage: preflight.sh gcloud
# Exit 0 when usable; otherwise records a note and exits 1. Tokens never reach stdout.
set -euo pipefail
. "$(dirname "$0")/lib.sh"

err="$RUN_DIR/preflight.err"
case "${1:-gcloud}" in
gcloud)
  if ! command -v gcloud >/dev/null; then
    note warn "gcp" "gcloud not on PATH; audit skipped"
    exit 1
  fi
  if ! with_timeout 60 gcloud auth print-access-token --quiet >/dev/null 2>"$err"; then
    note warn "gcp" "gcloud auth check failed: $(err_summary "$err")"
    exit 1
  fi
  ;;
*)
  echo "usage: preflight.sh gcloud" >&2
  exit 64
  ;;
esac
log "preflight ok: ${1:-gcloud}"
