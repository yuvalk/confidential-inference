#!/usr/bin/env python3
"""Render the monolithic reference and the split (CoCo + Inference) profiles and compare them.

LOCAL CHECK ONLY: this emulates how the Validated Patterns operator and Argo CD
compose Helm value files, using pinned chart versions. It is not evidence of a
cluster deployment.

Profiles
  reference  pmatouse/coco-pattern@<pin> (RHOAI Qwen inside the CoCo pattern)
  split      validatedpatterns/coco-pattern@<pin> (stock CoCo) with the CoCo
             site configuration in compare/coco-site, plus the separately
             versioned Inference Application rendered from this repository

Resources are compared by (API group, kind, namespace, name). Applications,
Subscriptions, CRDs and cluster-scoped objects are reported separately. The
split profile must contain no object rendered by both CoCo and Inference.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'scripts'))
import lifecycle  # noqa: E402
import preflight  # noqa: E402

PINS = yaml.safe_load((ROOT / 'baseline/pins.yaml').read_text())
HELM = os.environ.get('HELM', 'helm')
CACHE = ROOT / '.cache'

CLUSTER_SCOPED = {
    'Namespace', 'ClusterRole', 'ClusterRoleBinding', 'CustomResourceDefinition', 'StorageClass', 'RuntimeClass',
    'MachineConfig', 'KubeletConfig', 'ContainerRuntimeConfig', 'MachineConfigPool', 'ClusterPolicy',
    'KataConfig', 'DataScienceCluster', 'DSCInitialization', 'ClusterSecretStore', 'SecurityContextConstraints',
    'ConsolePlugin', 'ConsoleLink', 'ConsoleNotification', 'MutatingWebhookConfiguration',
    'ValidatingWebhookConfiguration', 'ClusterIssuer', 'PriorityClass', 'APIService', 'ImageDigestMirrorSet',
    'ImageTagMirrorSet', 'ImageContentSourcePolicy', 'ClusterVersion', 'OperatorHub', 'Image',
    'ClusterCleanupPolicy', 'ValidatingAdmissionPolicy', 'ValidatingAdmissionPolicyBinding', 'Proxy',
    'MultiClusterHub', 'ManagedCluster', 'ManagedClusterSet', 'HyperConverged', 'Config', 'NodeFeatureDiscovery',
    'LVMCluster', 'ClusterImageSet', 'MultiClusterEngine',
}
SPECIAL = {
    'Application': 'applications', 'AppProject': 'applications', 'Subscription': 'subscriptions',
    'OperatorGroup': 'subscriptions', 'CustomResourceDefinition': 'crds',
}


def run(cmd: list[str], **kwargs) -> str:
    done = subprocess.run(cmd, capture_output=True, text=True, **kwargs)
    if done.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd)}\n{done.stderr.strip()}")
    return done.stdout


def helm_version_ok() -> str:
    version = run([HELM, 'version', '--short']).strip()
    if not version.startswith('v3.'):
        raise SystemExit(f'Helm 3 is required (found {version}); set HELM=/path/to/helm3')
    return version


def checkout(name: str, repo: str, commit: str) -> Path:
    """Shallow, pinned clone in .cache (reused on later runs)."""
    target = CACHE / 'src' / f'{name}-{commit[:12]}'
    if not (target / '.git').exists():
        target.mkdir(parents=True, exist_ok=True)
        run(['git', 'init', '-q'], cwd=target)
        run(['git', 'fetch', '-q', '--depth', '1', repo, commit], cwd=target)
        run(['git', 'checkout', '-q', 'FETCH_HEAD'], cwd=target)
    head = run(['git', 'rev-parse', 'HEAD'], cwd=target).strip()
    if head != commit:
        raise SystemExit(f'{target} is at {head}, expected {commit}')
    return target


def chart(repo: str, name: str, version: str) -> Path | None:
    target = CACHE / 'charts' / f'{name}-{version.replace("*", "x")}'
    if not (target / name / 'Chart.yaml').exists():
        target.mkdir(parents=True, exist_ok=True)
        ref = repo if repo.startswith(('http://', 'https://')) else f'oci://{repo.rstrip("/")}/{name}'
        cmd = [HELM, 'pull', ref, '--version', version, '--untar', '--untardir', str(target)]
        if repo.startswith(('http://', 'https://')):
            cmd = [HELM, 'pull', name, '--repo', repo, '--version', version, '--untar', '--untardir', str(target)]
        try:
            run(cmd)
        except RuntimeError:
            shutil.rmtree(target, ignore_errors=True)
            return None
    return target / name


def escape(value: str) -> str:
    return value.replace('\\', '\\\\').replace(',', '\\,')


def deep_get(data: dict, dotted: str, default=None):
    for part in dotted.split('.'):
        if not isinstance(data, dict) or part not in data:
            return default
        data = data[part]
    return data


def merged_values(files: list[Path]) -> dict:
    merged: dict = {}
    for path in files:
        if path.is_file():
            preflight.merge(merged, yaml.safe_load(path.read_text()) or {})
    return merged


def tpl_strings(strings: list[str], value_files: list[Path], parameters: dict) -> list[str]:
    """Evaluate VP sharedValueFiles templates exactly as Helm's tpl would."""
    with tempfile.TemporaryDirectory() as scratch:
        chart_dir = Path(scratch)
        (chart_dir / 'templates').mkdir()
        (chart_dir / 'Chart.yaml').write_text('apiVersion: v2\nname: tpl\nversion: 0.0.1\n')
        (chart_dir / 'templates/out.yaml').write_text(
            'out:\n{{- range .Values.__strings }}\n- {{ tpl . $ | quote }}\n{{- end }}\n')
        (chart_dir / 'strings.yaml').write_text(yaml.safe_dump({'__strings': strings}))
        cmd = [HELM, 'template', 'tpl', str(chart_dir)]
        for f in value_files:
            if f.is_file():
                cmd += ['-f', str(f)]
        cmd += ['-f', str(chart_dir / 'strings.yaml')]
        for key, value in parameters.items():
            cmd += ['--set', f'{key}={escape(str(value))}']
        rendered = yaml.safe_load(run(cmd).split('---', 1)[-1])
        return rendered['out']


