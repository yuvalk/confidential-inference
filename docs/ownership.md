# Ownership map

Two deployments share one OpenShift cluster:

| | CoCo (platform) | Inference (this repository) |
|---|---|---|
| Source | `validatedpatterns/coco-pattern` at a pinned commit (`baseline/pins.yaml`) | `yuvalk/confidential-inference` at a pinned commit |
| Delivered by | The VP Operator `Pattern` (one per cluster; the admission webhook rejects a second Pattern) | One Argo CD `Application` + `AppProject`, started manually after the readiness check |
| Argo CD | The ClusterGroup Application `<pattern>-<clusterGroup>` and its children in `vp-gitops` | `coco-inference` in the same Argo CD instance, restricted by its own AppProject |
| Versioning | The Pattern `gitSpec.targetRevision` | The Application `targetRevision` (`make set-revision`) |

Neither deployment renders an object that the other one renders. `make compare` checks this
on the rendered profiles: "Objects rendered by both a CoCo Application and the Inference
Application: **none**" (`docs/evidence/local/rendered-diff.md`).

## CoCo owns

The Inference repository never installs, configures, patches or deletes any of these:

| Area | Objects (examples) |
|---|---|
| Node discovery | NFD operator and rules (`feature.node.kubernetes.io/runtime.kata`, `amd.feature.node.kubernetes.io/snp`, `nvidia.com/gpu.present`) |
| OSC / Kata runtime | OSC subscription, `KataConfig`, the `kata-cc*` RuntimeClasses, peer-pods/MachineConfigs, sandbox policies (Kyverno initdata injection, pinned image policy) |
| GPU infrastructure | GPU operator subscription, `ClusterPolicy`, CC Manager, passthrough (`nvidia.com/pgpu`) |
| Shared storage | LVMS/ODF subscriptions, `LVMCluster`, StorageClasses |
| Trustee / KBS | Trustee operator, `KbsConfig`, KBS Route, attestation and resource policies, RVPS reference values, firmware reference values, `imperative/initdata` |
| Secrets | Vault, External Secrets Operator, `ClusterSecretStore vault-backend`, every ExternalSecret that feeds KBS |
| GitOps | The VP Operator, the Argo CD instance, the CoCo Pattern and ClusterGroup |

All existing CoCo subscriptions stay in `clusterGroup.subscriptions` with their current owner.

## Inference owns

Everything below is rendered by `charts/coco-inference` and can be removed with the Application:

| Area | Objects | Chart |
|---|---|---|
| Namespaces | `rhoai-confidential-qwen`, `rhoai-model-publisher` (retained on removal by default) | umbrella |
| Readiness gate | `coco-inference-prerequisites` SA, read-only ClusterRole/Binding (name-scoped `get`), Sync hook Job at wave -40 | umbrella |
| RHOAI/KServe integration | **managed** mode: `redhat-ods-operator` Namespace, OperatorGroup, Subscription (Manual InstallPlan, approved by a guarded hook), `DataScienceCluster`; **existing** mode: none of these, only a check that a compatible RHOAI is installed and KServe is Ready | `rhoai-serving` |
| Model preparation | Publisher Deployment/Service/Job that serves only JWE ciphertext of a pinned Qwen revision | `model-publisher` |
| Serving workload | `LLMInferenceServiceConfig`, `LLMInferenceService`, chat ConfigMaps, Service and passthrough Route | `confidential-qwen` |
| Application storage claims | The raw-block RWOP PVC that the OSC helper opens with LUKS inside the guest (`Delete=false`) | `confidential-qwen` |
| Chat endpoint | HTTPS server inside the confidential pod on `:8443`, passthrough Route | `confidential-qwen` |

Only one serving controller exists on the cluster at a time. The preflight fails
`serving.managed-no-existing` if managed mode would install RHOAI next to an existing
installation. It fails `serving.no-upstream-kserve` if upstream KServe is present. Use
`rhoai-serving.mode=existing` to reuse a compatible installation (`existing.allowedCSVs`).

