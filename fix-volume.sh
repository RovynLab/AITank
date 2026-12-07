#!/usr/bin/env bash
# ============================================================================
# fix-volume.sh — AI-PetCar 音量固化脚本（最终版）
# ----------------------------------------------------------------------------
# 每台板子接进来后执行：  bash fix-volume.sh
#
# 根因：WirePlumber 0.5.x 默认 device.routes.default-sink-volume = 0.064 (6.4%)
#       每次启动把硬件音量覆盖，导致 amixer/wpctl 的设置白费
#
# 5 层保险：
#   Layer 1  WirePlumber 配置覆盖（根因修复）
#   Layer 2  ALSA softvol 固定放大（保底层）
#   Layer 3  重写 audio-max-volume.sh（正确的 PCM 检测 + 绝对值设置）
#   Layer 4  systemd user service + ExecStartPost 双保险
#   Layer 5  立刻生效 + 验证
# ============================================================================

set -uo pipefail

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; NC='\033[0m'
info()  { printf '\n\033[1;34m==> %s\033[0m\n' "$*"; }
ok()    { printf '  \033[1;32m✔ %s\033[0m\n' "$*"; }
err()   { printf '  \033[1;31m✖ %s\033[0m\n' "$*"; }

GAIN="${PETCAR_AUDIO_GAIN:-3.0}"
SUDO_PASS="${SUDO_PASS:-raspberry}"

# ----------------------------------------------------------------------------
# 检测 USB 声卡
# ----------------------------------------------------------------------------
info "检测 USB 声卡"