# --------------------------------------------------------------------------- pattern emulation
def pattern_render(name: str, checkout_dir: Path, extra_value_files: list[str], out: Path) -> list[dict]:
    """Render the ClusterGroup and expand its child Applications."""
    # The installer copies main.clusterGroupName into the Pattern; a site file may set it.
    cluster_group = deep_get(merged_values([checkout_dir / 'values-global.yaml'] +
                                           [checkout_dir / f for f in extra_value_files]), 'main.clusterGroupName')
    platform, version, cluster_name = 'BareMetal', '4.22', 'local-cluster'
    base = [f'values-global.yaml', f'values-{cluster_group}.yaml', f'values-{platform}.yaml',
            f'values-{platform}-{version}.yaml', f'values-{platform}-{cluster_group}.yaml',
            f'values-{version}-{cluster_group}.yaml', f'values-{cluster_name}.yaml'] + extra_value_files
    base_files = [checkout_dir / f.lstrip('/') for f in base]
    merged = merged_values(base_files)
    chart_version = str(deep_get(merged, 'main.multiSourceConfig.clusterGroupChartVersion'))
    repo_url = f'https://example.invalid/{name}.git'
    parameters = {
        'global.pattern': 'coco-pattern', 'global.namespace': 'openshift-operators',
        'global.repoURL': repo_url, 'global.originURL': repo_url, 'global.targetRevision': 'pinned',
        'global.hubClusterDomain': 'apps.example.invalid', 'global.localClusterDomain': 'apps.example.invalid',
        'global.clusterDomain': 'example.invalid', 'global.clusterVersion': version,
        'global.clusterPlatform': platform, 'global.clusterRegion': '', 'global.localClusterName': cluster_name,
        'global.privateRepo': 'false', 'global.multiSourceSupport': 'true',
        'global.multiSourceRepoUrl': deep_get(merged, 'main.multiSourceConfig.helmRepoUrl', 'quay.io/validatedpatterns'),
        'global.experimentalCapabilities': '', 'global.gitOpsSubNamespace': 'openshift-gitops-operator',
        'global.vpArgoNamespace': 'vp-gitops', 'global.multiSourceTargetRevision': chart_version,
    }
    shared = tpl_strings(list(deep_get(merged, 'clusterGroup.sharedValueFiles', []) or []), base_files, parameters)
    value_files = base_files + [checkout_dir / s.lstrip('/') for s in shared]
    cg = chart('quay.io/validatedpatterns', 'clustergroup', chart_version)
    if cg is None:
        raise SystemExit(f'Could not pull clustergroup {chart_version}')
    cmd = [HELM, 'template', 'coco-pattern-' + cluster_group, str(cg), '-n', 'openshift-operators']
    for f in value_files:
        if f.is_file():
            cmd += ['-f', str(f)]
    for key, value in parameters.items():
        cmd += ['--set', f'{key}={escape(str(value))}']
    rendered = run(cmd)
    (out / 'clustergroup.yaml').write_text(rendered)
    objects = [tag(o, 'clustergroup', 'openshift-operators') for o in yaml.safe_load_all(rendered) if o]
    children = out / 'children'
    children.mkdir(exist_ok=True)
    expansion = {}
    for app in [o for o in objects if o['kind'] == 'Application']:
        status, child_objects = expand_application(app, checkout_dir, children)
        expansion[app['metadata']['name']] = status
        objects += child_objects
    (out / 'expansion.json').write_text(json.dumps(expansion, indent=2, sort_keys=True) + '\n')
    return objects


