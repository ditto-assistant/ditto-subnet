"""Regression checks for production Compose invariants."""

import hashlib
import json
import re
import shlex
from pathlib import Path

import yaml

from ditto.validator.build_info import HEARTBEAT_PROTOCOL_VERSION

COMPOSE_PATH = Path(__file__).parents[2] / "docker-compose.yml"
COMPOSE_WRAPPER_PATH = Path(__file__).parents[2] / "scripts/validator-compose.sh"
STACK_UPDATER_INSTALLER_PATH = (
    Path(__file__).parents[2] / "scripts/install-validator-stack-auto-update.sh"
)
ENV_EXAMPLE_PATH = Path(__file__).parents[2] / ".env.example"
STACK_UPDATER_PATH = (
    Path(__file__).parents[2] / "scripts/validator-stack-auto-update.sh"
)
SANDBOX_DOCKERFILE_PATH = Path(__file__).parents[2] / "Dockerfile.sandbox-docker"
DOCKERFILE_PATH = Path(__file__).parents[2] / "Dockerfile"
SCORER_DOCKERFILE_PATH = (
    Path(__file__).parents[2] / "services/dittobench-api/Dockerfile"
)
PYLON_DOCKERFILE_PATH = Path(__file__).parents[2] / "Dockerfile.pylon"
RELEASE_WORKFLOW_PATH = Path(__file__).parents[2] / ".github/workflows/release.yml"
SANDBOX_ENTRYPOINT_PATH = (
    Path(__file__).parents[2] / "scripts/sandbox-docker-entrypoint.sh"
)


def _compose_default(expression: str) -> str:
    """Return the ``:-`` fallback baked into a ``${VAR:-default}`` expression.

    The fleet runs the compose default, so a knob whose default is empty ships
    as a no-op. Tests assert on this value, never on a `.env.example` line.
    """
    _, _, remainder = expression.partition(":-")
    return remainder.rstrip("}")


def test_sandbox_image_pins_compatible_rootful_dind_and_installs_guard_tools() -> None:
    dockerfile = SANDBOX_DOCKERFILE_PATH.read_text()

    assert dockerfile.startswith(
        "FROM docker.io/library/docker:29-dind@"
        "sha256:9e79b879b177fbd72c34376a3dd3d91747da5db49e1f560f76aea59561471977"
    )
    assert "RUN apk add --no-cache curl socat" in dockerfile


def test_sandbox_health_reports_the_isolated_daemon() -> None:
    compose = yaml.safe_load(COMPOSE_PATH.read_text())
    sandbox = compose["services"]["sandbox-docker"]
    assert sandbox["healthcheck"]["test"] == [
        "CMD",
        "/usr/local/sbin/dockerd",
        "--ditto-healthcheck",
    ]
    wrapper = (COMPOSE_PATH.parent / "scripts/sandbox-dockerd-wrapper.sh").read_text()
    assert "docker info >/dev/null 2>&1" in wrapper
    assert 'test -f "$ready"' in wrapper


def test_pylon_must_accept_connections_before_validator_starts() -> None:
    services = yaml.safe_load(COMPOSE_PATH.read_text())["services"]
    pylon_probe = services["pylon"]["healthcheck"]["test"]

    assert pylon_probe[0] == "CMD"
    assert pylon_probe[1] == "/app/pylon_service/.venv/bin/python"
    assert "socket.create_connection" in pylon_probe[3]
    assert "127.0.0.1" in pylon_probe[3]
    assert services["ditto-subnet"]["depends_on"]["pylon"]["condition"] == (
        "service_healthy"
    )


def test_scorer_health_requires_the_miner_embedding_gateway() -> None:
    compose = yaml.safe_load(COMPOSE_PATH.read_text())
    probe = " ".join(compose["services"]["dittobench-api"]["healthcheck"]["test"])

    assert "http://127.0.0.1:8000/health" in probe
    assert "http://127.0.0.1:11436/health" in probe


def test_v9_private_projection_volume_is_initialized_before_scorer_health() -> None:
    """The scorer must not finish 351 V9 cases and then discover no storage.

    The trusted rootful sandbox service initializes one durable named volume;
    the scorer receives that exact volume and path only after the sandbox is
    healthy. No miner or public validator container can mount the replay keys.
    """
    compose = yaml.safe_load(COMPOSE_PATH.read_text())
    services = compose["services"]
    volume_name = "dittobench-private-artifacts"
    target = "/var/lib/dittobench-private-artifacts"

    assert volume_name in compose["volumes"]
    for service_name in ("sandbox-docker", "dittobench-api"):
        service = services[service_name]
        assert service["environment"]["DITTOBENCH_PRIVATE_ARTIFACT_DIR"] == target
        assert f"{volume_name}:{target}" in service["volumes"]

    for service_name, service in services.items():
        if service_name in {"sandbox-docker", "dittobench-api"}:
            continue
        serialized = "\n".join(str(item) for item in service.get("volumes", []))
        assert volume_name not in serialized
        assert target not in serialized

    scorer = services["dittobench-api"]
    assert scorer["read_only"] is True
    assert scorer["depends_on"]["sandbox-docker"]["condition"] == "service_healthy"

    entrypoint = SANDBOX_ENTRYPOINT_PATH.read_text()
    assert 'chown 65532:65532 "$private_artifact_dir"' in entrypoint
    assert 'chmod 0700 "$private_artifact_dir"' in entrypoint
    assert entrypoint.index('chmod 0700 "$private_artifact_dir"') < entrypoint.index(
        "exec dockerd-entrypoint.sh"
    )


def test_validator_probes_the_live_sandbox_network_namespace() -> None:
    services = yaml.safe_load(COMPOSE_PATH.read_text())["services"]
    validator = services["ditto-subnet"]["environment"]

    assert (
        validator["VALIDATOR_SANDBOX_DOCKER_PROBE_URL"]
        == "http://sandbox-docker:8000/health"
    )
    assert ":11434" not in validator["VALIDATOR_SANDBOX_DOCKER_PROBE_URL"]


def test_scorer_capability_probe_needs_no_operator_secret() -> None:
    services = yaml.safe_load(COMPOSE_PATH.read_text())["services"]

    assert (
        services["ditto-subnet"]["environment"][
            "VALIDATOR_DITTOBENCH_CAPABILITIES_TIMEOUT_SECONDS"
        ]
        == "3"
    )
    assert all(
        "DITTOBENCH_CAPABILITIES_TOKEN" not in service.get("environment", {})
        for service in services.values()
    )


