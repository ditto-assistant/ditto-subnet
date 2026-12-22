#!/usr/bin/env bash
set -euo pipefail

# Provision a dedicated host-rootless Docker daemon for SN118 validator scoring (#229).
#
# Runs as a dedicated empty host identity (`ditto-validator-sandbox`) with zero
# wallet, cloud, or Platform credentials. Preserves the classic Docker image
# store (`--feature containerd-snapshotter=false`) for Docker 24/29 portable
# screened-image IDs and installs the host egress guard before starting dockerd.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

sandbox_user="${VALIDATOR_SANDBOX_USER:-ditto-validator-sandbox}"
sandbox_group="${VALIDATOR_SANDBOX_GROUP:-ditto-validator-sandbox}"
client_group="${VALIDATOR_SANDBOX_CLIENT_GROUP:-ditto-validator-sandbox-client}"
sandbox_home="${VALIDATOR_SANDBOX_HOME:-/var/lib/ditto-validator-sandbox}"
runtime_dir="${VALIDATOR_SANDBOX_RUNTIME_DIR:-/run/ditto-validator-sandbox}"
unit="${VALIDATOR_SANDBOX_UNIT:-ditto-validator-sandbox-docker}"
guard_unit="${VALIDATOR_SANDBOX_EGRESS_GUARD_UNIT:-ditto-validator-sandbox-egress-guard}"
daemon_memory_max="${VALIDATOR_SANDBOX_DAEMON_MEMORY_MAX:-48G}"
daemon_tasks_max="${VALIDATOR_SANDBOX_DAEMON_TASKS_MAX:-8192}"
broker_gateway="${DITTOBENCH_ROOTLESS_BROKER_GATEWAY_IP:-}"
broker_port="${DITTOBENCH_BROKER_PORT:-11436}"
openrouter_shim_port="${DITTOBENCH_OPENROUTER_SHIM_PORT:-11437}"

if [[ "$EUID" -ne 0 ]]; then
  echo "install-validator-rootless-docker.sh must run as root" >&2
  exit 1
fi
for value in "$sandbox_user" "$sandbox_group" "$client_group" "$unit" "$guard_unit"; do
  if [[ ! "$value" =~ ^[a-z_][a-z0-9_-]*$ ]]; then
    echo "invalid validator sandbox identity: $value" >&2
    exit 1
  fi
done
if [[ "$sandbox_home" != /var/lib/ditto-validator-sandbox || "$runtime_dir" != /run/ditto-validator-sandbox ]]; then
  echo "validator sandbox paths must stay at their canonical locations" >&2
  exit 1
fi
if [[ -z "$broker_gateway" ]]; then
  echo "DITTOBENCH_ROOTLESS_BROKER_GATEWAY_IP is required (non-loopback host gateway IPv4)" >&2
  exit 1
fi
for cmd in docker dockerd-rootless.sh newuidmap newgidmap iptables ip6tables python3; do
  command -v "$cmd" >/dev/null || {
    echo "$cmd is required for the rootless validator executor" >&2
    exit 1
  }
done
if ! command -v slirp4netns >/dev/null && ! command -v pasta >/dev/null; then
  echo "either slirp4netns or pasta is required for rootless Docker networking" >&2
  exit 1
fi

getent group "$sandbox_group" >/dev/null || groupadd --system "$sandbox_group"
getent group "$client_group" >/dev/null || groupadd --system "$client_group"
if ! id "$sandbox_user" >/dev/null 2>&1; then
  useradd --create-home --home-dir "$sandbox_home" --shell /usr/sbin/nologin \
    --gid "$sandbox_group" "$sandbox_user"
fi
usermod -G "$sandbox_group" "$sandbox_user"

uid="$(id -u "$sandbox_user")"
client_gid="$(getent group "$client_group" | cut -d: -f3)"
user_runtime_dir="/run/user/$uid"
docker_host="unix://$runtime_dir/docker.sock"
daemon_root="$sandbox_home/docker"
daemon_exec_root="$user_runtime_dir/ditto-validator-sandbox-exec"
rootless_dockerd="$(command -v dockerd-rootless.sh)"

