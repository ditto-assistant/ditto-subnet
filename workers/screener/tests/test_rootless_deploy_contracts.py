"""Deployment unit/script contracts for rootless screener build isolation (#417)."""

from __future__ import annotations

import subprocess
from pathlib import Path

SCREENER_DIR = Path(__file__).resolve().parents[1]
UNIT_FILE = SCREENER_DIR / "deploy/ditto-screener.service"
BOOTSTRAP_SCRIPT = SCREENER_DIR / "scripts/bootstrap-screener.sh"
UPDATE_SCRIPT = SCREENER_DIR / "scripts/update-screener.sh"
INSTALL_ROOTLESS_SCRIPT = SCREENER_DIR / "scripts/install-rootless-docker.sh"


def test_screener_service_unit_does_not_require_rootful_docker() -> None:
    content = UNIT_FILE.read_text()
    assert "docker.service" not in content
    assert "Requires=ditto-screener-egress-guard.service" in content
    assert "SupplementaryGroups=ditto-builder" in content
    for directive in (
        "NoNewPrivileges=true",
        "ProtectSystem=strict",
        "ProtectHome=true",
        "RestrictNamespaces=true",
        "CapabilityBoundingSet=",
        "DevicePolicy=closed",
    ):
        assert directive in content, f"missing hardening directive {directive!r}"


def test_bootstrap_disables_rootful_docker_and_installs_rootless_executor() -> None:
    content = BOOTSTRAP_SCRIPT.read_text()
    assert "systemctl enable --now docker" not in content
    assert "systemctl disable --now docker.service docker.socket" in content
    assert "install-rootless-docker.sh" in content
    assert "SCREENER_REQUIRE_ROOTLESS_DOCKER=1" in content


def test_updater_defaults_rootless_required_and_uses_user_systemd() -> None:
    content = UPDATE_SCRIPT.read_text()
    assert "require_rootless_docker_enabled()" in content
    assert "unix:///var/run/docker.sock" in content
    assert "ditto-screener-egress-guard.service" in content
    assert "systemctl disable --now docker.service docker.socket" in content
    assert 'gpasswd -d "$SCREENER_USER" docker' in content
    assert 'systemctl --user restart "$daemon_unit"' in content
    assert 'staged_config="$(mktemp "${target}.XXXXXX")"' in content
    assert 'mv -f -- "$staged_config" "$target"' in content
    assert 'if [[ "$had_previous" == true ]]; then' in content
    assert (
        'install -o "$owner" -g "$group" -m 0640 "$previous_config" "$staged_config"'
        in content
    )
    assert 'systemctl --user start "$daemon_unit"' in content


def test_screener_deploy_scripts_have_valid_bash_syntax() -> None:
    for script in (BOOTSTRAP_SCRIPT, UPDATE_SCRIPT, INSTALL_ROOTLESS_SCRIPT):
        proc = subprocess.run(
            ["bash", "-n", str(script)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"bash -n failed for {script.name}: {proc.stderr}"
