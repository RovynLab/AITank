#!/usr/bin/env python3
"""
boot_net_service.py — AITank 开机网络配置守护脚本
=================================================

策略（按用户需求 4 条规则实现）：

  1. 有线优先：开机检测 eth0 物理链路（/sys/class/net/eth0/carrier）
     - 链路 up → 断开 wlan0，激活 eth0（NetworkManager 自带 DHCP）
     - 链路 down → 走 WiFi 流程
  2. WiFi 首选出厂 SSID "eserc"（密码 loongson@eserc），5GHz band "a" 优先
     - 连续尝试 3 次，每次失败都重新 rescan 再试
  3. 3 次全败 → 回退到"上次成功连接"的 SSID
     - 从 ~pi/.aitank_last_wifi.json 读取（aitank-menu 同样写这个文件）
  4. 本脚本只管"开机首次联网"，跑完即退出（Type=oneshot）
     - aitank-menu 的 WiFi 扫描/连接功能仍然独立生效，互不干扰
     - 菜单在运行期用 nmcli 改 WiFi 是运行期行为，本脚本不干预

运行身份：root（systemd service 里不写 User=，默认 root）
原因：nmcli 扫描/连接在 polkit<126 或 polkit>=126 上表现不一，
      以 root 运行可以完全绕过 polkit 权限差异，保证开机连得上。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time

# ============ 常量 ============
ETH_IFACE = "eth0"
WIFI_IFACE = "wlan0"
DEFAULT_SSID = "eserc"
DEFAULT_PASS = "loongson@eserc"
# 与 aitank_menu.network_manager._LAST_WIFI_FILE 保持一致（pi 用户目录）
LAST_WIFI_FILE = "/home/pi/.aitank_last_wifi.json"

WIFI_CONNECT_ATTEMPTS = 3      # 出厂 SSID 尝试次数
NM_WAIT_SECONDS = 20           # 等 NetworkManager 起来的最长时长
LINK_WAIT_SECONDS = 30         # 等 eth0 carrier 稳定的最长时长


# ============ 日志 ============
def log(msg: str) -> None:
    # systemd 会把 stderr 收集到 journalctl
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    print(f"[boot-net {ts}] {msg}", file=sys.stderr, flush=True)


# ============ nmcli 封装 ============
def _run(cmd: list[str], timeout: int = 15) -> tuple[int, str, str]:
    """nmcli 调用；root 身份无需 sudo，直接跑"""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"
    except FileNotFoundError:
        return 127, "", f"command not found: {cmd[0]}"


def wait_for_nm() -> bool:
    """等 NetworkManager 就绪（最多 NM_WAIT_SECONDS 秒）"""
    start = time.time()
    while time.time() - start < NM_WAIT_SECONDS:
        rc, out, _ = _run(["nmcli", "-t", "-g", "running", "general", "status"])
        if rc == 0 and out.strip() == "running":
            log("NetworkManager is running")
            return True
        time.sleep(1)
    log(f"NetworkManager not ready within {NM_WAIT_SECONDS}s, giving up")
    return False


def carrier_up(iface: str) -> Optional[bool]:
    """读 /sys/class/net/<iface>/carrier 判断物理链路
    True=链路通、False=断开、None=接口不存在
    """
    try:
        with open(f"/sys/class/net/{iface}/carrier") as f:
            return f.read().strip() == "1"
    except FileNotFoundError:
        log(f"interface {iface} does not exist")
        return None
    except Exception as e:
        log(f"failed to read carrier for {iface}: {e}")
        return None


def get_ip(iface: str) -> str:
    rc, out, _ = _run(["ip", "-o", "-4", "addr", "show", iface])
    if rc != 0:
        return ""
    m = re.search(r"inet\s+(\d+\.\d+\.\d+\.\d+)", out)
    return m.group(1) if m else ""


def _disable_wifi_autoconnect() -> int:
    """遍历所有 WiFi profile，禁掉 autoconnect。返回处理数量"""
    rc, out, _ = _run(["nmcli", "-t", "-f", "NAME,TYPE", "connection", "show"])
    disabled = 0
    if rc == 0:
        for line in out.split("\n"):
            name, _, typ = line.rpartition(":")
            if typ in ("802-11-wireless", "wifi") and name:
                _run(["nmcli", "connection", "modify", name,
                      "connection.autoconnect", "no"])
                disabled += 1
    if disabled:
        log(f"disabled autoconnect on {disabled} WiFi profiles")
    return disabled


# ============ 有线流程 ============
def setup_wired() -> bool:
    """启用 eth0：确保 managed、断 wlan0、禁 WiFi autoconnect、（必要时）激活有线"""
    log("=== Wired path: eth0 carrier detected ===")

    # 1) 确保 eth0 被 NetworkManager 托管
    _run(["nmcli", "device", "set", ETH_IFACE, "managed", "yes"])
    time.sleep(0.2)

    # 2) 断开 WiFi + 禁掉所有 WiFi profile 的 autoconnect
    rc, _, _ = _run(["nmcli", "device", "disconnect", WIFI_IFACE])
    log(f"disconnect wlan0: rc={rc}")
    _disable_wifi_autoconnect()
    time.sleep(0.3)

    # 3) 判断 eth0 现状：已连且有 IP → 直接收工；否则才去 connect
    ip_already = get_ip(ETH_IFACE)
    states = _device_states()
    if states[ETH_IFACE] == "connected" and ip_already:
        log(f"eth0 already connected with IP {ip_already}, keep it, no re-connect")
        return True

    # 4) 需要重新连接有线
    log(f"eth0 not connected (state={states[ETH_IFACE]}, cur_IP={ip_already}), activating")
    rc, out, err = _run(["nmcli", "device", "connect", ETH_IFACE], timeout=20)
    log(f"'nmcli device connect {ETH_IFACE}': rc={rc} out={out[:80]} err={err[:80]}")

    # 5) 等 DHCP 拿 IP（最多 12s）
    for _ in range(15):
        ip = get_ip(ETH_IFACE)
        if ip:
            log(f"✅ eth0 got IP {ip}")
            return True
        time.sleep(0.8)

    # 6) 兜底：手动 dhclient
    log("DHCP via NM failed, falling back to dhclient")
    rc2, out2, err2 = _run(["dhclient", "-v", ETH_IFACE], timeout=20)
    log(f"dhclient: rc={rc2} out={out2[:80]} err={err2[:80]}")
    ip = get_ip(ETH_IFACE)
    if ip:
        log(f"✅ eth0 got IP {ip} (dhclient)")
        return True

    log("❌ wired DHCP failed")
    return False


# ============ WiFi 流程 ============
def ensure_wifi_managed() -> None:
    """确保 wlan0 被托管、radio 打开"""
    _run(["nmcli", "device", "set", WIFI_IFACE, "managed", "yes"])
    _run(["nmcli", "radio", "wifi", "on"])
    time.sleep(0.5)


def _delete_profile(ssid: str) -> None:
    """删掉同名旧 profile（密码错残留会导致连不上）"""
    rc, out, _ = _run(["nmcli", "-t", "-f", "NAME,TYPE", "connection", "show"])
    if rc != 0:
        return
    for line in out.split("\n"):
        name, _, typ = line.rpartition(":")
        if name == ssid and typ in ("802-11-wireless", "wifi"):
            _run(["nmcli", "connection", "delete", name], timeout=10)


def _scan_and_connect_wifi(ssid: str, password: str) -> bool:
    """连接指定 SSID；返回是否拿到 IP

    注意：**不**用 nmcli 的 band 参数（部分旧版本 nmcli 不支持，会报
    'invalid extra argument band'）。5GHz 优先靠 WiFi 自身信号优先级，
    NetworkManager 扫描时会自动把 5GHz 同 SSID 排在前面。
    """
    _delete_profile(ssid)

    _run(["nmcli", "device", "disconnect", WIFI_IFACE], timeout=8)
    time.sleep(0.6)

    _run(["nmcli", "device", "wifi", "rescan"], timeout=10)
    time.sleep(1.2)

    base = ["nmcli", "device", "wifi", "connect", ssid]
    if password:
        base += ["password", password]

    last_err = ""
    hard_fail = False
    for attempt in range(3):
        rc, out, err = _run(base, timeout=30)
        blob = f"{out} {err}".strip()
        low = blob.lower()
        if rc == 0 and "error:" not in low:
            for _ in range(10):
                if get_ip(WIFI_IFACE):
                    break
                time.sleep(0.8)
            if get_ip(WIFI_IFACE):
                _run(["nmcli", "connection", "modify", ssid,
                      "connection.autoconnect", "yes"], timeout=8)
                _save_last_wifi(ssid, password)
                log(f"✅ connected '{ssid}', IP={get_ip(WIFI_IFACE)}")
                return True
            log(f"connect returned ok but no DHCP IP: {blob[:80]}")
        else:
            last_err = re.sub(r"^error:\\s*", "", blob) or "connect failed"
            log(f"connect '{ssid}' attempt {attempt+1}: {last_err[:100]}")

        if "no network with ssid" in low:
            _run(["nmcli", "device", "wifi", "rescan"], timeout=10)
            time.sleep(1.5)
            continue

        hard_fail = any(k in low for k in (
            "bad password", "invalid password", "secrets",
            "802.1x", "8021x", "timed out", "no active connection"
        ))
        if hard_fail:
            break

    if hard_fail:
        log(f"hard failure for '{ssid}': {last_err[:80]}")
    return False


def _save_last_wifi(ssid: str, password: str) -> None:
    """持久化（root 写 pi 目录，注意 chown 让菜单后续能读）"""
    try:
        data = {"ssid": ssid, "password": password}
        fd = os.open(LAST_WIFI_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(data, f)
        # 让 pi 用户能读写（aitank-menu 后续 connect_wifi 要能覆盖它）
        os.chown(LAST_WIFI_FILE, 1000, 1000)
        os.chmod(LAST_WIFI_FILE, 0o600)
        log(f"saved last_wifi: {ssid}")
    except Exception as e:
        log(f"save last_wifi failed: {e}")


def _load_last_wifi() -> dict | None:
    try:
        with open(LAST_WIFI_FILE, "r") as f:
            d = json.load(f)
        if isinstance(d, dict) and d.get("ssid"):
            return d
    except Exception:
        pass
    return None


def setup_wifi() -> bool:
    """WiFi 主流程：出厂 SSID 3 次 → 回退 last_wifi"""
    log("=== WiFi path: no wired carrier ===")
    ensure_wifi_managed()

    # 1) 出厂 SSID，WIFI_CONNECT_ATTEMPTS 次机会
    for i in range(1, WIFI_CONNECT_ATTEMPTS + 1):
        log(f"[WiFi attempt {i}/{WIFI_CONNECT_ATTEMPTS}] trying factory SSID '{DEFAULT_SSID}'")
        if _scan_and_connect_wifi(DEFAULT_SSID, DEFAULT_PASS):
            return True
        time.sleep(1)

    # 2) 回退上次成功
    last = _load_last_wifi()
    if last and last.get("ssid") and last["ssid"] != DEFAULT_SSID:
        log(f"factory SSID failed, falling back to last success: '{last['ssid']}'")
        if _scan_and_connect_wifi(last["ssid"], last.get("password", "")):
            return True
    else:
        log("no last_wifi fallback available")

    log("❌ all WiFi attempts failed")
    return False


# ============ 入口 ============
def _device_states() -> dict:
    """返回 {eth0: str, wlan0: str}，str 为 connected/disconnected/unknown"""
    states = {ETH_IFACE: "unknown", WIFI_IFACE: "unknown"}
    rc, out, _ = _run(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE", "device", "status"])
    if rc == 0:
        for line in out.split("\n"):
            parts = line.split(":")
            if len(parts) < 3:
                continue
            dev, dtype, state = parts[0], parts[1], parts[2]
            if dev == ETH_IFACE:
                states[ETH_IFACE] = state
            elif dev == WIFI_IFACE:
                states[WIFI_IFACE] = state
    return states


def main() -> int:
    log("--- AITank boot-net starting ---")

    if not wait_for_nm():
        return 1

    # 等待 eth0 链路就绪：**两个条件同时满足**才算"有线好"
    #   1) carrier_up(eth0) is True         — 物理链路通（插了网线）
    #   2) NM 视角 eth0 state == connected  — NM 已连好、DHCP 已完成
    #
    # 为什么要等 NM connected：开机瞬间 eth0 接口已存在、carrier=False 仍
    # 是 auto-negotiation 中，直接判 carrier 会误判"无有线" → 走 WiFi。
    # 等到 NM connected 才算真的稳定。
    start = time.time()
    decision: str | None = None   # "wired" | "wifi" | None
    last_carrier = None
    last_state = None
    while time.time() - start < LINK_WAIT_SECONDS:
        v = carrier_up(ETH_IFACE)
        st = _device_states().get(ETH_IFACE, "unknown")
        elapsed = int(time.time() - start)
        if v is None:
            if elapsed % 5 == 0:
                log(f"  waiting: eth0 interface not up yet ({elapsed}s)")
            time.sleep(1)
            continue
        # 两个条件都满足 → 有线好
        if v is True and st == "connected":
            decision = "wired"
            log(f"  waiting: carrier=True eth0_state=connected ✅ ({elapsed}s)")
            break
        # 两个条件都满足"有线不存在" → 走 WiFi
        # 但这要稳定 2 次才确认（避免过渡态）
        if v is False and st in ("disconnected", "unmanaged", "unknown"):
            if v == last_carrier and st == last_state:
                # 连续两次都是 False+disconnected
                decision = "wifi_no_wired"
                log(f"  waiting: carrier=False eth0_state={st} (stable, {elapsed}s)")
                break
            last_carrier, last_state = v, st
        if elapsed % 5 == 0:
            log(f"  waiting: carrier={v} eth0_state={st} ({elapsed}s)")
        time.sleep(1)

    if decision is None:
        # 超时：取最后一次 carrier 判定
        final_carrier = carrier_up(ETH_IFACE)
        final_state = _device_states().get(ETH_IFACE, "unknown")
        if final_carrier is True or final_state == "connected":
            decision = "wired"
            log(f"  link wait timeout, leaning wired (carrier={final_carrier} state={final_state})")
        else:
            decision = "wifi_no_wired"
            log(f"  link wait timeout, leaning wifi")

    states = _device_states()
    log(f"FINAL: decision={decision}  eth0_state={states[ETH_IFACE]}  wlan0_state={states[WIFI_IFACE]}")

    if decision == "wired":
        # 不管 wlan0 当前状态如何，强制断开 + 禁 autoconnect。
        # 背景：开机时 NM 可能已经根据旧 profile 的 autoconnect=yes 发起了
        # in-flight 的 WiFi 连接；boot-net 判定 wlan0=disconnected 只是
        # NM 还没来得及连上而已，必须主动断一次才能打断 in-flight 连接。
        log("=== enforcing wired priority ===")
        _run(["nmcli", "device", "disconnect", WIFI_IFACE])
        _disable_wifi_autoconnect()
        time.sleep(0.5)
        if states[ETH_IFACE] == "connected" and get_ip(ETH_IFACE):
            log(f"eth0 already connected with IP {get_ip(ETH_IFACE)}, done")
            return 0
        return 0 if setup_wired() else 1
    else:
        # decision == "wifi_no_wired"
        if states[WIFI_IFACE] == "connected":
            ip = get_ip(WIFI_IFACE)
            if ip:
                log(f"no wired, wlan0 already connected with IP {ip} — keeping it")
                return 0
        return 0 if setup_wifi() else 1


if __name__ == "__main__":
    sys.exit(main())
