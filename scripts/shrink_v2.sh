#!/bin/bash
set -e

echo "=== 方案B: rsync 到新镜像（无需新版 e2fsprogs）==="
cd /home/run/duck

echo "=== 1. 卸载 SD 卡 ==="
sudo umount /dev/sdc1 2>/dev/null || true
sudo umount /dev/sdc2 2>/dev/null || true
lsblk /dev/sdc

echo "=== 2. 在 duck 创建 12G 新镜像 ==="
rm -f aitank_new.img
dd if=/dev/zero of=aitank_new.img bs=1M count=12288 status=progress 2>&1 | tail -3
ls -lh aitank_new.img

echo "=== 3. losetup 挂成 loop 设备 ==="
LOOPDEV=$(sudo losetup -f --show aitank_new.img)
echo "Loop 设备: $LOOPDEV"

echo "=== 4. 分区（对齐到 1MB，boot 512M，rootfs 剩余）==="
sudo parted -s $LOOPDEV mklabel msdos
sudo parted -s $LOOPDEV mkpart primary fat32 1MiB 513MiB
sudo parted -s $LOOPDEV set 1 lba on
sudo parted -s $LOOPDEV mkpart primary ext4 513MiB 100%
sudo parted -s $LOOPDEV print
sudo partprobe $LOOPDEV

LOOPBOOT="${LOOPDEV}p1"
LOOPROOT="${LOOPDEV}p2"
echo "boot: $LOOPBOOT"
echo "root: $LOOPROOT"

echo "=== 5. 格式化 ==="
sudo mkfs.vfat -F 32 -n bootfs $LOOPBOOT 2>&1
sudo mkfs.ext4 -F -L rootfs $LOOPROOT 2>&1 | tail -5

echo "=== 6. 挂载 SD 卡原分区 ==="
mkdir -p /tmp/src_boot /tmp/src_root
sudo mount /dev/sdc1 /tmp/src_boot
sudo mount /dev/sdc2 /tmp/src_root
echo "原 rootfs 大小:"
df -h /tmp/src_root

echo "=== 7. 挂载新镜像分区 ==="
mkdir -p /tmp/dst_boot /tmp/dst_root
sudo mount $LOOPBOOT /tmp/dst_boot
sudo mount $LOOPROOT /tmp/dst_root

echo "=== 8. rsync bootfs ==="
sudo rsync -aAXHv --info=progress2 /tmp/src_boot/ /tmp/dst_boot/ 2>&1 | tail -5

echo "=== 9. rsync rootfs ==="
sudo rsync -aAXHv --info=progress2 --numeric-ids \
  --exclude=/proc --exclude=/sys --exclude=/dev --exclude=/run \
  --exclude=/tmp --exclude=/mnt --exclude=/media \
  --exclude=/lost+found \
  /tmp/src_root/ /tmp/dst_root/ 2>&1 | tail -10

echo "=== 10. 记录新分区 PARTUUID ==="
NEW_PARTUUID=$(sudo blkid -s PARTUUID -o value $LOOPROOT)
echo "新 PARTUUID: $NEW_PARTUUID"

echo "=== 11. 修改 cmdline.txt 指向新 PARTUUID ==="
sudo sed -i "s/root=PARTUUID=[0-9a-f-]*/root=PARTUUID=${NEW_PARTUUID}/" /tmp/dst_boot/cmdline.txt
echo "修改后 cmdline.txt:"
cat /tmp/dst_boot/cmdline.txt

echo "=== 12. 生成新的 PARTUUID (修改 loop 分区表) ==="
# 让新镜像的 PARTUUID 跟原 SD 卡一样（方便直接替换）
# 但我们已经用新 PARTUUID 改了 cmdline，所以其实没问题
# 让 rootfs 先 fsck
sudo umount /tmp/dst_root
sudo umount /tmp/dst_boot
sudo e2fsck -fy $LOOPROOT 2>&1 || true
sudo resize2fs $LOOPROOT 2>&1 || true

echo "=== 13. 卸载原 SD 卡 ==="
sudo umount /tmp/src_boot || true
sudo umount /tmp/src_root || true

echo "=== 14. 分离 loop 设备 ==="
sudo losetup -d $LOOPDEV

echo "=== 15. 压缩镜像 ==="
ls -lh aitank_new.img
xz -T0 -9 aitank_new.img 2>&1
ls -lh aitank_new.img.xz

echo ""
echo "==========================="
echo "  完成！"
echo "  镜像: /home/run/duck/aitank_new.img"
echo "  压缩: /home/run/duck/aitank_new.img.xz"
echo "  NEW_PARTUUID: $NEW_PARTUUID"
echo "==========================="