The RHOAI InstallPlan is never approved by CoCo. The VP auto-approver only approves CSVs
listed in the CoCo `clusterGroup.subscriptions` (rhvp.cluster_utils@629928e), so it cannot
pick up the Inference RHOAI plan.

## Shared inputs

These values cross the boundary. The owner who supplies a value is the only one who changes
it. The preflight check that verifies each value is listed next to it.

| Input | Supplied by | Consumed by | Where it lives | Preflight check |
|---|---|---|---|---|
| Runtime class (`kata-cc-nvidia-gpu`) | CoCo | Inference workload | CoCo site values; `site.yaml coco.runtimeClass`; `confidential-qwen.runtimeClassName` | `runtime.runtimeclass`, `runtime.kataconfig`, `runtime.node-rollout` |
| Hardware profile (`amd-snp-gpu`), node labels, GPU resource | CoCo | Inference workload | CoCo `values-coco-site.yaml`; `site.yaml coco.nodeLabels/gpuResource` | `node.labels`, `node.gpu-allocatable`, `node.gpu-free` |
| Storage class (`lvms-vg1`) | CoCo | Inference PVCs | CoCo storage chart; Inference site values | `storage.<class>`, `storage.block-rwop` |
| KBS endpoint | CoCo | Inference initdata (`kbs_url`) | KBS Route in `trustee-operator-system` | `trustee.kbs-endpoint`, `trustee.kbs-url-drift` |
| Base initdata | CoCo | `measure.sh` (derives the workload initdata) | `imperative/initdata` ConfigMap | `trustee.base-initdata` |
| Firmware reference values (public) | CoCo | `measure.sh` | `firmware-reference-values` Secret, copied by the CoCo owner as `STATE_DIR/firmware-reference.json` | - (offline input) |
| Model KBS secret resource name (`rhoai-qwen-secrets`) | Agreed by both; **published by CoCo** | Inference initdata and CDH paths | `KbsConfig.spec.kbsSecretResources` | `trustee.secret-resource` |
| Model key, LUKS passphrase, TLS key/cert, guest pull credential | Generated by the Inference administrator (`enroll.sh`), **loaded by CoCo** into Vault | KBS → guest only | Private `values-secret` handed over out of band; never in Git | `trustee.secret-resource` (presence only, never values) |
| Workload key-release binding (launch measurement + initdata digest) | Computed by Inference (`measure.sh`), **reviewed and applied by CoCo** | Trustee resource policy | `platform-request/trustee-binding.yaml` → CoCo Trustee values | `trustee.workload-binding` |
| Workload initdata reference | Computed by Inference, **applied by CoCo** | RVPS | `platform-request/initdata-reference.yaml` → CoCo | `trustee.workload-initdata`, `trustee.rvps` |
| Image allow-list entries for Qwen images | Inference proposes digests, **CoCo applies** | Guest image policy (`securityPolicyFlavour: pinned`) | CoCo sandbox-policies values | - (decision, see `platform-decisions.md`) |
| Argo CD namespace | CoCo / VP Operator | Inference Application | `vp-gitops` (or legacy `openshift-gitops`) | `coco.argocd-namespace` |

Model-specific key and policy changes always go through the CoCo owner as a reviewed
request. The Inference repository has no write access path to Trustee, Vault or ESO, and its
AppProject only allows Inference namespaces as destinations.

## What the Inference AppProject allows

`scripts/lifecycle.py render-app` generates the AppProject:

- `sourceRepos`: this repository only.
- Destinations: the two Inference namespaces, plus `redhat-ods-operator` in managed mode.
- Cluster-scoped kinds: `Namespace`, `ClusterRole`, `ClusterRoleBinding`, plus `DataScienceCluster` in managed mode.
- Namespaced kinds: an explicit list (no wildcard).

Cluster RBAC must carry the `coco-inference-` name prefix. `make prune-preview` stops if it
would remove anything outside this boundary.
