"""
test_pose.py —— 用训练好的 best.pt 测试人物姿态(骨架关键点)
运行:
    conda activate yolo11
    cd D:/Yolo/yolo11/pose_scripts
    python test_pose.py
逻辑:
    1) 若已训练, 用 best.pt 在验证集上算 mAP(含关键点 OKS 指标)
    2) 对测试图推理, 画出 17 关键点骨架, 结果存 runs/pose/predict/
    3) 未训练时自动退回用 yolo11n-pose.pt 冒烟测试(仅看骨架, 不评估指标)
"""
import os
from ultralytics import YOLO

DATA = r"D:/Yolo/datasets/pose/coco8-pose/coco8-pose/data.yaml"
BEST = r"D:/Yolo/yolo11/pose_scripts/runs/pose/train/coco8_pose_exp/weights/best.pt"
PRETRAINED = r"yolo11n-pose.pt"

def main():
    # 优先训练产物, 否则用预训练权重冒烟
    if os.path.exists(BEST):
        model_path = BEST
        print(f"[INFO] 使用训练权重: {model_path}")
    else:
        model_path = PRETRAINED
        print(f"[WARN] 未找到训练权重, 退回预训练 {PRETRAINED} 做冒烟测试")

    model = YOLO(model_path)

    # 1) 验证集评估(仅训练权重有效)
    if model_path == BEST:
        metrics = model.val(data=DATA)
        print("=== 验证指标 ===")
        print(f"  mAP50-95 (box): {metrics.box.map}")
        print(f"  mAP50   (box): {metrics.box.map50}")
        print(f"  mAP50-95 (pose/OKS): {metrics.pose.map}")
        print(f"  mAP50   (pose/OKS): {metrics.pose.map50}")

    # 2) 对训练图推理, 画骨架关键点
    results = model.predict(
        source=os.path.join(os.path.dirname(DATA), "images", "train"),
        save=True,
        conf=0.25,
        name="coco8_pose_demo",
    )
    print("推理完成, 带骨架关键点的结果图存于:")
    print(r"D:/Yolo/yolo11/pose_scripts\runs\pose\predict\coco8_pose_demo")

if __name__ == "__main__":
    main()
