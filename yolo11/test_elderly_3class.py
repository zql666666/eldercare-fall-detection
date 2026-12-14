# -*- coding: utf-8 -*-
"""
养老跌倒检测 (3分类): 测试 / 推理脚本
- 在 val 上算 mAP (per-class)
- 抽若干 val 图片做带框推理, 结果存到 runs/elderly_fall_3class/predict/
- 优先挑含 fall (class 0) 的图做可视化演示
"""
from pathlib import Path
from ultralytics import YOLO

PROJECT = r"D:/Yolo/yolo11/runs"
NAME = "elderly_fall_3class"
BEST = Path(PROJECT) / NAME / "weights" / "best.pt"
DATA_YAML = r"D:/Yolo/datasets/elderly/fall_3class/data.yaml"
OUT = Path(PROJECT) / NAME / "predict"


def main():
    if not BEST.exists():
        raise SystemExit(f"找不到训练权重: {BEST}\n请先运行 train_elderly_3class.py")
    model = YOLO(str(BEST))

    # 1) val 指标
    metrics = model.val(data=DATA_YAML, workers=0, project=PROJECT, name=NAME, exist_ok=True)
    print("\n=== 3分类验证指标 ===")
    print("mAP50   :", round(metrics.box.map50, 4))
    print("mAP50-95:", round(metrics.box.map, 4))
    names = model.names
    if hasattr(metrics.box, "maps") and metrics.box.maps is not None:
        for i, m in enumerate(metrics.box.maps):
            print(f"  class {i} {names.get(i, i):8s} mAP50: {round(float(m), 4)}")

    # 2) 推理: 优先挑含 fall(0) 标签的 val 图做演示
    lbl_dir = Path(r"D:/Yolo/datasets/elderly/fall_3class/labels/val")
    img_dir = Path(r"D:/Yolo/datasets/elderly/fall_3class/images/val")
    fall_imgs, other_imgs = [], []
    for lp in sorted(lbl_dir.glob("*.txt")):
        # 3-class 中 fall 通常是 index 0
        has_fall = any(ln.strip().startswith("0 ") for ln in lp.read_text().splitlines() if ln.strip())
        ip = img_dir / (lp.stem + ".jpg")
        if ip.exists():
            (fall_imgs if has_fall else other_imgs).append(str(ip))
    # 取 12 张 fall 图 + 6 张其他图
    demo = (fall_imgs[:12] + other_imgs[:6])
    if not demo:
        demo = [str(p) for p in sorted(img_dir.glob("*.jpg"))[:18]]

    OUT.mkdir(parents=True, exist_ok=True)
    results = model.predict(
        source=demo,
        workers=0,
        save=True,
        project=str(PROJECT),
        name=NAME,
        exist_ok=True,
        conf=0.25,
    )
    print(f"\n=== 推理完成, 结果图存于: {OUT} ===")
    print(f"演示图: {len(demo)} 张 (fall 图 {len(fall_imgs[:12])}, 其他图 {len(other_imgs[:6])})")


if __name__ == "__main__":
    main()
