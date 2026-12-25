#!/usr/bin/env python3
"""Classify every change in the RHOAI reference fork against its recorded upstream base.

Writes baseline/fork-classification.csv (one row per changed path, plus one row
per fragment of files that mix ownership) and prints a summary. Every path must
match a rule; an unmatched path fails the run.

Classes: platform (CoCo owner), inference (this repository), site (site
configuration supplied by the CoCo/site owner). Disposition records what the
pilot does with the change.
"""
from __future__ import annotations

import csv
import fnmatch
import subprocess
import sys
from collections import Counter
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
PINS = yaml.safe_load((ROOT / 'baseline/pins.yaml').read_text())

# (glob, class, disposition, note); first match wins.
RULES = [
    ('charts/hub/rhoai-trustee/*', 'platform', 'decision D1/D2/D3',
     'Fork-local Trustee chart adapter (0.10.2 + 3 templates). Not imported; smallest upstream change proposed in platform-requests/'),
    ('charts/hub/rhoai-object-storage/*', 'platform', 'deferred', 'ODF MCG object storage for S3 distribution; pilot uses HTTP'),
    ('charts/hub/internal-registry/*', 'platform', 'decision D5', 'Enables cluster image registry storage for the in-cluster initializer build'),
    ('charts/all/nvidia-gpu/templates/runtime-timeouts.yaml', 'platform', 'decision D4', 'CRI-O/kubelet timeouts for large confidential image pulls'),
    ('charts/all/nvidia-gpu/values.yaml', 'platform', 'decision D4', 'runtimeTimeouts values for the CoCo nvidia-gpu chart'),
    ('charts/all/nvidia-gpu/templates/cluster-policy.yaml', 'platform', 'decision D6', 'CC Manager OPERATOR_NAMESPACE env in the ClusterPolicy'),
    ('charts/hub/storage/*', 'platform', 'site value (D7)', 'LVMS deviceSelector support for selecting the site disk'),
    ('charts/hub/rhoai-platform/*', 'inference', 'moved: charts/coco-inference/charts/rhoai-serving', 'RHOAI operator, DSC and readiness hooks; adds existing mode'),
    ('charts/hub/rhoai-model-publisher/*', 'inference', 'moved: charts/coco-inference/charts/model-publisher', 'Trusted JWE publisher and ciphertext HTTP service'),
    ('charts/coco-supported/rhoai-confidential-qwen/*', 'inference', 'moved: charts/coco-inference/charts/confidential-qwen', 'Confidential Qwen serving workload and chat endpoint'),
    ('build/storage-initializer/*', 'inference', 'moved: build/storage-initializer', 'RHOAI initializer derivative (KServe PR 6219)'),
    ('policies/*', 'inference', 'moved: policies/', 'Measured guest policy template and image environments'),
    ('scripts/rhoai-demo.sh', 'inference', 'replaced: scripts/lifecycle.py, scripts/preflight.py', 'Imperative install/verify helpers'),
    ('scripts/rhoai-enroll.sh', 'inference', 'moved: scripts/prepare/enroll.sh (no Vault writes)', 'Key generation; Vault load handed to the CoCo owner'),
    ('scripts/rhoai-prepare.sh', 'inference', 'moved: scripts/prepare/measure.sh', 'Measured identity and Trustee binding request'),
    ('scripts/rhoai-reference.sh', 'inference', 'moved: scripts/prepare/reference.sh', 'GPU guest reference calculation (trusted workstation)'),
    ('scripts/rhoai-s3.sh', 'inference', 'deferred', 'S3 publication path'),
    ('scripts/rhoai-config.sh', 'inference', 'obsolete', 'Read CoCo Pattern install values; the split reads the Inference site profile'),
    ('scripts/rhoai-configure-owner.sh', 'inference', 'obsolete', 'Edited the CoCo owner repository; replaced by a separate Application and platform requests'),
    ('tests/rhoai/s3_cluster.sh', 'inference', 'deferred', 'S3 cluster regression'),
    ('tests/rhoai/verify_s3.py', 'inference', 'deferred', 'S3 cluster regression'),
    ('tests/test_rhoai_s3.py', 'inference', 'deferred', 'S3 unit tests'),
    ('tests/rhoai/*.rego', 'inference', 'moved: tests/policy/', 'Guest and Trustee policy tests'),
    ('tests/rhoai/*', 'inference', 'reference for cluster tests (docs/test-plan.md)', 'Cluster regression and denial scripts'),
    ('tests/test_rhoai_*.py', 'inference', 'superseded: tests/', 'Fork unit tests (reference/composition specific)'),
    ('docs/rhoai/*', 'inference', 'reference documentation', 'RHOAI flow documentation; runbook rewritten for the split'),
    ('requirements-rhoai.txt', 'inference', 'moved: requirements.txt', 'Workstation Python dependencies'),
    ('overrides/values-rhoai-platform.yaml', 'inference', 'moved: chart values', 'RHOAI components toggle'),
    ('overrides/values-rhoai-publisher.yaml', 'inference', 'moved: site values', 'Publisher toggle and storage class'),
    ('overrides/values-rhoai-qwen-bootstrap.yaml', 'platform', 'decision D2', 'Empty Trustee binding while keys are absent'),
    ('overrides/values-rhoai-qwen-trustee.yaml', 'platform', 'decision D2/D3', 'Trustee secretResources and bindings (shared input)'),
    ('overrides/values-rhoai-storage-*.yaml', 'platform', 'deferred', 'ODF subscription and object storage Application'),
    ('overrides/values-rhoai-amd-snp-gpu.yaml', 'site', 'CoCo site config: compare/coco-site', 'SNP GPU Trustee/baremetal overrides'),
    ('overrides/values-rhoai-intel-tdx-gpu.yaml', 'site', 'deferred', 'TDX GPU profile (other hardware deferred)'),
    ('overrides/values-snp-vcek.yaml', 'site', 'CoCo site config', 'Cached SNP VCEK collateral'),
    ('sites/example/*', 'site', 'replaced: sites/example-snp-gpu', 'Fork site scaffold'),
    ('testing/cluster-01/*', 'site', 'not imported (lab state)', 'Lab-specific identities, disk ids and evidence; never imported'),
    ('docs/dell-tdx-configuration.md', 'site', 'not imported', 'Server-specific firmware guide removed by the fork'),
    ('docs/tdx-hardware-prerequisites.md', 'site', 'not imported', 'TDX hardware prerequisites (other hardware deferred)'),
    ('README.md', 'inference', 'replaced: README.md', 'Fork README additions for the RHOAI flow'),
    ('Makefile', 'inference', 'replaced: Makefile', 'rhoai-* targets'),
    ('.gitignore', 'inference', 'replaced: .gitignore', 'Private state exclusions'),
]
# Files that mix ownership: (path, fragment, class, disposition, note).
FRAGMENTS = {
    'overrides/values-rhoai.yaml': [
        ('clusterGroup.subscriptions.gpu-operator', 'site', 'CoCo site config: compare/coco-site', 'GPU operator subscription (commented out upstream)'),
        ('clusterGroup.applications.nvidia-gpu', 'site', 'CoCo site config: compare/coco-site', 'Enable the stock nvidia-gpu Application'),
        ('runtimeTimeouts', 'platform', 'decision D4', 'Enables the fork-only runtime timeout template'),
        ('kbs.workerCount', 'site', 'CoCo site config (optional)', 'Stock Trustee chart value'),
        ('clusterGroup.applications.trustee', 'platform', 'decision D1/D2/D3', 'Points CoCo Trustee at the fork adapter chart'),
        ('clusterGroup.applications.internal-registry', 'platform', 'decision D5', 'Internal registry Application'),
        ('clusterGroup.applications.rhoai-platform', 'inference', 'moved: coco-inference Application', 'RHOAI platform Application'),
        ('clusterGroup.applications.rhoai-model-publisher', 'inference', 'moved: coco-inference Application', 'Publisher Application'),
        ('clusterGroup.applications.rhoai-confidential-qwen', 'inference', 'moved: coco-inference Application', 'Workload Application'),
        ('clusterGroup.applications.{hello-openshift,kbs-access-*}', 'site', 'kept enabled (CoCo smoke tests)', 'Fork disabled CoCo samples'),
    ],
    'values-baremetal.yaml': [
        ('clusterGroup.sharedValueFiles[rhoai site/overlays]', 'platform', 'not needed', 'Composition hook loading the extension into CoCo; the split uses a separate Application'),
    ],
    'values-global.yaml': [
        ('global.options.autoApproveManualInstallPlans', 'site', 'not needed', 'Upstream auto-approval only approves CoCo subscription CSVs'),
        ('global.rhoai', 'inference', 'moved: sites/<site>/site.yaml', 'Site selection for the extension'),
        ('global.hardware.profile', 'site', 'CoCo site config', 'Hardware profile selection'),
        ('main.clusterGroupName', 'site', 'CoCo site config', 'baremetal topology'),
        ('main.git.revision', 'site', 'CoCo site config', 'Fork branch'),
    ],
}


