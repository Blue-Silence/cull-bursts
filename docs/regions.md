# 整体区域和重点区域

同一帧中的多个矩形可以描述整个主体，也可以单独标出最关心的细节。例如用几个框覆盖飞机的机舱、机身和尾部，再为驾驶舱、机身编号和徽标分别指定重点框。矩形只近似主体范围，会包含部分背景。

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
| `region_id` | 单帧内唯一的部位标识。同一部位在不同帧沿用相同 ID，矩形位置可以改变 |
| `region_type` | `general` 标记整体区域，`key` 标记重点区域。旧请求省略时默认为 `general` |
| 几何参数 | 预览图上的 `box` 配合 `preview_size`、归一化 `center` 配合原图像素 `size`，或只给原片 `box` |

几何参数沿用[矩形坐标规则](burst-crops.md#如何标框)。所有框都转换到按 EXIF 转正后的原片坐标。边界采用左闭右开、上闭下开。部分越界时截短，完全越界时报错。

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
- `general_mask` 覆盖所有整体框和重点框的并集。重点部位同时参与整体统计。
- `key_mask` 只覆盖重点框的并集。两张蒙版分别对重叠像素去重。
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
- ZIP 内每帧一张 JPEG。`manifest.json` 记录标签、类型、区域 ID、原片边界和用于显示的 `preview_box`。调整 `--max-side` 只影响预览尺寸，默认长边上限为 1536 像素。
- `--list` 指定其他清单。省略 `-o` 时写入照片根目录旁的 `<目录名>_region_previews` 目录。已有 ZIP 不会被覆盖。

若要复核像素细节，显式调用 [get_burst_crops](burst-crops.md)。它使用同一份区域定义，只在导出 PNG 时将框外像素清空。只检查重点部位时，向裁切工具提交需要的重点框即可。
