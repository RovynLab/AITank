#!/usr/bin/env python3
"""轻量探针: 查 Flask API + color detector 输出 (不 import flask_app)"""
import subprocess, json, time, sys

def api(path):
    r = subprocess.run(['curl', '-s', f'http://127.0.0.1:5000{path}'], capture_output=True, text=True, timeout=5)
    return r.stdout

print("=== 1. blocks/status ===")
raw = api('/api/blocks/status?since=0')
try:
    d = json.loads(raw)
    p = d.get('program') or {}
    print(f"  program state: {p.get('state')}, err: {p.get('error')}")
    r = d.get('runner') or {}
    print(f"  runner.ir.used_colors: {((r.get('ir') or {}).get('used_colors'))}")
    for e in d.get('entries', [])[-15:]:
        ts = (e.get('ts') or '')[-12:]
        print(f"  [{e.get('kind','')}] {ts} {str(e.get('msg',''))[:120]}")
except Exception as e:
    print(f"  parse fail: {e}; raw[:200]: {raw[:200]}")

print("\n=== 2. detect API (color) ===")
raw = api('/api/detect?name=color')
try:
    d = json.loads(raw)
    print(f"  ok={d.get('ok')}, boxes: {d.get('boxes')}")
except Exception as e:
    print(f"  parse fail: {e}; raw[:200]: {raw[:200]}")

print("\n=== 3. detector 直接跑 (独立 import, 不碰 flask_app) ===")
code = '''
import sys, os, cv2
sys.path.insert(0, "/home/pi/AITank")
from petcar.core import color_cfg as cc
from petcar.drivers.detectors import detect_color

# 连接摄像头
import cv2 as c
cap = c.VideoCapture(0)
cap.set(c.CAP_PROP_FRAME_WIDTH, 640)
cap.set(c.CAP_PROP_FRAME_HEIGHT, 480)
time.sleep(0.5)
frame = None
for _ in range(10):
    ok, f = cap.read()
    if ok and f is not None: frame = f; break
    time.sleep(0.15)
if frame is None:
    print("  打不开摄像头, 退出")
    sys.exit(1)
print(f"  frame {frame.shape}")
hsv = c.cvtColor(frame, c.COLOR_BGR2HSV)
for key in ["red","yellow","blue","green","cyan","purple","custom"]:
    cfg = cc.get_cfg(key)
    boxes = detect_color(frame, cfg, hsv=hsv)
    print(f"  {key:7s}: {len(boxes):3d} boxes, scores: {[round(b[4],3) for b in boxes[:3]]} hue={cfg['h_min']}-{cfg['h_max']}")
cap.release()
'''
with open('/tmp/probe_detector.py', 'w') as f: f.write(code)
r = subprocess.run(['python3', '/tmp/probe_detector.py'], capture_output=True, text=True, timeout=15)
print(r.stdout)
if r.stderr: print("stderr:", r.stderr[:300])
