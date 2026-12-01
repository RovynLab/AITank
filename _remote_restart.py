# -*- coding: utf-8 -*-
import paramiko, time

c = paramiko.SSHClient()
c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
c.connect('10.1.1.112', username='pi', password='raspberrypi', timeout=15)

def run(cmd, timeout=30):
    print(f"\n$ {cmd[:100]}")
    _, so, se = c.exec_command(cmd, timeout=timeout)
    out = so.read().decode(errors='replace').strip()
    err = se.read().decode(errors='replace').strip()
    code = so.channel.recv_exit_status()
    if out:
        for line in out.split('\n')[-15:]:
            print(f"  {line}")
    if err and code != 0:
        print(f"  [err] {err[:300]}")
    return code, out, err

# 1) 清远端所有 __pycache__
print("\n" + "="*60)
print("[A] 清理远端 __pycache__")
print("="*60)
run("find /home/pi/AITank/petcar -type d -name '__pycache__' -exec rm -rf {} + 2>/dev/null; find /home/pi/AITank -name '*.pyc' -path '*/petcar/*' -delete 2>/dev/null; echo CLEANED")
run("find /home/pi/AITank/petcar -name '__pycache__' 2>/dev/null | head; echo ---; find /home/pi/AITank/petcar -name '*.pyc' 2>/dev/null | head")

# 2) 清日志 + 重启
print("\n" + "="*60)
print("[B] start.sh restart")
print("="*60)
run("cd /home/pi/AITank && rm -f petcar/logs/petcar.log petcar/logs/petcar.pid", timeout=10)
code, out, _ = run("cd /home/pi/AITank/petcar && bash start.sh restart", timeout=120)

# 3) 等起来 + 健康检查
print("\n" + "="*60)
print("[C] 等待 Web 就绪 + 健康检查")
print("="*60)
for i in range(30):
    time.sleep(2)
    code2, out2, _ = run("curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:5000/api/health || echo 000", timeout=5)
    if out2.strip() == "200":
        print(f"\n  [OK] 第 {i+1} 轮: Flask 已就绪")
        break
    print(f"  第 {i+1} 轮: {out2.strip()} ...继续等")

c.close()
print("\n[done]")
