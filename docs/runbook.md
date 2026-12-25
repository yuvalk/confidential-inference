# Runbook: install, update, roll back, remove and reinstall

This is the repeatable procedure for the pilot. Steps marked **CoCo owner** run in the
platform owner's context. Steps marked **Inference** use only this repository and the
`coco-inference` Argo CD Application. Every cluster step that can change state prints what it
will do first and stops on a missing prerequisite.

The procedure has not been run on a cluster yet. See `test-plan.md` for the status of each case.

## 0. Workstation

```bash
git clone https://github.com/yuvalk/confidential-inference.git && cd confidential-inference
python3 -m pip install -r requirements.txt   # PyYAML, osc-veritas (reference.sh only)
# Helm 3 (v3.22.2 is pinned in baseline/pins.yaml; Helm 4 is refused) and OPA v1.23.3
export HELM=/path/to/helm3 OPA=/path/to/opa
make test lint                               # local checks, no cluster
```

Cluster steps need `oc` logged in to the target cluster. Copy the example site for a real
cluster (`cp -r sites/example-snp-gpu sites/<site>`) and pass `SITE=sites/<site>`.
Private state (keys, platform requests, evidence) is written to `STATE_DIR`, which defaults
to `.private/<site>` and is git-ignored. Never commit it.

## 1. CoCo owner: install stock CoCo

1. Make a CoCo site branch: upstream `validatedpatterns/coco-pattern` at
   `9ae4c85d51dc6c65b8ce83d2650ae65a14ea7449` plus one file,
   `sites/pilot/values-coco-site.yaml`, copied from `compare/coco-site/values-coco-site.yaml`
   in this repository. That file changes only values that stock CoCo exposes. It sets
   `baremetal`, `amd-snp-gpu`, enables the GPU operator subscription and the `nvidia-gpu`
   Application, and restates the Trustee inputs. There are no chart or template edits.
2. Install it the stock way (`./pattern.sh make install` with the CoCo `values-secret`), with
   `extraValueFiles: [/sites/pilot/values-coco-site.yaml]` on the Pattern. The VP Operator
   creates the one `Pattern` on the cluster.
3. Record the versions and save the baseline:

   ```bash
   oc get csv -A -o custom-columns=NS:.metadata.namespace,NAME:.metadata.name,PHASE:.status.phase | grep -Ei 'patterns|gitops|sandboxed|trustee|gpu|nfd|lvms|external-secrets'
   oc get argocd -A -o jsonpath='{range .items[*]}{.metadata.namespace}{" "}{.status.version}{"\n"}{end}'
   make baseline SITE=sites/<site>          # CoCo app revision/sync/health/resources
   make coco-smoke                          # known-good confidential pod + attested KBS fetch
   ```

## 2. Readiness check (before CoCo, and again before Inference)

```bash
make preflight SITE=sites/<site> CAPTURE=1
```

The check is read-only (`get`, `whoami`, `version`; it never reads Secrets). Every
prerequisite gets one line, with PASS / MISSING / WARN and the fix:

| Group | Checks |
|---|---|
| APIs | Argo CD Application/AppProject, Pattern, OLM, KataConfig, KbsConfig, ExternalSecret/ClusterSecretStore, ClusterPolicy |
| CoCo | The Pattern exists, the Argo CD namespace, each `coco.requiredApplications` entry Synced+Healthy |
| Runtime class | RuntimeClass, KataConfig installed, no MachineConfigPool still updating |
| Node labels | One schedulable node with all `coco.nodeLabels`, allocatable and free `nvidia.com/pgpu` (reports current consumers) |
| Storage class | Each class used by Inference; raw-block RWOP support (WARN) |
| Trustee/KBS inputs | KbsConfig, KBS endpoint, base initdata, ClusterSecretStore, RVPS; when the workload is enabled: secret resource published, workload binding, workload initdata enrolled, KBS URL in the initdata matches the live route |
| Serving | No upstream KServe; managed mode: no existing RHOAI; existing mode: allowed CSV Succeeded, one DSC with KServe Managed+Ready, serving APIs |
| Ownership | No other Application already deploys `charts/coco-inference`; Inference namespaces not owned by someone else |

Exit 0 means ready. Exit 1 means a prerequisite is missing: nothing was applied, and the
output ends with `Nothing was applied. Fix the input, then rerun: make preflight SITE=...`.
Exit 2 means the environment is wrong (no `oc` or no login). On a cluster without CoCo this
is test case A1 (see `docs/evidence/local/preflight-before-coco.txt` for the local version).

## 3. Inference: stage 1, serving and publisher (no keys)

1. Pin the revision in `sites/<site>/site.yaml` to a full commit SHA of this repository
   (`source.targetRevision`). Branch names are refused.
2. Choose the serving mode in `sites/<site>/values.yaml`: `rhoai-serving.mode: managed`
   installs RHOAI 3.6 EA2 with a Manual InstallPlan, or `existing` reuses a compatible
   installation. Keep `confidential-qwen.enabled: false`.
3. Start the Application:

   ```bash
   make install-dry-run SITE=sites/<site>   # preflight + server-side dry run, no change
   make install SITE=sites/<site>           # preflight, then apply AppProject + Application
   ```

   The order inside the Application comes from sync waves: namespaces (-50), readiness RBAC
   (-45), in-cluster readiness Job (-40), then RHOAI (-30..20), publisher (30) and workload
   (40). Between the CoCo and Inference Applications there is no wave offset. The gate is the
   preflight, plus the in-cluster readiness Job, which runs again on every sync.