def test_inference_control_plane_shares_one_self_supplied_token() -> None:
    """The validator can only reach the scorer's control plane with a bearer.

    dittobench-api joins sandbox-docker's network namespace; the validator does
    not, so its ``/v1/inference/session`` call arrives from the Compose bridge
    and never on loopback. v0.29.5 shipped with the token unset on both sides,
    which 401'd every v7 activation. Both sides must therefore carry the SAME
    value, and it must have a default: validators auto-update without an
    operator ever touching the host, so a fix that needs a hand-set secret
    would never take effect.
    """
    services = yaml.safe_load(COMPOSE_PATH.read_text())["services"]
    scorer = services["dittobench-api"]["environment"][
        "DITTOBENCH_BROKER_CONTROL_TOKEN"
    ]
    validator = services["ditto-subnet"]["environment"][
        "VALIDATOR_DITTOBENCH_CONTROL_TOKEN"
    ]

    assert scorer == validator
    # One interpolation with a non-empty default: operator-overridable, but
    # never empty on an untouched host.
    assert scorer.startswith("${DITTOBENCH_BROKER_CONTROL_TOKEN:-")
    assert scorer.endswith("}")
    assert len(scorer.removeprefix("${DITTOBENCH_BROKER_CONTROL_TOKEN:-")[:-1]) >= 16


def test_scorer_control_auth_mode_is_operator_settable_and_defaults_to_shadow() -> None:
    """Operators must be able to turn on control-plane enforcement from .env.

    dittobench-api reads ``DITTOBENCH_CONTROL_AUTH_MODE``; without a Compose
    passthrough an ``.env`` value never reaches the container, so ``enforce``
    was unreachable on a stock stack. The shipped default stays ``shadow``:
    flipping it is a separate rollout decision, and enforce treats the
    published default token as unset.
    """
    compose = yaml.safe_load(COMPOSE_PATH.read_text())
    scorer = compose["services"]["dittobench-api"]["environment"]
    validator = compose["services"]["ditto-subnet"]["environment"]
    mode = scorer["DITTOBENCH_CONTROL_AUTH_MODE"]

    assert mode.startswith("${DITTOBENCH_CONTROL_AUTH_MODE:-")
    assert _compose_default(mode) == "shadow"
    assert scorer["DITTOBENCH_CONTROL_TOKEN_PREVIOUS"] == (
        "${DITTOBENCH_CONTROL_TOKEN_PREVIOUS:-}"
    )
    assert scorer["DITTOBENCH_BIND_ADDR"] == "${DITTOBENCH_BIND_ADDR:-}"
    # The posture is a scorer knob; the validator only presents the token.
    assert "DITTOBENCH_CONTROL_AUTH_MODE" not in validator
    assert "# DITTOBENCH_CONTROL_AUTH_MODE=shadow\n" in ENV_EXAMPLE_PATH.read_text()

    ansible_validator_defaults = yaml.safe_load(
        (
            Path(__file__).parents[2]
            / "infra/ansible/roles/validator_stack/defaults/main.yml"
        ).read_text()
    )
    assert ansible_validator_defaults["validator_stack_control_auth_mode"] == "enforce"

    ansible_dittobench_defaults = yaml.safe_load(
        (
            Path(__file__).parents[2]
            / "infra/ansible/roles/dittobench/defaults/main.yml"
        ).read_text()
    )
    assert ansible_dittobench_defaults["dittobench_bind_addr"] == "127.0.0.1"
    service_template = (
        Path(__file__).parents[2]
        / "infra/ansible/roles/dittobench/templates/dittobench-api.service.j2"
    ).read_text()
    assert "-bind {{ dittobench_bind_addr }}" in service_template


def test_scorer_allows_only_verified_screened_image_downloads() -> None:
    compose = yaml.safe_load(COMPOSE_PATH.read_text())
    environment = compose["services"]["dittobench-api"]["environment"]

    assert environment["DITTOBENCH_ALLOW_SCREENED_IMAGES"] == "1"
    assert "DITTOBENCH_ALLOW_PRIVATE_HARNESS" not in environment


def test_confirmation_runtime_uses_only_exact_public_release_assets() -> None:
    compose = yaml.safe_load(COMPOSE_PATH.read_text())
    environment = compose["services"]["dittobench-api"]["environment"]
    installation_path = (
        Path(__file__).parents[2]
        / "packages/ditto-screening-protocol/ditto_screening_protocol/data"
        / "confirmation_installation_v9_shadow.json"
    )
    installation_sha256 = hashlib.sha256(installation_path.read_bytes()).hexdigest()

    assert environment["DITTOBENCH_V9_CONFIRMATION_INSTALLATION_FILE"] == (
        "/opt/ditto/confirmation/confirmation_installation_v9_shadow.json"
    )
    assert (
        environment["DITTOBENCH_V9_CONFIRMATION_INSTALLATION_SHA256"]
        == installation_sha256
    )
    assert environment["DITTOBENCH_REQUIRE_ISOLATED_DOCKER_DAEMON"] == "true"
    serialized = yaml.safe_dump(environment).lower()
    for forbidden in (
        "google_application_credentials",
        "secret_manager",
        "service_account",
        "credential_ref",
        "credential_path",
        "sm://",
    ):
        assert forbidden not in serialized

    dockerfile = SCORER_DOCKERFILE_PATH.read_text()
    assert "ADD --checksum" not in dockerfile
    assert (
        "d6f21ea9d60a0d56f34a05b609c79c88a451d2ae03597821ea3d5a9678c3a442  "
        "/longmemeval_s_cleaned.json" in dockerfile
    )
    assert "sha256sum -c -" in dockerfile
    assert "RUN chmod 0555 /opt/ditto/confirmation" in dockerfile
    assert "find /opt/ditto/confirmation -type f -exec chmod 0444 {} +" in dockerfile


def test_sandbox_daemon_prunes_old_unused_build_data() -> None:
    compose = yaml.safe_load(COMPOSE_PATH.read_text())
    sandbox = compose["services"]["sandbox-docker"]
    entrypoint = (
        COMPOSE_PATH.parent / "scripts/sandbox-docker-entrypoint.sh"
    ).read_text()
    firewall = (COMPOSE_PATH.parent / "scripts/sandbox-dockerd-wrapper.sh").read_text()

    assert set(sandbox["volumes"]) == {
        "sandbox-docker-rootful-data-v2:/var/lib/docker",
        "openrouter-shim-ca:/var/lib/dittobench-openrouter-shim",
        "dittobench-private-artifacts:/var/lib/dittobench-private-artifacts",
    }
    assert "security_opt" not in sandbox
    # `docker system prune` also removes unused networks, which would delete the
    # idle ditto-sandbox bridge between benchmarks and break every harness run.
    # Reclaim containers, images, and build cache explicitly; never system-prune.
    assert "docker system prune" not in firewall
    assert "docker network prune" not in firewall
    assert "docker container prune --force" in firewall
    assert "docker image prune --all --force --filter 'until=24h'" in firewall
    assert "docker builder prune --all --force" in firewall
    assert "docker volume prune --all --force" in firewall
    assert "sleep 21600" in firewall
    assert "--feature containerd-snapshotter=false" in entrypoint
    assert "--label io.heyditto.dittobench.isolated=true" in entrypoint
    assert firewall.index("ensure_sandbox_network") < firewall.index(
        "docker container prune --force"
    )
    assert "--dport 11436 -j ACCEPT" in firewall
    assert "--dport $openrouter_shim_port -j ACCEPT" in firewall
    assert "--dport 11434 -j ACCEPT" not in firewall
    assert "--dport 11435 -j ACCEPT" not in firewall


