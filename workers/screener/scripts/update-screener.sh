#!/usr/bin/env bash
set -euo pipefail

# Exact-commit, rollback-capable deployment for the isolated production worker.

SCREENER_ROOT="${SCREENER_ROOT:-/opt/ditto/screener}"
SCREENER_USER="${SCREENER_USER:-deploy}"
SCREENER_GROUP="${SCREENER_GROUP:-ditto}"
SCREENER_UNIT="${SCREENER_UNIT:-ditto-screener}"
SCREENER_EXPECTED_SHA="${SCREENER_EXPECTED_SHA:?missing SCREENER_EXPECTED_SHA}"
SCREENER_UV_BIN="${SCREENER_UV_BIN:-/usr/local/bin/uv}"
SCREENER_REPOSITORY_URL="${SCREENER_REPOSITORY_URL:-git@github.com:ditto-assistant/ditto-subnet.git}"
SCREENER_CACHE_GC_INTERVAL_SECONDS="${SCREENER_CACHE_GC_INTERVAL_SECONDS:-3600}"
SCREENER_CACHE_KEEP_STORAGE="${SCREENER_CACHE_KEEP_STORAGE:-40GB}"
SCREENER_GCP_PROJECT="${SCREENER_GCP_PROJECT:-ditto-app-dev}"
SCREENER_SOURCE_REVIEW_SECRET_ID="${SCREENER_SOURCE_REVIEW_SECRET_ID:-validator-openrouter-key}"
SCREENER_DNS_PROBE_IMAGE="${SCREENER_DNS_PROBE_IMAGE:-python:3.12-alpine@sha256:b658b05ce9c4eb97ec6fc19424818a1f31993659c2b505a532f470e83807815d}"

checkout="$SCREENER_ROOT/src"
source_dir="$checkout/workers/screener"
venv="$source_dir/.venv"
env_file="$SCREENER_ROOT/screener.env"
unit_source="$source_dir/deploy/ditto-screener.service"
unit_file="/etc/systemd/system/${SCREENER_UNIT}.service"
gc_state_dir="$SCREENER_ROOT/state"
gc_marker="$gc_state_dir/last-cache-gc"
# SHA the currently-active, health-verified process is running. Written ONLY
# after a restart passes health + the post-restart SHA check, so it is proof of
# what is RUNNING — unlike git HEAD, which a run interrupted between `reset` and
# a healthy restart leaves pointing at a not-yet-running commit.
deployed_marker="$gc_state_dir/deployed-sha"
l2_mode_marker="$gc_state_dir/deployed-l2-mode"
secret_dir="$SCREENER_ROOT/secrets"
source_review_key="$secret_dir/source-review-openrouter.key"
lock_file="$(dirname "$SCREENER_ROOT")/.screener-deploy.lock"
l2_analyzer_image="ditto-screener-l2-analyzer:active"

if [[ "${EUID}" -ne 0 ]]; then
  echo "update-screener.sh must run as root" >&2
  exit 1
fi

# Serialize deploys against first-boot bootstrap and other deploy runs: both
# mutate the same checkout / env / unit. bootstrap-screener.sh holds this lock
# across its whole body and exports SCREENER_DEPLOY_LOCK_HELD=1 when it invokes
# this script, so we don't re-lock (and deadlock) inside it.
if [[ "${SCREENER_DEPLOY_LOCK_HELD:-}" != "1" ]]; then
  exec {lock_fd}>"$lock_file"
  if ! flock -w 2400 "$lock_fd"; then
    echo "could not acquire deploy lock ($lock_file) within 40m" >&2
    exit 1
  fi
fi

ensure_state_dir() {
  # The updater runs as root, but the worker atomically writes its settings
  # cache, BuildKit config, and L2 audit data here. Repair ownership on every
  # deploy, including the no-op fast path, so a legacy root-created directory
  # cannot pin the worker to bootstrap settings.
  install -d -o "$SCREENER_USER" -g "$SCREENER_GROUP" -m 0750 "$gc_state_dir" "$gc_state_dir/docker"
}

