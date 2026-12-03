"""CPU parity of the doc pointer server (files/docpointer_server.py) with the
research encoder it serves (doc-pointer code/encoders.py, QwenEmb).

Opt-in: it needs torch, transformers and both checkpoints, so it runs only
when DOCPOINTER_PARITY names a directory holding
- base/: Qwen/Qwen3-Embedding-0.6B at the revision main.tf pins,
- query/: Hippius ditto/qwen3-emb-docpointer:q1-merged,
- reference.npz: texts and vectors from encoders.QwenEmb._enc on the CPU in
  float32 (the research side's serve/make_parity_ref.py), with every input
  over its truncation limit (256 for queries, 512 for slices) included.

The server runs as shipped (bfloat16, the batching and the HTTP request path)
on the CPU, and every vector must reach cosine >= 0.999 with the reference.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2] / "infra/terraform/stacks/aws-fast-executor"
PARITY = os.environ.get("DOCPOINTER_PARITY")
MIN_COSINE = 0.999

pytestmark = pytest.mark.skipif(
    not PARITY, reason="set DOCPOINTER_PARITY to run the CPU parity check"
)


def _load():
    spec = importlib.util.spec_from_file_location(
        "fast_executor_docpointer_server_parity",
        ROOT / "files" / "docpointer_server.py",
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


BASE = "ditto/qwen3-emb-0.6b"
QUERY = "ditto/qwen3-emb-docpointer-q1"


@pytest.fixture(scope="module")
def served():
    pytest.importorskip("torch")
    pytest.importorskip("transformers")
    ds = _load()
    root = Path(PARITY or "")
    models = {BASE: root / "base", QUERY: root / "query"}
    engine = ds.Engine(models, "cpu", "bfloat16", 0.0)
    service = ds.Service(engine, models, "k" * 40, queue_timeout=600)

    def embed(model: str, texts: list[str], truncate: int) -> np.ndarray:
        body = {"model": model, "input": texts, "truncate_prompt_tokens": truncate}
        out = service.embed(json.dumps(body).encode())
        assert out["model"] == model
        assert [d["index"] for d in out["data"]] == list(range(len(texts)))
        return np.array([d["embedding"] for d in out["data"]], dtype=np.float64)

    return engine, embed


@pytest.fixture(scope="module")
def reference():
    with np.load(Path(PARITY or "") / "reference.npz") as data:
        return {k: data[k] for k in data.files}


def _cosines(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    a = a / np.linalg.norm(a, axis=1, keepdims=True)
    b = b / np.linalg.norm(b, axis=1, keepdims=True)
    return (a * b).sum(1)


def test_the_reference_covers_both_truncation_limits(reference) -> None:
    assert (reference["query_tokens"] > 256).any()
    assert (reference["doc_tokens"] > 512).any()
    assert len(reference["queries"]) >= 5 and len(reference["docs"]) >= 5


def test_the_encoders_share_a_tokenizer_and_one_embedding_table(served) -> None:
    engine, _ = served
    assert engine.shared_embeddings == 1
    base, query = engine.nets[BASE], engine.nets[QUERY]
    assert base.embed_tokens is query.embed_tokens


@pytest.mark.parametrize(
    ("model", "texts", "truncate", "vectors"),
    [
        (BASE, "queries", 256, "base_q"),
        (BASE, "docs", 512, "base_d"),
        (QUERY, "queries", 256, "q1_q"),
    ],
    ids=["base-queries", "base-slices", "query-encoder-queries"],
)
def test_served_vectors_match_the_research_encoder(
    served, reference, model: str, texts: str, truncate: int, vectors: str
) -> None:
    _, embed = served
    got = embed(model, [str(t) for t in reference[texts]], truncate)
    cos = _cosines(got, reference[vectors])
    print(f"{model} {texts}: min cosine {cos.min():.6f}, mean {cos.mean():.6f}")
    assert cos.min() >= MIN_COSINE, cos
