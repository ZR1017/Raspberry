#!/usr/bin/env python3
from picamera2 import Picamera2, Preview
from libcamera import Transform
import time

def main():
    picam2 = Picamera2()
    # 预览配置：低分辨率预览，拉满帧率更丝滑
    preview_cfg = picam2.create_preview_configuration(
        main={"size": (1280, 720)},  # 预览分辨率；你也可以用 (640,480)
        transform=Transform(vflip=False, hflip=False)
    )
    picam2.configure(preview_cfg)
    picam2.start_preview(Preview.QTGL)  # 无桌面可改 Preview.DRM
    picam2.start()
    print("预览中…按 Enter 拍一张、再按 Enter 退出")
    input()
    # 拍一张全分辨率的（切到拍照配置再拍）
    full_cfg = picam2.create_still_configuration(main={"size": picam2.camera_properties.get("PixelArraySize")})
    picam2.configure(full_cfg)
    picam2.start()
    time.sleep(0.2)  # 给 AE/AWB 一点时间
    out = "capture_full.jpg"
    picam2.capture_file(out)
    print("已保存：", out)
    input()
    picam2.stop_preview()
    picam2.stop()

if __name__ == "__main__":
    main()
