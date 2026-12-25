#!/usr/bin/env python3
"""Inference readiness check: verify every CoCo-supplied input before enabling Inference.

The check is read-only. Against a live cluster it only runs ``oc get`` (and
``oc whoami``/``oc version``) and never requests Secret objects. It can also run
against a captured snapshot directory, which is how the local checks and unit
tests exercise it without cluster access.

Exit status: 0 = ready (warnings allowed), 1 = a prerequisite is missing,
2 = usage or environment error.
"""
from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import json
import os
import re
import subprocess
import sys
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
RETRY = 'Fix the input, then rerun: make preflight SITE={site}'

# Resources the check may read. Secrets are deliberately absent.
READABLE = {
    'customresourcedefinitions', 'patterns.gitops.hybrid-cloud-patterns.io',
    'applications.argoproj.io', 'appprojects.argoproj.io', 'runtimeclasses',
    'kataconfigs.kataconfiguration.openshift.io', 'machineconfigpools.machineconfiguration.openshift.io',
    'nodes', 'pods', 'storageclasses', 'kbsconfigs.confidentialcontainers.org', 'routes.route.openshift.io',
    'configmaps', 'clustersecretstores.external-secrets.io', 'clusterserviceversions.operators.coreos.com',
    'subscriptions.operators.coreos.com', 'datascienceclusters.datasciencecluster.opendatahub.io',
    'deployments', 'namespaces', 'clusterversions.config.openshift.io',
}

REQUIRED_CRDS = {
    'applications.argoproj.io': ('Argo CD', 'CoCo (VP Operator / OpenShift GitOps)'),
    'appprojects.argoproj.io': ('Argo CD', 'CoCo (VP Operator / OpenShift GitOps)'),
    'patterns.gitops.hybrid-cloud-patterns.io': ('Validated Patterns Operator', 'CoCo (VP Operator)'),
    'subscriptions.operators.coreos.com': ('OLM', 'OpenShift'),
    'clusterserviceversions.operators.coreos.com': ('OLM', 'OpenShift'),
    'kataconfigs.kataconfiguration.openshift.io': ('OpenShift sandboxed containers', 'CoCo (OSC)'),
    'kbsconfigs.confidentialcontainers.org': ('Trustee operator', 'CoCo (Trustee)'),
    'externalsecrets.external-secrets.io': ('External Secrets', 'CoCo (ESO)'),
    'clustersecretstores.external-secrets.io': ('External Secrets', 'CoCo (ESO)'),
    'clusterpolicies.nvidia.com': ('NVIDIA GPU operator', 'CoCo (GPU infrastructure)'),
}
SERVING_CRDS = ('datascienceclusters.datasciencecluster.opendatahub.io',
                'llminferenceservices.serving.kserve.io', 'llminferenceserviceconfigs.serving.kserve.io')
RECORDED_OPERATORS = ('patterns-operator', 'openshift-gitops-operator', 'sandboxed-containers-operator',
                      'trustee-operator', 'gpu-operator-certified', 'rhods-operator', 'nfd',
                      'openshift-external-secrets-operator', 'lvms-operator')


class EnvironmentProblem(Exception):
    """The check could not run (distinct from a missing prerequisite)."""


# --------------------------------------------------------------------------- cluster access
class LiveCluster:
    """Read-only ``oc`` wrapper. Optionally records every response as a snapshot."""

    def __init__(self, oc: str = 'oc', capture: Path | None = None):
        self.oc = oc
        self.capture = capture
        if capture:
            capture.mkdir(parents=True, exist_ok=True)

    def _run(self, args: list[str]) -> str:
        if args[0] not in ('get', 'whoami', 'version'):
            raise AssertionError('preflight may only read the cluster')
        try:
            done = subprocess.run([self.oc, *args], capture_output=True, text=True, timeout=120)
        except FileNotFoundError as error:
            raise EnvironmentProblem(f'{self.oc} not found; install the OpenShift CLI') from error
        if done.returncode != 0:
            raise subprocess.CalledProcessError(done.returncode, args, done.stdout, done.stderr)
        return done.stdout

    def identity(self) -> str:
        try:
            return self._run(['whoami']).strip()
        except subprocess.CalledProcessError as error:
            raise EnvironmentProblem('Not logged in to a cluster (oc whoami failed); check KUBECONFIG') from error

    def version(self) -> dict:
        try:
            return json.loads(self._run(['version', '-o', 'json']))
        except subprocess.CalledProcessError:
            return {}

    def list(self, resource: str, namespace: str | None = None) -> list[dict] | None:
        """Return items, [] when none exist, or None when the API is not served."""
        if resource not in READABLE:
            raise AssertionError(f'{resource} is not on the preflight read allowlist')
        args = ['get', resource, '-o', 'json']
        args += ['-n', namespace] if namespace else (['-A'] if resource in NAMESPACED else [])
        try:
            items = json.loads(self._run(args)).get('items', [])
        except subprocess.CalledProcessError as error:
            if "the server doesn't have a resource type" in (error.stderr or ''):
                items = None
            else:
                raise EnvironmentProblem(f'oc get {resource} failed: {(error.stderr or "").strip()}') from error
        if self.capture is not None:
            name = resource + (f'@{namespace}' if namespace else '') + '.json'
            payload = {'served': items is not None, 'items': items or []}
            (self.capture / name).write_text(json.dumps(payload, indent=1, sort_keys=True) + '\n')
        return items


