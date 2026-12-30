# ditto-cathedral-eval

Platform-operated worker that runs SN118 scored evals in Cathedral (SN94)
AMD SEV-SNP rooms. Design: `docs/design/cathedral-eval-offload.md`. Verifier:
`packages/ditto-cathedral-attestation`. In-room driver:
`ditto/validator/cathedral_room.py` (runs inside the pinned validator image).

Default **off**: nothing runs until an operator enables the service
(`platform_cathedral_eval_enabled`, see `infra/ansible/roles/platform_app`)
and Platform's `cathedral_eval_settings.mode` issues leases.

## Loop

1. `POST {platform}/api/v1/cathedral-eval/lease` (`204` = no work, sleep).
2. Create a room: `required_hardware=amd_sev_snp`, template from the runner
   policy, image `docker:27-dind` (the running room must report the policy's
   `room_image_digest`), `network=internet`, lifetime past the lease deadline,
   `tenancy=dedicated` on `CATHEDRAL_EVAL_HOTEL_ID` when set.
3. `file_put /work/in/lease.json` (mode 600) with the exact `room_input_b64`
   bytes from Platform.
4. `exec RunnerPolicy.room_command()`. Nothing else is ever run in the room.
5. `file_get /work/out/statement.json`, then `/work/out/per_case.jsonl`.
6. Delete the room and wait for `deleted`. Unconfirmed: report
   `cathedral_room_not_deleted`, never submit a bundle.
7. Fetch `/evidence` until it ends in a terminal delete (else
   `cathedral_evidence_incomplete`).
8. Build `{schema, statement_b64, per_case_b64, evidence}`, self-check with
   `verify_bundle` (log the code, still submit), and
   `POST .../leases/{id}/result {bundle}`.

Any Cathedral-side failure is `POST .../leases/{id}/failure {code, detail}`
with one of `cathedral_unavailable`, `cathedral_evidence_incomplete`,
`cathedral_room_not_deleted`, `room_exec_failed` (detail carries the driver's
exit code: 2 bad input, 3 the scorer refused/failed the run, 4 or 9x room
infrastructure), `room_output_invalid`, `lease_invalid`, `lease_expired`.

## Platform contract

`POST /api/v1/cathedral-eval/lease` answers:

```json
{
  "lease": { "...LeasePublic fields..." },
  "runner_policy": { "...RunnerPolicy.to_json()..." },
  "room_input_b64": "<base64 of the exact lease.json bytes>"
}
```

`lease.json` (what the room reads; its SHA-256 is the statement's
`lease_bundle_sha256` and the `file_put` receipt's hash):

```json
{
  "room_input_schema": "ditto.sn118.cathedral_room_input.v1",
  "...every LeasePublic field at the top level...": "",
  "runner_policy": { "...": "" },
  "job": { "...the JobResponse a validator would lease..." },
  "artifact": {
    "screened_image_url": "https://...", "screened_image_sha256": "<hex>",
    "screened_image_size_bytes": 1, "screened_image_id": "sha256:...",
    "screened_image_ref": "...", "tarball_sha256": "<hex>", "tarball_url": null
  },
  "inference_exchange": {
    "url": "https://<platform>/api/v1/cathedral-eval/leases/<lease_id>/inference/exchange",
    "token": "<lease-scoped bearer, >= 32 chars>"
  },
  "scorer": {
    "inference_transport_url": "optional", "embedding_upstream_url": "optional"
  }
}
```

The room has no validator hotkey, so it binds the grant to its in-scorer broker
key with `POST inference_exchange.url` (`Authorization: Bearer <token>`, body
`{lease_id, grant_id, broker_public_key, nonce, requested_at}`), which answers
an `InferenceExchangeResponse`.

## Configuration

| Variable | Default | |
|---|---|---|
| `CATHEDRAL_EVAL_PLATFORM_URL` | required | https origin |
| `CATHEDRAL_EVAL_PLATFORM_TOKEN_FILE` | required | mode-600 file |
| `CATHEDRAL_API_KEY_FILE` | required | mode-600 file; never logged |
| `CATHEDRAL_API_URL` | `https://api.polaris.computer` | |
| `CATHEDRAL_EVAL_HOTEL_ID` | unset | dedicated hotel; unset = shared tenancy (never weight-eligible) |
| `CATHEDRAL_EVAL_MAX_ROOMS` | `1` | concurrent rooms |
| `CATHEDRAL_EVAL_MAX_SPEND_USD` | `10` | per room |
| `CATHEDRAL_EVAL_MAX_EXEC_SECONDS` | `14400` | cap on the exec timeout |
| `CATHEDRAL_EVAL_MIN_LIFETIME_SECONDS` | `1800` | |
| `CATHEDRAL_EVAL_LIFETIME_SLACK_SECONDS` | `900` | extra room lifetime past lease deadline |
| `CATHEDRAL_EVAL_POLL_SECONDS` | `30` | idle lease poll |
| `CATHEDRAL_EVAL_ROOM_IMAGE` | `docker:27-dind` | |
| `CATHEDRAL_EVAL_WORKER_ID` | `cathedral-eval` | |

```
uv sync --locked && uv run pytest -q
```

The Cathedral HTTP client is adapted from the screener's sealed-build client
(`workers/screener/ditto_screener/cathedral_build.py`); workers do not import
across components, so the two copies must be kept in step by hand.
