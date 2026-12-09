import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MONOREPO_ROOT = Path(__file__).resolve().parents[3]


def workflow_text(name: str) -> str:
    return (MONOREPO_ROOT / ".github" / "workflows" / name).read_text()


def _run_egress_guard(tmp_path: Path) -> list[str]:
    command_dir = tmp_path / "bin"
    command_dir.mkdir()
    log = tmp_path / "iptables.log"
    iptables = command_dir / "iptables"
    iptables.write_text(
        "#!/usr/bin/env bash\n"
        "if [[ \"$1\" == '-D' ]]; then exit 1; fi\n"
        'printf \'%s\\n\' "$*" >> "$IPTABLES_LOG"\n'
    )
    iptables.chmod(0o755)
    identity = command_dir / "id"
    identity.write_text("#!/usr/bin/env bash\nprintf '4242\\n'\n")
    identity.chmod(0o755)
    result = subprocess.run(
        ["bash", str(ROOT / "deploy" / "executor-egress-guard.sh")],
        capture_output=True,
        check=False,
        env=os.environ
        | {
            "IPTABLES_LOG": str(log),
            "PATH": f"{command_dir}:{os.environ['PATH']}",
        },
        text=True,
    )
    assert result.returncode == 0, result.stderr
    return log.read_text().splitlines()
