"""Inference chart: ownership boundary, ordering, retention and measured inputs."""
import hashlib
import json
import sys
import unittest
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / 'scripts'))
import lifecycle  # noqa: E402
import preflight  # noqa: E402
from helpers import ROOT, TempSite, render  # noqa: E402

SITE_VALUES = ROOT / 'sites/example-snp-gpu/values.yaml'
FULL = ROOT / 'compare/render-inputs.yaml'
INFERENCE_NAMESPACES = {'rhoai-confidential-qwen', 'rhoai-model-publisher'}
OPERATOR_NAMESPACE = 'redhat-ods-operator'


def wave(obj):
    return int(obj['metadata'].get('annotations', {}).get('argocd.argoproj.io/sync-wave', '0'))


def options(obj):
    return obj['metadata'].get('annotations', {}).get('argocd.argoproj.io/sync-options', '')


def find(objects, kind, name=None):
    return [o for o in objects if o['kind'] == kind and (name is None or o['metadata']['name'] == name)]


class BoundaryTest(unittest.TestCase):
    def assert_within_project(self, objects, mode):
        with TempSite({'rhoai-serving': {'mode': mode}}) as site:
            site_cfg, values = preflight.load_site(site)
            project = lifecycle.application_manifests(site_cfg, values, 'vp-gitops')[0]['spec']
        destinations = {d['namespace'] for d in project['destinations']}
        cluster_kinds = {k['kind'] for k in project['clusterResourceWhitelist']}
        namespaced_kinds = {k['kind'] for k in project['namespaceResourceWhitelist']}
        for obj in objects:
            namespace = obj['metadata'].get('namespace')
            with self.subTest(obj=f"{obj['kind']}/{obj['metadata']['name']}"):
                if namespace:
                    self.assertIn(namespace, destinations)
                    self.assertIn(obj['kind'], namespaced_kinds)
                else:
                    self.assertIn(obj['kind'], cluster_kinds)
                    if obj['kind'] == 'Namespace':
                        self.assertIn(obj['metadata']['name'], destinations)
                    if obj['kind'].startswith('ClusterRole'):
                        self.assertTrue(obj['metadata']['name'].startswith('coco-inference-'))

    def test_full_render_stays_inside_the_appproject(self):
        self.assert_within_project(render(SITE_VALUES, FULL), 'managed')

    def test_existing_mode_stays_inside_the_appproject(self):
        objects = render(SITE_VALUES, FULL, sets=('rhoai-serving.mode=existing',))
        self.assert_within_project(objects, 'existing')

    def test_existing_mode_installs_no_controller(self):
        objects = render(SITE_VALUES, FULL, sets=('rhoai-serving.mode=existing',))
        self.assertFalse(find(objects, 'Subscription') or find(objects, 'OperatorGroup') or find(objects, 'DataScienceCluster'))
        self.assertFalse([o for o in objects if o['metadata'].get('namespace') == OPERATOR_NAMESPACE])
        jobs = {o['metadata']['name']: o for o in find(objects, 'Job')}
        self.assertIn('rhoai-dependency-existing', jobs)
        self.assertEqual(jobs['rhoai-dependency-existing']['metadata']['namespace'], 'rhoai-confidential-qwen')
        role = find(objects, 'ClusterRole', 'coco-inference-rhoai-dependency')[0]
        verbs = {v for rule in role['rules'] for v in rule['verbs']}
        self.assertLessEqual(verbs, {'get', 'list'})

    def test_no_platform_kinds(self):
        forbidden = {'KbsConfig', 'KataConfig', 'MachineConfig', 'KubeletConfig', 'ClusterPolicy', 'StorageClass',
                     'RuntimeClass', 'ClusterSecretStore', 'Secret', 'CustomResourceDefinition'}
        for mode in ('managed', 'existing'):
            objects = render(SITE_VALUES, FULL, sets=(f'rhoai-serving.mode={mode}',))
            self.assertFalse({o['kind'] for o in objects} & forbidden)

    def test_reserved_platform_namespace_rejected(self):
        with self.assertRaisesRegex(RuntimeError, 'belongs to the CoCo platform'):
            render(SITE_VALUES, sets=('namespaces.publisher=trustee-operator-system',
                                      'model-publisher.namespace=trustee-operator-system'))


