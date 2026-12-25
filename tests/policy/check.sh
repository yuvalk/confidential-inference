#!/usr/bin/env bash
# Policy checks (local): measured guest policy, the reference fork's Trustee
# policy, and the proposed default-off Trustee chart patch (decisions D1/D2).
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
HELM=${HELM:-helm}
OPA=${OPA:-opa}
command -v "$OPA" >/dev/null || { echo "OPA is required (set OPA=/path/to/opa)" >&2; exit 2; }
[[ $("$HELM" version --short) == v3.* ]] || { echo 'Helm 3 is required (set HELM)' >&2; exit 2; }
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT

sed 's/__PROFILE__/data.test_profile/' "$ROOT/policies/rhoai-guest.rego.in" > "$scratch/guest.rego"
"$OPA" check "$scratch/guest.rego"
"$OPA" test "$scratch/guest.rego" "$ROOT/tests/policy/guest_policy_test.rego"
"$OPA" test "$ROOT/platform-requests/trustee/reference-fork-resource-policy.rego" "$ROOT/tests/policy/reference/fork_trustee_policy_test.rego"

chart="$ROOT/.cache/charts/trustee-0.12.0"
if [ ! -f "$chart/trustee/Chart.yaml" ]; then
  mkdir -p "$chart"
  "$HELM" pull trustee --repo https://charts.validatedpatterns.io --version 0.12.0 --untar --untardir "$chart"
fi
cp -r "$chart/trustee" "$scratch/a"
cp -r "$chart/trustee" "$scratch/b"
patch -s -p1 -d "$scratch/b" < "$ROOT/platform-requests/trustee/trustee-0.12.0-workload-binding.patch"
common=(--set global.coco.secured=true --set global.secretStore.backend=vault -n trustee-operator-system)
"$HELM" template t "$scratch/a" "${common[@]}" > "$scratch/stock.yaml"
"$HELM" template t "$scratch/b" "${common[@]}" > "$scratch/default.yaml"
cmp -s "$scratch/stock.yaml" "$scratch/default.yaml" || { echo 'Patched chart changes the default render' >&2; exit 1; }
echo 'Proposed Trustee patch: default render identical to stock 0.12.0'
"$HELM" template t "$scratch/b" "${common[@]}" \
  --set-json 'kbs.resourcePolicy.confidentialGuestBindings={"rhoai-qwen-secrets":{"tee":"snp","launchMeasurement":"aa","initData":"bb"}}' > "$scratch/bound.yaml"
python3 - "$scratch" <<'PY'
import sys, yaml, pathlib
s = pathlib.Path(sys.argv[1])
docs = [d for d in yaml.safe_load_all((s / 'bound.yaml').read_text()) if d]
policy = next(d for d in docs if d['kind'] == 'ConfigMap' and d['metadata']['name'] == 'resource-policy')
(s / 'bound.rego').write_text(policy['data']['resource-policy.rego'])
rvps = next(d for d in docs if d['kind'] == 'Policy' and d['metadata']['name'] == 'rvps-policy')
raw = rvps['spec']['policy-templates'][0]['objectDefinition']['spec']['object-templates-raw']
assert '$debugRawHashPadded "bb")' in raw, 'bound initdata digest not enrolled in RVPS'
print('Proposed Trustee patch: bound initdata enrolled as an init_data reference')
PY
"$OPA" test "$scratch/bound.rego" "$ROOT/tests/policy/binding_policy_test.rego" -v
