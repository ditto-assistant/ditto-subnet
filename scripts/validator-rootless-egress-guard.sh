#!/usr/bin/env bash
set -euo pipefail

# Host egress guard for the dedicated rootless validator sandbox daemon (#229).
#
# RootlessKit / slirp4netns / pasta egress from miner containers traverses the
# host OUTPUT chain under the empty `ditto-validator-sandbox` host UID. This
# guard installs a default-deny IPv4 + IPv6 policy that permits ONLY the local
# inference broker (and local OpenRouter compatibility shim) on the operator's
# non-loopback host gateway IPv4, and fast-fails all other IPv4 and IPv6
# destinations (metadata, RFC1918, CGNAT, loopback, and public internet) with
# TCP reset / ICMP unreachable.
#
# Modes:
#   (default)          Install/replace IPv4 filter, IPv4 nat, and IPv6 filter rules,
#                      verify them in the kernel, and update the freshness stamp.
#   --verify           Verify live IPv4 + IPv6 kernel rules without mutating them.
#   --watch            Continuously verify every GUARD_WATCH_INTERVAL_SECONDS (default 5s),
#                      reapplying immediately if a firewall reload flushes OUTPUT.
#   --check-freshness  Unprivileged read-only check that root verified the live rules
#                      within GUARD_FRESHNESS_MAX_AGE_SECONDS (default 15s).

mode="${1:-apply}"
case "$mode" in
  apply|--apply) mode="apply" ;;
  --verify|--watch|--check-freshness) ;;
  *)
    echo "usage: $0 [--apply|--verify|--watch|--check-freshness]" >&2
    exit 2
    ;;
esac

sandbox_user="${VALIDATOR_SANDBOX_USER:-ditto-validator-sandbox}"
broker_gateway="${DITTOBENCH_ROOTLESS_BROKER_GATEWAY_IP:-}"
broker_port="${DITTOBENCH_BROKER_PORT:-11436}"
openrouter_shim_port="${DITTOBENCH_OPENROUTER_SHIM_PORT:-11437}"
state_dir="${VALIDATOR_SANDBOX_GUARD_STATE_DIR:-/run/ditto-validator-sandbox-guard}"
stamp_file="${state_dir}/verified_at"
watch_interval="${GUARD_WATCH_INTERVAL_SECONDS:-5}"
freshness_max_age="${GUARD_FRESHNESS_MAX_AGE_SECONDS:-15}"

chain="DVS-SANDBOX-EGRESS"
nat_chain="DVS-OPENROUTER-SHIM"
v6_chain="DVS-SANDBOX-EGRESS6"

check_freshness() {
  if [[ ! -f "$stamp_file" || -L "$stamp_file" ]]; then
    echo "egress guard freshness stamp missing at $stamp_file" >&2
    return 1
  fi
  local owner_uid verified_at now age
  owner_uid="$(stat -c '%u' "$stamp_file" 2>/dev/null || true)"
  if [[ "$owner_uid" != "0" ]]; then
    echo "egress guard freshness stamp has unexpected owner uid: ${owner_uid:-unknown}" >&2
    return 1
  fi
  verified_at="$(tr -d '[:space:]' <"$stamp_file" 2>/dev/null || true)"
  if [[ ! "$verified_at" =~ ^[0-9]+$ ]]; then
    echo "egress guard freshness stamp is invalid" >&2
    return 1
  fi
  now="$(date +%s)"
  age=$(( now - verified_at ))
  if (( age < -5 || age > freshness_max_age )); then
    echo "egress guard freshness stamp is stale (age=${age}s, max=${freshness_max_age}s)" >&2
    return 1
  fi
  return 0
}

if [[ "$mode" == "--check-freshness" ]]; then
  check_freshness
  exit $?
fi

if [[ "$EUID" -ne 0 ]]; then
  echo "validator-rootless-egress-guard.sh must run as root" >&2
  exit 1
fi
if [[ ! "$sandbox_user" =~ ^[a-z_][a-z0-9_-]*$ ]]; then
  echo "invalid validator sandbox user: $sandbox_user" >&2
  exit 1
fi
for cmd in iptables ip6tables; do
  command -v "$cmd" >/dev/null || {
    echo "$cmd is required for the validator sandbox egress guard" >&2
    exit 1
  }
done
sandbox_uid="$(id -u "$sandbox_user")"

validate_apply_config() {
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
}

first_output_rule() {
  "$@" -S OUTPUT 2>/dev/null | awk '/^-A OUTPUT / { if (!seen++) print }'
}

