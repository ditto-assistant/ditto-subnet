"""Generator unreleased-copy signal: detect copies of earlier unreleased generators.

Mirrors :mod:`ditto.api_server.unreleased_copy` for the DittoBench generator
competition. Produces a **hold** for operator review — never an auto-reject.

For a candidate generator ``C`` submitted at ``t`` and every other indexed
generator ``S``:

* ``S`` must belong to a different canonical owner (same hotkey, same
  ``owner_key`` / coldkey, and attested hotkey links are one owner), be
  submitted strictly before ``C``, must not be a ``public_default`` generator,
  and must **not** have been publicly released before ``t`` (via
  ``generator_source_releases`` or an exact-SHA public handoff).
* Shared features are extracted from non-vendor, non-test source and data files:
  - ``file_hash``: normalized comment-stripped whole-file digest (catches
    byte-identical or whitespace-tweaked skeleton files such as PRNG/main).
  - ``file_shape``: whole-file alpha-renamed Go token digest (catches
    whole-file rename-only copies even when paths and identifiers change).
  - ``line``: normalized non-trivial line (length > 8 chars after stripping
    comments and collapsing whitespace, excluding boilerplate).
  - ``shape_win``: 3-line sliding window of alpha-renamed Go code tokens
    (catches multi-file rename-only variants and partial structural copies).
  - ``text``: normalized string literal with at least four words (catches
    reformatted prompt/case templates).
* A shared feature counts only if it is not:
  - in the packaged generator starter-kit / datagen public corpus (removed when
    the index is built),
  - in any ``public_default`` generator submission,
  - in **any** generator publicly released before ``t``,
  - in any of ``C``'s owner's own generators submitted strictly before ``S``
    (the candidate's owner held it first),
  - common: held by at least :data:`COMMON_OWNER_FLOOR` distinct other owners
    among generators submitted before ``t`` (shared idiom).

Everything here is pure and stdlib-only so the corpus builder can load it
standalone. Storage lives in :mod:`ditto.db.queries.generator_unreleased_copy`.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import posixpath
import re
import tarfile
import tokenize
import zlib
from array import array
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from functools import lru_cache
from pathlib import Path, PurePosixPath
from uuid import UUID

ITEMS_VERSION = "guc1"
SIGNAL_VERSION = "guc1"

KIND_FILE_HASH = "file_hash"
KIND_FILE_SHAPE = "file_shape"
KIND_LINE = "line"
KIND_SHAPE_WIN = "shape_win"
KIND_TEXT = "text"
KINDS = (KIND_FILE_HASH, KIND_FILE_SHAPE, KIND_LINE, KIND_SHAPE_WIN, KIND_TEXT)

KIND_WEIGHTS: Mapping[str, float] = {
    KIND_FILE_HASH: 10.0,
    KIND_FILE_SHAPE: 8.0,
    KIND_LINE: 1.0,
    KIND_SHAPE_WIN: 1.0,
    KIND_TEXT: 1.0,
}

DEFAULT_THRESHOLD = 40.0
COMMON_OWNER_FLOOR = 4
MAX_EVIDENCE_ITEMS = 60
MAX_MATCHES = 5
HOLD_REASON_MAX_LOCATIONS = 8

# Archive extraction bounds (aligned with ditto.generator_archive).
_MAX_ARCHIVE_BYTES = 4 << 20
_MAX_SOURCE_BYTES = 32 << 20
_MAX_SOURCE_FILES = 4096
_MAX_TAR_BYTES = _MAX_SOURCE_BYTES + (_MAX_SOURCE_FILES + 2) * 2048 + (20 << 10)
_MAX_FILE_BYTES = 256 * 1024
_MAX_ITEMS = 200_000

_MIN_LINE_CHARS = 9  # strictly > 8 chars after trimming/collapsing whitespace
_MIN_FILE_LINES = 5
_MIN_FILE_SHAPE_LINES = 8
_SHAPE_WINDOW = 3
_MIN_SHAPE_WIN_TOKENS = 12
_MIN_TEXT_WORDS = 4
_MIN_TEXT_CHARS = 20
_PREVIEW_CHARS = 120

_SKIP_DIRS = frozenset(
    {
        "vendor",
        ".git",
        "testdata",
        "fixtures",
        "node_modules",
        "__pycache__",
        ".venv",
        "venv",
        "dist",
        "target",
    }
)

_SKIP_FILENAMES = frozenset(
    {
        "go.mod",
        "go.sum",
        "go.work",
        "go.work.sum",
        "license",
        "license.txt",
        "license.md",
        "copying",
        "notice",
    }
)

_SKIP_EXTENSIONS = frozenset(
    {
        ".md",
        ".rst",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".svg",
        ".ico",
        ".pdf",
        ".bin",
        ".exe",
        ".so",
        ".dylib",
        ".dll",
        ".a",
        ".o",
        ".zip",
        ".gz",
        ".tar",
        ".xz",
        ".bz2",
        ".zst",
        ".wasm",
    }
)

_GO_KEYWORDS_AND_BUILTINS = frozenset(
    {
        # Go keywords
        "break",
        "case",
        "chan",
        "const",
        "continue",
        "default",
        "defer",
        "else",
        "fallthrough",
        "for",
        "func",
        "go",
        "goto",
        "if",
        "import",
        "interface",
        "map",
        "package",
        "range",
        "return",
        "select",
        "struct",
        "switch",
        "type",
        "var",
        # Go predeclared types, constants, functions
        "any",
        "append",
        "bool",
        "byte",
        "cap",
        "clear",
        "close",
        "comparable",
        "complex",
        "complex64",
        "complex128",
        "copy",
        "delete",
        "error",
        "false",
        "float32",
        "float64",
        "imag",
        "int",
        "int8",
        "int16",
        "int32",
        "int64",
        "iota",
        "len",
        "make",
        "max",
        "min",
        "new",
        "nil",
        "panic",
        "print",
        "println",
        "real",
        "recover",
        "rune",
        "string",
        "true",
        "uint",
        "uint8",
        "uint16",
        "uint32",
        "uint64",
        "uintptr",
    }
)

_BOILERPLATE_LINES = frozenset(
    {
        "if err != nil {",
        "if err != nil { return err }",
        "if err != nil { return nil, err }",
        "return nil",
        "return err",
        "return nil, err",
        "return false",
        "return true",
        "func main() {",
    }
)

_WS_RE = re.compile(r"\s+")
_WORD_RE = re.compile(r"[^\W_]+")
_ESCAPE_RE = re.compile(r"\\(?:u[0-9a-fA-F]{4}|U[0-9a-fA-F]{8}|x[0-9a-fA-F]{2}|.)")
_PLACEHOLDER_RE = re.compile(
    r"%[-+ #0]*\d*(?:\.\d+)?[sdifgxXvqrcoeEbtTpuw]|\{[^{}\s]*\}"
)
_QUOTED_IMPORT_RE = re.compile(r'^(?:[A-Za-z_][A-Za-z0-9_]*\s+|\.\s+|_\s+)?"[^"]+"$')
_GO_TOKEN_RE = re.compile(
    r"""
    (?P<str>"(?:\\.|[^"\\])*"|`[^`]*`|'(?:\\.|[^'\\])*')
    |(?P<num>0[xXoObB][0-9a-fA-F_]+|\d[\d_]*(?:\.[\d_]+)?(?:[eE][+-]?[\d_]+)?)
    |(?P<ident>[A-Za-z_][A-Za-z0-9_]*)
    |(?P<op><<=|>>=|&\^=|:=|<-|\.\.\.|==|!=|<=|>=|&&|\|\||<<|>>|&\^|\+=|-=|\*=|/=|%=|&=|\|=|\^=|\+\+|--|[+\-*/%&|^!<>=~:;,.()\[\]{}])
    """,
    re.VERBOSE,
)

_KIND_CODES = {kind: code for code, kind in enumerate(KINDS)}
_KIND_MASK = 0x7

_PUBLIC_CORPUS_PATH = (
    Path(__file__).resolve().parents[1]
    / "anticopy"
    / f"generator_public_items_{ITEMS_VERSION}.bin.gz"
)


@dataclass(frozen=True)
class GeneratorItem:
    """One extracted generator feature and its first occurrence."""

    kind: str
    key: int
    path: str
    line: int
    preview: str


@dataclass(frozen=True)
class GeneratorArchiveItems:
    """All extracted features of one generator archive."""

    items: dict[int, GeneratorItem]
    files_scanned: int
    files_skipped: int


@dataclass(frozen=True)
class IndexedGenerator:
    """One generator submission in the comparison pool."""

    submission_id: UUID
    owner: str
    submitted_at: datetime
    released_at: datetime | None
    keys: frozenset[int]
    public_default: bool = False
    hotkey: str = ""
    owner_key: str = ""
    status: str = ""
    name: str | None = None
    source_sha256: str = ""


@dataclass(frozen=True)
class GeneratorSharedItem:
    kind: str
    preview: str
    candidate_path: str
    candidate_line: int
    matched_path: str
    matched_line: int


@dataclass(frozen=True)
class GeneratorPairMatch:
    matched_submission_id: UUID
    matched_hotkey: str
    matched_owner_key: str
    matched_name: str | None
    matched_status: str
    matched_submitted_at: datetime
    matched_released_at: datetime | None
    score: float
    shared_count: int
    shared_by_kind: dict[str, int]
    shared_keys: frozenset[int] = field(repr=False)
    items: tuple[GeneratorSharedItem, ...] = ()


@dataclass(frozen=True)
class GeneratorCopySignal:
    version: str
    candidate_submission_id: UUID
    threshold: float
    flagged: bool
    top_score: float
    candidate_item_count: int
    compared_submission_count: int
    excluded: dict[str, int]
    matches: tuple[GeneratorPairMatch, ...]


def item_key(kind: str, payload: str) -> int:
    """Stable signed 64-bit key with ``kind`` packed in the low 3 bits."""
    digest = hashlib.sha256(f"{ITEMS_VERSION}:{kind}:{payload}".encode()).digest()
    value = int.from_bytes(digest[:8], "big", signed=True)
    return (value & ~_KIND_MASK) | _KIND_CODES[kind]


def key_kind(key: int) -> str:
    return KINDS[key & _KIND_MASK]


def pair_score(keys: Iterable[int]) -> float:
    return round(sum(KIND_WEIGHTS[key_kind(k)] for k in keys), 2)


@lru_cache(maxsize=1)
def public_generator_item_keys() -> frozenset[int]:
    """Packaged public generator starter-kit and datagen feature keys."""
    if not _PUBLIC_CORPUS_PATH.is_file():
        return frozenset()
    with gzip.open(_PUBLIC_CORPUS_PATH, "rb") as handle:
        raw = handle.read()
    values = array("q")
    values.frombytes(raw)
    if array("q", [1]).tobytes()[0] == 1:
        # File is stored big-endian int64 (matches build_public_items.py).
        values.byteswap()
    return frozenset(values)


def should_skip_path(path: str) -> bool:
    """Whether a generator archive member is excluded from comparison."""
    clean = path
    while clean.startswith("./"):
        clean = clean[2:]
    clean = clean.lstrip("/")
    if not clean:
        return True
    p = PurePosixPath(clean)
    parts_lower = [part.lower() for part in p.parts]
    if any(part in _SKIP_DIRS for part in parts_lower[:-1]):
        return True
    name_lower = p.name.lower()
    if name_lower in _SKIP_FILENAMES or name_lower.startswith("readme"):
        return True
    if name_lower.endswith("_test.go"):
        return True
    return p.suffix.lower() in _SKIP_EXTENSIONS


def _strip_go_comments(source: str) -> list[tuple[int, str]]:
    """Strip ``//`` and ``/* ... */`` comments while preserving 1-based lines."""
    out: list[str] = []
    i = 0
    n = len(source)
    in_dq = False
    in_sq = False
    in_bt = False
    in_line_comment = False
    in_block_comment = False
    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""
        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
                out.append("\n")
            i += 1
            continue
        if in_block_comment:
            if ch == "*" and nxt == "/":
                in_block_comment = False
                out.append(" ")
                i += 2
            else:
                if ch == "\n":
                    out.append("\n")
                i += 1
            continue
        if in_dq:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(nxt)
                i += 2
                continue
            if ch == '"':
                in_dq = False
            i += 1
            continue
        if in_sq:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(nxt)
                i += 2
                continue
            if ch == "'":
                in_sq = False
            i += 1
            continue
        if in_bt:
            out.append(ch)
            if ch == "`":
                in_bt = False
            i += 1
            continue
        if ch == "/" and nxt == "/":
            in_line_comment = True
            i += 2
            continue
        if ch == "/" and nxt == "*":
            in_block_comment = True
            i += 2
            continue
        if ch == '"':
            in_dq = True
            out.append(ch)
            i += 1
            continue
        if ch == "'":
            in_sq = True
            out.append(ch)
            i += 1
            continue
        if ch == "`":
            in_bt = True
            out.append(ch)
            i += 1
            continue
        out.append(ch)
        i += 1
    return list(enumerate("".join(out).splitlines(), start=1))


