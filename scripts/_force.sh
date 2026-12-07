#!/bin/bash
echo 1 | sudo -S bash -c "
echo === kill 残留进程 ===
pkill -9 rsync 2>/dev/null
pkill -9 wait_finish 2>/dev/null  
sleep 2

echo === 强拆 loop14 ===
losetup -d /dev/loop14 2>&1
sleep 1
losetup -a | grep aitank
echo 拆完

echo === 强卸载 ===
umount -l /media/sf_duck/dst_boot 2>/dev/null
umount -l /media/sf_duck/dst_root 2>/dev/null
umount -l /media/sf_duck/src_boot 2>/dev/null
umount -l /media/sf_duck/src_root 2>/dev/null
echo 卸载完

echo === 删旧文件 ===
rm -f /media/sf_duck/aitank_new.img /media/sf_duck/aitank_new.img.xz
ls -lh /media/sf_duck/aitank_new1.img
echo done
"
