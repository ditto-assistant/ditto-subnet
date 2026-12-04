#!/usr/bin/env bash
set -euo pipefail

# Package miners/dittobench-frontier-oracle into a clean submission tarball
# with Dockerfile at the archive root, matching Platform's upload contract.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OUT="${1:-${SCRIPT_DIR}/dittobench-frontier-oracle.tgz}"

tar \
  --exclude='*.tgz' \
  --exclude='*.tar.gz' \
  --exclude='.git' \
  --exclude='.env' \
  --exclude='.env.*' \
  --exclude='dittobench-frontier-oracle' \
  -C "${SCRIPT_DIR}" \
  -czf "${OUT}" \
  .

SIZE="$(wc -c < "${OUT}" | tr -d ' ')"
MAX_BYTES=$((20 * 1024 * 1024))
if [ "${SIZE}" -gt "${MAX_BYTES}" ]; then
  echo "error: tarball ${OUT} is ${SIZE} bytes (max ${MAX_BYTES})" >&2
  exit 1
fi

echo "packaged ${OUT} (${SIZE} bytes)"
echo "next steps:"
echo "  uv run ditto verify --path ${OUT}"
echo "  uv run ditto upload --path ${OUT} --name frontier-oracle-memonly --coldkey <ck> --hotkey <hk>"