def expand_application(app: dict, checkout_dir: Path, children: Path) -> tuple[str, list[dict]]:
    spec = app['spec']
    sources = spec.get('sources') or [spec['source']]
    source = next(s for s in sources if 'ref' not in s)
    helm = source.get('helm', {})
    name = app['metadata']['name']
    namespace = spec['destination'].get('namespace', 'default')
    if source.get('chart'):
        chart_dir = chart(source['repoURL'], source['chart'], str(source['targetRevision']))
        label = f"chart {source['chart']}@{source['targetRevision']}"
        if chart_dir is None:
            return f'not expanded: could not pull {label}', []
    else:
        chart_dir = checkout_dir / source['path']
        label = f"path {source['path']}"
        if not (chart_dir / 'Chart.yaml').exists():
            return f'not expanded: {label} is not a Helm chart in this checkout', []
    cmd = [HELM, 'template', name, str(chart_dir), '-n', namespace]
    for value_file in helm.get('valueFiles', []):
        path = checkout_dir / value_file.replace('$patternref/', '').lstrip('/')
        if path.is_file():
            cmd += ['-f', str(path)]
    if helm.get('values'):
        inline = children / f'{name}.inline-values.yaml'
        inline.write_text(helm['values'])
        cmd += ['-f', str(inline)]
    for parameter in helm.get('parameters', []):
        # Argo CD passes parameters with --set semantics (typed), --set-string when forced.
        flag = '--set-string' if parameter.get('forceString') else '--set'
        value = str(parameter.get('value', ''))
        # Argo CD build environment substitution used by some CoCo charts.
        value = (value.replace('$ARGOCD_APP_NAMESPACE', namespace)
                 .replace('$ARGOCD_APP_SOURCE_REPO_URL', str(source.get('repoURL', '')))
                 .replace('$ARGOCD_APP_SOURCE_TARGET_REVISION', str(source.get('targetRevision', ''))))
        cmd += [flag, f"{parameter['name']}={escape(value)}"]
    try:
        rendered = run(cmd)
    except RuntimeError as error:
        return f'not expanded: helm template failed for {label}: {str(error).splitlines()[-1][:200]}', []
    (children / f'{name}.yaml').write_text(rendered)
    return f'expanded ({label})', [tag(o, name, namespace) for o in yaml.safe_load_all(rendered) if o]