ensure_enabled() {
  # First boot restarts the unit but a reboot then short-circuits on the
  # bootstrap marker, so the unit must be ENABLED to come back after a reboot.
  systemctl is-enabled --quiet "$SCREENER_UNIT" 2>/dev/null \
    || systemctl enable "$SCREENER_UNIT" >/dev/null
}

verify_installed_signing_contract() {
  # Exercise the installed venv, not the checkout import path. uv caches local
  # directory packages by name/version; a protocol source change without a
  # fresh install can otherwise leave the worker importing an older wheel while
  # CI imports the newer workspace source. That skew crashes only after an
  # expensive screen, when the worker signs its verdict.
  runuser -u "$SCREENER_USER" -- \
    "$venv/bin/python" "$source_dir/scripts/verify-installed-signing-contract.py"
}

record_deployed_sha() {
  mkdir -p "$gc_state_dir"
  printf '%s\n' "$1" >"$deployed_marker"
}

record_l2_mode() {
  mkdir -p "$gc_state_dir"
  printf '%s\n' "$1" >"$l2_mode_marker"
}

ensure_egress_guard() {
  # Reconcile the dedicated executor egress guard (blocking loopback, IMDS
  # except DNS 53, RFC1918, and CGNAT for the unprivileged ditto-builder UID)
  # and ensure the legacy rootful-Docker daemon and its docker.service-bound
  # IMDS unit remain disabled.
  local guard_src="$source_dir/deploy/executor-egress-guard.sh"
  local unit_src="$source_dir/deploy/ditto-screener-egress-guard.service"
  local guard_bin=/usr/local/sbin/ditto-screener-egress-guard
  local guard_unit=/etc/systemd/system/ditto-screener-egress-guard.service
  local changed=0
  if [[ ! -f "$guard_src" || ! -f "$unit_src" ]]; then
    echo "required egress guard artifacts are missing under $source_dir/deploy" >&2
    return 1
  fi
  if ! cmp -s "$guard_src" "$guard_bin" 2>/dev/null; then
    install -o root -g root -m 0755 "$guard_src" "$guard_bin"
    changed=1
  fi
  if ! cmp -s "$unit_src" "$guard_unit" 2>/dev/null; then
    install -o root -g root -m 0644 "$unit_src" "$guard_unit"
    changed=1
  fi
  if [[ "$changed" -eq 1 ]]; then
    systemctl daemon-reload
    systemctl restart ditto-screener-egress-guard.service
  else
    systemctl start ditto-screener-egress-guard.service
  fi
  systemctl is-enabled --quiet ditto-screener-egress-guard.service 2>/dev/null \
    || systemctl enable ditto-screener-egress-guard.service >/dev/null
  # Disable legacy rootful Docker and its IMDS guard when rootless is enforced.
  if require_rootless_docker_enabled; then
    systemctl disable --now docker.service docker.socket >/dev/null 2>&1 || true
    systemctl disable --now ditto-imds-guard.service >/dev/null 2>&1 || true
    gpasswd -d "$SCREENER_USER" docker >/dev/null 2>&1 || true
  fi
}

probe_docker_dns() {
  # Pull resolution happens in dockerd's host namespace; getent then exercises
  # the container/build FORWARD path that the IMDS guard controls. Keep the
  # image digest in lockstep with ditto_screener.gate._CANARY_IMAGE.
  docker run --rm --network bridge --entrypoint /bin/sh \
    "$SCREENER_DNS_PROBE_IMAGE" -c 'getent hosts github.com >/dev/null'
}

for path in "$checkout/.git" "$env_file" "$SCREENER_UV_BIN"; do
  if [[ ! -e "$path" ]]; then
    echo "required screener deployment path is missing: $path" >&2
    exit 1
  fi
done

env_value() {
  local key="$1"
  sed -n "s/^${key}=//p" "$env_file" | tail -n 1
}