def test_sandbox_egress_policy_installs_before_dockerd_starts() -> None:
    entrypoint = SANDBOX_ENTRYPOINT_PATH.read_text()
    wrapper = (COMPOSE_PATH.parent / "scripts/sandbox-dockerd-wrapper.sh").read_text()
    dockerfile = (COMPOSE_PATH.parent / "Dockerfile.sandbox-docker").read_text()
    compose = yaml.safe_load(COMPOSE_PATH.read_text())

    assert "exec dockerd-entrypoint.sh dockerd" in entrypoint
    assert "scripts/sandbox-dockerd-wrapper.sh /usr/local/sbin/dockerd" in dockerfile
    assert wrapper.rindex("install_firewall initial\n") < wrapper.index(
        'exec /usr/local/bin/dockerd "$@"'
    )
    assert compose["services"]["sandbox-docker"]["healthcheck"]["test"] == [
        "CMD",
        "/usr/local/sbin/dockerd",
        "--ditto-healthcheck",
    ]
    assert "iptables-restore --wait 5 --noflush" in wrapper
    assert "iptables -F DITTO-SANDBOX-EGRESS" not in wrapper


def test_sandbox_daemon_api_listens_on_loopback_only() -> None:
    """The privileged nested daemon's TCP API must never leave this netns.

    The upstream dind entrypoint prepends ``--host=tcp://0.0.0.0:2375`` when its
    first argument is an option and TLS is disabled, which would expose an
    unauthenticated, privileged daemon to every container on the compose
    network. Naming ``dockerd`` first disables that default, so the listeners
    must be spelled out here and the TCP one must be loopback.
    """
    entrypoint = SANDBOX_ENTRYPOINT_PATH.read_text()
    start = entrypoint.index("exec dockerd-entrypoint.sh")
    exec_argv = shlex.split(entrypoint[start:].split('"$@"')[0].replace("\\\n", " "))

    assert exec_argv[:3] == ["exec", "dockerd-entrypoint.sh", "dockerd"]
    hosts = [arg.split("=", 1)[1] for arg in exec_argv if arg.startswith("--host=")]
    assert hosts == ["unix:///var/run/docker.sock", "tcp://127.0.0.1:2375"]
    assert "0.0.0.0" not in entrypoint[start:]

    compose = yaml.safe_load(COMPOSE_PATH.read_text())
    services = compose["services"]
    # Every TCP client of the daemon shares the sandbox network namespace.
    assert (
        services["sandbox-docker"]["environment"]["DOCKER_HOST"]
        == "tcp://127.0.0.1:2375"
    )
    scorer = services["dittobench-api"]
    assert scorer["network_mode"] == "service:sandbox-docker"
    assert scorer["environment"]["DOCKER_HOST"] == "tcp://127.0.0.1:2375"
    # No other service may depend on reaching the daemon across the network.
    for name, service in services.items():
        if name in {"sandbox-docker", "dittobench-api"}:
            continue
        serialized = yaml.safe_dump(service)
        assert "sandbox-docker:2375" not in serialized, name
        assert ":2375" not in serialized, name


def test_untrusted_runtime_fails_closed_and_uses_restricted_network() -> None:
    compose = yaml.safe_load(COMPOSE_PATH.read_text())
    service = compose["services"]["dittobench-api"]
    env = service["environment"]
    assert env["DITTOBENCH_ALLOW_SCREENED_IMAGES"] == "1"
    assert "DITTOBENCH_REQUIRE_SCREENED_IMAGE" not in env
    assert env["DITTOBENCH_SANDBOX_HARDEN"] == "1"
    assert env["DITTOBENCH_SANDBOX_EGRESS_NETWORK"] == "ditto-sandbox"
    assert env["DITTOBENCH_REQUIRE_ISOLATED_DOCKER_DAEMON"] == "true"
    # The API and daemon share one outer namespace. The rootful compatibility
    # daemon resolves the broker through the namespace-local host gateway.
    assert "extra_hosts" not in service
    assert compose["services"]["sandbox-docker"]["extra_hosts"] == [
        "host.docker.internal:127.0.0.1"
    ]
    assert env["DITTOBENCH_REQUIRE_TICKET_INFERENCE"] == "true"
    assert env["DITTOBENCH_PLATFORM_INFERENCE_PROXY_URL"] == (
        "${DITTOBENCH_PLATFORM_INFERENCE_PROXY_URL:-"
        "https://dittobench.ai/api/v1/inference/chat/completions}"
    )
    assert env["DITTOBENCH_PLATFORM_INFERENCE_TRANSPORT_URL"] == (
        "${DITTOBENCH_PLATFORM_INFERENCE_TRANSPORT_URL:-"
        "https://platform-api.heyditto.ai/api/v1/inference/chat/completions}"
    )
    assert env["DITTOBENCH_EMBEDDING_UPSTREAM_URL"] == (
        "${DITTOBENCH_EMBEDDING_UPSTREAM_URL:-"
        "https://dittobench.ai/api/v1/inference/embeddings}"
    )

    api = compose["services"]["dittobench-api"]
    assert "DITTOBENCH_MAX_CONCURRENT_MEMORY_PHASES" not in api["environment"]
    # When the scorer advertises fewer full-run slots than the worker
    # configured, the worker runs only the scorer's count, so these two must
    # ride the same variable with the same default. A host that sets
    # nothing must land on the production value, not on the old behaviour.
    # That default is the protocol maximum on purpose: the platform's cap can
    # narrow an advertised eight to anything in [1, 8] within seconds and with
    # no release, but it can never widen past what the validator advertises, so
    # advertising less makes the fleet-wide dial work in one direction only.
    assert api["environment"]["DITTOBENCH_MAX_CONCURRENT_RUNS"] == (
        "${VALIDATOR_BENCHMARK_CAPACITY:-8}"
    )
    worker_env = compose["services"]["ditto-subnet"]["environment"]
    assert worker_env["VALIDATOR_BENCHMARK_CAPACITY"] == (
        "${VALIDATOR_BENCHMARK_CAPACITY:-8}"
    )
    assert _compose_default(
        api["environment"]["DITTOBENCH_MAX_CONCURRENT_RUNS"]
    ) == _compose_default(worker_env["VALIDATOR_BENCHMARK_CAPACITY"])
    # LongMem must not carry a fixed default: the worker rejects more than half
    # the benchmark capacity rounded up, so a fixed 4 crash-loops the 4/6-slot
    # hosts docs/VALIDATOR.md recommends. Empty lets both sides derive it.
    assert api["environment"]["DITTOBENCH_MAX_CONCURRENT_CONFIRMATIONS"] == (
        "${VALIDATOR_LONGMEM_CAPACITY:-}"
    )
    assert worker_env["VALIDATOR_LONGMEM_CAPACITY"] == (
        "${VALIDATOR_LONGMEM_CAPACITY:-}"
    )
    assert "RELAY_API_KEY" not in env
    assert "model-relay" not in service["depends_on"]

    entrypoint = (
        COMPOSE_PATH.parent / "scripts/sandbox-docker-entrypoint.sh"
    ).read_text()
    firewall = (COMPOSE_PATH.parent / "scripts/sandbox-dockerd-wrapper.sh").read_text()
    assert "su-exec rootless" not in entrypoint
    assert "DITTO-SANDBOX-EGRESS" in firewall
    assert "--dport 11436 -j ACCEPT" in firewall
    assert "--dport $openrouter_shim_port -j ACCEPT" in firewall
    assert "--dport 11434 -j ACCEPT" not in firewall
    assert "--dport 11435 -j ACCEPT" not in firewall
    assert "ditto-sandbox-deny" in firewall
    # Denied egress must fail fast: a silent DROP costs a full SYN timeout per
    # connect (~53 s of dead time per benchmark check), which burns the whole
    # ticket and starves the scoring slot. The allowlist is unchanged.
    assert "-j DROP" not in firewall
    assert "-p tcp -j REJECT --reject-with tcp-reset" in firewall
    assert "-j REJECT --reject-with icmp-port-unreachable" in firewall
    assert "/var/run/docker.sock" not in COMPOSE_PATH.read_text()


