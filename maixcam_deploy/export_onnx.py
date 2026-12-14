# -*- coding: utf-8 -*-
"""
养老跌倒检测模型 -> MaixCAM 部署用 ONNX 导出脚本
依据 Sipeed 官方 wiki (https://wiki.sipeed.com/maixpy/doc/zh/vision/customize_model_yolo.html):
  - YOLO11 检测模型, 固定输入, opset=17, simplify=True, dynamic=False
  - MaixCAM 常用 320x224 (命令里顺序为 高,宽 => imgsz=224,320)
导出后会在 best.pt 同目录生成 best.onnx, 并复制一份到本目录.
"""
from pathlib import Path
from ultralytics import YOLO

# 三分类模型 (fall/lying/normal); 二分类旧权重在 runs/elderly_fall/weights/best.pt
BEST_PT = r"D:/Yolo/yolo11/runs/elderly_fall_3class/weights/best.pt"
OUT_ONNX = "elderly_fall_3class_640.onnx"
OUT_DIR = Path(r"D:/Yolo/maixcam_deploy")

# 高分辨率输入: 640 x 640 (H, W)
# 说明: 原 224x320 会把远处人压成 ~40px, 5米外几乎不可见。
#       提到 640 后整帧不再大幅下采样, 远处小目标识别率即时提升(无需重训即可试)。
#       注意: 真正最优是"用 640 重新训练", 此导出仅放大输入尺寸做快速 A/B。
IMSZ = (640, 640)
OPSET = 17


def main():
    if not Path(BEST_PT).exists():
        raise SystemExit(f"找不到权重: {BEST_PT}")
    model = YOLO(BEST_PT)
    print(f"[export] 输入尺寸 imgsz={IMSZ} (H,W), opset={OPSET}, simplify=True, dynamic=False")
    # 导出的 onnx 会落在 best.pt 同目录 => best.onnx
    exported = model.export(
        format="onnx",
        imgsz=IMSZ,
        opset=OPSET,
        simplify=True,
        dynamic=False,
        half=False,          # MaixCAM 走 int8 量化, 这里保持 fp32 源
        int8=False,
        device="0",
    )
    print(f"[export] 完成: {exported}")
    dst = OUT_DIR / OUT_ONNX
    # 训练结束后重导时需覆盖旧文件（旧版是训练中途权重导出的）
    if Path(exported).resolve() != dst.resolve():
        dst.write_bytes(Path(exported).read_bytes())
    print(f"[export] 已复制到: {dst} ({dst.stat().st_size / 1024 / 1024:.1f} MB)")


if __name__ == "__main__":
    main()