require_rootless_docker_enabled() {
  local raw lowered
  raw="$(env_value SCREENER_REQUIRE_ROOTLESS_DOCKER)"
  lowered="$(printf '%s' "$raw" | tr '[:upper:]' '[:lower:]')"
  # Match ditto_screener.config.ScreenerConfig.require_rootless_docker default
  # (True): unset fails closed and requires a rootless Docker endpoint.
  case "$lowered" in
    0|false|no|off) return 1 ;;
    *) return 0 ;;
  esac
}

configure_docker_endpoint() {
  local docker_host security_options
  docker_host="$(env_value SCREENER_DOCKER_HOST)"
  if [[ -n "$docker_host" ]]; then
    export DOCKER_HOST="$docker_host"
  fi
  if require_rootless_docker_enabled; then
    if [[ -z "${DOCKER_HOST:-}" || "${DOCKER_HOST}" == "unix:///var/run/docker.sock" || "${DOCKER_HOST}" == "unix:///run/docker.sock" ]]; then
      echo "refusing rootful or unset DOCKER_HOST (${DOCKER_HOST:-<unset>}) while rootless Docker is required" >&2
      return 1
    fi
    security_options="$(docker info --format '{{json .SecurityOptions}}')"
    if [[ "$security_options" != *rootless* ]]; then
      echo "configured Docker endpoint is not rootless" >&2
      return 1
    fi
  fi
}

probe_platform() {
  local platform_url api_token hotkey response required supported floor
  platform_url="$(env_value SCREENER_PLATFORM_API_URL)"
  api_token="$(env_value SCREENER_API_TOKEN)"
  hotkey="$(env_value SCREENER_HOTKEY)"
  : "${platform_url:?missing SCREENER_PLATFORM_API_URL}"
  : "${api_token:?missing SCREENER_API_TOKEN}"
  : "${hotkey:?missing SCREENER_HOTKEY}"

  response="$(curl --fail --silent --show-error --config - \
    "$platform_url/api/v1/screener/queue?limit=1" <<CURL_CONFIG
header = "Authorization: Bearer $api_token"
header = "X-Screener-Hotkey: $hotkey"
CURL_CONFIG
  )"
  required="$(printf '%s' "$response" | "$venv/bin/python" -c \
    'import json,sys; print(json.load(sys.stdin)["required_policy_version"])')"
  read -r floor supported < <(runuser -u "$SCREENER_USER" -- \
    "$venv/bin/python" -c \
    'from ditto_screening_protocol import SCREENING_FLOOR_POLICY_VERSION, SCREENING_POLICY_VERSION; print(SCREENING_FLOOR_POLICY_VERSION, SCREENING_POLICY_VERSION)')
  if (( required < floor || required > supported )); then
    echo "screening policy mismatch: platform requires $required, worker supports $floor-$supported" >&2
    return 1
  fi
}

upsert_env() {
  local key="$1" value="$2" tmp
  tmp="$(mktemp)"
  grep -v "^${key}=" "$env_file" >"$tmp" || true
  printf '%s=%s\n' "$key" "$value" >>"$tmp"
  install -o root -g ditto -m 0640 "$tmp" "$env_file"
  rm -f "$tmp"
}

materialize_source_review_key() {
  local tmp
  command -v gcloud >/dev/null || {
    echo "gcloud is required to materialize the source review key" >&2
    return 1
  }
  install -d -o "$SCREENER_USER" -g "$SCREENER_GROUP" -m 0750 "$secret_dir"
  tmp="$(mktemp)"
  if ! gcloud secrets versions access latest \
    --project="$SCREENER_GCP_PROJECT" \
    --secret="$SCREENER_SOURCE_REVIEW_SECRET_ID" >"$tmp"; then
    rm -f "$tmp"
    return 1
  fi
  install -o "$SCREENER_USER" -g ditto -m 0400 "$tmp" "$source_review_key"
  rm -f "$tmp"
  upsert_env SCREENER_SOURCE_REVIEW_API_KEY_FILE "$source_review_key"
}

l2_mode() {
  grep '^SCREENER_L2_REVIEW_MODE=' "$env_file" 2>/dev/null \
    | tail -n 1 | cut -d= -f2- || true
}