def _normalize_line(line: str) -> str:
    return _WS_RE.sub(" ", line.strip())


def _is_go_header_line(norm: str, *, in_import_block: bool) -> tuple[bool, bool]:
    """Return ``(is_header, next_in_import_block)`` for one normalized Go line."""
    if in_import_block:
        if norm == ")":
            return True, False
        return True, True
    if norm.startswith("package "):
        return True, False
    if norm == "import (" or norm.startswith("import ("):
        return True, ")" not in norm
    if norm.startswith("import "):
        return True, False
    if _QUOTED_IMPORT_RE.match(norm):
        return True, False
    return False, False


def _tokenize_go_line(norm: str) -> list[tuple[str, str]]:
    """Return ``(kind, value)`` tokens for one normalized Go line."""
    tokens: list[tuple[str, str]] = []
    for m in _GO_TOKEN_RE.finditer(norm):
        if m.group("str") is not None:
            tokens.append(("str", m.group("str")))
        elif m.group("num") is not None:
            tokens.append(("num", m.group("num")))
        elif m.group("ident") is not None:
            ident = m.group("ident")
            if ident in _GO_KEYWORDS_AND_BUILTINS:
                tokens.append(("kw", ident))
            else:
                tokens.append(("id", ident))
        elif m.group("op") is not None:
            tokens.append(("op", m.group("op")))
    return tokens


