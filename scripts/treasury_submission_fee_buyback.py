#!/usr/bin/env python3
"""Operator CLI for SN118 submission-fee buyback-and-burn sweeps.

Defaults to ``--dry-run`` (moves zero TAO). Pass ``--execute`` plus the exact
``--confirm`` phrase printed by ``--dry-run`` to sign and submit one sweep.
"""

from __future__ import annotations

from ditto.treasury.submission_fee_buyback import main

if __name__ == "__main__":
    raise SystemExit(main())
