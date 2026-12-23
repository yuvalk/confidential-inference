# Cluster test plan and record

One row per test. **Observed** and **Evidence** are filled in from a real cluster run only.
Local checks never count as a pass here; they are listed separately in `local-checks.md`.
Evidence links point to sanitized files: no keys, tokens, KBS resource values or lab
hostnames.

Status values: **Not run** (waiting for a cluster), **Pass**, **Fail**, **Blocked** (named
hardware or a platform decision is unavailable).

Preconditions for every hardware case:

- An isolated namespace (the Inference namespaces are dedicated to this pilot).
- A free confidential GPU: the preflight `node.gpu-free` check reports any existing consumer.
  Existing inference is never stopped automatically. If no GPU is free, mark the case Blocked.
- A deployment is labelled **E2E-qualified** only when one run includes a fresh blank-volume
  test (B1 after a full purge), attestation, real inference (B1) and fresh-VM persistence
  evidence (B3).

Environment record (fill in per run): OpenShift version, VP Operator CSV, Argo CD version,
OSC, Trustee, GPU operator and RHOAI CSVs, CoCo commit, Inference commit, hardware profile.
`make preflight CAPTURE=1` saves most of these (`record.versions`).

| ID | Test | Steps | Expected | Observed | Status | Evidence |
|---|---|---|---|---|---|---|
| A1 | Preflight before CoCo is ready | `make preflight` on a cluster without the CoCo Pattern; `make install` | Exit 1; every missing API, Application, runtime class, node label, storage class and Trustee/KBS input listed with a fix; installer stops before any create/apply | | Not run | |
| A2 | CoCo alone, with baseline | Install stock CoCo (`runbook.md` §1); `make baseline`; `make coco-smoke` | All required CoCo apps Synced/Healthy; confidential smoke pod runs on kata; attested KBS fetch returns the test resource (digest only) | | Not run | |
| A3 | Inference on top | `make preflight` (exit 0); `make install` stage 1; `make compare-baseline`; `make coco-smoke` | Inference Application Synced/Healthy; one serving controller; CoCo baseline unchanged (revision, sync, health, resource set); smoke still passes | | Not run | |
| B1 | Approved workload | Stage 2 after platform requests D1–D3 and the image allow-list; full purge first for the blank-volume run; `make verify` | CPU (SNP) and GPU attestation affirming; KBS releases `rhoai-qwen-secrets`; initializer decrypts the JWE model onto the LUKS volume (exit 0); real chat completion over verified TLS | | Blocked (needs D1–D3 decisions, SNP+GPU host) | |
| B2a | KBS withholds the key for an unapproved measurement | Start a copy of the approved pod with a modified initdata (different digest), no PVC | Pod never starts the server; Trustee log shows the unapproved `init_data` digest, `PolicyDeny`, HTTP 401 on `rhoai-qwen-secrets` | | Blocked (needs D2) | |
| B2b | Guest policy rejects an unapproved image | Start a pod with an image digest that is not in the pinned allow-list | The guest agent refuses the image pull or creation (policy denial); no KBS request for the model key | | Not run | |
| B3 | Fresh guest | Record the marker file and boot ID; delete the pod; wait for a new confidential VM | The marker persists on the encrypted volume; new `/proc/sys/kernel/random/boot_id`; the model is not downloaded again | | Not run | |
| C1 | Update and roll back | `make set-revision` N→N+1, `make verify`, then back to N | Only the Inference Application changes; each revision verifies; CoCo baseline unchanged throughout | | Not run | |
| C2 | Remove and reinstall with a prune preview | `make prune-preview`; `make remove CONFIRM=yes`; `make compare-baseline`; `make coco-smoke`; `make install`; `make verify` | Preview lists only Inference objects (DELETE/RETAIN), with no PLATFORM/DATA rows; CoCo unchanged and smoke passes after removal; reinstall verifies and reuses the retained volume and controller | | Not run | |

## Reported separately: native two-Pattern support

This is not a pilot test case. The VP Operator admission webhook (patterns-operator
`d3e0a94`, `api/v1alpha1/pattern_webhook.go#L53-L71`) rejects a second `Pattern` on the
cluster. The pilot therefore delivers Inference as a plain Argo CD Application and leaves the
webhook enabled.

| Question | Finding | Status |
|---|---|---|
| Can a second Pattern be created next to CoCo? | Rejected by the webhook (source reading; confirm on the cluster by attempting `oc create` with `--dry-run=server`) | Not run |
| Change needed for native support | VP Operator change (deferred; out of scope) | Deferred |
