#!/usr/bin/env python3
"""用 HTTP API 打 120 的 EmotionEngine, 看真实环境是否稳定"""
import paramiko, time, requests

host = '10.1.1.120'
user = 'pi'
password = 'raspberry'
PORT = 8000  # petcar 的 HTTP 端口?

# 先查端口
ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect(host, username=user, password=password, timeout=15)

def run(cmd, use_sudo=False):
    full = f'echo {password} | sudo -S {cmd}' if use_sudo else cmd
    stdin, stdout, stderr = ssh.exec_command(full, timeout=30)
    return stdout.read().decode('utf-8', errors='replace') + stderr.read().decode('utf-8', errors='replace')

print("→ petcar HTTP 端口 ...")
out = run("ss -tlnp 2>/dev/null | grep python; netstat -tlnp 2>/dev/null | grep python; lsof -i -P -n 2>/dev/null | grep python | head -10")
print(out)

# 尝试端口 8000, 8080, 5000
import urllib.request
for port in [8000, 8080, 5000, 3000, 8081, 80]:
    try:
        r = urllib.request.urlopen(f"http://{host}:{port}/api/heartbeat", timeout=2)
        if r.getcode() == 200:
            print(f"→ 端口 {port} 是 petcar! 心跳: {r.read().decode()[:100]}")
            PORT = port
            break
    except Exception:
        pass

if PORT != 8000:
    print(f"→ 检测到端口 {PORT}")

# 打表情接口
print("\n→ 循环设置表情 20 次 ...")
emotions = ['happy', 'sad', 'angry', 'thinking', 'surprised', 'neutral', 'loving', 'sleepy']
errors = 0
for i in range(20):
    emo = emotions[i % len(emotions)]
    try:
        r = urllib.request.urlopen(f"http://{host}:{PORT}/api/emotion?emotion={emo}&duration=1", timeout=3)
        body = r.read().decode()
        # print(f"  {i+1}: {emo} → {r.getcode()} {body[:60]}")
    except Exception as e:
        errors += 1
        print(f"  {i+1}: {emo} → FAIL: {e}")
    time.sleep(0.15)

print(f"→ 完成: {20 - errors}/20 OK")

# 看有没有 I2C 错误
print("\n→ 查运行日志 (I2C/OLED/EmotionEngine 错误) ...")
out = run("journalctl -u aitank-menu --no-pager -n 100 2>&1 | grep -iE 'I2C|present.*失败|EmotionEngine.*错误|EmotionEngine.*异常|Error.*OLED'", True)
print(out if out else "  ✅ 无 I2C/OLED 错误!")

# petcar 还活着?
out = run("ps aux | grep 'petcar.main' | grep -v grep | awk '{print $2, $9, $11}'")
print(f"\n→ petcar 状态: {out.strip()}")

ssh.close()
