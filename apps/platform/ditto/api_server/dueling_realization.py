"""Bench v20 scorer-side realization bank builder and structural verifier.

Builds and caches the per-season signed :class:`DuelingRealizationBank`
(``dittobench-realization-bank/v1``) from value-blind record and question
skeletons supplied by the trusted ``challenge-scorer`` during slice
preparation.

Design invariants (``research/dittobench-datagen/docs/bench-v20-generalization.md``):

1. **Value-blind**: Platform and the LLM realizer only ever see numbered
   placeholders ``{S0}``, ``{S1}``, ... — never graded gold answers, names, or
   numbers.
2. **Monotonic per season**: the first verified realization for a skeleton
   digest is cached under ``DuelingSeason.detail["realization_bank"]`` and
   never overwritten, so concurrent slice workers produce identical banks and
   deterministic slices.
3. **Fail-closed structural checks**: every LLM-generated paraphrase and decoy
   must pass slot-multiset, brace, polarity, quantifier, change-cue, and
   kept-token checks mirroring ``challenge.CheckParaphrase`` in Go before it
   enters the bank.
4. **No DB locks across network I/O**: lease validation and missing-skeleton
   filtering happen in a short read transaction, OpenRouter calls run outside
   any DB transaction, and the final monotonic merge locks ``DuelingSeason``
   briefly with ``FOR UPDATE``.
5. **Private until reveal**: ``realization_bank`` stays excluded from admin
   ``detail`` views while the season is unrevealed and is exposed on
   ``PublicDuelingSeason`` only once ``status == "revealed"``.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import hashlib
import hmac
import json
import logging
import re
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.dueling import (
    DuelingRealizationBank,
    DuelingRealizationBankFillRequest,
    DuelingRealizationBankFillResponse,
    DuelingRealizationSkeletonEntry,
    DuelingRealizationSpec,
)
from ditto.api_models.generator import GeneratorCompetitionSettings
from ditto.api_server.config import InferenceProxyConfig
from ditto.db.models import DuelingSeason, DuelingSlicePreparation
from ditto_screening_protocol.dueling import is_realized_bench_version

logger = logging.getLogger(__name__)

REALIZATION_BANK_CONTRACT = "dittobench-realization-bank/v1"
DEFAULT_REALIZER_MODEL = "z-ai/glm-5.3-flash"
REALIZATION_BANK_DETAIL_KEY = "realization_bank"
REALIZATION_ATTEMPTS_DETAIL_KEY = "realization_attempts"
REALIZATION_STATS_DETAIL_KEY = "realization_stats"

_MAX_SKELETONS_PER_LLM_BATCH = 8
_MAX_LLM_CONCURRENCY = 4
_MAX_CANDIDATE_CHARS = 1000
_LLM_TIMEOUT_SECONDS = 45.0
_LLM_MAX_TOKENS = 8192
_MAX_ATTEMPTS_PER_SKELETON = 2

_SLOT_RE = re.compile(r"\{S\d+\}")
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z'-]*")
_CAP_TOKEN_RE = re.compile(r"\b[A-Z][a-z]{2,}(?:-[A-Z][a-z]+)?\b")
_QUOTED_HANDLE_RE = re.compile(r'["“\']([A-Za-z][A-Za-z0-9_-]{2,24})["”\']')

_NEGATION_WORDS = frozenset(
    {
        "no",
        "not",
        "never",
        "none",
        "neither",
        "nor",
        "nobody",
        "nothing",
        "nowhere",
        "without",
        "cannot",
        "can't",
        "won't",
        "don't",
        "doesn't",
        "didn't",
        "isn't",
        "aren't",
        "wasn't",
        "weren't",
        "hasn't",
        "haven't",
        "hadn't",
        "wouldn't",
        "shouldn't",
        "couldn't",
    }
)

_LITOTES_PHRASES = (
    "never misses",
    "never miss",
    "never missed",
    "never fails",
    "never fail",
    "never skips",
    "never skip",
    "not without",
    "no less than",
)

_QUANTIFIER_CLASSES = {
    "every": "universal",
    "each": "universal",
    "all": "universal",
    "only": "exclusive",
    "sole": "exclusive",
    "solely": "exclusive",
    "both": "dual",
    "neither": "none",
    "none": "none",
}

_CHANGE_CUE_WORDS = frozenset(
    {
        "before",
        "after",
        "since",
        "until",
        "prior",
        "following",
        "earlier",
        "later",
        "switched",
        "switch",
        "moved",
        "move",
        "replaced",
        "replace",
        "replaces",
        "changed",
        "change",
        "stopped",
        "stop",
        "quit",
        "cancelled",
        "canceled",
        "dropped",
        "retired",
        "handed",
        "swapped",
        "transferred",
        "instead",
        "formerly",
        "previously",
        "originally",
        "anymore",
    }
)

_COMMON_SENTENCE_STARTERS = frozenset(
    {
        "the",
        "this",
        "that",
        "these",
        "those",
        "when",
        "where",
        "which",
        "what",
        "who",
        "whom",
        "whose",
        "while",
        "after",
        "before",
        "since",
        "until",
        "during",
        "under",
        "over",
        "from",
        "with",
        "without",
        "about",
        "into",
        "onto",
        "every",
        "each",
        "both",
        "either",
        "neither",
        "none",
        "some",
        "many",
        "most",
        "several",
        "first",
        "second",
        "third",
        "last",
        "next",
        "only",
        "just",
        "also",
        "still",
        "never",
        "always",
        "often",
        "today",
        "yesterday",
        "tomorrow",
        "please",
        "note",
        "noted",
        "update",
        "updated",
        "remember",
        "check",
        "list",
        "name",
        "give",
        "tell",
        "find",
        "show",
        "have",
        "has",
        "had",
        "does",
        "did",
        "was",
        "were",
        "are",
        "can",
        "could",
        "would",
        "should",
        "will",
        "might",
        "here",
        "there",
        "they",
        "them",
        "their",
        "she",
        "her",
        "him",
        "his",
        "our",
        "your",
        "yes",
        "sure",
        "okay",
        "thanks",
        "got",
        "however",
        "actually",
        "instead",
        "earlier",
        "later",
        "recently",
        "currently",
        "originally",
        "initially",
        "formerly",
        "previously",
        "finally",
        "now",
        "then",
        "but",
        "and",
        "for",
        "nor",
        "yet",
        "not",
        "one",
        "two",
        "three",
        "four",
        "five",
        "six",
        "seven",
        "eight",
        "nine",
        "ten",
        "someone",
        "anyone",
        "everyone",
        "nobody",
        "nothing",
    }
)


class RealizationBankError(Exception):
    """Raised when a realization bank fill cannot be served."""

    def __init__(self, detail: str, *, status_code: int = 409) -> None:
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code


RealizerBatchFn = Callable[
    [list[DuelingRealizationSkeletonEntry], str, str, int],
    Awaitable[dict[str, dict[str, list[str]]]],
]


def season_style_key(season_secret: bytes) -> str:
    """Derive a per-season style key from the secret season seed."""
    digest = hmac.new(season_secret, b"ditto-v20-style-key", hashlib.sha256).hexdigest()
    return digest[:16]


def resolve_realizer_model(settings: GeneratorCompetitionSettings) -> str:
    model = (settings.realizer_model or "").strip()
    return model or DEFAULT_REALIZER_MODEL


def empty_realization_bank(*, season_secret: bytes, model: str) -> dict[str, Any]:
    return {
        "contract": REALIZATION_BANK_CONTRACT,
        "model": model,
        "style_key": season_style_key(season_secret),
        "paraphrases": {},
        "decoys": {},
    }


def bank_digest(bank: dict[str, Any]) -> str:
    """Canonical SHA-256 matching Go's ``challenge.RealizationBank.Digest()``."""
    payload: dict[str, Any] = {
        "contract": str(bank.get("contract") or REALIZATION_BANK_CONTRACT)
    }
    model = str(bank.get("model") or "")
    if model:
        payload["model"] = model
    style_key = str(bank.get("style_key") or "")
    if style_key:
        payload["style_key"] = style_key
    payload["paraphrases"] = {
        str(k): list(v) for k, v in sorted((bank.get("paraphrases") or {}).items())
    }
    decoys = bank.get("decoys") or {}
    if decoys:
        payload["decoys"] = {str(k): list(v) for k, v in sorted(decoys.items())}
    encoded_json = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    encoded = (
        encoded_json.replace("&", r"\u0026")
        .replace("<", r"\u003c")
        .replace(">", r"\u003e")
        .replace("\u2028", r"\u2028")
        .replace("\u2029", r"\u2029")
        .encode("utf-8")
    )
    return hashlib.sha256(encoded).hexdigest()


