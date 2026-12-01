#!/usr/bin/env python3
import subprocess, json

jar = '/tmp/probe_c.jar'
subprocess.run(['curl','-s','-c',jar,'-b',jar,'http://127.0.0.1:5000/api/claim'], capture_output=True)

print("=== 1. /api/logs?n=50 (前端面板 log buffer) ===")
raw = subprocess.run(['curl','-s','-m','5','-b',jar,'http://127.0.0.1:5000/api/logs?n=50'],
                    capture_output=True, text=True, timeout=8).stdout
try:
    d = json.loads(raw)
    for e in d.get('entries', [])[-30:]:
        print(f"  [{e.get('kind','')}] {(e.get('ts','') or '')[-12:]} {str(e.get('msg',''))[:200]}")
except Exception as ex:
    print(f"  parse fail: {ex}")
    print(f"  raw[:300]: {raw[:300]}")

print("\n=== 2. blocks/status (再次) ===")
raw = subprocess.run(['curl','-s','-m','5','-b',jar,'http://127.0.0.1:5000/api/blocks/status?since=0'],
                    capture_output=True, text=True, timeout=8).stdout
d = json.loads(raw)
p = d.get('program') or {}
print(f"  state: {p.get('state')}, err: {p.get('error')}")
runner = d.get('runner') or {}
ir = runner.get('ir') or {}
print(f"  used_colors: {ir.get('used_colors')}")

print("\n=== 3. /api/blocks/status 全量 runner ===")
print(json.dumps(runner, ensure_ascii=False, indent=2)[:500])
