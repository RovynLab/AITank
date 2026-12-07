#!/bin/bash
set -e
D=/media/sf_duck

echo "=== 创建挂载点 ==="
mkdir -p $D/src_boot $D/src_root $D/dst_boot $D/dst_root

echo "=== 挂载 SD 卡 ==="
sudo mount /dev/sdc1 $D/src_boot
sudo mount /dev/sdc2 $D/src_root
df -h $D/src_root

echo "=== 挂载新镜像 loop14 ==="
sudo mount /dev/loop14p1 $D/dst_boot
sudo mount /dev/loop14p2 $D/dst_root
df -h $D/dst_root

echo "=== rsync bootfs ==="
sudo rsync -aAXH --info=progress2 /$D/src_boot/ /$D/dst_boot/ 2>&1 | tail -3

echo "=== rsync rootfs ==="
sudo rsync -aAXH --info=progress2 --numeric-ids --delete \
  --exclude=/proc --exclude=/sys --exclude=/dev --exclude=/run \
  --exclude=/tmp --exclude=/mnt --exclude=/media --exclude=/lost+found \
  $D/src_root/ $D/dst_root/ 2>&1 | tail -10

echo "=== 记录 PARTUUID 并改 cmdline ==="
NEW_UUID=$(sudo blkid -s PARTUUID -o value /dev/loop14p2)
echo "新 PARTUUID: $NEW_UUID"
echo "原 cmdline:"
cat $D/dst_boot/cmdline.txt
sudo sed -i "s/root=PARTUUID=[0-9a-f-]*/root=PARTUUID=${NEW_UUID}/" $D/dst_boot/cmdline.txt
echo "改后 cmdline:"
cat $D/dst_boot/cmdline.txt

echo "=== 卸载 ==="
sudo umount $D/dst_boot
sudo umount $D/dst_root
sudo umount $D/src_boot
sudo umount $D/src_root

echo "=== e2fsck + resize2fs (VM自带版, resize2fs 应该能在线缩 ext4) ==="
# e2fsck 可能报 FEATURE_C12 错但我们只是 resize2fs 到边界，先试试
sudo resize2fs /dev/loop14p2 2>&1 || true
sudo e2fsck -fy /dev/loop14p2 2>&1 || true

echo "=== 分离 loop ==="
sudo losetup -d /dev/loop14

echo "=== 镜像大小 ==="
ls -lh $D/aitank_new.img

echo "=== xz 压缩 ==="
xz -T0 -9 $D/aitank_new.img 2>&1
ls -lh $D/aitank_new.img.xz

echo "=== 完成！==="
echo "PARTUUID=$NEW_UUID"
