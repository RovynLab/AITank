#!/bin/bash
echo 1 | sudo -S bash << 'SCRIPT'
for i in 14 15 16 17 18; do losetup -d /dev/loop$i 2>/dev/null; done
sleep 1
ls -lh /media/sf_duck/aitank_new1.img
IMG_SIZE=$(stat -c%s /media/sf_duck/aitank_new1.img)
echo "size=$IMG_SIZE ($(( IMG_SIZE/1024/1024 )) MB)"
LOOP=$(losetup -f --show -P /media/sf_duck/aitank_new1.img)
sleep 1
echo "--- sfdisk ---"
sfdisk $LOOP 2>&1
echo "--- blkid ---"
blkid $LOOP ${LOOP}p1 ${LOOP}p2 2>&1
echo "--- parted ---"
parted -s $LOOP unit s print 2>&1
losetup -d $LOOP
SCRIPT
