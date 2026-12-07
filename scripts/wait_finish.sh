#!/bin/bash
while ps aux | grep -v grep | grep -q "rsync.*src_root.*dst_root"; do
  DST=$(df -h /media/sf_duck/dst_root | tail -1)
  echo "$(date +%H:%M:%S) | $DST"
  sleep 15
done
echo "=== rsync DONE ==="

# 继续后续步骤
echo "=== PARTUUID ==="
NEW_UUID=$(sudo blkid -s PARTUUID -o value /dev/loop14p2)
echo "PARTUUID=$NEW_UUID"

echo "=== 改 cmdline.txt ==="
echo "原 cmdline:"
cat /media/sf_duck/dst_boot/cmdline.txt
sudo sed -i "s/root=PARTUUID=[0-9a-f-]*/root=PARTUUID/${NEW_UUID}/" /media/sf_duck/dst_boot/cmdline.txt
echo "改后 cmdline:"
cat /media/sf_duck/dst_boot/cmdline.txt

echo "=== 卸载 ==="
sudo umount /media/sf_duck/dst_boot
sudo umount /media/sf_duck/dst_root
sudo umount /media/sf_duck/src_boot
sudo umount /media/sf_duck/src_root

echo "=== resize2fs 到边界 ==="
sudo resize2fs /dev/loop14p2 2>&1
sudo e2fsck -fy /dev/loop14p2 2>&1 || true

echo "=== 分离 loop ==="
sudo losetup -d /dev/loop14

echo "=== 镜像大小 ==="
ls -lh /media/sf_duck/aitank_new.img

echo "=== xz 压缩 ==="
xz -T0 -9 /media/sf_duck/aitank_new.img
ls -lh /media/sf_duck/aitank_new.img.xz

echo ""
echo "================================"
echo "  全部完成!"
echo "  镜像: /media/sf_duck/aitank_new.img.xz"
echo "  PARTUUID: $NEW_UUID"
echo "================================"