ensure_l2_analyzer() {
  local sha="$1" current_label
  # Platform-managed settings can switch this worker from off to shadow/enforce
  # between leases. Keep the trusted analyzer ready at the deployed SHA so that
  # change never depends on a second host deployment or a static env toggle.
  current_label="$(docker image inspect --format \
    '{{index .Config.Labels "ai.heyditto.screener.sha"}}' \
    "$l2_analyzer_image" 2>/dev/null || true)"
  if [[ "$current_label" != "$sha" ]]; then
    echo "==> building trusted L2 analyzer for $sha"
    docker build \
      --file "$source_dir/deploy/l2-analyzer.Dockerfile" \
      --label "ai.heyditto.screener.sha=$sha" \
      --tag "$l2_analyzer_image" \
      "$source_dir"
  fi
  # Execute an inert command through the same non-root/no-network boundary so
  # a successful image build cannot hide an architecture/import/runtime error.
  printf '{}' | docker run -i --rm \
    --network none --read-only --cap-drop ALL \
    --security-opt no-new-privileges --pids-limit 64 --memory 256m --cpus 0.5 \
    --mount "type=bind,src=$source_dir,dst=/workspace,readonly" \
    --tmpfs /scratch:rw,noexec,nosuid,nodev,size=33554432,mode=1777 \
    "$l2_analyzer_image" build_structure >/dev/null
}

wait_for_health() {
  local consecutive_healthy=0
  for attempt in $(seq 1 30); do
    if systemctl is-active --quiet "$SCREENER_UNIT" && probe_platform; then
      consecutive_healthy=$((consecutive_healthy + 1))
      if [[ "$consecutive_healthy" -ge 3 ]]; then
        return 0
      fi
    else
      consecutive_healthy=0
    fi
    if [[ "$attempt" -eq 30 ]]; then
      return 1
    fi
    sleep 2
  done
}

maintain_cache() {
  mkdir -p "$gc_state_dir"
  local now last
  now="$(date +%s)"
  last=0
  if [[ -f "$gc_marker" ]]; then
    last="$(stat -c %Y "$gc_marker" 2>/dev/null || echo 0)"
  fi
  if (( now - last < SCREENER_CACHE_GC_INTERVAL_SECONDS )); then
    return 0
  fi
  # keep-storage is the bound. No age filter: an age filter exempts cache
  # created during a heavy screening burst (a policy-rescreen wave rebuilds
  # every submission in one day), which is exactly when the cache blows past
  # the budget. BuildKit prunes least-recently-used first and skips in-use
  # records, so an active build is never disturbed. The Docker daemon's own
  # builder GC (deploy/daemon.json) enforces the same budget continuously;
  # this pass is the backstop.
  docker builder prune --force --keep-storage "$SCREENER_CACHE_KEEP_STORAGE"
  docker image prune --force --filter until=168h
  touch "$gc_marker"
}

build_in_flight() {
  # A screening build in progress under the worker. A restart of docker (or the
  # worker) aborts it; the killed build now requeues as retryable-infra rather
  # than terminally rejecting the miner, but a requeue still throws away a full
  # rebuild, so disruptive maintenance defers to an idle run.
  pgrep -f "build -t ditto-screen" >/dev/null 2>&1
}

