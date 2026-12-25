#!/usr/bin/env bash
# Create the trusted publisher's private model JWK Secret from private state.
# The Inference Application's publish Job (model-publisher.publish=true) uses it
# to encrypt the pinned Qwen revision; only ciphertext is served.
set -euo pipefail
source "$(dirname "$0")/common.sh"
need oc
MODEL_KEY_FILE=${MODEL_KEY_FILE:-$STATE_DIR/model-key.json}
test -s "$MODEL_KEY_FILE" || { echo "Run scripts/prepare/enroll.sh first ($MODEL_KEY_FILE missing)" >&2; exit 1; }
oc create namespace "$PUBLISHER_NAMESPACE" --dry-run=client -o yaml | oc apply -f -
oc create secret generic model-publisher-key -n "$PUBLISHER_NAMESPACE" \
  --from-file=model-key.json="$MODEL_KEY_FILE" --dry-run=client -o yaml | oc apply -f -
echo "Created $PUBLISHER_NAMESPACE/model-publisher-key. Set model-publisher.publish=true in the site values."