## 4. Inference administrator: prepare model-specific inputs

These steps run on a trusted workstation. Keys stay in `STATE_DIR`.

```bash
export SITE=sites/<site> STATE_DIR=$PWD/.private/<site>
scripts/prepare/reference.sh       # GPU guest launch reference from release artifacts (REGISTRY_AUTH_FILE)
scripts/prepare/enroll.sh          # model/LUKS/TLS keys + guest pull credential -> platform-request/values-secret-rhoai-qwen.yaml
scripts/prepare/publish-key.sh     # publisher's private JWK Secret; then set model-publisher.publish=true
scripts/prepare/build-initializer.sh   # or INITIALIZER_IMAGE=<reviewed @sha256 digest>
# Ask the CoCo owner for STATE_DIR/firmware-reference.json (public reference values), then:
scripts/prepare/measure.sh         # workload initdata + platform-request/{trustee-binding,initdata-reference}.yaml
```

Hand-off to the **CoCo owner**, through a private channel for the secret file:

| File | What the CoCo owner does |
|---|---|
| `platform-request/values-secret-rhoai-qwen.yaml` | Loads it into Vault and publishes the KBS resource `rhoai-qwen-secrets` (D3). Refuses to overwrite existing values: no implicit rotation |
| `platform-request/trustee-binding.yaml` | Reviews it, then adds it to the CoCo Trustee values (D2) |
| `platform-request/initdata-reference.yaml` | Enrols it in RVPS (D1) |
| Image digests (`measure.sh` output) | Adds them to the pinned image policy |

`measure.sh` also writes `sites/<site>/values-generated.yaml`. It holds only public digests
and the initdata, no secrets. Add it to `source.valueFiles`, set
`confidential-qwen.enabled: true`, and commit.

## 5. Inference: stage 2, confidential workload

```bash
make preflight SITE=sites/<site> CAPTURE=1     # now also checks the secret resource, binding, initdata, KBS URL
make set-revision SITE=sites/<site> REVISION=<new sha>
make verify                                    # one confidential pod, initializer exit 0, real chat over verified TLS
make compare-baseline SITE=sites/<site>        # CoCo apps unchanged
make coco-smoke
```

## 6. Update and roll back (C1)

```bash
make set-revision SITE=sites/<site> REVISION=<sha N+1>   # patches only the Application targetRevision
make verify && make compare-baseline SITE=sites/<site>
make set-revision SITE=sites/<site> REVISION=<sha N>     # roll back the same way
make verify && make compare-baseline SITE=sites/<site>
```

`set-revision` refuses branch names and never touches the CoCo Pattern. A rollback that
crosses a change to the attested identity (images, initdata) also needs the CoCo binding for
that revision. Keep both bindings during the rollback window.

## 7. Remove and reinstall (C2)

```bash
make prune-preview SITE=sites/<site>            # DELETE / RETAIN / PLATFORM / DATA per object
make remove SITE=sites/<site>                   # shows the same preview, then stops
make remove SITE=sites/<site> CONFIRM=yes       # deletes only the Application and AppProject
make compare-baseline SITE=sites/<site> && make coco-smoke
make install SITE=sites/<site>                  # reinstall from the same pinned revision
make verify
```

The preview stops (exit 1) if anything would delete a non-Inference namespace, cluster RBAC
without the `coco-inference-` prefix, an unexpected cluster-scoped kind, or data without
`Delete=false`. With the defaults these are retained:

- the Inference namespaces and the encrypted PVC (`retainData: true`);
- the RHOAI Subscription, OperatorGroup and DSC (`rhoai-serving.retainOnRemoval: true`),
  so a reinstall reuses the same controller instead of creating a second one.

CoCo objects never show up in the preview because the Inference Application never rendered them.

**Full purge (manual, explicit).** Use this only for a blank-volume test or to retire the site:

```bash
oc delete llminferenceservice --all -n rhoai-confidential-qwen --wait
oc delete namespace rhoai-confidential-qwen rhoai-model-publisher
# Managed mode only, and only if nothing else uses RHOAI:
oc delete datasciencecluster default-dsc
oc delete subscription rhods-operator -n redhat-ods-operator
oc delete csv -n redhat-ods-operator -l operators.coreos.com/rhods-operator.redhat-ods-operator
```

Removing the model key and binding from Trustee/Vault is a request to the CoCo owner.

## Troubleshooting

| Symptom | Where to look |
|---|---|
| The Application stays OutOfSync at wave -40 | `oc logs -n rhoai-confidential-qwen job/coco-inference-prerequisites`. It prints the same check ids as `make preflight` |
| RHOAI InstallPlan not approved | `oc logs -n redhat-ods-operator job/rhoai-dependency-operator`. Only the pinned CSV is approved |
| Pod stuck in `CreateContainerError` with `Get resource failed` | KBS denied the key. Check the binding (D2), the RVPS initdata (D1) and `trustee.kbs-url-drift` |
| Pod rejected before start | Guest image policy: the image digest is not in the pinned allow-list |
