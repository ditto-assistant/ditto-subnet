"""Run the real deploy script against real processes and changed settings.

The deploy used to pass while the API kept the environment from before `.env`
changed. These tests run `scripts/update.sh` itself, with small real HTTP servers
as the API, and ask those servers which settings they have.

`pm2` is a stand-in with the behaviour observed on pm2 7.0.3: `start` and
`reload` of a known app from the ecosystem file keep its old environment, and
only `delete` + `start` applies the new one. Set `DITTO_TEST_PM2` to a real pm2
binary to run the same tests against pm2.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import stat
import subprocess
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).parents[3] / "scripts"
REAL_PM2 = os.environ.get("DITTO_TEST_PM2", "")
COPIED = (
    "update.sh",
    "ecosystem.config.js",
    "pm2_deploy_plan.js",
    "pm2_env_check.js",
    "chain-transport.sh",
)

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None, reason="the deploy scripts need node"
)

# Stands in for `.venv/bin/python -m ditto.api_server`.
API = r"""#!/usr/bin/env python3
import http.server, json, os, subprocess, sys
if sys.argv[1] != "-m":
    sys.exit(0)  # the image-cleanup one-shot
port = int(sys.argv[sys.argv.index("--port") + 1]
           if "--port" in sys.argv else os.environ["API_PORT"])
commit = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
names = ("DITTO_PROBE", "DITTO_REMOVED", "POSTGRES_POOL_MAX_SIZE")
body = json.dumps({"commit": commit, "env": {n: os.environ.get(n) for n in names}})
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(body.encode())
    def log_message(self, *args): pass
http.server.ThreadingHTTPServer.allow_reuse_address = True
http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
"""

FAKE_PM2 = r"""#!/usr/bin/env python3
import json, os, signal, subprocess, sys, time
home = os.environ["PM2_HOME"]
state_file = os.path.join(home, "state.json")
state = json.load(open(state_file)) if os.path.exists(state_file) else {}
verb, args = sys.argv[1], sys.argv[2:]
with open(os.path.join(home, "calls.log"), "a") as log:
    log.write(" ".join(sys.argv[1:]) + "\n")