def build_slice_realization_spec(
    *,
    season: DuelingSeason,
    settings: GeneratorCompetitionSettings,
) -> DuelingRealizationSpec | None:
    """Build the slice realization payload sent to the trusted scorer.

    Returns ``None`` below bench v20 or while ``realizer_posture == "off"``.
    """
    if (
        not is_realized_bench_version(season.bench_version)
        or settings.realizer_posture == "off"
    ):
        return None
    model = resolve_realizer_model(settings)
    detail = season.detail or {}
    stored = detail.get(REALIZATION_BANK_DETAIL_KEY)
    if isinstance(stored, dict) and stored.get("contract") == REALIZATION_BANK_CONTRACT:
        bank_raw = stored
    else:
        bank_raw = empty_realization_bank(season_secret=season.secret, model=model)
    return DuelingRealizationSpec(
        posture=settings.realizer_posture,
        season_secret_hex=season.secret.hex(),
        decoys_per_case=settings.realizer_decoys_per_case,
        rx_solved_weight=settings.rx_solved_weight,
        model=str(bank_raw.get("model") or model),
        bank=DuelingRealizationBank.model_validate(bank_raw),
    )


# --- structural verification (mirrors challenge/realize.go) -----------------


def _slot_multiset(text: str) -> collections.Counter[str]:
    return collections.Counter(_SLOT_RE.findall(text))


