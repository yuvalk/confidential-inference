#!/usr/bin/env bash
# CoCo platform smoke test (read-only): a known-good confidential workload and
# an attested KBS resource fetch, using the stock CoCo sample Applications.
# Prints only a digest of the fetched test resource, never its value.
set -euo pipefail
OC=${OC:-oc}
fail() { echo "COCO_SMOKE_FAIL: $*" >&2; exit 1; }
"$OC" get deployment secure -n hello-openshift -o jsonpath='{.status.availableReplicas}' | grep -qx '[1-9][0-9]*' \
  || fail 'hello-openshift/secure is not available'
runtime=$("$OC" get pods -n hello-openshift -l app=secure -o jsonpath='{.items[0].spec.runtimeClassName}' 2>/dev/null || true)
[[ $runtime == kata* ]] || fail "hello-openshift/secure runs with runtime class '${runtime:-none}', expected kata*"
echo "COCO_SMOKE_WORKLOAD_PASS hello-openshift/secure runtimeClass=$runtime"
"$OC" get deployment kbs-access-curl -n kbs-access -o jsonpath='{.status.availableReplicas}' | grep -qx '[1-9][0-9]*' \
  || fail 'kbs-access/kbs-access-curl is not available (attested fetch failed or pending)'
host=$("$OC" get route kbs-access-curl -n kbs-access -o jsonpath='{.spec.host}')
digest=$(curl --fail --silent --show-error --insecure --max-time 30 "http://$host/secret.txt" | tee >(wc -c > /tmp/.coco-smoke-len.$$) | sha256sum | cut -c1-16)
length=$(cat /tmp/.coco-smoke-len.$$; rm -f /tmp/.coco-smoke-len.$$)
[ "${length:-0}" -gt 0 ] || fail 'KBS test resource fetched inside the guest is empty'
echo "COCO_SMOKE_KBS_PASS kbs-access-curl fetched kbsres1/key3 (bytes=$length sha256-prefix=$digest)"
