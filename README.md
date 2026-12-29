# AI 选片

从同一组连拍中找出**指定部位细节保留最好**的照片。拍鸟时可以比较眼睛和头部羽毛，拍飞机时可以比较驾驶舱或机身文字。最终由摄影师复核。

## 第一个工具 · 连拍分组

用拍摄时间把一批 JPEG 分成连拍，生成可编辑的 `burst_list.txt`。读取文件头即可完成分组，不解码照片像素，也不调用 Lightroom。现阶段只处理 JPG 和 JPEG。

### 快速开始

在仓库根目录打开 PowerShell。首次在新机器上使用时，先用 Python 3.10 或更高版本创建环境。本机已有可运行的 `.venv`，可以跳过安装。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

本地实拍样本放在仓库旁的 `sample` 目录。使用其他照片时修改 `$photos`。两个分组参数都要指定。这里用相邻快门最多相隔 0.5 秒、每组最多 20 张示范。

```powershell
$photos = '..\sample'
.\.venv\Scripts\python.exe -m tools.burst_list generate $photos --max-interval 0.5 --max-frames 20
```

打开照片目录里的 `burst_list.txt`。如果连拍中途换了主体，在新主体第一张之前插入空行。删除空行可合并两组，删除照片行可将该帧排除在本轮选片之外。保存清单后用下面的命令核对结果。

```powershell
.\.venv\Scripts\python.exe -m tools.burst_list check $photos
```

`check` 按修改后的顺序列出各组和缺失文件，不会重排或写入。再次运行 `generate` 会保护已有清单。要尝试另一套参数，用 `-o` 另存。详见[命令和异常处理](docs/burst-list.md)。

## 开发路线

第一阶段直接使用全分辨率 JPEG。按快门间隔和张数切分连拍，查看缩略图检查主体，再在各帧对应的区域比较原始像素和局部锐度。推荐结果单独保存。

第二阶段接入 RAW → JPEG，复用第一阶段的选片工具。Lightroom Classic 导出、MCP 调用和结果回写方式待讨论。

已完成连拍分组和手改清单检查。下一个计划是按清单生成带编号的缩略图拼图。

## 测试

在仓库根目录运行 `.\.venv\Scripts\python.exe -m unittest discover -v`。测试在临时目录生成 JPEG 和 EXIF，不需要实拍素材。

## 项目资料

- [分组规则及手工编辑](docs/burst-list.md)
- [示例清单](examples/burst_list.example.txt)
- [工具开发顺序](tools/README.md)
- [设计决定、进度与待讨论问题](PROJECT_CONTEXT.md)

实拍照片、预览缓存和个人选片结果放在仓库外。
