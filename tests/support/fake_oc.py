#!/usr/bin/env python3
"""Fake ``oc`` for local tests: serves a snapshot and records every invocation.

Environment: FAKE_SNAPSHOT (snapshot directory), FAKE_LOG (invocation log).
Read commands are answered from the snapshot; apply/patch/delete are recorded
and succeed, so tests can assert what would have been changed.
"""
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
with open(os.environ['FAKE_LOG'], 'a') as log:
    log.write(json.dumps(args) + '\n')
snapshot = Path(os.environ['FAKE_SNAPSHOT'])
if args[0] == 'whoami':
    print('system:admin')
elif args[0] == 'version':
    print(json.dumps(json.loads((snapshot / 'cluster.json').read_text()).get('version', {})))
elif args[0] == 'get':
    resource = args[1]
    namespace = args[args.index('-n') + 1] if '-n' in args else None
    name = args[2] if len(args) > 2 and not args[2].startswith('-') else None
    if resource in ('secret', 'secrets'):
        sys.stderr.write('fake oc: tests forbid reading Secrets\n')
        sys.exit(3)
    path = snapshot / f'{resource}@{namespace}.json'
    if not path.exists():
        path = snapshot / f'{resource}.json'
    if not path.exists():
        sys.stderr.write(f"error: the server doesn't have a resource type \"{resource}\"\n")
        sys.exit(1)
    data = json.loads(path.read_text())
    if not data.get('served', True):
        sys.stderr.write(f"error: the server doesn't have a resource type \"{resource}\"\n")
        sys.exit(1)
    items = [i for i in data['items'] if not namespace or i['metadata'].get('namespace') in (None, namespace)]
    if name:
        match = [i for i in items if i['metadata']['name'] == name]
        if not match:
            sys.stderr.write(f'Error from server (NotFound): {resource} "{name}" not found\n')
            sys.exit(1)
        print(json.dumps(match[0]))
    else:
        print(json.dumps({'items': items}))
elif args[0] in ('apply', 'patch', 'delete'):
    sys.stdin.read() if '-f' in args and '-' in args else None
    print(f'fake: {args[0]} ok')
else:
    sys.stderr.write(f'fake oc: unsupported {args}\n')
    sys.exit(2)
