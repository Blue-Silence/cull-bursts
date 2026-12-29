# 整体区域和重点区域

同一帧可以混用多个矩形和多边形。例如沿直升机外形圈出机身，单独标注起落架，再为驾驶舱、机身编号和徽标分别指定重点区域。所有选区都评价区域内部的像素，轮廓只定义参与统计的范围。

## 区域请求

[完整示例](../examples/region_request.example.json)包含两帧。组号和帧号从 1 开始，以当前的 [Burst List](burst-list.md) 为准。建议填写 `source` 保证清单编辑后仍然对应同一张原片。

```json
{
  "burst_id": 1,
  "regions": [
    {"frame_id": 1, "region_id": "body", "region_type": "general", "preview_size": [1536, 1024], "box": [180, 230, 1210, 780]},
    {"frame_id": 1, "region_id": "cockpit", "region_type": "key", "center": [0.32, 0.48], "size": [800, 480]}
  ]
}
```

| 字段 | 约定 |
| --- | --- |
| `frame_id` | 当前组内序号。只处理请求中的帧，按清单顺序读取 |
| `source` | 可选的原片相对路径，与清单不符时停止 |
| `region_id` | 单帧内唯一的部位标识。同一部位在不同帧沿用相同 ID，位置和形状可以改变 |
| `region_type` | `general` 标记整体区域，`key` 标记重点区域。旧请求省略时默认为 `general` |
| 几何参数 | `box`、`center` 配合 `size`、`polygon` 或 `union`，四选一 |

## 多边形和并集

所有坐标都相对于按 EXIF 转正后的画面，左上角为原点。省略 `preview_size` 时输入原片坐标。使用缩略图标注时填写实际预览宽高。可直接运行[多边形请求示例](../examples/polygon_request.example.json)，其中的近似坐标对应本机首组第 14 帧。

```powershell
$req = '.\examples\polygon_request.example.json'
.\.venv\Scripts\python.exe -m tools.get_region_previews ..\sample --request $req -o ..\polygon_check.zip
.\.venv\Scripts\python.exe -m tools.score_sharpness ..\sample --request $req
```

