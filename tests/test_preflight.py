"""Readiness check: each missing prerequisite stops deployment and is named."""
import io
import json
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'scripts'))
import preflight  # noqa: E402
from helpers import TempSite  # noqa: E402
from support import fixture  # noqa: E402

ENABLED_WORKLOAD = {
    'model-publisher': {'publish': True},
    'confidential-qwen': {
        'enabled': True,
        'images': {'initializer': 'example.invalid/init@sha256:' + 'c' * 64},
        'chat': {'hostname': 'qwen.apps.example.invalid'},
    },
}

# Scenario -> check id that must fail.
EXPECTED_FAILURE = {
    'no-pattern': 'coco.pattern',
    'no-kbsconfig-api': 'api.kbsconfigs',
    'no-runtimeclass': 'runtime.runtimeclass',
    'no-node-label': 'node.labels',
    'no-free-gpu': 'node.gpu-free',
    'no-storageclass': 'storage.lvms-vg1',
    'trustee-app-degraded': 'coco.app.trustee',
    'no-kbs-secret-resource': 'trustee.secret-resource',
    'competing-serving': 'serving.managed-no-existing',
    'node-rollout': 'runtime.node-rollout',
}


class PreflightTest(unittest.TestCase):
    def setUp(self):
        self.scratch = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.scratch)

    def run_preflight(self, site_dir, snapshot):
        directory = fixture.write_snapshot(self.scratch / 'snapshot', snapshot)
        report = self.scratch / 'report.json'
        with redirect_stdout(io.StringIO()) as out:
            status = preflight.main(['--site', str(site_dir), '--snapshot', str(directory), '--report', str(report)])
        return status, json.loads(report.read_text()), out.getvalue()

    def failed(self, report):
        return {r['id'] for r in report['results'] if r['status'] == 'FAIL'}

    def workload_snapshot(self, bound=True):
        initdata, digest = fixture.fake_initdata()
        snapshot = fixture.ready_snapshot(workload_digest=digest if bound else None)
        if not bound:  # resource published, but no binding and no RVPS entry
            snapshot['kbsconfigs.confidentialcontainers.org'][0]['spec']['kbsSecretResources'].append('rhoai-qwen-secrets')
        return initdata, snapshot

    def test_ready_cluster_passes(self):
        with TempSite() as site:
            status, report, _ = self.run_preflight(site, fixture.ready_snapshot())
        self.assertEqual(status, 0, self.failed(report))
        self.assertTrue(report['ready'])
        self.assertEqual(report['recorded']['argocdNamespace'], 'vp-gitops')
        self.assertIn('trustee-operator.v1.2.1', report['recorded']['operators'])

    def test_each_missing_prerequisite_is_reported(self):
        for scenario, (_, mutate) in fixture.MISSING.items():
            with self.subTest(scenario=scenario):
                initdata, snapshot = self.workload_snapshot()
                mutate(snapshot)
                values = json.loads(json.dumps(ENABLED_WORKLOAD))
                values['confidential-qwen']['guest'] = {'initdata': initdata}
                with TempSite(values) as site:
                    status, report, text = self.run_preflight(site, snapshot)
                self.assertEqual(status, 1)
                self.assertIn(EXPECTED_FAILURE[scenario], self.failed(report))
                self.assertIn('Nothing was applied', text)
                self.assertIn('rerun: make preflight', text)

    def test_before_coco_is_installed(self):
        with TempSite() as site:
            status, report, text = self.run_preflight(site, fixture.bare_openshift_snapshot())
        self.assertEqual(status, 1)
        self.assertTrue({'coco.pattern', 'api.kbsconfigs', 'runtime.runtimeclass', 'trustee.kbsconfig'} <= self.failed(report))
        self.assertIn('Missing prerequisites:', text)

    def test_unpinned_revision_fails(self):
        with TempSite(site_changes={'source.targetRevision': 'main'}) as site:
            status, report, _ = self.run_preflight(site, fixture.ready_snapshot())
        self.assertEqual(status, 1)
        self.assertIn('input.source-pinned', self.failed(report))

    def test_enabled_workload_with_binding_passes(self):
        initdata, snapshot = self.workload_snapshot(bound=True)
        values = json.loads(json.dumps(ENABLED_WORKLOAD))
        values['confidential-qwen']['guest'] = {'initdata': initdata}
        with TempSite(values) as site:
            status, report, _ = self.run_preflight(site, snapshot)
        self.assertEqual(status, 0, self.failed(report))

    def test_missing_binding_and_rvps_entry_fail(self):
        initdata, snapshot = self.workload_snapshot(bound=False)
        values = json.loads(json.dumps(ENABLED_WORKLOAD))
        values['confidential-qwen']['guest'] = {'initdata': initdata}
        with TempSite(values) as site:
            status, report, _ = self.run_preflight(site, snapshot)
        self.assertEqual(status, 1)
        self.assertTrue({'trustee.workload-binding', 'trustee.workload-initdata'} <= self.failed(report))

    def test_binding_requirement_can_be_downgraded_to_warning(self):
        initdata, snapshot = self.workload_snapshot(bound=False)
        values = json.loads(json.dumps(ENABLED_WORKLOAD))
        values['confidential-qwen']['guest'] = {'initdata': initdata}
        with TempSite(values, {'coco.trustee.requireWorkloadBinding': False}) as site:
            _, report, _ = self.run_preflight(site, snapshot)
        statuses = {r['id']: r['status'] for r in report['results']}
        self.assertEqual(statuses['trustee.workload-binding'], 'WARN')
        self.assertEqual(statuses['trustee.workload-initdata'], 'FAIL')  # RVPS entry is still required

    def test_kbs_url_drift_detected(self):
        initdata, snapshot = self.workload_snapshot(bound=True)
        stale, digest = fixture.fake_initdata('https://old-kbs.example.invalid')
        snapshot = fixture.ready_snapshot(workload_digest=digest)
        values = json.loads(json.dumps(ENABLED_WORKLOAD))
        values['confidential-qwen']['guest'] = {'initdata': stale}
        with TempSite(values) as site:
            status, report, _ = self.run_preflight(site, snapshot)
        self.assertEqual(status, 1)
        self.assertIn('trustee.kbs-url-drift', self.failed(report))

    def test_existing_serving_mode(self):
        snapshot = fixture.ready_snapshot()
        snapshot['subscriptions.operators.coreos.com'] = [
            {'metadata': {'name': 'rhods-operator', 'namespace': 'redhat-ods-operator'}, 'spec': {'name': 'rhods-operator'}}]
        snapshot['clusterserviceversions.operators.coreos.com'].append(
            {'metadata': {'name': 'rhods-operator.3.6.0-ea.2', 'namespace': 'redhat-ods-operator'}, 'status': {'phase': 'Succeeded'}})
        snapshot['datascienceclusters.datasciencecluster.opendatahub.io'] = [
            {'metadata': {'name': 'default-dsc'}, 'spec': {'components': {'kserve': {'managementState': 'Managed'}}},
             'status': {'conditions': [{'type': 'Ready', 'status': 'True'}]}}]
        snapshot['customresourcedefinitions'] += [fixture.crd(c) for c in preflight.SERVING_CRDS]
        with TempSite({'rhoai-serving': {'mode': 'existing'}}) as site:
            status, report, _ = self.run_preflight(site, snapshot)
        self.assertEqual(status, 0, self.failed(report))
        snapshot['datascienceclusters.datasciencecluster.opendatahub.io'][0]['spec']['components']['kserve']['managementState'] = 'Removed'
        with TempSite({'rhoai-serving': {'mode': 'existing'}}) as site:
            status, report, _ = self.run_preflight(site, snapshot)
        self.assertIn('serving.existing-kserve', self.failed(report))

    def test_competing_application_detected(self):
        snapshot = fixture.ready_snapshot()
        snapshot['applications.argoproj.io@vp-gitops'].append(fixture.app('rhoai-confidential-qwen'))
        with TempSite() as site:
            status, report, _ = self.run_preflight(site, snapshot)
        self.assertIn('ownership.no-competing-app', self.failed(report))

    def test_never_reads_secrets(self):
        self.assertFalse({r for r in preflight.READABLE if 'secret' in r and 'store' not in r})
        with self.assertRaises(AssertionError):
            preflight.LiveCluster('true').list('secrets')
        with self.assertRaises(AssertionError):
            preflight.LiveCluster('true')._run(['apply', '-f', '-'])


if __name__ == '__main__':
    unittest.main()