maintain_daemon_config() {
  # Repository-owned Docker daemon config: BuildKit's own GC enforces the
  # cache budget continuously (per build), so the disk stays bounded even
  # between updater passes. Docker is only restarted when the config actually
  # changes; a killed in-flight build reports retryable-infra and the lease
  # requeues the submission.
  local source target daemon_unit owner group executor_home owner_uid user_runtime_dir
  if [[ -n "${DOCKER_HOST:-}" ]] || require_rootless_docker_enabled; then
    source="$source_dir/deploy/rootless-daemon.json"
    # Must match install-rootless-docker.sh's daemon_root exactly. Maintaining
    # a lookalike file under the worker checkout would restart the daemon while
    # leaving its live security policy unchanged.
    executor_home="$(env_value SCREENER_EXECUTOR_HOME)"
    executor_home="${executor_home:-/var/lib/ditto-screener-docker}"
    target="$executor_home/docker/daemon.json"
    daemon_unit="ditto-screener-docker"
    owner="$(env_value SCREENER_EXECUTOR_USER)"
    owner="${owner:-ditto-builder}"
    group="$(env_value SCREENER_EXECUTOR_GROUP)"
    group="${group:-ditto-builder}"
    if [[ "$executor_home" != /var/lib/ditto-screener-docker ]] \
      || [[ ! "$owner" =~ ^[a-z_][a-z0-9_-]*$ ]] \
      || [[ ! "$group" =~ ^[a-z_][a-z0-9_-]*$ ]]; then
      echo "invalid rootless executor daemon identity" >&2
      return 1
    fi
    [[ -f "$source" ]] || return 0
    if cmp -s "$source" "$target" 2>/dev/null; then
      return 0
    fi
    if ! dockerd --validate --config-file "$source"; then
      echo "deploy/rootless-daemon.json failed dockerd validation; keeping current config" >&2
      return 1
    fi
    if build_in_flight; then
      echo "deferring rootless-daemon.json apply: a screening build is in flight" >&2
      return 0
    fi
    owner_uid="$(id -u "$owner")"
    user_runtime_dir="/run/user/$owner_uid"
    local previous_config staged_config had_previous=false
    previous_config="$(mktemp)"
    if [[ -e "$target" ]]; then
      cp -p "$target" "$previous_config"
      had_previous=true
    fi
    if ! staged_config="$(mktemp "${target}.XXXXXX")"; then
      rm -f "$previous_config"
      return 1
    fi
    if ! install -o "$owner" -g "$group" -m 0640 "$source" "$staged_config" \
      || ! mv -f -- "$staged_config" "$target"; then
      rm -f "$staged_config" "$previous_config"
      return 1
    fi
    # ditto-screener-docker is a user systemd unit owned by $owner (see
    # install-rootless-docker.sh); restart it through that user manager.
    if ! runuser -u "$owner" -- env \
      "HOME=$executor_home" \
      "XDG_RUNTIME_DIR=$user_runtime_dir" \
      "DBUS_SESSION_BUS_ADDRESS=unix:path=$user_runtime_dir/bus" \
      systemctl --user restart "$daemon_unit"; then
      if [[ "$had_previous" == true ]]; then
        if staged_config="$(mktemp "${target}.XXXXXX")" \
          && install -o "$owner" -g "$group" -m 0640 "$previous_config" "$staged_config" \
          && mv -f -- "$staged_config" "$target"; then
          :
        else
          rm -f "${staged_config:-}"
        fi
      else
        rm -f "$target"
      fi
      rm -f "$previous_config"
      runuser -u "$owner" -- env \
        "HOME=$executor_home" \
        "XDG_RUNTIME_DIR=$user_runtime_dir" \
        "DBUS_SESSION_BUS_ADDRESS=unix:path=$user_runtime_dir/bus" \
        systemctl --user start "$daemon_unit" >/dev/null 2>&1 || true
      return 1
    fi
    rm -f "$previous_config"
    return 0
  fi

  source="$source_dir/deploy/daemon.json"
  target="/etc/docker/daemon.json"
  daemon_unit="docker"
  owner="root"
  group="root"
  [[ -f "$source" ]] || return 0
  if cmp -s "$source" "$target" 2>/dev/null; then
    return 0
  fi
  if ! dockerd --validate --config-file "$source"; then
    echo "deploy/daemon.json failed dockerd validation; keeping current config" >&2
    return 1
  fi
  if build_in_flight; then
    echo "deferring daemon.json apply: a screening build is in flight" >&2
    return 0
  fi
  install -o "$owner" -g "$group" -m 0640 "$source" "$target"
  systemctl restart "$daemon_unit"
  systemctl start "$SCREENER_UNIT"
}

