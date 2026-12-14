import os
import cv2
import numpy as np
import random
import shutil
from pathlib import Path
from tqdm import tqdm

# ================= 配置区 =================
# 输入文件夹：结构应为 raw_data/fall, raw_data/lying, raw_data/normal
INPUT_DIR = "raw_data" 
# 输出文件夹：处理后的标准数据集
OUTPUT_DIR = "processed_dataset"
# 目标尺寸 (分类模型通用)
IMG_SIZE = (224, 224)
# 训练/验证集比例
TRAIN_RATIO = 0.8
# 增强开关
DO_AUGMENT = True
# ==========================================

def letterbox_resize(img, target_size):
    """
    等比例缩放并填充黑边，防止图片变形
    """
    h, w = img.shape[:2]
    tw, th = target_size
    scale = min(tw/w, th/h)
    nw, nh = int(w * scale), int(h * scale)
    
    # 缩放
    img_resized = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_AREA)
    
    # 创建黑底画布
    canvas = np.zeros((th, tw, 3), dtype=np.uint8)
    # 居中贴图
    dx, dy = (tw - nw) // 2, (th - nh) // 2
    canvas[dy:dy+nh, dx:dx+nw] = img_resized
    return canvas

def augment_image(img):
    """
    针对跌倒场景的简单增强：水平翻转 + 随机亮度
    """
    # 1. 水平翻转 (跌倒方向是对称的)
    if random.random() > 0.5:
        img = cv2.flip(img, 1)
    
    # 2. 随机亮度调节 (模拟光照变化)
    brightness = random.uniform(0.8, 1.2)
    img = cv2.convertScaleAbs(img, alpha=brightness, beta=0)
    
    return img

def process_dataset():
    input_path = Path(INPUT_DIR)
    output_path = Path(OUTPUT_DIR)
    
    if not input_path.exists():
        print(f"❌ 找不到输入文件夹 {INPUT_DIR}, 请先创建并放入类文件夹(fall/lying/normal)")
        return

    # 获取所有类别文件夹
    categories = [d.name for d in input_path.iterdir() if d.is_dir()]
    print(f"📂 发现类别: {categories}")

    for cat in categories:
        cat_dir = input_path / cat
        images = list(cat_dir.glob("*.jpg")) + list(cat_dir.glob("*.png")) + list(cat_dir.glob("*.jpeg"))
        
        if not images:
            print(f"⚠️ 类别 {cat} 为空, 跳过")
            continue
            
        random.shuffle(images)
        split_idx = int(len(images) * TRAIN_RATIO)
        train_imgs = images[:split_idx]
        val_imgs = images[split_idx:]
        
        print(f"📦 处理类别 {cat}: 训练 {len(train_imgs)} 张, 验证 {len(val_imgs)} 张")
        
        for phase, img_list in [("train", train_imgs), ("val", val_imgs)]:
            save_dir = output_path / phase / cat
            save_dir.mkdir(parents=True, exist_ok=True)
            
            for i, img_p in enumerate(tqdm(img_list, desc=f"{cat}-{phase}")):
                try:
                    img = cv2.imread(str(img_p))
                    if img is None: continue
                    
                    # 1. 标准化尺寸
                    img_std = letterbox_resize(img, IMG_SIZE)
                    
                    # 2. 保存原图(处理后)
                    cv2.imwrite(str(save_dir / f"{img_p.stem}_orig.jpg"), img_std)
                    
                    # 3. 执行增强 (仅限训练集)
                    if phase == "train" and DO_AUGMENT:
                        img_aug = augment_image(img_std)
                        cv2.imwrite(str(save_dir / f"{img_p.stem}_aug.jpg"), img_aug)
                        
                except Exception as e:
                    print(f"❌ 处理 {img_p.name} 失败: {e}")

    print(f"\\n✅ 所有数据处理完成！结果保存在: {OUTPUT_DIR}")
    print("接下来可以使用该目录直接进行分类模型训练。")

if __name__ == \"__main__\":
    process_dataset()