NAMESPACED = {'applications.argoproj.io', 'appprojects.argoproj.io', 'pods', 'configmaps', 'deployments',
              'kbsconfigs.confidentialcontainers.org', 'routes.route.openshift.io',
              'clusterserviceversions.operators.coreos.com', 'subscriptions.operators.coreos.com'}


class SnapshotCluster:
    """Snapshot directory: ``<resource>[@<namespace>].json`` = {served, items}.

    A namespaced list without ``@namespace`` holds objects from all namespaces;
    namespace-filtered reads fall back to it. A missing file means the API is
    not served (None), matching a cluster without that CRD.
    """

    def __init__(self, directory: Path):
        if not directory.is_dir():
            raise EnvironmentProblem(f'Snapshot directory {directory} does not exist')
        self.directory = directory
        meta = directory / 'cluster.json'
        self.meta = json.loads(meta.read_text()) if meta.exists() else {}

    def identity(self) -> str:
        return self.meta.get('identity', 'snapshot')

    def version(self) -> dict:
        return self.meta.get('version', {})

    def _load(self, name: str):
        path = self.directory / name
        if not path.exists():
            return None
        data = json.loads(path.read_text())
        return data['items'] if data.get('served', True) else None

    def list(self, resource: str, namespace: str | None = None) -> list[dict] | None:
        if resource not in READABLE:
            raise AssertionError(f'{resource} is not on the preflight read allowlist')
        if namespace:
            items = self._load(f'{resource}@{namespace}.json')
            if items is not None:
                return items
        items = self._load(f'{resource}.json')
        if items is None or not namespace:
            return items
        return [i for i in items if i.get('metadata', {}).get('namespace') == namespace]


# --------------------------------------------------------------------------- results
@dataclass
class Result:
    id: str
    category: str
    status: str  # PASS | FAIL | WARN | INFO
    summary: str
    owner: str = ''
    remediation: str = ''
    details: dict = field(default_factory=dict)


class Report:
    def __init__(self, site: str):
        self.site = site
        self.results: list[Result] = []
        self.recorded: dict = {}

    def add(self, check_id, category, ok, summary, owner='', remediation='', status=None, **details):
        status = status or ('PASS' if ok else 'FAIL')
        self.results.append(Result(check_id, category, status, summary, owner, remediation, details))
        return ok

    @property
    def failed(self) -> list[Result]:
        return [r for r in self.results if r.status == 'FAIL']

    def as_dict(self) -> dict:
        return {
            'site': self.site,
            'ready': not self.failed,
            'counts': {s: sum(r.status == s for r in self.results) for s in ('PASS', 'FAIL', 'WARN', 'INFO')},
            'recorded': self.recorded,
            'results': [asdict(r) for r in self.results],
        }

    def text(self) -> str:
        lines = [f'Inference preflight for site {self.site}']
        for r in self.results:
            lines.append(f'  [{r.status:4}] {r.id:<28} {r.summary}')
            if r.status in ('FAIL', 'WARN') and r.remediation:
                lines.append(f'         owner: {r.owner or "-"}; fix: {r.remediation}')
        counts = self.as_dict()['counts']
        lines.append(f"Result: {'READY' if not self.failed else 'NOT READY'} "
                     f"({counts['PASS']} pass, {counts['FAIL']} fail, {counts['WARN']} warn)")
        if self.failed:
            lines.append('Missing prerequisites: ' + ', '.join(r.id for r in self.failed))
            lines.append('Nothing was applied. ' + RETRY.format(site=self.site))
        return '\n'.join(lines)


