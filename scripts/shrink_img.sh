#!/bin/bash
set -e

echo "=== 1. 下载新版 e2fsprogs ==="
cd /home/run/duck
# Debian Bookworm 用 1.47.x 系列
URLS=(
  "https://mirrors.tuna.tsinghua.edu.cn/debian/pool/main/e/e2fsprogs/e2fsprogs_1.47.0-2_amd64.deb"
  "https://mirrors.tuna.tsinghua.edu.cn/debian/pool/main/e/e2fsprogs/e2fsprogs_1.47.1-2_amd64.deb"
  "https://mirrors.tuna.tsinghua.edu.cn/debian/pool/main/e/e2fsprogs/e2fsprogs_1.47.2-1+b1_amd64.deb"
  "https://deb.debian.org/debian/pool/main/e/e2fsprogs/e2fsprogs_1.47.2-1+b1_amd64.deb"
  "https://archive.debian.org/debian/pool/main/e/e2fsprogs/e2fsprogs_1.47.0-2_amd64.deb"
)
DEB=""
for url in "${URLS[@]}"; do
  echo "尝试: $url"
  curl -sL --max-time 20 -o e2fs_new.deb "$url"
  SIZE=$(stat -c%s e2fs_new.deb 2>/dev/null || echo 0)
  if [ "$SIZE" -gt 100000 ]; then
    DEB="$url"
    echo "  下载成功 ($SIZE bytes)"
    break
  fi
done
if [ -z "$DEB" ]; then
  echo "所有镜像都失败了，尝试编译方案..."
  exit 1
fi

echo "=== 2. 解包新版 e2fsprogs ==="
mkdir -p /home/run/duck/e2fs_new
dpkg-deb -x e2fs_new.deb /home/run/duck/e2fs_new
chmod +x /home/run/duck/e2fs_new/usr/sbin/*
NEW_RESIZE=/home/run/duck/e2fs_new/usr/sbin/resize2fs
NEW_E2FSCK=/home/run/duck/e2fs_new/usr/sbin/e2fsck
echo "resize2fs 版本: $($NEW_RESIZE -V 2>&1 | head -1)"
echo "e2fsck 版本: $($NEW_E2FSCK -V 2>&1 | head -1)"

echo "=== 3. 卸载 SD 卡分区 ==="
sudo umount /dev/sdc1 2>/dev/null || true
sudo umount /dev/sdc2 2>/dev/null || true
lsblk /dev/sdc

echo "=== 4. e2fsck 检查 ==="
sudo $NEW_E2FSCK -fy /dev/sdc2 2>&1 | tail -10

echo "=== 5. shrink 文件系统到 10G ==="
sudo $NEW_RESIZE -f /dev/sdc2 10G 2>&1 | tail -10

echo "=== 6. 记录 shrink 后的块数 ==="
BLOCKS=$(sudo tune2fs -l /dev/sdc2 | grep "Block count" | awk '{print $3}')
BLOCK_SIZE=$(sudo tune2fs -l /dev/sdc2 | grep "Block size" | awk '{print $3}')
echo "Block count=$BLOCKS, Block size=$BLOCK_SIZE"
FS_SIZE_SECTORS=$((BLOCKS * BLOCK_SIZE / 512))
echo "文件系统占用扇区数: $FS_SIZE_SECTORS"

echo "=== 7. 重建 sdc2 分区表 ==="
# 原 sdc2 起始扇区是 1064960（512M 之后）
START_SECTOR=1064960
# 新的结束扇区 = 起始 + 文件系统扇区数 + 2048 间隙
END_SECTOR=$((START_SECTOR + FS_SIZE_SECTORS + 2048))
echo "新分区结束扇区: $END_SECTOR"
sudo parted /dev/sdc unit s print
sudo parted /dev/sdc unit s rm 2
sudo parted /dev/sdc unit s mkpart primary $START_SECTOR $END_SECTOR
sudo parted /dev/sdc unit s print

echo "=== 8. resize2fs 到分区边界 ==="
sudo $NEW_RESIZE -f /dev/sdc2 2>&1 | tail -10

echo "=== 9. dd 拷贝做镜像 ==="
# 镜像大小 = 新分区结束扇区 * 512
IMG_SECTORS=$((END_SECTOR + 1))
echo "dd 拷贝 $IMG_SECTORS 个扇区"
sudo dd if=/dev/sdc of=/home/run/duck/aitank.img bs=512 count=$IMG_SECTORS status=progress 2>&1 | tail -5
ls -lh /home/run/duck/aitank.img

echo "=== 10. xz 压缩 ==="
xz -T0 -9 /home/run/duck/aitank.img 2>&1
ls -lh /home/run/duck/aitank.img.xz

echo "=== 完成！==="