def tag(obj: dict, owner: str, default_namespace: str) -> dict:
    kind = obj.get('kind', '')
    meta = obj.setdefault('metadata', {})
    if kind not in CLUSTER_SCOPED and not meta.get('namespace'):
        meta['namespace'] = default_namespace
    if kind in CLUSTER_SCOPED:
        meta.pop('namespace', None)
    obj['__owner'] = owner
    return obj


def inference_render(site_dir: Path, render_inputs: Path, out: Path) -> list[dict]:
    """The separately versioned Inference Application and its chart."""
    site, values = preflight.load_site(site_dir)
    site['source']['targetRevision'] = '0' * 40  # placeholder pin for rendering
    objects = [tag(o, 'inference-bootstrap', o['metadata']['namespace'])
               for o in lifecycle.application_manifests(site, values, 'vp-gitops')]
    cmd = [HELM, 'template', 'coco-inference', str(ROOT / 'charts/coco-inference'), '-n', values['namespaces']['workload']]
    for value_file in site['source']['valueFiles']:
        cmd += ['-f', str(ROOT / value_file)]
    cmd += ['-f', str(render_inputs)]
    rendered = run(cmd)
    (out / 'coco-inference.yaml').write_text(rendered)
    objects += [tag(o, 'coco-inference', values['namespaces']['workload']) for o in yaml.safe_load_all(rendered) if o]
    return objects


# --------------------------------------------------------------------------- comparison
def key(obj: dict) -> tuple[str, str, str, str]:
    group = obj.get('apiVersion', '').rpartition('/')[0]
    meta = obj.get('metadata', {})
    return group, obj.get('kind', ''), meta.get('namespace', '') or '', meta.get('name', '')


def contents(objects: list[dict]) -> dict[tuple, str]:
    result = {}
    for obj in objects:
        body = {k: v for k, v in obj.items() if k != '__owner'}
        result[key(obj)] = json.dumps(body, sort_keys=True, default=str)
    return result


def inventory(objects: list[dict]) -> dict[tuple, list[str]]:
    result: dict[tuple, list[str]] = defaultdict(list)
    for obj in objects:
        result[key(obj)].append(obj['__owner'])
    return result


INFERENCE_OWNERS = {'coco-inference', 'inference-bootstrap'}
REFERENCE_INFERENCE_APPS = {'rhoai-platform', 'rhoai-model-publisher', 'rhoai-confidential-qwen'}
# (predicate, class, note). Unmatched differences are UNCLASSIFIED and fail the check.
RULES = [
    (lambda k, o, side: o & INFERENCE_OWNERS, 'inference',
     'Owned by the separately versioned Inference Application'),
    (lambda k, o, side: o & REFERENCE_INFERENCE_APPS or (k[1] == 'Application' and k[3] in REFERENCE_INFERENCE_APPS),
     'inference', 'Inference resource in the monolith; provided by coco-inference in the split (hook RBAC renamed coco-inference-*)'),
    (lambda k, o, side: o & {'internal-registry'} or (k[1] == 'Application' and k[3] == 'internal-registry'),
     'platform-gap D5', 'Reference enables internal registry storage for the in-cluster initializer build'),
    (lambda k, o, side: k[1] in ('KubeletConfig', 'MachineConfig') and 'coco-gpu-timeout' in k[3],
     'platform-gap D4', 'Reference patches the CoCo nvidia-gpu chart with CRI-O/kubelet timeouts'),
    (lambda k, o, side: k[1] == 'ExternalSecret' and k[3] == 'rhoai-qwen-secrets-eso',
     'platform-gap D3', 'Model key KBS resource; supplied by the CoCo owner, never by Inference'),
    (lambda k, o, side: o & {'kyverno'}, 'upstream drift', 'Vendored Kyverno chart differs between the two CoCo bases'),
    (lambda k, o, side: o & {'hello-openshift', 'hello-failed', 'hello-denied', 'kbs-access-curl', 'kbs-access-sealed'}
     or (k[1] == 'Application' and k[3] in ('hello-openshift', 'hello-failed', 'hello-denied', 'kbs-access-curl', 'kbs-access-sealed')),
     'coco (smoke tests)', 'Stock CoCo sample workloads, disabled by the reference, kept as CoCo smoke/denial tests'),
    (lambda k, o, side: k[1] == 'CronJob' and k[3] == 'auto-approve-installplans-cronjob', 'site configuration',
     'Upstream default autoApproveManualInstallPlans=true (reference: false). It approves only CSVs in the CoCo '
     'clusterGroup.subscriptions (rhvp.cluster_utils@629928e), never the Inference RHOAI plan'),
]


