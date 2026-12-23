#!/usr/bin/env bash
# Fixed-target, read-only PostgreSQL recovery diagnostics. No SQL, credentials,
# restart, promotion, WAL modification, or arbitrary remote command surface.
set -euo pipefail
# --disk-only prints sizes only (no log or journal text), so its output is safe
# in a public workflow log.
mode=full
[[ "${1:-}" == --disk-only ]] && { mode=disk; shift; }
[[ $# == 0 ]] || { echo 'usage: inspect_platform_postgres.sh [--disk-only]' >&2; exit 2; }
readonly remote_command="mode=$mode
"$(cat <<'REMOTE'
set -eu
date -u
printf '\nFilesystem capacity\n'
df -hT / /var/lib/postgresql /opt/ditto 2>/dev/null || true
df -i / /var/lib/postgresql /opt/ditto 2>/dev/null || true
df -P / | awk 'NR==2 {sub("%","",$5); print "disk_used_percent=" $5}'
printf '\nKnown disk buckets (same filesystem only)\n'
# Fixed paths, depth-bounded, sizes only: this names what fills the disk
# without a free-form shell. pg_wal and base are the cluster; the rest is not.
for p in \
    /var/lib/postgresql/17/main/base \
    /var/lib/postgresql/17/main/pg_wal \
    /var/lib/postgresql/17/main/base/pgsql_tmp \
    /opt/ditto/logs/postgresql \
    /opt/ditto/pgdata \
    /var/log /var/log/journal /var/log/postgresql \
    /var/cache/apt /var/tmp /var/backups /var/lib/docker \
    /root /home /opt /usr /srv
do
    sudo -n test -e "$p" || continue
    sudo -n timeout 60 du -xsh "$p" 2>/dev/null || true
done
printf '\nCollector log files: count, total MB, oldest day\n'
sudo -n find /opt/ditto/logs/postgresql -maxdepth 1 -type f -printf '%TY-%Tm-%Td %s\n' 2>/dev/null \
    | sort | awk 'NR==1 {first=$1} {n++; s+=$2} END {printf "%d %.0f %s\n", n, s/1048576, first}'
printf '\nHousekeeping units\n'
for unit in ditto-postgres-log-gc.timer ditto-postgres-disk-probe.timer ditto-postgres-backup.service; do
    systemctl show "$unit" -p Id,LoadState,ActiveState,Result,ExecMainExitTimestamp --no-pager 2>/dev/null | paste -sd' ' - || true
done
[ "$mode" = disk ] && exit 0
printf '\nLargest directories (depth 4, same filesystem)\n'
sudo -n timeout 120 du -xm --max-depth=4 / 2>/dev/null | sort -rn | head -25 || true
printf '\nDeleted files still held open (MB)\n'
sudo -n find /proc/[0-9]*/fd -lname '*(deleted)' -printf '%p\n' 2>/dev/null \
    | while read -r fd; do sudo -n stat -Lc '%s %d:%i' "$fd" 2>/dev/null || true; done \
    | sort -u -k2,2 | awk '{s+=$1} END {printf "%.0f\n", s/1048576}'
printf '\nPostgreSQL clusters\n'
sudo -n pg_lsclusters
printf '\nReadiness\n'
pg_isready -h 127.0.0.1 -p 5432 -t 5 || true
printf '\nPostgreSQL service state\n'
systemctl is-active postgresql || true
printf '\nBounded recovery log diagnostics\n'
sudo -n python3 - <<'PY'
from pathlib import Path
import re
pattern = re.compile(r'\b(?:LOG|FATAL|PANIC):\s+(?:the database system|database system|redo |checkpoint|recovery|invalid checkpoint|could not (?:write|fsync|open|locate)|server process|startup process|terminating any other active server processes|all server processes terminated|remaining connection slots)')
for root in [Path('/opt/ditto/logs/postgresql'), Path('/var/log/postgresql')]:
    if not root.is_dir():
        continue
    paths = sorted((p for p in root.iterdir() if p.is_file() and not p.is_symlink() and p.suffix == '.log'), key=lambda p:p.stat().st_mtime, reverse=True)[:2]
    for path in paths:
        print(str(path))
        with path.open('rb') as stream:
            stream.seek(max(0,path.stat().st_size-4*1024*1024))
            rows=stream.read().decode(errors='replace').splitlines()
        for row in [r for r in rows if pattern.search(r) and 'STATEMENT:' not in r][-60:]:
            print(row[:1200])
PY
REMOTE
)
exec gcloud compute ssh ditto-pg-platform --project=ditto-app-dev --zone=us-central1-a --tunnel-through-iap --quiet --command="$remote_command"
