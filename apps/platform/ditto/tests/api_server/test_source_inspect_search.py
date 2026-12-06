"""Unit coverage for the operator source search over a submission tarball.

The case this exists for: a real submission's ``baseline.rs`` runs 10,000+
lines and the graded ``RunResponse`` construction sits somewhere in the middle
of it. With only a 400-line excerpt reader, finding that construction costs six
to eight blind reads. These tests pin the properties that make one call enough
-- and, just as importantly, the bounds that keep the answer small.
"""

import io
import tarfile
from typing import Any, cast

import pytest

from ditto.api_server.source_inspect import (
    MAX_SEARCH_CONTEXT,
    MAX_SEARCH_MATCHES,
    MAX_SEARCH_SCAN,
    SEARCH_LINE_CHARS,
    SourceInspectError,
    TarSourceInspector,
)


def _tarball(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, raw in files.items():
            member = tarfile.TarInfo(name)
            member.size = len(raw)
            archive.addfile(member, io.BytesIO(raw))
    return buffer.getvalue()


def _big_baseline(construction_line: int, total_lines: int) -> bytes:
    lines = ["    let _ = 0;"] * total_lines
    lines[construction_line - 1] = "    Ok(protocol::RunResponse { answer, abstain })"
    return ("\n".join(lines) + "\n").encode()


def _inspector(files: dict[str, bytes]) -> TarSourceInspector:
    return TarSourceInspector(_tarball(files))


def _rows(result: dict[str, object], key: str) -> list[dict[str, Any]]:
    """The wire shape is ``dict[str, object]``; name the row lists once."""
    return cast(list[dict[str, Any]], result[key])


def test_search_returns_bounded_context_lines() -> None:
    inspector = _inspector({"src/lib.rs": b"a\nb\nTARGET\nd\ne\n"})

    found = inspector.search("TARGET", context=1)

    match = _rows(found, "matches")[0]
    assert match["context_before"] == [{"line": 2, "text": "b"}]
    assert match["context_after"] == [{"line": 4, "text": "d"}]

    # Context is clamped, never trusted from the caller.
    clamped = inspector.search("TARGET", context=MAX_SEARCH_CONTEXT + 99)
    clamped_match = _rows(clamped, "matches")[0]
    assert len(clamped_match["context_before"]) == 2
    assert len(clamped_match["context_after"]) == 2


def test_search_clips_long_lines_and_caps_the_page() -> None:
    """The response must never be able to blow an MCP client's token ceiling.

    A minified single-line bundle and a pattern that matches every line are
    both ordinary in miner artifacts; neither may turn one call into megabytes.
    """
    inspector = _inspector(
        {
            "src/min.js": b"var answer=" + b"x" * 4000 + b";\n",
            "src/many.rs": b"answer\n" * 400,
        }
    )

    found = inspector.search("answer", limit=MAX_SEARCH_MATCHES + 500)

    assert found["limit"] == MAX_SEARCH_MATCHES
    assert found["returned"] == MAX_SEARCH_MATCHES
    assert found["has_more"] is True

    minified = inspector.search("answer", path_glob="*.js")
    assert len(_rows(minified, "matches")[0]["text"]) == SEARCH_LINE_CHARS


def test_search_stops_scanning_at_the_match_cap_and_says_so() -> None:
    inspector = _inspector({"src/many.rs": b"answer\n" * (MAX_SEARCH_SCAN + 50)})

    found = inspector.search("answer")

    assert found["truncated"] is True
    assert found["match_count"] == MAX_SEARCH_SCAN


def test_search_is_case_sensitive_unless_asked() -> None:
    inspector = _inspector({"src/lib.rs": b"RunResponse\nrunresponse\n"})

    assert inspector.search("RunResponse")["match_count"] == 1
    assert inspector.search("RunResponse", ignore_case=True)["match_count"] == 2


def test_bad_pattern_is_a_typed_inspect_error_not_a_crash() -> None:
    inspector = _inspector({"src/lib.rs": b"x\n"})

    with pytest.raises(SourceInspectError) as invalid:
        inspector.search("(unclosed")
    assert invalid.value.code == "search-pattern-invalid"

    with pytest.raises(SourceInspectError) as too_long:
        inspector.search("x" * 5000)
    assert too_long.value.code == "search-pattern-invalid"

    with pytest.raises(SourceInspectError) as bad_mode:
        inspector.search("x", mode="fuzzy")
    assert bad_mode.value.code == "search-mode-invalid"
