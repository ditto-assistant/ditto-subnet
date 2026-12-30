"""Environment configuration for the Cathedral eval worker.

Secrets are read from files only (``*_FILE``), which must be private (no group
or other permission bits). Their contents are never logged or kept in reprs.
"""

from __future__ import annotations

import os
import re
import stat
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path


class ConfigError(ValueError):
    """The worker cannot start with this environment."""


_ORIGIN = re.compile(r"https://[A-Za-z0-9.-]+(:[0-9]{1,5})?")
_TEMPLATE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
_HOTEL = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_TEAM_ID = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
_DIND = re.compile(r"docker:[0-9][0-9.]*-dind")


@dataclass(frozen=True)
class WorkerConfig:
    platform_url: str
    platform_token_file: str
    cathedral_api_url: str
    cathedral_api_key_file: str
    hotel_id: str | None
    cathedral_team_id: str | None = None
    room_image: str = "docker:27-dind"
    max_rooms: int = 1
    max_spend_usd: float = 10.0
    poll_seconds: float = 30.0
    min_lifetime_seconds: int = 1800
    lifetime_slack_seconds: int = 900
    max_exec_seconds: int = 4 * 3600
    worker_id: str = field(default="cathedral-eval")

    @property
    def tenancy(self) -> str:
        return "dedicated" if self.hotel_id else "shared"


def read_secret_file(path: str, what: str) -> str:
    """Read a mode-600 secret file. Never echoes the value."""
    try:
        info = os.stat(path)
    except OSError as exc:
        raise ConfigError(f"{what} file is unreadable ({type(exc).__name__})") from exc
    if not stat.S_ISREG(info.st_mode):
        raise ConfigError(f"{what} file is not a regular file")
    if info.st_mode & 0o077:
        raise ConfigError(f"{what} file must not be group/other accessible (600)")
    try:
        value = Path(path).read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise ConfigError(f"{what} file is unreadable ({type(exc).__name__})") from exc
    if not value:
        raise ConfigError(f"{what} file is empty")
    return value


def _int(env: Mapping[str, str], key: str, default: int, lo: int, hi: int) -> int:
    raw = env.get(key, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{key} must be an integer") from exc
    if not lo <= value <= hi:
        raise ConfigError(f"{key} must be between {lo} and {hi}")
    return value


def _float(
    env: Mapping[str, str], key: str, default: float, lo: float, hi: float
) -> float:
    raw = env.get(key, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"{key} must be a number") from exc
    if not lo < value <= hi:
        raise ConfigError(f"{key} must be in ({lo}, {hi}]")
    return value


def _origin(env: Mapping[str, str], key: str, default: str | None = None) -> str:
    value = (env.get(key) or default or "").strip().rstrip("/")
    if not _ORIGIN.fullmatch(value):
        raise ConfigError(f"{key} must be an https origin without a path")
    return value


def _file(env: Mapping[str, str], key: str) -> str:
    value = env.get(key, "").strip()
    if not value or not os.path.isabs(value):
        raise ConfigError(f"{key} must be an absolute file path")
    return value


def load_config(env: Mapping[str, str] | None = None) -> WorkerConfig:
    env = os.environ if env is None else env
    hotel = env.get("CATHEDRAL_EVAL_HOTEL_ID", "").strip() or None
    if hotel is not None and not _HOTEL.fullmatch(hotel):
        raise ConfigError("CATHEDRAL_EVAL_HOTEL_ID is malformed")
    team_id = env.get("CATHEDRAL_TEAM_ID", "").strip() or None
    if team_id is not None and not _TEAM_ID.fullmatch(team_id):
        raise ConfigError("CATHEDRAL_TEAM_ID must be a UUID")
    room_image = env.get("CATHEDRAL_EVAL_ROOM_IMAGE", "").strip() or "docker:27-dind"
    if not _DIND.fullmatch(room_image):
        raise ConfigError("CATHEDRAL_EVAL_ROOM_IMAGE must be a docker:*-dind image")
    config = WorkerConfig(
        platform_url=_origin(env, "CATHEDRAL_EVAL_PLATFORM_URL"),
        platform_token_file=_file(env, "CATHEDRAL_EVAL_PLATFORM_TOKEN_FILE"),
        cathedral_api_url=_origin(
            env, "CATHEDRAL_API_URL", "https://api.polaris.computer"
        ),
        cathedral_api_key_file=_file(env, "CATHEDRAL_API_KEY_FILE"),
        hotel_id=hotel,
        cathedral_team_id=team_id,
        room_image=room_image,
        max_rooms=_int(env, "CATHEDRAL_EVAL_MAX_ROOMS", 1, 1, 32),
        max_spend_usd=_float(env, "CATHEDRAL_EVAL_MAX_SPEND_USD", 10.0, 0.0, 500.0),
        poll_seconds=_float(env, "CATHEDRAL_EVAL_POLL_SECONDS", 30.0, 0.0, 3600.0),
        min_lifetime_seconds=_int(
            env, "CATHEDRAL_EVAL_MIN_LIFETIME_SECONDS", 1800, 600, 86_400
        ),
        lifetime_slack_seconds=_int(
            env, "CATHEDRAL_EVAL_LIFETIME_SLACK_SECONDS", 900, 0, 86_400
        ),
        max_exec_seconds=_int(
            env, "CATHEDRAL_EVAL_MAX_EXEC_SECONDS", 4 * 3600, 60, 86_400
        ),
        worker_id=env.get("CATHEDRAL_EVAL_WORKER_ID", "").strip() or "cathedral-eval",
    )
    # Fail at start, not mid-lease, when a secret file is missing or too open.
    read_secret_file(config.platform_token_file, "CATHEDRAL_EVAL_PLATFORM_TOKEN")
    read_secret_file(config.cathedral_api_key_file, "CATHEDRAL_API_KEY")
    return config


def template_ok(template: str) -> bool:
    return bool(_TEMPLATE.fullmatch(template))
