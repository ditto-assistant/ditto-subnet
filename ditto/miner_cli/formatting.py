"""Stdlib-only plain-text formatting helpers for the ``ditto`` miner CLI."""

from __future__ import annotations

from datetime import UTC, datetime


def short_id(value: object) -> str:
    """Return the first 8 characters of an ID, or ``-`` when missing."""
    if not value:
        return "-"
    return str(value)[:8]


def short_ts(value: object) -> str:
    """Format an ISO-8601 timestamp as ``YYYY-MM-DD HH:MMZ`` (UTC), or ``-``.

    Timezone-aware timestamps are converted to UTC before appending ``Z``.
    Timezone-naive timestamps are formatted without claiming UTC. Non-ISO
    strings are returned unchanged.
    """
    if not isinstance(value, str) or not value:
        return "-"
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return value
    if parsed.tzinfo is not None:
        return parsed.astimezone(UTC).strftime("%Y-%m-%d %H:%MZ")
    return parsed.strftime("%Y-%m-%d %H:%M")


def format_score(value: object) -> str:
    """Format a numeric score to 4 decimal places, or ``-`` when missing."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f"{float(value):.4f}"
    return "-"


def format_int(value: object) -> str:
    """Format an integer cell, rendering ``None`` as ``-`` instead of ``None``."""
    if value is None or isinstance(value, bool):
        return "-"
    if isinstance(value, int):
        return str(value)
    return str(value)


def format_table(headers: list[str], rows: list[list[str]]) -> str:
    """Render an aligned plain-text table using stdlib only."""
    col_count = len(headers)
    widths = [len(header) for header in headers]
    for row_idx, row in enumerate(rows):
        if len(row) != col_count:
            raise ValueError(
                f"row {row_idx} has {len(row)} cell(s), expected {col_count}"
            )
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))
    lines = ["  ".join(h.ljust(widths[i]) for i, h in enumerate(headers))]
    lines.append("  ".join("-" * w for w in widths))
    for row in rows:
        lines.append("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)))
    return "\n".join(lines)
