#!/usr/bin/env python3
"""探针: 查 PerceptionCache + 颜色 annotator 状态"""
import sys, os, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from petcar.core import color_cfg as cc
from petcar.drivers.detectors import detect_color, detect_color_blob
import cv2

# 1) 颜色预设阈值
print("=== color_cfg presets ===")
for key in ["red","yellow","blue","green"]:
    c = cc.get_cfg(key)
    print(f"  {key}: H {c['h_min']}-{c['h_max']}, S {c['s_min']}-{c['s_max']}, V {c['v_min']}-{c['v_max']}")

# 2) 从 flask_app 找 block_service 和 camera
print("\n=== 查 flask_app 里的 block_service ===")
try:
    from petcar.api import flask_app
    fa = flask_app.app
    bs = fa.config.get('BLOCK_SERVICE') or fa.config.get('block_service') or getattr(flask_app, 'block_service', None)
    cam = fa.config.get('CAMERA') or fa.config.get('camera') or getattr(flask_app, 'camera', None)
    annotators = getattr(flask_app, 'annotators', {})
    print(f"  block_service: {bs}")
    print(f"  camera: {cam}, is_open: {cam.is_open if cam else 'N/A'}")
    print(f"  annotators keys: {list(annotators.keys())}")
except Exception as e:
    print(f"  import flask_app 失败: {e}")
    bs = None; cam = None; annotators = {}

# 3) 打开摄像头拿帧
if cam is None:
    print("\n没有 camera, 退出")
    sys.exit(1)
try:
    if not cam.is_open():
        print(f"\n摄像头没开, 尝试 open()")
        cam.open()
except Exception as e:
    print(f"open 失败: {e}")

frame = None
for i in range(10):
    frame = cam.latest_frame() if hasattr(cam, 'latest_frame') else None
    if frame is not None:
        break
    import time; time.sleep(0.15)

if frame is None:
    print("\n拿不到 frame, 退出")
    sys.exit(1)
print(f"\n=== frame {frame.shape}, {frame.dtype} ===")

# 4) 直接跑 detect_color 对每个预设
hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
print("\n=== detect_color 直接跑 (预设阈值) ===")
for key in ["red","yellow","blue","green","cyan","purple","custom"]:
    cfg = cc.get_cfg(key)
    boxes = detect_color(frame, cfg, hsv=hsv)
    big = [b for b in boxes if b[4] > 0.3]   # score > 0.3 的
    print(f"  {key:7s}: 命中 {len(boxes):3d} 个, 高分 {len(big):3d} 个  (hue {cfg['h_min']}-{cfg['h_max']})")

# 5) PerceptionCache snapshot
if bs and bs.is_running():
    print("\n=== PerceptionCache snapshot ===")
    snap = bs.runtime.perception.snapshot()
    print(f"  face={snap.get('face')}, tennis={snap.get('tennis')}")
    colors = snap.get('colors', {})
    for k, info in sorted(colors.items()):
        print(f"  colors[{k}]: visible={info.get('visible')}, hit={info.get('hit')}, "
              f"miss={info.get('miss')}, box={info.get('box')}, area={info.get('area')}")
    print(f"  stale={snap.get('stale')}")
else:
    print(f"\nblock_service 没在跑 (running={bs.is_running() if bs else None})")

# 6) 颜色 annotator detect 结果
color_ann = annotators.get('color')
if color_ann:
    print("\n=== annotators['color'].detect(frame) ===")
    try:
        result = color_ann['detect'](frame)
        print(f"  返回 {len(result)} 个框:")
        for r in result[:5]:
            print(f"    {r}")
    except Exception as e:
        print(f"  💥 detect 报错: {e}")
        import traceback; traceback.print_exc()
else:
    print("\n  没有 color annotator")

print("\n=== probe done ===")