# --------------------------------------------------------------------------- helpers
def condition(obj: dict, kind: str, status: str = 'True') -> bool:
    return any(c.get('type') == kind and c.get('status') == status
               for c in obj.get('status', {}).get('conditions', []))


def named(items: list[dict] | None, name: str, namespace: str | None = None) -> dict | None:
    for item in items or []:
        meta = item.get('metadata', {})
        if meta.get('name') == name and (namespace is None or meta.get('namespace') == namespace):
            return item
    return None


def quantity(value) -> int:
    try:
        return int(str(value))
    except ValueError:
        return 0


def merge(base: dict, extra: dict) -> dict:
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            merge(base[key], value)
        else:
            base[key] = value
    return base


def load_site(site_dir: Path) -> tuple[dict, dict]:
    site = yaml.safe_load((site_dir / 'site.yaml').read_text())
    values = yaml.safe_load((ROOT / 'charts/coco-inference/values.yaml').read_text())
    for name in ('rhoai-serving', 'model-publisher', 'confidential-qwen'):
        sub = yaml.safe_load((ROOT / f'charts/coco-inference/charts/{name}/values.yaml').read_text())
        values[name] = merge(sub, values.get(name) or {})
    for value_file in site['source'].get('valueFiles', []):
        path = ROOT / value_file
        if not path.is_file():
            raise EnvironmentProblem(f'Site value file {value_file} does not exist')
        merge(values, yaml.safe_load(path.read_text()) or {})
    return site, values


def initdata_digest(encoded: str) -> tuple[str, str] | None:
    """Return (sha256 digest, KBS URL) for gzip+base64 initdata, as Kata computes it."""
    try:
        raw = gzip.decompress(base64.b64decode(encoded))
    except Exception:  # noqa: BLE001 - any decoding error means unusable input
        return None
    try:
        document = tomllib.loads(raw.decode())
        url = tomllib.loads(document['data']['cdh.toml'])['kbc']['url']
    except Exception:  # noqa: BLE001
        url = ''
    return hashlib.sha256(raw).hexdigest(), url


def texts(value) -> list[str]:
    """Strings in a value, recursively decoding base64url/base64 JSON payloads."""
    found = []
    if isinstance(value, dict):
        for item in value.values():
            found += texts(item)
    elif isinstance(value, list):
        for item in value:
            found += texts(item)
    elif isinstance(value, str):
        found.append(value)
        if re.fullmatch(r'[A-Za-z0-9_\-+/=]{16,}', value):
            for decoder in (base64.urlsafe_b64decode, base64.b64decode):
                try:
                    decoded = decoder(value + '=' * (-len(value) % 4)).decode()
                    found += texts(json.loads(decoded))
                    break
                except Exception:  # noqa: BLE001
                    continue
        elif value.lstrip().startswith(('{', '[')):
            try:
                found += texts(json.loads(value))
            except ValueError:
                pass
    return found


def argo_owner(obj: dict) -> str | None:
    meta = obj.get('metadata', {})
    tracking = meta.get('annotations', {}).get('argocd.argoproj.io/tracking-id', '')
    if tracking:
        return tracking.split(':', 1)[0]
    return meta.get('labels', {}).get('app.kubernetes.io/instance')


