#!/usr/bin/env bash
set -euo pipefail

# Preflight verification for the host-rootless validator executor boundary (#229).
# Fails closed unless the host identity, subuid/subgid ranges, rootless daemon,
# isolated daemon label, classic image store, socket permissions, and egress
# guard are all active and verified.

sandbox_user="${VALIDATOR_SANDBOX_USER:-ditto-validator-sandbox}"
client_group="${VALIDATOR_SANDBOX_CLIENT_GROUP:-ditto-validator-sandbox-client}"
runtime_dir="${VALIDATOR_SANDBOX_RUNTIME_DIR:-/run/ditto-validator-sandbox}"
guard_unit="${VALIDATOR_SANDBOX_EGRESS_GUARD_UNIT:-ditto-validator-sandbox-egress-guard}"
socket_path="${runtime_dir}/docker.sock"
docker_host="unix://${socket_path}"

die() {
  printf 'preflight failed: %s\n' "$*" >&2
  exit 1
}

[[ "$EUID" -eq 0 ]] || die "must run as root"
id "$sandbox_user" >/dev/null 2>&1 || die "missing host user $sandbox_user"
getent group "$client_group" >/dev/null 2>&1 || die "missing client group $client_group"

# 1. Verify subuid/subgid ranges exist and user namespaces are enabled.
grep -q "^${sandbox_user}:" /etc/subuid || die "$sandbox_user missing from /etc/subuid"
grep -q "^${sandbox_user}:" /etc/subgid || die "$sandbox_user missing from /etc/subgid"
if [[ -r /proc/sys/kernel/unprivileged_userns_clone ]]; then
  [[ "$(cat /proc/sys/kernel/unprivileged_userns_clone)" == "1" ]] || \
    die "kernel.unprivileged_userns_clone must be 1"
fi

# 2. Verify sandbox user is NOT in the rootful docker group.
if id -nG "$sandbox_user" | tr ' ' '\n' | grep -qx 'docker'; then
  die "$sandbox_user must not belong to the rootful docker group"
fi

# 3. Verify egress guard systemd unit and live IPv4/IPv6 firewall rules.
systemctl is-active --quiet "${guard_unit}.service" || \
  die "${guard_unit}.service is not active"
sandbox_uid="$(id -u "$sandbox_user")"
iptables -C OUTPUT -m owner --uid-owner "$sandbox_uid" -j DVS-SANDBOX-EGRESS >/dev/null 2>&1 || \
  die "iptables OUTPUT jump to DVS-SANDBOX-EGRESS is missing"
iptables -t nat -C OUTPUT -m owner --uid-owner "$sandbox_uid" -j DVS-OPENROUTER-SHIM >/dev/null 2>&1 || \
  die "iptables nat OUTPUT jump to DVS-OPENROUTER-SHIM is missing"
ip6tables -C OUTPUT -m owner --uid-owner "$sandbox_uid" -j DVS-SANDBOX-EGRESS6 >/dev/null 2>&1 || \
  die "ip6tables OUTPUT jump to DVS-SANDBOX-EGRESS6 is missing"
if [[ -x /usr/local/libexec/ditto-validator-sandbox/validator-rootless-egress-guard.sh ]]; then
  /usr/local/libexec/ditto-validator-sandbox/validator-rootless-egress-guard.sh --verify || \
    die "validator-rootless-egress-guard.sh --verify failed"
  /usr/local/libexec/ditto-validator-sandbox/validator-rootless-egress-guard.sh --check-freshness || \
    die "validator-rootless-egress-guard.sh --check-freshness failed"
fi

# 4. Verify socket exists, is owned by sandbox_user:client_group, mode 0660.
[[ -S "$socket_path" ]] || die "rootless Docker socket missing at $socket_path"
sock_meta="$(stat -c '%U:%G:%a' "$socket_path")"
[[ "$sock_meta" == "${sandbox_user}:${client_group}:660" ]] || \
  die "unexpected socket ownership/mode: $sock_meta (expected ${sandbox_user}:${client_group}:660)"

# 5. Verify rootless mode, isolated daemon label, and classic image store.
sec_opts="$(runuser -u "$sandbox_user" -- env DOCKER_HOST="$docker_host" \
  docker info --format '{{json .SecurityOptions}}')" || die "rootless daemon unreachable"
printf '%s\n' "$sec_opts" | grep -q 'rootless' || \
  die "daemon at $docker_host does not advertise rootless mode"

labels="$(runuser -u "$sandbox_user" -- env DOCKER_HOST="$docker_host" \
  docker info --format '{{json .Labels}}')" || die "could not read daemon labels"
printf '%s\n' "$labels" | grep -q 'io.heyditto.dittobench.isolated=true' || \
  die "daemon at $docker_host lacks io.heyditto.dittobench.isolated=true label"

driver_status="$(runuser -u "$sandbox_user" -- env DOCKER_HOST="$docker_host" \
  docker info --format '{{json .DriverStatus}}')" || die "could not read driver status"
if printf '%s\n' "$driver_status" | grep -Fqi 'io.containerd.snapshotter.v1'; then
  die "rootless daemon must use the classic image store (--feature containerd-snapshotter=false)"
fi

printf 'preflight passed: rootless isolated validator daemon ready at %s\n' "$docker_host"
