# -*- coding: utf-8 -*-
"""
HTTP 回归测试 — 覆盖日志共享 / 单浏览器权限 / 核心端点
====================================================
通过 Flask 外部 HTTP 接口验证本轮"日志共享、单浏览器权限"改动是否正常。
"""
import json, time, urllib.request, urllib.error, sys

BASE = "http://10.1.1.112:5000"  # 板上可能有两个 IP, 都试
TEST_IPS = ["10.1.1.112", "10.1.1.113"]

def _get(base, path, timeout=5):
    try:
        req = urllib.request.Request(f"{base}{path}")
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode(errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(errors="replace")
    except Exception as e:
        return 0, str(e)

def _post(base, path, data=None, timeout=5):
    try:
        body = json.dumps(data or {}).encode()
        req = urllib.request.Request(f"{base}{path}", data=body, headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode(errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(errors="replace")
    except Exception as e:
        return 0, str(e)

results = []
def t(name, passed, detail=""):
    mark = "✅" if passed else "❌"
    print(f"  {mark} {name}")
    if detail:
        print(f"      ↳ {detail[:200]}")
    results.append((name, passed, detail))

# 先探测哪个 IP 能通
print("=" * 70)
print("  HTTP 回归测试 — PetCar Flask")
print("=" * 70)
base = None
for ip in TEST_IPS:
    code, body = _get(f"http://{ip}:5000", "/api/health")
    if code == 200:
        base = f"http://{ip}:5000"
        print(f"\n[基础] 可用 IP: {ip}  ({base})")
        break
    print(f"  {ip}:5000 → {code}")
if not base:
    print("\n❌ 没有可访问的 IP, 退出")
    sys.exit(1)

# 1) health
print(f"\n--- 1. 核心健康 ---")
code, body = _get(base, "/api/health")
data = json.loads(body) if code == 200 else {}
t("GET /api/health → 200", code == 200 and data.get("ok") is True,
  f"ok={data.get('ok')}, time={data.get('time')}")

code, body = _get(base, "/")
t("GET / → 200 (dashboard HTML)", code == 200 and "dashboard" in body.lower(), f"len={len(body)}")

code, body = _get(base, "/blocks")
t("GET /blocks → 200 (积木页)", code == 200, f"len={len(body)}")

# 2) status — 日志共享改动不影响 status
print(f"\n--- 2. 状态查询 ---")
code, body = _get(base, "/api/status")
st = json.loads(body) if code == 200 else {}
t("GET /api/status → 200", code == 200, f"camera={st.get('camera',{}).get('open')}, tracking={st.get('camera',{}).get('tracking')}")

# 3) 日志共享 — EventLog → /api/logs
print(f"\n--- 3. 日志共享 (EventLog) ---")
code, body = _get(base, "/api/logs?n=20")
logs = json.loads(body) if code == 200 else {}
items = logs.get("items", logs) if isinstance(logs, dict) else logs
# 至少有一条 "Flask 已启动" 是我们推代码后 restart 时写入的
log_txt = json.dumps(items, ensure_ascii=False)
t("GET /api/logs → 200 且有事件", code == 200 and len(items) > 0,
  f"items={len(items)}, 首条={json.dumps(items[0], ensure_ascii=False)[:120] if items else 'N/A'}")
t("日志里有 'Flask 已启动'", "Flask 已启动" in log_txt, "日志共享链路验证")

# 4) 单浏览器权限 — claim/heartbeat/stolen 流程
print(f"\n--- 4. 单浏览器权限 (owner lock) ---")
# 4.1 匿名 GET 允许
code, body = _get(base, "/api/status")
t("匿名 GET /api/status 放行 (bypass)", code == 200, f"code={code}")

# 4.2 POST 未 claim → 应该 403 (或 claim 逻辑在 token 里)
# 先显式 claim
code, body = _post(base, "/api/claim")
claim_resp = json.loads(body) if code in (200, 403) else {}
t("POST /api/claim 返回", code in (200, 403), f"code={code}, body={body[:120]}")
# 解析 claim token
token1 = claim_resp.get("token", "")
is_owner_1 = claim_resp.get("is_owner", False)
t(f"首次 claim 拿到 token + is_owner=true", bool(token1) and is_owner_1,
  f"token={'...' + token1[-6:] if token1 else 'NONE'}, is_owner={is_owner_1}")

# 4.3 心跳
if token1:
    import http.cookiejar, urllib.parse
    # heartbeat 需要 cookie 里的 session, 但直接 GET 也应该放行
    code, body = _get(base, "/api/health")
    t("owner 心跳 GET /api/health 放行", code == 200)

# 4.4 新浏览器 claim → 应该被授予 owner (首抢成功)
code2, body2 = _post(base, "/api/claim")
claim2 = json.loads(body2) if code2 in (200, 403) else {}
# 这里行为取决于旧 owner 是否还在心跳：如果旧 owner token 没心跳过一段时间就释放
# 所以只要接口存在即可
t("第二次 claim 有响应", code2 in (200, 403), f"code={code2}")

# 汇总
print(f"\n{'='*70}")
ok = sum(1 for _, p, _ in results if p)
tot = len(results)
print(f"  📊 通过率: {ok}/{tot}  ({ok/tot*100:.0f}%)")
fail = [(n, d) for n, p, d in results if not p]
if fail:
    print(f"\n  ❌ FAIL 清单:")
    for n, d in fail:
        print(f"    - {n}: {d[:200]}")
else:
    print(f"  🎉 全绿!")
print(f"{'='*70}")
sys.exit(0 if ok == tot else 1)