# --------------------------------------------------------------------------- checks
def run_checks(cluster, site: dict, values: dict, site_name: str) -> Report:
    report = Report(site_name)
    coco = site['coco']
    trustee = coco['trustee']
    serving = values['rhoai-serving']
    qwen = values['confidential-qwen']
    publisher = values['model-publisher']
    namespaces = values['namespaces']
    inference_namespaces = {namespaces['workload'], namespaces['publisher']}
    app_name = site['argocd']['application']

    report.recorded['identity'] = cluster.identity()
    version = cluster.version()
    report.recorded['openshift'] = version.get('openshiftVersion', 'unknown')
    report.recorded['kubernetes'] = version.get('serverVersion', {}).get('gitVersion', 'unknown')

    # --- static, repository-side inputs --------------------------------------------------
    revision = str(site['source'].get('targetRevision', ''))
    pinned = bool(re.fullmatch(r'[0-9a-f]{40}', revision) or re.fullmatch(r'v?\d+\.\d+\.\d+(-[\w.]+)?', revision))
    report.add('input.source-pinned', 'Inference input', pinned,
               f'Application revision {revision!r} is ' + ('pinned' if pinned else 'not an immutable commit or tag'),
               'Inference', 'Set source.targetRevision in site.yaml to a full commit SHA or release tag')
    report.add('input.runtime-class-consistent', 'Inference input',
               qwen['runtimeClassName'] == coco['runtimeClass'],
               f"Workload runtime class {qwen['runtimeClassName']!r} matches the CoCo input {coco['runtimeClass']!r}",
               'Inference', 'Set confidential-qwen.runtimeClassName to the CoCo-supplied runtime class')
    identity = None
    if qwen.get('enabled'):
        identity = initdata_digest(qwen.get('guest', {}).get('initdata', ''))
        report.add('input.measured-identity', 'Inference input', identity is not None,
                   'Measured guest initdata is present' if identity else 'confidential-qwen.guest.initdata missing or invalid',
                   'Inference', 'Run scripts/prepare/measure.sh and add values-generated.yaml to source.valueFiles')
        digest_ok = bool(re.search(r'@sha256:[0-9a-f]{64}$', qwen.get('images', {}).get('initializer') or ''))
        report.add('input.initializer-digest', 'Inference input', digest_ok,
                   'Initializer image is an immutable digest' if digest_ok else 'Initializer image digest missing',
                   'Inference', 'Run scripts/prepare/build-initializer.sh or supply the reviewed digest')
        backend_ok = qwen.get('distribution', {}).get('backend', 'http') == 'http'
        report.add('input.distribution', 'Inference input', backend_ok,
                   'Model distribution uses the pilot HTTP archive path', 'Inference',
                   'Set distribution.backend=http; S3/ODF is deferred for the pilot')

    # --- APIs -----------------------------------------------------------------------------
    crds = cluster.list('customresourcedefinitions') or []
    def crd_established(name):
        crd = named(crds, name)
        return bool(crd and condition(crd, 'Established'))
    for name, (component, owner) in REQUIRED_CRDS.items():
        report.add(f'api.{name.split(".")[0]}', 'API', crd_established(name),
                   f'{name} ({component}) is established' if crd_established(name) else f'{name} ({component}) is not served',
                   owner, f'Install/finish the CoCo pattern so {component} serves {name}')

    # --- Validated Patterns and Argo CD --------------------------------------------------
    patterns = cluster.list('patterns.gitops.hybrid-cloud-patterns.io') or []
    report.add('coco.pattern', 'CoCo deployment', len(patterns) == 1,
               f'{len(patterns)} Pattern resource(s) found' + (f": {patterns[0]['metadata']['name']}" if patterns else ''),
               'CoCo', 'Install CoCo with its operator-managed Pattern (./pattern.sh make install); exactly one is allowed')
    argo_ns = site['argocd'].get('namespace', 'auto')
    coco_apps: list[dict] = []
    if patterns:
        pattern = patterns[0]
        spec = pattern.get('spec', {})
        cluster_group = spec.get('clusterGroupName', '')
        report.recorded['pattern'] = {
            'name': pattern['metadata']['name'], 'namespace': pattern['metadata'].get('namespace'),
            'clusterGroupName': cluster_group,
            'repo': spec.get('gitSpec', {}).get('targetRepo'), 'revision': spec.get('gitSpec', {}).get('targetRevision'),
            'status': pattern.get('status', {}).get('lastStep') or pattern.get('status', {}).get('version'),
        }
        root_app = f"{pattern['metadata']['name']}-{cluster_group}"
        candidates = [argo_ns] if argo_ns != 'auto' else ['vp-gitops', 'openshift-gitops']
        for candidate in candidates:
            apps = cluster.list('applications.argoproj.io', candidate) or []
            if named(apps, root_app) or (argo_ns != 'auto' and apps):
                argo_ns, coco_apps = candidate, apps
                break
        found = bool(coco_apps)
        report.add('coco.argocd-namespace', 'CoCo deployment', found,
                   f'CoCo Applications found in {argo_ns}' if found else f'ClusterGroup Application {root_app} not found in {candidates}',
                   'CoCo', 'Wait for the VP Operator to create the ClusterGroup Application, or set argocd.namespace')
    report.recorded['argocdNamespace'] = argo_ns
    own_apps = [a for a in coco_apps if a['metadata']['name'] == app_name]
    coco_apps = [a for a in coco_apps if a['metadata']['name'] != app_name]
    for required in coco.get('requiredApplications', []):
        app = named(coco_apps, required)
        sync = (app or {}).get('status', {}).get('sync', {}).get('status', 'Missing')
        health = (app or {}).get('status', {}).get('health', {}).get('status', 'Missing')
        report.add(f'coco.app.{required}', 'CoCo deployment', sync == 'Synced' and health == 'Healthy',
                   f'CoCo Application {required}: {sync}/{health}', 'CoCo',
                   f'Wait for or repair the CoCo Application {required} in {argo_ns}; do not modify it from Inference')
    report.recorded['cocoApplications'] = {
        a['metadata']['name']: {
            'revision': a.get('status', {}).get('sync', {}).get('revision'),
            'sync': a.get('status', {}).get('sync', {}).get('status'),
            'health': a.get('status', {}).get('health', {}).get('status'),
        } for a in coco_apps}
    if own_apps:
        report.add('inference.app-exists', 'Ownership', True,
                   f'Inference Application {app_name} already exists (update or reinstall)', status='INFO')

    # --- confidential runtime and node rollout -------------------------------------------
    runtime = named(cluster.list('runtimeclasses'), coco['runtimeClass'])
    report.add('runtime.runtimeclass', 'Runtime', runtime is not None,
               f"RuntimeClass {coco['runtimeClass']} " + ('exists' if runtime else 'is missing'),
               'CoCo (OSC/Kata)', 'Finish the OSC KataConfig GPU rollout that creates the confidential runtime class')
    kataconfigs = cluster.list('kataconfigs.kataconfiguration.openshift.io') or []
    in_progress = [k['metadata']['name'] for k in kataconfigs if condition(k, 'InProgress')]
    report.add('runtime.kataconfig', 'Runtime', bool(kataconfigs) and not in_progress,
               'KataConfig installed' + (f'; still in progress: {in_progress}' if in_progress else '') if kataconfigs else 'No KataConfig',
               'CoCo (OSC)', 'Wait for the KataConfig rollout to complete')
    pools = cluster.list('machineconfigpools.machineconfiguration.openshift.io') or []
    unsettled = [p['metadata']['name'] for p in pools
                 if not condition(p, 'Updated') or condition(p, 'Degraded') or condition(p, 'Updating')]
    report.add('runtime.node-rollout', 'Runtime', not unsettled,
               'All MachineConfigPools updated' if not unsettled else f'MachineConfigPools still rolling out: {unsettled}',
               'CoCo', 'Wait for node configuration rollouts (MachineConfig/KubeletConfig) to finish')

    # --- nodes and GPU capacity -----------------------------------------------------------
    nodes = cluster.list('nodes') or []
    wanted = coco.get('nodeLabels', {})
    gpu = coco['gpuResource']
    eligible = []
    for node in nodes:
        labels = node['metadata'].get('labels', {})
        ready = condition(node, 'Ready') and not node.get('spec', {}).get('unschedulable')
        if ready and all(labels.get(k) == v for k, v in wanted.items()):
            eligible.append(node)
    report.add('node.labels', 'Node', bool(eligible),
               f'{len(eligible)} ready node(s) carry {sorted(wanted)}' if eligible
               else f'No ready, schedulable node carries all of {wanted}',
               'CoCo (NFD/GPU operator)', 'Wait for node discovery and GPU operator labelling; check NFD rules and firmware')
    pods = cluster.list('pods') or []
    capacity = {}
    consumers = []
    for node in eligible:
        name = node['metadata']['name']
        allocatable = quantity(node.get('status', {}).get('allocatable', {}).get(gpu, 0))
        used = 0
        for pod in pods:
            if pod.get('spec', {}).get('nodeName') != name or pod.get('status', {}).get('phase') in ('Succeeded', 'Failed'):
                continue
            requested = sum(quantity(c.get('resources', {}).get('limits', {}).get(gpu, 0))
                            for c in pod['spec'].get('containers', []))
            if requested:
                used += requested
                consumers.append(f"{pod['metadata']['namespace']}/{pod['metadata']['name']}")
        capacity[name] = {'allocatable': allocatable, 'used': used, 'free': allocatable - used}
    free = sum(v['free'] for v in capacity.values())
    report.add('node.gpu-allocatable', 'Node', any(v['allocatable'] > 0 for v in capacity.values()),
               f'{gpu} allocatable on eligible nodes: {sum(v["allocatable"] for v in capacity.values())}',
               'CoCo (GPU infrastructure)', f'Configure the GPU operator/sandbox device plugin to expose {gpu}')
    report.add('node.gpu-free', 'Node', free >= 1,
               f'{free} free {gpu}' + (f'; in use by {consumers}' if consumers else ''),
               'Site operator', 'Free a confidential GPU. Preflight never stops existing inference; do it explicitly')
    report.recorded['gpuCapacity'] = capacity

    # --- storage --------------------------------------------------------------------------
    classes = cluster.list('storageclasses') or []
    wanted_classes = set()
    if qwen.get('enabled'):
        wanted_classes.add(qwen['storage']['className'])
    if publisher.get('enabled'):
        wanted_classes.add(publisher['storageClass'])
    for storage_class in sorted(wanted_classes):
        found = named(classes, storage_class)
        report.add(f'storage.{storage_class}', 'Storage', found is not None,
                   f'StorageClass {storage_class} ' + (f"exists ({found.get('provisioner')})" if found else 'is missing'),
                   'CoCo (shared storage)', 'Ask the CoCo owner for a class with raw Block and ReadWriteOncePod, or set the site value')
    if wanted_classes:
        report.add('storage.block-rwop', 'Storage', True,
                   'Raw Block + ReadWriteOncePod support is not visible from the API; verified by the cluster test (A3)',
                   'CoCo (shared storage)', 'Confirm with a disposable Block/RWOP claim during cluster testing', status='WARN')

    # --- Trustee / KBS --------------------------------------------------------------------
    tns = trustee['namespace']
    kbs = named(cluster.list('kbsconfigs.confidentialcontainers.org', tns), trustee['kbsConfig'], tns)
    report.add('trustee.kbsconfig', 'Trustee/KBS', kbs is not None,
               f"KbsConfig {tns}/{trustee['kbsConfig']} " + ('exists' if kbs else 'is missing'),
               'CoCo (Trustee)', 'Wait for the CoCo trustee Application to create KbsConfig')
    route = named(cluster.list('routes.route.openshift.io', tns), trustee['kbsRoute'], tns)
    report.add('trustee.kbs-endpoint', 'Trustee/KBS', route is not None,
               f"KBS endpoint route {tns}/{trustee['kbsRoute']}: " + (route.get('spec', {}).get('host', '?') if route else 'missing'),
               'CoCo (Trustee)', 'Wait for the CoCo trustee Application to expose the KBS route')
    init_ns = trustee['initdataConfigMap']['namespace']
    base_initdata = named(cluster.list('configmaps', init_ns), trustee['initdataConfigMap']['name'], init_ns)
    report.add('trustee.base-initdata', 'Trustee/KBS', base_initdata is not None,
               f"CoCo initdata {init_ns}/{trustee['initdataConfigMap']['name']} " + ('exists' if base_initdata else 'is missing'),
               'CoCo (imperative initdata)', 'Wait for the CoCo imperative job to generate initdata (KBS URL and certificate)')
    stores = cluster.list('clustersecretstores.external-secrets.io') or []
    store = named(stores, coco['secretStore']['name'])
    report.add('secrets.store', 'Secrets', bool(store and condition(store, 'Ready')),
               f"ClusterSecretStore {coco['secretStore']['name']} " + ('ready' if store and condition(store, 'Ready') else 'not ready'),
               'CoCo (Vault/ESO)', 'Wait for Vault to unseal and the CoCo ClusterSecretStore to become Ready')
    configmaps = cluster.list('configmaps', tns) or []
    rvps = named(configmaps, trustee['rvpsConfigMap'], tns)
    rvps_text = '\n'.join(texts((rvps or {}).get('data', {})))
    report.add('trustee.rvps', 'Trustee/KBS', rvps is not None and 'snp_launch_measurement' in rvps_text,
               'RVPS reference values include snp_launch_measurement' if rvps is not None and 'snp_launch_measurement' in rvps_text
               else 'RVPS reference values lack snp_launch_measurement',
               'CoCo (Trustee reference values)', 'Load firmware reference values through the normal CoCo values-secret workflow')
    if qwen.get('enabled'):
        resource = trustee['secretResource']
        listed = resource in (kbs or {}).get('spec', {}).get('kbsSecretResources', [])
        report.add('trustee.secret-resource', 'Trustee/KBS', listed,
                   f'KBS secret resource {resource} ' + ('is published' if listed else 'is not in KbsConfig.spec.kbsSecretResources'),
                   'CoCo (Trustee)', 'Submit platform-requests/ to the CoCo owner (Vault entry + Trustee resource)')
        policy = named(configmaps, trustee['resourcePolicyConfigMap'], tns)
        policy_text = json.dumps((policy or {}).get('data', {}))
        bound = resource in policy_text and bool(identity and identity[0] in policy_text)
        report.add('trustee.workload-binding', 'Trustee/KBS', bound,
                   'Resource policy binds the key to the measured identity' if bound
                   else 'Resource policy has no binding for this resource and measured identity (decision D2)',
                   'CoCo (Trustee)', 'Ask the CoCo owner to publish the generated binding (docs/platform-decisions.md D2)',
                   status=None if bound or trustee.get('requireWorkloadBinding', True) else 'WARN')
        rvps_ok = bool(identity and identity[0] in rvps_text)
        report.add('trustee.workload-initdata', 'Trustee/KBS', rvps_ok,
                   'RVPS includes the measured initdata digest' if rvps_ok else 'RVPS lacks the measured initdata digest (decision D1)',
                   'CoCo (Trustee)', 'Ask the CoCo owner to enrol the generated initdata digest (docs/platform-decisions.md D1)')
        if identity and base_initdata:
            try:
                current = tomllib.loads(base_initdata['data']['cdh.toml'])['kbc']['url']
            except Exception:  # noqa: BLE001
                current = ''
            report.add('trustee.kbs-url-drift', 'Trustee/KBS', identity[1] == current,
                       'Measured identity uses the current KBS URL' if identity[1] == current
                       else f'Measured identity KBS URL {identity[1]!r} differs from CoCo {current!r}',
                       'Inference', 'Regenerate the measured identity (scripts/prepare/measure.sh) and resubmit the binding')

    # --- serving controller ownership ----------------------------------------------------
    csvs = cluster.list('clusterserviceversions.operators.coreos.com') or []
    subs = cluster.list('subscriptions.operators.coreos.com') or []
    rhoai_csvs = sorted({c['metadata']['name'] for c in csvs if c['metadata']['name'].startswith('rhods-operator.')})
    rhoai_subs = [s for s in subs if s.get('spec', {}).get('name') in ('rhods-operator', 'opendatahub-operator')]
    foreign_subs = [f"{s['metadata']['namespace']}/{s['metadata']['name']}" for s in rhoai_subs if argo_owner(s) != app_name]
    dscs = cluster.list('datascienceclusters.datasciencecluster.opendatahub.io') or []
    foreign_dscs = [d['metadata']['name'] for d in dscs if argo_owner(d) != app_name]
    deployments = cluster.list('deployments', 'kserve') or []
    upstream_kserve = [d for d in deployments if d['metadata']['name'] == 'kserve-controller-manager'
                       and d.get('spec', {}).get('replicas', 1) != 0]
    report.add('serving.no-upstream-kserve', 'Serving', not upstream_kserve,
               'No competing upstream KServe controller' if not upstream_kserve else 'Upstream kserve-controller-manager is running',
               'Site operator', 'Retire the upstream KServe owner first (orphan its Applications; do not delete shared CRDs)')
    if serving['mode'] == 'managed':
        clean = not foreign_subs and not foreign_dscs
        report.add('serving.managed-no-existing', 'Serving', clean,
                   'No serving installation owned elsewhere; Inference will install the pinned RHOAI' if clean
                   else f'Existing serving installation owned elsewhere: subscriptions={foreign_subs} dsc={foreign_dscs}',
                   'Inference', 'Reuse it: set rhoai-serving.mode=existing in the site values (never install a second controller)')
    else:
        allowed = set(serving['existing']['allowedCSVs'])
        succeeded = {c['metadata']['name'] for c in csvs
                     if c['metadata']['name'].startswith('rhods-operator.') and c.get('status', {}).get('phase') == 'Succeeded'}
        report.add('serving.existing-version', 'Serving', bool(succeeded & allowed),
                   f'Installed RHOAI {sorted(succeeded) or "none"}; compatible {sorted(allowed)}',
                   'Serving owner', 'Install a compatible RHOAI release or switch to mode=managed when none exists')
        kserve_ok = len(dscs) == 1 and dscs[0].get('spec', {}).get('components', {}).get('kserve', {}).get('managementState') == 'Managed' \
            and condition(dscs[0], 'Ready')
        report.add('serving.existing-kserve', 'Serving', kserve_ok,
                   'Existing DataScienceCluster has KServe Managed and Ready' if kserve_ok else 'Existing DataScienceCluster/KServe not ready',
                   'Serving owner', 'Ask the serving owner to enable KServe in the DataScienceCluster')
        for name in SERVING_CRDS:
            report.add(f'serving.api.{name.split(".")[0]}', 'Serving', crd_established(name),
                       f'{name} is established' if crd_established(name) else f'{name} is not served',
                       'Serving owner', 'Wait for the existing RHOAI installation to serve the LLMInferenceService APIs')
    report.recorded['rhoai'] = {'csvs': rhoai_csvs, 'subscriptions': foreign_subs, 'datascienceclusters': [d['metadata']['name'] for d in dscs]}

    # --- Inference ownership conflicts -----------------------------------------------------
    conflicts = []
    for app in coco_apps:
        destination = app.get('spec', {}).get('destination', {}).get('namespace')
        managed = {r.get('namespace') for r in app.get('status', {}).get('resources', [])}
        if destination in inference_namespaces or managed & inference_namespaces:
            conflicts.append(app['metadata']['name'])
    report.add('ownership.no-competing-app', 'Ownership', not conflicts,
               'No other Argo Application manages the Inference namespaces' if not conflicts
               else f'Applications already manage the Inference namespaces: {conflicts}',
               'CoCo', 'Disable those CoCo-side Applications (orphaning retained data) before installing Inference')
    existing_ns = cluster.list('namespaces') or []
    foreign_ns = [n['metadata']['name'] for n in existing_ns
                  if n['metadata']['name'] in inference_namespaces and argo_owner(n) not in (None, app_name)]
    report.add('ownership.namespaces', 'Ownership', not foreign_ns,
               'Inference namespaces are free or already owned by Inference' if not foreign_ns
               else f'Namespaces owned by another Application: {foreign_ns}',
               'CoCo', 'Choose different Inference namespaces or retire the previous owner')

    # --- recorded versions -----------------------------------------------------------------
    report.recorded['operators'] = sorted({
        c['metadata']['name'] for c in csvs
        if c['metadata']['name'].split('.')[0] in RECORDED_OPERATORS and c.get('status', {}).get('phase') == 'Succeeded'})
    report.add('record.versions', 'Record', True,
               f"OpenShift {report.recorded['openshift']}; operators: {', '.join(report.recorded['operators']) or 'none'}",
               status='INFO')
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or '').split('\n\n')[0])
    parser.add_argument('--site', required=True, type=Path, help='site directory, e.g. sites/example-snp-gpu')
    source = parser.add_mutually_exclusive_group()
    source.add_argument('--snapshot', type=Path, help='read a captured snapshot instead of the live cluster')
    source.add_argument('--capture', type=Path, help='also save every live read as a snapshot (no Secrets are read)')
    parser.add_argument('--report', type=Path, help='write the JSON report here')
    parser.add_argument('--oc', default=os.environ.get('OC', 'oc'))
    args = parser.parse_args(argv)
    site_dir = args.site if args.site.is_absolute() else (Path.cwd() / args.site)
    try:
        site, values = load_site(site_dir)
        cluster = SnapshotCluster(args.snapshot) if args.snapshot else LiveCluster(args.oc, args.capture)
        report = run_checks(cluster, site, values, os.path.relpath(site_dir, ROOT))
    except EnvironmentProblem as error:
        print(f'preflight could not run: {error}', file=sys.stderr)
        return 2
    print(report.text())
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report.as_dict(), indent=2, sort_keys=True) + '\n')
    return 1 if report.failed else 0


if __name__ == '__main__':
    sys.exit(main())
