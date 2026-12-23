#!/usr/bin/env bash
# Record the database host's real disk usage where Platform can read it.
#
# SQL cannot see the filesystem, and pg_database_size misses WAL and the text
# logs, which held more bytes than any table on 2026-12-23. Runs as postgres
# over the local socket, inserts one row, and changes nothing else.
set -euo pipefail

data_dir="${POSTGRES_DISK_PROBE_DATA_DIR:?POSTGRES_DISK_PROBE_DATA_DIR is required}"
log_dir="${POSTGRES_DISK_PROBE_LOG_DIR:?POSTGRES_DISK_PROBE_LOG_DIR is required}"
database="${POSTGRES_DISK_PROBE_DATABASE:?POSTGRES_DISK_PROBE_DATABASE is required}"
warn_percent="${POSTGRES_DISK_PROBE_WARN_PERCENT:-80}"

fail() {
  printf 'ditto-postgres-disk-probe: ERROR: %s\n' "$*" >&2
  exit 1
}

# The logs share the data filesystem today. If they are ever split, report the
# fuller of the two: either one filling up stops PostgreSQL or its host.
read -r total available < <(df -PB1 "$data_dir" "$log_dir" |
  awk 'NR>1 && $2>0 {free=$4/$2; if (!seen || free<least) {seen=1; least=free; row=$2 " " $4}} END {print row}')
# Files can vanish while du walks a live directory; its total is still good.
wal="$( (du -sB1 "$data_dir/pg_wal" 2>/dev/null || true) | awk 'NR==1 {print $1}')"
logs="$( (du -sB1 "$log_dir" 2>/dev/null || true) | awk 'NR==1 {print $1}')"
for value in "$total" "$available" "${wal:=0}" "${logs:=0}" "$warn_percent"; do
  [[ "$value" =~ ^[0-9]+$ ]] || fail "unexpected measurement '$value'"
done
((total > 0)) || fail "filesystem size is zero"

used_percent=$(((total - available) * 100 / total))
printf 'ditto-postgres-disk-probe: used=%s%% total=%s available=%s wal=%s logs=%s\n' \
  "$used_percent" "$total" "$available" "$wal" "$logs"
if ((used_percent >= warn_percent)); then
  # Journal priority 3 (err), so it stands out even if the insert below fails.
  printf '<3>ditto-postgres-disk-probe: DATABASE DISK %s%% FULL\n' "$used_percent" >&2
fi

psql -XAtq -v ON_ERROR_STOP=1 -d "$database" <<SQL
SET statement_timeout = '15s';
INSERT INTO database_disk_samples
  (source, database_bytes, filesystem_total_bytes, filesystem_available_bytes,
   wal_bytes, log_bytes)
VALUES ('host', pg_database_size(current_database()), $total, $available, $wal, $logs);
SQL