def classify_difference(k: tuple, owners: set[str], side: str) -> tuple[str, str]:
    for predicate, name, note in RULES:
        if predicate(k, owners, side):
            return name, note
    return 'UNCLASSIFIED', 'Review required'


def section(k: tuple) -> str:
    if k[1] in SPECIAL:
        return SPECIAL[k[1]]
    return 'cluster-scoped' if not k[2] else 'namespaced'


def fmt(k: tuple) -> str:
    group = k[0] or 'core'
    return f'{group} | {k[1]} | {k[2] or "(cluster)"} | {k[3]}'


def compare(reference: dict, split: dict, expansions: dict, changed: list[tuple] | None = None) -> tuple[str, dict]:
    only_ref = sorted(set(reference) - set(split))
    only_split = sorted(set(split) - set(reference))
    both = sorted(set(reference) & set(split))
    inference_owned = {'coco-inference', 'inference-bootstrap'}
    overlap = sorted(k for k, owners in split.items()
                     if set(owners) & inference_owned and set(owners) - inference_owned)
    moved = sorted(k for k in both if set(split[k]) & inference_owned)
    summary = {
        'reference_objects': len(reference), 'split_objects': len(split), 'common': len(both),
        'only_reference': len(only_ref), 'only_split': len(only_split),
        'coco_inference_overlap': [fmt(k) for k in overlap], 'moved_to_inference': len(moved),
    }
    lines = ['# Rendered resource comparison (LOCAL CHECK)', '',
             'Generated by `make compare`. Profiles are rendered locally with pinned charts; this is not',
             'cluster evidence. Key: API group | kind | namespace | name. Owner = rendering Application.', '',
             '| Metric | Value |', '|---|---|']
    lines += [f'| {k} | {v if not isinstance(v, list) else (len(v) or "none")} |' for k, v in summary.items()]
    lines += ['', '## Ownership overlap in the split profile', '',
              'Objects rendered by both a CoCo Application and the Inference Application: '
              + ('**none**.' if not overlap else ''), '']
    lines += [f'- {fmt(k)} (owners: {", ".join(sorted(set(split[k])))})' for k in overlap]
    unclassified: list[str] = []
    for title, keys, side in (('Only in the reference (monolithic) profile', only_ref, reference),
                              ('Only in the split profile', only_split, split),
                              ('Moved from CoCo to the Inference Application', moved, split)):
        lines += ['', f'## {title}', '']
        grouped = defaultdict(list)
        for k in keys:
            grouped[section(k)].append(k)
        if not keys:
            lines.append('None.')
        for name in ('applications', 'subscriptions', 'crds', 'cluster-scoped', 'namespaced'):
            if grouped.get(name):
                lines += [f'### {name} ({len(grouped[name])})', '',
                          '| Group | Kind | Namespace | Name | Owner | Class | Note |', '|---|---|---|---|---|---|---|']
                for k in grouped[name]:
                    owners = set(side[k])
                    cls, note = classify_difference(k, owners, title)
                    unclassified.extend([fmt(k)] if cls == 'UNCLASSIFIED' else [])
                    lines.append(f'| {fmt(k)} | {", ".join(sorted(owners))} | {cls} | {note} |')
                lines.append('')
    changed = changed or []
    summary['common_content_differs'] = len(changed)
    lines += ['', '## Present in both profiles with different rendered content', '',
              'Same identity, different manifest (upstream drift between the CoCo bases, the reference Trustee',
              'adapter, or site values). Inspect with `diff output/compare/reference/... output/compare/split/...`.', '',
              '| Group | Kind | Namespace | Name | Owner (split) |', '|---|---|---|---|---|']
    lines += [f'| {fmt(k)} | {", ".join(sorted(set(split[k])))} |' for k in changed] or ['None.']
    lines += ['', '## Application expansion status', '',
              'Child Applications whose chart could not be rendered locally are listed; their resources are',
              'absent from both inventories and the comparison is limited to the Application object itself.', '']
    for profile, status in expansions.items():
        missing = {k: v for k, v in status.items() if v.startswith('not expanded')}
        lines.append(f'- **{profile}**: {len(status) - len(missing)} expanded, {len(missing)} not expanded')
        lines += [f'  - {k}: {v}' for k, v in sorted(missing.items())]
    summary['unclassified'] = unclassified
    return '\n'.join(lines) + '\n', summary


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='Render and compare the reference and split profiles (local check).')
    parser.add_argument('--out', type=Path, default=ROOT / 'output/compare')
    parser.add_argument('--site', type=Path, default=ROOT / 'sites/example-snp-gpu')
    parser.add_argument('--render-inputs', type=Path, default=ROOT / 'compare/render-inputs.yaml')
    parser.add_argument('--report', type=Path, default=ROOT / 'docs/evidence/local/rendered-diff.md')
    args = parser.parse_args(argv)
    helm = helm_version_ok()
    if args.out.exists():
        shutil.rmtree(args.out)
    profiles = {}
    expansions = {}

    ref_pin = PINS['reference']
    ref_src = checkout('rhoai-reference', ref_pin['repository'], ref_pin['commit'])
    with tempfile.TemporaryDirectory() as scratch:
        work = Path(scratch) / 'reference'
        shutil.copytree(ref_src, work, ignore=shutil.ignore_patterns('.git'))
        shutil.copytree(ROOT / 'compare/reference-site', work / 'sites/pilot-compare')
        out = args.out / 'reference'
        out.mkdir(parents=True)
        profiles['reference'] = pattern_render('reference', work, ['sites/pilot-compare/install.yaml'], out)
        expansions['reference'] = json.loads((out / 'expansion.json').read_text())

    up_pin = PINS['coco']
    up_src = checkout('coco-upstream', up_pin['repository'], up_pin['commit'])
    with tempfile.TemporaryDirectory() as scratch:
        work = Path(scratch) / 'split'
        shutil.copytree(up_src, work, ignore=shutil.ignore_patterns('.git'))
        # The CoCo site configuration is a CoCo-owned input (see docs/ownership.md);
        # it is placed in the CoCo checkout exactly as the CoCo owner would.
        shutil.copytree(ROOT / 'compare/coco-site', work / 'sites/pilot')
        out = args.out / 'split'
        out.mkdir(parents=True)
        objects = pattern_render('split', work, ['sites/pilot/values-coco-site.yaml'], out)
        expansions['split'] = json.loads((out / 'expansion.json').read_text())
        objects += inference_render(args.site, args.render_inputs, out)
        profiles['split'] = objects

    reference, split = inventory(profiles['reference']), inventory(profiles['split'])
    for name, inv in (('reference', reference), ('split', split)):
        rows = [{'group': k[0], 'kind': k[1], 'namespace': k[2], 'name': k[3], 'owners': sorted(set(v))}
                for k, v in sorted(inv.items())]
        (args.out / f'{name}-inventory.json').write_text(json.dumps(rows, indent=1) + '\n')
    ref_body, split_body = contents(profiles['reference']), contents(profiles['split'])
    changed = sorted(k for k in set(ref_body) & set(split_body) if ref_body[k] != split_body[k])
    report, summary = compare(reference, split, expansions, changed)
    report = report.replace('(LOCAL CHECK)', f'(LOCAL CHECK, {helm})', 1)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(report)
    (args.out / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n')
    print(json.dumps(summary, indent=2))
    print('Report:', args.report)
    return 1 if summary['coco_inference_overlap'] or summary['unclassified'] else 0


if __name__ == '__main__':
    sys.exit(main())