- **多边形**用 `polygon` 按轮廓顺序列出至少三个不同的整数像素位置 `[x, y]`。可凹，顺逆时针均可，最后自动闭合，也允许末尾重复首点。重复顶点、自交、回折和退化轮廓会报错。部分越界按画幅裁剪，完全不可见的形状会报错。
- **坐标**按原片和预览的宽高比分别缩放，顶点就近取整，半像素时向右下取整。OpenCV 填充包含边线像素。例如四角从 `[2, 2]` 到 `[5, 5]` 的轴对齐方形覆盖 4 × 4 像素，等价于半开矩形 `box: [2, 2, 6, 6]`。旧矩形沿用[原有规则](burst-crops.md#如何标框)。
- **局部孔洞**用可选的 `holes` 列出一个或多个多边形顶点列表。仅从所属多边形扣除这些像素，孔洞边线也扣除。若另一个形状覆盖孔洞，重叠处仍由该形状选中。扣除后完全为空的多边形会报错。
- **部位内部的并集**用同一条记录的 `union` 列出多个矩形或多边形。它们共用外层的 `region_id`、`region_type` 和可选的 `preview_size`，生成一份部位评分。内部只接受几何参数，不嵌套 `union`。使用 `center` 加 `size` 时不能指定 `preview_size`。
- **多个部位的并集**直接在 `regions` 中分别列出。每个部位独立评分，整体和重点蒙版分别取并集。所有并集均与输入顺序无关，重叠处只计一次，分离部分也保留。

## 本地计算

```python
from pathlib import Path
from ai_culling.manifest import read_bursts
from ai_culling.regions import get_region_frames, read_region_request

root = Path("../sample")
groups = read_bursts(root / "burst_list.txt")
request = read_region_request(Path("examples/region_request.example.json"))
for frame in get_region_frames(root, groups, **request, padding=2):
    masks = frame.masks
    print(frame.index, masks.bounds, masks.has_general, masks.has_key)
    print(masks.key_outside_general_pixels)
```

`get_region_frames` 逐帧在内存中返回 RGB 像素和两个同尺寸的二值蒙版，选中值为 255，其余为 0。无需生成 PNG、ZIP 或向 GPT 返回像素。已知转正后的尺寸时，也可以直接调用 `build_region_masks(regions, (width, height))`，其中 `regions` 只包含单帧的区域。

- `frame.pixels` 为外接矩形内的真实像素，包含框间空隙。可用 `padding` 向四边多读若干原图像素，遇到画面边缘会截短。增加的像素只提供邻域上下文。
- `general_mask` 覆盖所有整体区域和重点区域的并集。重点部位同时参与整体统计。
- `key_mask` 只覆盖重点区域的并集。两张蒙版分别对重叠像素去重。
- `detail_masks[region_id]` 给出多边形或 `union` 在自己的最小外接矩形内的蒙版，与 `local_box` 切片严格对齐。普通矩形没有额外蒙版，整个切片有效。
- `masks.bounds` 记录窗口在原片中的位置。`masks.regions` 保留每个区域的类型、ID、原始输入、原片边界 `source_box` 和当前窗口内边界 `local_box`，便于逐部位统计。
- `key_outside_general_pixels` 记录重点框超出显式整体框并集的像素数。大于零时建议检查标注。超出的部分仍会加入整体蒙版。

缺少整体框时，`has_general` 为假，`key_outside_general_pixels` 为 `None`，整体蒙版仍覆盖请求的全部像素供裁切。缺少重点框时，`has_key` 为假，重点蒙版全零。后续评分应利用这两个标志把缺失项标为不可用，避免将缺失记成零分或给出重复的两项评分。

[本地锐度工具](sharpness.md)在未遮挡的窗口上计算局部指标，再按蒙版汇总，避免人为制造边缘。调用方可以将同一份 JSON 直接交给 `tools.score_sharpness`。

## 按需抽查

在仓库根目录运行以下命令，抽查标框位置。该命令只生成缩略图和区域索引。

```powershell
.\.venv\Scripts\python.exe -m tools.get_region_previews ..\sample --request .\examples\region_request.example.json -o ..\region_check.zip
```

- 蓝色 G 为整体框，橙色 K 为重点框。框号按帧、按类型独立编号。以 `region_id` 跨帧对应同一部位。较长的名称或非 ASCII 名称在图上只显示编号，完整名称保存在索引中。
- ZIP 内每帧一张 JPEG。`manifest.json` 记录标签、类型、区域 ID、原片外接矩形和用于显示的 `preview_box`。多边形和并集另有 `preview_contours`，由实际蒙版缩小后提取，显示分离区域及孔洞。复算使用 `input`，避免引入轮廓简化误差。调整 `--max-side` 只影响预览尺寸，默认长边上限为 1536 像素。
- `--list` 指定其他清单。省略 `-o` 时写入照片根目录旁的 `<目录名>_region_previews` 目录。已有 ZIP 不会被覆盖。

若要复核像素细节，显式调用 [get_burst_crops](burst-crops.md)。它使用同一份区域定义，只在导出 PNG 时将框外像素清空。只检查重点部位时，向裁切工具提交需要的重点框即可。

## 可选支线

**Meta SAM 3.1 本地主体分割（设计已记录，尚未实现）。** 目标是减少 GPT 逐帧描画复杂轮廓的工作，提高蒙版精度和跨帧一致性。现有工具只实现了 Direct，当前请求格式和默认依赖保持不变。

### 每个区域独立选择标注方式

GPT 根据缩略图中的拍摄内容和比较意图，为每个区域选择生成蒙版的方式。整体区域（General Region）和重点区域（Key Region）均可任选，同一张照片甚至同一类区域内也能混用。

| 方式 | GPT 提供 | 本地处理 | 适用例子 |
| --- | --- | --- | --- |
| Direct（现有） | 矩形或多边形 | 直接生成蒙版，保留并集（Union）和局部挖空 | 风景、建筑局部、机身编号 |
| AI-assisted（计划） | 目标的粗略矩形或采样点 | 用 SAM 3.1 生成像素级蒙版 | 鸟类、飞机、人物等轮廓复杂的主体 |

例如拍直升机时，可以用 AI-assisted 分割整架飞机，用 Direct 框出白色编号和徽标。拍摄一群鸟时，也可以用 Direct 指定整体范围，只对作为重点的那只鸟使用 AI-assisted。SAM 3.1 是可选依赖，全程使用 Direct 时无需安装、下载权重或加载模型。

### 与现有流程衔接

1. 对需要辅助分割的区域，可在本地从原片裁出比目标稍大的范围，保留周边上下文，让主体占据更多模型输入像素。分割后将蒙版按裁切偏移和缩放关系映射回 EXIF 转正后的原片像素网格。
2. 同一组连拍可从代表帧给出提示，尝试用 SAM 3.1 跟踪同一主体，逐帧生成对应 `region_id` 的蒙版。遇到遮挡或跟错目标时，可在受影响帧补充提示或改用 Direct。
3. 两种方式统一输出二值蒙版，沿用现有部位、整体和重点区域的并集与去重规则。复用[本地锐度评分模块](sharpness.md)，在未遮挡的全分辨率原始像素上计算响应，再按蒙版统计。分割输入的缩放只用于模型推理。默认仅向 GPT 返回结构化结果，按需用叠加蒙版的缩略图抽查。

### 后续验证范围

只使用 Meta 的 [SAM 3.1 官方预训练权重](https://huggingface.co/facebook/sam3.1)和[官方实现](https://github.com/facebookresearch/sam3/blob/main/RELEASE_SAM3p1.md)。从现有实拍样本中选一组连拍，检查主体边界、跨帧是否跟对目标，以及混合选区能否直接用于评分即可。暂不训练、微调或开展其他分割模型的选型与横向评测。
