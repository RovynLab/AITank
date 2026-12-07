#!/bin/bash
# 极简 shrink：truncate 原文件 + xz 压缩
set +e
exec 2>&1
date
echo "======== shrink aitank_new1.img ========"

IMG=/media/sf_duck/aitank_new1.img
ls -lh $IMG

# === 1. loop 挂载 ===
LOOP=""
for i in 14 15 16 17 18 19 20; do
  if ! losetup /dev/loop$i 2>/dev/null; then
    LOOP=/dev/loop$i
    break
  fi
done
if [ -z "$LOOP" ]; then
  # 试等 loop14 释放
  for i in $(seq 1 20); do
    if ! losetup /dev/loop14 2>/dev/null; then
      LOOP=/dev/loop14; break
    fi
    losetup -d /dev/loop14 2>/dev/null
    sleep 0.5
  done
fi
if [ -z "$LOOP" ]; then
  echo "ERROR: 没空闲 loop 设备"
  exit 1
fi
echo "loop: $LOOP"
losetup -P $LOOP $IMG
sleep 1

# === 2. 查分区 + rootfs 已用 ===
echo ""
echo "--- 分区 ---"
parted -s $LOOP unit s print

echo ""
echo "--- rootfs 挂载读已用 ---"
mkdir -p /mnt/shrink_root
mount -o ro ${LOOP}p2 /mnt/shrink_root 2>&1
sleep 1
df -k /mnt/shrink_root
ROOT_USED_KB=$(df -k /mnt/shrink_root | tail -1 | awk '{print $3}')
echo "rootfs 已用: ${ROOT_USED_KB} KB ($((ROOT_USED_KB/1024)) MB)"
umount /mnt/shrink_root

# === 3. 卸载 loop ===
losetup -d $LOOP
sleep 1

# === 4. 算 truncate 目标 ===
# 原分区表:
# p1: start=16384, size=1048576 sectors (512M)
# p2: start=1064960, end=31116287 (原始 SD 卡大小)
# 
# 我们把 p2 截到 (已用 + 余量)
# p2 起始偏移 (字节) = 1064960 * 512
# p2 实际数据 = ROOT_USED_KB * 1024 + 余量(512MB)
# 总 img 大小 = p2_start_offset + p2_data
P2_START_SEC=1064960
SECTOR=512
P2_START_BYTES=$((P2_START_SEC * SECTOR))
P2_USED_BYTES=$((ROOT_USED_KB * 1024 + 512 * 1024 * 1024))  # 512MB 余量
NEW_TOTAL=$((P2_START_BYTES + P2_USED_BYTES))
# 对齐到 1MB
NEW_TOTAL=$(( NEW_TOTAL / 1024 / 1024 * 1024 * 1024 ))
echo ""
echo "--- 截断计算 ---"
echo "p2 起始: $P2_START_BYTES bytes"
echo "p2 已用: ${ROOT_USED_KB}KB, 加512MB余量"
echo "截断目标: $NEW_TOTAL bytes ($(( NEW_TOTAL/1024/1024 )) MB)"
IMG_OLD=$(stat -c%s $IMG)
echo "原大小: $IMG_OLD bytes ($(( IMG_OLD/1024/1024 )) MB)"

# === 5. truncate ===
echo ""
echo "--- truncate ---"
truncate -s $NEW_TOTAL $IMG 2>&1
echo "truncate exit=$?"
ls -lh $IMG

# === 6. 重新 loop 挂载验证 ===
echo ""
echo "--- 验证 ---"
LOOP2=$(losetup -f --show -P $IMG)
sleep 1
echo "新 loop: $LOOP2"
parted -s $LOOP2 unit s print 2>&1
df -k $(mount | grep $LOOP2 | grep -oP '/dev/loop\d+p2') 2>&1 || true
losetup -d $LOOP2 2>/dev/null

# === 7. xz 压缩 ===
echo ""
echo "--- xz 极限压缩 ---"
IMG_SIZE=$(stat -c%s $IMG)
echo "压缩前: $((IMG_SIZE / 1024 / 1024)) MB"
time xz -T0 -9 $IMG 2>&1
ls -lh ${IMG}.xz
XZ_SIZE=$(stat -c%s ${IMG}.xz)
echo "压缩后: $((XZ_SIZE / 1024 / 1024)) MB"

echo ""
echo "======== 完成 ========"
ls -lh ${IMG}.xz
date