def test_hardcoded_openrouter_https_is_shimmed_into_the_bound_broker() -> None:
    compose = yaml.safe_load(COMPOSE_PATH.read_text())
    services = compose["services"]
    scorer = services["dittobench-api"]
    sandbox = services["sandbox-docker"]
    entrypoint = (
        COMPOSE_PATH.parent / "scripts/sandbox-docker-entrypoint.sh"
    ).read_text()
    firewall = (COMPOSE_PATH.parent / "scripts/sandbox-dockerd-wrapper.sh").read_text()

    ca_path = "/var/lib/dittobench-openrouter-shim/ca-bundle.pem"
    assert scorer["environment"]["DITTOBENCH_OPENROUTER_SHIM_CA_BUNDLE_PATH"] == ca_path
    assert (
        sandbox["environment"]["DITTOBENCH_OPENROUTER_SHIM_CA_BUNDLE_PATH"] == ca_path
    )
    assert scorer["environment"]["DITTOBENCH_OPENROUTER_SHIM_PORT"] == "11437"
    assert sandbox["environment"]["DITTOBENCH_OPENROUTER_SHIM_PORT"] == "11437"
    shared_mount = "openrouter-shim-ca:/var/lib/dittobench-openrouter-shim"
    assert shared_mount in scorer["volumes"]
    assert shared_mount in sandbox["volumes"]
    assert "chown 65532:65532" in entrypoint

    # Only host-local port 443 is redirected. Public HTTPS is still rejected;
    # Docker's per-run /etc/hosts entry makes openrouter.ai the one local name.
    assert "-m addrtype --dst-type LOCAL -p tcp --dport 443" in firewall
    assert "-j REDIRECT --to-ports $openrouter_shim_port" in firewall
    assert 'iptables -w 5 -t nat -I PREROUTING "$position" -i "$bridge"' in firewall


def test_screened_image_capability_is_enabled_without_a_global_requirement() -> None:
    compose = yaml.safe_load(COMPOSE_PATH.read_text())
    scorer = compose["services"]["dittobench-api"]["environment"]
    validator = compose["services"]["ditto-subnet"]["environment"]

    assert scorer["DITTOBENCH_ALLOW_SCREENED_IMAGES"] == "1"
    assert "DITTOBENCH_REQUIRE_SCREENED_IMAGE" not in scorer
    assert validator["VALIDATOR_SCREENED_IMAGES"] == "1"
    assert "VALIDATOR_REQUIRE_SCREENED_IMAGE" not in validator
    assert validator["NETUID"] == "118"
    assert validator["VALIDATOR_STACK_MODE"] == "source"
    assert validator["VALIDATOR_EXECUTOR_ISOLATION"] == "privileged_dind"
    assert validator["VALIDATOR_STACK_UPDATER"] == (
        "${VALIDATOR_STACK_AUTO_UPDATE:-true}"
    )
    assert _compose_default(validator["VALIDATOR_STACK_UPDATER"]) == "true"


def test_dittobench_context_is_the_local_monorepo_service() -> None:
    raw_compose = COMPOSE_PATH.read_text()
    compose = yaml.safe_load(raw_compose)
    assert compose["x-dittobench-build-context"] == "${DITTOBENCH_BUILD_CONTEXT:-.}"
    assert compose["x-dittobench-revision"] == (
        "${DITTOBENCH_SOURCE_REVISION:-source-build}"
    )
    assert (
        compose["services"]["dittobench-api"]["build"]["context"]
        == (compose["x-dittobench-build-context"])
    )
    assert compose["services"]["dittobench-api"]["build"]["dockerfile"] == (
        "services/dittobench-api/Dockerfile"
    )
    validator_environment = compose["services"]["ditto-subnet"]["environment"]
    assert validator_environment["VALIDATOR_STACK_COMPONENT_DITTOBENCH_API"] == (
        "${DITTOBENCH_SOURCE_IDENTITY:-source:source-build}"
    )
    assert "VALIDATOR_STACK_COMPONENT_MODEL_RELAY" not in validator_environment
    scorer_environment = compose["services"]["dittobench-api"]["environment"]
    assert (
        scorer_environment["DITTOBENCH_SOURCE_SHA"]
        == (compose["x-dittobench-revision"])
    )
    assert "DITTOBENCH_SOURCE_SHA: *dittobench-revision" in raw_compose
    wrapper = COMPOSE_WRAPPER_PATH.read_text()
    assert 'dittobench_context="$ROOT_DIR"' in wrapper
    assert "research/dittobench-datagen" in wrapper
    assert 'export DITTOBENCH_SOURCE_REVISION="$checksum"' in wrapper
    assert 'export DITTOBENCH_SOURCE_IDENTITY="source:$checksum"' in wrapper
    assert 'export DITTOBENCH_SOFTWARE_VERSION="$software_version"' in wrapper
    assert '"$ROOT_DIR/pyproject.toml"' in wrapper
    assert "DittoBench source has local changes" in wrapper
    assert "materialize_context=false" in wrapper


