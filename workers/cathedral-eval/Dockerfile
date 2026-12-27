# Cathedral eval worker. Build from the monorepo root:
#   docker build -f workers/cathedral-eval/Dockerfile .
# Holds no secrets: the Cathedral API key and Platform token are mounted as
# mode-600 files and named by CATHEDRAL_API_KEY_FILE /
# CATHEDRAL_EVAL_PLATFORM_TOKEN_FILE.
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

RUN groupadd --gid 65532 cathedral \
    && useradd --uid 65532 --gid cathedral --no-create-home \
        --home-dir /nonexistent --shell /usr/sbin/nologin cathedral

COPY --from=ghcr.io/astral-sh/uv@sha256:0f36cb9361a3346885ca3677e3767016687b5a170c1a6b88465ec14aefec90aa /uv /uvx /bin/

WORKDIR /app/workers/cathedral-eval
COPY workers/cathedral-eval/pyproject.toml workers/cathedral-eval/uv.lock workers/cathedral-eval/README.md workers/cathedral-eval/LICENSE ./
COPY packages/ditto-cathedral-attestation /app/packages/ditto-cathedral-attestation
COPY workers/cathedral-eval/ditto_cathedral_eval ./ditto_cathedral_eval
RUN uv sync --frozen --no-dev

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
USER 65532:65532

CMD ["/app/workers/cathedral-eval/.venv/bin/python", "-m", "ditto_cathedral_eval"]
