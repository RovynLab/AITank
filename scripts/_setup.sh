#!/bin/bash
set +e
echo "=== 1. 强拆旧 loop ==="
for d in /dev/loop14 /dev/loop15 /dev/loop16; do
  losetup $d 2>/dev/null && {
    echo "  拆 $d ..."
    losetup -d $d 2>&1
  }
done
sleep 1

echo "=== 2. 强卸载残留 ==="
for m in /media/sf_duck/src_boot /media/sf_duck/src_root /media/sf_duck/dst_boot /media/sf_duck/dst_root /mnt; do
  umount -l $m 2>/dev/null && echo "  卸载 $m"
done
sleep 1

echo "=== 3. 删旧文件 ==="
rm -f /media/sf_duck/aitank_new.img /media/sf_duck/aitank_new.img.xz /media/sf_duck/aitank.img /media/sf_duck/aitank.shrunk.img /media/sf_duck/aitank.img.xz /media/sf_duck/aitank_new1.img.shrunk /media/sf_duck/aitank_new1.img.xz
echo "done"

echo "=== 4. 确认新镜像 ==="
ls -lh /media/sf_duck/aitank_new1.img*

echo "=== 5. 基本信息 ==="
SIZE=$(stat -c%s /media/sf_duck/aitank_new1.img)
echo "文件大小: $SIZE bytes ($((SIZE/1024/1024)) MB)"

# 查看分区结构
losetup -f --show -P /media/sf_duck/aitank_new1.img 2>/dev/null
LOOP=$(losetup -a | grep aitank_new1 | head -1 | cut -d: -f1)
echo "Loop: $LOOP"
if [ -n "$LOOP" ]; then
  parted -s $LOOP print 2>&1
fi
