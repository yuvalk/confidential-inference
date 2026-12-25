"""Read-only Argo Sync hook: verify CoCo-supplied inputs before Inference.

Runs before the RHOAI serving, model publisher and workload waves. It only
issues GET requests with a narrowly scoped ServiceAccount, never reads Secret
data and exits non-zero (failing the sync) when an input is missing.
"""
import json
import os
from pathlib import Path
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


class Kubernetes:
    def __init__(self):
        account = Path('/var/run/secrets/kubernetes.io/serviceaccount')
        self.token = (account / 'token').read_text().strip()
        self.context = ssl.create_default_context(cafile=str(account / 'ca.crt'))

    def get(self, path):
        request = urllib.request.Request('https://kubernetes.default.svc' + path,
                                         headers={'Authorization': 'Bearer ' + self.token})
        try:
            with urllib.request.urlopen(request, context=self.context, timeout=30) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return None
            raise


def quote(value):
    return urllib.parse.quote(value, safe='')


def checks(api, config):
    """Yield (name, ok, detail). Each lookup is a single GET."""
    yield ('RuntimeClass ' + config['runtimeClass'],
           api.get('/apis/node.k8s.io/v1/runtimeclasses/' + quote(config['runtimeClass'])) is not None,
           'CoCo/OSC owns the confidential GPU runtime class')
    for storage_class in config['storageClasses']:
        yield ('StorageClass ' + storage_class,
               api.get('/apis/storage.k8s.io/v1/storageclasses/' + quote(storage_class)) is not None,
               'CoCo owns the storage classes used by Inference claims')
    kbs = config['kbsConfig']
    kbs_config = api.get(f"/apis/confidentialcontainers.org/v1alpha1/namespaces/{quote(kbs['namespace'])}"
                         f"/kbsconfigs/{quote(kbs['name'])}")
    yield ('KbsConfig ' + kbs['namespace'] + '/' + kbs['name'], kbs_config is not None,
           'CoCo owns Trustee/KBS')
    if config['requireSecretResource']:
        listed = (kbs_config or {}).get('spec', {}).get('kbsSecretResources', [])
        yield ('KBS secret resource ' + config['kbsSecretResource'], config['kbsSecretResource'] in listed,
               'The CoCo owner must publish the model key resource through Trustee')


def main():
    config = json.loads(os.environ['PREREQUISITES'])
    api = Kubernetes()
    deadline = time.monotonic() + int(os.environ.get('TIMEOUT_SECONDS', '600'))
    while True:
        results = list(checks(api, config))
        missing = [r for r in results if not r[1]]
        if not missing:
            for name, _, _ in results:
                print('PREREQUISITE_OK', name, flush=True)
            print('COCO_PREREQUISITES_READY', flush=True)
            return 0
        if time.monotonic() >= deadline:
            for name, _, owner in missing:
                print('PREREQUISITE_MISSING', name, '-', owner, flush=True)
            print('Stopped before applying Inference resources. Fix the CoCo input, then re-sync.', flush=True)
            return 1
        time.sleep(10)


if __name__ == '__main__':
    sys.exit(main())
