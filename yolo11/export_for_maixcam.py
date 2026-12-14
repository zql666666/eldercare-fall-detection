"""
export_for_maixcam.py —— 把 YOLO 权重导出成 MaixCAM / MaixCAM-Pro 可用的 ONNX

⚠️ 关键参数(来自矽速官方, 不能改):
  imgsz=(224, 320)  -> 注意顺序是 (高, 宽)! 即实际 224x320 (常用 320x224)
  opset=17
  simplify=True
  dynamic=False     -> 固定输入尺寸, 板子 NPU 不支持动态输入
运行(需 torch 已装好):
  conda activate yolo11
  cd D:/Yolo/yolo11
  python export_for_maixcam.py
产物: 模型同目录下的 best.onnx (或直接用官方 yolo11n.onnx)
下一步: 把 .onnx 上传到 MaixHub 网页转换工具 -> 得到 .cvimodel + .mud
"""
from ultralytics import YOLO
import os

# 优先用训练产物 best.pt; 没训练过则退回官方预训练权重做通用检测演示
TRAINED = r"D:/Yolo/yolo11/runs/train/exp/weights/best.pt"
PRETRAINED = r"yolo11n.pt"

def main():
    model_path = TRAINED if os.path.exists(TRAINED) else PRETRAINED
    print(f"[INFO] 导出模型: {model_path}")
    model = YOLO(model_path)
    model.export(
        format="onnx",
        imgsz=(224, 320),   # (height, width)
        opset=17,
        simplify=True,
        dynamic=False,
    )
    print("[DONE] 已生成 .onnx -> 上传 https://maixhub.com 网页转换即可")

if __name__ == "__main__":
    main()