def test_scorer_identity_is_stamped_into_the_image_it_is_built_from() -> None:
    """The revision the scorer reports must be a property of the build.

    v0.29.3 shipped ``DITTOBENCH_SOURCE_SHA`` as an environment value only, so
    `docker compose up -d` recreated the scorer with the new pin's environment
    while reusing the cached image: the scorer asserted a revision it had never
    been compiled from and the validator's identity check happily passed.
    """
    raw_compose = COMPOSE_PATH.read_text()
    compose = yaml.safe_load(raw_compose)
    checksum = compose["x-dittobench-revision"]
    software_version = compose["x-dittobench-software-version"]

    for service in ("dittobench-api",):
        build_args = compose["services"][service]["build"]["args"]
        assert build_args["DITTOBENCH_SOURCE_SHA"] == checksum
        assert build_args["DITTOBENCH_SOFTWARE_VERSION"] == software_version

    # The environment fallback must come from the same anchor as the build
    # argument, so the two can never name different commits.
    scorer_environment = compose["services"]["dittobench-api"]["environment"]
    assert scorer_environment["DITTOBENCH_SOURCE_SHA"] == checksum
    assert scorer_environment["DITTOBENCH_SOFTWARE_VERSION"] == software_version

    # Published release images must be stamped too. A managed stack pulls them
    # by digest and never builds, so if the release build skipped the arguments
    # the whole managed fleet would report environment-asserted provenance.
    release = yaml.safe_load(RELEASE_WORKFLOW_PATH.read_text())
    for architecture in ("amd64", "arm64"):
        steps = release["jobs"][f"build-dittobench-{architecture}"]["steps"]
        publish = next(step for step in steps if step.get("id") == "dittobench-api")
        build_args = publish["with"]["build-args"]
        assert (
            "DITTOBENCH_SOURCE_SHA="
            "${{ needs.prepare-dittobench.outputs.revision }}" in build_args
        )
        assert (
            "DITTOBENCH_SOFTWARE_VERSION="
            "${{ needs.release.outputs.version }}" in build_args
        )


def test_stack_update_rebuilds_the_scorer_only_when_the_pin_moves() -> None:
    wrapper = COMPOSE_WRAPPER_PATH.read_text()

    # Keyed on the pin: a changed pin forces a real build + a container
    # replacement, and an unchanged pin costs nothing.
    assert 'built_revision_file="$STATE_DIR/dittobench-built-revision"' in wrapper
    assert 'if [ "$built_revision" != "$checksum" ]; then' in wrapper
    assert "build --pull dittobench-api" in wrapper
    assert "up -d --no-deps --no-build dittobench-api" in wrapper
    assert 'printf \'%s\\n\' "$checksum" > "$built_revision_file"' in wrapper


def test_validator_requires_binary_provenance_from_the_pinned_scorer() -> None:
    """The requirement is committed beside the pin and moves with it.

    The pinned dittobench-api revision links its identity into the binary, so
    the validator can insist on compiled-in evidence instead of trusting an
    environment variable that a recreated container makes say anything.
    """
    compose = yaml.safe_load(COMPOSE_PATH.read_text())
    environment = compose["services"]["ditto-subnet"]["environment"]

    assert environment["VALIDATOR_SCORER_REQUIRE_BINARY_PROVENANCE"] == "1"


def test_validator_hotkey_access_is_read_only_and_service_scoped() -> None:
    compose = yaml.safe_load(COMPOSE_PATH.read_text())
    services = compose["services"]
    validator = services["ditto-subnet"]

    assert validator["cap_drop"] == ["ALL"]
    assert validator["cap_add"] == ["DAC_READ_SEARCH"]
    assert services["pylon"]["cap_drop"] == ["ALL"]
    assert services["pylon"]["cap_add"] == ["DAC_READ_SEARCH"]

    assert len(validator["volumes"]) == 2
    bootstrap_mount = next(
        mount
        for mount in validator["volumes"]
        if mount["target"] == "/var/lib/ditto-validator-update"
    )
    assert bootstrap_mount == {
        "type": "volume",
        "source": "validator-update-bootstrap",
        "target": "/var/lib/ditto-validator-update",
        "read_only": False,
    }
    assert "validator-update-bootstrap" in compose["volumes"]

    wallet_mount = next(
        mount for mount in validator["volumes"] if mount["type"] == "bind"
    )
    assert wallet_mount["type"] == "bind"
    assert wallet_mount["read_only"] is True
    assert wallet_mount["bind"]["create_host_path"] is False
    assert wallet_mount["source"] == (
        "${DITTO_BITTENSOR_WALLETS_DIR:-~/.bittensor/wallets}/"
        "${VALIDATOR_WALLET_NAME}/hotkeys/${VALIDATOR_WALLET_HOTKEY}"
    )
    assert wallet_mount["target"].endswith(
        "/wallets/${VALIDATOR_WALLET_NAME}/hotkeys/${VALIDATOR_WALLET_HOTKEY}"
    )

    pylon_wallet_mount = next(
        mount
        for mount in services["pylon"]["volumes"]
        if mount["target"] == "/root/.bittensor/wallets"
    )
    assert pylon_wallet_mount == {
        "type": "bind",
        "source": "${DITTO_BITTENSOR_WALLETS_DIR:-~/.bittensor/wallets}",
        "target": "/root/.bittensor/wallets",
        "read_only": True,
        "bind": {"create_host_path": False},
    }


def test_validator_service_pins_build_and_runtime_contract() -> None:
    compose = yaml.safe_load(COMPOSE_PATH.read_text())
    services = compose["services"]
    # The legacy single-service updater's scoping label went away with it.
    for service in services.values():
        assert "io.heyditto.validator.auto-update-target" not in service.get(
            "labels", {}
        )

    validator = services["ditto-subnet"]
    assert validator["image"].endswith("ditto-subnet-validator:local}")
    assert validator["pull_policy"] == "build"
    assert validator["build"]["context"] == "."
    assert validator["build"]["args"]["DITTO_REVISION"] == (
        "${DITTO_SOURCE_REVISION:-local}"
    )
    assert validator["build"]["args"]["VALIDATOR_COMPATIBILITY_EPOCH"] == "2"
    assert int(validator["build"]["args"]["VALIDATOR_HEARTBEAT_PROTOCOL"]) == (
        HEARTBEAT_PROTOCOL_VERSION
    )
    assert validator["environment"]["VALIDATOR_EXPECTED_COMPATIBILITY_EPOCH"] == "2"
    assert validator["stop_grace_period"] == "245m"
    assert validator["environment"]["VALIDATOR_SWEEP_SECONDS"] == "30"
    assert validator["environment"]["VALIDATOR_DITTOBENCH_TIMEOUT_SECONDS"] == "9900"
    wrapper = COMPOSE_WRAPPER_PATH.read_text()
    assert 'git -C "$ROOT_DIR" rev-parse HEAD' in wrapper
    assert 'export DITTO_SOURCE_REVISION="$source_revision"' in wrapper
    assert 'export DITTO_SOURCE_IDENTITY="local-source:$source_revision"' in wrapper


