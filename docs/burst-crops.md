# 多形状原图裁切

仅在需要抽查像素细节时调用此工具。本地分析使用[共享区域模块](regions.md)，可直接处理 RGB 窗口和蒙版。只核对定位时使用 `get_region_previews`。

从[独立预览](burst-previews.md)选定几个部位后，给每帧分别标注。工具按[当前清单](burst-list.md)查找原始 JPEG 或 PNG，把同一帧内的区域取并集生成二值蒙版，再取有效像素的最小外接矩形。每帧输出一张原尺寸 RGBA PNG。保留的部位与原片一一对应，空白处透明，不移动区域、不缩放、不做锐化。

## 快速使用

在仓库根目录打开 PowerShell。将[请求模板](../examples/crop_request.example.json)中的组号、帧号和区域替换为实际值，另存到仓库外。也可以先运行以下命令，在样本的第 1、2 张上试用模板。模板坐标仅用于演示输入格式。

```powershell
.\.venv\Scripts\python.exe -m tools.get_burst_crops ..\sample --list ..\archive\2026-12-30\sample-lists\burst_list.txt --request .\examples\crop_request.example.json -o ..\sample_crops\example.zip
```

| 参数 | 作用 |
| --- | --- |
| `root` | 照片根目录，清单里的相对路径以此为准 |
| `--request` | 必填，UTF-8 JSON 文件，一次处理一组里的任意多张 |
| `--list` | 可选的手工修订清单，默认读取照片根目录下的 `burst_list.txt` |
| `-o` 或 `--output` | 可选的新 ZIP 路径，默认在照片根目录旁新建 `<目录名>_crops/burst_0001.zip`，数字为组号 |

只读取请求涉及的照片。输出顺序按清单中的组内序号排列。再次运行时请用 `-o` 指定新路径。已有文件不会被覆盖。

## 请求格式

下面的示例在同一帧指定两个部位。设置 `source` 后，工具会核对组内序号与原片相对路径。如果编辑清单后序号发生变化，工具会报错并指出当前对应的文件。

```json
{
  "burst_id": 1,
  "regions": [
    {
      "frame_id": 1,
      "source": "DSC_0001.JPG",
      "region_id": "cockpit",
      "preview_size": [1536, 1024],
      "box": [400, 420, 560, 510]
    },
    {
      "frame_id": 1,
      "source": "DSC_0001.JPG",
      "region_id": "number",
      "center": [0.34, 0.52],
      "size": [560, 440]
    }
  ]
}
```

- `burst_id` 和 `frame_id` 从 1 开始。对应预览索引中的 `burst_id` 和每帧的 `index`，分批预览时沿用原序号。
- `regions` 至少有一项。每个部位都要给出 `frame_id` 和字符串 `region_id`。同一帧内各区域 ID 唯一。不同帧可重复使用同一个 ID 标记相同部位，位置和大小可以变化。
- `source` 可省略。建议直接复制预览索引中的 `source`，使用正斜线分隔子目录。实际文件始终从清单中读取。
- `region_type` 可选 `general`、`key` 或 `exclude`，省略时按 `general` 处理。抽查 PNG 保留整体和重点的并集，再扣除[同帧排除区](regions.md#主体与锐度的范围)。只复核局部时也要带上排除区。索引记录保留部位的类型。
- 未标框的帧不输出。工具不猜测目标位置，也不自动跟踪。

## 如何标框

下表的坐标都以按 EXIF 方向转正后的画面为准，左上角为原点，向右为 x 正方向，向下为 y 正方向。尺寸顺序为宽、高。

| 选取方式 | 输入字段 | 换算规则 |
| --- | --- | --- |
| 在预览图上框选 | `box` 和 `preview_size` | 填写预览的实际像素尺寸。横纵坐标分别按原片与预览的宽高比换算。左、上向下取整，右、下向上取整 |
| 按中心指定固定像素窗口 | `center` 和 `size` | 归一化中心坐标在 0 到 1 之间，尺寸为原片正整数像素。左上角就近取整，恰好半像素时向右下取整 |
| 已知原片位置 | 只填 `box` | 直接使用转正后的原片像素边界 |
| 多边形 | `polygon`，可选 `holes`、`preview_size` | 顶点对或扁平坐标，先扣除本部位孔洞 |
| 圆、旋转椭圆、圆头线段 | `circle`、`ellipse` 或 `stroke`，可选 `preview_size` | 按[半径、半轴或总宽](regions.md#圆旋转椭圆和圆头线段)在原片逐像素判断 |
| 一个部位含多个形状 | `union`，可选 `preview_size` | 各类 Direct 形状取并集，保留它们的相对位置 |

`box` 为四个整数 `[left, top, right, bottom]`。左、上边界包含在内，右、下边界不包含在内。例如 `[10, 20, 42, 36]` 取出 32 × 16 像素。每个区域只选一种写法。部分越界的框会截到画面边缘，不平移补齐。完全落在画面外、宽高不为正或预览宽高比明显不符时会报错。

**需要各帧取到相同尺寸时，使用 `center` + `size` 并避开画面边缘。** 采用预览图边界换算时，两个等大的框可能因取整相差一个原图像素。每帧最终 PNG 的宽高还会随各部位之间的距离变化。

## 解读输出

ZIP 里有按组内序号命名的 PNG 和一份 `manifest.json`。例如第 13 张原片为 `DSC_5469.JPG`，对应文件为 `0013_DSC_5469.png`。图像保留 RGB 原片的 ICC 色彩配置，不复制 EXIF 和 XMP。Alpha 为 255 的位置保留解码后的原片像素，重叠区域只保留一次。框外像素为透明黑 `(0, 0, 0, 0)`。

| 索引字段 | 含义 |
| --- | --- |
| `burst_id`、`count` | 组号、本次实际输出帧数 |
| `frames[].index`、`source`、`crop` | 组内序号、原片相对路径、ZIP 内 PNG 文件名 |
| `original_size`、`orientation`、`oriented_size` | 原始像素尺寸、EXIF 方向、转正后的像素尺寸 |
| `crop_box`、`crop_size` | 整张 PNG 在转正原片中的四条边界和输出尺寸 |
| `regions[].region_id`、`region_type`、`input` | 部位标识、类型和用户给定的几何参数 |
| `source_box`、`local_box` | 该区域的实际原片边界、在本次 PNG 内的边界 |
| `clipped` | 是否因越界截短 |

在裁切图上取得坐标后，加上 `crop_box` 的左、上偏移即可回到转正后的原片。`local_box` 仅记录外接矩形。需要按部位评分时使用[区域蒙版](regions.md)与未清空的原始像素，以免引入透明边缘。

## 直接调用

```python
import json
from pathlib import Path

from ai_culling.crops import get_burst_crops
from ai_culling.manifest import read_bursts

root = Path("../sample")
groups = read_bursts(Path("../archive/2026-12-30/sample-lists/burst_list.txt"))
request = json.loads(Path("examples/crop_request.example.json").read_text(encoding="utf-8"))
for crop in get_burst_crops(root, groups, **request):
    print(crop.metadata(), len(crop.png))
```

`crop.png` 是单张 PNG 的字节流。参见[多边形和并集的坐标规则](regions.md#多边形和并集)。
