"""
测试脚本：用训练好的 best.pt 对 datasets 做推理 + 验证(mAP/precision/recall)。
运行(训练完成后)：
    conda activate yolo11
    cd D:/Yolo/yolo11
    python test_custom.py
带框结果图： D:/Yolo/yolo11/runs/detect/predict/
"""
import os
from ultralytics import YOLO

ROOT = r"D:/Yolo/YOLO学习+部署ALL-IN-ONE/YOLO学习+部署ALL-IN-ONE/ultralytics-main-v26"
DATA_YAML = os.path.join(ROOT, "datasets", "data.yaml")
BEST      = r"D:/Yolo/yolo11/runs/exp/weights/best.pt"
PRETRAIN  = r"D:/Yolo/yolo11/yolo11n.pt"   # 没训练过时退而求其次做冒烟测试

# 优先用训练好的权重；没有就退回预训练权重
if os.path.exists(BEST):
    weights = BEST
    print(f"[INFO] 使用训练好的权重: {weights}")
else:
    weights = PRETRAIN
    print(f"[WARN] 未找到 {BEST}，改用预训练 yolo11n.pt 做冒烟测试。")
    print("       预训练权重是 COCO 80 类，标签与你 datasets 的 9 类对不上，")
    print("       只能看框、不能看正确类别名。请先跑 python train_custom.py。")

if __name__ == "__main__":
    model = YOLO(weights)

    # 1) 在验证集上评估(给出 mAP / precision / recall)
    metrics = model.val(data=DATA_YAML, workers=0)  # Windows 下关多进程 worker 防崩溃
    print("验证指标:", metrics)

# 2) 对测试集图片推理并保存带框结果
    model.predict(
        source=os.path.join(ROOT, "datasets", "images", "test"),
        save=True,
        conf=0.25,
        project=r"D:/Yolo/yolo11/runs",
        name="predict",
        exist_ok=True,
        workers=0,  # Windows 下关多进程 worker 防崩溃
    )
print("推理完成，带框结果在: D:/Yolo/yolo11/runs/detect/predict/")
