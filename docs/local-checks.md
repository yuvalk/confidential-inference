# Local checks (no cluster)

**LOCAL CHECK.** Everything on this page was produced on a workstation from pinned sources,
synthetic cluster snapshots and a fake `oc`. No cluster was contacted. None of it is
cluster or E2E evidence.

| Check | Command | Evidence | Result |
|---|---|---|---|
| Rendered resource diff: reference (monolithic fork) vs split (stock CoCo + Inference Application), keyed by API group, kind, namespace and name | `make compare` | [`evidence/local/rendered-diff.md`](evidence/local/rendered-diff.md) | 252 vs 275 objects; 233 common; CoCo/Inference overlap: **none**; 20 moved to Inference; 0 unclassified; every Argo Application expanded |
| Missing prerequisite stops deployment | `make local-checks` | [`evidence/local/preflight-results.md`](evidence/local/preflight-results.md) | Ready snapshot exit 0; each of 10 single-prerequisite removals exits 1 naming the missing check |
| Preflight before CoCo (A1, local version) | `make local-checks` | [`evidence/local/preflight-before-coco.txt`](evidence/local/preflight-before-coco.txt) | Exit 1, 31 missing prerequisites, each with a fix and retry command |
| Preflight on a ready platform | `make local-checks` | [`evidence/local/preflight-ready.txt`](evidence/local/preflight-ready.txt) | Exit 0 |
| Installer stops before apply | `make local-checks` | [`evidence/local/install-stops-before-apply.txt`](evidence/local/install-stops-before-apply.txt) | 20 read-only `oc` calls, 0 create/apply/patch/delete |
| Fork classification | `make classify` | [`../baseline/fork-classification.csv`](../baseline/fork-classification.csv) | 155 rows, 0 unclassified |
| Chart, preflight and lifecycle unit tests | `make test` | test output | 36 tests |
| Guest policy, reference Trustee policy, proposed binding patch | `make test` (`tests/policy/check.sh`) | test output | Guest 12/12, reference Trustee 10/10, patched default render identical to stock, binding 6/6 |
| Helm lint (three value combinations), shell syntax, Python compile | `make lint` | lint output | Pass |

What the rendered diff covers: Subscriptions, OperatorGroups, CRD-backed custom resources,
Argo CD Applications and AppProjects, cluster-scoped objects and namespaced objects. Both
profiles go through the same composition the VP Operator performs: value-file order,
`sharedValueFiles` templating, ClusterGroup → Application expansion, and Argo CD variable
substitution. The tool cannot see objects created at runtime by operators (for example
KServe-generated Deployments) or by ACM policies.