maintain_logs() {
  # The unit appends to a plain log file forever; keep it bounded without
  # restarting the service (in-place truncation preserves the O_APPEND fd).
  local log_file="/opt/ditto/logs/${SCREENER_UNIT}.log"
  local max_bytes=$((64 * 1024 * 1024))
  [[ -f "$log_file" ]] || return 0
  local size
  size="$(stat -c %s "$log_file" 2>/dev/null || echo 0)"
  if (( size > max_bytes )); then
    local keep
    keep="$(tail -c $((max_bytes / 4)) "$log_file")"
    printf '%s\n' "$keep" >"$log_file"
  fi
}

ensure_state_dir
current_sha="$(runuser -u "$SCREENER_USER" -- git -C "$checkout" rev-parse HEAD)"
current_origin="$(runuser -u "$SCREENER_USER" -- git -C "$checkout" remote get-url origin)"
if [[ "$current_origin" != "$SCREENER_REPOSITORY_URL" ]]; then
  runuser -u "$SCREENER_USER" -- git -C "$checkout" remote set-url origin \
    "$SCREENER_REPOSITORY_URL"
fi

# Select and verify the deploy-owned daemon before any Docker command. An
# invalid/missing rootless endpoint fails the deployment without touching the
# currently running worker.
configure_docker_endpoint

# Refresh the protected key on every host-local pull check so Secret Manager
# rotation does not require an unrelated code change.
materialize_source_review_key

# A worker lease owns the complete build/runtime/review lifecycle. Older fleet
# instances were bootstrapped with `prefer`/`require`, which silently delegated
# builds to Platform's Cloud Run fallback even after the fleet-local default was
# corrected. Reconcile the durable env on every release and force the full
# restart path when repairing a running instance.
remote_build_mode_changed=false
if [[ "$(env_value SCREENER_REMOTE_BUILD_MODE)" != "off" ]]; then
  upsert_env SCREENER_REMOTE_BUILD_MODE off
  remote_build_mode_changed=true
fi

# Ensure the egress guard before any path that could (re)start the worker or
# leave it running — runs on both the fast path and a full deploy so any
# instance where it drifted stays protected and rootful docker.service stays off.
ensure_egress_guard
probe_docker_dns

deployed_sha=""
[[ -f "$deployed_marker" ]] && deployed_sha="$(cat "$deployed_marker")"
deployed_l2_mode="off"
[[ -f "$l2_mode_marker" ]] && deployed_l2_mode="$(cat "$l2_mode_marker")"
requested_l2_mode="$(l2_mode)"
[[ -n "$requested_l2_mode" ]] || requested_l2_mode="off"
# Fast path gates on the RUNNING-verified SHA (marker), not git HEAD: a prior
# run that reset HEAD to the new SHA but died before a healthy restart must not
# be reported as deployed just because HEAD matches and the OLD process is up.
if [[ -n "$deployed_sha" ]] && [[ "$deployed_sha" == "$SCREENER_EXPECTED_SHA" ]] && \
  [[ "$current_sha" == "$SCREENER_EXPECTED_SHA" ]] && \
  [[ "$deployed_l2_mode" == "$requested_l2_mode" ]] && \
  [[ "$remote_build_mode_changed" == false ]] && \
  systemctl is-active --quiet "$SCREENER_UNIT" && \
  verify_installed_signing_contract; then
  ensure_l2_analyzer "$SCREENER_EXPECTED_SHA"
  probe_platform
  ensure_enabled
  maintain_daemon_config
  maintain_cache
  maintain_logs
  echo "healthy: $SCREENER_UNIT already at $current_sha"
  exit 0
fi

echo "==> fetching $SCREENER_EXPECTED_SHA"
runuser -u "$SCREENER_USER" -- git -C "$checkout" fetch --prune origin \
  "$SCREENER_EXPECTED_SHA"