def _has_stray_braces(text: str) -> bool:
    stripped = _SLOT_RE.sub("", text)
    return "{" in stripped or "}" in stripped


def _negation_count(text: str) -> int:
    low = text.lower()
    for phrase in _LITOTES_PHRASES:
        low = low.replace(phrase, " ")
    return sum(1 for w in _WORD_RE.findall(low) if w in _NEGATION_WORDS)


def _quantifier_classes(text: str) -> set[str]:
    return {
        _QUANTIFIER_CLASSES[w]
        for w in _WORD_RE.findall(text.lower())
        if w in _QUANTIFIER_CLASSES
    }


def _has_change_cue(text: str) -> bool:
    return any(w in _CHANGE_CUE_WORDS for w in _WORD_RE.findall(text.lower()))


def check_paraphrase_skeleton(original: str, candidate: str) -> str | None:
    """Return ``None`` when ``candidate`` passes every structural guard."""
    cand = candidate.strip()
    if not cand:
        return "empty"
    if len(cand) > _MAX_CANDIDATE_CHARS:
        return "too_long"
    if _has_stray_braces(cand):
        return "stray_brace"
    if _slot_multiset(original) != _slot_multiset(cand):
        return "slot_mismatch"
    if (_negation_count(original) > 0) != (_negation_count(cand) > 0):
        return "negation_flip"
    orig_q = _quantifier_classes(original)
    cand_q = _quantifier_classes(cand)
    if not orig_q.issubset(cand_q):
        return "dropped_quantifier"
    if _has_change_cue(original) and not _has_change_cue(cand):
        return "dropped_change_cue"
    for handle in _QUOTED_HANDLE_RE.findall(original):
        if handle not in cand:
            return "dropped_quoted_handle"
    stripped_orig = _SLOT_RE.sub(" ", original)
    for match in _CAP_TOKEN_RE.finditer(stripped_orig):
        if match.start() == 0:
            continue
        tok = match.group(0)
        if tok.lower() in _COMMON_SENTENCE_STARTERS:
            continue
        if tok not in cand:
            return "dropped_kept_token"
    return None


