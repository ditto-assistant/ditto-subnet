#!/usr/bin/env bash
set -euo pipefail

# Host egress guard for the dedicated rootless validator sandbox daemon (#229).
#
# RootlessKit / slirp4netns / pasta egress from miner containers traverses the
# host OUTPUT chain under the empty `ditto-validator-sandbox` host UID. This
# guard installs a default-deny policy that permits ONLY the local inference
# broker (and optional local OpenRouter compatibility shim) on the operator's
# non-loopback host gateway IPv4, and fast-fails all other destinations
# (metadata, RFC1918, CGNAT, loopback, and public internet) with TCP reset /
# ICMP unreachable.

sandbox_user="${VALIDATOR_SANDBOX_USER:-ditto-validator-sandbox}"
broker_gateway="${DITTOBENCH_ROOTLESS_BROKER_GATEWAY_IP:-}"
broker_port="${DITTOBENCH_BROKER_PORT:-11436}"
openrouter_shim_port="${DITTOBENCH_OPENROUTER_SHIM_PORT:-11437}"

if [[ "$EUID" -ne 0 ]]; then
  echo "validator-rootless-egress-guard.sh must run as root" >&2
  exit 1
fi
if [[ ! "$sandbox_user" =~ ^[a-z_][a-z0-9_-]*$ ]]; then
  echo "invalid validator sandbox user: $sandbox_user" >&2
  exit 1
fi
sandbox_uid="$(id -u "$sandbox_user")"

if [[ -z "$broker_gateway" ]]; then
  echo "DITTOBENCH_ROOTLESS_BROKER_GATEWAY_IP is required" >&2
  exit 1
fi
if ! python3 - "$broker_gateway" <<'PY'
import ipaddress
import sys

try:
    address = ipaddress.ip_address(sys.argv[1])
except ValueError:
    raise SystemExit(1)
if (
    address.version != 4
    or address.is_loopback
    or address.is_unspecified
    or address.is_multicast
    or address.is_link_local
):
    raise SystemExit(1)
PY
then
  echo "invalid DITTOBENCH_ROOTLESS_BROKER_GATEWAY_IP: $broker_gateway" >&2
  exit 1
fi

for port_name in broker_port openrouter_shim_port; do
  port_val="${!port_name}"
  if [[ ! "$port_val" =~ ^[0-9]+$ ]] || (( port_val < 1024 || port_val > 65535 )); then
    echo "invalid ${port_name}: ${port_val}" >&2
    exit 1
  fi
done

chain="DVS-SANDBOX-EGRESS"
replacement="${chain}-$$"
nat_chain="DVS-OPENROUTER-SHIM"
nat_replacement="${nat_chain}-$$"

iptables -N "$replacement"
iptables -A "$replacement" -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
iptables -A "$replacement" -p tcp -d "${broker_gateway}/32" --dport "$broker_port" -j ACCEPT
iptables -A "$replacement" -p tcp -d "${broker_gateway}/32" --dport "$openrouter_shim_port" -j ACCEPT
iptables -A "$replacement" -m limit --limit 12/min --limit-burst 20 \
  -j LOG --log-prefix 'ditto-sandbox-deny ' --log-level warning
for cidr in \
  10.0.0.0/8 \
  100.64.0.0/10 \
  127.0.0.0/8 \
  169.254.0.0/16 \
  172.16.0.0/12 \
  192.168.0.0/16; do
  iptables -A "$replacement" -p tcp -d "$cidr" -j REJECT --reject-with tcp-reset
  iptables -A "$replacement" -d "$cidr" -j REJECT --reject-with icmp-port-unreachable
done
iptables -A "$replacement" -p tcp -j REJECT --reject-with tcp-reset
iptables -A "$replacement" -j REJECT --reject-with icmp-port-unreachable

iptables -I OUTPUT 1 -m owner --uid-owner "$sandbox_uid" -j "$replacement"
while iptables -D OUTPUT -m owner --uid-owner "$sandbox_uid" -j "$chain" 2>/dev/null; do :; done
iptables -F "$chain" 2>/dev/null || true
iptables -X "$chain" 2>/dev/null || true
iptables -E "$replacement" "$chain"

# Redirect only traffic from the sandbox UID targeting the local broker gateway
# on port 443 (where inner containers resolve hardcoded openrouter.ai) to the
# validator's local TLS shim port. All other port 443 destinations remain denied.
iptables -t nat -N "$nat_replacement"
iptables -t nat -A "$nat_replacement" \
  -p tcp -d "${broker_gateway}/32" --dport 443 \
  -j REDIRECT --to-ports "$openrouter_shim_port"
iptables -t nat -I OUTPUT 1 -m owner --uid-owner "$sandbox_uid" -j "$nat_replacement"
while iptables -t nat -D OUTPUT -m owner --uid-owner "$sandbox_uid" -j "$nat_chain" 2>/dev/null; do :; done
iptables -t nat -F "$nat_chain" 2>/dev/null || true
iptables -t nat -X "$nat_chain" 2>/dev/null || true
iptables -t nat -E "$nat_replacement" "$nat_chain"