class OrderingTest(unittest.TestCase):
    def test_waves(self):
        objects = render(SITE_VALUES, FULL)
        gate = find(objects, 'Job', 'coco-inference-prerequisites')[0]
        serving = find(objects, 'Job', 'rhoai-dependency-serving')[0]
        operator = find(objects, 'Job', 'rhoai-dependency-operator')[0]
        subscription = find(objects, 'Subscription')[0]
        dsc = find(objects, 'DataScienceCluster')[0]
        publisher = [o for o in objects if o['metadata'].get('namespace') == 'rhoai-model-publisher']
        workload = [o for o in objects if o['metadata'].get('namespace') == 'rhoai-confidential-qwen'
                    and o['kind'] in ('LLMInferenceService', 'LLMInferenceServiceConfig', 'PersistentVolumeClaim', 'Route')]
        self.assertEqual(wave(subscription), wave(operator), 'manual approval would deadlock across waves')
        self.assertLess(wave(gate), wave(subscription))
        self.assertLess(wave(subscription), wave(dsc))
        self.assertLess(wave(dsc), wave(serving))
        self.assertTrue(all(wave(serving) < wave(o) for o in publisher))
        self.assertTrue(all(max(wave(o) for o in publisher) < wave(o) for o in workload))
        for kind in ('LLMInferenceService', 'LLMInferenceServiceConfig'):
            self.assertIn('SkipDryRunOnMissingResource=true', options(find(objects, kind)[0]))

    def test_gate_reads_no_secrets(self):
        objects = render(SITE_VALUES, FULL)
        role = find(objects, 'ClusterRole', 'coco-inference-prerequisites')[0]
        self.assertFalse([r for r in role['rules'] if 'secrets' in r['resources']])
        self.assertTrue(all(r['verbs'] == ['get'] and r.get('resourceNames') for r in role['rules']))
        config = json.loads(next(e['value'] for e in find(objects, 'Job', 'coco-inference-prerequisites')[0]
                                 ['spec']['template']['spec']['containers'][0]['env'] if e['name'] == 'PREREQUISITES'))
        self.assertEqual(config['runtimeClass'], 'kata-cc-nvidia-gpu')
        self.assertTrue(config['requireSecretResource'])


class RetentionTest(unittest.TestCase):
    def test_data_and_serving_operator_retained(self):
        objects = render(SITE_VALUES, FULL)
        for obj in find(objects, 'PersistentVolumeClaim') + find(objects, 'Namespace') + find(objects, 'Subscription') \
                + find(objects, 'OperatorGroup') + find(objects, 'DataScienceCluster'):
            with self.subTest(obj=f"{obj['kind']}/{obj['metadata']['name']}"):
                self.assertIn('Delete=false', options(obj))
                self.assertIn('Prune=false', options(obj))

    def test_retention_can_be_disabled_for_serving(self):
        objects = render(SITE_VALUES, FULL, sets=('rhoai-serving.retainOnRemoval=false',))
        self.assertNotIn('Delete=false', options(find(objects, 'Subscription')[0]))
        self.assertEqual(options(find(objects, 'DataScienceCluster')[0]), 'SkipDryRunOnMissingResource=true')


class InputsTest(unittest.TestCase):
    def test_example_site_renders_without_workload(self):
        objects = render(SITE_VALUES)
        self.assertFalse(find(objects, 'LLMInferenceService'))
        self.assertTrue(find(objects, 'Deployment', 'encrypted-model'))

    def test_workload_requires_measured_identity(self):
        # Subchart templates render before the parent's validation, so either
        # guard may report the missing identity; both stop the render.
        with self.assertRaisesRegex(RuntimeError, 'initdata'):
            render(SITE_VALUES, sets=('confidential-qwen.enabled=true',
                                      'confidential-qwen.images.initializer=x.invalid/i@sha256:' + 'a' * 64))
        with self.assertRaisesRegex(RuntimeError, 'immutable @sha256 digest'):
            render(SITE_VALUES, sets=('confidential-qwen.enabled=true', 'confidential-qwen.guest.initdata=x',
                                      'confidential-qwen.images.initializer=quay.io/x:latest'))

    def test_measured_configmap_bytes_unchanged(self):
        files = ROOT / 'charts/coco-inference/charts/confidential-qwen/files'
        for obj in find(render(SITE_VALUES, FULL), 'ConfigMap'):
            if obj['metadata']['namespace'] != 'rhoai-confidential-qwen':
                continue
            for name, value in obj['data'].items():
                with self.subTest(name=name):
                    self.assertEqual(value.encode(), (files / name).read_bytes())

    def test_pinned_initializer_decryptor(self):
        build = ROOT / 'build/storage-initializer'
        provenance = json.loads((build / 'provenance.json').read_text())
        self.assertEqual(hashlib.sha256((build / 'jwe_decryptor.py').read_bytes()).hexdigest(), provenance['sha256'])

    def test_example_site_contains_no_secret_material(self):
        for path in (ROOT / 'sites').rglob('*.yaml'):
            text = path.read_text()
            with self.subTest(path=str(path)):
                self.assertNotIn('BEGIN PRIVATE KEY', text)
                self.assertNotIn('"kty"', text)
                data = yaml.safe_load(text) or {}
                self.assertNotIn('secrets', data)


if __name__ == '__main__':
    unittest.main()
