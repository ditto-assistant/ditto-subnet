"""Unit coverage for the bounded whole-file text snapshot behind source diffs.

Issue #480: the snapshot used to spend its combined text budget in ARCHIVE
order. A starter-kit crate stores ~2.4 MB of fixture JSON under ``fixtures/``
before ``src/``, so a large authored ``src/baseline.rs`` was silently dropped
and every diff built on the snapshot then called it a deleted file. These tests
pin the replacement: members are chosen up front, smallest first, and every
readable member left out is named with the bound that excluded it.
"""

import io
import tarfile

from ditto.api_server.source_inspect import (
    TarSourceInspector,
)


def _tarball(members: list[tuple[str, bytes]]) -> bytes:
    """A gzip tarball storing ``members`` in exactly the given order."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, raw in members:
            member = tarfile.TarInfo(name)
            member.size = len(raw)
            archive.addfile(member, io.BytesIO(raw))
    return buffer.getvalue()


def test_equal_sizes_tie_break_on_path_not_archive_order() -> None:
    inspector = TarSourceInspector(
        _tarball([("z.rs", b"same\n"), ("m.rs", b"same\n"), ("a.rs", b"same\n")])
    )

    snapshot = inspector.read_text_snapshot(max_files=2)

    assert set(snapshot.texts) == {"a.rs", "m.rs"}
    assert snapshot.omitted_paths == ["z.rs"]


def test_unsafe_members_stay_invisible() -> None:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        escape = tarfile.TarInfo("../escape.rs")
        escape.size = 2
        archive.addfile(escape, io.BytesIO(b"x\n"))
        link = tarfile.TarInfo("src/link.rs")
        link.type = tarfile.SYMTYPE
        link.linkname = "/etc/passwd"
        archive.addfile(link)
        safe = tarfile.TarInfo("src/lib.rs")
        safe.size = 2
        archive.addfile(safe, io.BytesIO(b"y\n"))

    snapshot = TarSourceInspector(buffer.getvalue()).read_text_snapshot()

    assert snapshot.texts == {"src/lib.rs": "y\n"}
    assert snapshot.omitted == ()


# A tar may repeat a path. Only the LAST entry survives extraction, so every
# reader must bind to that exact entry. The bodies below have EQUAL size but
# different content, which defeats any name + size match.
_SHADOWED = b"fn run() { honest(); }\n"
_EXTRACTED = b"fn run() { cheats(); }\n"
assert len(_SHADOWED) == len(_EXTRACTED)


def _extracted_bytes(tar_bytes: bytes, path: str, tmp_path) -> bytes:
    """What extraction actually leaves on disk for ``path``."""
    with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:gz") as archive:
        archive.extractall(tmp_path, filter="data")
    return (tmp_path / path).read_bytes()
