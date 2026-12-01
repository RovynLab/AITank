# -*- coding: utf-8 -*-
import paramiko, time

c = paramiko.SSHClient()
c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
c.connect('10.1.1.112', username='pi', password='raspberrypi', timeout=15)

def run(cmd, timeout=30):
    print(f"\n$ {cmd[:120]}")
    _, so, se = c.exec_command(cmd, timeout=timeout)
    out = so.read().decode(errors='replace').strip()
    err = se.read().decode(errors='replace').strip()
    code = so.channel.recv_exit_status()
    if out:
        for line in out.split('\n')[-20:]:
            print(f"  {line}")
    if err:
        print(f"  [err] {err[:300]}")
    return code, out, err

cmds = [
    ('IP 变化',       'hostname -I'),
    ('进程状态',      "ps aux | grep -E 'petcar|flask' | grep -v grep || echo NO_PROCESS"),
    ('端口占用',      "ss -tlnp 2>/dev/null | grep 5000 || echo NO_PORT"),
    ('start.sh 状态', 'cd /home/pi/AITank/petcar && bash start.sh status 2>&1'),
    ('PID 文件',      'cat /home/pi/AITank/petcar/logs/petcar.pid 2>/dev/null || echo NO_PIDFILE'),
    ('petcar.log 末尾', 'tail -n 80 /home/pi/AITank/petcar/logs/petcar.log 2>/dev/null || echo NO_LOG'),
    ('nohup 输出',    'tail -n 40 /home/pi/petcar.log 2>/dev/null || echo NO_NOHUP_LOG'),
]
for label, cmd in cmds:
    print(f'\n{"="*60}\n[{label}]')
    run(cmd)

c.close()
print('\n[done]')
