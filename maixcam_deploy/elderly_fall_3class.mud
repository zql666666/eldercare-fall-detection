; ============================================================================
; 养老跌倒检测 三分类模型描述文件 (MUD - Model Universal Description)
; 说明: 通常由 MaixHub 网页转换自动生成, 这里给出标准模板供核对/手动修正.
;       交给 MaixCAM 时, 本文件需与同名 .cvimodel 放在同一目录:
;         /root/models/elderly_fall_3class.mud
;         /root/models/elderly_fall_3class.cvimodel
; ============================================================================
[MODEL]
; 实际模型文件(cvitek int8 量化后)
model          = elderly_fall_3class.cvimodel
; 模型类型: YOLO11 检测
type           = yolo11
; 输入像素格式: RGB
input_type     = rgb
; 归一化参数: mean=0, scale=1/255 (ONNX 导出时已 /255)
input_mean     = 0,0,0
input_scale    = 0.00392156862745098,0.00392156862745098,0.00392156862745098
; 类别数 (fall / lying / normal)
class_num      = 3
; 类别名(顺序须与训练 data.yaml 一致: 0=fall, 1=lying, 2=normal)
labels         = fall,lying,normal
; 输入尺寸 (宽 x 高), 与导出 imgsz=224,320 对应
input_w        = 320
input_h        = 224
