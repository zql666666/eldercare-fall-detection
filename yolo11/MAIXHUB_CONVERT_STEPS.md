# MaixHub 网页转换：yolo11n.onnx → MaixCAM Pro 模型包（你亲自点）

## 前置（已为你备好，直接拿去上传）
- 模型文件：`D:/Yolo/yolo11/yolo11n.onnx`（YOLO11 Detect，输入 224×320，已用 onnx 库验证）
- 校准图压缩包：`D:/Yolo/maixcam_calib/calib_images.zip`（20 张真实场景图，已打包成 ZIP）
- 标签备用：若转换页要求手动填标签，用 `D:/Yolo/yolo11/labels_coco80.txt`（COCO 80 类，顺序与训练一致）

## 点击步骤
1. 打开并登录 MaixHub（你已登录）。
2. 进入 **「工具箱 / Toolbox」→「模型转换 / Model Converter」**。
3. 选参数：
   - 设备 / 板子：**MaixCAM Pro**
   - 模型类型 / 版本：**YOLO11**
   - 任务：**目标检测 (Detect)**
   - 输入尺寸：**320 × 224**（高×宽；你的 ONNX 正是 224×320，正好对应，不要改）
4. 上传文件：
   - 模型文件：选 `yolo11n.onnx`
   - 参考图片：选 `calib_images.zip`（ZIP 内 20 张，≤100MB，只放图、不用标）
5. 标签检查：网页通常自动识别 COCO 80 类；若空白，把 `labels_coco80.txt` 内容**按行**粘贴（顺序务必与训练一致）。
6. 点 **「开始转换 / Convert」**。可能排队，等进度条完成，**不要重复提交**。
7. 显示成功后点 **「下载」**，得到一个压缩包。
8. 解压：MaixCAM / MaixCAM Pro 应含 **`xxx.mud` + `xxx.cvimodel`** 两个文件（缺一不可）。

## 下一步：上板运行（见 MAIXVISION_TRY_NOW.md）
- 打开 MaixVision → 连板 → 右侧「设备文件管理器」进 `/root/models` → 把 `.mud` 和 `.cvimodel` 一起上传
- 新建 `main.py` 粘贴官方 YOLO11 示例（加载你的 `.mud`）→ 运行 → 摄像头实时框出 80 类物体

## 常见问题
- **上传后立即失败**：确认是 `.onnx`、YOLO 版本对、导出时固定尺寸（你的已固定 224×320，符合）。
- **提示图片不足**：ZIP 内实际图片数要 ≥ 你填的数量（我们 20 张，填 20 或留空让其自动识别）。
- **转换成功但没框**：先在电脑测同一个 onnx（yolo11 环境装好后可做）。
- **网页不支持（Pose/Seg/OBB）**：改用 Docker 手动转换（你机器暂无 Docker，需先装）。