resolved_sha="$(runuser -u "$SCREENER_USER" -- git -C "$checkout" rev-parse FETCH_HEAD)"
if [[ "$resolved_sha" != "$SCREENER_EXPECTED_SHA" ]]; then
  echo "$SCREENER_EXPECTED_SHA resolved to unexpected commit $resolved_sha" >&2
  exit 1
fi

runuser -u "$SCREENER_USER" -- git -C "$checkout" reset --hard "$resolved_sha"
# git reset --hard leaves untracked files in place. Pre-extraction the worker
# shipped a ``ditto/screener`` namespace; a leftover ``ditto`` tree keeps
# shadowing the import path (``python -m ditto.screener`` half-resolves against
# it). Drop it so the checkout matches the commit. Scoped to ``ditto`` so the
# ignored ``.venv`` and sibling state/secret dirs are never touched.
runuser -u "$SCREENER_USER" -- git -C "$checkout" clean -fd -- \
  workers/screener/ditto
runuser -u "$SCREENER_USER" -- env UV_PROJECT_ENVIRONMENT="$venv" \
  "$SCREENER_UV_BIN" sync --frozen \
    --reinstall-package ditto-screening-protocol --project "$source_dir"
verify_installed_signing_contract
ensure_l2_analyzer "$resolved_sha"

if [[ ! -f "$unit_source" ]]; then
  echo "required screener unit is missing: $unit_source" >&2
  runuser -u "$SCREENER_USER" -- git -C "$checkout" reset --hard "$current_sha"
  runuser -u "$SCREENER_USER" -- env UV_PROJECT_ENVIRONMENT="$venv" \
    "$SCREENER_UV_BIN" sync --frozen \
      --reinstall-package ditto-screening-protocol --project "$source_dir"
  if [[ "$requested_l2_mode" != "$deployed_l2_mode" ]]; then
    upsert_env SCREENER_L2_REVIEW_MODE "$deployed_l2_mode"
  fi
  ensure_l2_analyzer "$current_sha"
  exit 1
fi

unit_backup="$(mktemp)"
unit_existed=false
if [[ -f "$unit_file" ]]; then
  cp "$unit_file" "$unit_backup"
  unit_existed=true
fi
cleanup() {
  rm -f "$unit_backup"
}
trap cleanup EXIT

install -o root -g root -m 0644 "$unit_source" "$unit_file"
systemctl daemon-reload
ensure_enabled

systemctl restart "$SCREENER_UNIT"
if ! wait_for_health; then
  echo "new screener failed health checks; rolling back to $current_sha" >&2
  runuser -u "$SCREENER_USER" -- git -C "$checkout" reset --hard "$current_sha"
  runuser -u "$SCREENER_USER" -- env UV_PROJECT_ENVIRONMENT="$venv" \
    "$SCREENER_UV_BIN" sync --frozen \
      --reinstall-package ditto-screening-protocol --project "$source_dir"
  if [[ "$requested_l2_mode" != "$deployed_l2_mode" ]]; then
    upsert_env SCREENER_L2_REVIEW_MODE "$deployed_l2_mode"
  fi
  ensure_l2_analyzer "$current_sha"
  if [[ "$unit_existed" == true ]]; then
    install -o root -g root -m 0644 "$unit_backup" "$unit_file"
  fi
  systemctl daemon-reload
  systemctl restart "$SCREENER_UNIT"
  wait_for_health || systemctl status "$SCREENER_UNIT" --no-pager >&2 || true
  exit 1
fi

actual_sha="$(runuser -u "$SCREENER_USER" -- git -C "$checkout" rev-parse HEAD)"
if [[ "$actual_sha" != "$SCREENER_EXPECTED_SHA" ]]; then
  echo "healthy process is at unexpected commit $actual_sha" >&2
  exit 1
fi
# Only now is the new SHA proven running + healthy: record it so the next run's
# fast path can trust it (and so an interrupted future run cannot be misread).
record_deployed_sha "$actual_sha"
record_l2_mode "$requested_l2_mode"
maintain_daemon_config
maintain_cache
maintain_logs
echo "healthy: $SCREENER_UNIT active at $actual_sha; platform preflight accepted"
