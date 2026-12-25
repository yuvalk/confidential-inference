# Platform requests

These are changes that Inference **asks the CoCo owner** to make. Nothing in this directory
is applied by the Inference Application. Each request is the smallest change that makes a
shared input available; see `docs/platform-decisions.md` for the decision table.

## Trustee chart 0.12.0: workload key-release binding (D1, D2)

[`trustee/trustee-0.12.0-workload-binding.patch`](trustee/trustee-0.12.0-workload-binding.patch)
adds an optional `kbs.resourcePolicy.confidentialGuestBindings` map:

```yaml
kbs:
  resourcePolicy:
    confidentialGuestBindings:
      rhoai-qwen-secrets:            # KBS repository/<name> path segment
        tee: snp
        launchMeasurement: <hex>     # from measure.sh (platform-request/trustee-binding.yaml)
        initData: <sha256 hex>       # workload initdata digest
        requireGpu: true
```

- The map is empty by default. The patched chart then renders identically to stock 0.12.0
  (asserted by `tests/policy/check.sh`).
- A bound resource is excluded from the generic "any affirming guest" rule. It is released
  only when the SNP measurement and `init_data` match exactly, debug and migration are off,
  and GPU evidence is affirming.
- Each binding's `initData` is appended to the RVPS `init_data` reference values (D1).

`trustee/reference-fork-resource-policy.rego` is the reference fork's full policy, kept for
comparison. Its tests are in `tests/policy/reference/`.

## KBS secret resource with binary values (D3)

The model key, LUKS passphrase and TLS material are stored Base64-encoded in Vault.

**Option B (no chart change, works with stock CoCo today).** Two value changes in the CoCo
site file. Both use mechanisms that exist at `9ae4c85`: ClusterGroup 0.9.60
`clusterGroup.extraObjects` and Trustee 0.12.0 `kbs.extraSecrets`.

```yaml
clusterGroup:
  extraObjects:
    rhoai-qwen-secrets-eso:
      apiVersion: external-secrets.io/v1
      kind: ExternalSecret
      metadata: {name: rhoai-qwen-secrets-eso, namespace: trustee-operator-system}
      spec:
        secretStoreRef: {kind: ClusterSecretStore, name: vault-backend}
        target: {name: rhoai-qwen-secrets}
        dataFrom:
          # enroll.sh request: secret rhoaiQwen under vault prefix hub
          - extract: {key: secret/data/hub/rhoaiQwen, decodingStrategy: Base64}
  applications:
    trustee:
      overrides:
        # ...stock trustee overrides restated (Helm replaces lists)...
        - name: kbs.extraSecrets[0]
          value: credential            # stock default, keep
        - name: kbs.extraSecrets[1]
          value: rhoai-qwen-secrets
```

The ExternalSecret is rendered by the ClusterGroup Application. Check that the ClusterGroup
AppProject allows `trustee-operator-system` as a destination before relying on this.

**Option A.** One line in the Trustee chart `dynamic-eso.yaml` that passes a per-resource
`decodingStrategy`.

## Image allow-list

With `securityPolicyFlavour: pinned`, the CoCo owner regenerates the guest image policy
(`scripts/gen-pinned-policy.py`) to include the Qwen serving, initializer, OSC helper and
chat image digests listed by `scripts/prepare/measure.sh`.

## Private key-load request

`scripts/prepare/enroll.sh` writes `STATE_DIR/platform-request/values-secret-rhoai-qwen.yaml`
(VP secrets format v2). It is handed over privately, never committed, and must not overwrite
existing values.
