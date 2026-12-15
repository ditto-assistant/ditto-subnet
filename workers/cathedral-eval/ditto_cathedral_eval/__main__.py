"""``python -m ditto_cathedral_eval``: lease, run in Cathedral, submit."""

from __future__ import annotations

import asyncio
import logging
import sys

from .config import ConfigError
from .runner import amain


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        stream=sys.stdout,
    )
    try:
        asyncio.run(amain())
    except ConfigError as error:
        logging.getLogger("ditto_cathedral_eval").error("config: %s", error)
        return 78
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
