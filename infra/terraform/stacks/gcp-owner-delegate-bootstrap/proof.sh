#!/usr/bin/env bash
# One operator invocation, no payload argument or chain transaction.
set -euo pipefail
umask 077
if [ "$#" -ne 0 ]; then echo "No arguments accepted" >&2; exit 2; fi
project=sn118-gamma-custody
account=peyton@omniaura.ai
key=(--project="$project" --account="$account" --location=us-central1
     --keyring=sn118-owner --key=finney-delegate)
version=$(gcloud kms keys versions describe 1 "${key[@]}" \
  --format='value(algorithm,state)')
if [ "$version" != $'EC_SIGN_ED25519\tENABLED' ]; then
  echo "Expected an enabled Ed25519 key version 1" >&2
  exit 1
fi
work=$(mktemp -d)
trap 'rm -f "$work/pub" "$work/der" "$work/message" "$work/sig"; rmdir "$work"' EXIT
gcloud kms keys versions get-public-key 1 "${key[@]}" --output-file="$work/pub"
openssl pkey -pubin -in "$work/pub" -outform DER -out "$work/der"
public=$(od -An -v -tx1 "$work/der" | tr -d ' \n')
if [[ "$public" != 302a300506032b6570032100* || ${#public} != 88 ]]; then
  echo "Unexpected Ed25519 public key encoding" >&2
  exit 1
fi
public=${public:24}
printf 'Ditto SN118 Finney Owner delegate proof v1 | delay=600 | ed25519=%s' \
  "$public" >"$work/message"
gcloud kms asymmetric-sign "${key[@]}" --version=1 \
  --input-file="$work/message" --signature-file="$work/sig"
openssl pkeyutl -verify -pubin -inkey "$work/pub" -rawin \
  -in "$work/message" -sigfile "$work/sig" >&2
printf 'public=%s\nsignature=%s\n' "$public" "$(od -An -v -tx1 "$work/sig" | tr -d ' \n')"
