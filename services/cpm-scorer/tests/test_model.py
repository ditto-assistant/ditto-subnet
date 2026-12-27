"""Model path on a tiny randomly initialised Qwen3.5 (no downloads)."""

from __future__ import annotations

import json

import pytest
import torch
import torch.nn.functional as F
from cpm_scorer import model as m
from cpm_scorer import score
from cpm_scorer.bases import BASES
from cpm_scorer.screening import (
    ScreeningError,
    check_full,
    check_lora,
    read_headers,
    read_safetensors_header,
)
from peft import LoraConfig, get_peft_model
from tiny import tiny_model, tiny_tokenizer

WORDS = [
    "hello",
    "world",
    "dentist",
    "Alvarez",
    "Brown",
    "poll",
    "group",
    "send",
    "chat",
    "vendors",
]


@pytest.fixture(scope="module", autouse=True)
def deterministic():
    m.configure_determinism("cpu")


@pytest.fixture
def tok():
    return tiny_tokenizer(WORDS)


def test_shift_conv_matches_reference_conv1d():
    g = torch.Generator().manual_seed(1)
    x = torch.randn(3, 12, 9, generator=g)
    w = torch.randn(12, 4, generator=g)
    b = torch.randn(12, generator=g)
    ref = F.silu(F.conv1d(x, w.unsqueeze(1), b, padding=3, groups=12)[..., :9])
    out = m.shift_causal_conv1d(x, w, b, activation="silu")
    torch.testing.assert_close(out, ref, rtol=1e-5, atol=1e-5)


def test_truncation(tok):
    scorer = m.RelevanceScorer(tiny_model(len(tok)), tok, "cpu")
    text = scorer.render(" ".join(["hello"] * 300), " ".join(["world"] * 1000))
    assert text.count("hello") == m.QUERY_MAX_TOKENS
    assert text.count("world") == m.CANDIDATE_MAX_TOKENS


def test_truncation_cache_is_bounded_oldest_first(tok, monkeypatch):
    monkeypatch.setattr(m, "TRUNC_CACHE_MAX", 3)
    scorer = m.RelevanceScorer(tiny_model(len(tok)), tok, "cpu")
    for word in ("hello", "world", "poll", "group"):
        assert scorer.truncate(word, 5) == word
    assert list(scorer._trunc_cache) == [("world", 5), ("poll", 5), ("group", 5)]
    scorer.truncate("world", 5)  # a hit does not reorder or grow
    assert len(scorer._trunc_cache) == 3


def test_lora_save_screen_and_merge(tok, tmp_path):
    base = tiny_model(len(tok), seed=0)
    cfg = LoraConfig(
        r=4,
        lora_alpha=8,
        target_modules=["q_proj", "v_proj", "in_proj_qkv", "down_proj"],
    )
    peft_model = get_peft_model(tiny_model(len(tok), seed=0), cfg)
    with torch.no_grad():
        for name, p in peft_model.named_parameters():
            if "lora_B" in name:
                p.copy_(torch.randn_like(p) * 0.5)
    peft_model.save_pretrained(tmp_path)
    adapter_cfg = json.loads((tmp_path / "adapter_config.json").read_text())
    # The real peft layout must pass the screening rules.
    check_lora(
        adapter_cfg, read_safetensors_header(tmp_path / "adapter_model.safetensors")
    )
    assert score.detect_kind(tmp_path) == "lora"
    kind, msha = score.screen_dir(tmp_path, "qwen3.5-0.8b")
    assert kind == "lora" and msha is None

    pairs = [("hello", "world dentist"), ("poll", "send group")]
    base_scores, _ = m.RelevanceScorer(base, tok, "cpu").score(pairs)
    merged = m.apply_lora(tiny_model(len(tok), seed=0), tmp_path)
    merged_scores, _ = m.RelevanceScorer(merged, tok, "cpu").score(pairs)
    assert merged_scores != base_scores
    ids = torch.tensor(
        [
            tok(
                m.RelevanceScorer(merged, tok, "cpu").render(*pairs[0]),
                add_special_tokens=False,
            )["input_ids"]
        ]
    )
    with torch.no_grad():
        logits = peft_model(input_ids=ids).logits[0, -1]
    (yes,) = tok.encode("yes", add_special_tokens=False)
    (no,) = tok.encode("no", add_special_tokens=False)
    assert merged_scores[0] == pytest.approx(float(logits[yes] - logits[no]), abs=1e-4)


def test_full_finetune_roundtrip(tok, tmp_path):
    tuned = tiny_model(len(tok), seed=7)
    tuned.save_pretrained(tmp_path)
    paths = sorted(tmp_path.glob("model*.safetensors"))
    assert paths and score.detect_kind(tmp_path) == "full"
    base = tiny_model(len(tok), seed=0)
    headers = {k: info for k, (_, info) in read_headers(paths).items()}
    check_full(headers, m.base_tensor_shapes(base))
    loaded = m.apply_full(base, paths)
    for k, v in tuned.state_dict().items():
        assert torch.equal(loaded.state_dict()[k], v), k
    # The tied head follows the loaded embeddings.
    assert (
        loaded.lm_head.weight.data_ptr() == loaded.model.embed_tokens.weight.data_ptr()
    )


def _loaded(tok, kind="base"):
    src = score.ModelSource(BASES["qwen3.5-0.8b"], kind, None, "tiny")
    return score.LoadedScorer(
        m.RelevanceScorer(tiny_model(len(tok)), tok, "cpu"), src, None
    )


def test_run_output_shape(tok, tiny_artifact, tmp_path, monkeypatch):
    art = tmp_path / "art.json"
    art.write_text(json.dumps(tiny_artifact))
    gen = tmp_path / "generate"
    gen.write_bytes(b"fake")
    monkeypatch.setattr(score, "generate", lambda *_a, **_k: art)
    out = score.run(_loaded(tok), [42, 7], 18, gen, tmp_path, log=lambda _m: None)
    assert out["cpm_score_version"] == 1
    assert set(out["components"]) == {
        "memory_recall_at_b",
        "distractor_rate",
        "tool_recall_at_k",
    }
    assert [s["seed"] for s in out["per_seed"]] == [42, 7]
    assert out["determinism"] == {"rerun_seed": 42, "identical": True}
    assert out["score"] == pytest.approx(sum(s["score"] for s in out["per_seed"]) / 2)
    assert out["tokens"]["pairs_scored"] == 20
    json.dumps(out)  # JSON-serialisable


@pytest.mark.parametrize(
    "content,reason",
    [
        (b"\xff\xfe not utf-8", "invalid_config"),
        (b"{not json", "invalid_config"),
        (b"[1, 2]", "invalid_config"),
        (b"[" * 200_000 + b"]" * 200_000, "invalid_config"),
    ],
)
def test_load_json_config_classifies_bad_content(tmp_path, content, reason):
    (tmp_path / "adapter_config.json").write_bytes(content)
    with pytest.raises(ScreeningError) as e:
        score.load_json_config(tmp_path, "adapter_config.json")
    assert e.value.reason == reason


def test_load_json_config_missing_file(tmp_path):
    with pytest.raises(ScreeningError) as e:
        score.load_json_config(tmp_path, "config.json")
    assert e.value.reason == "missing_file"
