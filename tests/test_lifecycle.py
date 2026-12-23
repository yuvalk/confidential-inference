"""Install gate, independent revision changes, baseline comparison and prune preview."""
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / 'scripts'))
import lifecycle  # noqa: E402
import preflight  # noqa: E402
from helpers import PIN, ROOT, TempSite  # noqa: E402
from support import fixture  # noqa: E402

FAKE_OC = str(HERE / 'support/fake_oc.py')


class FakeCluster:
    def __init__(self, snapshot):
        self.dir = Path(tempfile.mkdtemp())
        fixture.write_snapshot(self.dir / 'snapshot', snapshot)
        self.log = self.dir / 'oc.log'
        self.log.touch()
        self.saved = {k: os.environ.get(k) for k in ('OC', 'FAKE_SNAPSHOT', 'FAKE_LOG')}

    def __enter__(self):
        os.environ.update(OC=FAKE_OC, FAKE_SNAPSHOT=str(self.dir / 'snapshot'), FAKE_LOG=str(self.log))
        return self

    def __exit__(self, *exc):
        for key, value in self.saved.items():
            os.environ.pop(key, None) if value is None else os.environ.__setitem__(key, value)
        shutil.rmtree(self.dir, ignore_errors=True)

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def add(self, name, items):
        (self.dir / 'snapshot' / f'{name}.json').write_text(json.dumps({'served': True, 'items': items}))


def quiet(func, *args):
    with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
        status = func(*args)
    return status, out.getvalue() + err.getvalue()


class InstallGateTest(unittest.TestCase):
    def test_missing_prerequisite_stops_before_any_change(self):
        snapshot = fixture.ready_snapshot()
        fixture.MISSING['no-runtimeclass'][1](snapshot)
        with TempSite() as site, FakeCluster(snapshot) as cluster, tempfile.TemporaryDirectory() as state:
            status, output = quiet(lifecycle.main, ['install', '--site', str(site), '--state-dir', state])
            verbs = {call[0] for call in cluster.calls()}
        self.assertEqual(status, 1)
        self.assertIn('stopped before applying any resource', output)
        self.assertLessEqual(verbs, {'get', 'whoami', 'version'})

    def test_coco_not_installed_stops(self):
        with TempSite() as site, FakeCluster(fixture.bare_openshift_snapshot()) as cluster, tempfile.TemporaryDirectory() as state:
            status, output = quiet(lifecycle.main, ['install', '--site', str(site), '--state-dir', state])
            verbs = {call[0] for call in cluster.calls()}
        self.assertEqual(status, 1)
        self.assertIn('coco.pattern', output)
        self.assertLessEqual(verbs, {'get', 'whoami', 'version'})

    def test_ready_cluster_dry_runs_then_applies(self):
        with TempSite() as site, FakeCluster(fixture.ready_snapshot()) as cluster, tempfile.TemporaryDirectory() as state:
            status, output = quiet(lifecycle.main, ['install', '--site', str(site), '--state-dir', state])
            calls = cluster.calls()
            manifests = list(yaml.safe_load_all((Path(state) / 'application.yaml').read_text()))
        self.assertEqual(status, 0, output)
        mutating = [c for c in calls if c[0] not in ('get', 'whoami', 'version')]
        self.assertEqual(mutating[0][:2], ['apply', '--dry-run=server'])
        self.assertEqual(mutating[1][:1], ['apply'])
        self.assertEqual(len(mutating), 2)
        self.assertFalse(any(c[1] in ('secret', 'secrets') for c in calls if c[0] == 'get'))
        app = manifests[1]
        self.assertEqual(app['metadata']['namespace'], 'vp-gitops')
        self.assertEqual(app['spec']['source']['targetRevision'], PIN)

    def test_set_revision_patches_only_the_inference_application(self):
        with TempSite() as site, FakeCluster(fixture.ready_snapshot()) as cluster:
            status, _ = quiet(lifecycle.main, ['set-revision', '--site', str(site), '--argocd-namespace', 'vp-gitops',
                                               '--revision', 'b' * 40])
            calls = cluster.calls()
        self.assertEqual(status, 0)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][:3], ['patch', 'applications.argoproj.io', 'coco-inference'])


class ManifestTest(unittest.TestCase):
    def manifests(self, extra=None, revision=PIN):
        with TempSite(extra, {'source.targetRevision': revision}) as site:
            site_cfg, values = preflight.load_site(site)
            return values, lifecycle.application_manifests(site_cfg, values, 'vp-gitops')

    def test_branch_revision_refused(self):
        with self.assertRaises(SystemExit):
            self.manifests(revision='main')

    def test_project_restricts_destinations_and_kinds(self):
        _, (project, app) = self.manifests()
        destinations = {d['namespace'] for d in project['spec']['destinations']}
        self.assertEqual(destinations, {'rhoai-confidential-qwen', 'rhoai-model-publisher', 'redhat-ods-operator'})
        self.assertNotIn({'group': '*', 'kind': '*'}, project['spec']['clusterResourceWhitelist'])
        self.assertEqual(app['spec']['project'], project['metadata']['name'])
        self.assertEqual(app['spec']['source']['helm']['valueFiles'], ['../../sites/example-snp-gpu/values.yaml'])

    def test_existing_mode_cannot_touch_operator_namespace(self):
        _, (project, _) = self.manifests({'rhoai-serving': {'mode': 'existing'}})
        destinations = {d['namespace'] for d in project['spec']['destinations']}
        kinds = {k['kind'] for k in project['spec']['clusterResourceWhitelist'] + project['spec']['namespaceResourceWhitelist']}
        self.assertNotIn('redhat-ods-operator', destinations)
        self.assertFalse({'Subscription', 'OperatorGroup', 'DataScienceCluster'} & kinds)


