# -*- coding: utf-8 -*-
"""
导出 COCO 预训练 yolo11n 作为「家具 + 人体」检测器 (双模型方案之 Model 1)
COCO 80 类中我们只需: person(0) / chair(56) / couch(57) / bed(59)
导出后到 MaixHub 转 cvimodel, 在 MaixCAM 上用 nn.YOLO11 加载并过滤这 4 类即可.
"""
from pathlib import Path
from ultralytics import YOLO

BASE = r"D:/Yolo/yolo11/yolo11n.pt"
OUT_DIR = Path(r"D:/Yolo/maixcam_deploy")
IMSZ = (224, 320)
OPSET = 17


def main():
    if not Path(BASE).exists():
        raise SystemExit(f"找不到基座: {BASE}")
    model = YOLO(BASE)
    exported = model.export(format="onnx", imgsz=IMSZ, opset=OPSET,
                            simplify=True, dynamic=False)
    dst = OUT_DIR / "coco_furniture.onnx"
    Path(exported).replace(dst) if not dst.exists() else dst.write_bytes(Path(exported).read_bytes())
    if not dst.exists():
        dst.write_bytes(Path(exported).read_bytes())
    print(f"[export] COCO 家具/人体检测器 -> {dst}")


if __name__ == "__main__":
    main()