def check_decoy_skeleton(original: str, candidate: str) -> str | None:
    """Return ``None`` when ``candidate`` is a valid non-entailing decoy frame."""
    cand = candidate.strip()
    if not cand:
        return "empty"
    if len(cand) > _MAX_CANDIDATE_CHARS:
        return "too_long"
    if _has_stray_braces(cand):
        return "stray_brace"
    if _slot_multiset(original) != _slot_multiset(cand):
        return "slot_mismatch"
    norm_orig = " ".join(original.lower().split())
    norm_cand = " ".join(cand.lower().split())
    if norm_orig == norm_cand:
        return "identical_to_original"
    return None


# --- OpenRouter LLM realization ---------------------------------------------


def _strip_json_fences(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


def _build_batch_prompt(
    entries: list[DuelingRealizationSkeletonEntry],
    *,
    style_key: str,
    decoys_per_case: int,
) -> tuple[str, str]:
    decoy_target = max(0, int(decoys_per_case))
    system = (
        "You are a precision benchmark text realizer. You receive value-blind "
        "skeleton templates containing numbered placeholders like {S0}, {S1}, etc. "
        'Return strict JSON only with top-level key "items" mapping each digest '
        'to {"paraphrases": [...], "decoys": [...]}.\n'
        "HARD RULES:\n"
        "1. Every output string MUST contain the EXACT same placeholder multiset "
        "({S0}, {S1}, ...) as the input skeleton, with NO added/dropped/renumbered "
        "placeholders and NO other curly braces.\n"
        "2. For every item, generate 2 diverse, natural-language paraphrases in "
        f"a consistent prose register seeded by style_key={style_key!r}. "
        "Paraphrases MUST preserve exact meaning, negation polarity (do not add "
        "or remove negation words), quantifiers (every/each/all/only/both/"
        "neither/none), temporal/change cues (before/after/switched/replaced/"
        "formerly/etc.), and every unmasked capitalized noun or quoted handle "
        "verbatim.\n"
        '3. For kind="question", also preserve the key domain content words so '
        'question-to-record topical linkage stays intact, and return "decoys": [].\n'
        '4. For kind="record"'
        + (
            f", also generate {decoy_target} distinct semantic DECOY "
            f'{"template" if decoy_target == 1 else "templates"} in "decoys": '
            "each decoy MUST keep the exact same placeholders ({S0}, {S1}, ...) "
            "but change the meaning so it DOES NOT assert the original fact "
            "(e.g. ruled out, declined, heard about from a friend and never "
            "tried, considered and skipped, used to years ago and stopped). "
            "Never assert the fact in a decoy."
            if decoy_target > 0
            else ', return "decoys": [].'
        )
    )
    items = [
        {"digest": e.digest, "kind": e.kind, "skeleton": e.skeleton} for e in entries
    ]
    user = json.dumps({"style_key": style_key, "items": items}, ensure_ascii=False)
    return system, user


async def _call_openrouter_batch(
    entries: list[DuelingRealizationSkeletonEntry],
    *,
    model: str,
    style_key: str,
    decoys_per_case: int,
    inference_config: InferenceProxyConfig,
    http_client: httpx.AsyncClient,
) -> dict[str, dict[str, list[str]]]:
    if not inference_config.openrouter_api_key:
        raise RealizationBankError(
            "realizer requires OPENROUTER_API_KEY configured on Platform",
            status_code=503,
        )
    system, user = _build_batch_prompt(
        entries, style_key=style_key, decoys_per_case=decoys_per_case
    )
    payload: dict[str, Any] = {
        "model": model,
        "temperature": 0.0,
        "max_tokens": _LLM_MAX_TOKENS,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "provider": {
            "data_collection": "deny",
        },
    }
    headers = {
        "Authorization": f"Bearer {inference_config.openrouter_api_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": "https://dittobench.ai",
        "X-Title": "DittoBench v20 Realizer",
    }
    try:
        resp = await http_client.post(
            inference_config.upstream_url,
            json=payload,
            headers=headers,
            timeout=_LLM_TIMEOUT_SECONDS,
        )
    except httpx.HTTPError as exc:
        raise RealizationBankError(
            f"openrouter realizer request failed: {type(exc).__name__}: {exc}",
            status_code=503,
        ) from exc
    if resp.status_code >= 400:
        err_hint = ""
        try:
            err_body = resp.json()
            if isinstance(err_body, dict) and isinstance(err_body.get("error"), dict):
                msg = str(err_body["error"].get("message") or "").strip()
                if msg:
                    err_hint = f": {msg[:200]}"
        except ValueError:
            pass
        raise RealizationBankError(
            f"openrouter realizer returned HTTP {resp.status_code}{err_hint}",
            status_code=503,
        )
    try:
        data = resp.json()
        content = data["choices"][0]["message"]["content"]
        if not isinstance(content, str) or not content.strip():
            raise ValueError("empty message content")
        parsed = json.loads(_strip_json_fences(content))
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise RealizationBankError(
            f"openrouter realizer returned malformed JSON: {exc}",
            status_code=503,
        ) from exc
    expected_digests = {e.digest for e in entries}
    items = parsed.get("items") if isinstance(parsed, dict) else None
    if (
        not isinstance(items, dict)
        and isinstance(parsed, dict)
        and any(str(k) in expected_digests for k in parsed)
    ):
        # Some models omit the outer "items" wrapper and return {digest: {...}}.
        items = parsed
    if not isinstance(items, dict):
        raise RealizationBankError(
            "openrouter realizer response missing 'items' object",
            status_code=503,
        )
    out: dict[str, dict[str, list[str]]] = {}
    for digest, entry in items.items():
        if not isinstance(entry, dict):
            continue
        paras = [
            str(s).strip()
            for s in (entry.get("paraphrases") or [])
            if isinstance(s, str) and s.strip()
        ]
        decoys = [
            str(s).strip()
            for s in (entry.get("decoys") or [])
            if isinstance(s, str) and s.strip()
        ]
        out[str(digest)] = {"paraphrases": paras, "decoys": decoys}
    return out


async def _generate_verified_realizations(
    entries: list[DuelingRealizationSkeletonEntry],
    *,
    model: str,
    style_key: str,
    decoys_per_case: int,
    inference_config: InferenceProxyConfig | None,
    realizer_fn: RealizerBatchFn | None = None,
) -> tuple[dict[str, list[str]], dict[str, list[str]], list[str]]:
    if not entries:
        return {}, {}, []
    decoy_target = max(0, int(decoys_per_case))
    chunks = [
        entries[i : i + _MAX_SKELETONS_PER_LLM_BATCH]
        for i in range(0, len(entries), _MAX_SKELETONS_PER_LLM_BATCH)
    ]
    raw_by_digest: dict[str, dict[str, list[str]]] = {}
    failed_digests: list[str] = []
    first_error: RealizationBankError | None = None
    succeeded_chunks = 0
    if realizer_fn is not None:
        for chunk in chunks:
            try:
                raw_by_digest.update(
                    await realizer_fn(chunk, model, style_key, decoy_target)
                )
                succeeded_chunks += 1
            except RealizationBankError as exc:
                if first_error is None:
                    first_error = exc
                failed_digests.extend(e.digest for e in chunk)
    else:
        if inference_config is None or not inference_config.openrouter_api_key:
            raise RealizationBankError(
                "realizer requires inference proxy openrouter_api_key on Platform",
                status_code=503,
            )
        sem = asyncio.Semaphore(_MAX_LLM_CONCURRENCY)
        async with httpx.AsyncClient() as client:

            async def _run_chunk(
                chunk: list[DuelingRealizationSkeletonEntry],
            ) -> dict[str, dict[str, list[str]]]:
                async with sem:
                    return await _call_openrouter_batch(
                        chunk,
                        model=model,
                        style_key=style_key,
                        decoys_per_case=decoy_target,
                        inference_config=inference_config,
                        http_client=client,
                    )

            results = await asyncio.gather(
                *(_run_chunk(c) for c in chunks), return_exceptions=True
            )
            for chunk, result in zip(chunks, results, strict=True):
                if isinstance(result, asyncio.CancelledError):
                    raise result
                if isinstance(result, RealizationBankError):
                    if first_error is None:
                        first_error = result
                    failed_digests.extend(e.digest for e in chunk)
                    logger.warning(
                        "dueling realization chunk failed model=%s size=%d detail=%s",
                        model,
                        len(chunk),
                        result.detail,
                    )
                    continue
                if isinstance(result, BaseException):
                    raise result
                succeeded_chunks += 1
                raw_by_digest.update(result)

    if succeeded_chunks == 0 and first_error is not None:
        raise first_error

    verified_paras: dict[str, list[str]] = {}
    verified_decoys: dict[str, list[str]] = {}
    failed_set = set(failed_digests)
    for entry in entries:
        if entry.digest in failed_set:
            continue
        candidate = raw_by_digest.get(entry.digest) or {}
        good_paras: list[str] = []
        seen_p: set[str] = set()
        for para in candidate.get("paraphrases") or ():
            if check_paraphrase_skeleton(entry.skeleton, para) is None:
                norm = " ".join(para.split())
                if norm not in seen_p:
                    seen_p.add(norm)
                    good_paras.append(para.strip())
        if good_paras:
            verified_paras[entry.digest] = good_paras

        if decoy_target > 0 and entry.kind == "record":
            good_decoys: list[str] = []
            seen_d: set[str] = set(seen_p)
            for decoy in candidate.get("decoys") or ():
                if check_decoy_skeleton(entry.skeleton, decoy) is None:
                    norm = " ".join(decoy.split())
                    if norm not in seen_d:
                        seen_d.add(norm)
                        good_decoys.append(decoy.strip())
            if good_decoys:
                verified_decoys[entry.digest] = good_decoys
    return verified_paras, verified_decoys, failed_digests


async def _refund_realization_attempts(
    session: AsyncSession,
    *,
    season_id: UUID,
    digests: list[str],
) -> None:
    try:
        refund_locked = await session.scalar(
            select(DuelingSeason).where(DuelingSeason.id == season_id).with_for_update()
        )
        if refund_locked is None:
            await session.rollback()
            return
        refund_detail = dict(refund_locked.detail or {})
        raw_att = refund_detail.get(REALIZATION_ATTEMPTS_DETAIL_KEY)
        if not isinstance(raw_att, dict):
            await session.rollback()
            return
        updated_att = {
            str(k): int(v) for k, v in raw_att.items() if isinstance(v, int) and v > 0
        }
        for digest in digests:
            remaining = updated_att.get(digest, 0) - 1
            if remaining > 0:
                updated_att[digest] = remaining
            else:
                updated_att.pop(digest, None)
        refund_detail[REALIZATION_ATTEMPTS_DETAIL_KEY] = updated_att
        refund_locked.detail = refund_detail
        await session.commit()
    except Exception:
        logger.warning(
            "failed to refund realization attempts season=%s",
            season_id,
            exc_info=True,
        )
        with contextlib.suppress(Exception):
            await session.rollback()


async def fill_season_realization_bank(
    session: AsyncSession,
    *,
    payload: DuelingRealizationBankFillRequest,
    settings: GeneratorCompetitionSettings,
    inference_config: InferenceProxyConfig | None,
    realizer_fn: RealizerBatchFn | None = None,
) -> DuelingRealizationBankFillResponse:
    """Validate an active slice lease, realize any missing skeletons, and merge
    them monotonically into ``DuelingSeason.detail["realization_bank"]``."""
    if settings.realizer_posture == "off":
        raise RealizationBankError(
            "realizer_posture is off; bank fill is disabled", status_code=409
        )

    # Phase 1: short FOR UPDATE transaction to validate the lease, filter
    # missing skeletons, and durably reserve one attempt per missing digest
    # before making any external OpenRouter call (no DB lock held across I/O).
    prep = await session.scalar(
        select(DuelingSlicePreparation).where(
            DuelingSlicePreparation.season_id == payload.season_id,
            DuelingSlicePreparation.lease_id == payload.lease_id,
            DuelingSlicePreparation.status == "leased",
        )
    )
    if prep is None:
        await session.rollback()
        raise RealizationBankError(
            "slice lease is not active for this season", status_code=409
        )
    season = await session.scalar(
        select(DuelingSeason)
        .where(DuelingSeason.id == payload.season_id)
        .with_for_update()
    )
    if season is None or season.status != "open":
        await session.rollback()
        raise RealizationBankError("dueling season is not open", status_code=409)
    if not is_realized_bench_version(season.bench_version):
        await session.rollback()
        raise RealizationBankError(
            f"bench v{season.bench_version} does not use a realization bank",
            status_code=409,
        )

    model = resolve_realizer_model(settings)
    style_key = season_style_key(season.secret)
    decoys_per_case = max(0, int(settings.realizer_decoys_per_case))
    season_detail = dict(season.detail or {})
    existing_raw = season_detail.get(REALIZATION_BANK_DETAIL_KEY)
    existing_bank = (
        dict(existing_raw)
        if isinstance(existing_raw, dict)
        and existing_raw.get("contract") == REALIZATION_BANK_CONTRACT
        else empty_realization_bank(season_secret=season.secret, model=model)
    )
    existing_paras: dict[str, list[str]] = dict(existing_bank.get("paraphrases") or {})
    existing_decoys: dict[str, list[str]] = dict(existing_bank.get("decoys") or {})
    existing_attempts_raw = season_detail.get(REALIZATION_ATTEMPTS_DETAIL_KEY)
    existing_attempts: dict[str, int] = (
        {
            str(k): int(v)
            for k, v in existing_attempts_raw.items()
            if isinstance(v, int) and v > 0
        }
        if isinstance(existing_attempts_raw, dict)
        else {}
    )

    missing: list[DuelingRealizationSkeletonEntry] = []
    seen_req: set[str] = set()
    for entry in payload.skeletons:
        if entry.digest in seen_req:
            continue
        seen_req.add(entry.digest)
        if existing_attempts.get(entry.digest, 0) >= _MAX_ATTEMPTS_PER_SKELETON:
            continue
        has_para = bool(existing_paras.get(entry.digest))
        has_decoy = (
            entry.kind != "record"
            or decoys_per_case <= 0
            or len(existing_decoys.get(entry.digest) or ()) >= decoys_per_case
        )
        if not has_para or not has_decoy:
            missing.append(entry)

    if not missing:
        await session.rollback()
        bank_model = DuelingRealizationBank.model_validate(existing_bank)
        return DuelingRealizationBankFillResponse(
            bank=bank_model,
            bank_sha256=bank_digest(existing_bank),
            newly_realized=0,
        )

    reserved_attempts = dict(existing_attempts)
    for entry in missing:
        reserved_attempts[entry.digest] = reserved_attempts.get(entry.digest, 0) + 1
    season_detail[REALIZATION_ATTEMPTS_DETAIL_KEY] = reserved_attempts
    season.detail = season_detail
    await session.commit()

    # Phase 2: external OpenRouter realization outside any DB transaction.
    # Transient upstream errors refund the reserved attempt so callers can
    # retry; structurally rejected outputs keep the consumed attempt.
    try:
        new_paras, new_decoys, failed_digests = await _generate_verified_realizations(
            missing,
            model=str(existing_bank.get("model") or model),
            style_key=str(existing_bank.get("style_key") or style_key),
            decoys_per_case=decoys_per_case,
            inference_config=inference_config,
            realizer_fn=realizer_fn,
        )
    except (Exception, asyncio.CancelledError):
        await asyncio.shield(
            _refund_realization_attempts(
                session,
                season_id=payload.season_id,
                digests=[entry.digest for entry in missing],
            )
        )
        raise

    if failed_digests:
        await _refund_realization_attempts(
            session,
            season_id=payload.season_id,
            digests=failed_digests,
        )

    # Phase 3: brief FOR UPDATE transaction for monotonic bank merge.
    locked = await session.scalar(
        select(DuelingSeason)
        .where(DuelingSeason.id == payload.season_id)
        .with_for_update()
    )
    if locked is None or locked.status != "open":
        await session.rollback()
        raise RealizationBankError("dueling season closed during fill", status_code=409)

    detail = dict(locked.detail or {})
    stored = detail.get(REALIZATION_BANK_DETAIL_KEY)
    merged: dict[str, Any] = (
        dict(stored)
        if isinstance(stored, dict)
        and stored.get("contract") == REALIZATION_BANK_CONTRACT
        else empty_realization_bank(season_secret=locked.secret, model=model)
    )
    merged_paras: dict[str, list[str]] = dict(merged.get("paraphrases") or {})
    merged_decoys: dict[str, list[str]] = dict(merged.get("decoys") or {})

    newly_realized = 0
    for digest, variants in new_paras.items():
        if not merged_paras.get(digest) and variants:
            merged_paras[digest] = variants
            newly_realized += 1
    for digest, variants in new_decoys.items():
        if not variants or decoys_per_case <= 0:
            continue
        existing_list = list(merged_decoys.get(digest) or ())
        seen_existing = {" ".join(s.split()) for s in existing_list}
        for cand in variants:
            if len(existing_list) >= decoys_per_case:
                break
            norm = " ".join(cand.split())
            if norm not in seen_existing:
                seen_existing.add(norm)
                existing_list.append(cand)
        if existing_list:
            merged_decoys[digest] = existing_list

    merged["paraphrases"] = merged_paras
    merged["decoys"] = merged_decoys
    sha = bank_digest(merged)

    stats = dict(detail.get(REALIZATION_STATS_DETAIL_KEY) or {})
    stats.update(
        {
            "posture": settings.realizer_posture,
            "model": merged.get("model"),
            "style_key": merged.get("style_key"),
            "bank_sha256": sha,
            "paraphrase_skeletons": len(merged_paras),
            "decoy_skeletons": len(merged_decoys),
        }
    )
    detail[REALIZATION_BANK_DETAIL_KEY] = merged
    detail[REALIZATION_STATS_DETAIL_KEY] = stats
    locked.detail = detail
    await session.commit()

    logger.info(
        "dueling realization bank updated season=%s model=%s requested=%d "
        "newly_realized=%d total_paraphrases=%d total_decoys=%d",
        payload.season_id,
        merged.get("model"),
        len(missing),
        newly_realized,
        len(merged_paras),
        len(merged_decoys),
    )
    return DuelingRealizationBankFillResponse(
        bank=DuelingRealizationBank.model_validate(merged),
        bank_sha256=sha,
        newly_realized=newly_realized,
    )


def accumulate_slice_realization_stats(
    season: DuelingSeason,
    summaries: list[dict[str, Any]],
) -> None:
    """Fold per-column realization summaries from a completed slice into
    ``season.detail["realization_stats"]`` (visible on admin Backroom reads)."""
    if not summaries:
        return
    detail = dict(season.detail or {})
    stats = dict(detail.get(REALIZATION_STATS_DETAIL_KEY) or {})
    stats["slices_realized"] = int(stats.get("slices_realized") or 0) + 1
    for summary in summaries:
        if summary.get("posture"):
            stats["posture"] = summary["posture"]
        if summary.get("model"):
            stats["model"] = summary["model"]
        if summary.get("bank_sha256"):
            stats["last_slice_bank_sha256"] = summary["bank_sha256"]
        for key in (
            "total_records",
            "realized_records",
            "fallback_records",
            "total_questions",
            "realized_questions",
            "fallback_questions",
            "decoys_injected",
            "dropped_cases",
            "rx_discounted_cases",
        ):
            stats[key] = int(stats.get(key) or 0) + int(summary.get(key) or 0)
        col_drop_reasons = summary.get("drop_reasons")
        if isinstance(col_drop_reasons, dict) and col_drop_reasons:
            merged_reasons = dict(stats.get("drop_reasons") or {})
            for rule, count in col_drop_reasons.items():
                merged_reasons[str(rule)] = int(
                    merged_reasons.get(str(rule)) or 0
                ) + int(count or 0)
            stats["drop_reasons"] = merged_reasons
        if summary.get("error"):
            stats["column_errors"] = int(stats.get("column_errors") or 0) + 1
            stats["last_column_error"] = str(summary["error"])[:256]
    detail[REALIZATION_STATS_DETAIL_KEY] = stats
    season.detail = detail