if ! grep -q "^${sandbox_user}:" /etc/subuid; then
  usermod --add-subuids 200000-265535 "$sandbox_user"
fi
if ! grep -q "^${sandbox_user}:" /etc/subgid; then
  usermod --add-subgids 200000-265535 "$sandbox_user"
fi

loginctl enable-linger "$sandbox_user"
systemctl start "user@${uid}.service"
user_systemctl=(
  runuser -u "$sandbox_user" -- env
  "HOME=$sandbox_home"
  "XDG_RUNTIME_DIR=$user_runtime_dir"
  "DBUS_SESSION_BUS_ADDRESS=unix:path=$user_runtime_dir/bus"
  systemctl --user
)

install -d -o "$sandbox_user" -g "$sandbox_group" -m 0751 "$sandbox_home"
install -d -o "$sandbox_user" -g "$sandbox_group" -m 0750 "$daemon_root" "$daemon_root/data"
install -d -o "$sandbox_user" -g "$client_group" -m 0750 "$runtime_dir"
# Scorer-owned directories shared with dittobench-api (uid/gid 65532):
# - openrouter-shim-ca is 0755 so the rootless daemon can bind-mount the public CA bundle read-only.
# - private-artifacts is 0700 owned exclusively by 65532:65532 (never mounted into miners).
install -d -o 65532 -g 65532 -m 0755 "$sandbox_home/openrouter-shim-ca"
install -d -o 65532 -g 65532 -m 0700 "$sandbox_home/private-artifacts"

cat >"$daemon_root/daemon.json" <<'JSON'
{
  "builder": {
    "gc": {
      "enabled": true,
      "defaultKeepStorage": "40GB"
    }
  },
  "features": {
    "containerd-snapshotter": false
  },
  "labels": [
    "io.heyditto.dittobench.isolated=true"
  ],
  "log-driver": "local",
  "log-opts": {
    "compress": "false",
    "max-size": "8m",
    "max-file": "1"
  },
  "ipv6": false,
  "no-new-privileges": true
}
JSON
chown "$sandbox_user:$sandbox_group" "$daemon_root/daemon.json"
chmod 0640 "$daemon_root/daemon.json"

install -d -o root -g root -m 0755 /usr/local/libexec/ditto-validator-sandbox
install -o root -g root -m 0755 \
  "$SCRIPT_DIR/validator-rootless-egress-guard.sh" \
  /usr/local/libexec/ditto-validator-sandbox/validator-rootless-egress-guard.sh

install -d -o root -g root -m 0755 /etc/tmpfiles.d
cat >/etc/tmpfiles.d/ditto-validator-sandbox.conf <<EOF
d ${runtime_dir} 0750 ${sandbox_user} ${client_group} -
d /run/ditto-validator-sandbox-guard 0755 root root -
EOF
chmod 0644 /etc/tmpfiles.d/ditto-validator-sandbox.conf
systemd-tmpfiles --create /etc/tmpfiles.d/ditto-validator-sandbox.conf

cat >"/etc/systemd/system/${guard_unit}.service" <<EOF
[Unit]
Description=Egress guard for Ditto rootless validator sandbox
Before=network-online.target
After=network-pre.target ufw.service firewalld.service netfilter-persistent.service
ReloadPropagatedFrom=ufw.service firewalld.service netfilter-persistent.service

[Service]
Type=simple
Environment=VALIDATOR_SANDBOX_USER=${sandbox_user}
Environment=DITTOBENCH_ROOTLESS_BROKER_GATEWAY_IP=${broker_gateway}
Environment=DITTOBENCH_BROKER_PORT=${broker_port}
Environment=DITTOBENCH_OPENROUTER_SHIM_PORT=${openrouter_shim_port}
ExecStartPre=/usr/local/libexec/ditto-validator-sandbox/validator-rootless-egress-guard.sh
ExecStart=/usr/local/libexec/ditto-validator-sandbox/validator-rootless-egress-guard.sh --watch
ExecReload=/usr/local/libexec/ditto-validator-sandbox/validator-rootless-egress-guard.sh
ExecStopPost=/bin/rm -f /run/ditto-validator-sandbox-guard/verified_at
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF
chmod 0644 "/etc/systemd/system/${guard_unit}.service"
systemctl daemon-reload
systemctl enable --now "${guard_unit}.service"
systemctl restart "${guard_unit}.service"

