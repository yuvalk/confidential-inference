#!/usr/bin/env bash
# Verify the approved workload: both servers in one ready confidential pod, the
# model initializer completed, and a real chat response over verified TLS.
# Ported from pmatouse/coco-pattern@1f6f2b6 scripts/rhoai-demo.sh (verify).
set -euo pipefail
source "$(dirname "$0")/common.sh"
need oc; need curl
CHAT_CA_FILE=${CHAT_CA_FILE:-$STATE_DIR/chat-ca.crt}
EVIDENCE_DIR=${EVIDENCE_DIR:-$STATE_DIR/evidence/$(date -u +%Y%m%dT%H%M%SZ)}
mkdir -p "$EVIDENCE_DIR"
export EVIDENCE_DIR
host=$(oc get route qwen-chat -n "$DEMO_NAMESPACE" -o jsonpath='{.spec.host}')
oc get pods -n "$DEMO_NAMESPACE" -l app.kubernetes.io/name=qwen-confidential -o json > "$EVIDENCE_DIR/pods.json"
python3 - <<'PY'
import json,os,pathlib
pods=json.loads((pathlib.Path(os.environ['EVIDENCE_DIR'])/'pods.json').read_text())['items']
pods=[p for p in pods if not p['metadata'].get('deletionTimestamp') and p['status']['phase'] not in ['Failed','Succeeded']]
assert len(pods)==1, f'expected one serving pod, found {len(pods)}'
p=pods[0]; assert p['spec']['runtimeClassName']=='kata-cc-nvidia-gpu'
assert {'main','chat'} <= {c['name'] for c in p['spec']['containers']}
assert all(c['ready'] for c in p['status']['containerStatuses'])
assert any(c['name']=='storage-initializer' and c['state'].get('terminated',{}).get('exitCode')==0 for c in p['status']['initContainerStatuses'])
print('SAME_CONFIDENTIAL_POD_AND_MODEL_INIT_PASS',p['metadata']['uid'])
PY
oc logs -n "$DEMO_NAMESPACE" -l app.kubernetes.io/name=qwen-confidential -c storage-initializer --tail=-1 > "$EVIDENCE_DIR/initializer.log" || true
curl --fail --silent --show-error --cacert "$CHAT_CA_FILE" "https://$host/healthz"
# Synthetic prompt only; never send real data to a demo endpoint.
curl --fail --silent --show-error --cacert "$CHAT_CA_FILE" --max-time 120 \
  -H 'Content-Type: application/json' -d '{"messages":[{"role":"user","content":"Reply with a short greeting for a confidential AI test."}]}' \
  "https://$host/api/chat" > "$EVIDENCE_DIR/chat-response.json"
python3 -c 'import json,os,pathlib; r=json.loads((pathlib.Path(os.environ["EVIDENCE_DIR"])/"chat-response.json").read_text()); text=r["choices"][0]["message"]["content"]; assert text.strip(); print("CHAT_RESPONSE_PASS:",text)'
grep -E 'MODEL_PERSISTENCE_HASHES_PASS|boot' "$EVIDENCE_DIR/initializer.log" || true
printf '\nChat URL: https://%s\nEvidence: %s\n' "$host" "$EVIDENCE_DIR"
