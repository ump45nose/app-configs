#!/usr/bin/env python3
"""Start the recovered, registered containers after the data mounts and Docker."""
from pathlib import Path
import json, subprocess, time

required = {'postgresql', 'redis', 'nginx-proxy', 'authelia'}
errors = []
pending = []
names = [n for n in Path('/etc/nas-recovery/container-order.txt').read_text().splitlines()
         if n and not n.startswith('#')]

def check_ready(name):
    result = subprocess.run(['docker', 'inspect', name], capture_output=True, text=True)
    if result.returncode:
        return None
    state = json.loads(result.stdout)[0]['State']
    health = state.get('Health', {}).get('Status')
    return bool(state.get('Running') and (health == 'healthy' if health else True))

for name in names:
    ready = check_ready(name)
    if ready is None:
        print('missing:', name, flush=True)
        if name in required:
            errors.append(name)
        continue
    if not ready:
        subprocess.run(['docker', 'start', name], check=False)
    deadline = time.monotonic() + (90 if name in required else 5)
    while True:
        ready = check_ready(name)
        if ready or time.monotonic() >= deadline:
            if ready:
                print(name, 'ready', flush=True)
            else:
                pending.append(name)
            break
        time.sleep(1)

if pending:
    deadline = time.monotonic() + 60
    while pending and time.monotonic() < deadline:
        still_pending = []
        for name in pending:
            if check_ready(name):
                print(name, 'ready', flush=True)
            else:
                still_pending.append(name)
        pending = still_pending
        if pending:
            time.sleep(2)
    for name in pending:
        print(name, 'not ready', flush=True)
        if name in required:
            errors.append(name)

print(f'summary: total={len(names)} ready={len(names) - len(pending)} not_ready={pending}', flush=True)
if errors:
    raise SystemExit('Required containers failed: ' + ', '.join(errors))