user_unit_dir="$sandbox_home/.config/systemd/user"
unit_file="$user_unit_dir/${unit}.service"
install -d -o "$sandbox_user" -g "$sandbox_group" -m 0700 \
  "$sandbox_home/.config" "$sandbox_home/.config/systemd" "$user_unit_dir"
tmp_unit="$(mktemp)"
trap 'rm -f "$tmp_unit"' EXIT
cat >"$tmp_unit" <<EOF
[Unit]
Description=Dedicated rootless Docker daemon for Ditto SN118 validator sandbox
Documentation=https://docs.docker.com/engine/security/rootless/

[Service]
Type=notify
NotifyAccess=all
Environment=HOME=${sandbox_home}
Environment=XDG_RUNTIME_DIR=${user_runtime_dir}
Environment=DBUS_SESSION_BUS_ADDRESS=unix:path=${user_runtime_dir}/bus
Environment=DOCKER_HOST=${docker_host}
ExecStartPre=/usr/bin/systemctl is-active --quiet ${guard_unit}.service
ExecStartPre=/usr/local/libexec/ditto-validator-sandbox/validator-rootless-egress-guard.sh --check-freshness
ExecStart=${rootless_dockerd} --host=${docker_host} --group=${client_group} --data-root=${daemon_root}/data --exec-root=${daemon_exec_root} --pidfile=${user_runtime_dir}/ditto-validator-sandbox.pid --config-file=${daemon_root}/daemon.json --feature containerd-snapshotter=false --label io.heyditto.dittobench.isolated=true
ExecStartPost=/bin/chgrp ${client_group} ${runtime_dir}/docker.sock
ExecStartPost=/bin/chmod 0660 ${runtime_dir}/docker.sock
Restart=always
RestartSec=5
TimeoutStartSec=120
TimeoutStopSec=60
KillMode=mixed
Delegate=yes
TasksMax=${daemon_tasks_max}
MemoryMax=${daemon_memory_max}
LimitNOFILE=1048576

[Install]
WantedBy=default.target
EOF
install -o "$sandbox_user" -g "$sandbox_group" -m 0644 "$tmp_unit" "$unit_file"
rm -f "$tmp_unit"
trap - EXIT

"${user_systemctl[@]}" daemon-reload
"${user_systemctl[@]}" enable --now "$unit"

for _attempt in $(seq 1 30); do
  if runuser -u "$sandbox_user" -- env DOCKER_HOST="$docker_host" \
    docker info --format '{{json .SecurityOptions}}' 2>/dev/null | grep -q 'rootless' && \
    runuser -u "$sandbox_user" -- env DOCKER_HOST="$docker_host" \
      docker info --format '{{json .Labels}}' 2>/dev/null | grep -q 'io.heyditto.dittobench.isolated=true'; then
    break
  fi
  sleep 1
done

runuser -u "$sandbox_user" -- env DOCKER_HOST="$docker_host" \
  docker info --format '{{json .SecurityOptions}}' | grep -q 'rootless'
runuser -u "$sandbox_user" -- env DOCKER_HOST="$docker_host" \
  docker info --format '{{json .Labels}}' | grep -q 'io.heyditto.dittobench.isolated=true'

# Ensure the sandbox user can never touch a rootful host Docker daemon.
gpasswd -d "$sandbox_user" docker >/dev/null 2>&1 || true

printf 'DOCKER_HOST=%s\n' "$docker_host"
printf 'DITTO_VALIDATOR_SANDBOX_CLIENT_GID=%s\n' "$client_gid"
printf 'DITTOBENCH_ROOTLESS_BROKER_GATEWAY_IP=%s\n' "$broker_gateway"
