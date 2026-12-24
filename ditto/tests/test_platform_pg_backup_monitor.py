"""Run the backup monitor's own tests in the CI that every pull request gets.

The Infrastructure CI workflow that lists them is operator-dispatched, and an
alert that silently stopped working is the failure these tests exist to prevent.
"""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parents[2]


def test_backup_monitor_suite() -> None:
    result = subprocess.run(
        [sys.executable, str(ROOT / "infra/scripts/pg-restore/test_monitor.py")],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
