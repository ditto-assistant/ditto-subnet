# aws-fast-executor

One small fine-tuned model behind HTTPS for a Ditto product test: Qwen3.5-2B
fine-tuned as a Code Mode executor (private Hippius Hub repo
`ditto/qwen35-2b-codemode-executor:v1`), served by vLLM's OpenAI-compatible
server on one `g6.xlarge` (one NVIDIA L4) in `us-east-1`. The backend calls it
as `DITTO_EXECUTOR_*` (ditto-assistant/backend#5176).

**Inert by default.** Merging and applying this root creates nothing. Two
switches, both `false`, turn it on in two reviewed applies:

| Switch | Creates | Cost |
|---|---|---|
| `enable_fast_executor_secrets` | two empty Secrets Manager containers | about $0.80/month |
| `enable_fast_executor` | VPC, security group, the GPU instance | **g6.xlarge ≈ $0.80/hour on demand** (≈ $590/month if left on), plus about $8/month for the 100 GB gp3 root volume and $3.65/month for the public IPv4 |

## How it works

```
backend --HTTPS 443, Bearer--> Caddy (TLS, bearer, 2 routes) --internal net--> vLLM :8000 --> /model (L4)
```

- **Ingress** follows the Platform API pattern (`gcp-platform/main.tf`
  `app_http`, `cloudflare_record.api`). Caddy on the host terminates TLS for a
  DNS-only Cloudflare record and obtains its own certificate. The security group
  opens only TCP 443, and Caddy uses TLS-ALPN-01, so port 80 stays closed. There
  is no SSH; operators use SSM Session Manager.
- **Auth.** Caddy answers any request without the exact bearer with 401. It
  forwards only `POST /v1/chat/completions` and `GET /v1/models`, and returns
  404 for every other path. vLLM is started with `--api-key` and checks the
  bearer again. vLLM is published on no host port and sits on an `--internal`
  Docker network with no route out. Its unauthenticated routes (`/health`,
  `/metrics`, `/tokenize`, ...) are unreachable from the network.
- **Secrets.** The instance role (created by `aws-bootstrap`) reads two values
  at every boot through Secrets Manager:
  - `ditto-fast-executor/hippius-registry-read`: a **read-only** Hippius key,
    stored as JSON `{"username", "password"}`;
  - `ditto-fast-executor/api-key`: the endpoint bearer.

  `files/prepare.py` writes them only to root-only files on `/run` (tmpfs).
  The Hippius login lives in a temporary HOME that is deleted right after the
  pull. Terraform creates the containers only. Neither CI role can read or
  write a value (`aws-bootstrap` `NeverHandleSecretValues`).
- **Boot** (`user-data.sh.tftpl`, gzip-compressed because it is over EC2's
  16 KiB limit). It installs NVIDIA's pinned r595 driver and container toolkit
  (the same pins as `infra/ansible/roles/cpm_scorer`), Docker, and a
  hash-locked venv with `hippius-hub==0.7.2` (`files/model-pull-requirements.txt`).
  It then checks that the GPU is an `NVIDIA L4` and enables three units:
  - `ditto-fast-executor-prepare`: reads the secrets, pulls the model once, and
    retries every 60 s until both secret values are set;
  - `ditto-fast-executor-vllm`;
  - `ditto-fast-executor-caddy`.
- **Serving.** `vllm/vllm-openai:v0.32.0`, pinned by digest. It runs with:
  - `--served-model-name ditto/qwen35-2b-codemode-executor-v1`;
  - `--enable-auto-tool-choice --tool-call-parser qwen3_coder`;
  - `--max-model-len 16384`;
  - `--api-key` read from the mounted secret file. The key appears in no Docker
    metadata.

  The pull is refused unless `config.json` names `Qwen3_5ForCausalLM` or
  `Qwen3_5ForConditionalGeneration` and the revision has `.safetensors` weights.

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

1. **Bootstrap (owner, SSO administrator, once).** Apply `aws-bootstrap` from
   `main` so the CI roles gain this root's grants and the instance identity
   exists. See [`infra/docs/ci-bootstrap.md`](../../../docs/ci-bootstrap.md),
   "Fast executor identity". Repeat every `-var` the last bootstrap apply used,
   or that identity is destroyed.

   ```bash
   terraform -chdir=infra/terraform/stacks/aws-bootstrap plan -out=bootstrap.tfplan \
     <-var flags of the last bootstrap apply> -var enable_fast_executor_identity=true
   terraform -chdir=infra/terraform/stacks/aws-bootstrap apply bootstrap.tfplan
   ```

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

   Read-only Hippius key for the `ditto` project. This uses the hippius-hub
   0.7.2 Python API, because its CLI prints the secret. Your saved console
   token (`~/.cache/hippius/hub/api_token`) must be for the `ditto` project.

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

4. **Phase 2, the host.** Confirm the zone offers the type:

   ```bash
   aws ec2 describe-instance-type-offerings --region us-east-1 \
     --location-type availability-zone --filters Name=instance-type,Values=g6.xlarge \
     --query 'InstanceTypeOfferings[].Location'
   ```

   Then extend `prod.auto.tfvars` with `enable_fast_executor = true` and
   `executor_hostname = "<name>.heyditto.ai"`, plus `availability_zone` if
   `us-east-1a` is not offered. Merge, then plan and apply. The apply output
   prints `fast_executor_public_ip`.

5. **DNS.** In `gcp-platform/prod.auto.tfvars`, set `fast_executor_hostname` to
   the same name and `fast_executor_ipv4` to that IP. Merge, then plan and apply
   `gcp-platform`. Caddy retries certificate issuance until the record
   resolves.

6. **Wait for boot**, about 15–25 minutes: driver, vLLM image, model pull and
   first compile. Use SSM and read logs only:

   ```bash
   aws ssm start-session --region us-east-1 --target <fast_executor_instance_id>
   sudo tail -n 50 /var/log/ditto-fast-executor-bootstrap.log
   sudo journalctl -u 'ditto-fast-executor-*' -n 100 --no-pager
   ```

## Backend settings

| Backend setting | Value |
|---|---|
| `DITTO_EXECUTOR_BASE_URL` | output `fast_executor_base_url` (`https://<executor_hostname>/v1`; the client appends `/chat/completions`) |
| `DITTO_EXECUTOR_MODEL` | output `fast_executor_model` (`ditto/qwen35-2b-codemode-executor-v1`) |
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
base=https://<executor_hostname>/v1

curl -sS -o /dev/null -w '%{http_code}\n' "$base/models"            # expect 401 (no bearer)
curl -fsS -K "$cfg" "$base/models"                                  # lists the served id
curl -fsS -K "$cfg" "$base/chat/completions" -H 'Content-Type: application/json' -d '{
  "model": "ditto/qwen35-2b-codemode-executor-v1",
  "messages": [{"role": "user", "content": "What is the weather in Paris?"}],
  "tools": [{"type": "function", "function": {"name": "get_weather",
    "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}}}],
  "max_tokens": 256, "temperature": 0, "chat_template_kwargs": {"enable_thinking": false}
}'                                                                  # expect a tool_calls entry
curl -sS -o /dev/null -w '%{http_code}\n' -K "$cfg" "https://<executor_hostname>/metrics"  # expect 404
```

## Operate

- **Rotate the API key.** Repeat step 3's first block for both stores, then
  restart over SSM: `sudo systemctl restart ditto-fast-executor-prepare
  ditto-fast-executor-vllm ditto-fast-executor-caddy`.
- **New model revision or image.** User data runs at first boot only, and the
  module ignores later edits. A changed `model_revision`, `vllm_image` or
  `served_model_name` needs a new instance: flip `enable_fast_executor` off
  and back on (two reviewed applies, see Teardown step 1).
- **Stop/start changes the public IP.** It is ephemeral, so update
  `fast_executor_ipv4` in `gcp-platform` after any stop and start.

## Teardown

1. Set the backend's `DITTO_EXECUTOR_ENABLED` to false.
2. PR `deletion_protection = false` (keep it enabled). Merge, then plan and
   apply. The plan only clears termination protection.
3. PR `enable_fast_executor = false`. Merge, then plan and apply. This destroys
   the instance, its volume and the VPC.
4. PR clearing `fast_executor_hostname` / `fast_executor_ipv4` in
   `gcp-platform`. Merge, then plan and apply.
5. Optional: PR `enable_fast_executor_secrets = false`. This schedules both
   containers for deletion with a 7-day recovery window; the names cannot be
   reused until then. Revoke the Hippius read key
   (`hippius-hub registry keys list`, then `keys revoke <id>`).
6. Optional: re-apply `aws-bootstrap` with `enable_fast_executor_identity=false`.
