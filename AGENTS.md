# Confidential Inference VP (pilot)

- CoCo (platform) and Inference are separate deployments. Never render, patch or delete
  objects owned by CoCo: nodes, OSC/Kata, GPU, shared storage, Trustee/KBS, Vault, ESO, the
  VP Operator or Argo CD. Changes CoCo must make go to `platform-requests/` and
  `docs/platform-decisions.md` for the platform owner's review.
- Never import lab state, credentials, signed approvals or keys. Private state lives in
  `STATE_DIR` (`.private/`, git-ignored).
- Use Helm 3 (`HELM=` a v3 binary) and explicit version pins: full commit SHAs and image
  digests.
- Never install a second copy of a shared operator. Reuse an existing compatible serving
  installation (`rhoai-serving.mode=existing`).
- Run `make test` and `make lint` before committing.
- Label local results LOCAL CHECK. Hardware tests need an isolated namespace and a free GPU.
  Never stop existing inference automatically.
- Do not label a deployment E2E-qualified without a fresh blank-volume test, attestation,
  real inference and fresh-VM persistence evidence.
