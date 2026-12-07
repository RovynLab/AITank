#!/bin/bash
set +e
echo "==== 修复分区表 + xz ===="

# 1. 清理
pkill -9 xz 2>/dev/null
for i in 14 15 16 17 18; do losetup -d /dev/loop$i 2>/dev/null; done
sleep 1
rm -f /media/sf_duck/aitank_new1.img.xz
umount -l /mnt 2>/dev/null
echo done cleanup

# 2. loop 挂
LOOP=""
for i in 14 15 16 17 18; do
  if ! losetup /dev/loop$i 2>/dev/null; then
    LOOP=/dev/loop$i; break
  fi
done
echo "loop=$LOOP"
losetup -P $LOOP /media/sf_duck/aitank_new1.img
sleep 1

# 3. 算新 p2 大小
IMG_SIZE=$(stat -c%s /media/sf_duck/aitank_new1.img)
IMG_SEC=$(( IMG_SIZE / 512 ))
P2_START=1064960
P2_SIZE=$(( IMG_SEC - P2_START ))
echo "img=$IMG_SIZE ($((IMG_SIZE/1024/1024))MB) sectors=$IMG_SEC"
echo "p2 start=$P2_START size=$P2_SIZE"

# 4. 用 sfdisk 重建分区表（一次性，两行）
echo -e "16384,1048576,c,lba\n${P2_START},${P2_SIZE},83" | sfdisk $LOOP 2>&1
echo "--- sfdisk 后 ---"
sfdisk $LOOP 2>&1

# 5. 卸载
losetup -d $LOOP
sleep 1

# 6. 重新挂 + 验证
LOOP2=$(losetup -f --show -P /media/sf_duck/aitank_new1.img)
sleep 1
echo "--- 验证 ---"
parted -s $LOOP2 unit s print 2>&1
# mount 读 ext4 检查
mount -o ro ${LOOP2}p2 /mnt 2>&1
df -h /mnt 2>&1 | tail -1
ls /mnt/bin 2>&1 | head -3
umount /mnt 2>/dev/null
losetup -d $LOOP2

# 7. xz
echo ""
echo "--- xz 极限压缩 ---"
ls -lh /media/sf_duck/aitank_new1.img
time xz -T0 -9 /media/sf_duck/aitank_new1.img 2>&1
ls -lh /media/sf_duck/aitank_new1.img.xz
XZ_SIZE=$(stat -c%s /media/sf_duck/aitank_new1.img.xz)
echo "xz 后: $((XZ_SIZE/1024/1024)) MB"

echo ""
echo "======== 全部完成 ========"
ls -lh /media/sf_duck/aitank_new1.img.xz