def _alpha_rename(token_lists: Sequence[Sequence[tuple[str, str]]]) -> tuple[str, int]:
    """Alpha-rename non-keyword identifiers consistently across ``token_lists``.

    String literals collapse to ``STR`` so a rename-only variant that also
    tweaks identifier/label strings retains the exact structural signature.
    Returns ``(canonical_string, token_count)``.
    """
    mapping: dict[str, str] = {}
    rendered_lines: list[str] = []
    total_tokens = 0
    for tokens in token_lists:
        parts: list[str] = []
        for kind, value in tokens:
            total_tokens += 1
            if kind == "id":
                alias = mapping.get(value)
                if alias is None:
                    alias = f"I{len(mapping)}"
                    mapping[value] = alias
                parts.append(alias)
            elif kind == "str":
                parts.append("STR")
            else:
                parts.append(value)
        rendered_lines.append(" ".join(parts))
    return "\n".join(rendered_lines), total_tokens


def _normalize_literal_text(raw_literal: str) -> str:
    if len(raw_literal) < 2:
        return ""
    quote = raw_literal[0]
    inner = raw_literal[1:-1]
    if quote == '"':
        inner = _ESCAPE_RE.sub(" ", inner)
    inner = _PLACEHOLDER_RE.sub(" ", inner)
    return " ".join(_WORD_RE.findall(inner.lower()))


