#!/usr/bin/env bash
# ============================================================================
# fix-camera.sh — AI-PetCar 摄像头固化为 USB（移除 imx219 CSI）
# ----------------------------------------------------------------------------
# 每台板子接进来后执行:  bash fix-camera.sh
#
# 根因: /boot/firmware/config.txt 硬写了 dtoverlay=imx219
#       + camera_auto_detect=1 会自动探测 CSI
#       每次开机内核刷一堆 imx219 probe failed -121 错误
#       USB 摄像头已经是 /dev/video0, 不需要 CSI
#
# 做 3 件事:
#   1. 注释掉 dtoverlay=imx219 (及 imx296/imx519 兄弟)
#   2. camera_auto_detect=0
#   3. 备份原 config.txt, 修改前先备份
# ============================================================================

set -uo pipefail

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; NC='\033[0m'
info()  { printf '\n\033[1;34m==> %s\033[0m\n' "$*"; }
ok()    { printf '  \033[1;32m✔ %s\033[0m\n' "$*"; }
err()   { printf '  \033[1;31m✖ %s\033[0m\n' "$*"; }

# 新版 Pi OS (Trixie) 在 /boot/firmware/config.txt
CFG="/boot/firmware/config.txt"
SUDO_PASS="${SUDO_PASS:-raspberry}"

info "检测 config.txt"
if [ ! -f "$CFG" ]; then
    # 老路径 fallback
    CFG="/boot/config.txt"
fi
if [ ! -f "$CFG" ]; then
    err "找不到 config.txt!"; exit 1
fi
ok "使用 $CFG"

# 1. 备份
info "备份原 config.txt"
echo "$SUDO_PASS" | sudo -S cp "$CFG" "${CFG}.bak.$(date +%Y%m%d_%H%M%S)"
ok "已备份"

# 2. 注释掉所有 imx219/imx296/imx519 相关 dtoverlay
info "移除 CSI 摄像头 overlay"
for cam in imx219 imx296 imx519 arducam; do
    # 注释掉单独一行 (dtoverlay=imx219 或 dtoverlay=imx219,xxx)
    echo "$SUDO_PASS" | sudo -S sed -i \
        -E "s/^([[:space:]]*)dtoverlay=${cam}([[:space:],].*)?$/\1# dtoverlay=${cam}\2  # AI-PetCar: 固化 USB 摄像头/" \
        "$CFG"
done
ok "已注释掉 CSI overlay"

# 3. 关 camera_auto_detect (1→0)
info "关闭自动摄像头探测"
echo "$SUDO_PASS" | sudo -S sed -i \
    -E 's/^camera_auto_detect=1$/camera_auto_detect=0  # AI-PetCar: 用 USB 摄像头, 不再探测 CSI/' \
    "$CFG"
ok "camera_auto_detect=0"

# 4. 显示修改结果
echo ""
echo "--- 修改后的 config.txt (camera 相关) ---"
echo "$SUDO_PASS" | sudo -S grep -nE 'camera|imx|arducam|csi|display_auto|dtoverlay=' "$CFG"

echo ""
echo -e "${YELLOW}==================================================${NC}"
echo -e "${YELLOW}  固化完成! 需要 reboot 生效.${NC}"
echo -e "${YELLOW}  reboot 后 dmesg | grep imx219 应该为空${NC}"
echo -e "${YELLOW}  USB 摄像头仍在 /dev/video0${NC}"
echo -e "${YELLOW}==================================================${NC}"
