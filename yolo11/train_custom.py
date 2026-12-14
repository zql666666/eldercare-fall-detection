"""
训练脚本：用现成的 yolo11n.pt 在 datasets 的 9 类自定义数据上做迁移学习。
运行(环境装好后)：
    conda activate yolo11
    cd D:/Yolo/yolo11
    python train_custom.py
产出权重： D:/Yolo/yolo11/runs/train/exp/weights/best.pt
"""
from ultralytics import YOLO

# 数据集配置(绝对路径，换电脑不用改)
DATA_YAML = r"D:/Yolo/YOLO学习+部署ALL-IN-ONE/YOLO学习+部署ALL-IN-ONE/ultralytics-main-v26/datasets/data.yaml"
# 你指定的预训练权重(已复制到工作区)
WEIGHTS  = r"D:/Yolo/yolo11/yolo11n.pt"

if __name__ == "__main__":
    # 加载预训练权重(内含网络结构)，站在别人肩膀上继续学你的 9 类
    model = YOLO(WEIGHTS)

    model.train(
        data=DATA_YAML,
        epochs=50,        # 仅 80 张训练图，50 轮足够跑通；想更准可加到 100~300
        imgsz=640,
        batch=16,         # RTX 4060 8G 显存，yolo11n 小模型很轻松；OOM 就降到 8
        name="exp",
        project=r"D:/Yolo/yolo11/runs",
        exist_ok=True,
        workers=4,
        # device=0,       # 默认自动用 GPU；若想强制 CPU 改成 'cpu'
        pretrained=True,
    )