_C_STYLE_COMMENT_SUFFIXES = frozenset(
    {
        ".c",
        ".h",
        ".cc",
        ".cpp",
        ".hpp",
        ".java",
        ".rs",
        ".proto",
        ".css",
        ".scss",
        ".jsonc",
        ".swift",
        ".kt",
    }
)
_JS_COMMENT_SUFFIXES = frozenset({".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx"})
_JS_REGEX_PREV_WORDS = frozenset(
    {
        "return",
        "case",
        "throw",
        "in",
        "of",
        "typeof",
        "void",
        "delete",
        "new",
        "await",
        "yield",
        "else",
        "do",
    }
)
_JS_REGEX_PREV_CHARS = frozenset("=([{:;,!&|?+-*%~^<>")
_HASH_COMMENT_SUFFIXES = frozenset(
    {
        ".sh",
        ".bash",
        ".zsh",
        ".yaml",
        ".yml",
        ".toml",
        ".rb",
        ".pl",
        ".r",
        ".ini",
        ".cfg",
        ".conf",
    }
)


def _strip_c_comments(source: str) -> list[tuple[int, str]]:
    """Strip ``//`` and ``/* ... */`` comments outside C-style single/double quotes."""
    out: list[str] = []
    i = 0
    n = len(source)
    in_dq = False
    in_sq = False
    in_line = False
    in_block = False
    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""
        if in_line:
            if ch == "\n":
                in_line = False
                out.append("\n")
            i += 1
            continue
        if in_block:
            if ch == "*" and nxt == "/":
                in_block = False
                out.append(" ")
                i += 2
            else:
                if ch == "\n":
                    out.append("\n")
                i += 1
            continue
        if in_dq:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(nxt)
                i += 2
                continue
            if ch == '"':
                in_dq = False
            i += 1
            continue
        if in_sq:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(nxt)
                i += 2
                continue
            if ch == "'":
                in_sq = False
            i += 1
            continue
        if ch == "/" and nxt == "/":
            in_line = True
            i += 2
            continue
        if ch == "/" and nxt == "*":
            in_block = True
            i += 2
            continue
        if ch == '"':
            in_dq = True
            out.append(ch)
            i += 1
            continue
        if ch == "'":
            in_sq = True
            out.append(ch)
            i += 1
            continue
        out.append(ch)
        i += 1
    return list(enumerate("".join(out).splitlines(), start=1))


