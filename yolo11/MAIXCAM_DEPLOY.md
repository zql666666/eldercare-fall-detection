# 把 YOLO 移植到 MaixCAM-Pro（矽速官方流程整理）

> 适用：你手上的 YOLO11（检测 / 以及你准备的 coco8-pose 姿态）。MaixCAM 与 MaixCAM-Pro 共用同一套 `.cvimodel` + `.mud` 流程；MaixCAM2 是另一套（Pulsar2），本文不适用。

## 核心认知
板子（cv181x NPU）**不能直接跑 `.pt` 或普通 `.onnx`**，必须转成它专属的：
- **`.cvimodel`**：真正的模型权重（INT8/BF16）
- **`.mud`**：模型描述文件（ini 文本，写清类型 / 输入尺寸 / 归一化 / 类别名）

`.mud` 和 `.cvimodel` 放同一目录即可。

## 整体流程（4 步）
```
① 本机训练/准备模型  ──► ② 导出 ONNX  ──► ③ ONNX→cvimodel(+mud)  ──► ④ 板子 MaixPy 加载推理
   (ultralytics)        (export)      (MaixHub 网页 / 手动Docker)      (nn.YOLO)
```

---

## ① 训练（你已有）
- 交通 9 类：`D:/Yolo/yolo11/train_custom.py` → 产出 `runs/train/exp/weights/best.pt`
- 人物姿态：用 `D:/Yolo/yolo11/pose_scripts/train_pose.py`（coco8-pose，练手用）
> 若只想先用现成权重演示，可跳过训练，直接用教程里的 `yolo11n.pt` / `yolo11n.onnx`。

## ② 导出 ONNX（关键参数，勿改）
```bash
conda activate yolo11
cd D:/Yolo/yolo11
python export_for_maixcam.py
# 或命令行:
# yolo export model=best.pt format=onnx imgsz=224,320 opset=17 simplify=True dynamic=False
```
**易错点**：`imgsz=224,320` 顺序是 **高,宽**（即 224×320）；`dynamic=False`、`opset=17`、`simplify=True` 三件套必须保留。
> 注：矽速网页转换文档建议用 `ultralytics==8.4.104` 导出；你本机是 8.3.x，导出的 ONNX 通常也能用。若 MaixHub 报错，可让网页转换器直接吃 `.pt`（它服务端会导出），或单独建个 8.4.104 的 venv。

## ③ 转换（推荐：网页，零安装）
1. 打开 https://maixhub.com （Maix Converter Platform / 模型转换）
2. 上传 `best.onnx`，同时准备 **20~100 张真实场景图**打包成 `.zip` 当校准集（INT8 量化用，越接近实拍越好）
3. 选择：目标设备 = **MaixCAM Pro**，模型类型 = YOLO11，任务 = 检测(Detect)，输入分辨率 = 320×224
4. 一键生成并下载 `.cvimodel` + `.mud`
> ⚠️ 网页转换器**只支持 YOLO26/11/8/5u 的检测(Detect)**。你的 coco8-pose 是**姿态(Pose)**，网页不支持，必须走下面的「手动转换」。

### 手动转换（Pose / Seg / OBB / 自定义时必走，需 Docker）
```bash
# 1) 拉转换镜像(算能 tpu-mlir)
docker pull sophgo/tpuc_dev:latest
# 2) 裁剪 ONNX 输出节点(YOLO11 检测用这两个; Pose 节点更多, 用 Netron 看)
pip install onnx onnxsim
python -c "import onnx,sys; onnx.utils.extract_model(sys.argv[1],'export.onnx',['images'],['/model.23/dfl/conv/Conv_output_0','/model.23/Sigmoid_output_0'])" model.onnx
# 3) 进容器转 cvimodel
docker run --privileged --rm -it -v "$PWD":/workspace -w /workspace sophgo/tpuc_dev:latest
model_transform.py --model_name yolo11n --model_def ./export.onnx \
  --input_shapes [[1,3,224,320]] --mean "0,0,0" --scale "0.00392156862745098,0.00392156862745098,0.00392156862745098" \
  --keep_aspect_ratio --pixel_format rgb --channel_format nchw \
  --output_names "/model.23/dfl/conv/Conv_output_0,/model.23/Sigmoid_output_0" \
  --test_input ./test.jpg --mlir yolo11n.mlir
run_calibration.py yolo11n.mlir --dataset ./images --input_num 50 -o yolo11n_cali_table
model_deploy.py --mlir yolo11n.mlir --quantize INT8 --quant_input \
  --calibration_table yolo11n_cali_table --processor cv181x --test_input yolo11n_in_f32.npz \
  --tolerance 0.99,0.99 --model yolo11n_int8.cvimodel
```
Pose 模型节点：`/model.23/dfl/conv/Conv_output_0` + Sigmoid 分支 + 关键点分支，需用 Netron 确认具体名。

## ④ 板子运行（MaixPy 示例）
把 `.cvimodel` 和 `.mud` 放板子同目录（如 `/root/models/`），再跑：
```python
from maix import nn, camera, display, image
det = nn.YOLO11("/root/models/yolov11.mud")   # 检测用 nn.YOLO11 / 通用 nn.YOLO
cam, disp = camera.Camera(), display.Display()
while True:
    img = cam.read()
    for obj in det.detect(img, conf=0.5):
        img.draw_rect(obj.x, obj.y, obj.w, obj.h, image.COLOR_RED)
        img.draw_string(obj.x, obj.y, det.labels[obj.class_id])
    disp.show(img)
```

## 你这份环境的落地建议
| 你想做的 | 走哪条 | 备注 |
|---------|-------|------|
| 交通 9 类上板 | ①train → ②export → ③网页转换(YOLO11 Detect) → ④ | 最顺 |
| 人物姿态上板 | ①pose训练 → ②export → ③**手动Docker**(Pose网页不支持) → ④ | 需 Docker |
| 先用现成权重试 | 直接用 `yolo11n.onnx` → ③网页 → ④ | 跳过训练 |

## 官方文档
- 训练+导出：https://wiki.sipeed.com/maixpy/doc/zh/vision/customize_model_yolo.html
- 网页转换：https://wiki.sipeed.com/maixpy/doc/zh/ai_model_converter/online_converter.html
- 手动转换：https://wiki.sipeed.com/maixpy/doc/zh/ai_model_converter/maixcam.html
