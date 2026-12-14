# -*- coding: utf-8 -*-
"""
把 Zenodo「Insecure datasets」(4 类: fall/helmet/phone/sleep) 重映射成
养老跌倒检测用的二分类数据集, 并做类别平衡:

    class 0 = fall    (跌倒/摔倒, 正类)
    class 1 = normal  (sleep + phone + helmet 合并为「非跌倒」负样本)

平衡策略(按"图"为单位):
    - 含 fall 框的图 -> fall 图
    - 其余 -> normal 图
    - normal 图数量封顶为 fall 图数量的 NORMAL_RATIO 倍 (默认 3.0), 随机抽稀,
      避免 normal 绝对压倒 fall 导致模型几乎不报跌倒.

输出结构:
    D:/Yolo/datasets/elderly/fall_binary/
        images/{train,val}/
        labels/{train,val}/
        data.yaml
"""
import os
import random
import shutil
from pathlib import Path

SRC = Path(r"D:/Yolo/datasets/elderly/zenodo_insecure/my_all_data")
DST = Path(r"D:/Yolo/datasets/elderly/fall_binary")

# 原始 4 类 -> 二分类 id
REMAP = {0: 0, 1: 1, 2: 1, 3: 1}
NAMES = ["fall", "normal"]
NORMAL_RATIO = 3.0  # normal 图最多为 fall 图的 3 倍


def remap_lines(text: str):
    out = []
    has_fall = False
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
        if new_cid == 0:
            has_fall = True
        out.append(f"{new_cid} " + " ".join(parts[1:]))
    return out, has_fall


def build_split(split: str):
    src_img_dir = SRC / "images" / split
    src_lbl_dir = SRC / "labels" / split
    dst_img_dir = DST / "images" / split
    dst_lbl_dir = DST / "labels" / split
    dst_img_dir.mkdir(parents=True, exist_ok=True)
    dst_lbl_dir.mkdir(parents=True, exist_ok=True)

    if not src_lbl_dir.exists():
        print(f"[跳过] 找不到标签目录: {src_lbl_dir}")
        return 0, 0

    fall_pairs = []    # (img_path, remapped_text)
    normal_pairs = []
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
        lines, has_fall = remap_lines(lbl_path.read_text(encoding="utf-8"))
        if not lines:
            skipped += 1
            continue
        pair = (img_path, "\n".join(lines) + "\n")
        if has_fall:
            fall_pairs.append(pair)
        else:
            normal_pairs.append(pair)

    # 平衡: 抽稀 normal
    cap = int(len(fall_pairs) * NORMAL_RATIO)
    if len(normal_pairs) > cap:
        random.seed(42)
        normal_pairs = random.sample(normal_pairs, cap)

    def dump(pairs):
        n = 0
        for img_path, txt in pairs:
            shutil.copy(img_path, dst_img_dir / img_path.name)
            with open(dst_lbl_dir / (img_path.stem + ".txt"), "w", encoding="utf-8") as f:
                f.write(txt)
            n += 1
        return n

    nf = dump(fall_pairs)
    nn = dump(normal_pairs)
    print(f"  [{split}] fall 图 {nf}, normal 图 {nn}, 跳过 {skipped}")
    return nf, nn


def write_yaml():
    yaml_path = DST / "data.yaml"
    content = f"""# 养老跌倒检测二分类数据集 (fall vs normal)
path: {DST}
train: {DST / 'images' / 'train'}
val: {DST / 'images' / 'val'}

nc: 2
names: {NAMES}
"""
    with open(yaml_path, "w", encoding="utf-8") as f:
        f.write(content)
    print(f"[完成] 写出 data.yaml -> {yaml_path}")


if __name__ == "__main__":
    random.seed(42)
    print("=== 开始整理跌倒二分类数据集 (含平衡) ===")
    for sp in ("train", "val"):
        build_split(sp)
    write_yaml()
    print("=== 全部完成 ===")
