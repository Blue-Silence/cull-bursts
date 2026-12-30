# 按组导出独立缩略图

用 `tools.get_burst_previews` 从[手工清单](burst-list.md)中选取一组、组内的一段或全部组。文件顺序、分组、排除和重复项都以清单为准。工具不扫描照片目录，也不按 EXIF 重新排序。

## 命令

在仓库根目录打开 PowerShell。下例读取第 1 组的第 13、14 张，写入自定义 ZIP 文件。

```powershell
.\.venv\Scripts\python.exe -m tools.get_burst_previews ..\sample --list ..\archive\2026-12-30\sample-lists\burst_list.txt --burst-id 1 --start 13 --count 2 -o ..\review_pair.zip
```

| 参数 | 说明 |
| --- | --- |
| `root` | 照片根目录，清单里每一行相对于这里解析 |
| `--list` | 清单路径，默认是照片根目录下的 `burst_list.txt` |
| `--burst-id` | 只取指定组，组号从 1 开始 |
| `--all` | 每组一个 ZIP。与 `--burst-id` 二选一 |
| `--start` | 单组内从第几张开始，默认 1。序号超出组长时提示错误 |
| `--count` | 本次最多取几张，默认取到组末。不会跨到下一组 |
| `--aesthetics-template [JSON]` | 为本次导出的照片新建[美学评分表](aesthetics.md)，不指定路径时在照片根目录创建 `aesthetics.json` |
| `--max-side` | 长边像素上限，默认 1536。保留长宽比，不放大小图 |
| `-o` 或 `--output` | 单组时指定新 ZIP 文件，全部组时指定新目录。显式相对路径从当前工作目录解析 |

默认输出目录在照片根目录旁，名为 `<根目录名>_previews`。例如第 1 组完整导出文件为 `sample_previews/burst_0001.zip`，取第 13 张起两张则为 `burst_0001_from0013_n2.zip`。单组不会覆盖同名文件，全部组导出要求输出目录尚不存在。改过清单后，用 `-o` 指定新位置，避免混用新旧组号。

## ZIP 内的对应关系

每张 JPEG 的文件名以组内原序号开头，例如 `0013_DSC_5469.jpg`。不同目录中同名的原片也能区分。图像按 EXIF 方向转正，按比例缩放，不裁边、不叠字。输出使用 JPEG 质量 90、4:4:4，RGB 图像保留嵌入的 ICC 色彩配置。预览不复制 EXIF 或 XMP。索引仍包含原始相对路径，分享 ZIP 前请留意文件名中的个人信息。

每个 ZIP 里的 UTF-8 文件 `manifest.json` 记录组号 `burst_id`、整组张数 `burst_size`、长边上限 `max_side`、起始序号 `start`、实际张数 `count` 和有序的 `frames`。每帧的数据如下，尺寸单位为像素，顺序为宽、高。

| 字段 | 含义 |
| --- | --- |
| `index` | 从 1 开始的组内序号，分批取图也不重新编号 |
| `source` | 相对于照片根目录的原始文件路径 |
| `preview` | ZIP 内的 JPEG 文件名 |
| `original_size` | 原始 JPEG 或 PNG 的像素尺寸 |
| `orientation` | 原始 EXIF 方向，缺省为 1 |
| `oriented_size` | 原片按 EXIF 方向转正后的尺寸 |
| `preview_size` | 当前预览文件的实际尺寸 |

在预览上选取区域时，保持原片也按 EXIF 方向转正。区域边界的横坐标乘以转正后的原片宽度与预览宽度之比，纵坐标同理。水平和垂直分别换算，避免缩放取整或竖拍造成偏移。锐度测量始终使用原片。

## 直接调用

本地调用可以跳过 ZIP。每个 `Preview` 的 `jpeg` 是一张独立的 JPEG 字节流，`metadata()` 返回该帧的索引字段。以下示例只读取所选的两张照片。

```python
from pathlib import Path

from ai_culling.manifest import read_bursts
from ai_culling.previews import get_burst_previews

root = Path("../sample")
groups = read_bursts(Path("../archive/2026-12-30/sample-lists/burst_list.txt"))
for frame in get_burst_previews(root, groups, burst_id=1, start=13, count=2):
    print(frame.metadata(), len(frame.jpeg))
```

调用者在清单修改后重新读取分组。当前提供本地命令和 Python 接口，尚未接入 MCP。

## 出错时

退出码 0 表示成功，1 表示输入或文件错误，2 表示参数错误。找不到照片、路径越出根目录或图片损坏时，工具会报告组内位置和相对路径。批量导出使用最多四个工作线程，在系统临时目录完成所有组的编码后才复制到新目录，请预留足够的临时空间。
