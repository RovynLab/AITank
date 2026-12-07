#!/bin/bash
# 修分区表 + xz
set +e
echo "==== 修复 + 压缩 ===="

# 1. kill 旧 xz
pkill -9 xz 2>/dev/null
sleep 2

# 2. 清理残留
losetup -d /dev/loop15 2>/dev/null
losetup -d /dev/loop16 2>/dev/null
umount -l /mnt/shrink_root 2>/dev/null
rm -f /media/sf_duck/aitank_new1.img.xz

# 3. 选 loop
LOOP=""
for i in 14 15 16 17 18; do
  if ! losetup /dev/loop$i 2>/dev/null; then
    LOOP=/dev/loop$i; break
  fi
done
echo "loop=$LOOP"
losetup -P $LOOP /media/sf_duck/aitank_new1.img
sleep 1

# 4. 算正确的 p2 end
IMG_SIZE=$(stat -c%s /media/sf_duck/aitank_new1.img)
IMG_SEC=$(( IMG_SIZE / 512 ))
P2_NEW_END=$(( IMG_SEC - 1 ))
P2_START=1064960
P2_SIZE=$(( P2_NEW_END - P2_START + 1 ))
echo "img_size=$IMG_SIZE ($(( IMG_SIZE/1024/1024 )) MB)"
echo "p2_new_end=$P2_NEW_END"
echo "p2_size=$P2_SIZE"

# 5. 重写分区表
echo "-- 原表 --"
parted -s $LOOP print 2>&1
echo "16384,1048576,c,lba" | sfdisk -f $LOOP 2>&1
echo "${P2_START},${P2_SIZE},83" | sfdisk -a $LOOP 2>&1
echo "-- 新表 --"
sfdisk $LOOP 2>&1

# 6. 卸载
losetup -d $LOOP
sleep 1

# 7. 重新 loop + 验证
LOOP2=$(losetup -f --show -P /media/sf_duck/aitank_new1.img)
sleep 1
echo "-- 验证分区 --"
parted -s $LOOP2 print 2>&1
mount -o ro ${LOOP2}p2 /mnt 2>&1 | head -3
df -k /mnt 2>&1 | tail -1
umount /mnt 2>/dev/null
losetup -d $LOOP2

# 8. xz 压缩
echo ""
echo "-- xz 极限压缩 --"
ls -lh /media/sf_duck/aitank_new1.img
time xz -T0 -9 /media/sf_duck/aitank_new1.img 2>&1
ls -lh /media/sf_duck/aitank_new1.img.xz

echo ""
echo "======== 全部完成 ========"
ls -lh /media/sf_duck/aitank_new1.img.xz
echo "输出: aitank_new1.img.xz"
echo "解压后直接用 balenaEtcher 或 Raspberry Pi Imager 烧录"
