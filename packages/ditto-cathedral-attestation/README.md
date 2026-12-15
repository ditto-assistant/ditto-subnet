# ditto-cathedral-attestation

The one verifier for SN118 Cathedral evals
(`docs/design/cathedral-eval-offload.md`). Platform uses it on ingest, the
Cathedral eval worker uses it as a self-check, and validators use it before
folding a score into weights.

- `RunnerPolicy`: the pinned room image, runner/scorer images, measurements,
  ARK and TCB floor, and the canonical room command (`room_command()`), whose
  SHA-256 must equal the room's `exec` receipt.
- `LeasePublic`, statement and per-case encodings: canonical JSON, integers
  only.
- `verify_bundle(bundle, lease, policy, now=..., nonce_seen=...)`: design §4
  steps 1–9. It returns a `Verdict` or raises `VerificationError` with a
  stable `code` from `REJECTION_CODES`.
- `testing`: fully signed synthetic bundles (fake AMD chain and hotel) for
  positive and negative tests in every component. Use it only in tests.

`testdata/cathedral-build-receipt-16.json` is real production evidence. It
comes from #3708's proof run, and pins our encodings against what Cathedral
signs.

```
uv sync --locked && uv run pytest -q
```