def _strip_js_comments(source: str) -> list[tuple[int, str]]:
    """Strip JS/TS ``//`` and ``/* ... */`` comments respecting strings, templates,
    ``${...}`` interpolations, and regex literals."""
    out: list[str] = []
    i = 0
    n = len(source)
    # Stack of active template-literal expression brace depths; when a template
    # opens `${`, push 0, increment on `{`, decrement on `}`; popping on `}` at 0
    # resumes template-text scanning.
    expr_braces: list[int] = []
    in_template = False
    in_dq = False
    in_sq = False
    in_regex = False
    regex_in_class = False
    in_line = False
    in_block = False
    # Tracks whether a `/` at the current code position starts a regex literal.
    expect_regex = True
    prev_word = ""
    in_word = False
    after_dot = False
    word_is_prop = False

    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""
        if in_line:
            if ch == "\n":
                in_line = False
                out.append("\n")
            i += 1
            continue
        if in_block:
            if ch == "*" and nxt == "/":
                in_block = False
                out.append(" ")
                i += 2
            else:
                if ch == "\n":
                    out.append("\n")
                i += 1
            continue
        if in_dq:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(nxt)
                i += 2
                continue
            if ch == '"':
                in_dq = False
                expect_regex = False
                prev_word = ""
                in_word = False
                after_dot = False
                word_is_prop = False
            i += 1
            continue
        if in_sq:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(nxt)
                i += 2
                continue
            if ch == "'":
                in_sq = False
                expect_regex = False
                prev_word = ""
                in_word = False
                after_dot = False
                word_is_prop = False
            i += 1
            continue
        if in_regex:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(nxt)
                i += 2
                continue
            if ch == "[":
                regex_in_class = True
            elif ch == "]":
                regex_in_class = False
            elif ch == "/" and not regex_in_class:
                in_regex = False
                expect_regex = False
                prev_word = ""
                in_word = False
                after_dot = False
                word_is_prop = False
            elif ch == "\n":
                # Unterminated regex on line: recover cleanly.
                in_regex = False
                regex_in_class = False
                expect_regex = True
                prev_word = ""
                in_word = False
                after_dot = False
                word_is_prop = False
            i += 1
            continue
        if in_template:
            if ch == "\\" and i + 1 < n:
                out.append(ch)
                out.append(nxt)
                i += 2
                continue
            if ch == "$" and nxt == "{":
                out.append("${")
                in_template = False
                expr_braces.append(0)
                expect_regex = True
                prev_word = ""
                in_word = False
                after_dot = False
                word_is_prop = False
                i += 2
                continue
            out.append(ch)
            if ch == "`":
                in_template = False
                expect_regex = False
                prev_word = ""
                in_word = False
                after_dot = False
                word_is_prop = False
            i += 1
            continue

        # Code context (top-level or inside a template `${...}` expression).
        if ch == "/" and nxt == "/":
            in_line = True
            i += 2
            continue
        if ch == "/" and nxt == "*":
            in_block = True
            i += 2
            continue
        if ch == "/" and (
            expect_regex or (not word_is_prop and prev_word in _JS_REGEX_PREV_WORDS)
        ):
            in_regex = True
            regex_in_class = False
            out.append(ch)
            i += 1
            continue
        if ch == '"':
            in_dq = True
            out.append(ch)
            i += 1
            continue
        if ch == "'":
            in_sq = True
            out.append(ch)
            i += 1
            continue
        if ch == "`":
            in_template = True
            out.append(ch)
            i += 1
            continue
        if ch == "{":
            if expr_braces:
                expr_braces[-1] += 1
            out.append(ch)
            expect_regex = True
            prev_word = ""
            in_word = False
            after_dot = False
            word_is_prop = False
            i += 1
            continue
        if ch == "}":
            out.append(ch)
            if expr_braces:
                if expr_braces[-1] == 0:
                    expr_braces.pop()
                    in_template = True
                else:
                    expr_braces[-1] -= 1
                    expect_regex = True
                    prev_word = ""
                    in_word = False
                    after_dot = False
                    word_is_prop = False
            else:
                expect_regex = True
                prev_word = ""
                in_word = False
                after_dot = False
                word_is_prop = False
            i += 1
            continue

        out.append(ch)
        if ch.isalnum() or ch in ("_", "$"):
            if in_word:
                prev_word += ch
            else:
                prev_word = ch
                in_word = True
                word_is_prop = after_dot
                after_dot = False
            expect_regex = False
        elif ch in (" ", "\t", "\r", "\n"):
            in_word = False
        else:
            prev_word = ""
            in_word = False
            word_is_prop = False
            after_dot = ch == "."
            expect_regex = ch in _JS_REGEX_PREV_CHARS
        i += 1
    return list(enumerate("".join(out).splitlines(), start=1))


def _strip_hash_comments(source: str) -> list[tuple[int, str]]:
    """Strip ``#`` comments outside single/double quotes while preserving lines."""
    out: list[str] = []
    i = 0
    n = len(source)
    in_dq = False
    in_sq = False
    in_comment = False
    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""
        if in_comment:
            if ch == "\n":
                in_comment = False
                out.append("\n")
            i += 1
            continue
        if in_dq:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(nxt)
                i += 2
                continue
            if ch == '"':
                in_dq = False
            i += 1
            continue
        if in_sq:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(nxt)
                i += 2
                continue
            if ch == "'":
                in_sq = False
            i += 1
            continue
        if ch == "#":
            in_comment = True
            i += 1
            continue
        if ch == '"':
            in_dq = True
            out.append(ch)
            i += 1
            continue
        if ch == "'":
            in_sq = True
            out.append(ch)
            i += 1
            continue
        out.append(ch)
        i += 1
    return list(enumerate("".join(out).splitlines(), start=1))


def _strip_python_comments(source: str) -> list[tuple[int, str]]:
    """Strip Python ``#`` comments via stdlib ``tokenize`` preserving line numbers."""
    lines = source.splitlines()
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
    except (tokenize.TokenError, IndentationError):
        return _strip_hash_comments(source)
    comment_starts: dict[int, int] = {}
    for tok in tokens:
        if tok.type == tokenize.COMMENT:
            line_no, col = tok.start
            if line_no not in comment_starts or col < comment_starts[line_no]:
                comment_starts[line_no] = col
    return [
        (idx, line[: comment_starts[idx]] if idx in comment_starts else line)
        for idx, line in enumerate(lines, start=1)
    ]


def _strip_sql_comments(source: str) -> list[tuple[int, str]]:
    """Strip SQL ``--`` and ``/* ... */`` comments outside quotes."""
    out: list[str] = []
    i = 0
    n = len(source)
    in_sq = False
    in_dq = False
    in_line = False
    in_block = False
    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""
        if in_line:
            if ch == "\n":
                in_line = False
                out.append("\n")
            i += 1
            continue
        if in_block:
            if ch == "*" and nxt == "/":
                in_block = False
                out.append(" ")
                i += 2
            else:
                if ch == "\n":
                    out.append("\n")
                i += 1
            continue
        if in_sq:
            out.append(ch)
            if ch == "'" and nxt == "'":
                out.append(nxt)
                i += 2
                continue
            if ch == "'":
                in_sq = False
            i += 1
            continue
        if in_dq:
            out.append(ch)
            if ch == '"' and nxt == '"':
                out.append(nxt)
                i += 2
                continue
            if ch == '"':
                in_dq = False
            i += 1
            continue
        if ch == "-" and nxt == "-":
            in_line = True
            i += 2
            continue
        if ch == "/" and nxt == "*":
            in_block = True
            i += 2
            continue
        if ch == "'":
            in_sq = True
            out.append(ch)
            i += 1
            continue
        if ch == '"':
            in_dq = True
            out.append(ch)
            i += 1
            continue
        out.append(ch)
        i += 1
    return list(enumerate("".join(out).splitlines(), start=1))


