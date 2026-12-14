# -*- coding: utf-8 -*-
"""
养老跌倒检测(三分类): 在 yolo11n.pt 上微调 fall/lying/normal
数据: D:/Yolo/datasets/elderly/fall_3class
注意 Windows: workers=0; if __name__=="__main__" 内执行.
"""
from ultralytics import YOLO

WEIGHTS = r"D:/Yolo/yolo11/yolo11n.pt"
DATA_YAML = r"D:/Yolo/datasets/elderly/fall_3class/data.yaml"
PROJECT = r"D:/Yolo/yolo11/runs"
NAME = "elderly_fall_3class"


def main():
    model = YOLO(WEIGHTS)
    model.train(
        data=DATA_YAML,
        epochs=50,
        imgsz=640,
        batch=16,
        workers=0,
        optimizer="auto",
        lr0=0.0005,        # 降学习率, 减少灾难性遗忘(COCO 人体先验)
        freeze=10,         # 冻结骨干, 保住基座的"认人"能力 -> 解决人检测偏弱
        close_mosaic=10,   # 末段关 mosaic, 稳定收敛
        name=NAME,
        project=PROJECT,
        exist_ok=True,
        pretrained=True,
        verbose=True,
    )
    metrics = model.val(data=DATA_YAML, workers=0, project=PROJECT, name=NAME, exist_ok=True)
    print("mAP50:", metrics.box.map50)
    print("mAP50-95:", metrics.box.map)


if __name__ == "__main__":
    main()
