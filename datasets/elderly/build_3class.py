# -*- coding: utf-8 -*-
"""
养老跌倒检测 -> 三分类数据集 (fall / lying / normal)
在 Zenodo「Insecure datasets」4 类(fall/helmet/phone/sleep)基础上重映射:

    class 0 = fall    (跌倒/坠地, 报警正类)
    class 1 = lying   (sleep 原类 -> 卧床/休息, 横躺但非跌倒, 不报警)
    class 2 = normal  (helmet + phone 合并 -> 站立/坐/活动 等 upright 状态, 不报警)

设计目的: 把"横躺睡觉"单独分出来, 专门解决养老场景里
          "床上睡觉 vs 地上跌倒" 最容易误报的痛点.
"空房间/无人" 不进 YOLO 类别, 由 main.py 通过"连续 N 帧无任何人框"推导为第 4 种状态.

平衡策略(按图为单位):
    - 保留全部 fall / lying 图
    - normal 图抽稀, 上限 = (fall图数 + lying图数), 避免 normal 压倒安全相关类
输出: D:/Yolo/datasets/elderly/fall_3class/{images,labels}/{train,val} + data.yaml
"""
import os
import random
import shutil
from pathlib import Path

SRC = Path(r"D:/Yolo/datasets/elderly/zenodo_insecure/my_all_data")
DST = Path(r"D:/Yolo/datasets/elderly/fall_3class")

# 原始 4 类 -> 三分类 id: 0=fall 1=lying 2=normal
REMAP = {0: 0, 3: 1, 1: 2, 2: 2}
NAMES = ["fall", "lying", "normal"]
SEED = 42


def remap_lines(text: str):
    out = []
    classes_present = set()
    for ln in text.splitlines():
        ln = ln.strip()
        if not ln:
            continue
        parts = ln.split()
        try:
            cid = int(parts[0])
        except ValueError:
            continue
        new_cid = REMAP.get(cid)
        if new_cid is None:
            continue
        classes_present.add(new_cid)
        out.append(f"{new_cid} " + " ".join(parts[1:]))
    return out, classes_present


def build_split(split: str, cap_normal: bool):
    src_img_dir = SRC / "images" / split
    src_lbl_dir = SRC / "labels" / split
    dst_img_dir = DST / "images" / split
    dst_lbl_dir = DST / "labels" / split
    dst_img_dir.mkdir(parents=True, exist_ok=True)
    dst_lbl_dir.mkdir(parents=True, exist_ok=True)

    if not src_lbl_dir.exists():
        print(f"[跳过] 找不到标签目录: {src_lbl_dir}")
        return 0, 0, 0

    # 按"图"归并: 一张图所有框重映射, 记录该图含哪些类
    fall_pairs, lying_pairs, normal_pairs = [], [], []
    skipped = 0
    for lbl_path in sorted(src_lbl_dir.glob("*.txt")):
        img_path = None
        for ext in (".jpg", ".jpeg", ".png", ".bmp"):
            cand = src_img_dir / (lbl_path.stem + ext)
            if cand.exists():
                img_path = cand
                break
        if img_path is None:
            skipped += 1
            continue
        lines, cls = remap_lines(lbl_path.read_text(encoding="utf-8"))
        if not lines:
            skipped += 1
            continue
        pair = (img_path, "\n".join(lines) + "\n")
        if 0 in cls:
            fall_pairs.append(pair)
        elif 1 in cls:
            lying_pairs.append(pair)
        else:
            normal_pairs.append(pair)

    # 仅 train 抽稀 normal (val 保留全部以保指标稳定)
    if cap_normal and len(normal_pairs) > (len(fall_pairs) + len(lying_pairs)):
        random.seed(SEED)
        normal_pairs = random.sample(normal_pairs, len(fall_pairs) + len(lying_pairs))

    def dump(pairs):
        n = 0
        for img_path, txt in pairs:
            shutil.copy(img_path, dst_img_dir / img_path.name)
            with open(dst_lbl_dir / (img_path.stem + ".txt"), "w", encoding="utf-8") as f:
                f.write(txt)
            n += 1
        return n

    nf, nl, nn = dump(fall_pairs), dump(lying_pairs), dump(normal_pairs)
    print(f"  [{split}] fall {nf} / lying {nl} / normal {nn} / 跳过 {skipped}")
    return nf, nl, nn


def write_yaml():
    yaml_path = DST / "data.yaml"
    content = f"""# 养老跌倒检测三分类数据集 (fall / lying / normal)
# 第 4 种状态"空房间/无人"由推理端(无任何人框)推导, 不在此列.
path: {DST}
train: {DST / 'images' / 'train'}
val: {DST / 'images' / 'val'}

nc: 3
names: {NAMES}
"""
    with open(yaml_path, "w", encoding="utf-8") as f:
        f.write(content)
    print(f"[完成] 写出 data.yaml -> {yaml_path}")


if __name__ == "__main__":
    random.seed(SEED)
    print("=== 开始整理跌倒三分类数据集 ===")
    for sp, cap in (("train", True), ("val", False)):
        build_split(sp, cap)
    write_yaml()
    print("=== 全部完成 ===")
