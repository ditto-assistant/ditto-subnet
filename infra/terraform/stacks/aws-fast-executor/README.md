# aws-fast-executor

Three small fine-tuned models behind HTTPS on one `g6.xlarge` (one NVIDIA L4,
24 GB) in `us-east-1`, for a Ditto product test. The backend calls them with
one bearer (`DITTO_EXECUTOR_*`, ditto-assistant/backend#5176).

| Server | Model (private Hippius Hub) | Endpoint |
|---|---|---|
| Code Mode executor | `ditto/qwen35-2b-codemode-executor:v3` (Qwen3.5-2B, merged) | `POST /v1/chat/completions` (vLLM, tools, `qwen3_coder` parser, thinking off) |
| Tools head | `ditto/qwen35-tools-head:t08-merged` (Qwen3.5-0.8B bi-encoder, merged) | `POST /v1/embeddings` (vLLM pooling runner) |
| CPM span packer, **shadow only** | `ditto/qwen35-cpm-span:recall-r48-m4-t6` (the `r48` LoRA plus slots/count span head on public `Qwen/Qwen3.5-0.8B` at a pinned commit, recall decoding) | `POST /v1/cpm/pack` (`files/cpm_server.py`) |

**Inert by default.** Merging and applying this root creates nothing. Two
switches, both `false`, turn it on in two reviewed applies:

| Switch | Creates | Cost |
|---|---|---|
| `enable_fast_executor_secrets` | two empty Secrets Manager containers | about $0.80/month |
| `enable_fast_executor` | the code bucket and the GPU instance | **g6.xlarge ≈ $0.80/hour on demand** (≈ $590/month if left on), plus about $8/month for the 100 GB gp3 root volume and $3.65/month for the public IPv4 |

The network (VPC, subnet, route, and the one HTTPS security group) is
`aws-bootstrap`'s, behind its own switch (`enable_fast_executor_network`).

## How it works

```
backend --HTTPS 443, Bearer--> Caddy (TLS, bearer, exact routes) --internal net--> vllm:8000  (executor)
                                                                                --> embed:8000 (tools head)
                                                                                --> cpm:8000   (CPM packer)
```

- **Ingress** follows the Platform API pattern (`gcp-platform/main.tf`
  `app_http`, `cloudflare_record.api`). Caddy on the host terminates TLS for a
  DNS-only Cloudflare record and obtains its own certificate (TLS-ALPN-01, so
  port 80 stays closed). The security group opens only TCP 443 and is created
  by `aws-bootstrap` as an administrator (`fast-executor-network.tf`): **no CI
  role can authorize ingress on any group.** This root reads the subnet and
  group by name and may only launch its `stack = aws-fast-executor` instance
  into them. No SSH; operators use SSM Session Manager.
- **Auth.** Caddy answers any request without the exact bearer with 401. It
  forwards only these method and path pairs, and returns 404 for everything
  else (including vLLM's `/metrics`, `/tokenize`, `/pooling`,
  `/v1/completions`):
  - `POST /v1/chat/completions`, `GET /v1/models` → executor;
  - `POST /v1/embeddings` → tools head;
  - `POST /v1/cpm/pack` → CPM packer;
  - `GET /health/executor`, `/health/embeddings`, `/health/cpm` → each
    server's `/health` (authenticated readiness).

  Every server checks the bearer again. vLLM reads it from the mounted secret
  file into `VLLM_API_KEY` inside the container, so it is in no argv and no
  Docker metadata. No server publishes a host port; they sit on an
  `--internal` Docker network with no route out.
- **Health.** Each model container has a Docker health check on its own
  `/health`, and Caddy actively health-checks each upstream every 15 s, so a
  down server answers 503 quickly instead of hanging.
- **Secrets.** The instance role (created by `aws-bootstrap`) reads two values
  at every boot through Secrets Manager:
  - `ditto-fast-executor/hippius-registry-read`: a **read-only** Hippius key,
    stored as JSON `{"username", "password"}`;
  - `ditto-fast-executor/api-key`: the endpoint bearer.

  `files/prepare.py` writes them only to root-only files on `/run` (tmpfs). The
  Hippius login lives in a temporary HOME that is deleted right after the
  pulls. Terraform creates the containers only. Neither CI role can read or
  write a value (`aws-bootstrap` `NeverHandleSecretValues`). The apply role
  launches the host, and the host's role reads both values, so an approved
  `infra-apply` run is trusted with them: `infra/docs/ci-bootstrap.md`,
  "Trust boundary".
- **Boot** (`user-data.sh.tftpl`, gzip-compressed). It installs NVIDIA's pinned
  r595 driver and container toolkit (the same pins as
  `infra/ansible/roles/cpm_scorer`), Docker, and a hash-locked venv with
  `hippius-hub==0.7.2` (`files/model-pull-requirements.txt`). `prepare.py` and
  `cpm_server.py` are too large for EC2's 16 KiB user data, so this root
  uploads them to a private bucket (`ditto-fast-executor-files-<account>`);
  the boot refuses either unless its SHA-256 equals the one Terraform took from
  the reviewed source. It checks that the GPU is an `NVIDIA L4`, then enables
  five units: `prepare` (secrets, pulls, networks; retries every 60 s),
  `executor`, `embed`, `cpm` and `caddy`.
- **Model pulls** (`prepare.py`). Each model goes to its own directory under
  `/var/lib/ditto-fast-executor/models/<key>/`, and `current` is a symlink the
  containers mount. A pull is checked, marked complete, renamed into place, and
  only then does `current` move to it (one atomic rename); the old revision is
  deleted after that. A crash at any point leaves `current` on a complete
  model, and a revision already complete on disk is promoted at the next boot
  without another download. Checks: executor and tools head must be Qwen3.5
  checkpoints with `.safetensors`; the CPM adapter must be a plain LoRA with a
  slots/count head trained on the pinned base revision, and each of its four
  files must match its pinned SHA-256 (`variables.tf` `cpm_sha256`: the
  decoding rule in `cpm_server.py` belongs to that one checkpoint, so a
  re-pushed tag fails closed). `cpm_server.py`'s `RECALL_RULE` must name that
  repository and revision and hash to `cpm_rule_sha256`, a literal reviewed
  beside `cpm_revision`, so changing the revision or the rule alone stops the
  boot. The pins are part of each model's identity on disk, so changed pins
  never reuse a completed pull. The base comes from Hugging Face at commit
  `2fc06364…` and every file must match its pinned SHA-256 (`main.tf`
  `cpm_base_sha256`).

## Serving and GPU memory

One pinned image, `vllm/vllm-openai:v0.32.0` (by digest), runs all three: vLLM
for the executor and the tools head, and its own Python (torch, transformers)
for the CPM packer. Both vLLM servers run `--language-model-only` (no vision
tower).

| Server | Flags | Budget | Smoke-test peak |
|---|---|---|---|
| executor | `--max-model-len 16384`, `--kv-cache-memory-bytes` 4 GiB (`executor_kv_cache_gib`), guard `--gpu-memory-utilization 0.5` | weights 3.6 GiB + 4 GiB KV (≈ 284k tokens, 17× a full 16k context) + activations | 9.1 GiB |
| tools head | `--runner pooling --convert embed`, LAST pooling, normalised, `--max-model-len 512`, 0.5 GiB KV (`embed_kv_cache_gib`), guard 0.2 | weights 1.4 GiB + KV + activations | 3.1 GiB |
| CPM packer | bfloat16, `torch.cuda.set_per_process_memory_fraction` cap 4 GiB (`cpm_gpu_memory_gib`) | 2.45 GiB for one 8k-token document | 4.0 GiB (at the cap) |

The KV caches are fixed sizes, not fractions, so the split does not depend on
start order. vLLM still refuses to start unless its `--gpu-memory-utilization`
fraction of the device is free; 0.5 and 0.2 of an L4 are free whichever server
starts last. Measured peak for the whole device under a mixed burst (8
executor turns, two 1,500-tool embedding requests and four 8k-token packs at
once): **16.6 GiB**, against about 22 GiB usable on an L4.

Every plan checks the three settings together (`variables.tf`
`cpm_gpu_memory_gib`), using these peaks less their KV caches (executor
5.1 GiB, tools head 2.6 GiB, 0.4 GiB for the device): all three at peak fit
22 GiB, and each vLLM's start guard still holds with the other two servers at
peak.

## HTTP contract

All requests: `https://<executor_hostname>`, header
`Authorization: Bearer <api key>`, JSON bodies.

**Executor**, `POST /v1/chat/completions`: OpenAI chat completions with
`"model": "ditto/qwen35-2b-codemode-executor-v1"` (output
`fast_executor_model`; the name stays stable across executor revisions). Send
`tools` (the Code Mode `run_code` function); calls come back as `tool_calls`.
Thinking is off by default (`--default-chat-template-kwargs
{"enable_thinking": false}`); a request may still pass `chat_template_kwargs`.
Prompt plus completion must fit 16,384 tokens.

**Tools head**, `POST /v1/embeddings`:

```json
{"model": "ditto/qwen35-tools-head-t08",
 "input": ["Tool: mcp.asana_get_task({task_id: string}) — ...", "..."],
 "truncate_prompt_tokens": 160}
```

Returns OpenAI `{"data": [{"index", "embedding": [1024 floats]}], "usage"}`.
Vectors are already L2-normalised, so a dot product is the cosine. The backend
must send the exact strings the model was trained on
(`docs/research/cpm/tools_head/tools_model.py` on the CPM PoC branch):

- query: `"Find the tool that serves this request.\nRequest: " + user_request`,
  with `"truncate_prompt_tokens": 256`;
- tool: `"Tool: " + signature(tool)`, with `"truncate_prompt_tokens": 160`, where
  `signature` is `cm_run.py`'s: `mcp.<name>({<param>[?]: <type>, ...}) — <description[:240]>`,
  required parameters first, then the rest, each group sorted by name; `?`
  marks optional parameters; arrays are `<item type>[]`; an enum is up to 8
  JSON-quoted values joined by `|`.

Send queries and tools in separate requests (each truncation applies to the
whole request). `truncate_prompt_tokens` keeps the first N tokens, like the
reference. Anything over 512 tokens without it is a 400. Tool vectors depend
only on the tool's definition, so cache them by a hash of the signature.

**CPM packer (shadow)**, `POST /v1/cpm/pack`:

```json
{"query": "What is Midge's work email now?",
 "memories": [{"text": "User: ...\nAssistant: ...", "timestamp": "2025-04-01T11:42:00Z"}]}
```

`text` is one memory pair as `User: {prompt}\nAssistant: {response}`;
`timestamp` is optional, `YYYY-MM-DDTHH:MM:SSZ`. The server renders each memory
as `[timestamp] text`, joins them with a blank line, and refuses a document over
8,192 tokens (413; the model was checked on 4–8k-token documents) or a body
over 2 MiB. The query is cut to 256 tokens. Response:

```json
{"model": "ditto/qwen35-cpm-span-recall-r48-m4-t6",
 "spans": [{"memory_index": 9, "start": 5, "end": 96, "text": " When they were at ...", "tokens": 27}],
 "span_count": 2, "packed_tokens": 131, "document_tokens": 4897,
 "query_truncated": false, "forward_ms": 145.5}
```

`start`/`end` are character offsets into that memory's own `text`, and
`text` is the verbatim slice. Spans never cross memories, never overlap, and
come in document order. `span_count` is the count head's estimate; 0 means
nothing is relevant and `spans` is empty. The packer adds each quoted
memory's date itself.

**Recall decoding** (`recall.py` on the CPM PoC branch, `span-v2.md` §14).
Each of the 12 slots proposes its 4 best non-overlapping spans, scored by
margin over that slot's "no span" score. Proposals are ranked by margin and
deduplicated. The packet keeps the top `span_count` of them plus every one
with a margin above −6, in rank order, skipping any that would take the packet
past 200 tokens (the first is always kept, and is at most 96), and joins
touching spans. The rule (`cpm_server.py` `RECALL_*`) was picked on
calibration seed 108 only and is frozen with the checkpoint. With it `r48`
held 0.966 of answers at 141 tokens on held-out 1.5k-token documents and
0.962 at 140 on fresh seeds, against 0.808 at 61 for its count head alone;
at 4–8k tokens it holds 0.90–0.92 at 145–148. "No answer" stayed at or above
0.97. A 2B reader did not answer better from the larger packet
(§14.5), which is why this stays shadow. One
pack runs at a time; at most 8 wait, each up to 30 s, and the rest get 503.
No log line holds request text.

## Smoke test evidence

On a rented RTX 5090 (no L4 was available), with the exact pinned images,
the rendered wrapper scripts, the real `prepare.py` (Secrets Manager stubbed
with local values; real Hippius and Hugging Face pulls) and requests through
Caddy with TLS and the bearer:

| Request | p50 | p95 |
|---|---|---|
| one executor turn, 2,764-token prompt, 73-token tool call (warm prefix) | 286 ms | 288 ms |
| the same with a cold prompt | 331 ms | 332 ms |
| one query embedding | 54 ms | 57 ms |
| 1,500 tool texts (72k tokens) in one request | 1.68 s | 1.74 s |
| one CPM pack of a 4–5k-token document | 205 ms | 207 ms |

An L4 has about a sixth of the 5090's memory bandwidth, so expect roughly
3–6× these latencies there (re-measure after activation with the block
below). Memory peaks carry over: same weights, fixed KV sizes.

Correctness, checked on the same run:
- tools head: served vectors against the research encoder
  (`tools_model.embed`), 61 query and tool texts including one truncated
  query: minimum cosine **0.99989** against float32, 0.99987 against bfloat16;
- CPM (`r24` with count-head decoding, before the switch to recall): the
  server against the research evaluation (`eval_multi.py multi --clip-pairs`,
  float32) on 40 held-out 4–8k-token documents: identical span sets on
  **40/40** in float32 and **38/40** in the shipped bfloat16 (the other two
  keep the same span count with shifted boundaries). bfloat16 is the default
  because float32 needs 8.2 GiB for an 8k-token document. The encoding and
  forward pass are unchanged since; `r48` has the same base, LoRA rank and
  head shape (K 12, spans up to 96 tokens), so memory peaks carry over;
- CPM recall decoding: `cpm_server.decode_recall` against `recall.py`
  (`slot_proposals` then `select` with the frozen rule) on the saved `r48`
  head logits of every evaluated set (seeds 1–5, fresh seeds 11–15 and
  calibration seed 108, each at 1.5k and 4–8k tokens): identical spans and
  count on **3,004/3,004** documents, and the predictions hash to the
  `preds_sha256` the four `recall-r48-m4-t6` evals recorded. No GPU run of
  `r48` through the server yet: re-run the smoke test after activation;
- the edge: 401 without the bearer on every route, 404 on `/metrics`,
  `/health`, `/tokenize`, `/pooling`, `/v1/completions`; thinking is off; no
  container log holds request text; a second `prepare` run promotes all four
  models from disk without reading the Hippius secret.

## Turn it on

Every Terraform change below goes through a reviewed PR to `main` and then the
protected workflow (`.github/workflows/infra-plan-apply.yml`, root
`aws-fast-executor`). The plan job is environment `infra-plan`. The apply job is
environment `infra-apply`, which has required reviewers, and it applies the
exact saved plan:

```bash
gh workflow run infra-plan-apply.yml -f operation=plan -f root=aws-fast-executor
# review the plan run, then, with the SHA and run id it prints:
gh workflow run infra-plan-apply.yml -f operation=apply -f root=aws-fast-executor \
  -f plan_sha=<plan SHA> -f plan_run_id=<plan run id>
```

1. **Bootstrap (owner, SSO administrator, once).** Confirm the zone offers the
   type, then apply `aws-bootstrap` from `main` so the instance identity and
   the network exist and the CI roles gain this root's grants. See
   [`infra/docs/ci-bootstrap.md`](../../../docs/ci-bootstrap.md), "Fast
   executor identity". Repeat every `-var` the last bootstrap apply used, or
   those resources are destroyed.

   ```bash
   aws ec2 describe-instance-type-offerings --region us-east-1 \
     --location-type availability-zone --filters Name=instance-type,Values=g6.xlarge \
     --query 'InstanceTypeOfferings[].Location'
   terraform -chdir=infra/terraform/stacks/aws-bootstrap plan -out=bootstrap.tfplan \
     <-var flags of the last bootstrap apply> \
     -var enable_fast_executor_identity=true -var enable_fast_executor_network=true
   terraform -chdir=infra/terraform/stacks/aws-bootstrap apply bootstrap.tfplan
   ```

   Add `-var fast_executor_availability_zone=us-east-1<x>` if `us-east-1a` is
   not offered.

2. **Phase 1, secret containers.** Add `prod.auto.tfvars` with
   `enable_fast_executor_secrets = true`, merge it, then plan and apply.

3. **Set both values, never printing them.** Run these from an SSO session
   that may write the two secrets. The CI roles cannot.

   Endpoint API key. Store the same value in the backend's secret store:

   ```bash
   (
     umask 077
     key_file="$(mktemp)"; trap 'rm -f "$key_file"' EXIT
     openssl rand -hex 32 | tr -d '\n' >"$key_file"
     aws secretsmanager put-secret-value --region us-east-1 \
       --secret-id ditto-fast-executor/api-key \
       --secret-string "file://$key_file" >/dev/null
     # Backend DITTO_EXECUTOR_API_KEY (Secret Manager in the backend's project):
     gcloud secrets versions add DITTO_EXECUTOR_API_KEY --project <backend project> \
       --data-file="$key_file" >/dev/null
   )
   ```

   Read-only Hippius key for the `ditto` project. It must read all three
   repositories. This uses the hippius-hub 0.7.2 Python API, because its CLI
   prints the secret. Your saved console token
   (`~/.cache/hippius/hub/api_token`) must be for the `ditto` project; delete
   it afterwards.

   ```bash
   (
     umask 077
     cred_file="$(mktemp)"; trap 'rm -f "$cred_file"' EXIT
     python3 - "$cred_file" <<'PY'
   import json, sys
   from hippius_hub import console
   key = console.create_key("fast-executor", "read", expires_days=90)
   with open(sys.argv[1], "w") as handle:
       json.dump({"username": key["login"], "password": key["secret"]}, handle)
   PY
     aws secretsmanager put-secret-value --region us-east-1 \
       --secret-id ditto-fast-executor/hippius-registry-read \
       --secret-string "file://$cred_file" >/dev/null
   )
   ```

   The key expires after 90 days. Only a new instance pulls again, so set a
   fresh key (repeat this block) before replacing an instance after that.

4. **Phase 2, the host.** Extend `prod.auto.tfvars` with
   `enable_fast_executor = true` and `executor_hostname = "<name>.heyditto.ai"`.
   Merge, then plan and apply. The apply output prints
   `fast_executor_public_ip`.

5. **DNS.** In `gcp-platform/prod.auto.tfvars`, set `fast_executor_hostname` to
   the same name and `fast_executor_ipv4` to that IP (dotted quad). Merge, then
   plan and apply `gcp-platform`. Caddy retries certificate issuance until the
   record resolves.

6. **Wait for boot**, about 20–30 minutes: driver, vLLM image, about 8 GB of
   model pulls and first compiles. Use SSM and read logs only:

   ```bash
   aws ssm start-session --region us-east-1 --target <fast_executor_instance_id>
   sudo tail -n 50 /var/log/ditto-fast-executor-bootstrap.log
   sudo journalctl -u 'ditto-fast-executor-*' -n 100 --no-pager
   sudo docker ps --format '{{.Names}} {{.Status}}'   # three (healthy) plus caddy
   ```

7. **Smoke test** (below), then set the backend's settings.

## Backend settings

| Backend setting | Value |
|---|---|
| `DITTO_EXECUTOR_BASE_URL` | output `fast_executor_base_url` (`https://<executor_hostname>/v1`; the client appends `/chat/completions`, `/embeddings` or `/cpm/pack`) |
| `DITTO_EXECUTOR_MODEL` | output `fast_executor_model` (`ditto/qwen35-2b-codemode-executor-v1`) |
| tools-head model | output `fast_executor_tools_head_model` (`ditto/qwen35-tools-head-t08`) |
| CPM packer model | output `fast_executor_cpm_model` (`ditto/qwen35-cpm-span-recall-r48-m4-t6`; reported, not sent) |
| `DITTO_EXECUTOR_API_KEY` | the value of output `fast_executor_api_key_secret_name` (step 3 copies it) |
| `DITTO_EXECUTOR_ENABLED` | `true` only after the smoke test passes |

The input and output rates are backend pricing decisions, not outputs of this
stack.

## Smoke test

The bearer goes from the secret store into a mode-0600 curl config file. It
never appears in argv, the terminal or shell history.

```bash
umask 077
cfg="$(mktemp)"; trap 'rm -f "$cfg"' EXIT
{
  printf 'header = "Authorization: Bearer '
  aws secretsmanager get-secret-value --region us-east-1 \
    --secret-id ditto-fast-executor/api-key --query SecretString --output text | tr -d '\n'
  printf '"\n'
} >"$cfg"
host=https://<executor_hostname>
json=(-H 'Content-Type: application/json')

curl -sS -o /dev/null -w '%{http_code}\n' "$host/v1/models"          # expect 401 (no bearer)
for s in executor embeddings cpm; do curl -fsS -K "$cfg" "$host/health/$s" -o /dev/null -w "$s %{http_code}\n"; done
curl -fsS -K "$cfg" "${json[@]}" "$host/v1/chat/completions" -d '{
  "model": "ditto/qwen35-2b-codemode-executor-v1",
  "messages": [{"role": "user", "content": "What is the weather in Paris?"}],
  "tools": [{"type": "function", "function": {"name": "get_weather",
    "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}}}],
  "max_tokens": 256, "temperature": 0
}'                                                                    # expect a tool_calls entry
curl -fsS -K "$cfg" "${json[@]}" "$host/v1/embeddings" -d '{
  "model": "ditto/qwen35-tools-head-t08", "truncate_prompt_tokens": 256,
  "input": ["Find the tool that serves this request.\nRequest: check my Asana tasks"]}' \
  | python3 -c 'import json,sys; v=json.load(sys.stdin)["data"][0]["embedding"]; print(len(v), round(sum(x*x for x in v),4))'  # 1024 1.0
curl -fsS -K "$cfg" "${json[@]}" "$host/v1/cpm/pack" -d '{
  "query": "What is my dentist'"'"'s phone number?",
  "memories": [{"text": "User: my dentist is Dr. Ruiz, 555-0142\nAssistant: Noted.", "timestamp": "2025-04-01T11:42:00Z"}]}'
curl -sS -o /dev/null -w '%{http_code}\n' -K "$cfg" "$host/metrics"   # expect 404
```

## Operate

- **Rotate the API key.** Repeat step 3's first block for both stores, then
  restart over SSM: `sudo systemctl restart ditto-fast-executor-prepare
  ditto-fast-executor-executor ditto-fast-executor-embed
  ditto-fast-executor-cpm ditto-fast-executor-caddy`.
- **New model revision, image or code.** User data runs at first boot only,
  and the module ignores later edits. A changed revision, `vllm_image`,
  served name, memory setting, `prepare.py` or `cpm_server.py` needs a new
  instance: flip `enable_fast_executor` off and back on (two reviewed applies,
  see Teardown step 1).
- **The public address is stable.** It is aws-bootstrap's Elastic IP
  (`ditto-fast-executor-ip`, `prevent_destroy`). This root only associates it
  with the current instance, so replacement and stop/start never change
  `fast_executor_public_ip` or the DNS record. While a replacement boots, the
  address is unattached (requests fail to connect), so set the backend's
  `DITTO_EXECUTOR_ENABLED` to `false` first and back to `true` after the smoke
  test.
- **Migrating from the ephemeral IP** (deployments before the Elastic IP): the
  bootstrap apply allocates a new address, so the DNS record still names the
  old one. In the PR that applies this root with the association, also set
  `gcp-platform`'s `fast_executor_ipv4` to aws-bootstrap's output
  `fast_executor_public_ip`, then apply `gcp-platform` after this root. Check
  that `dig +short <executor_hostname>` returns it before re-enabling the
  backend.

## Teardown

1. Set the backend's `DITTO_EXECUTOR_ENABLED` to false.
2. PR `deletion_protection = false` (keep it enabled). Merge, then plan and
   apply. The plan only clears termination protection.
3. PR `enable_fast_executor = false`. Merge, then plan and apply. This destroys
   the instance, its volume and the code bucket.
4. PR clearing `fast_executor_hostname` / `fast_executor_ipv4` in
   `gcp-platform`. Merge, then plan and apply.
5. Optional: PR `enable_fast_executor_secrets = false`. This schedules both
   containers for deletion with a 7-day recovery window; the names cannot be
   reused until then. Revoke the Hippius read key
   (`hippius-hub registry keys list`, then `keys revoke <id>`).
6. Optional: re-apply `aws-bootstrap` with `enable_fast_executor_network=false`
   and `enable_fast_executor_identity=false`.
