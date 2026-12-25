#!/usr/bin/env bash
# Shared environment for the trusted preparation steps. Source, do not execute.
# Inputs: SITE (site directory, default sites/example-snp-gpu), STATE_DIR
# (private state, never committed; default .private/<site name>).
set -euo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
SITE=${SITE:-sites/example-snp-gpu}
HELM=${HELM:-helm}
[[ $("$HELM" version --short) == v3.* ]] || { echo 'Helm 3 is required (set HELM)' >&2; exit 2; }
export ROOT SITE HELM
eval "$(python3 - <<'PY'
import os, shlex, sys
sys.path.insert(0, os.path.join(os.environ['ROOT'], 'scripts'))
from pathlib import Path
import preflight
site, values = preflight.load_site(Path(os.environ['ROOT']) / os.environ['SITE'])
qwen, publisher = values['confidential-qwen'], values['model-publisher']
env = {
    'SITE_NAME': site['site']['name'],
    'HARDWARE_PROFILE': site['site']['hardwareProfile'],
    'DEMO_NAMESPACE': values['namespaces']['workload'],
    'PUBLISHER_NAMESPACE': values['namespaces']['publisher'],
    'STORAGE_CLASS': qwen['storage']['className'],
    'TRUSTEE_NAMESPACE': site['coco']['trustee']['namespace'],
    'KBS_RESOURCE': site['coco']['trustee']['secretResource'],
    'INITDATA_NS': site['coco']['trustee']['initdataConfigMap']['namespace'],
    'INITDATA_CM': site['coco']['trustee']['initdataConfigMap']['name'],
    'FIRMWARE_SECRET': site['coco']['trustee']['firmwareReferenceSecret'],
}
for key, value in env.items():
    print(f'export {key}={shlex.quote(str(value))}')
PY
)"
STATE_DIR=${STATE_DIR:-$ROOT/.private/$SITE_NAME}
export STATE_DIR
umask 077
mkdir -p "$STATE_DIR"
chmod 700 "$STATE_DIR"
need() { command -v "$1" >/dev/null || { echo "Missing prerequisite: $1" >&2; exit 2; }; }
