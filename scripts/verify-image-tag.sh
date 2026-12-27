#!/usr/bin/env bash
# Confirm that a just-pushed tag resolves to the digest that was pushed.
#
# GHCR can answer "not found", or still serve a moved tag's previous digest, for
# a moment after a successful push. Retry the read for a bounded time, and fail
# unless the tag resolves to exactly the expected digest.
#
# usage: verify-image-tag.sh IMAGE:TAG sha256:DIGEST
set -euo pipefail

ref="${1:?image reference with a tag}"
expected="${2:?expected digest}"
attempts="${VERIFY_IMAGE_TAG_ATTEMPTS:-10}"
delay="${VERIFY_IMAGE_TAG_DELAY_SECONDS:-3}"

[[ "$expected" =~ ^sha256:[0-9a-f]{64}$ ]] || {
  echo "expected digest is malformed: $expected" >&2
  exit 1
}

for ((attempt = 1; attempt <= attempts; attempt++)); do
  if manifest="$(docker buildx imagetools inspect "$ref" --format '{{json .Manifest}}')"; then
    actual="$(jq -r '.digest // empty' <<<"$manifest")"
  else
    actual=""
  fi
  if [[ "$actual" == "$expected" ]]; then
    exit 0
  fi
  echo "attempt $attempt/$attempts: $ref resolved to ${actual:-nothing}, expected $expected" >&2
  if ((attempt < attempts)); then
    sleep "$delay"
  fi
done

echo "::error::$ref never resolved to $expected" >&2
exit 1
