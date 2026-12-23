# Confidential inference as a separate Validated Pattern (pilot).
# Local targets need Python 3.11+ with PyYAML, Helm 3 and OPA. Cluster targets
# also need oc and a KUBECONFIG for the intended cluster.
PYTHON ?= python3
HELM ?= helm
OPA ?= opa
SITE ?= sites/example-snp-gpu
STATE_DIR ?= $(CURDIR)/.private/$(notdir $(SITE))
ARGOCD_NS ?= vp-gitops
export HELM OPA STATE_DIR SITE

.DEFAULT_GOAL := help
.PHONY: help test lint render compare classify local-checks preflight install install-dry-run \
        baseline compare-baseline set-revision prune-preview remove coco-smoke verify

help: ## Show targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-18s %s\n", $$1, $$2}'

helm3:
	@$(HELM) version --short | grep -q '^v3\.' || { echo "Helm 3 is required (HELM=$(HELM))" >&2; exit 2; }

## Local checks (no cluster) --------------------------------------------------
test: helm3 ## Unit, chart and policy tests
	$(PYTHON) -m unittest discover -s tests -t tests -v
	tests/policy/check.sh

lint: helm3 ## Static checks
	$(HELM) lint charts/coco-inference -f $(SITE)/values.yaml
	$(HELM) lint charts/coco-inference -f $(SITE)/values.yaml -f compare/render-inputs.yaml
	$(HELM) lint charts/coco-inference -f $(SITE)/values.yaml -f compare/render-inputs.yaml --set rhoai-serving.mode=existing
	for f in scripts/*.sh scripts/prepare/*.sh tests/policy/check.sh charts/coco-inference/charts/*/files/*.sh; do bash -n "$$f" || exit 1; done
	$(PYTHON) -m py_compile scripts/*.py tests/*.py tests/support/*.py charts/coco-inference/files/*.py charts/coco-inference/charts/rhoai-serving/files/*.py
	git diff --check

render: helm3 ## Render the Inference chart for SITE (all components, placeholder identity)
	mkdir -p output
	$(HELM) template coco-inference charts/coco-inference -n rhoai-confidential-qwen -f $(SITE)/values.yaml -f compare/render-inputs.yaml > output/coco-inference.yaml
	$(PYTHON) scripts/lifecycle.py render-app --site $(SITE) --allow-branch > output/application.yaml
	@echo 'Wrote output/coco-inference.yaml output/application.yaml (LOCAL CHECK)'

compare: helm3 ## Render reference and split profiles and write the rendered diff (needs network)
	$(PYTHON) scripts/render_compare.py

classify: ## Classify the reference fork's changes (needs network)
	$(PYTHON) scripts/classify_fork.py

local-checks: ## Preflight and stop-before-apply evidence from synthetic snapshots
	$(PYTHON) scripts/local_checks.py

## Cluster (read-only) ----------------------------------------------------------
preflight: ## Readiness check; SNAPSHOT=dir to run offline, CAPTURE=1 to save evidence
	$(PYTHON) scripts/preflight.py --site $(SITE) --report $(STATE_DIR)/preflight.json \
	  $(if $(SNAPSHOT),--snapshot $(SNAPSHOT)) $(if $(CAPTURE),--capture $(STATE_DIR)/preflight-snapshot)

baseline: ## Save CoCo Argo ownership/health (BASELINE=file)
	$(PYTHON) scripts/lifecycle.py baseline --site $(SITE) --argocd-namespace $(ARGOCD_NS) --output $(or $(BASELINE),$(STATE_DIR)/coco-baseline.json)

compare-baseline: ## Compare CoCo ownership with the saved baseline
	$(PYTHON) scripts/lifecycle.py compare --site $(SITE) --argocd-namespace $(ARGOCD_NS) --baseline $(or $(BASELINE),$(STATE_DIR)/coco-baseline.json)

coco-smoke: ## CoCo known-good workload and attested KBS fetch
	scripts/coco-smoke.sh

prune-preview: ## What removing Inference would delete or retain
	$(PYTHON) scripts/lifecycle.py prune-preview --site $(SITE) --argocd-namespace $(ARGOCD_NS)

verify: ## Approved-workload check: one confidential pod and a real chat response
	scripts/prepare/verify.sh

## Cluster (mutating) -------------------------------------------------------------
install-dry-run: ## Preflight, then server-side dry run of the Application
	$(PYTHON) scripts/lifecycle.py install --site $(SITE) --state-dir $(STATE_DIR) --capture --dry-run

install: ## Preflight, then start the pinned Inference Application
	$(PYTHON) scripts/lifecycle.py install --site $(SITE) --state-dir $(STATE_DIR) --capture

set-revision: ## Change only the Inference revision (REVISION=sha)
	$(PYTHON) scripts/lifecycle.py set-revision --site $(SITE) --argocd-namespace $(ARGOCD_NS) --revision $(REVISION)

remove: ## Prune preview, then remove only Inference (CONFIRM=yes)
	$(PYTHON) scripts/lifecycle.py remove --site $(SITE) --argocd-namespace $(ARGOCD_NS) $(if $(filter yes,$(CONFIRM)),--yes)
