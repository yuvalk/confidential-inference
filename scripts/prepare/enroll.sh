#!/usr/bin/env bash
# Trusted administrator: generate model/LUKS/TLS keys and the guest pull credential in private state.
# Ported from pmatouse/coco-pattern@1f6f2b6 scripts/rhoai-enroll.sh; see baseline/fork-classification.csv.
set -euo pipefail
source "$(dirname "$0")/common.sh"
: "${REGISTRY_AUTH_FILE:?Supply a private registry auth JSON file with Red Hat access}"
export REGISTRY_AUTH_FILE
trap 'rm -f "$STATE_DIR/registry-token-secret.json"' EXIT
host=${CHAT_HOST:-qwen-chat-$DEMO_NAMESPACE.$(oc get ingresses.config.openshift.io cluster -o jsonpath='{.spec.domain}')}
export CHAT_HOST=$host
if [ ! -f "$STATE_DIR/model-key.bin" ]; then
  python3 - <<'PY'
import os,pathlib,base64,json
p=pathlib.Path(os.environ['STATE_DIR']);k=os.urandom(32)
(p/'model-key.bin').write_bytes(k)
(p/'model-key.json').write_text(json.dumps({'kty':'oct','k':base64.urlsafe_b64encode(k).decode().rstrip('=')}))
(p/'luks-passphrase').write_text(os.urandom(32).hex())
PY
fi
test -s "$STATE_DIR/model-key.json"
test -s "$STATE_DIR/luks-passphrase"
python3 - <<'PY'
import os,pathlib,base64,json,re
p=pathlib.Path(os.environ['STATE_DIR']);j=json.loads((p/'model-key.json').read_text())
assert j['kty']=='oct'
assert base64.urlsafe_b64decode(j['k']+'='*((-len(j['k']))%4)) == (p/'model-key.bin').read_bytes()
assert len((p/'model-key.bin').read_bytes())==32
assert re.fullmatch('[0-9a-f]{64}',(p/'luks-passphrase').read_text())
PY
# Do not depend on the workstation's OpenSSL configuration for CA extensions.
# Keeping key creation separate permits explicit certificate reissuance without
# changing the TLS private keys, model key or LUKS passphrase.
cat > "$STATE_DIR/chat-ca.cnf" <<'EOF'
[req]
distinguished_name=dn
[dn]
[v3_ca]
basicConstraints=critical,CA:TRUE
keyUsage=critical,keyCertSign,cRLSign
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid:always
EOF
if [ ! -f "$STATE_DIR/chat-ca.key" ]; then
  openssl genrsa -out "$STATE_DIR/chat-ca.key" 3072 2>"$STATE_DIR/cert-generation.log"
fi
if [ ! -f "$STATE_DIR/chat-ca.crt" ]; then
  openssl req -x509 -new -key "$STATE_DIR/chat-ca.key" -days 365 -subj '/CN=Confidential Qwen Demo CA' \
    -config "$STATE_DIR/chat-ca.cnf" -extensions v3_ca \
    -out "$STATE_DIR/chat-ca.crt" 2>>"$STATE_DIR/cert-generation.log"
fi
if [ ! -f "$STATE_DIR/chat.key" ]; then
  openssl genrsa -out "$STATE_DIR/chat.key" 2048 2>>"$STATE_DIR/cert-generation.log"
fi
if [ ! -f "$STATE_DIR/chat.crt" ]; then
  openssl req -new -key "$STATE_DIR/chat.key" -subj '/CN=Confidential Qwen Demo' \
    -out "$STATE_DIR/chat.csr" 2>>"$STATE_DIR/cert-generation.log"
  printf 'subjectAltName=DNS:%s\nextendedKeyUsage=serverAuth\nbasicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid:always\n' "$host" > "$STATE_DIR/chat.ext"
  openssl x509 -req -in "$STATE_DIR/chat.csr" -CA "$STATE_DIR/chat-ca.crt" -CAkey "$STATE_DIR/chat-ca.key" \
    -CAcreateserial -days 90 -extfile "$STATE_DIR/chat.ext" -out "$STATE_DIR/chat.crt" 2>>"$STATE_DIR/cert-generation.log"
