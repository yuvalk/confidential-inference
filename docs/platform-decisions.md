# Platform changes that need a decision

Stock CoCo at `9ae4c85` runs the platform side of the demo. The gaps below came from
`baseline/fork-classification.csv` (fork changes classified `platform`) and from
`make compare` (class `platform-gap`). For each gap this page proposes the smallest change.
**None of them is applied to CoCo by this repository.** They need review by the CoCo owner
(Chris Butler) before the cluster tests that depend on them (B1, B2) can pass.

| ID | Gap in stock CoCo | Needed for | Smallest proposed change | Status |
|---|---|---|---|---|
| D1 | RVPS takes `init_data` reference values only from `imperative/initdata` and `debug-initdata`, so a workload-specific initdata cannot be enrolled | B1 (key release to the approved guest) | Trustee chart: append the `initData` digests from `kbs.resourcePolicy.confidentialGuestBindings` to the RVPS `init_data` list (part of the patch below) | Needs decision |
| D2 | The stock resource policy only checks the generic EAR trust vector, so **any** affirming guest can fetch any resource, including the model key | B1, B2 (KBS denial for an unapproved measurement) | Trustee chart: an optional `kbs.resourcePolicy.confidentialGuestBindings` map. A bound resource is released only for the exact SNP launch measurement and `init_data`, with debug/migration off and GPU evidence. Empty by default, so the default render is identical to stock | Needs decision |
| D3 | `dynamic-eso.yaml` has no `decodingStrategy`, but the model resource values are binary and stored Base64-encoded | B1 | **A**: one line in `dynamic-eso.yaml` (a per-resource `decodingStrategy`, default `None`). **B**, no chart change: a CoCo-site `extraObjects` ExternalSecret with `decodingStrategy: Base64` plus `kbs.extraSecrets: [rhoai-qwen-secrets]` | Needs decision (B works today) |
| D4 | Large confidential image pulls exceed the default CRI-O/kubelet runtime timeouts (fork-only MachineConfig/KubeletConfig in the nvidia-gpu chart) | B1 on first pull | `nvidia-gpu` chart: optional `runtimeTimeouts` values, off by default. Alternatively, pre-pull or use smaller images | Needs decision; verify on the cluster |
| D5 | The in-cluster initializer build needs image registry storage (`internal-registry` app in the fork) | Optional | None if `INITIALIZER_IMAGE` is a reviewed digest built elsewhere (`scripts/prepare/build-initializer.sh`). Otherwise the cluster administrator enables registry storage | Avoidable |
| D6 | The CC Manager in the fork's `ClusterPolicy` sets an `OPERATOR_NAMESPACE` env | GPU CC mode on the fork's hardware | `nvidia-gpu` chart value, if the cluster tests show it is still required with GPU operator v26.3.0 | Verify on the cluster |
| D7 | The fork's `LVMCluster` template accepts a `deviceSelector` | Sites with more than one disk | CoCo storage chart value (site configuration) | Site configuration |

Patch and tests for D1 and D2:
[`platform-requests/trustee/trustee-0.12.0-workload-binding.patch`](../platform-requests/trustee/trustee-0.12.0-workload-binding.patch)
(78 lines) and `tests/policy/binding_policy_test.rego`. `tests/policy/check.sh` checks three
things: the patched chart renders byte-identical to stock 0.12.0 when no binding is set, a
binding enrols its initdata in RVPS, and the policy releases the key only to the approved
guest. The OPA tests deny a wrong measurement, a wrong initdata, missing GPU evidence and a
non-affirming guest, and leave unbound resources unchanged for other affirming guests
(LOCAL CHECK).

## Other platform inputs (CoCo site configuration, no chart change)

| Topic | Finding | Proposed handling |
|---|---|---|
| GPU apps disabled upstream | Upstream `values-baremetal.yaml` comments out the gpu-operator subscription and the `nvidia-gpu` Application | Enable both in the CoCo site values for `amd-snp-gpu` (`compare/coco-site/values-coco-site.yaml`) |
| Pinned image policy | Upstream default `securityPolicyFlavour: pinned` is default-deny. The Qwen serving, initializer, helper and chat images must be allow-listed (`scripts/gen-pinned-policy.py`) | Inference proposes the digests and CoCo regenerates the policy. Without this, B1 fails, which is also the B2 "guest policy rejects an unapproved image" expectation |
| Runtime class | The reference uses `kata-cc-nvidia-gpu`, the upstream default is `kata-cc` | CoCo site value `global.coco.runtimeClassName`; Inference only reads the class name |
| Auto-approve | Upstream `autoApproveManualInstallPlans: true` (the reference set false) | Safe for Inference: it approves only CSVs in CoCo `clusterGroup.subscriptions`, never the RHOAI plan |
| Smoke tests | Upstream sample apps (`hello-openshift`, `kbs-access-curl`, ...) are kept | Used as CoCo smoke and denial tests (`make coco-smoke`). That they run on the confidential runtime is an assumption to confirm on the cluster |

## Deferred (not part of the pilot)

S3/ODF object storage distribution (the pilot uses HTTP), other Trustee modes and hardware
profiles, gateway TLS, VP Operator or Argo CD changes (the single-Pattern webhook stays
enabled), native two-Pattern composition, chart publication, and the upgrade matrix.