def test_run_cap_stop_grace_and_updater_drains_are_coherent() -> None:
    compose = yaml.safe_load(COMPOSE_PATH.read_text())
    validator = compose["services"]["ditto-subnet"]
    run_cap_seconds = int(
        validator["environment"]["VALIDATOR_DITTOBENCH_TIMEOUT_SECONDS"]
    )
    stop_grace = validator["stop_grace_period"]
    assert stop_grace.endswith("m")
    stop_grace_seconds = int(stop_grace.removesuffix("m")) * 60

    # A direct stop and either updater can wait out the longest live ticket
    # (4h confirmation) plus five minutes for the validator's signed terminal
    # report. Keep at least 15 minutes over the 165-minute productive-run cap.
    assert stop_grace_seconds == 14_700
    assert stop_grace_seconds >= run_cap_seconds + 15 * 60

    source_wrapper = COMPOSE_WRAPPER_PATH.read_text()
    assert (
        source_wrapper.count("DITTO_VALIDATOR_COMPOSE_DRAIN_TIMEOUT_SECONDS:-14700")
        == 2
    )
    stack_updater = STACK_UPDATER_PATH.read_text()
    assert "setting VALIDATOR_AUTO_UPDATE_DRAIN_TIMEOUT_SECONDS 14700" in stack_updater


def test_source_stack_builds_pylon_with_the_reviewed_turbobt_fix() -> None:
    compose = yaml.safe_load(COMPOSE_PATH.read_text())
    pylon = compose["services"]["pylon"]
    dockerfile = PYLON_DOCKERFILE_PATH.read_text()

    assert pylon["image"] == "${PYLON_IMAGE:-ditto-subnet-pylon:local}"
    assert pylon["pull_policy"] == "build"
    assert pylon["build"]["dockerfile"] == "Dockerfile.pylon"
    context = pylon["build"]["additional_contexts"]["turbobt"]
    assert context.startswith(
        "https://github.com/ditto-assistant/turbobt.git?"
        "ref=refs/heads/ditto/subscription-id-str&checksum="
    )
    revision = context.rsplit("checksum=", 1)[1]
    assert len(revision) == 40
    assert pylon["build"]["args"]["PYLON_BASE_IMAGE"] == (
        "docker.io/backenddevelopersltd/bittensor-pylon@sha256:"
        "d7389e6132dac49cb1acad68184fd6c3759592e2e494afdb732fd8f7a3f6349a"
    )
    assert "bittensor_wallet-4.1.1-cp313-cp313-manylinux_2_28_x86_64.whl" in dockerfile
    assert "bittensor_drand-2.0.0-cp313-cp313" in dockerfile
    assert "patch_epoch_schedule.py" in dockerfile
    assert "PDM_BUILD_SCM_VERSION=1.3.1" in dockerfile
    assert "uv pip check" in dockerfile
    assert 'io.heyditto.validator.pylon-base-version="2.3.2"' in dockerfile
    assert (
        'io.heyditto.validator.epoch-schedule="subtensor-stateful-epochs-v1"'
        in dockerfile
    )
    assert (
        "--checksum=sha256:"
        "443b1fd0f497331719f23d854362ad7573314aae9fc955f1371bdafc66286875" in dockerfile
    )
    assert "/app/pylon_service/.venv/bin/python" in dockerfile
    assert (
        compose["services"]["ditto-subnet"]["environment"][
            "VALIDATOR_STACK_COMPONENT_PYLON"
        ]
        == f"source:{revision}"
    )


def test_validator_image_and_release_channel_share_compatibility_metadata() -> None:
    dockerfile = DOCKERFILE_PATH.read_text()
    workflow = RELEASE_WORKFLOW_PATH.read_text()

    assert "ARG VALIDATOR_COMPATIBILITY_EPOCH=2" in dockerfile
    assert (
        f"ARG VALIDATOR_HEARTBEAT_PROTOCOL={HEARTBEAT_PROTOCOL_VERSION}" in dockerfile
    )
    assert (
        'io.heyditto.validator.compatibility-epoch="$VALIDATOR_COMPATIBILITY_EPOCH"'
        in dockerfile
    )
    assert 'io.heyditto.validator.update-protocol="1"' in dockerfile
    assert (
        'io.heyditto.validator.heartbeat-protocol="$VALIDATOR_HEARTBEAT_PROTOCOL"'
        in dockerfile
    )
    assert 'io.heyditto.validator.compose-schema="1"' in dockerfile

    assert 'COMPATIBILITY_EPOCH: "2"' in workflow
    assert f'HEARTBEAT_PROTOCOL: "{HEARTBEAT_PROTOCOL_VERSION}"' in workflow
    assert (
        "io.heyditto.validator.heartbeat-protocol" in workflow
        and '"$exact")" = "$HEARTBEAT_PROTOCOL"' in workflow
    )
    assert "ditto-subnet-validator" in workflow
    assert "STACK_REPOSITORY: ghcr.io/ditto-assistant/ditto-subnet-stack" in workflow
    assert '--tag "$STACK_REPOSITORY:compat-$COMPATIBILITY_EPOCH"' in workflow
    assert ":sha-${{ needs.release.outputs.commit_sha }}" in workflow
    assert "packages: write" in workflow
    assert "secrets.GITHUB_TOKEN" in workflow
    assert ":latest" not in workflow
    assert "--read-only --tmpfs /tmp \\" in workflow
    assert "--cap-drop ALL --cap-add DAC_READ_SEARCH" in workflow
    assert "target=/var/lib/ditto-validator-update" in workflow
    # QEMU emulation is required for the arm64 legs of the release, and it must
    # stay pinned to an immutable commit rather than a floating tag. The exact
    # commit is Dependabot's to move, so assert the pinning discipline only.
    assert re.search(r"docker/setup-qemu-action@[0-9a-f]{40}\b", workflow)
    # Both native validator children, the sandbox daemon, both native scorer
    # children, the dedicated coding-executor scorer, patched Pylon, the
    # frozen-updater relay shim, the signed validator stack descriptor, the
    # signed screener fleet and generator scorer descriptors, and the signed
    # CPM scorer GPU image are independently built and published.
    build_action_count = sum(
        workflow.count(action)
        for action in (
            "docker/build-push-action@",
            "useblacksmith/build-push-action@",
        )
    )
    assert build_action_count == 12
    for repository in (
        "ghcr.io/ditto-assistant/ditto-subnet-validator",
        "ghcr.io/ditto-assistant/ditto-subnet-sandbox-docker",
        "ghcr.io/ditto-assistant/ditto-subnet-pylon",
        "ghcr.io/ditto-assistant/dittobench-api-sandbox",
        "ghcr.io/ditto-assistant/ditto-subnet-stack",
    ):
        assert repository in workflow
    assert (
        'raw="$(docker buildx imagetools inspect --raw "$repository@$digest")"'
        in workflow
    )
    assert 'child="$repository@$amd64_digest"' in workflow
    assert 'docker pull --platform linux/amd64 "$child"' in workflow
    assert 'exact="$STACK_REPOSITORY@$STACK_DIGEST"' in workflow
    assert 'child_exact="$STACK_REPOSITORY@$child_digest"' in workflow
    assert 'docker pull --platform "$platform" "$child_exact"' in workflow
    assert "for platform in linux/amd64 linux/arm64" in workflow
    assert "Promote only the authenticated stack descriptor" in workflow


