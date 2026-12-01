# -*- coding: utf-8 -*-
import paramiko

c = paramiko.SSHClient()
c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
c.connect('10.1.1.112', username='pi', password='raspberrypi', timeout=15)

cmds = [
    ('进程',       "ps aux | grep -E 'petcar|flask|python.*5000' | grep -v grep"),
    ('远端目录',   'ls -la /home/pi/AITank/petcar/ 2>/dev/null | head -20'),
    ('启动脚本',   'cat /home/pi/AITank/petcar/start.sh 2>/dev/null'),
    ('systemd',    'systemctl list-units --type=service 2>/dev/null | grep -i petcar || echo NO_SYSTEMD'),
    ('端口5000',   "ss -tlnp 2>/dev/null | grep 5000 || netstat -tlnp 2>/dev/null | grep 5000"),
    ('main.py',    'head -30 /home/pi/AITank/petcar/main.py 2>/dev/null'),
]
for label, cmd in cmds:
    print(f'\n=== {label} ===')
    _, so, se = c.exec_command(cmd, timeout=10)
    out = so.read().decode(errors='replace').strip()
    err = se.read().decode(errors='replace').strip()
    print(out or '(无输出)')
    if err:
        print(f'[err] {err[:300]}')

c.close()
print('\n[done]')
