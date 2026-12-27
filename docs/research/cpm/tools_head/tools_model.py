"""Shared encoder for the tools head: a LoRA'd Qwen3.5 decoder whose last
real token's hidden state, L2-normalised, is the text's vector.

Each tool is encoded alone (no other tool in its context), so a tool's vector
is the same whichever apps a user has connected, and it can be cached by a
hash of its definition. A request is encoded once and scored against the
user's tools by a dot product.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

QUERY_PREFIX = "Find the tool that serves this request.\nRequest: "
TOOL_PREFIX = "Tool: "
MAX_QUERY_TOKENS = 256
MAX_TOOL_TOKENS = 160


def query_text(q: str) -> str:
    return QUERY_PREFIX + q


def tool_text(signature: str) -> str:
    return TOOL_PREFIX + signature


def embed(
    decoder: Any,
    tok: Any,
    texts: Sequence[str],
    max_tokens: int,
    device: str,
    bf16: bool,
):
    """Vectors [len(texts), hidden] for a right-padded batch (causal, so the
    padding after a text's last token cannot change that token's state)."""
    import torch

    rows = [tok.encode(t, add_special_tokens=False)[:max_tokens] for t in texts]
    width = max(len(r) for r in rows)
    pad = tok.pad_token_id if tok.pad_token_id is not None else 0
    ids = torch.full((len(rows), width), pad, dtype=torch.long, device=device)
    mask = torch.zeros((len(rows), width), dtype=torch.long, device=device)
    for i, r in enumerate(rows):
        ids[i, : len(r)] = torch.tensor(r, device=device)
        mask[i, : len(r)] = 1
    last = torch.tensor([len(r) - 1 for r in rows], device=device)
    with torch.autocast(
        "cuda", dtype=torch.bfloat16, enabled=bf16 and device == "cuda"
    ):
        hidden = decoder(input_ids=ids, attention_mask=mask).last_hidden_state
    vec = hidden[torch.arange(len(rows), device=device), last].float()
    return torch.nn.functional.normalize(vec, dim=-1)
