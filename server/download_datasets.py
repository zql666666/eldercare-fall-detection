import os
import urllib.request
import zipfile
from pathlib import Path
from tqdm import tqdm

# ================= 配置区 =================
# 下载目标：优先选择综合性最强的 Zenodo 数据集 (包含 Standing, Sitting, Lying, Falling 等)
DATASETS = [
    {
        "name": "Zenodo_Posture_Fall",
        "url": "https://zenodo.org/record/21360087/files/posture-monitor-and-fall-detection.zip?download=1",
        "extract_to": "raw_data"
    }
]

# 如果 Zenodo 失败，备用方案：UR Fall Detection (部分 RGB 序列)
# 仅下载前 5 个序列作为示例，避免磁盘爆炸
BACKUP_UR_SAMPLES = [
    f"https://fenix.ur.edu.pl/mkepski/ds/uf.html/fall-{i:02d}-cam0-rgb.zip" for i in range(1, 6)
] + [
    f"https://fenix.ur.edu.pl/mkepski/ds/uf.html/adl-{i:02d}-cam0-rgb.zip" for i in range(1, 6)
]

DOWNLOAD_DIR = "downloads"
RAW_DATA_DIR = "raw_data"
# ==========================================

def download_file(url, filename):
    print(f"📡 正在下载: {url} ...")
    try:
        # 伪装浏览器，防止被服务器拦截
        opener = urllib.request.build_opener()
        opener.addheaders = [('User-Agent', 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36')]
        
        with opener.open(url, timeout=30) as response, open(filename, 'wb') as out_file:
            total_size = int(response.getheader('Content-Length', 0))
            with tqdm(total=total_size, unit='iB', unit_scale=True, desc=filename) as pbar:
                while True:
                    chunk = response.read(1024 * 64)
                    if not chunk:
                        break
                    out_file.write(chunk)
                    pbar.update(len(chunk))
        return True
    except Exception as e:
        print(f"❌ 下载失败 {url}: {e}")
        return False

def extract_zip(zip_path, target_dir):
    print(f"📦 正在解压: {zip_path} -> {target_dir}")
    try:
        with zipfile.ZipFile(zip_path, 'r') as zip_ref:
            zip_ref.extractall(target_dir)
        return True
    except Exception as e:
        print(f"❌ 解压失败 {zip_path}: {e}")
        return False

def main():
    # 创建必要目录
    Path(DOWNLOAD_DIR).mkdir(exist_ok=True)
    Path(RAW_DATA_DIR).mkdir(exist_ok=True)

    success_count = 0
    for ds in DATASETS:
        fname = os.path.join(DOWNLOAD_DIR, ds["name"] + ".zip")
        if download_file(ds["url"], fname):
            if extract_zip(fname, ds["extract_to"]):
                success_count += 1

    if success_count == 0:
        print("\\n⚠️ 主要数据集下载失败，尝试备用 UR 样本...")
        for url in BACKUP_UR_SAMPLES:
            fname = os.path.join(DOWNLOAD_DIR, url.split('/')[-1])
            if download_file(url, fname):
                extract_zip(fname, RAW_DATA_DIR)
                success_count += 1

    if success_count > 0:
        print(f"\\n✅ 数据集获取完成！共成功处理 {success_count} 个来源。")
        print(f"📂 原始数据已存放至: {RAW_DATA_DIR}")
        print("💡 现在你可以运行 'python preprocess_fall_data.py' 来进行标准化处理了。")
    else:
        print("\\n❌ 所有下载尝试均失败。请检查网络连接或手动上传数据集到 raw_data 文件夹。")

if __name__ == "__main__":
    main()
