#!/usr/bin/env bash
# Build the RHOAI storage-initializer derivative (exact Red Hat base + merged
# KServe PR 6219) in the Inference namespace and record its immutable digest.
# Requires the cluster image registry to be available (platform decision D5);
# alternatively set INITIALIZER_IMAGE to a reviewed digest built elsewhere.
set -euo pipefail
source "$(dirname "$0")/common.sh"
need oc
if [ -n "${INITIALIZER_IMAGE:-}" ]; then
  [[ $INITIALIZER_IMAGE =~ @sha256:[0-9a-f]{64}$ ]] || { echo 'INITIALIZER_IMAGE must be an @sha256 digest' >&2; exit 2; }
  printf '%s\n' "$INITIALIZER_IMAGE" > "$STATE_DIR/initializer-image"
  echo "Recorded reviewed initializer digest: $INITIALIZER_IMAGE"
  exit 0
fi
python3 - <<'PY'
import hashlib,json,os,pathlib
r=pathlib.Path(os.environ['ROOT'])/'build/storage-initializer'
p=json.loads((r/'provenance.json').read_text())
assert hashlib.sha256((r/'jwe_decryptor.py').read_bytes()).hexdigest()==p['sha256'], 'Unreviewed decryptor change'
PY
oc create namespace "$DEMO_NAMESPACE" --dry-run=client -o yaml | oc apply -f -
sed "s/namespace: rhoai-confidential-qwen/namespace: $DEMO_NAMESPACE/g" "$ROOT/build/storage-initializer/build.yaml" | oc apply -f -
build=$(oc start-build storage-initializer-streaming -n "$DEMO_NAMESPACE" --from-dir="$ROOT/build/storage-initializer" -o name)
oc logs -f -n "$DEMO_NAMESPACE" "$build"
oc wait --for=jsonpath='{.status.phase}'=Complete -n "$DEMO_NAMESPACE" "$build" --timeout=20m
oc get "$build" -n "$DEMO_NAMESPACE" -o json | python3 -c 'import json,sys,os,pathlib; b=json.load(sys.stdin); digest=b["status"]["output"]["to"]["imageDigest"]; assert digest.startswith("sha256:"); pathlib.Path(os.environ["STATE_DIR"],"initializer-image").write_text("image-registry.openshift-image-registry.svc:5000/"+os.environ["DEMO_NAMESPACE"]+"/storage-initializer-streaming@"+digest+"\n")'
echo "Initializer digest: $(cat "$STATE_DIR/initializer-image")"
