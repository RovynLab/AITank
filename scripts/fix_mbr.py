#!/usr/bin/env python3
# 直接改 MBR disk identifier 字节（偏移 440-443，4字节 little-endian）
# 原 SD 卡 PARTUUID=5e9a2bcc-02 → disk identifier 是 0x5e9a2bcc
import sys

img = "/media/sf_duck/aitank_new1.img"
TARGET = 0x5e9a2bcc  # 原始 disk identifier

with open(img, "r+b") as f:
    data = bytearray(f.read(512))
    # MBR identifier 在偏移 440，4 字节 little-endian
    current = int.from_bytes(data[440:444], "little")
    print(f"当前 disk identifier: 0x{current:08x}")
    data[440:444] = TARGET.to_bytes(4, "little")
    f.seek(0)
    f.write(data)
    print(f"已改为: 0x{TARGET:08x}")
print("OK")
