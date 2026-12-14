# -*- coding: utf-8 -*-
"""
YOLO11 推理示例 (目标检测)
用法:
    1) 激活环境:  conda activate yolo11
    2) 运行:      python predict_demo.py                 # 用网上示例图(bus.jpg)
                  python predict_demo.py 你的图片.jpg     # 用本地图片
结果默认保存到 runs/detect/predict/
"""
from ultralytics import YOLO
import sys

if __name__ == "__main__":
    # 没给参数就用工作区内置的本地示例图 (sample_images/sample.jpg)，完全离线
    # 注意: yolo11n.pt 已复制到本目录，运行时会直接加载本地权重，不联网下载
    src = sys.argv[1] if len(sys.argv) > 1 else "sample_images/sample.jpg"
    print(f"[INFO] 使用输入源: {src}")
    model = YOLO("yolo11n.pt")            # 首次运行会自动下载权重
    results = model.predict(source=src, save=True, show=False, conf=0.25)
    print("[INFO] 推理完成，结果保存在 runs/detect/predict/")
    for r in results:
        # 打印检测到的类别与置信度
        names = r.names
        boxes = r.boxes
        if boxes is not None and len(boxes) > 0:
            for b in boxes:
                cls = int(b.cls[0])
                conf = float(b.conf[0])
                print(f"  检测到: {names[cls]}  置信度: {conf:.2f}")
        else:
            print("  未检测到目标")
