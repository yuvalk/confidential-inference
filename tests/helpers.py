"""Shared helpers for the local test suite."""
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
HELM = os.environ.get('HELM', 'helm')
PIN = 'a' * 40


def helm3() -> str:
    version = subprocess.run([HELM, 'version', '--short'], capture_output=True, text=True).stdout.strip()
    if not version.startswith('v3.'):
        raise RuntimeError(f'Helm 3 is required for the chart tests (HELM={HELM} is {version})')
    return HELM


def render(*value_files: Path, sets: tuple[str, ...] = ()) -> list[dict]:
    cmd = [helm3(), 'template', 'coco-inference', str(ROOT / 'charts/coco-inference'), '-n', 'rhoai-confidential-qwen']
    for f in value_files:
        cmd += ['-f', str(f)]
    for s in sets:
        cmd += ['--set', s]
    out = subprocess.run(cmd, capture_output=True, text=True)
    if out.returncode:
        raise RuntimeError(out.stderr)
    return [d for d in yaml.safe_load_all(out.stdout) if d]


class TempSite:
    """Copy of the example site with a pinned revision and optional extra values."""

    def __init__(self, extra_values: dict | None = None, site_changes: dict | None = None):
        self.dir = Path(tempfile.mkdtemp(prefix='site-', dir=ROOT / 'sites'))
        rel = self.dir.relative_to(ROOT)
        site = yaml.safe_load((ROOT / 'sites/example-snp-gpu/site.yaml').read_text())
        site['source']['targetRevision'] = PIN
        site['source']['valueFiles'] = ['sites/example-snp-gpu/values.yaml']
        if extra_values:
            (self.dir / 'values-extra.yaml').write_text(yaml.safe_dump(extra_values))
            site['source']['valueFiles'].append(f'{rel}/values-extra.yaml')
        for dotted, value in (site_changes or {}).items():
            node = site
            *parents, last = dotted.split('.')
            for part in parents:
                node = node[part]
            node[last] = value
        (self.dir / 'site.yaml').write_text(yaml.safe_dump(site))

    def __enter__(self):
        return self.dir

    def __exit__(self, *exc):
        shutil.rmtree(self.dir, ignore_errors=True)
