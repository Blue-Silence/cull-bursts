# 整体区域和重点区域

[蒙版运算与坐标](../design/masks.md) · [分割与候选选择](../design/segmentation.md)

同一帧可以混用矩形、多边形、圆、旋转椭圆和圆头线段。例如沿直升机外形圈出机身，单独标注起落架，再为驾驶舱、机身编号和徽标分别指定重点区域。所有选区都评价区域内部的像素，轮廓只定义参与统计的范围。

## 区域请求

所有 Agent 都按[逐帧独立标注规则](workflow.md#逐帧独立标注)确定位置和边界。下文的坐标缩放只发生在同一张照片的不同尺寸之间。相同 `region_id` 表示同一物理部位，不能据此复制坐标。

[完整示例](../examples/region_request.example.json)包含两帧。组号和帧号从 1 开始，以当前的 [Burst List](burst-list.md) 为准。建议填写 `source` 保证清单编辑后仍然对应同一张原片。

工作流提交时优先用[按原片路径简写的 frames](workflow.md#紧凑标注)。下文的标准请求仍适用于所有独立工具和已展开的工作流快照。

可在 `burst_id` 同级指定 `key_weights`。Agent 根据拍摄意图在评分前为每个重点部位的 `region_id` 指定一个权重，全组共用。该字段随 SAM 蒙版包保留，只影响[加权特征分](sharpness.md#加权特征分与排名)，不改变选区。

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
| `region_type` | `general` 标记整体区域，`key` 标记重点区域，`exclude` 标记本帧统一排除区。旧请求省略时默认为 `general` |
| 几何参数 | `box`、`center` 配合 `size`、`polygon`、`circle`、`ellipse`、`stroke` 或 `union`，每个区域选一种 |

## 圆、旋转椭圆和圆头线段

以下三种 Direct 形状都可用于 General、Key、Exclude 和 `union` 的各个分量。每种形状都可以单独作为 D 的参考模板，或用于失败项补标。

| 字段 | 参数 | 用例 |
| --- | --- | --- |
| `circle` | `[cx,cy,r]`，圆心与半径 | 圆形徽章 |
| `ellipse` | `[cx,cy,rx,ry,angle]`，中心、未旋转时的横纵半轴、顺时针角度（度） | 斜视下的圆形标志 |
| `stroke` | `[x1,y1,x2,y2,width]`，两端圆心与总宽度 | 独立的细长桨叶 |

坐标取转正后画面的整数像素位置，半径、半轴和总宽度取正整数，角度允许有限小数。线段两端不能重合，圆头向两端各延伸半个宽度。带 `preview_size` 时所有长度用预览像素。程序在原片分辨率上按照横纵比例反算像素位置，包含落在边界上的像素中心。几何宽度为偶数的水平线段，中段可包含宽度加一行的像素中心。部分越界时按画幅裁剪，没有可见像素时报错。

## 多边形和并集

所有坐标都相对于按 EXIF 转正后的画面，左上角为原点。省略 `preview_size` 时输入原片坐标。使用缩略图标注时填写实际预览宽高。可直接运行[多边形请求示例](../examples/polygon_request.example.json)，其中的近似坐标对应本机首组第 14 帧。

```powershell
$req = '.\examples\polygon_request.example.json'
.\.venv\Scripts\python.exe -m tools.get_region_previews ..\sample --list ..\archive\2026-12-30\sample-lists\burst_list.txt --request $req -o ..\polygon_check.zip
.\.venv\Scripts\python.exe -m tools.score_sharpness ..\sample --list ..\archive\2026-12-30\sample-lists\burst_list.txt --request $req
```

- **多边形**用 `polygon` 按轮廓顺序列出至少三个不同的整数像素位置 `[x, y]`。可凹，顺逆时针均可，最后自动闭合，也允许末尾重复首点。重复顶点、自交、回折和退化轮廓会报错。部分越界按画幅裁剪，完全不可见的形状会报错。
- **扁平坐标**可将 `[[2,2],[8,2],[8,8],[2,8]]` 写为 `[2,2,8,2,8,8,2,8]`。每条轮廓独立选一种写法，不能混排。孔洞仍按轮廓分组，例如 `"holes":[[3,3,5,3,4,5]]`。并集分量、D 主参考和复核补标也支持扁平坐标。
- **坐标**按原片和预览的宽高比分别缩放，顶点就近取整，半像素时向右下取整。OpenCV 填充包含边线像素。例如四角从 `[2, 2]` 到 `[5, 5]` 的轴对齐方形覆盖 4 × 4 像素，等价于半开矩形 `box: [2, 2, 6, 6]`。旧矩形沿用[原有规则](burst-crops.md#如何标框)。
- **局部孔洞**用可选的 `holes` 列出一个或多个多边形顶点列表。仅从所属多边形扣除这些像素，孔洞边线也扣除。若另一个形状覆盖孔洞，重叠处仍由该形状选中。扣除后完全为空的多边形会报错。
- **部位内部的并集**用同一条记录的 `union` 列出多个 Direct 形状。它们共用外层的 `region_id`、`region_type` 和可选的 `preview_size`，生成一份部位评分。内部只接受几何参数，不嵌套 `union`。使用 `center` 加 `size` 时不能指定 `preview_size`。
- **多个部位的并集**直接在 `regions` 中分别列出。每个部位独立评分，整体和重点蒙版分别取并集。所有并集均与输入顺序无关，重叠处只计一次，分离部分也保留。

## 主体与锐度的范围

[摄影题材 Spec](../spec/README.md)区分两个概念。**Subject Mask** 表示希望描述的完整可见主体，**Sharpness Mask** 表示能用来判断对焦和清晰度的有效像素。两者可以不同。美学评价始终看完整画面，无需为此生成第二份蒙版。

### 在同一次标注中排除运动部位

在[两轮标注](workflow.md#单参考定位与复核)中，排除区随主体一起提交，第二轮补 Key 时保留这些区域。使用独立工具或显式选区时，可一次给出完整区域。需要排除时在同一 `regions` 数组追加一条或多条 `"region_type": "exclude"`。每条都有本帧唯一的 `region_id`，沿用所有 Direct 形状、孔洞、`union` 和 `preview_size`。排除区不接受 `sam31` 或 `mask`，不分配权重，也不参与部位排名。

[DSC_5870 完整示例](../examples/sam31_exclude.example.json)在同一帧指定 `sam31.text` 和整机粗框、主尾桨排除多边形及四处 Direct 细节。按[直升机题材](../spec/aviation/helicopter.md)逐张调整排除线。只在会影响取样的交界处细画，远离全部计分区的边缘可简化。留意相邻 Key 和线段圆头。一次请求即可完成。仅用 Direct 时也能排除。

设 G、K、E 分别为本帧整体、重点和排除区域各自的并集。工具先完成 SAM 填孔、外扩及原片坐标映射，再从每个部位扣除 E，最后合并有效部位。排除项的排列顺序无关。`holes` 只挖空所属多边形，其他形状可填回局部孔洞。`exclude` 同时作用于所有部位，任何 Key 或其他 General 都无法把排除的像素加回。

| 用途 | 有效范围 | 说明 |
| --- | --- | --- |
| 全图初分、美学 | 完整画面 | 桨叶完整性和动态感照常评价 |
| 主体补切 | G ∖ E | 只比较剩余显式 General，越界 Key 不扩大主体。若有帧无有效 General，整段跳过此步 |
| 整体锐度 | (G ∪ K) ∖ E | 没有有效 General 时整体分为空 |
| 重点锐度 | K ∖ E | 重叠只计一次，零权重 Key 的有效像素仍参与并集 |
| 各部位和加权分 | 每个部位分别扣除 E | 只用正权重 Key 汇总，缺失时不重分权重 |
| 轮廓预览、评分图、透明裁切 | 各有效部位或其并集 | 评分照片仍保留完整背景，不为排除项画框或打分 |

指定排除区时，评分 JSON、工作流报告和评分图 EXIF 记录 `exclusion_ids` 和 `empty_regions`。被完全扣空的部位按缺失处理，不记零分。若整帧已无任何有效区域则拒绝处理。检查 `key_outside_general_pixels`、缺失项以及实际轮廓，尤其留意交叠部位。滤波读取原图邻域，排除的是统计采样位置，边缘附近仍可能受相邻像素影响。

本地分割 ZIP 保存排除前的 SAM 蒙版与 Direct 几何。只调整排除区时可复制 ZIP，在副本的 `regions.json` 修改 Direct 项，保留蒙版文件，再提交副本。不要改动已接受的快照。无需单独存储第二份全尺寸位图。没有 `exclude` 的旧请求沿用原行为。

## 本地计算

```python
from pathlib import Path
from ai_culling.manifest import read_bursts
from ai_culling.regions import get_region_frames, read_region_request

root = Path("../sample")
groups = read_bursts(Path("../archive/2026-12-30/sample-lists/burst_list.txt"))
request = read_region_request(Path("examples/region_request.example.json"))
for frame in get_region_frames(root, groups, **request, padding=2):
    masks = frame.masks
    print(frame.index, masks.bounds, masks.has_general, masks.has_key)
    print(masks.key_outside_general_pixels)
```

下文的区域和蒙版均指扣除后的有效范围。`get_region_frames` 逐帧在内存中返回 RGB 像素和两个同尺寸的二值蒙版，选中值为 255，其余为 0。无需生成 PNG、ZIP 或向 Agent 返回像素。已知转正后的尺寸时，也可以直接调用 `build_region_masks(regions, (width, height))`，其中 `regions` 只包含单帧的区域。

- `frame.pixels` 为外接矩形内的真实像素，包含框间空隙。可用 `padding` 向四边多读若干原图像素，遇到画面边缘会截短。增加的像素只提供邻域上下文。
- `general_mask` 覆盖所有整体区域和重点区域的并集。重点部位同时参与整体统计。
- `masks.subject_mask()` 用于[主体相似度](sharpness.md#主体相似度与补切)，只取显式整体区域的并集，排除越界的重点框。无整体区域时返回 `None`。
- `key_mask` 只覆盖重点区域的并集。两张蒙版分别对重叠像素去重。
- `detail_masks[region_id]` 给出多边形、`union` 或辅助分割结果在自己的最小外接矩形内的蒙版，与 `local_box` 切片严格对齐。未被排除区覆盖的普通矩形没有额外蒙版，整个切片有效。
- `masks.bounds` 记录窗口在原片中的位置。`masks.regions` 保留每个区域的类型、ID、原始输入、原片边界 `source_box` 和当前窗口内边界 `local_box`，便于逐部位统计。
- `key_outside_general_pixels` 记录重点框超出显式整体框并集的像素数。大于零时建议检查标注。超出的部分仍会加入整体蒙版。

缺少整体框时，`has_general` 为假，`key_outside_general_pixels` 为 `None`，整体蒙版仍覆盖请求的全部像素供裁切。缺少重点框时，`has_key` 为假，重点蒙版全零。后续评分应利用这两个标志把缺失项标为不可用，避免将缺失记成零分或给出重复的两项评分。

[本地锐度工具](sharpness.md)在未遮挡的窗口上计算局部指标，再按蒙版汇总，避免人为制造边缘。调用方可以将同一份 JSON 直接交给 `tools.score_sharpness`。

## 按需抽查

在仓库根目录运行以下命令，抽查标框位置。该命令只生成缩略图和区域索引。

```powershell
.\.venv\Scripts\python.exe -m tools.get_region_previews ..\sample --list ..\archive\2026-12-30\sample-lists\burst_list.txt --request .\examples\region_request.example.json -o ..\region_check.zip
```

- 蓝色 G 为整体框，橙色 K 为重点框。框号按帧、按类型独立编号。以 `region_id` 跨帧对应同一部位。较长的名称或非 ASCII 名称在图上只显示编号，完整名称保存在索引中。
- ZIP 内每帧一张 JPEG。`manifest.json` 记录标签、类型、区域 ID、原片外接矩形和用于显示的 `preview_box`。多边形和并集另有 `preview_contours`，由实际蒙版缩小后提取，显示分离区域及孔洞。Direct 复算使用 `input`，辅助分割复算使用本地蒙版包，避免引入轮廓简化误差。调整 `--max-side` 只影响预览尺寸，默认长边上限为 1536 像素。
- `--list` 指定其他清单。省略 `-o` 时写入照片根目录旁的 `<目录名>_region_previews` 目录。已有 ZIP 不会被覆盖。

若要复核像素细节，显式调用 [get_burst_crops](burst-crops.md)。它使用同一份区域定义，只在导出 PNG 时将框外像素清空。只检查重点部位时，保留需要的重点框和同帧的排除区。

## 可选分割

### 用 SAM 3.1 逐张独立分割

对易命名的复杂主体，优先给类别词和粗矩形框。无需额外绘制用于输入预处理的整机多边形。[多边形外围预处理实验](sam31-input.md)记录了保留矩形裁切的依据。分割后的 `exclude` 仍按拍摄意图使用。

Agent 根据缩略图中的拍摄内容，逐个部位选择 Direct 或 AI-assisted。整体区域和重点区域可以独立选择，同一类也能混用。全部使用 Direct 时，直接把原来的 JSON 交给评分或抽查工具。

| 方式 | Agent 提供 | 本地处理 | 适用例子 |
| --- | --- | --- | --- |
| Direct | 矩形、多边形、圆、旋转椭圆、圆头线段或并集 | 按原有规则生成蒙版，保留局部孔洞 | 风景、建筑局部、机身编号 |
| AI-assisted | `sam31` 中的类别文字配粗框、单独粗框或采样点 | 从当前原片裁切并调用本地官方 SAM 3.1 | 鸟类、飞机、人物 |

[实拍示例](../examples/sam31_request.example.json)选用第 4 组的 DSC_5513 和 DSC_5514。第 15、16 帧分别给直升机粗框。每个提示只使用当前照片，重新初始化推理状态，不传播上一张的蒙版。两帧的机身编号分别沿用 Direct 多边形。可先在主环境中预检，核对实际文件顺序、转正后的尺寸、原片裁切范围和模型坐标。此命令只读请求、清单和图片头。

```powershell
$req = '.\examples\sam31_request.example.json'
.\.venv\Scripts\python.exe -m tools.segment_regions ..\sample --list ..\archive\2026-12-30\sample-lists\burst_list.txt --request $req --plan
```

如果只想分割某个重点部位，也可以给出前景点和背景点。例如，以下记录在驾驶舱附近裁切，提示模型选择前景点所在区域。点位和实际效果需通过预览核对。

```json
{
  "frame_id": 15, "source": "DSC_5513.JPG",
  "region_id": "cockpit", "region_type": "key", "preview_size": [1536, 1024],
  "sam31": {"points": [[583, 569, 1], [538, 534, 0]], "crop_box": [480, 480, 690, 660]}
}
```

- `sam31` 与 Direct 几何字段互斥。外层 `preview_size` 沿用上文的坐标规则。内部的 `box` 与 `points` 二选一。
- 对易命名的复杂主体，可用 `"sam31": {"text": "helicopter", "box": [80, 120, 956, 534]}`。`text` 为非空类别词，必须配粗框。首轮仅将文字送入模型，粗框用于确定默认裁切窗口和按蒙版与框的交并比选择实例。计划中的 `boxes_xywh` 保留定位信息。省略文字时沿用原有框提示。
- `box` 使用半开矩形。默认按矩形宽高向每侧外扩 20%，碰到画面边界时截断。用 `padding` 指定 0 到 1 的外扩比例。模型若返回多个目标，取与粗框交并比最大的非空蒙版，要求至少部分重叠。单张文字或框提示没有目标或没有重叠时，在新状态下用原框的两个角点作为几何框提示重试一次。仍无重叠则报错，不会将原框直接当作蒙版。
- `points` 是整数三元组 `[x, y, label]` 的列表。1 表示前景，0 表示背景，至少一个前景点。按像素中心定位，默认使用整帧。
- `crop_box` 可为任一种提示显式指定裁切范围，须包含所有提示，不与 `padding` 同用。Agent 按本帧独立选择裁切范围。
- Agent 选片必须省略 `track_to`，不能用跟踪替代逐帧提示或 D 失败复核。独立分割工具保留旧跟踪接口，`track_to` 为同一组的结束帧号（包含该帧），各帧共用裁切范围。按清单顺序向后跟踪同一个模型对象 ID，各帧复用同一 `region_id`，要求转正后尺寸一致。缺帧、同名冲突、丢失目标或空蒙版时停止，不用粗框冒充蒙版。

### SAM 蒙版填孔与外扩

单张分割或跟踪返回有效二值蒙版后，工具在写入 ZIP 前按部位处理一次。OpenCV 只增加前景像素。Direct 形状、手工挖空、已有 ZIP 和原片保持不变。处理不需要额外的模型调用。

| `sam31` 内的可选字段 | 默认值 | 单位和作用 |
| --- | --- | --- |
| `fill_hole_area` | 原蒙版前景像素数的 0.1%，向下取整 | 单个封闭背景区的面积上限，含等号。接受 0 至 4,064,256 的整数 |
| `dilate_px` | 前景至少 65,536 像素时取 1，更小的选区取 0 | 只向外部背景扩展的椭圆核半径。接受 0 至 16 的整数 |

两项都以模型返回的裁切蒙版为单位，长边至多 2016 像素。同一蒙版像素可以对应多个原片像素。`padding` 只控制推理前的裁切范围。外扩不能超出裁切窗口，必要时预先增加留边。实际使用的参数随每张蒙版写入 `regions.json`。

背景按八连通划分，与任一裁切边界相连的区域都视为外部。先填补小孔，随后只对外部背景做扩展。超过面积上限的封闭开口（如尾桨内部）保持原样。细小的真实孔洞也可能被填上，强调镂空时可只关闭填孔。外扩无法恢复整段漏掉的桨叶，且轮廓与邻近背景的梯度会影响整体锐度，建议同组同部位保持一致设置。

例如，需要原始 SAM 结果时在该部位使用 `"sam31":{"box":[470,220,1255,760],"fill_hole_area":0,"dilate_px":0}`。只想填孔时设置 `"dilate_px":0`，省略面积参数。

### 独立推理环境

仅分割时需要 [Meta 官方代码](https://github.com/facebookresearch/sam3#installation)和获准访问的 [SAM 3.1 官方预训练权重](https://huggingface.co/facebook/sam3.1)。官方 [sam3 依赖](https://github.com/facebookresearch/sam3/blob/main/pyproject.toml)要求 NumPy 低于 2，主项目使用 NumPy 2。请分开安装，保留主项目的 `.venv` 和 `requirements.txt`。

以下是 Python 3.12 与 [PyTorch CUDA 12.6](https://pytorch.org/get-started/previous-versions/) 的安装示例。本机实测使用 Windows、Python 3.12、PyTorch 2.7.1+cu118、triton-windows 3.3.1 和 RTX 3070 Laptop 8 GB。11 张实拍逐张运行时，PyTorch 统计的显存分配峰值约 4.4 GiB，不含桌面和其他进程。已有可用的官方环境时直接使用其中的 Python，确保它也能导入 Pillow 和 OpenCV。

```powershell
uv venv --python 3.12 --seed ..\.venv-sam31
$sam = '..\.venv-sam31\Scripts\python.exe'
& $sam -m pip install torch==2.7.1 torchvision==0.22.1 --index-url https://download.pytorch.org/whl/cu126
git clone https://github.com/facebookresearch/sam3.git ..\sam3
& $sam -m pip install -e ..\sam3 "setuptools<82" "Pillow>=11.0" "opencv-python-headless>=4.10,<4.12" einops pycocotools psutil
& $sam -m pip check
```

在 Hugging Face 获得权限后，把可信的 `sam3.1_multiplex.pt` 放在本地，例如本机的 `.\models`。用 `--checkpoint` 或环境变量 `SAM31_CHECKPOINT` 指向本地文件。工具不自动下载模型。下例中 `--plan` 应显示两个独立任务，每个 `sources` 仅包含一张照片。

```powershell
$req = '.\examples\sam31_request.example.json'
$masks = '..\sample_masks\sam31_5513_5514.zip'
& $sam -m tools.segment_regions ..\sample --list ..\archive\2026-12-30\sample-lists\burst_list.txt --request $req --checkpoint .\models\sam3.1_multiplex.pt -o $masks
.\.venv\Scripts\python.exe -m tools.get_region_previews ..\sample --list ..\archive\2026-12-30\sample-lists\burst_list.txt --request $masks -o ..\sample_region_previews\sam31_5513_5514.zip
.\.venv\Scripts\python.exe -m tools.score_sharpness ..\sample --list ..\archive\2026-12-30\sample-lists\burst_list.txt --request $masks
```

### 蒙版复用和验证

`tools.segment_regions` 按 EXIF 转正原片，从原片裁出指定窗口。供模型使用的临时 JPEG 长边至多 2016 像素，按清单顺序编号，结束时清理。本地 ZIP 只含 `regions.json` 和单通道 1 位 PNG 蒙版，不含照片。索引中保留 Direct 几何、照片相对路径、提示帧号、裁切范围及原片尺寸。原始提示保存在输入 JSON 中。已有 ZIP 不会被覆盖。

`get_region_previews`、`get_burst_crops` 和 `score_sharpness` 都能直接读取蒙版 ZIP。使用时校验文件名与转正后尺寸，以最近邻插值将二值蒙版还原到原图像素网格，再按裁切偏移定位。各部位继续沿用整体、重点、并集与去重规则。锐度始终在未经缩放、未经遮挡的本地原片像素上计算。正常只返回结构化结果。

实拍抽查时核对机身轮廓、尾桨开口、起落架和相邻主体。多机重叠时，在目标机身内部选若干前景点，在邻机和地面选背景点。细桨叶可能断裂或漏分。检查重要部位是否需要单独用 Direct 指定。暂不训练、微调或横向评测其他模型。
