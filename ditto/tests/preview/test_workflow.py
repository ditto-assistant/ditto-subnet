from __future__ import annotations

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SETUP_NODE = "actions/setup-node@820762786026740c76f36085b0efc47a31fe5020"


def _export_snapshot_env(
    tmp_path: Path, *, free_kib: int, dump_fails: bool
) -> dict[str, str]:
    """Environment that runs export-snapshot.sh against stub sudo/psql/pg_dump/df."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stubs = {
        # Drop "-u USER" so the stubbed tools run as the test user.
        "sudo": '[ "$1" = -u ] && shift 2\nexec "$@"\n',
        "psql": "echo 1073741824\n",
        "pg_dump": (
            'for arg; do case "$arg" in --file=*) out="${arg#--file=}";; esac; done\n'
            'printf PGDMP-partial > "$out"\n' + ("exit 1\n" if dump_fails else "")
        ),
        "df": (
            "echo 'Filesystem 1024-blocks Used Available Capacity Mounted'\n"
            f"echo 'disk 104857600 0 {free_kib} 0% /'\n"
        ),
    }
    for name, body in stubs.items():
        stub = bin_dir / name
        stub.write_text("#!/bin/sh\n" + body)
        stub.chmod(0o755)
    (tmp_path / "staging").mkdir()
    (tmp_path / "legacy").mkdir()
    return {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "SN118_PREVIEW_STAGING_DIR": str(tmp_path / "staging"),
        "SN118_PREVIEW_LEGACY_DIR": str(tmp_path / "legacy"),
    }


def _run_export(env: dict[str, str], output: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["sh", str(ROOT / "preview/cloud/export-snapshot.sh"), str(output)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
