# Confidential Inference as a separate Validated Pattern (pilot)

This repository runs the RHOAI confidential Qwen demo **next to** a stock CoCo Validated
Pattern, without changing CoCo:

- CoCo is installed by the VP Operator as the one `Pattern` on the cluster. It owns nodes,
  Kata/OSC, GPU, storage, Trustee/KBS, Vault and ESO.
- Inference is one separately versioned Argo CD `Application` pinned to a commit of this
  repository. It owns the RHOAI/KServe integration, model publishing, the confidential serving
  workload, its storage claims and the chat endpoint.
- A read-only readiness check runs first. It stops with the missing prerequisite and a retry
  command before anything is applied.

Inference can be updated, rolled back, removed and reinstalled while CoCo keeps working.
`make compare-baseline` and `make coco-smoke` check this after every step.

> **Status:** local checks only. No cluster test has been run yet. Nothing here is
> E2E-qualified (see [`docs/test-plan.md`](docs/test-plan.md)).

## Documents

| Document | Contents |
|---|---|
| [docs/ownership.md](docs/ownership.md) | Who owns what, the shared inputs and who supplies each one |
| [docs/runbook.md](docs/runbook.md) | Exact install, prepare, verify, update/rollback and remove/reinstall steps |
| [docs/test-plan.md](docs/test-plan.md) | Cluster cases A1–C2: expected, observed, status, evidence |
| [docs/platform-decisions.md](docs/platform-decisions.md) | CoCo changes that need the platform owner's decision (D1–D7) |
| [docs/baseline.md](docs/baseline.md) | Pinned revisions and the fork-vs-upstream classification |
| [docs/local-checks.md](docs/local-checks.md) | Rendered diff and preflight results (LOCAL CHECK) |
| [platform-requests/](platform-requests/) | Proposed Trustee patch and CoCo site values, for CoCo review |

## Layout

```
charts/coco-inference/          umbrella chart (the only thing Argo CD deploys)
  charts/rhoai-serving/         RHOAI 3.6 EA2: managed install or reuse of an existing one
  charts/model-publisher/       encrypts the pinned Qwen revision, serves only JWE ciphertext
  charts/confidential-qwen/     LLMInferenceService in a Kata SNP+GPU pod, LUKS volume, chat
sites/example-snp-gpu/          site profile (site.yaml: tooling inputs; values.yaml: chart values)
scripts/preflight.py            readiness check (read-only; --snapshot / --capture)
scripts/lifecycle.py            install, set-revision, baseline/compare, prune-preview, remove
scripts/prepare/                trusted preparation: reference, enroll, measure, publish, verify
scripts/render_compare.py       render both profiles the way the VP Operator does, diff them
scripts/classify_fork.py        classify the reference fork's changes
compare/                        CoCo site values and render-only inputs for the comparison
baseline/                       pins and the fork classification
platform-requests/              proposed CoCo/Trustee changes (not applied by Inference)
build/storage-initializer/      RHOAI initializer derivative (KServe PR 6219)
policies/                       guest agent policy
```

## Quick start (local, no cluster)

```bash
export HELM=/path/to/helm-v3 OPA=/path/to/opa
make test lint            # unit, chart, policy tests; helm lint
make local-checks         # preflight against synthetic snapshots
make compare              # rendered diff (fetches the pinned sources)
```

For the cluster procedure, see [docs/runbook.md](docs/runbook.md).

## Rules

- Never commit credentials, keys, signed approvals or lab state. `STATE_DIR`
  (`.private/`) is git-ignored.
- Pin everything to full commit SHAs or digests. Use Helm 3.
- Never install a second copy of a shared operator. Never stop existing inference.
