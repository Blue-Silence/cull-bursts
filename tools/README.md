# 工具开发顺序

| 工具 | 输入 | 预期输出 | 状态 |
| --- | --- | --- | --- |
| [逐组工作流](workflow.py) | 照片和分组参数或现成清单，拍摄意图，每组的美学表和区域请求 | 每个初始组即时导出全尺寸评分图，支持暂停抽查、断点续跑、版本化返工及最新清单汇总 | [已实现](../docs/workflow.md)，配合 [cull-bursts](../.agents/skills/cull-bursts/SKILL.md) |
| [连拍分组](burst_list.py) | JPEG 或 8 位 PNG、最大相邻间隔、每组张数上限、画面相似度阈值（默认 0.80） | 可编辑的 `burst_list.txt` | 已实现生成与检查 |
| [独立缩略图](get_burst_previews.py) | 修订后的清单、照片根目录、组号或全部组 | 每组一个 ZIP，内含独立 JPEG 和索引，可另存[美学评分表](../docs/aesthetics.md) | 已实现单组、分批和全部组 |
| [本地区域处理](../ai_culling/regions.py) | 清单、原片和区域请求 | 内存中的原图像素及整体、重点蒙版 | 已实现 |
| [可选的 SAM 3.1 分割](segment_regions.py) | 清单、原片、含粗框或点的请求及本地官方权重 | 可直接用于评分和抽查的蒙版 ZIP | 官方权重已实测逐张粗框和采样点分割 |
| [锐度分析](score_sharpness.py) | 清单、原片和区域请求 | 主体子组、各项锐度、首轮美学分与组内排名 JSON，可另存补切清单 | 默认按 General 区域复核，待更多实拍盲测 |
| [独立整批编号](finalize_groups.py) | 评分时的清单、各组评分报告，可选原区域请求 | 补切后的清单、连续组名、评分 JSON 和可选评分图。每个有图的最终组一个子目录 | [已实现](../docs/sharpness.md#最终组名) |
| 组内推荐 | Agent 结合已评分数据选择档位和理由 | 评分图、EXIF、XMP 及独立的 `selection_list.txt` | [已集成到工作流](../docs/workflow.md#组内推荐) |
| [评分预览](score_sharpness.py) | 评分时加 `--previews`，或用 `get_region_previews --scores` 复用已有结果 | 全尺寸评分图默认 JPEG（质量 100，4:4:4），可用 `--format png` 无损保存。两种格式均含 EXIF 摘要和内嵌 XMP 评分。加 `--max-side` 改出无评分元数据的缩略图 | 已实现 |
| [读取单张评分图](read_score_metadata.py) | 全尺寸 JPEG 或 PNG 评分副本 | 从 XMP `aic:Scores` 输出完整 JSON | 已实现 |
| [标框抽查](get_region_previews.py) | 清单、照片根目录和区域请求 | 带 G、K 标记的 JPEG 预览及索引 | 按需调用 |
| [原始像素抽查](get_burst_crops.py) | 清单、照片根目录和区域请求 | 每帧一张 RGBA PNG 和区域索引，打包为 ZIP | 按需调用 |
| [复制已选 NEF](CopySelectedNEF/README.md) | 已选 JPG、全部 NEF 和输出目录 | 唯一匹配的 NEF 副本，逐张校验，跳过已有文件 | Windows 独立工具，人工选片后使用 |

使用分组清单的工具均应遵循[清单规则](../docs/burst-list.md)，尊重人工修改，不自动覆盖清单和原片。CopySelectedNEF 直接读取人工选出的 JPG，无需清单。

## 开发入口

- 在仓库根目录用 `python -m tools.workflow --help` 查看任务命令，用 `python -m tools.burst_list --help` 查看独立分组命令。使用示例见[项目首页](../README.md)。
- [拍摄时间与分组](../ai_culling/bursts.py) 中的 `scan_photos` 只用于首次分组。`scan_jpegs` 保留为兼容入口。
- 浏览、分析和导出应调用 [`read_bursts`](../ai_culling/manifest.py)，返回按清单顺序排列的分组，每组为相对路径字符串列表。用照片根目录解析路径，不能用清单所在目录代替。
- [`get_burst_previews`](../ai_culling/previews.py) 按需逐张返回预览字节和元数据，可供后续接口直接使用。命令行打包调用同一实现。详见[预览说明](../docs/burst-previews.md)。
- [`get_burst_crops`](../ai_culling/crops.py) 从转正后的原片提取矩形、多边形、圆、旋转椭圆和圆头线段的并集。调用者可直接读取 PNG 字节和各区域坐标。详见[裁切说明](../docs/burst-crops.md)。
- [辅助分割](../docs/regions.md#可选分割)可用 `--plan` 离线检查坐标和帧号。仅实际推理时需要独立的 SAM 环境。
- 正常分析直接调用 [`get_region_frames`](../ai_culling/regions.py)，按需用 [`get_region_previews`](../ai_culling/region_previews.py) 检查标框。详见[整体和重点区域](../docs/regions.md)。
- [本地评分](../ai_culling/sharpness.py)提供 `score_burst`，只返回结构化结果。详见[计算和验证](../docs/sharpness.md)。
- 用 `python -m unittest discover -v` 运行[分组](../tests/test_bursts.py)、[预览](../tests/test_previews.py)、[裁切](../tests/test_crops.py)、[区域](../tests/test_regions.py)和[锐度](../tests/test_sharpness.py)测试。