def _strip_file_comments(path: str, source: str) -> list[tuple[int, str]]:
    """Strip comments for supported source/config formats while preserving lines."""
    p = PurePosixPath(path)
    suffix = p.suffix.lower()
    if suffix == ".go":
        return _strip_go_comments(source)
    if suffix in _JS_COMMENT_SUFFIXES:
        return _strip_js_comments(source)
    if suffix in _C_STYLE_COMMENT_SUFFIXES:
        return _strip_c_comments(source)
    if suffix == ".py":
        return _strip_python_comments(source)
    if suffix in _HASH_COMMENT_SUFFIXES or p.name.lower() == "makefile":
        return _strip_hash_comments(source)
    if suffix == ".sql":
        return _strip_sql_comments(source)
    return list(enumerate(source.splitlines(), start=1))


def extract_file_items(path: str, content: bytes) -> list[GeneratorItem]:
    """Extract all generator copy-detection features from one file."""
    if should_skip_path(path) or not content or len(content) > _MAX_FILE_BYTES:
        return []
    if b"\x00" in content:
        return []
    try:
        source = content.decode("utf-8")
    except UnicodeDecodeError:
        return []

    is_go = PurePosixPath(path).suffix.lower() == ".go"
    raw_lines = _strip_file_comments(path, source)

    items: list[GeneratorItem] = []
    canonical_body_lines: list[str] = []
    nontrivial_lines: list[tuple[int, str]] = []
    go_code_lines: list[tuple[int, list[tuple[str, str]], str]] = []
    go_all_code_lines: list[list[tuple[str, str]]] = []
    in_import = False

    for line_no, text in raw_lines:
        norm = _normalize_line(text)
        if not norm:
            continue
        if is_go:
            is_header, in_import = _is_go_header_line(norm, in_import_block=in_import)
            if is_header:
                continue
        canonical_body_lines.append(norm)
        tokens: list[tuple[str, str]] = _tokenize_go_line(norm) if is_go else []
        if is_go and tokens:
            go_all_code_lines.append(tokens)
        if len(norm) >= _MIN_LINE_CHARS and norm not in _BOILERPLATE_LINES:
            nontrivial_lines.append((line_no, norm))
            items.append(
                GeneratorItem(
                    kind=KIND_LINE,
                    key=item_key(KIND_LINE, norm),
                    path=path,
                    line=line_no,
                    preview=norm[:_PREVIEW_CHARS],
                )
            )
            if is_go:
                if tokens:
                    go_code_lines.append((line_no, tokens, norm))
                for tok_kind, tok_val in tokens:
                    if tok_kind == "str" and tok_val[0] in ('"', "`"):
                        words = _normalize_literal_text(tok_val)
                        if (
                            len(words) >= _MIN_TEXT_CHARS
                            and len(words.split()) >= _MIN_TEXT_WORDS
                        ):
                            items.append(
                                GeneratorItem(
                                    kind=KIND_TEXT,
                                    key=item_key(KIND_TEXT, words),
                                    path=path,
                                    line=line_no,
                                    preview=words[:_PREVIEW_CHARS],
                                )
                            )

    if len(nontrivial_lines) >= _MIN_FILE_LINES:
        file_digest = hashlib.sha256(
            "\n".join(canonical_body_lines).encode()
        ).hexdigest()
        items.append(
            GeneratorItem(
                kind=KIND_FILE_HASH,
                key=item_key(KIND_FILE_HASH, file_digest),
                path=path,
                line=1,
                preview=f"{path} ({len(nontrivial_lines)} lines)",
            )
        )

    if is_go and len(go_code_lines) >= _SHAPE_WINDOW:
        for i in range(len(go_code_lines) - _SHAPE_WINDOW + 1):
            window = go_code_lines[i : i + _SHAPE_WINDOW]
            shape_str, tok_count = _alpha_rename([entry[1] for entry in window])
            if tok_count >= _MIN_SHAPE_WIN_TOKENS:
                preview = " ; ".join(entry[2] for entry in window)[:_PREVIEW_CHARS]
                items.append(
                    GeneratorItem(
                        kind=KIND_SHAPE_WIN,
                        key=item_key(KIND_SHAPE_WIN, shape_str),
                        path=path,
                        line=window[0][0],
                        preview=preview,
                    )
                )

    if is_go and len(go_code_lines) >= _MIN_FILE_SHAPE_LINES:
        file_shape_str, tok_count = _alpha_rename(go_all_code_lines)
        if tok_count >= _MIN_SHAPE_WIN_TOKENS * 2:
            shape_digest = hashlib.sha256(file_shape_str.encode()).hexdigest()
            items.append(
                GeneratorItem(
                    kind=KIND_FILE_SHAPE,
                    key=item_key(KIND_FILE_SHAPE, shape_digest),
                    path=path,
                    line=1,
                    preview=f"{path} (shape, {len(go_code_lines)} lines)",
                )
            )

    return items


