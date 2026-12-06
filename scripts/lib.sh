# Shared helpers for the GCP FinOps collectors. Sourced, not executed. Bash 3.2 compatible (macOS /bin/bash).
# Callers must export RUN_DIR (ephemeral buffer dir) and may export FINOPS_DEADLINE (epoch seconds).

CLI_TIMEOUT=${CLI_TIMEOUT:-120}
export CLOUDSDK_METRICS_ENVIRONMENT="${CLOUDSDK_METRICS_ENVIRONMENT:-datacloud.hermes}"

log() {
  [ -n "${FINOPS_VERBOSE:-}" ] && printf '[finops %s] %s\n' "$(date +%H:%M:%S)" "$*" >&2
  return 0
}

# with_timeout SECS CMD... : run CMD with stdin closed; SIGALRM kills it after SECS (macOS has no timeout(1)).
with_timeout() {
  local secs=$1
  shift
  perl -e 'alarm shift; exec @ARGV or die "exec $ARGV[0]: $!\n"' "$secs" "$@" </dev/null
}

# note LEVEL TARGET MESSAGE : record a collection problem for the report (level: warn | info).
note() {
  jq -nc --arg level "$1" --arg target "$2" --arg message "$3" \
    '{level: $level, target: $target, message: $message}' >>"$RUN_DIR/errors.jsonl"
}

# err_summary FILE : first non-empty line of a CLI error, trimmed for the report.
err_summary() {
  local line
  line=$(grep -v '^[[:space:]]*$' "$1" 2>/dev/null | head -1 | cut -c1-160)
  printf '%s' "${line:-no error output}"
}

past_deadline() {
  [ "$(date +%s)" -ge "${FINOPS_DEADLINE:-9999999999}" ]
}

# gcp_token : fetch and cache a short-lived OAuth access token for REST API calls (never printed to logs).
gcp_token() {
  if [ -z "${_GCP_TOKEN:-}" ]; then
    _GCP_TOKEN=$(with_timeout 60 gcloud auth print-access-token --quiet 2>"$RUN_DIR/token.err") || return 1
  fi
  printf '%s' "$_GCP_TOKEN"
}

# gcp_get URL : authenticated read-only GET against a Google Cloud REST endpoint.
gcp_get() {
  local url=$1 token
  token=$(gcp_token) || return 1
  with_timeout "$CLI_TIMEOUT" curl -fsS \
    -H "Authorization: Bearer $token" \
    -H "Accept: application/json" \
    "$url"
}
