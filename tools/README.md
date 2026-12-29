# 工具开发顺序

| 工具 | 输入 | 预期输出 | 状态 |
| --- | --- | --- | --- |
| [连拍分组](burst_list.py) | JPEG、最大相邻间隔、每组张数上限 | 可编辑的 `burst_list.txt` | 已实现生成与检查 |
| [独立缩略图](get_burst_previews.py) | 修订后的清单、照片根目录、组号或全部组 | 每组一个 ZIP，内含独立 JPEG 和索引 | 已实现单组、分批和全部组 |
| 原始像素裁切 | 一组照片及各帧的对应区域 | 全分辨率局部对照 | 待开发 |
| 局部锐度分析 | 各帧的对应区域 | 分区域锐度数据 | 待开发 |
| 推荐导出 | 经复核的推荐 | 独立的 `selection_list.txt` | 待开发 |

所有后续工具均应遵循[清单规则](../docs/burst-list.md)，尊重人工修改，不自动覆盖清单和原片。

## 开发入口

- 在仓库根目录用 `python -m tools.burst_list --help` 查看命令。使用示例见[项目首页](../README.md)。
- [拍摄时间与分组](../ai_culling/bursts.py) 中的 `scan_jpegs` 只用于首次分组。
- 浏览、分析和导出应调用 [`read_bursts`](../ai_culling/manifest.py)，返回按清单顺序排列的分组，每组为相对路径字符串列表。用照片根目录解析路径，不能用清单所在目录代替。
- [`get_burst_previews`](../ai_culling/previews.py) 按需逐张返回预览字节和元数据，可供后续接口直接使用。命令行打包调用同一实现。详见[预览说明](../docs/burst-previews.md)。
- 用 `python -m unittest discover -v` 运行[分组](../tests/test_bursts.py)和[预览](../tests/test_previews.py)测试。
