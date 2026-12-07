#!/bin/bash
set -e
cd /media/sf_duck

echo "=== Step 1: 清理旧进程 ==="
pkill -9 -f rsync 2>/dev/null || true
pkill -9 -f do_rsync 2>/dev/null || true
pkill -9 -f wait_finish 2>/dev/null || true
pkill -9 -f dd_shrink 2>/dev/null || true
sleep 2
umount /media/sf_duck/src_boot 2>/dev/null || true
umount /media/sf_duck/src_root 2>/dev/null || true
umount /media/sf_duck/dst_boot 2>/dev/null || true
umount /media/sf_duck/dst_root 2>/dev/null || true
losetup -d /dev/loop14 2>/dev/null || true
echo "done"

echo "=== Step 2: dd 整张 SD 卡 ==="
rm -f aitank.img aitank.zero.img aitank.img.xz
dd if=/dev/sdc of=aitank.img bs=4M status=progress 2>&1 | tail -3
ls -lh aitank.img

echo "=== Step 3: 安装 qemu-img ==="
which qemu-img 2>/dev/null || apt-get install -y qemu-utils 2>&1 | tail -3

echo "=== Step 4: qemu-img 转 raw（跳过零块！）==="
# raw -> raw 会自动识别零块并紧凑
qemu-img convert -p -O raw aitank.img aitank.shrunk.img 2>&1
ls -lh aitank.shrunk.img

echo "=== Step 5: 对比大小 ==="
echo "原SD卡总扇区: $(fdisk -l /dev/sdc | grep sdc$ | awk '{print $7}')"
echo "原始img: $(ls -lh aitank.img | awk '{print $5}')"
echo "紧凑img: $(ls -lh aitank.shrunk.img | awk '{print $5}')"

echo "=== Step 6: 用 shrunk 替换原 img ==="
mv aitank.shrunk.img aitank.img
ls -lh aitank.img

echo "=== Step 7: xz 压缩 ==="
xz -T0 -9 aitank.img 2>&1
ls -lh aitank.img.xz

echo ""
echo "================================"
echo "  DONE!"
ls -lh aitank.img.xz
echo "================================"