verify_rules() {
  [[ "$(first_output_rule iptables)" == "-A OUTPUT -m owner --uid-owner ${sandbox_uid} -j ${chain}" ]] || return 1
  iptables -C "$chain" -p tcp -j REJECT --reject-with tcp-reset >/dev/null 2>&1 || return 1
  iptables -C "$chain" -j REJECT --reject-with icmp-port-unreachable >/dev/null 2>&1 || return 1
  [[ "$(first_output_rule iptables -t nat)" == "-A OUTPUT -m owner --uid-owner ${sandbox_uid} -j ${nat_chain}" ]] || return 1
  iptables -t nat -S "$nat_chain" 2>/dev/null | grep -Fq -- "-j REDIRECT" || return 1
  [[ "$(first_output_rule ip6tables)" == "-A OUTPUT -m owner --uid-owner ${sandbox_uid} -j ${v6_chain}" ]] || return 1
  ip6tables -C "$v6_chain" -p tcp -j REJECT --reject-with tcp-reset >/dev/null 2>&1 || return 1
  ip6tables -C "$v6_chain" -j REJECT --reject-with icmp6-port-unreachable >/dev/null 2>&1 || return 1
  return 0
}

write_freshness_stamp() {
  install -d -o root -g root -m 0755 "$state_dir"
  local tmp_stamp
  tmp_stamp="$(mktemp "${state_dir}/.verified_at.XXXXXX")"
  printf '%s\n' "$(date +%s)" >"$tmp_stamp"
  chmod 0644 "$tmp_stamp"
  mv -f -- "$tmp_stamp" "$stamp_file"
}

apply_rules() {
  validate_apply_config

  local replacement="${chain}-$$"
  local nat_replacement="${nat_chain}-$$"
  local v6_replacement="${v6_chain}-$$"

  # IPv4 filter chain: permit only established flows, the broker port, and the
  # local OpenRouter shim port (both direct on broker_gateway and post-REDIRECT
  # on 127.0.0.1). Fast-fail every other destination.
  iptables -F "$replacement" 2>/dev/null || true
  iptables -X "$replacement" 2>/dev/null || true
  iptables -N "$replacement"
  iptables -A "$replacement" -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
  iptables -A "$replacement" -p tcp -d "${broker_gateway}/32" --dport "$broker_port" -j ACCEPT
  iptables -A "$replacement" -p tcp -d "${broker_gateway}/32" --dport "$openrouter_shim_port" -j ACCEPT
  # nat OUTPUT REDIRECT rewrites ${broker_gateway}:443 to 127.0.0.1:$openrouter_shim_port
  # before filter OUTPUT runs; allow only that redirected loopback port before
  # rejecting all other loopback destinations.
  iptables -A "$replacement" -p tcp -d 127.0.0.1/32 --dport "$openrouter_shim_port" -j ACCEPT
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
  iptables -t nat -F "$nat_replacement" 2>/dev/null || true
  iptables -t nat -X "$nat_replacement" 2>/dev/null || true
  iptables -t nat -N "$nat_replacement"
  iptables -t nat -A "$nat_replacement" \
    -p tcp -d "${broker_gateway}/32" --dport 443 \
    -j REDIRECT --to-ports "$openrouter_shim_port"
  iptables -t nat -I OUTPUT 1 -m owner --uid-owner "$sandbox_uid" -j "$nat_replacement"
  while iptables -t nat -D OUTPUT -m owner --uid-owner "$sandbox_uid" -j "$nat_chain" 2>/dev/null; do :; done
  iptables -t nat -F "$nat_chain" 2>/dev/null || true
  iptables -t nat -X "$nat_chain" 2>/dev/null || true
  iptables -t nat -E "$nat_replacement" "$nat_chain"

  # IPv6 filter chain: fail closed on all IPv6 egress from the sandbox UID.
  ip6tables -F "$v6_replacement" 2>/dev/null || true
  ip6tables -X "$v6_replacement" 2>/dev/null || true
  ip6tables -N "$v6_replacement"
  ip6tables -A "$v6_replacement" -m limit --limit 12/min --limit-burst 20 \
    -j LOG --log-prefix 'ditto-sandbox-deny6 ' --log-level warning
  ip6tables -A "$v6_replacement" -p tcp -j REJECT --reject-with tcp-reset
  ip6tables -A "$v6_replacement" -j REJECT --reject-with icmp6-port-unreachable

  ip6tables -I OUTPUT 1 -m owner --uid-owner "$sandbox_uid" -j "$v6_replacement"
  while ip6tables -D OUTPUT -m owner --uid-owner "$sandbox_uid" -j "$v6_chain" 2>/dev/null; do :; done
  ip6tables -F "$v6_chain" 2>/dev/null || true
  ip6tables -X "$v6_chain" 2>/dev/null || true
  ip6tables -E "$v6_replacement" "$v6_chain"

  if ! verify_rules; then
    rm -f "$stamp_file"
    echo "failed to verify installed IPv4/IPv6 sandbox egress guard rules" >&2
    return 1
  fi
  write_freshness_stamp
}

case "$mode" in
  apply)
    trap 'rm -f "$stamp_file"' ERR
    apply_rules
    ;;
  --verify)
    verify_rules
    ;;
  --watch)
    validate_apply_config
    trap 'rm -f "$stamp_file"; exit 0' INT TERM
    while true; do
      if ! verify_rules; then
        echo "sandbox egress guard rules drifted or were flushed; reapplying" >&2
        if ! apply_rules; then
          rm -f "$stamp_file"
          exit 1
        fi
      else
        write_freshness_stamp
      fi
      sleep "$watch_interval"
    done
    ;;
esac
