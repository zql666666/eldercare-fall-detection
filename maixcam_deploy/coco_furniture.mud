; ============================================================================
; COCO 预训练 yolo11n 模型描述 (双模型方案之 Model 1: 家具 + 稳健人体)
; 由 MaixHub 把 coco_furniture.onnx 转换后生成, 这里是标准模板.
; 本系统只用其中 4 类(按 COCO 类别索引过滤, 不依赖标签文本):
;   person=0  bed=59  chair=56  couch=57
; ============================================================================
[MODEL]
model          = coco_furniture.cvimodel
type           = yolo11
input_type     = rgb
input_mean     = 0,0,0
input_scale    = 0.00392156862745098,0.00392156862745098,0.00392156862745098
class_num      = 80
labels         = person,bicycle,car,...,bed(59),...,chair(56),couch(57),...  ; MaixHub 生成完整 COCO 80 类
input_w        = 320
input_h        = 224
