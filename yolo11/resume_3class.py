# -*- coding: utf-8 -*-
"""
续训脚本：从 epoch 30 的 last.pt 继续跑完剩余 20 轮。

用官方 resume 机制（读取 checkpoint 里的 train_args，接续 epoch 计数），
好处是保持 optimizer 状态和 lr 调度连续，不破坏已收敛的权重。

注意：上一轮 results.csv 因两次训练并发写入出现重复 epoch 行，
resume 后 CSV 会继续追加，曲线图会有点跳（不影响权重质量）。
"""
from ultralytics import YOLO

LAST_PT = r"D:/Yolo/yolo11/runs/elderly_fall_3class/weights/last.pt"


def main():
    model = YOLO(LAST_PT)
    model.train(resume=True)


if __name__ == "__main__":
    main()
