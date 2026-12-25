# Platform changes that need a decision

Stock CoCo at `9ae4c85` runs the platform side of the demo. The gaps below come from
`baseline/fork-classification.csv` (fork changes classified `platform`) and from
`make compare` (class `platform-gap`). Each item says what the problem is, which decision
the CoCo owner (Chris Butler) needs to make, the suggested decision, and which
[cluster tests](test-plan.md) it blocks. **None of them is applied to CoCo by this
repository.**

- **D1. Approve the workload's launch configuration in Trustee**
  - *Problem:* Trustee only accepts the guest launch configuration (initdata) from the shared CoCo ConfigMaps. There is no way to add the approved inference workload's own initdata.
  - *Decision needed:* should the Trustee chart accept a workload-specific initdata value, and is the platform owner willing to carry that change?
  - *Suggested:* yes. Take the same default-off Trustee patch as D2: each workload binding also registers its initdata digest with Trustee.
  - *Blocks:* [B1: approved workload end to end](test-plan.md).
- **D2. Release the model key only to the approved guest**
  - *Problem:* with the stock policy, any guest that passes attestation can fetch any KBS resource, including the model key.
  - *Decision needed:* should a KBS resource be tied to one approved guest (exact launch measurement, initdata, debug off, GPU attested), with that binding owned by CoCo?
  - *Suggested:* yes. Add an optional `kbs.resourcePolicy.confidentialGuestBindings` setting to Trustee chart 0.12.0 (78-line patch, OPA-tested). It is empty by default, so existing deployments render identically. The CoCo site values then bind `rhoai-qwen-secrets` to the measurement that Inference submits.
  - *Blocks:* [B1: approved workload end to end](test-plan.md), [B2a: key denied to an unapproved guest](test-plan.md).
- **D3. Publish the model key material as a KBS resource**
  - *Problem:* the key material is stored Base64-encoded in Vault, but the Trustee chart's generated ExternalSecret cannot decode it.
  - *Decision needed:* fix this in the Trustee chart, or handle it in CoCo site values?
  - *Suggested:* for the pilot, site values only (no chart change). Add a CoCo-owned ExternalSecret via `clusterGroup.extraObjects` with Base64 decoding, and list the resource in `kbs.extraSecrets`. This approach is written down but not yet run, so it needs confirming on the cluster. A one-line chart option can follow upstream later.
  - *Blocks:* [B1: approved workload end to end](test-plan.md).
- **D4. Runtime timeouts for large confidential image pulls**
  - *Problem:* the reference fork raised CRI-O/kubelet timeouts because first pulls of the large serving image into the confidential VM timed out.
  - *Decision needed:* should the CoCo GPU chart get an optional timeout setting?
  - *Suggested:* not yet. Measure the first pull during [B1: approved workload end to end](test-plan.md), and propose an off-by-default value only if the timeout recurs.
- **D5. Enable the cluster image registry**
  - *Problem:* the reference built the model initializer image inside the cluster, which needs registry storage.
  - *Decision needed:* should the platform enable registry storage for this?
  - *Suggested:* no. Build the initializer elsewhere and supply its pinned digest (`INITIALIZER_IMAGE`). No platform change.
- **D6. GPU CC Manager namespace setting**
  - *Problem:* the reference fork set `OPERATOR_NAMESPACE` on the GPU CC Manager.
  - *Decision needed:* is that still required with GPU operator v26.3.0?
  - *Suggested:* no change now. Check during [A2: CoCo alone](test-plan.md), and add a chart value only if CC mode fails without it.
- **D7. LVMS disk selection**
  - *Problem:* the reference added `deviceSelector` support to the LVMS cluster template.
  - *Decision needed:* should the storage chart expose this setting?
  - *Suggested:* treat it as site configuration. It is needed only on nodes with more than one disk; add the value if the pilot hardware needs it.
- **Allow the Qwen images in the guest image policy**
  - *Problem:* the stock pinned image policy denies any image not on its allow-list, so the serving, initializer, storage-helper and chat images would be rejected.
  - *Decision needed:* will the platform owner add these image digests?
  - *Suggested:* yes. Inference supplies the digest list from `measure.sh`, and the CoCo owner reviews it and regenerates the policy. Images outside the list stay denied, which is what [B2b: unapproved image rejected](test-plan.md) checks.
  - *Blocks:* [B1: approved workload end to end](test-plan.md).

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
| Runtime class | The reference uses `kata-cc-nvidia-gpu`, the upstream default is `kata-cc` | CoCo site value `global.coco.runtimeClassName`; Inference only reads the class name |
| Auto-approve | Upstream `autoApproveManualInstallPlans: true` (the reference set false) | Safe for Inference: it approves only CSVs in CoCo `clusterGroup.subscriptions`, never the RHOAI plan |
| Smoke tests | Upstream sample apps (`hello-openshift`, `kbs-access-curl`, ...) are kept | Used as CoCo smoke and denial tests (`make coco-smoke`). That they run on the confidential runtime is an assumption to confirm on the cluster |

## Deferred (not part of the pilot)

S3/ODF object storage distribution (the pilot uses HTTP), other Trustee modes and hardware
profiles, gateway TLS, VP Operator or Argo CD changes (the single-Pattern webhook stays
enabled), native two-Pattern composition, chart publication, and the upgrade matrix.
