#!/usr/bin/env python3
"""最终探针: 1) 让用户跑积木 2) 抓 Flask traceback 3) 查 annotator 直接返回"""
import subprocess, json, time, os, sys

print("=== 1. 让我们看 journalctl 里最后 50 行 ===")
r = subprocess.run(['journalctl','-u','aitank-petcar','--no-pager','-n','80','--since','3 min ago'],
                   capture_output=True, text=True, timeout=10)
for line in r.stdout.split('\n')[-50:]:
    # 过滤 Flask request line，只看有用的
    if '"GET /api/' in line or '"POST /api/' in line:
        continue
    print(line[:200])

print("\n=== 2. 直接 import flask_app (sys.modules 缓存, 不重复初始化) 检查 annotators ===")
sys.path.insert(0, '/home/pi/AITank')
try:
    from petcar.api import flask_app
    ann = getattr(flask_app, 'annotators', {})
    bs = getattr(flask_app, 'block_service', None)
    print(f"  annotators keys: {list(ann.keys())}")
    print(f"  block_service: {bs}, running={bs.is_running() if bs else None}")
    
    if 'color' in ann:
        c = ann['color']
        print(f"  color.enabled={c['enabled']}, tag={c.get('tag')}, color={c.get('color')}")
        # 试着直接调 detect（需要一个 frame）
        import cv2
        cap = cv2.VideoCapture(0)
        ok, frame = cap.read()
        cap.release()
        if ok and frame is not None:
            print(f"  frame shape: {frame.shape}")
            try:
                result = c['detect'](frame)
                print(f"  detect returned {len(result)} boxes: {result[:3]}")
            except Exception as e:
                print(f"  💥 detect EXCEPTION: {e}")
                import traceback; traceback.print_exc()
        else:
            print("  cv2.VideoCapture 打不开 (被 flask_app 独占)")
    else:
        print("  💥 没有 color annotator!")

except Exception as e:
    print(f"  💥 import flask_app 失败: {e}")
    import traceback; traceback.print_exc()

print("\n=== done ===")