def extract_generator_files(raw: bytes) -> dict[str, bytes] | None:
    """Safely unpack regular files from a gzipped tar generator archive."""
    if not raw or len(raw) > _MAX_ARCHIVE_BYTES:
        return None
    try:
        decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
        tar_bytes = decompressor.decompress(raw, _MAX_TAR_BYTES)
        if decompressor.unconsumed_tail or not decompressor.eof:
            return None
    except (zlib.error, gzip.BadGzipFile):
        return None
    files: dict[str, bytes] = {}
    total = 0
    entries = 0
    try:
        with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:") as tar:
            for member in tar:
                if member.type in (tarfile.XGLTYPE, tarfile.XHDTYPE):
                    continue
                if member.isdir():
                    continue
                entries += 1
                if entries > _MAX_SOURCE_FILES:
                    break
                if not member.isreg() or member.size < 0:
                    continue
                clean = member.name.removeprefix("./").removesuffix("/")
                if not clean or clean.startswith("/") or "\\" in clean or "\0" in clean:
                    continue
                norm = posixpath.normpath(clean)
                if norm.startswith("..") or "/../" in f"/{norm}/":
                    continue
                if total + member.size > _MAX_SOURCE_BYTES:
                    break
                handle = tar.extractfile(member)
                if handle is None:
                    continue
                data = handle.read(member.size)
                total += len(data)
                files[norm] = data
    except tarfile.TarError:
        return None
    return files


def extract_generator_items(raw: bytes) -> GeneratorArchiveItems | None:
    """Extract deduplicated feature items from a generator ``.tar.gz`` archive."""
    files = extract_generator_files(raw)
    if files is None:
        return None
    items: dict[int, GeneratorItem] = {}
    scanned = 0
    skipped = 0
    for path in sorted(files):
        if should_skip_path(path):
            skipped += 1
            continue
        file_items = extract_file_items(path, files[path])
        if not file_items and (
            len(files[path]) > _MAX_FILE_BYTES or b"\x00" in files[path]
        ):
            skipped += 1
            continue
        scanned += 1
        for item in file_items:
            if item.key not in items:
                items[item.key] = item
                if len(items) >= _MAX_ITEMS:
                    return GeneratorArchiveItems(
                        items=items, files_scanned=scanned, files_skipped=skipped
                    )
    return GeneratorArchiveItems(
        items=items, files_scanned=scanned, files_skipped=skipped
    )


def _before(a: IndexedGenerator, b: IndexedGenerator) -> bool:
    """Deterministic submission chronology with UUID tie-break."""
    return (a.submitted_at, a.submission_id.int) < (
        b.submitted_at,
        b.submission_id.int,
    )


def _with_keys(match: GeneratorPairMatch, shared: frozenset[int]) -> GeneratorPairMatch:
    by_kind: dict[str, int] = {}
    for key in shared:
        kind = key_kind(key)
        by_kind[kind] = by_kind.get(kind, 0) + 1
    return replace(
        match,
        score=pair_score(shared),
        shared_count=len(shared),
        shared_by_kind=dict(sorted(by_kind.items())),
        shared_keys=shared,
        items=(),
    )