class OwnershipTest(unittest.TestCase):
    def test_compare_detects_coco_changes(self):
        base = {'trustee': {'revision': 'r1', 'sync': 'Synced', 'health': 'Healthy', 'resources': ['a']}}
        self.assertEqual(lifecycle.compare_inventories(base, json.loads(json.dumps(base))), [])
        changed = json.loads(json.dumps(base))
        changed['trustee']['revision'] = 'r2'
        changed['trustee']['resources'] = ['a', 'b']
        problems = lifecycle.compare_inventories(base, changed)
        self.assertEqual(len(problems), 2)
        self.assertTrue(lifecycle.compare_inventories(base, {}))


class PrunePreviewTest(unittest.TestCase):
    def values(self):
        with TempSite() as site:
            return preflight.load_site(site)

    def test_classification(self):
        _, values = self.values()
        retained = {'metadata': {'annotations': {'argocd.argoproj.io/sync-options': 'Prune=false,Delete=false'}}}
        cases = [
            ({'kind': 'ConfigMap', 'namespace': 'rhoai-confidential-qwen', 'name': 'qwen-chat'}, None, 'DELETE'),
            ({'kind': 'PersistentVolumeClaim', 'namespace': 'rhoai-confidential-qwen', 'name': 'm'}, retained, 'RETAIN'),
            ({'kind': 'PersistentVolumeClaim', 'namespace': 'rhoai-confidential-qwen', 'name': 'm'}, {}, 'DATA'),
            ({'kind': 'Namespace', 'name': 'rhoai-confidential-qwen'}, {}, 'DATA'),
            ({'kind': 'ConfigMap', 'namespace': 'trustee-operator-system', 'name': 'resource-policy'}, None, 'PLATFORM'),
            ({'kind': 'Namespace', 'name': 'trustee-operator-system'}, retained, 'PLATFORM'),
            ({'kind': 'ClusterRole', 'name': 'trustee-admin'}, None, 'PLATFORM'),
            ({'kind': 'ClusterRole', 'name': 'coco-inference-prerequisites'}, None, 'DELETE'),
            ({'kind': 'KataConfig', 'name': 'default'}, None, 'PLATFORM'),
        ]
        for resource, live, expected in cases:
            with self.subTest(resource=resource):
                self.assertEqual(lifecycle.classify(resource, live, values)[0], expected)

    def test_remove_stops_on_platform_resource(self):
        resources = [
            {'kind': 'ConfigMap', 'namespace': 'rhoai-confidential-qwen', 'name': 'qwen-chat'},
            {'kind': 'ConfigMap', 'namespace': 'trustee-operator-system', 'name': 'resource-policy'},
        ]
        snapshot = fixture.ready_snapshot()
        with TempSite() as site, FakeCluster(snapshot) as cluster:
            app = {'metadata': {'name': 'coco-inference', 'namespace': 'vp-gitops'}, 'status': {'resources': resources}}
            cluster.add('applications.argoproj.io@vp-gitops', [app])
            cluster.add('ConfigMap', [{'metadata': {'name': r['name'], 'namespace': r['namespace']}} for r in resources])
            status, output = quiet(lifecycle.main, ['remove', '--site', str(site), '--argocd-namespace', 'vp-gitops', '--yes'])
            verbs = {c[0] for c in cluster.calls()}
        self.assertEqual(status, 1)
        self.assertIn('STOP', output)
        self.assertEqual(verbs, {'get'})

    def test_remove_deletes_only_the_application(self):
        resources = [
            {'kind': 'ConfigMap', 'namespace': 'rhoai-confidential-qwen', 'name': 'qwen-chat'},
            {'kind': 'PersistentVolumeClaim', 'namespace': 'rhoai-confidential-qwen', 'name': 'qwen-model-exclusive'},
            {'kind': 'Namespace', 'name': 'rhoai-confidential-qwen'},
        ]
        keep = {'argocd.argoproj.io/sync-options': 'Prune=false,Delete=false'}
        with TempSite() as site, FakeCluster(fixture.ready_snapshot()) as cluster:
            cluster.add('applications.argoproj.io@vp-gitops', [
                {'metadata': {'name': 'coco-inference', 'namespace': 'vp-gitops'}, 'status': {'resources': resources}}])
            cluster.add('ConfigMap', [{'metadata': {'name': 'qwen-chat', 'namespace': 'rhoai-confidential-qwen'}}])
            cluster.add('PersistentVolumeClaim', [{'metadata': {'name': 'qwen-model-exclusive', 'namespace': 'rhoai-confidential-qwen', 'annotations': keep}}])
            cluster.add('Namespace', [{'metadata': {'name': 'rhoai-confidential-qwen', 'annotations': keep}}])
            status, output = quiet(lifecycle.main, ['remove', '--site', str(site), '--argocd-namespace', 'vp-gitops', '--yes'])
            deletes = [c for c in cluster.calls() if c[0] == 'delete']
        self.assertEqual(status, 0, output)
        self.assertEqual([d[1:3] for d in deletes], [['applications.argoproj.io', 'coco-inference'],
                                                      ['appprojects.argoproj.io', 'coco-inference']])
        self.assertIn('Retained', output)


if __name__ == '__main__':
    unittest.main()
