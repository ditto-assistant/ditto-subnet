#!/usr/bin/env bash
# Read-only metadata audit for SN118 Platform PG backup Hippius sub-token secrets
# in the isolated `ditto-subnet` recovery project. Never reads secret payloads.
# Exits 0 when every enabled latest version is within --max-age-days, 2 otherwise.
set -euo pipefail

PROJECT="ditto-subnet"
MAX_AGE_DAYS=23

while [[ $# -gt 0 ]]; do
  case "$1" in
    --project)
      PROJECT="$2"
      shift 2
      ;;
    --max-age-days)
      MAX_AGE_DAYS="$2"
      shift 2
      ;;
    *)
      echo "Usage: $0 [--project ditto-subnet] [--max-age-days 23]" >&2
      exit 1
      ;;
  esac
done

[[ "$MAX_AGE_DAYS" =~ ^[0-9]+$ && "$MAX_AGE_DAYS" -ge 1 ]] || {
  echo "ERROR: --max-age-days must be a positive integer" >&2
  exit 1
}

SECRETS=(
  platform-pg-backup-hippius-access-key-id
  platform-pg-backup-hippius-secret-access-key
  platform-pg-backup-reader-access-key-id
  platform-pg-backup-reader-secret-access-key
)

NOW_EPOCH="$(date -u +%s)"
MAX_AGE_SECONDS=$((MAX_AGE_DAYS * 86400))
STALE=0
LOOKUP_ERR=0

printf '%-46s %-8s %-22s %-8s %s\n' "SECRET" "VERSION" "CREATED_UTC" "AGE_D" "STATUS"
for secret in "${SECRETS[@]}"; do
  rc=0
  line="$(
    gcloud secrets versions list "$secret" \
      --project="$PROJECT" \
      --filter="state=ENABLED" \
      --sort-by="~createTime" \
      --limit=1 \
      --format="value[separator=|](name.basename(),createTime)" 2>/dev/null
  )" || rc=$?
  if ((rc != 0)); then
    printf '%-46s %-8s %-22s %-8s %s\n' "$secret" "err" "-" "-" "LOOKUP_FAILED"
    LOOKUP_ERR=1
    continue
  fi
  if [[ -z "$line" ]]; then
    printf '%-46s %-8s %-22s %-8s %s\n' "$secret" "none" "-" "-" "MISSING_ENABLED_VERSION"
    STALE=1
    continue
  fi
  IFS='|' read -r version created <<<"$line"
  if [[ -z "$version" || -z "$created" ]]; then
    printf '%-46s %-8s %-22s %-8s %s\n' "$secret" "err" "-" "-" "PARSE_FAILED"
    LOOKUP_ERR=1
    continue
  fi
  parse_rc=0
  created_epoch="$(
    python3 -c 'import sys; from datetime import datetime; print(int(datetime.fromisoformat(sys.argv[1].replace("Z","+00:00")).timestamp()))' "$created" 2>/dev/null
  )" || parse_rc=$?
  if ((parse_rc != 0)) || [[ ! "$created_epoch" =~ ^[0-9]+$ ]]; then
    printf '%-46s %-8s %-22s %-8s %s\n' "$secret" "$version" "$created" "-" "PARSE_FAILED"
    LOOKUP_ERR=1
    continue
  fi
  age_seconds=$((NOW_EPOCH - created_epoch))
  age_days=$((age_seconds / 86400))
  if ((age_seconds > MAX_AGE_SECONDS)); then
    status="ROTATE_NOW"
    STALE=1
  else
    status="OK"
  fi
  printf '%-46s %-8s %-22s %-8s %s\n' "$secret" "$version" "$created" "$age_days" "$status"
done

if ((LOOKUP_ERR != 0)); then
  echo "ERROR: One or more Secret Manager lookups failed; check gcloud auth and IAM for project ${PROJECT}." >&2
  exit 1
fi
if ((STALE != 0)); then
  echo "ALERT: One or more PG backup Hippius tokens exceed ${MAX_AGE_DAYS}d age (30d sub-token horizon)." >&2
  exit 2
fi
