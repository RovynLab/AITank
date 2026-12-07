#!/bin/bash
# 完整方案：dd + qemu-img 紧凑 + xz 压缩
set +e
LOG=/media/sf_duck/ddlog.txt
exec > >(tee -a $LOG) 2>&1
date
echo "======== START ========"

# 1. 清旧进程
echo "--- kill 旧进程 ---"
pkill -9 rsync 2>/dev/null
pkill -9 do_rsync.sh 2>/dev/null
pkill -9 wait_finish.sh 2>/dev/null
sleep 2

# 2. 卸载
echo "--- 卸载 ---"
for m in /media/sf_duck/src_boot /media/sf_duck/src_root /media/sf_duck/dst_boot /media/sf_duck/dst_root; do
  umount $m 2>/dev/null
done
losetup -d /dev/loop14 2>/dev/null
losetup -d /dev/loop15 2>/dev/null
echo "done"

# 3. 确认 SD 卡
echo "--- SD 卡状态 ---"
lsblk /dev/sdc

# 4. dd
echo "--- dd ---"
rm -f /media/sf_duck/aitank.img /media/sf_duck/aitank.shrunk.img
dd if=/dev/sdc of=/media/sf_duck/aitank.img bs=4M 2>&1 | tail -3
ls -lh /media/sf_duck/aitank.img

# 5. qemu-img
echo "--- qemu-img ---"
if ! which qemu-img; then
  apt-get install -y qemu-utils 2>&1 | tail -3
fi
qemu-img convert -O raw /media/sf_duck/aitank.img /media/sf_duck/aitank.shrunk.img
ls -lh /media/sf_duck/aitank.shrunk.img
mv /media/sf_duck/aitank.shrunk.img /media/sf_duck/aitank.img
ls -lh /media/sf_duck/aitank.img

# 6. xz
echo "--- xz ---"
xz -T0 -9 /media/sf_duck/aitank.img 2>&1
ls -lh /media/sf_duck/aitank.img.xz

echo "======== DONE ========"
ls -lh /media/sf_duck/aitank.img.xz
date