def changed_paths(fork: Path, base: str) -> list[tuple[str, ...]]:
    out = subprocess.run(['git', '-C', str(fork), 'diff', '--name-status', base, 'HEAD'],
                         capture_output=True, text=True, check=True).stdout
    return [tuple(line.split('\t', 1)) for line in out.splitlines() if line]


def classify(path: str):
    for pattern, cls, disposition, note in RULES:
        if fnmatch.fnmatch(path, pattern) or (pattern.endswith('/*') and path.startswith(pattern[:-1])):
            return cls, disposition, note
    return None


def main() -> int:
    sys.path.insert(0, str(ROOT / 'scripts'))
    import render_compare  # noqa: E402 - reuse the pinned checkout helper
    pin = PINS['reference']
    fork = render_compare.checkout('rhoai-reference', pin['repository'], pin['commit'])
    base = pin['recordedUpstreamBase']
    subprocess.run(['git', '-C', str(fork), 'fetch', '-q', '--depth', '1', PINS['coco']['repository'], base], check=True)
    rows, unmatched = [], []
    for status, path in changed_paths(fork, base):
        if path in FRAGMENTS:
            for fragment, cls, disposition, note in FRAGMENTS[path]:
                rows.append([path + '#' + fragment, status, cls, disposition, note])
            continue
        result = classify(path)
        if result is None:
            unmatched.append(path)
            continue
        rows.append([path, status, *result])
    output = ROOT / 'baseline/fork-classification.csv'
    with output.open('w', newline='') as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(['path', 'change', 'class', 'disposition', 'note'])
        writer.writerows(rows)
    counts = Counter(r[2] for r in rows)
    print(f'{len(rows)} rows from {len(rows) - sum(len(v) for v in FRAGMENTS.values()) + len(FRAGMENTS)} changed paths:',
          dict(counts))
    for disposition, number in sorted(Counter(r[3] for r in rows).items()):
        print(f'  {number:4} {disposition}')
    if unmatched:
        print('UNCLASSIFIED:', *unmatched, sep='\n  ')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