def alive(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True
def kill(app):
    if app["pid"] and alive(app["pid"]):
        os.killpg(app["pid"], signal.SIGKILL)
        while alive(app["pid"]):
            time.sleep(0.02)
def launch(app):
    # Double fork through sh, so no zombie keeps the pid alive.
    out = subprocess.check_output(
        [sys.executable, "-c",
         "import subprocess,sys;print(subprocess.Popen(sys.argv[1:],"
         "stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,"
         "stderr=subprocess.DEVNULL,start_new_session=True).pid)",
         app["script"], *app["args"].split()],
        cwd=app["cwd"], env=app["env"], text=True)
    app["pid"] = int(out)
if verb == "jlist":
    print(json.dumps([
        {"name": n, "pid": a["pid"], "pm2_env": {
            **a["env"], "status": "online" if alive(a["pid"]) else "stopped",
            "pm_exec_path": a["script"], "exec_interpreter": "none",
            "exec_mode": "fork_mode", "pm_cwd": a["cwd"]}}
        for n, a in state.items()]))
elif verb == "delete":
    if args[0] in os.environ.get("FAKE_PM2_KEEPS", "").split(","):
        sys.exit(1)
    kill(state.pop(args[0]))
elif verb in ("start", "reload"):
    apps = json.loads(subprocess.check_output(
        ["node", "-e", "console.log(JSON.stringify(require("
         "require('path').resolve(process.argv[1])).apps))", args[0]]))
    only = args[args.index("--only") + 1].split(",")
    for app in apps:
        name = app["name"]
        if name not in only:
            continue
        if name in state:
            kill(state[name])  # a known app keeps its OLD environment
        else:
            state[name] = {"script": app["script"], "args": app["args"],
                           "cwd": app["cwd"],
                           "env": {**os.environ, **app.get("env", {})}}
        launch(state[name])
elif verb == "kill":
    for app in state.values():
        kill(app)
    state = {}
json.dump(state, open(state_file, "w"))
"""


def executable(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


class Host:
    """A disposable Platform host: checkout, stub tools, pm2 and two ports."""

    def __init__(self, base: Path) -> None:
        self.root = base / "checkout"
        self.bin = base / "bin"
        self.home = base / "pm2"
        self.home.mkdir()
        self.primary, self.standby = free_port(), free_port()
        for name in COPIED:
            executable(
                self.root / "scripts" / name, (SCRIPTS / name).read_text("utf-8")
            )
        (self.root / "scripts/check_migration_order.py").write_text("print('head')\n")
        (self.root / ".gitignore").write_text(".env\n.env.deploy*\n.venv\nlogs\n")
        executable(self.root / ".venv/bin/python", API)
        for tool in ("uv", "docker"):
            executable(self.bin / tool, "#!/bin/sh\nexit 0\n")
        executable(self.bin / "gcloud", "#!/bin/sh\nexit 1\n")
        if REAL_PM2:
            executable(self.bin / "pm2", f'#!/bin/sh\nexec "{REAL_PM2}" "$@"\n')
        else:
            executable(self.bin / "pm2", FAKE_PM2)
        self.env = {
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "HOME": str(base),
            "PM2_HOME": str(self.home),
            "DITTO_HEALTH_TIMEOUT": "20",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_SYSTEM": os.devnull,
        }
        self.git("init", "-q", "-b", "main")
        self.git("add", "-A")
        self.commit()
        origin = base / "origin.git"
        self.git("clone", "-q", "--bare", ".", str(origin))
        self.git("remote", "add", "origin", str(origin))

    def git(self, *args: str) -> None:
        subprocess.run(["git", *args], cwd=self.root, env=self.env, check=True)

    def commit(self) -> None:
        self.git(
            *("-c", "user.name=test", "-c", "user.email=test@example.invalid"),
            *("commit", "-q", "--allow-empty", "-m", "deploy"),
        )

    def settings(self, **values: str) -> None:
        rows = {
            "API_PORT": str(self.primary),
            "DITTO_PLATFORM_STANDBY_PORT": str(self.standby),
            "POSTGRES_POOL_MAX_SIZE": "20",
            **values,
        }
        (self.root / ".env").write_text(
            "".join(f"{key}={value}\n" for key, value in rows.items())
        )

    def deploy(self, **extra: str) -> subprocess.CompletedProcess[str]:
        """Deploy a new commit, so a passing commit gate proves nothing here."""
        self.commit()
        self.git("push", "-q", "origin", "main")
        return subprocess.run(
            ["bash", "scripts/update.sh"],
            cwd=self.root,
            env={**self.env, **extra},
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=120,
        )

    def running(self, port: int) -> dict[str, str | None]:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health") as response:
            env: dict[str, str | None] = json.load(response)["env"]
            return env

    def pm2(self, *args: str) -> str:
        return subprocess.run(
            [str(self.bin / "pm2"), *args],
            cwd=self.root,
            env=self.env,
            check=True,
            capture_output=True,
            text=True,
        ).stdout


@pytest.fixture
def host(tmp_path: Path) -> Iterator[Host]:
    # pm2 reports symlink-resolved paths; macOS temp directories are symlinks.
    host = Host(tmp_path.resolve())
    try:
        yield host
    finally:
        host.pm2("kill")


def test_deploy_applies_changed_and_removed_settings(host: Host) -> None:
    host.settings(DITTO_PROBE="old-value", DITTO_REMOVED="gone")
    first = host.deploy()
    assert first.returncode == 0, first.stdout
    assert host.running(host.primary)["DITTO_PROBE"] == "old-value"

    host.settings(DITTO_PROBE="new-value")
    second = host.deploy()
    assert second.returncode == 0, second.stdout
    assert host.running(host.primary) == {
        "DITTO_PROBE": "new-value",
        "DITTO_REMOVED": None,
        "POSTGRES_POOL_MAX_SIZE": "20",
    }
    # The standby's own database pool still wins over the shared .env.
    assert host.running(host.standby) == {
        "DITTO_PROBE": "new-value",
        "DITTO_REMOVED": None,
        "POSTGRES_POOL_MAX_SIZE": "8",
    }
    # Standby is replaced and proven before the primary is touched.
    output = second.stdout
    assert (
        output.index("ditto-api-standby is running with the current settings")
        < output.index("ditto-api is running with the current settings")
        < output.index("deployed-commit=")
    )
    if not REAL_PM2:
        calls = (host.home / "calls.log").read_text().splitlines()
        deletes = [call for call in calls if call.startswith("delete")]
        assert deletes[0] == "delete ditto-api-standby"
        assert deletes[-1] == "delete ditto-api"
    assert "old-value" not in first.stdout + output
    assert "new-value" not in first.stdout + output


@pytest.mark.skipif(bool(REAL_PM2), reason="needs a pm2 that refuses to delete")
@pytest.mark.parametrize("stuck", ["ditto-api-standby", "ditto-api"])
def test_deploy_fails_when_a_process_keeps_old_settings(host: Host, stuck: str) -> None:
    host.settings(DITTO_PROBE="old-value")
    first = host.deploy()
    assert first.returncode == 0, first.stdout

    host.settings(DITTO_PROBE="new-value")
    second = host.deploy(FAKE_PM2_KEEPS=stuck)
    assert second.returncode != 0
    assert f"{stuck} is running with old settings: DITTO_PROBE" in second.stdout
    assert "deployed-commit=" not in second.stdout
    assert "old-value" not in second.stdout
    assert "new-value" not in second.stdout
    record = json.loads((host.root / "logs/last-deploy.json").read_text())
    assert record["result"] == "failed"
    if stuck == "ditto-api-standby":
        assert "primary was not touched" in second.stdout
        calls = (host.home / "calls.log").read_text().splitlines()
        assert calls.count("delete ditto-api") == 0


def test_settings_check_fails_when_it_cannot_tell(host: Host) -> None:
    host.settings()
    result = subprocess.run(
        ["node", "scripts/pm2_env_check.js", "scripts/ecosystem.config.js"]
        + ["ditto-api", ".env"],
        cwd=host.root,
        env=host.env,
        input="[]",
        text=True,
        capture_output=True,
    )
    assert result.returncode == 2
    assert "no running process" in result.stderr
