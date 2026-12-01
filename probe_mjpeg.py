#!/usr/bin/env python3
"""1. claim 控制权 2. 抓 20 帧 MJPEG 3. 保存最新的 4. 查 blocks/status 全量"""
import subprocess, json, time, os

jar = '/tmp/probe_c.jar'
subprocess.run(['curl','-s','-c',jar,'-b',jar,'http://127.0.0.1:5000/api/claim'], capture_output=True)

# 1) 确保摄像头开着
print("=== 1. 开摄像头 ===")
r = subprocess.run(['curl','-s','-m','5','-b',jar,'-X','POST','http://127.0.0.1:5000/api/camera/open'],
                   capture_output=True, text=True, timeout=8)
print(f"  {r.stdout}")
time.sleep(1)

# 2) 抓 MJPEG 到临时文件 (取 15 帧左右)
print("=== 2. 抓 MJPEG 2 秒 ===")
out = '/tmp/mjpeg_probe.bin'
with open(out, 'wb') as f:
    # 2 秒超时, 应该能拿到几十帧
    proc = subprocess.run(['curl','-s','-m','3','-b',jar,
                           'http://127.0.0.1:5000/api/video_feed'],
                          capture_output=True, timeout=5)
    f.write(proc.stdout)
size = os.path.getsize(out)
print(f"  收到 {size} 字节")

# 3) 用 python 提取所有 JPEG 帧并保存最大的一帧
import re
with open(out, 'rb') as f:
    data = f.read()
frames = re.findall(rb'\xff\xd8.*?\xff\xd9', data, re.DOTALL)
print(f"  提取到 {len(frames)} 帧")
if frames:
    # 取最后一帧
    img_path = '/tmp/last_frame.jpg'
    with open(img_path, 'wb') as f:
        f.write(frames[-1])
    print(f"  保存最后一帧: {len(frames[-1])} 字节 → {img_path}")

# 4) blocks/status
print("\n=== 3. blocks/status (最新) ===")
raw = subprocess.run(['curl','-s','-m','5','-b',jar,'http://127.0.0.1:5000/api/blocks/status?since=0'],
                    capture_output=True, text=True, timeout=8).stdout
d = json.loads(raw)
p = d.get('program') or {}
print(f"  state: {p.get('state')}, err: {p.get('error')}")
print(f"  runner: {d.get('runner')}")
for e in d.get('entries', [])[-15:]:
    print(f"  [{e.get('kind','')}] {(e.get('ts','') or '')[-12:]} {str(e.get('msg',''))[:200]}")

# 5) logs
print("\n=== 4. /api/logs (最新) ===")
raw = subprocess.run(['curl','-s','-m','5','-b',jar,'http://127.0.0.1:5000/api/logs?n=100'],
                    capture_output=True, text=True, timeout=8).stdout
try:
    d = json.loads(raw)
    entries = d.get('entries', [])
    print(f"  总共 {len(entries)} 条")
    for e in entries[-20:]:
        print(f"  [{e.get('kind','')}] {(e.get('ts','') or '')[-12:]} {str(e.get('msg',''))[:200]}")
except Exception as ex:
    print(f"  parse fail: {ex}; raw[:200]: {raw[:200]}")

print("\n=== done ===")
