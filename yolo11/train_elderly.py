# -*- coding: utf-8 -*-
"""
养老跌倒检测: 在官方 yolo11n.pt 上微调二分类数据集 fall_binary (fall vs normal)
Windows 注意: 必须放在 if __name__=="__main__" 内, 且 workers=0 避免多进程崩溃.
"""
from ultralytics import YOLO

WEIGHTS = r"D:/Yolo/yolo11/yolo11n.pt"
DATA_YAML = r"D:/Yolo/datasets/elderly/fall_binary/data.yaml"
PROJECT = r"D:/Yolo/yolo11/runs"
NAME = "elderly_fall"


def main():
    model = YOLO(WEIGHTS)
    model.train(
        data=DATA_YAML,
        epochs=50,
        imgsz=640,
        batch=16,
        workers=0,
        optimizer="auto",
        lr0=0.001,
        name=NAME,
        project=PROJECT,
        exist_ok=True,
        pretrained=True,
        verbose=True,
    )
    # 训练完顺手在 val 上跑一遍指标
    metrics = model.val(data=DATA_YAML, workers=0, project=PROJECT, name=NAME, exist_ok=True)
    print("mAP50:", metrics.box.map50)
    print("mAP50-95:", metrics.box.map)


if __name__ == "__main__":
    main()
