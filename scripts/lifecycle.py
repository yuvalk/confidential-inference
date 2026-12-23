#!/usr/bin/env python3
"""Install, inspect, update, roll back and remove the Inference Application.

Every mutating command is preceded by an explicit check:

  install       preflight (stops before applying anything on failure), then
                apply the AppProject and the pinned Application
  set-revision  change only the Inference Application's targetRevision
  baseline      save CoCo Argo ownership, revisions and health (read-only)
  compare       compare CoCo ownership with a saved baseline (read-only)
  prune-preview list what removing Inference would delete or retain; fails if
                the list contains platform resources or unretained data
  remove        prune-preview, then delete only the Inference Application
  render-app    print the AppProject and Application manifests
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'scripts'))
import preflight  # noqa: E402

IN_CLUSTER = 'https://kubernetes.default.svc'
NAMESPACED_KINDS = [
    {'group': '', 'kind': k} for k in ('ServiceAccount', 'ConfigMap', 'Service', 'PersistentVolumeClaim')
] + [
    {'group': 'rbac.authorization.k8s.io', 'kind': 'Role'},
    {'group': 'rbac.authorization.k8s.io', 'kind': 'RoleBinding'},
    {'group': 'apps', 'kind': 'Deployment'},
    {'group': 'batch', 'kind': 'Job'},
    {'group': 'route.openshift.io', 'kind': 'Route'},
    {'group': 'serving.kserve.io', 'kind': 'LLMInferenceService'},
    {'group': 'serving.kserve.io', 'kind': 'LLMInferenceServiceConfig'},
    {'group': 'external-secrets.io', 'kind': 'ExternalSecret'},
]
MANAGED_SERVING_KINDS = [
    {'group': 'operators.coreos.com', 'kind': 'OperatorGroup'},
    {'group': 'operators.coreos.com', 'kind': 'Subscription'},
]
CLUSTER_KINDS = [
    {'group': '', 'kind': 'Namespace'},
    {'group': 'rbac.authorization.k8s.io', 'kind': 'ClusterRole'},
    {'group': 'rbac.authorization.k8s.io', 'kind': 'ClusterRoleBinding'},
]
DSC_KIND = {'group': 'datasciencecluster.opendatahub.io', 'kind': 'DataScienceCluster'}
CLUSTER_NAME_PREFIX = 'coco-inference-'


class Oc:
    def __init__(self, binary: str | None = None):
        self.binary = binary or os.environ.get('OC', 'oc')

    def run(self, *args: str, stdin: str | None = None, check: bool = True) -> subprocess.CompletedProcess:
        done = subprocess.run([self.binary, *args], input=stdin, capture_output=True, text=True)
        if check and done.returncode != 0:
            raise SystemExit(f'oc {" ".join(args)} failed: {done.stderr.strip()}')
        return done

    def json(self, *args: str):
        done = self.run('get', *args, '-o', 'json', check=False)
        if done.returncode != 0:
            if 'NotFound' in done.stderr or 'not found' in done.stderr:
                return None
            raise SystemExit(f'oc get {" ".join(args)} failed: {done.stderr.strip()}')
        return json.loads(done.stdout)


# --------------------------------------------------------------------------- manifests
def application_manifests(site: dict, values: dict, argocd_namespace: str, allow_branch: bool = False) -> list[dict]:
    source = site['source']
    revision = str(source['targetRevision'])
    if not allow_branch and not (re.fullmatch(r'[0-9a-f]{40}', revision) or re.fullmatch(r'v?\d+\.\d+\.\d+(-[\w.]+)?', revision)):
        raise SystemExit(f'targetRevision {revision!r} is not a full commit SHA or release tag (use --allow-branch for development)')
    namespaces = values['namespaces']
    managed = values['rhoai-serving']['mode'] == 'managed'
    destinations = [namespaces['workload'], namespaces['publisher']]
    namespaced = list(NAMESPACED_KINDS)
    cluster = list(CLUSTER_KINDS)
    if managed:
        destinations.append(values['rhoai-serving']['operator']['namespace'])
        namespaced += MANAGED_SERVING_KINDS
        cluster.append(DSC_KIND)
    project = site['argocd']['project']
    labels = {'app.kubernetes.io/part-of': 'coco-inference'}
    appproject = {
        'apiVersion': 'argoproj.io/v1alpha1', 'kind': 'AppProject',
        'metadata': {'name': project, 'namespace': argocd_namespace, 'labels': labels},
        'spec': {
            'description': 'Confidential inference add-on. Restricted to Inference-owned namespaces and kinds; '
                           'it cannot modify CoCo platform resources.',
            'sourceRepos': [source['repoURL']],
            'destinations': [{'server': IN_CLUSTER, 'namespace': ns} for ns in destinations],
            'clusterResourceWhitelist': cluster,
            'namespaceResourceWhitelist': namespaced,
        },
    }
    application = {
        'apiVersion': 'argoproj.io/v1alpha1', 'kind': 'Application',
        'metadata': {
            'name': site['argocd']['application'], 'namespace': argocd_namespace, 'labels': labels,
            # Deleting the Application deletes its resources, except those
            # annotated Delete=false (data and retained serving operator).
            'finalizers': ['resources-finalizer.argocd.argoproj.io'],
        },
        'spec': {
            'project': project,
            'source': {
                'repoURL': source['repoURL'], 'targetRevision': revision, 'path': 'charts/coco-inference',
                'helm': {'releaseName': 'coco-inference',
                         'valueFiles': [os.path.relpath(ROOT / f, ROOT / 'charts/coco-inference') for f in source['valueFiles']]},
            },
            'destination': {'server': IN_CLUSTER, 'namespace': namespaces['workload']},
            'syncPolicy': {
                'automated': {'prune': True, 'selfHeal': True},
                'syncOptions': ['CreateNamespace=false', 'PruneLast=true'],
                'retry': {'limit': 10, 'backoff': {'duration': '30s', 'factor': 2, 'maxDuration': '10m'}},
            },
        },
    }
    return [appproject, application]


def dump(objects: list[dict]) -> str:
    return '---\n'.join(yaml.safe_dump(o, sort_keys=False) for o in objects)


# --------------------------------------------------------------------------- commands
def site_inputs(args):
    site_dir = args.site if args.site.is_absolute() else Path.cwd() / args.site
    site, values = preflight.load_site(site_dir)
    return site_dir, site, values


def resolve_argocd_namespace(args, site, report_path: Path | None = None) -> str:
    if args.argocd_namespace:
        return args.argocd_namespace
    if site['argocd'].get('namespace', 'auto') != 'auto':
        return site['argocd']['namespace']
    if report_path and report_path.exists():
        recorded = json.loads(report_path.read_text())['recorded'].get('argocdNamespace')
        if recorded and recorded != 'auto':
            return recorded
    raise SystemExit('Cannot determine the Argo CD namespace; run preflight or pass --argocd-namespace')


def cmd_render_app(args) -> int:
    _, site, values = site_inputs(args)
    print(dump(application_manifests(site, values, args.argocd_namespace or 'vp-gitops', args.allow_branch)), end='')
    return 0


def cmd_install(args) -> int:
    site_dir, site, values = site_inputs(args)
    state = Path(args.state_dir)
    state.mkdir(parents=True, exist_ok=True)
    report = state / 'preflight.json'
    preflight_args = ['--site', str(site_dir), '--report', str(report), '--oc', Oc().binary]
    if args.capture:
        preflight_args += ['--capture', str(state / 'preflight-snapshot')]
    print('== Preflight (read-only) ==', flush=True)
    status = preflight.main(preflight_args)
    if status != 0:
        print('\nInstallation stopped before applying any resource. Fix the missing prerequisites and rerun.',
              file=sys.stderr)
        return status
    namespace = resolve_argocd_namespace(args, site, report)
    manifests = dump(application_manifests(site, values, namespace, args.allow_branch))
    (state / 'application.yaml').write_text(manifests)
    oc = Oc()
    print(f'== Server-side dry run in {namespace} ==', flush=True)
    oc.run('apply', '--dry-run=server', '-f', '-', stdin=manifests)
    if args.dry_run:
        print('Dry run only; nothing applied. Manifests:', state / 'application.yaml')
        return 0
    print('== Applying AppProject and Application ==', flush=True)
    print(oc.run('apply', '-f', '-', stdin=manifests).stdout, end='')
    print(f"Started {site['argocd']['application']} at {site['source']['targetRevision']}. "
          f"Watch: oc get application {site['argocd']['application']} -n {namespace} -w")
    return 0


def cmd_set_revision(args) -> int:
    _, site, _ = site_inputs(args)
    revision = args.revision
    if not args.allow_branch and not re.fullmatch(r'[0-9a-f]{40}|v?\d+\.\d+\.\d+(-[\w.]+)?', revision):
        raise SystemExit('Use a full commit SHA or release tag')
    namespace = resolve_argocd_namespace(args, site)
    patch = json.dumps({'spec': {'source': {'targetRevision': revision}}})
    Oc().run('patch', 'applications.argoproj.io', site['argocd']['application'], '-n', namespace,
             '--type', 'merge', '-p', patch)
    print(f"{site['argocd']['application']} now targets {revision}; CoCo Applications are untouched.")
    return 0


def coco_inventory(oc: Oc, namespace: str, own_app: str) -> dict:
    apps = (oc.json('applications.argoproj.io', '-n', namespace) or {}).get('items', [])
    inventory = {}
    for app in apps:
        name = app['metadata']['name']
        if name == own_app:
            continue
        status = app.get('status', {})
        inventory[name] = {
            'project': app['spec'].get('project'),
            'revision': status.get('sync', {}).get('revision') or status.get('sync', {}).get('revisions'),
            'sync': status.get('sync', {}).get('status'),
            'health': status.get('health', {}).get('status'),
            'resources': sorted(f"{r.get('group', '')}/{r['kind']}/{r.get('namespace', '')}/{r['name']}"
                                for r in status.get('resources', [])),
        }
    return inventory


def cmd_baseline(args) -> int:
    _, site, _ = site_inputs(args)
    namespace = resolve_argocd_namespace(args, site)
    inventory = coco_inventory(Oc(), namespace, site['argocd']['application'])
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(inventory, indent=2, sort_keys=True) + '\n')
    unhealthy = {k: (v['sync'], v['health']) for k, v in inventory.items() if (v['sync'], v['health']) != ('Synced', 'Healthy')}
    print(f'Saved {len(inventory)} CoCo Applications to {args.output}')
    if unhealthy:
        print('Not Synced/Healthy:', unhealthy)
    return 0


def compare_inventories(before: dict, after: dict) -> list[str]:
    problems = []
    for name in sorted(set(before) | set(after)):
        if name not in after:
            problems.append(f'{name}: Application disappeared')
            continue
        if name not in before:
            problems.append(f'{name}: new CoCo-side Application')
            continue
        old, new = before[name], after[name]
        if old['revision'] != new['revision']:
            problems.append(f"{name}: revision {old['revision']} -> {new['revision']}")
        if (new['sync'], new['health']) != ('Synced', 'Healthy'):
            problems.append(f"{name}: now {new['sync']}/{new['health']}")
        added = sorted(set(new['resources']) - set(old['resources']))
        removed = sorted(set(old['resources']) - set(new['resources']))
        if added or removed:
            problems.append(f'{name}: resources changed (+{added} -{removed})')
    return problems


def cmd_compare(args) -> int:
    _, site, _ = site_inputs(args)
    namespace = resolve_argocd_namespace(args, site)
    before = json.loads(args.baseline.read_text())
    after = coco_inventory(Oc(), namespace, site['argocd']['application'])
    problems = compare_inventories(before, after)
    for problem in problems:
        print('CHANGED', problem)
    print('CoCo ownership matches the baseline' if not problems else f'{len(problems)} difference(s) from the baseline')
    return 1 if problems else 0


def classify(resource: dict, live: dict | None, values: dict) -> tuple[str, str]:
    """Return (class, reason): DELETE, RETAIN, PLATFORM (stop) or DATA (stop)."""
    namespaces = {values['namespaces']['workload'], values['namespaces']['publisher']}
    operator_ns = values['rhoai-serving']['operator']['namespace']
    kind, name, namespace = resource['kind'], resource['name'], resource.get('namespace')
    options = ((live or {}).get('metadata', {}).get('annotations', {}) or {}).get('argocd.argoproj.io/sync-options', '')
    retained = 'Delete=false' in options
    if namespace:
        if namespace not in namespaces | {operator_ns}:
            return 'PLATFORM', f'namespace {namespace} is not Inference-owned'
    elif kind == 'Namespace':
        if name not in namespaces | {operator_ns}:
            return 'PLATFORM', f'namespace {name} is not Inference-owned'
    elif kind in ('ClusterRole', 'ClusterRoleBinding'):
        if not name.startswith(CLUSTER_NAME_PREFIX):
            return 'PLATFORM', f'cluster RBAC {name} lacks the {CLUSTER_NAME_PREFIX} prefix'
    elif kind != 'DataScienceCluster':
        return 'PLATFORM', f'unexpected cluster-scoped kind {kind}'
    if retained:
        return 'RETAIN', 'Delete=false'
    if kind in ('PersistentVolumeClaim', 'PersistentVolume'):
        return 'DATA', 'data volume without Delete=false'
    if kind in ('Namespace', 'DataScienceCluster', 'Subscription', 'OperatorGroup'):
        return 'DATA', f'{kind} would be deleted with everything inside it'
    return 'DELETE', ''


def prune_preview(oc: Oc, site: dict, values: dict, namespace: str) -> tuple[list[tuple], bool]:
    app = oc.json('applications.argoproj.io', site['argocd']['application'], '-n', namespace)
    if not app:
        raise SystemExit(f"Application {site['argocd']['application']} not found in {namespace}")
    rows = []
    for resource in app.get('status', {}).get('resources', []):
        group = resource.get('group', '')
        kind = resource['kind']
        live = None
        if kind != 'Secret':  # never read Secret objects
            ref = f"{kind}.{group}" if group else kind
            args = [ref, resource['name']] + (['-n', resource['namespace']] if resource.get('namespace') else [])
            live = oc.json(*args)
        cls, reason = classify(resource, live, values)
        rows.append((cls, f"{group}/{kind}", resource.get('namespace', ''), resource['name'], reason))
    safe = not any(r[0] in ('PLATFORM', 'DATA') for r in rows)
    return rows, safe


def print_preview(rows: list[tuple], safe: bool) -> None:
    for row in sorted(rows):
        print(f'  {row[0]:8} {row[1]:<52} {row[2]:<28} {row[3]:<40} {row[4]}')
    counts = {c: sum(r[0] == c for r in rows) for c in ('DELETE', 'RETAIN', 'PLATFORM', 'DATA')}
    print(f"Prune preview: {counts['DELETE']} delete, {counts['RETAIN']} retain, "
          f"{counts['PLATFORM']} platform, {counts['DATA']} unretained data")
    if not safe:
        print('STOP: the prune list includes platform resources or unretained data. Nothing was deleted.')


def cmd_prune_preview(args) -> int:
    _, site, values = site_inputs(args)
    namespace = resolve_argocd_namespace(args, site)
    rows, safe = prune_preview(Oc(), site, values, namespace)
    print_preview(rows, safe)
    return 0 if safe else 1


def cmd_remove(args) -> int:
    _, site, values = site_inputs(args)
    namespace = resolve_argocd_namespace(args, site)
    oc = Oc()
    rows, safe = prune_preview(oc, site, values, namespace)
    print_preview(rows, safe)
    if not safe:
        return 1
    if not args.yes:
        print('Re-run with --yes to delete only the Inference Application (retained resources stay).')
        return 0
    oc.run('delete', 'applications.argoproj.io', site['argocd']['application'], '-n', namespace, '--wait=true',
           '--timeout=15m')
    oc.run('delete', 'appprojects.argoproj.io', site['argocd']['project'], '-n', namespace, '--ignore-not-found')
    print('Removed the Inference Application. Retained:')
    for row in rows:
        if row[0] == 'RETAIN':
            print(f'  {row[1]} {row[2]}/{row[3]}')
    print('Purging retained data is a separate manual step (docs/runbook.md, "Purge retained data").')
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or '').split('\n\n')[0])
    sub = parser.add_subparsers(dest='command', required=True)

    def add(name, func, helptext):
        p = sub.add_parser(name, help=helptext)
        p.add_argument('--site', required=True, type=Path)
        p.add_argument('--argocd-namespace')
        p.set_defaults(func=func)
        return p

    p = add('render-app', cmd_render_app, 'print AppProject and Application')
    p.add_argument('--allow-branch', action='store_true')
    p = add('install', cmd_install, 'preflight, then apply the pinned Application')
    p.add_argument('--state-dir', default=os.environ.get('STATE_DIR', str(ROOT / '.private/state')))
    p.add_argument('--capture', action='store_true', help='save the preflight snapshot as evidence')
    p.add_argument('--dry-run', action='store_true')
    p.add_argument('--allow-branch', action='store_true')
    p = add('set-revision', cmd_set_revision, 'change only the Inference revision')
    p.add_argument('--revision', required=True)
    p.add_argument('--allow-branch', action='store_true')
    p = add('baseline', cmd_baseline, 'save CoCo Argo ownership')
    p.add_argument('--output', type=Path, required=True)
    p = add('compare', cmd_compare, 'compare CoCo Argo ownership with a baseline')
    p.add_argument('--baseline', type=Path, required=True)
    add('prune-preview', cmd_prune_preview, 'list what removal would delete or retain')
    p = add('remove', cmd_remove, 'remove only the Inference Application')
    p.add_argument('--yes', action='store_true')
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == '__main__':
    sys.exit(main())
