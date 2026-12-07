import cv2
import sys

print(f"OpenCV version: {cv2.__version__}")

# 尝试多个设备索引
for idx in [0, 1]:
    print(f"\n尝试 /dev/video{idx} ...")
    cap = cv2.VideoCapture(idx, cv2.CAP_V4L2)
    if cap.isOpened():
        w = cap.get(cv2.CAP_PROP_FRAME_WIDTH)
        h = cap.get(cv2.CAP_PROP_FRAME_HEIGHT)
        fmt = cap.get(cv2.CAP_PROP_FORMAT)
        print(f"  打开成功! 分辨率={w}x{h}, 格式={fmt}")
        ret, frame = cap.read()
        if ret and frame is not None:
            print(f"  读取帧成功! shape={frame.shape}")
            out = f"/tmp/csi_shot_v{idx}.jpg"
            cv2.imwrite(out, frame)
            print(f"  已保存: {out}")
        else:
            print(f"  读取帧失败 ret={ret}, frame={'None' if frame is None else 'ok'}")
        cap.release()
    else:
        print(f"  打开失败")

print("\n完成")
