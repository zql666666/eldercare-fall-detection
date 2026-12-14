# 养老 YOLO 数据集 · 手动下载清单

> 本机环境拉不到公开集（Google Drive / HuggingFace 被墙、GitHub 超时、Kaggle 需 token）。
> 你用**自己浏览器**下载下列数据集，解压到指定目录，剩下的格式转换 + 训练由我全包。
> 下载用的 Kaggle 链接需在**已登录的 Kaggle 账号**下打开（你的浏览器能正常访问）。

---

## ★ 首选（推荐第一个就够跑通）：Simuletic 跌倒/躺卧检测（YOLO-Pose 格式，直接可用）

- **用途**：养老核心场景——**跌倒 / 躺倒检测**（含 17 关键点骨架，最适合 MaixCAM 上做姿态判断）
- **格式**：已经是 **YOLO Pose 格式**（bbox + 17 关键点），无需转换
- **规模**：111 张合成图，2 类：`0 laying(躺/跌倒)` / `1 standing(站/走)`
- **许可**：CC BY-NC-SA 4.0
- **下载**：https://www.kaggle.com/datasets/simuletic/cctv-incident-dataset-fall-and-lying-down-detection
- **落盘方式**：
  1. Kaggle 页面点 **Download**（得到 zip）
  2. 解压，把里面的 `laying_dataset/` 文件夹整体放到：
     `D:/Yolo/datasets/elderly/simuletic/laying_dataset/`
  3. 最终结构应为：
     ```
     D:/Yolo/datasets/elderly/simuletic/laying_dataset/
     ├── images/      (111 张 .jpg/.png)
     ├── labels/      (111 个 .txt，YOLO pose 标注)
     └── dataset.yaml
     ```

---

## 备选 A：WIDER Face（人脸检测，YOLO 格式）

- **用途**：养老「人脸/老人是否在画面」存在检测
- **格式**：已是 YOLO 检测格式（bbox）
- **下载**：https://www.kaggle.com/datasets/ayushranjan01/wider-face-data-yolo-format
- **落盘**：解压后整体放到 `D:/Yolo/datasets/elderly/widerface/`

## 备选 B：Uttej 跌倒三分类（YOLO 检测格式）

- **用途**：跌倒/行走/坐下的三分类检测（不含关键点，比 Pose 轻）
- **格式**：YOLO 检测格式（bbox），3 类：Fall Detected / Walking / Sitting
- **下载**：https://www.kaggle.com/datasets/uttejkumarkandagatla/fall-detection-dataset
- **落盘**：解压后整体放到 `D:/Yolo/datasets/elderly/uttej_fall/`

---

## 标注经验（来自实战博客，避免踩坑）

- **跌倒不是稳定类别，是行为状态**：半蹲/半躺姿态难归类，模型在 0.4 置信度附近会来回跳。
  更稳的做法是**只标一个 `person` 类**，把「是否跌倒」交给后处理（用姿态关键点判断身体是否水平）。
- **跌倒帧的框必须框全身**：人躺平时框要包住头部和最远的脚，不能只框躯干，否则宽高比失真、后续判定全错。
- **视频抽帧**：若日后用自家监控视频，建议 `ffmpeg -i video.mp4 -vf fps=10 frames/%04d.jpg`（10fps 足够覆盖站-失衡-倒地过渡）。

---

## 你下完后告诉我，我来做

1. 把 `laying_dataset` 的 `dataset.yaml` 适配成训练脚本用的 `data.yaml`（路径改绝对路径）
2. 写 `train_elderly.py`：用 `yolo11n-pose.pt`（或 detect 版）在 Simuletic 上微调
   - 注：pose 权重需联网下载（本机曾受限）；若下载失败，改用备选 B 的 detect 模型（只需 yolo11n.pt，已本地有）
3. 跑训练 → 产出 `best.pt` → 用 `test_elderly.py` 出带框/骨架结果图 + mAP
4. 如需上 MaixCAM：导出 ONNX（输入贴合 224×320）→ 走 MaixHub 转换（或 Docker 手动转 Pose）

**最小可行路径**：只下 **Simuletic** 一个，我就能在 MaixCAM 上演示「躺/站」实时检测。