def evaluate_generator(
    candidate: IndexedGenerator,
    others: Sequence[IndexedGenerator],
    *,
    threshold: float = DEFAULT_THRESHOLD,
    common_owner_floor: int = COMMON_OWNER_FLOOR,
    max_matches: int = MAX_MATCHES,
    compared_submission_count: int | None = None,
) -> GeneratorCopySignal:
    """Score ``candidate`` against every eligible earlier other-owner generator."""
    if candidate.public_default:
        return GeneratorCopySignal(
            version=SIGNAL_VERSION,
            candidate_submission_id=candidate.submission_id,
            threshold=threshold,
            flagged=False,
            top_score=0.0,
            candidate_item_count=0,
            compared_submission_count=0,
            excluded={
                "public_default": len(candidate.keys),
                "released_base": 0,
                "common": 0,
            },
            matches=(),
        )
    t = candidate.submitted_at
    public_default_keys: set[int] = set()
    released: set[int] = set()
    for other in others:
        if other.submission_id == candidate.submission_id:
            continue
        if other.public_default:
            public_default_keys.update(other.keys & candidate.keys)
            continue
        if other.released_at is not None and other.released_at < t:
            released.update(other.keys & candidate.keys)

    earlier = [
        o
        for o in others
        if o.submission_id != candidate.submission_id
        and not o.public_default
        and _before(o, candidate)
    ]
    owners_by_key: dict[int, set[str]] = {}
    for other in earlier:
        if other.owner != candidate.owner:
            for key in other.keys & candidate.keys:
                owners_by_key.setdefault(key, set()).add(other.owner)
    common = {
        k for k, owners in owners_by_key.items() if len(owners) >= common_owner_floor
    }

    base = candidate.keys - public_default_keys - released - common
    own_history = [o for o in earlier if o.owner == candidate.owner]
    matches: list[GeneratorPairMatch] = []
    compared = 0
    for source in earlier:
        if source.owner == candidate.owner or (
            source.released_at is not None and source.released_at < t
        ):
            continue
        compared += 1
        shared = base & source.keys
        for own in own_history:
            if shared and _before(own, source):
                shared = shared - own.keys
        if not shared:
            continue
        template = GeneratorPairMatch(
            matched_submission_id=source.submission_id,
            matched_hotkey=source.hotkey,
            matched_owner_key=source.owner_key,
            matched_name=source.name,
            matched_status=source.status,
            matched_submitted_at=source.submitted_at,
            matched_released_at=source.released_at,
            score=0.0,
            shared_count=0,
            shared_by_kind={},
            shared_keys=frozenset(),
        )
        matches.append(_with_keys(template, frozenset(shared)))

    kept = [m for m in matches if m.shared_keys]
    kept.sort(
        key=lambda m: (
            -m.score,
            m.matched_submitted_at,
            str(m.matched_submission_id),
        )
    )
    top = kept[0].score if kept else 0.0
    after_default = candidate.keys - public_default_keys
    return GeneratorCopySignal(
        version=SIGNAL_VERSION,
        candidate_submission_id=candidate.submission_id,
        threshold=threshold,
        flagged=top >= threshold,
        top_score=top,
        candidate_item_count=len(base),
        compared_submission_count=(
            compared if compared_submission_count is None else compared_submission_count
        ),
        excluded={
            "public_default": len(candidate.keys & public_default_keys),
            "released_base": len(after_default & released),
            "common": len((after_default - released) & common),
        },
        matches=tuple(kept[:max_matches]),
    )


def attach_generator_evidence(
    signal: GeneratorCopySignal,
    candidate_items: Mapping[int, GeneratorItem],
    matched_items: Mapping[UUID, Mapping[int, GeneratorItem]],
    *,
    max_items: int = MAX_EVIDENCE_ITEMS,
) -> GeneratorCopySignal:
    """Attach ``path:line`` pairs on both sides for each match, heaviest first."""
    enriched: list[GeneratorPairMatch] = []
    for match in signal.matches:
        source = matched_items.get(match.matched_submission_id, {})
        shared = [
            GeneratorSharedItem(
                kind=candidate_items[k].kind,
                preview=candidate_items[k].preview,
                candidate_path=candidate_items[k].path,
                candidate_line=candidate_items[k].line,
                matched_path=source[k].path,
                matched_line=source[k].line,
            )
            for k in match.shared_keys
            if k in candidate_items and k in source
        ]
        shared.sort(
            key=lambda s: (-KIND_WEIGHTS[s.kind], s.candidate_path, s.candidate_line)
        )
        enriched.append(replace(match, items=tuple(shared[:max_items])))
    return replace(signal, matches=tuple(enriched))


def canonical_generator_owners(
    submissions: Iterable[tuple[UUID, str, str]],
    links: Collection[tuple[str, str]] = (),
) -> dict[UUID, str]:
    """Union hotkeys, ``owner_key`` values, and attested hotkey links.

    ``submissions`` yields ``(submission_id, miner_hotkey, owner_key)``. Two
    submissions share one canonical owner if they share a hotkey, a non-empty
    ``owner_key`` (payment/chain coldkey), or an attested hotkey link.
    """
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    rows = list(submissions)
    for _, hotkey, owner_key in rows:
        find(f"hk:{hotkey}")
        if owner_key:
            union(f"hk:{hotkey}", f"ok:{owner_key}")
    for a, b in links:
        union(f"hk:{a}", f"hk:{b}")
    return {sid: find(f"hk:{hotkey}") for sid, hotkey, _ in rows}


def generator_hold_reason(
    evidence: Mapping[str, object], *, top_score: float, threshold: float
) -> str:
    """Miner-visible hold reason citing ONLY the candidate's own locations.

    Never cites the other owner's submission id, hotkey, or source path, and
    explicitly states that this is a hold for operator review, not a rejection.
    """
    locations: list[str] = []
    matches = evidence.get("matches")
    if isinstance(matches, list) and matches:
        first = matches[0]
        if isinstance(first, dict):
            for item in first.get("items") or ():
                if not isinstance(item, dict):
                    continue
                loc = item.get("candidate")
                if isinstance(loc, str) and loc and loc not in locations:
                    locations.append(loc)
                if len(locations) >= HOLD_REASON_MAX_LOCATIONS:
                    break
    cited = f" Locations in this archive: {', '.join(locations)}." if locations else ""
    return (
        "Held for operator copy review by the generator unreleased-copy signal "
        f"(score {top_score:.0f} weighted shared features, threshold {threshold:.0f}): "
        "this archive shares non-public source features with an earlier unreleased "
        f"generator from another owner.{cited} This is a hold, not a rejection; "
        "an operator reviews and rules on it."
    )
