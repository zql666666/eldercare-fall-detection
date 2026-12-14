"""
train_pose.py —— 用 YOLO11-pose 在 coco8-pose 上训练人物骨架(17 关键点)
前置: yolo11 conda 环境 + GPU 版 torch 已装好
运行:
    conda activate yolo11
    cd D:/Yolo/yolo11/pose_scripts
    python train_pose.py
说明: yolo11n-pose.pt 首次运行会自动下载(约5MB), 之后复用。
"""
from ultralytics import YOLO

# coco8-pose 数据集配置(已写好 kpt_shape: [17,3])
DATA = r"D:/Yolo/datasets/pose/coco8-pose/coco8-pose/data.yaml"

# 预训练姿态权重, 作为迁移学习起点
MODEL = r"yolo11n-pose.pt"

def main():
    model = YOLO(MODEL)
    results = model.train(
        data=DATA,
        epochs=50,          # 迷你样本, 50 轮即可跑通验证流程
        batch=8,            # 仅 4 张训练图, batch 小不影响
        imgsz=640,
        name="coco8_pose_exp",
        exist_ok=True,
        device=0,           # 用 GPU(若有); 无 GPU 自动退 CPU
        plots=True,         # 生成训练曲线图
    )
    print("训练完成. 最佳权重位于:")
    print(r"D:/Yolo/yolo11/pose_scripts\runs\pose\train\coco8_pose_exp\weights\best.pt")

if __name__ == "__main__":
    main()