fi
openssl verify -x509_strict -purpose sslserver -CAfile "$STATE_DIR/chat-ca.crt" "$STATE_DIR/chat.crt"
python3 - <<'PY'
import os,ssl,pathlib
cert=ssl._ssl._test_decode_cert(str(pathlib.Path(os.environ['STATE_DIR'])/'chat.crt'))
assert ('DNS',os.environ['CHAT_HOST']) in cert['subjectAltName'], 'Certificate hostname differs; rotate explicitly'
PY
oc create namespace "$DEMO_NAMESPACE" --dry-run=client -o yaml | oc apply -f -
oc create serviceaccount guest-image-puller -n "$DEMO_NAMESPACE" --dry-run=client -o yaml | oc apply -f -
# A revocable namespace-scoped pull token avoids an undocumented 48-hour expiry.
# It is never mounted into the workload or permitted to read model/KBS Secrets.
cat <<EOF | oc apply -f -
apiVersion: v1
kind: Secret
metadata:
  name: guest-image-puller-token
  namespace: $DEMO_NAMESPACE
  annotations:
    kubernetes.io/service-account.name: guest-image-puller
type: kubernetes.io/service-account-token
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata:
  name: guest-image-puller
  namespace: $DEMO_NAMESPACE
roleRef:
  apiGroup: rbac.authorization.k8s.io
  kind: ClusterRole
  name: system:image-puller
subjects:
  - kind: ServiceAccount
    name: guest-image-puller
    namespace: $DEMO_NAMESPACE
EOF
for ((i=0; i<60; i++)); do
  oc get secret guest-image-puller-token -n "$DEMO_NAMESPACE" -o json > "$STATE_DIR/registry-token-secret.json"
  python3 -c 'import json,os,pathlib; assert json.loads((pathlib.Path(os.environ["STATE_DIR"])/"registry-token-secret.json").read_text()).get("data",{}).get("token")' 2>/dev/null && break
  sleep 2
done
python3 - <<'PY'
import base64,json,os,pathlib
p=pathlib.Path(os.environ['STATE_DIR']);source=json.loads(pathlib.Path(os.environ['REGISTRY_AUTH_FILE']).read_text())
auths={k:v for k,v in source['auths'].items() if k in ['registry.redhat.io','registry.connect.redhat.com']}
assert 'registry.redhat.io' in auths,'Red Hat registry access is required'
token=base64.b64decode(json.loads((p/'registry-token-secret.json').read_text())['data']['token']).decode()
auths['image-registry.openshift-image-registry.svc:5000']={'auth':base64.b64encode(('serviceaccount:'+token).encode()).decode()}
(p/'guest-registry.json').write_text(json.dumps({'auths':auths}))
data={k:base64.b64encode((p/v).read_bytes()).decode() for k,v in {'model-key':'model-key.bin','luks-passphrase':'luks-passphrase','tls-cert':'chat.crt','tls-key':'chat.key','registry':'guest-registry.json'}.items()}
(p/'vault-model-data.json').write_text(json.dumps(data))
PY
# Hand the key material to the CoCo owner instead of writing Vault directly.
# The request lives only in private state; the CoCo owner loads it with the
# pattern's normal secret loader into the Vault path backing the KBS resource.
mkdir -p "$STATE_DIR/platform-request"
python3 - <<'PY'
import os,pathlib,yaml
p=pathlib.Path(os.environ['STATE_DIR'])
files={'model-key':'model-key.bin','luks-passphrase':'luks-passphrase','tls-cert':'chat.crt','tls-key':'chat.key','registry':'guest-registry.json'}
fields=[{'name':k,'path':str(p/v),'base64':True} for k,v in files.items()]
request={'version':'2.0','secrets':[{'name':'rhoaiQwen','vaultPrefixes':['hub'],'fields':fields}]}
(p/'platform-request'/'values-secret-rhoai-qwen.yaml').write_text(yaml.safe_dump(request,sort_keys=False))
PY
find "$STATE_DIR" -type d -exec chmod 700 {} +
find "$STATE_DIR" -type f -exec chmod 600 {} +
echo "Private key-load request: $STATE_DIR/platform-request/values-secret-rhoai-qwen.yaml"
echo 'Hand it to the CoCo owner through a private channel; never commit it.'
echo 'The CoCo owner must refuse to replace existing model-key/luks-passphrase values (no implicit rotation).'