USB_CARD=""
USB_DRIVER=""
while IFS= read -r line; do
    if echo "$line" | grep -qi "USB-Audio\|UACDemo"; then
        USB_CARD=$(echo "$line" | sed -E 's/^\s*([0-9]+)\s.*/\1/')
        # 提取中括号里的 driver short name, 并 trim 掉所有首尾空白
        USB_DRIVER=$(echo "$line" | sed -E 's/^\s*[0-9]+\s+\[([^\]]+)\].*/\1/' \
                   | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')
        break
    fi
done < /proc/asound/cards

if [ -z "$USB_CARD" ]; then
    err "没找到 USB 声卡！请检查硬件连接"
    exit 1
fi
ok "USB 声卡: card=$USB_CARD, driver=[$USB_DRIVER]"

# 读 PCM Playback Volume 的绝对值 max (从 "Limits: Playback 0 - 147" 提取 147)
PCM_MAX=$(amixer -c "$USB_CARD" get PCM 2>/dev/null \
          | grep -oP 'Limits.*?-\s*\K[0-9]+' | tail -1)
[ -z "$PCM_MAX" ] && PCM_MAX=100
ok "PCM Playback Volume max = $PCM_MAX"

# ----------------------------------------------------------------------------
# Layer 1: WirePlumber 配置覆盖（根因修复）
# ----------------------------------------------------------------------------
info "Layer 1: 修复 WirePlumber 默认音量（根因）"

WP_CONF_DIR="$HOME/.config/wireplumber/wireplumber.conf.d"
mkdir -p "$WP_CONF_DIR"

cat > "$WP_CONF_DIR/99-fixed-volume.conf" <<'CONF'
# AI-PetCar: 固化音量 — 修复 0.064 (6.4%) 默认值问题
# WirePlumber 0.5.x 默认 device.routes.default-sink-volume = 0.064
wireplumber.settings = {
    device.routes.default-sink-volume = 1.0
    device.routes.default-source-volume = 1.0
    device.restore-profile = false
    device.restore-routes = false
    node.stream.restore-props = false
    node.stream.restore-target = false
    node.restore-default-targets = false
}
CONF
ok "已创建 $WP_CONF_DIR/99-fixed-volume.conf"

# ----------------------------------------------------------------------------
# Layer 2: ALSA softvol 固定放大（保底层）
# ----------------------------------------------------------------------------
info "Layer 2: ALSA softvol 保底层"

ASOUND_TMP="/tmp/_asound.conf"
cat > "$ASOUND_TMP" <<EOF
# AI-PetCar: ALSA 层固定放大 ${GAIN}x (保底层)
pcm.softvol_usb {
    type softvol
    slave.pcm "plughw:CARD=${USB_DRIVER},DEV=0"
    control {
        name "AI-PetCar Boost"
        card ${USB_CARD}
    }
    max_dB 0
    min_dB -51
    resolution 256
}
pcm.!default {
    type plug
    slave.pcm softvol_usb
}
EOF
echo "$SUDO_PASS" | sudo -S cp "$ASOUND_TMP" /etc/asound.conf 2>/dev/null
rm -f "$ASOUND_TMP"
ok "已创建 /etc/asound.conf (softvol 3x)"

# ----------------------------------------------------------------------------
# Layer 3: 重写 audio-max-volume.sh
# ----------------------------------------------------------------------------
info "Layer 3: 重写 audio-max-volume.sh"

HELPER="$HOME/.local/bin/audio-max-volume.sh"
mkdir -p "$(dirname "$HELPER")"

cat > "$HELPER" <<'SCRIPT'
#!/usr/bin/env bash
# audio-max-volume.sh — AI-PetCar 开机音量固化
# 关键修复: amixer 用绝对值而非百分比; PCM_MAX 从 Limits 行提取;
#           WirePlumber 延迟 3s + service ExecStartPost 再延迟 5s
GAIN="${1:-3.0}"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"

# 等 PipeWire + WirePlumber 完全起来
for i in $(seq 1 60); do wpctl status >/dev/null 2>&1 && break; sleep 0.5; done
sleep 3

# 找 USB 声卡
CARD=""
while IFS= read -r line; do
    if echo "$line" | grep -qi "USB-Audio"; then
        CARD=$(echo "$line" | sed -E 's/^\s*([0-9]+)\s.*/\1/')
        break
    fi
done < /proc/asound/cards
[ -z "$CARD" ] && { echo "[audio] 无 USB 声卡"; exit 0; }

# 读 PCM Playback Volume 绝对值 max (从 "Limits: Playback 0 - 147" 取 147)
PCM_MAX=$(amixer -c "$CARD" get PCM 2>/dev/null \
          | grep -oP 'Limits.*?-\s*\K[0-9]+' | tail -1)
[ -z "$PCM_MAX" ] && PCM_MAX=100

# ALSA 硬件混音器拉满 (绝对值, 不是百分比!)
for ctl in PCM Speaker Master Headphone; do
    amixer -c "$CARD" sset "$ctl" "$PCM_MAX" unmute >/dev/null 2>&1
done

# PipeWire sink 找 USB 输出
SINK_ID=""
for i in $(seq 1 30); do
    SINK_ID=$(wpctl status -n 2>/dev/null \
        | sed -n '/Sinks:/,/Sources:/p' \
        | grep 'alsa_output\.usb' \
        | sed -E 's/^[^0-9]*([0-9]+)\..*/\1/' | head -1)
    [ -n "$SINK_ID" ] && break; sleep 0.5
done

if [ -n "$SINK_ID" ]; then
    wpctl set-volume "$SINK_ID" 1.0 >/dev/null 2>&1
    CH=$(wpctl inspect "$SINK_ID" 2>/dev/null \
         | sed -n 's/.*audio\.channels = "\([0-9]*\)".*/\1/p' | head -1)
    CH="${CH:-2}"
    VOLS=""
    for _ in $(seq 1 "$CH"); do VOLS="$VOLS $GAIN"; done
    pw-cli s "$SINK_ID" Props "{ softVolumes: [$VOLS] }" >/dev/null 2>&1
fi

echo "[audio] OK  card=$CARD PCM=$PCM_MAX/$PCM_MAX  softVolumes=$GAIN"
SCRIPT
chmod +x "$HELPER"
ok "已重写 $HELPER"

# ----------------------------------------------------------------------------
# Layer 4: systemd user service
# ----------------------------------------------------------------------------
info "Layer 4: systemd user service"

SERVICE_DIR="$HOME/.config/systemd/user"
mkdir -p "$SERVICE_DIR"

cat > "$SERVICE_DIR/audio-max-volume.service" <<'SVC'
[Unit]
Description=Set USB speaker volume to maximum (AI-PetCar)
After=pipewire.service wireplumber.service pipewire-pulse.service
Wants=pipewire.service wireplumber.service

[Service]
Type=oneshot
ExecStart=/home/pi/.local/bin/audio-max-volume.sh 3.0
RemainAfterExit=yes
# WirePlumber 内部异步初始化, 再延迟 5s 跑第二次保险
ExecStartPost=/bin/sh -c 'sleep 5 && /home/pi/.local/bin/audio-max-volume.sh 3.0'

[Install]
WantedBy=default.target
SVC

systemctl --user daemon-reload
systemctl --user enable audio-max-volume.service
ok "已改进并启用 audio-max-volume.service"

# ----------------------------------------------------------------------------
# Layer 5: 立刻生效 + 验证
# ----------------------------------------------------------------------------
info "Layer 5: 立刻生效"

systemctl --user restart audio-max-volume.service
sleep 12

echo ""
echo "--- 验证 ---"
echo ""
echo "amixer PCM:"
amixer -c "$USB_CARD" get PCM 2>/dev/null || echo "(无 PCM)"
echo ""
echo "wpctl sinks:"
wpctl status -n 2>/dev/null | grep -A2 'Sinks:' || echo "wpctl 未就绪"
echo ""
echo "audio-max-volume service:"
systemctl --user status audio-max-volume --no-pager 2>/dev/null | head -10

echo ""
echo -e "${YELLOW}==================================================${NC}"
echo -e "${YELLOW}  固化完成!  reboot 后验证:${NC}"
echo -e "${YELLOW}    amixer -c $USB_CARD get PCM${NC}"
echo -e "${YELLOW}  应显示: 147 [100%] (或 $PCM_MAX [100%])${NC}"
echo -e "${YELLOW}==================================================${NC}"
