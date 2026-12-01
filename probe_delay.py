#!/usr/bin/env python3
"""延迟抓: 在板子上 sleep 2 秒后抓 MJPEG+日志, 用户操作后跑"""
import subprocess, json, time, os, sys

jar = '/tmp/probe_c.jar'
subprocess.run(['curl','-s','-c',jar,'-b',jar,'http://127.0.0.1:5000/api/claim'], capture_output=True)
subprocess.run(['curl','-s','-m','3','-b',jar,'-X','POST','http://127.0.0.1:5000/api/camera/open'],
               capture_output=True, timeout=5)

print("⏳ 等 20 秒, 请立刻打开积木页面、点运行找蓝色...")
time.sleep(20)

print("=== 抓 MJPEG (3 秒) ===")
proc = subprocess.run(['curl','-s','-m','3','-b',jar,
                       'http://127.0.0.1:5000/api/video_feed'],
                      capture_output=True, timeout=5)
out = proc.stdout
import re
frames = re.findall(rb'\xff\xd8.*?\xff\xd9', out, re.DOTALL)
print(f"  {len(frames)} 帧, 总 {len(out)} 字节")
if frames:
    with open('/tmp/last_frame.jpg', 'wb') as f: f.write(frames[-1])
    print("  保存 /tmp/last_frame.jpg")

print("\n=== blocks/status ===")
raw = subprocess.run(['curl','-s','-m','5','-b',jar,'http://127.0.0.1:5000/api/blocks/status?since=0'],
                    capture_output=True, text=True, timeout=8).stdout
d = json.loads(raw)
print(f"  program.state: {d.get('program',{}).get('state')}")
print(f"  runner.ir: {json.dumps(d.get('runner',{}).get('ir'), ensure_ascii=False)[:300]}")
print(f"  entries({len(d.get('entries',[]))}):")
for e in d.get('entries', [])[-25:]:
    print(f"    [{e.get('kind','')}] {(e.get('ts','') or '')[-12:]} {str(e.get('msg',''))[:200]}")

print("\n=== /api/logs ===")
raw = subprocess.run(['curl','-s','-m','5','-b',jar,'http://127.0.0.1:5000/api/logs?n=100'],
                    capture_output=True, text=True, timeout=8).stdout
try:
    d = json.loads(raw)
    entries = d.get('entries', [])
    print(f"  {len(entries)} 条:")
    for e in entries[-25:]:
        print(f"    [{e.get('kind','')}] {(e.get('ts','') or '')[-12:]} {str(e.get('msg',''))[:200]}")
except Exception as ex:
    print(f"  parse fail: {ex}; raw[:200]: {raw[:200]}")