def test_hosted_v7_parallelism_remains_tunable() -> None:
    compose = yaml.safe_load(COMPOSE_PATH.read_text())
    env = compose["services"]["dittobench-api"]["environment"]

    assert "DITTOBENCH_MAX_CONCURRENT_MEMORY_PHASES" not in env

    # The hosted knobs are exposed, under distinct anchors, and default to
    # empty so the scorer image's own shipped defaults govern. An empty value
    # is read as unset by envIntDefault, so this can never pin them to zero.
    assert env["DITTOBENCH_V7_CASE_CONCURRENCY"] == "${VALIDATOR_V7_CASE_CONCURRENCY:-}"
    assert env["DITTOBENCH_V7_EMBEDDING_CONCURRENCY"] == (
        "${VALIDATOR_V7_EMBEDDING_CONCURRENCY:-}"
    )

    assert (
        env["DITTOBENCH_V7_CASE_CONCURRENCY"]
        != env["DITTOBENCH_V7_EMBEDDING_CONCURRENCY"]
    )


def test_stack_updater_unit_outlasts_a_full_drain_and_rollback() -> None:
    stack_updater = STACK_UPDATER_PATH.read_text()
    installer = STACK_UPDATER_INSTALLER_PATH.read_text()

    def default(name: str) -> int:
        match = re.search(rf"setting {name} (\d+)\)", stack_updater)
        assert match is not None, name
        return int(match.group(1))

    drain = default("VALIDATOR_AUTO_UPDATE_DRAIN_TIMEOUT_SECONDS")
    ready = default("VALIDATOR_AUTO_UPDATE_READY_TIMEOUT_SECONDS")
    budget = re.search(r"TIMEOUT_START_SECONDS=(\d+)", stack_updater)
    assert budget is not None
    run_unit = installer.split("validator-stack-auto-update.sh run\n", 1)[1]
    unit = re.match(r"TimeoutStartSec=(\d+)\n", run_unit)
    assert unit is not None
    timeout_start = int(unit.group(1))

    assert timeout_start == int(budget.group(1))
    # Startup committed recovery: one readiness wait plus a full rollback
    # (two deploy waits, quiescence and resume). Then a fresh update follows.
    # After the drain: docker stop (30s), a candidate deploy (two readiness
    # waits) whose health wait fails, then a full rollback (two readiness
    # waits, a health wait and a resume). systemd must not SIGTERM that path.
    assert timeout_start >= drain + 30 + (5 + 7) * ready
    env_example = ENV_EXAMPLE_PATH.read_text()
    assert f"VALIDATOR_AUTO_UPDATE_DRAIN_TIMEOUT_SECONDS={drain}\n" in env_example


def test_gamma_public_proof_is_shared_only_by_trusted_weight_processes() -> None:
    compose = yaml.safe_load(COMPOSE_PATH.read_text())
    proof = "treasury-emission-approval"
    assert _compose_default(compose["secrets"][proof]["file"]) == "/dev/null"
    assert (
        _compose_default(
            compose["services"]["pylon"]["environment"][
                "DITTO_TREASURY_WEIGHT_ENFORCEMENT"
            ]
        )
        == "false"
    )
    for name, service in compose["services"].items():
        mounted = [
            item for item in service.get("secrets", []) if item["source"] == proof
        ]
        if name in {"pylon", "ditto-subnet"}:
            assert mounted == [
                {
                    "source": proof,
                    "target": "treasury-emission-approval.json",
                    "mode": 0o444,
                }
            ]
            for key in (
                "DITTO_TREASURY_SHADOW_APPROVAL_FILE",
                "DITTO_TREASURY_APPROVED_POLICY_DIGEST",
                "DITTO_TREASURY_COLLECTOR_POLICY_DIGEST",
            ):
                assert _compose_default(service["environment"][key]) == ""
                assert (
                    service["environment"][key]
                    == compose["services"]["pylon"]["environment"][key]
                )
        else:
            assert not mounted
            assert not any(
                key.startswith("DITTO_TREASURY_")
                for key in service.get("environment", {})
            )


def test_gamma_ansible_template_normalizes_false_and_keeps_public_pins() -> None:
    import pytest

    jinja2 = pytest.importorskip("jinja2", reason="optional Ansible template runtime")

    root = COMPOSE_PATH.parent
    template = (
        root / "infra/ansible/roles/validator_stack/templates/validator.env.j2"
    ).read_text()
    gamma = "\n".join(
        line for line in template.splitlines() if line.startswith("DITTO_TREASURY_")
    )
    env = jinja2.Environment(undefined=jinja2.StrictUndefined)
    env.filters["bool"] = lambda value: value in (True, "true", "yes", 1)
    vars = {
        "validator_stack_treasury_approval_path": (
            "/var/lib/ditto-validator/treasury/emission-approval.json"
        ),
        "validator_stack_treasury_policy_digest": "a" * 64,
        "validator_stack_treasury_collector_policy_digest": "b" * 64,
    }
    for disabled in (False, "false"):
        rendered = dict(
            line.split("=", 1)
            for line in env.from_string(gamma)
            .render(**vars, validator_stack_treasury_guard_enabled=disabled)
            .splitlines()
        )
        assert rendered["DITTO_TREASURY_WEIGHT_ENFORCEMENT"] == "false"
        assert rendered["DITTO_TREASURY_APPROVAL_HOST_PATH"] == "/dev/null"
        assert rendered["DITTO_TREASURY_SHADOW_APPROVAL_FILE"] == ""
        assert rendered["DITTO_TREASURY_APPROVED_POLICY_DIGEST"] == ""
        assert rendered["DITTO_TREASURY_COLLECTOR_POLICY_DIGEST"] == ""
    enabled = dict(
        line.split("=", 1)
        for line in env.from_string(gamma)
        .render(**vars, validator_stack_treasury_guard_enabled=True)
        .splitlines()
    )
    assert enabled["DITTO_TREASURY_WEIGHT_ENFORCEMENT"] == "true"
    assert (
        enabled["DITTO_TREASURY_SHADOW_APPROVAL_FILE"]
        == "/run/secrets/treasury-emission-approval.json"
    )
    assert enabled["DITTO_TREASURY_APPROVED_POLICY_DIGEST"] == "a" * 64
    assert enabled["DITTO_TREASURY_COLLECTOR_POLICY_DIGEST"] == "b" * 64


