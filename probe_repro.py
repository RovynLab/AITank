#!/usr/bin/env python3
import subprocess, json, time, os

print("=== 1. Flask 日志 (最后 60 行, 过滤 Flask request) ===")
r = subprocess.run(['journalctl','-u','aitank-petcar','--no-pager','-n','120'],
                   capture_output=True, text=True, timeout=10)
for line in r.stdout.split('\n')[-60:]:
    if '"GET /' in line or '"POST /' in line: continue
    if 'blocks/status' in line: continue
    print(line[:250])

print("\n=== 2. blocks/status ===")
jar = '/tmp/probe_c.jar'
subprocess.run(['curl','-s','-c',jar,'-b',jar,'http://127.0.0.1:5000/api/claim'], capture_output=True)
raw = subprocess.run(['curl','-s','-m','5','-b',jar,'http://127.0.0.1:5000/api/blocks/status?since=0'],
                    capture_output=True, text=True, timeout=8).stdout
d = json.loads(raw)
p = d.get('program') or {}
print(f"  state: {p.get('state')}, err: {p.get('error')}")
r2 = d.get('runner') or {}
ir = r2.get('ir') or {}
print(f"  used_colors: {ir.get('used_colors')}")
print(f"  hits: {ir.get('hits')}")
for e in d.get('entries', [])[-15:]:
    print(f"  [{e.get('kind','')}] {(e.get('ts','') or '')[-12:]} {str(e.get('msg',''))[:200]}")
