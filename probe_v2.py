#!/usr/bin/env python3
"""纯 REST API 探针, 不 import petcar 模块"""
import subprocess, json, os

JAR = '/tmp/probe_c.jar'

def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
    return r.stdout

def api(path):
    return run(['curl','-s','-m','5','-b',JAR,f'http://127.0.0.1:5000{path}'])

# 先 claim 拿控制权
run(['curl','-s','-c',JAR,'-b',JAR,'http://127.0.0.1:5000/api/claim'])

print("=== 1. status ===")
d = json.loads(api('/api/status'))
cam = d.get('camera',{})
print(f"  camera.open={cam.get('open')}, size={cam.get('width')}x{cam.get('height')}")
print(f"  system.cpu={d.get('system',{}).get('cpu_percent')}, mem={d.get('system',{}).get('mem_percent')}")

print("\n=== 2. blocks/status ===")
d = json.loads(api('/api/blocks/status?since=0'))
p = d.get('program') or {}
print(f"  program.state: {p.get('state')}")
print(f"  program.error: {p.get('error')}")
runner = d.get('runner') or {}
ir = runner.get('ir') or {}
print(f"  runner.ir.used_colors: {ir.get('used_colors')}")
print(f"  runner.ir.hits: {ir.get('hits')}")
# 只看 info/warn 日志
for e in d.get('entries', [])[-20:]:
    kind = e.get('kind','')
    if kind in ('info','warn','error','sys'):
        ts = (e.get('ts') or '')[-12:]
        print(f"  [{kind:5s}] {ts} {str(e.get('msg',''))[:150]}")

print("\n=== 3. detect?name=color ===")
raw = api('/api/detect?name=color')
print(f"  raw[:300]: {raw[:300]}")

print("\n=== 4. detect?name=tennis ===")
raw = api('/api/detect?name=tennis')
print(f"  raw[:300]: {raw[:300]}")

print("\n=== 5. camera open 了吗? 强行打开 ===")
r = run(['curl','-s','-m','5','-X','POST','-b',JAR,'http://127.0.0.1:5000/api/camera/open'])
print(f"  open result: {r}")

print("\n=== done ===")