def test_validator_compose_ships_default_seccomp_and_apparmor_auto() -> None:
    compose = yaml.safe_load(COMPOSE_PATH.read_text())
    env = compose["services"]["dittobench-api"]["environment"]

    seccomp = _compose_default(env["DITTOBENCH_SANDBOX_SECCOMP_PROFILE"])
    apparmor = _compose_default(env["DITTOBENCH_SANDBOX_APPARMOR_PROFILE"])

    assert seccomp == "/opt/ditto/sandbox/seccomp-miner.json"
    assert apparmor == "auto"
    assert seccomp.lower() != "unconfined"
    assert apparmor.lower() != "unconfined"

    dockerfile = SCORER_DOCKERFILE_PATH.read_text()
    assert "services/dittobench-api/internal/sandbox/seccomp_miner.json" in dockerfile
    assert "/opt/ditto/sandbox/seccomp-miner.json" in dockerfile

    profile_path = (
        COMPOSE_PATH.parent
        / "services/dittobench-api/internal/sandbox/seccomp_miner.json"
    )
    profile = json.loads(profile_path.read_text())
    assert profile["defaultAction"] == "SCMP_ACT_ERRNO"
    allowed = {
        name
        for rule in profile["syscalls"]
        if rule.get("action") == "SCMP_ACT_ALLOW"
        for name in rule.get("names", [])
    }
    for forbidden in (
        "io_uring_setup",
        "io_uring_enter",
        "io_uring_register",
        "ptrace",
        "userfaultfd",
        "bpf",
        "perf_event_open",
        "keyctl",
        "unshare",
        "setns",
        "mount",
        "pivot_root",
    ):
        assert forbidden not in allowed, forbidden


def test_wandb_key_secret_file_is_scoped_to_validator_only() -> None:
    compose = yaml.safe_load(COMPOSE_PATH.read_text())
    secret_name = "validator-wandb-key"
    assert _compose_default(compose["secrets"][secret_name]["file"]) == "/dev/null"
    for name, service in compose["services"].items():
        mounted = [
            item for item in service.get("secrets", []) if item["source"] == secret_name
        ]
        if name == "ditto-subnet":
            assert mounted == [
                {
                    "source": secret_name,
                    "target": "validator-wandb-key",
                    "mode": 0o400,
                }
            ]
            assert _compose_default(service["environment"]["WANDB_API_KEY_FILE"]) == ""
            assert _compose_default(service["environment"]["WANDB_MODE"]) == "disabled"
        else:
            assert not mounted
            assert not any(
                key.startswith("WANDB_") for key in service.get("environment", {})
            )


def test_rootless_host_overlay_eliminates_privileged_dind() -> None:
    root = COMPOSE_PATH.parent
    overlay_path = root / "docker-compose.rootless-host.yml"
    installer_path = root / "scripts/install-validator-rootless-docker.sh"
    guard_path = root / "scripts/validator-rootless-egress-guard.sh"
    preflight_path = root / "scripts/preflight-validator-rootless-host.sh"

    class _ComposeOverlayLoader(yaml.SafeLoader):
        pass

    def _construct_compose_tag(loader: yaml.SafeLoader, node: yaml.Node) -> object:
        if isinstance(node, yaml.MappingNode):
            return loader.construct_mapping(node)
        if isinstance(node, yaml.SequenceNode):
            return loader.construct_sequence(node)
        return loader.construct_scalar(node)

    _ComposeOverlayLoader.add_constructor("!reset", _construct_compose_tag)
    _ComposeOverlayLoader.add_constructor("!override", _construct_compose_tag)

    overlay = yaml.load(overlay_path.read_text(), Loader=_ComposeOverlayLoader)
    services = overlay["services"]

    # sandbox-docker is gated behind an opt-in legacy profile, so default
    # activation runs zero privileged services.
    assert services["sandbox-docker"]["profiles"] == ["privileged-dind"]
    for name, service in services.items():
        assert service.get("privileged") is not True, name

    scorer = services["dittobench-api"]
    scorer_env = scorer["environment"]
    assert scorer["network_mode"] == "host"
    assert (
        scorer_env["DOCKER_HOST"] == "unix:///run/ditto-validator-sandbox/docker.sock"
    )
    assert scorer_env["DITTOBENCH_REQUIRE_ROOTLESS_DOCKER"] == "true"
    assert scorer_env["DITTOBENCH_REQUIRE_ISOLATED_DOCKER_DAEMON"] == "true"
    assert scorer_env["DITTOBENCH_CONTROL_AUTH_MODE"] == "enforce"
    assert "/var/run/docker.sock" not in overlay_path.read_text()

    validator_env = services["ditto-subnet"]["environment"]
    assert validator_env["VALIDATOR_EXECUTOR_ISOLATION"] == "rootless_host"
    assert validator_env["VALIDATOR_DITTOBENCH_API_URL"] == (
        "http://host.docker.internal:8000"
    )

    installer = installer_path.read_text()
    assert "--feature containerd-snapshotter=false" in installer
    assert "io.heyditto.dittobench.isolated=true" in installer
    assert "gpasswd -d" in installer
    assert "ip6tables" in installer
    assert "RemainAfterExit=yes" not in installer
    assert "validator-rootless-egress-guard.sh --watch" in installer
    assert "validator-rootless-egress-guard.sh --check-freshness" in installer
    assert "ExecStartPre=/usr/bin/systemctl is-active --quiet" in installer

    guard = guard_path.read_text()
    assert "169.254.0.0/16" in guard
    assert '-d 127.0.0.1/32 --dport "$openrouter_shim_port" -j ACCEPT' in guard
    assert 'ip6tables -N "$v6_replacement"' in guard
    assert "DVS-SANDBOX-EGRESS6" in guard
    assert "--reject-with icmp6-port-unreachable" in guard
    assert "first_output_rule()" in guard
    assert "-j DROP" not in guard
    assert "--reject-with tcp-reset" in guard
    assert "--reject-with icmp-port-unreachable" in guard

    preflight = preflight_path.read_text()
    assert "io.heyditto.dittobench.isolated=true" in preflight
    assert "io.containerd.snapshotter.v1" in preflight
    assert "DVS-SANDBOX-EGRESS" in preflight
    assert "DVS-SANDBOX-EGRESS6" in preflight
    assert "--check-freshness" in preflight
    assert "egress guard verifier missing or not executable" in preflight
