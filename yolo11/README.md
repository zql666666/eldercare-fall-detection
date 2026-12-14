# YOLO11 工作区 (D:/Yolo/yolo11)

本目录用于跑 YOLO11（Ultralytics）的目标检测 / 训练。
环境由 `D:/Yolo/setup_yolo_env.sh` 一键创建，名为 `yolo11`，安装在 `D:\Miniconda\envs\yolo11`。

## 一、激活环境（每次新开终端都要先执行）
```bat
conda activate yolo11
```

## 二、跑一次推理验证（自动下载 yolo11n.pt 权重）
```bat
cd D:/Yolo/yolo11
python predict_demo.py
```
或用本地图片：
```bat
python predict_demo.py 你的图片.jpg
```
结果保存在 `runs/detect/predict/`。

## 三、命令行方式（教程里常用）
```bat
yolo predict model=yolo11n.pt source='bus.jpg'
```

## 四、训练（用自己的数据集时）
```bat
yolo detect train data=your_data.yaml model=yolo11n.pt epochs=100 imgsz=640
```

## 五、环境自查
```bat
conda activate yolo11
python -c "import torch, ultralytics; print(torch.__version__, torch.cuda.is_available(), ultralytics.__version__)"
```
预期输出类似：`2.5.1+cu121 True 8.x.x`（GPU 可用为 True 即显卡已接管）。

## 六、镜像源说明（为什么快）
| 用途 | 镜像 |
|------|------|
| conda 环境 | 清华 https://mirrors.tuna.tsinghua.edu.cn/anaconda |
| pip / ultralytics | 清华 https://pypi.tuna.tsinghua.edu.cn/simple |
| GPU 版 PyTorch | 阿里云 https://mirrors.aliyun.com/pytorch-wheels/cu121 |

## 七、重装/回滚
```bat
conda env remove -n yolo11      # 装崩了就删掉重来
bash D:/Yolo/setup_yolo_env.sh  # 重新执行安装脚本
```
