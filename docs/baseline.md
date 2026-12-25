# Pinned baseline and fork classification

All revisions are full commit SHAs; the machine-readable copy is
[`baseline/pins.yaml`](../baseline/pins.yaml).

| Role | Repository | Revision | Notes |
|---|---|---|---|
| CoCo platform (stock) | validatedpatterns/coco-pattern | `9ae4c85d51dc6c65b8ce83d2650ae65a14ea7449` | clustergroup 0.9.60, Trustee chart 0.12.0, OSC v1.13.1, Trustee operator v1.2.1 |
| RHOAI Qwen reference | pmatouse/coco-pattern | `1f6f2b62367feaefc7e341e4f0f33eda5d45d5fc` | `docs/rhoai/install.md`; clustergroup 0.9.58; local Trustee adapter (0.10.2 + 3 templates) |
| Existing Inference add-on | pmatouse/confidential-inference-pattern | `383fcbda68ba8c34a079268f02b3d2aca87c3c01` (branch `rhoai-confidential-qwen`) | Status document at `c59eddd`; kept unchanged for comparison |
| VP Operator (webhook check) | validatedpatterns/patterns-operator | `d3e0a94384e1d9e032bba6d50565a6fab18dfd6a` | Single-Pattern admission webhook |
| Tools | Helm v3.22.2, OPA v1.23.3 | | Helm 4 is refused by the Makefile |

The installed operator and Argo CD versions differ per cluster. They are recorded in each
cluster run (`test-plan.md`, environment record).

## Fork versus upstream

The reference fork is a single squashed commit with no shared history, so `git merge-base`
finds nothing. Its `docs/rhoai/stock-base.md` records the upstream base
`9800bf1f200a0b41545926d56908d524b17c2cb2`. `make classify` diffs the fork against that base
and classifies every changed path. Files that mix concerns (`overrides/values-rhoai.yaml`,
`values-baremetal.yaml`, `values-global.yaml`) are classified per key. Any unclassified change
fails the run.

Result ([`baseline/fork-classification.csv`](../baseline/fork-classification.csv)): 155 rows
from 142 paths, 0 unclassified.

| Class | Rows | Disposition |
|---|---|---|
| inference | 78 | Moved into this repository (charts, initializer build, guest policy, preparation scripts), or replaced by the split tooling |
| platform | 51 | Not imported. Either a proposed upstream change (D1–D7, `platform-decisions.md`) or deferred (ODF/S3 distribution) |
| site | 26 | CoCo site values (`compare/coco-site`) or the Inference example site |

How the existing add-on (`383fcbd`) was reused: its separate-repository layout, preflight
idea, and retention conventions informed this repository. The RHOAI model-loading flow itself
comes from the reference fork (RHOAI 3.6 EA2 `LLMInferenceService`, the JWE initializer
derivative, CDH key delivery and the OSC LUKS helper), unchanged except for namespacing,
enable flags and sync waves.
