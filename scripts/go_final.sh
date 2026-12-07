#!/bin/bash
set +e
echo "==== 最终修复 ===="

# 1. 拆所有 loop
for i in 14 15 16 17 18; do losetup -d /dev/loop$i 2>/dev/null; done
sleep 1
rm -f /media/sf_duck/aitank_new1.img.xz

# 2. loop 挂原 Windows 来的 aitank_new1.img 看当前状态
LOOP=""
for i in 14 15 16 17 18; do
  if ! losetup /dev/loop$i 2>/dev/null; then
    LOOP=/dev/loop$i; break
  fi
done
echo "loop=$LOOP"
losetup -P $LOOP /media/sf_duck/aitank_new1.img
sleep 1
echo "--- 当前分区 ---"
sfdisk $LOOP 2>&1
echo "--- blkid ---"
blkid $LOOP ${LOOP}p1 ${LOOP}p2 2>&1
losetup -d $LOOP
sleep 1

echo ""
echo "--- Python 修 MBR identifier ---"
python3 /media/sf_duck/fix_mbr.py

echo ""
echo "--- loop 验证 ---"
LOOP2=$(losetup -f --show -P /media/sf_duck/aitank_new1.img)
sleep 1
blkid $LOOP2 ${LOOP2}p1 ${LOOP2}p2 2>&1
echo "--- 原分区表 ---"
sfdisk -d $LOOP2 2>&1
echo "--- 挂分区 ---"
mount -o ro ${LOOP2}p2 /mnt 2>&1
df -k /mnt | tail -1
echo "cmdline.txt:"
cat /media/sf_duck/cmdline.txt 2>/dev/null || (mount -o ro ${LOOP2}p1 /mnt2 2>/dev/null; cat /mnt2/cmdline.txt; umount /mnt2 2>/dev/null)
umount /mnt 2>/dev/null
losetup -d $LOOP2

echo ""
echo "--- xz 极限压缩 ---"
ls -lh /media/sf_duck/aitank_new1.img
time xz -T0 -9 /media/sf_duck/aitank_new1.img 2>&1
ls -lh /media/sf_duck/aitank_new1.img.xz
XZ_SIZE=$(stat -c%s /media/sf_duck/aitank_new1.img.xz)
echo "xz 后: $((XZ_SIZE/1024/1024)) MB"

echo ""
echo "========= 全部完成 ========="
ls -lh /media/sf_duck/aitank_new1.img.xz
echo "输出: aitank_new1.img.xz"
