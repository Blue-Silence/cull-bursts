# AI 选片

从同一组连拍中找出**指定部位细节保留最好**的照片。拍鸟时可以比较眼睛和头部羽毛，拍飞机时可以比较驾驶舱或机身文字。最终由摄影师复核。

[技术设计](design/README.md) · [架构与数据流](design/architecture.md) · [验证记录](design/validation.md) · [开发交接](PROJECT_CONTEXT.md)

## 直接让 Agent 选片

核心接口是本地命令行和 JSON，无需绑定特定的视觉语言模型、厂商或版本。自动分批需要宿主支持创建独立上下文的 Subagent，执行者需要能查看图片、读写任务文件和运行本地命令。以下用 Codex 举例。

打开[选片指令模板](examples/codex_prompts.md)，选择新建、指定参数、续跑、试跑或返工，复制到 Codex 对话框。按默认设置新建任务只需替换照片目录。

选片只用内置终端、文件读写、图片查看和项目已有的 Python 环境（含可选 SAM），主 Agent 另可使用内置调度。按[工具白名单](docs/workflow.md#选片工具白名单)执行，无需授权 MCP、Node.js 或浏览器。首次安装和环境配置请在选片前完成。

主 Agent 按[每 10 个初始组](docs/workflow.md#串行交接与恢复)安排一位新的执行者，依次处理。补切出的子组跟随原组，每个初始组完成即导出。整批共用原来的任务目录和组号。中断后仍用同一任务目录续跑，无需手动划批或传递前一批结果。

也可以直接用 [`$cull-bursts`](.agents/skills/cull-bursts/SKILL.md) 说明拍摄意图。例如拍摄直升机时可以这样说。

> 用 $cull-bursts 处理我指定的这个目录。全机照注意旋翼完整和动态感，比较机身上适合判断清晰度的细节。按最终组保存评分图。

Agent 看过缩略图后会查阅[摄影题材 Spec](spec/README.md)，据此辅助美学评价、锐度选区和补切。用户明确的意图和偏好优先。以[直升机](spec/aviation/helicopter.md)为例，整机构图要看桨尖，常规机身锐度则避开旋转桨叶，沿机身主动寻找徽章、尾标和细字等可比特征。部位和权重随画面决定。首轮逐张审阅和标注后，每个初始组选 1–2 张做[选区自检](spec/general.md#按组自检选区)，发现偏差再核对受影响的帧。

[逐组工作流](docs/workflow.md)把初分、独立缩略图、Agent 补切与美学评分、区域标注、本地主体复核、锐度评分、组内推荐和全尺寸导出串在一起。每发布一个初始组就能查看其全尺寸评分照片。评分图沿用原文件名，例如 `DSC_5513.JPG`，方便与原片匹配。转格式时改变扩展名，同一输出目录重名时仅给冲突副本加后缀，详见[命名规则](docs/sharpness.md#保存评分预览)。评分后若有推荐草稿，Agent 填写理由并立即 `publish`。需要抽查时先 `submit --hold`。返工生成带 `-R1` 等后缀的新目录，保留旧图和后续组号。`finalize` 校验并只汇总最新版本。中断后说“继续处理 `flight.culling`”即可。工具入口为 `python -m tools.workflow --help`。以下独立工具仍可单独使用。

新任务默认在每个最终多张组标记 1 张首选。算上备选累计约 25%，再算次备选累计约 50%，两次均向上取整。可直接说“前两档合计 20%，三档合计 40%”或“只评分”。全部照片照常导出，推荐理由显示在左上角并写入 EXIF 与 XMP。汇总后查看输出根目录的 [`selection_list.txt` 说明](docs/workflow.md#组内推荐)。单张组不推荐。

拿到评分图后，如何在锐度接近的照片里挑选，或多留一张补全细节？参见[摄影师选片经验与建议](docs/culling-tips.md)。

## 选片后复制尼康 NEF

把人工选中的 JPG 单独放进一个文件夹，保留原文件名。在 Windows 上使用 [CopySelectedNEF](tools/CopySelectedNEF/README.md)，指定已选 JPG、全部 NEF 和输出目录，预览匹配后再确认复制。工具只读原片，跳过重名和已有文件，逐张校验新副本。它可以独立运行，无需启动选片任务。

## Windows 全局使用

`$cull-bursts` 可以从照片目录或其他项目调用。仅维护仓库中的 `.agents\skills\cull-bursts`。准备好下文的主环境后，在本机 PowerShell 执行一次：

```powershell
& 'D:\AICulling\ai-culling\tools\install_cull_bursts.ps1'
```

[安装脚本](tools/install_cull_bursts.ps1)在 `$env:USERPROFILE\.agents\skills\cull-bursts` 建立目录联接（Junction），再核对真实目录和项目路径。显示 `Verified` 才表示链接已验证。重复执行会复查正确的链接。遇到同名实体目录、指向其他位置的链接或检测到另一份同名定义时停止，保留现状。无需复制、上传或在每个项目重新安装。

[Codex 的技能发现规则](https://developers.openai.com/codex/skills/)允许从项目和用户目录加载技能，同名条目可能同时出现。在本仓库打开时，两个入口应指向同一份文件。若选择器列出两个入口，选仓库项一次即可。若解析出的 `Repo` 不同，先核对链接和其他项目中的同名定义，避免运行错误的版本。

在其他目录新开 Codex 对话，输入 `使用 $cull-bursts 处理当前目录中的连拍`。也可以先做下面的只读检查，不创建选片任务：

```powershell
$run = Join-Path $env:USERPROFILE '.agents\skills\cull-bursts\scripts\cull.ps1'
$ctx = & $run paths
$ctx
& $run workflow --help
Get-Content -Encoding UTF8 -LiteralPath (Join-Path $ctx.Spec 'README.md')
if ($ctx.SamFilesPresent) { & $run sam workflow submit --help }
```

启动器用真实仓库位置查找 `tools`、`docs`、`spec` 和虚拟环境。工作目录保持不变，照片、清单和任务的相对路径仍以调用目录为准。链接只解决发现问题。当前会话还需能读取仓库、解释器和照片，使用 SAM 时需能读权重，保存进度和导出时需能写对应的父目录。若只打开了只读照片目录，可以把任务与输出指定到有写权限的其他位置。

**迁移到另一台 Windows 电脑。** 把仓库检出到任意目录，按下文重建仓库内 `.venv`。用 SAM 时按[分割环境说明](docs/regions.md#可选分割)重建仓库旁的 `.venv-sam31`，将官方权重放入仓库的 `models\sam3.1_multiplex.pt`。在新仓库中运行 `.\tools\install_cull_bursts.ps1`，再从外部目录执行上述检查。无需迁移旧虚拟环境、目录联接、样本或归档。若在同一机器移动仓库，先核对旧链接目标，仅移除旧联接本身，保留其源目录。

## 第一个工具 · 连拍分组

根据拍摄时间、张数和画面相似度把 JPEG 和 8 位 PNG 分成连拍，生成可编辑的 `burst_list.txt`。默认在本地用经过高斯模糊的小图比较构图，允许轻微位移，尽量减小锐度差异对分组的影响。无需启动 Lightroom。

### 快速开始

在仓库根目录打开 PowerShell。首次在新机器上使用时，先用 Python 3.10 或更高版本创建环境。本机已有可运行的 `.venv`，可以跳过安装。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

本地实拍样本放在仓库旁的 `sample` 目录。使用其他照片时修改 `$photos`。快门间隔与张数上限必填。这里用相邻快门最多相隔 0.5 秒、每组最多 20 张示范。初分组要求相邻帧的全图相似度高于 0.80，减少追拍时因背景移动造成的拆分。后续主体检查仍比较当前子组内所有先前帧。可用 `--min-similarity 0.90` 收紧要求，或用 `--no-similarity` 只按时间和张数分组。

```powershell
$photos = '..\sample'
.\.venv\Scripts\python.exe -m tools.burst_list generate $photos --max-interval 0.5 --max-frames 20 -o ..\sample_demo_groups.txt
```

这 562 张实拍照片按上述参数初分为 63 组。新建完整选片任务时，直接对 `..\sample` 运行 [Workflow](docs/workflow.md) 的 `init` 并指定初分参数，省略 `--list`。任务会自行保存清单。

以下区域与评分示例使用本机归档 `..\archive\2026-12-30` 中最初的 58 组清单，以保持组号、帧号和历史标注对应。核对旧版全图两两比较得到的 152 组时，使用 `.\.venv\Scripts\python.exe -m tools.burst_list check ..\sample --list ..\archive\2026-12-30\sample-lists\burst_list_similarity_080.txt`。使用自己的照片时需替换清单和标注。

支持在同一目录或连拍中混用 `.jpg`、`.jpeg` 和 `.png`，扩展名不分大小写。导出 PNG 时请选择每通道 8 位并保留 EXIF 拍摄时间和亚秒。没有拍摄时间的照片会在清单末尾单列，可手动分组。16 位 PNG 暂不参与评分。输入格式和评分图输出格式独立。

初分后，Agent 查看组内独立缩略图，在值得分别保留的主体、角度或动作变化处补切，只在清单中插入空行。摄影师仍可手工删除空行合并两组，或删除照片行排除该帧。保存清单后用下面的命令核对结果。

```powershell
.\.venv\Scripts\python.exe -m tools.burst_list check $photos --list ..\sample_demo_groups.txt
```

`check` 按修改后的顺序列出各组和缺失文件，不会重排或写入。再次运行 `generate` 会保护已有清单。要尝试另一套参数，用 `-o` 另存。详见[命令和异常处理](docs/burst-list.md)。

## 第二个工具 · 打包独立缩略图

工具按当前清单的顺序读取指定组。ZIP 中每张照片都是一幅独立的 JPEG，长边默认 1536 像素。文件名以组内序号开头，画面没有叠字。`manifest.json` 记录原片相对路径、组内序号、原图和预览尺寸以及 EXIF 方向。

首轮看图时可加 `--aesthetics-template` 生成美学评分表。Agent 根据完整构图、主体姿态和拍摄意图逐张填写 0–100 的分数及一句理由，按原片相对路径保存。详见[首轮美学评分](docs/aesthetics.md)。

在仓库根目录生成上面的 `sample_demo_groups.txt` 后，下面三条命令可以分别使用。

```powershell
$photos = '..\sample'

# 第 1 组的完整预览
.\.venv\Scripts\python.exe -m tools.get_burst_previews $photos --list ..\sample_demo_groups.txt --burst-id 1 -o ..\first.zip

# 第 1 组的第 12、13 张，保留原序号
.\.venv\Scripts\python.exe -m tools.get_burst_previews $photos --list ..\sample_demo_groups.txt --burst-id 1 --start 12 --count 2 --max-side 1536

# 每组一个 ZIP，默认输出到 ..\sample_previews，已有目录时用 -o 指定新目录
.\.venv\Scripts\python.exe -m tools.get_burst_previews $photos --list ..\sample_demo_groups.txt --all -o ..\sample_previews_v2
```

清单改过后可将需要复核的组导出到新 ZIP。预览用于核对主体和定位，检查锐度时仍需读取全分辨率原片。详见[预览参数与索引格式](docs/burst-previews.md)。

## 指定整体区域和重点区域

所有 Agent 必须[逐帧独立标注](docs/workflow.md#逐帧独立标注)。SAM 粗框和采样点、排除线、重点部位等位置都要看对应照片确定。待定位的特征只需在一张主参考帧上独立标注。可复用语义、特征定义、ID 和权重，组内和跨组均禁止套用或推算坐标。

多帧分段默认对稳定可比的细节使用[单参考定位](docs/workflow.md#单参考定位与复核)。首轮提交同名 General、排除区和 `"locate_keys":{"subject":"body"}`（替换为实际主体 ID）。`key_reference` 每段只给一张主体最锐的预览。默认采用它，重要特征遮挡或姿态不合适时 Agent 自行另选。第二轮在实际参考帧标注模板，补权重、`locate_keys.keys` 和 `locate_keys.reference_frame_id`，按原参数重交。两轮复用主体分割。Agent 使用原尺寸预览标注，`reference_review` 时逐项核实实际主参考帧的模板，必要时修正。确认后本地 D 独立定位其他各帧，失败可用靠近主参考一侧、同一特征直接匹配成功的相邻帧重试一次。未解决的项目由 Agent 逐项独立补标或确认不可见，原样重交后再评分。单张及难以稳定比较的特征仍按本帧标注。

评分图左上角会注明主参考文件名。主参考帧的模板为青绿色，粉色标出邻帧重试成功的部位，重试来源也在左上角。全尺寸 EXIF、XMP 和评分 JSON 保留来源，方便复核。

逐组审片推荐[紧凑标注](docs/workflow.md#紧凑标注)。在 `frames` 中按原片相对路径组织 `general`、`key` 和 `exclude`，各帧的序号和预览尺寸由工作流补齐。Agent 仍逐张看图独立确定位置和边界。多边形可直接写 `[x1,y1,x2,y2,x3,y3,...]`。

在[区域请求](examples/region_request.example.json)中，用 `region_type` 区分覆盖主体的 `general` 和需要重点比较的 `key`。同一帧可混用矩形、多边形、[圆、旋转椭圆和圆头线段](docs/regions.md#圆旋转椭圆和圆头线段)。重点部位也参与整体统计，各自蒙版中的重叠像素只计一次。

[多边形示例](examples/polygon_request.example.json)用 `polygon` 圈出机身，用 `holes` 挖去尾桨开口，用 `union` 把起落架的多个形状合成一个部位。不同部位自动取并集。旧矩形请求可直接沿用。

本地模块直接读取全分辨率 JPEG 或 PNG，逐帧提供原始像素和整体、重点锐度蒙版，正常计算无需生成或传输裁切图。在同帧加入 `region_type: "exclude"` 的任意 Direct 形状或并集，可以从 Direct 和 SAM 的所有计分部位统一扣除运动区域。主体补切也使用排除后的 General，美学仍看完整画面。详见[主体与锐度的范围](docs/regions.md#主体与锐度的范围)。

## 第三个工具 · 本地锐度评分

复用标框请求，按清单顺序分别计算整体、重点和各部位的 Tenengrad、拉普拉斯方差与 Reblur 锐度。升级旧环境时先安装新版 `requirements.txt` 中的依赖。下面用归档的 58 组清单中第 1 组的第 13、14 张演示。

```powershell
.\.venv\Scripts\python.exe -m tools.score_sharpness ..\sample --list ..\archive\2026-12-30\sample-lists\burst_list.txt --request ..\archive\2026-12-30\sample_region_previews\region_request_0001.json
```

评分时默认进行[主体相似度检查](docs/sharpness.md#主体相似度与补切)。工具在内存中裁出每张照片的 General 区域，比较轮廓和内部明暗结构。相似度不高于 0.80 时新开子组，分开计算排名和加权特征分。可用 `--min-subject-similarity` 调节或 `--no-subject-split` 关闭。用 `--refined-list` 将补切结果另存为新清单。

默认只向标准输出写 JSON。加 `-o ..\sample_scores\trial.json` 可另存新文件。三项指标均为同一部位内数值越高越锐，量纲不同，分开比较。工具保留各项原始值，另按整组统一的 `key_weights` 计算[加权特征分](docs/sharpness.md#加权特征分与排名)，省略时各重点部位等权。最终取舍由摄影师决定。详见[评分说明和实拍验证](docs/sharpness.md)。

### 汇总最终分组

初分时会在清单旁保留同名的 `.batch.json`，记录 `YYMMDD` 格式的日期和三位随机数。使用独立工具时，在 Agent 复核和主体补切全部结束后，用 [tools.finalize_groups](docs/sharpness.md#最终组名) 一次汇总各组评分报告。工具按最终清单从 `0001` 开始连续编号，加 `--previews` 后，目标目录下每个有评分图的最终组各占一个子目录。目录名、照片左上角、EXIF、XMP 和评分 JSON 使用同一组名，例如 `261230-113-0003`。组内只放评分照片，清单和 JSON 文件留在目标目录顶层。

### 给摄影师保存评分预览

全尺寸 JPEG 和 PNG 评分副本保留相机、镜头、曝光、焦距和拍摄时间等[原片 EXIF](docs/sharpness.md#评分副本的-exif-和-xmp)。原有位置和设备序列号也可能随图保留，分享时请留意。缩略图和裁切图继续不带拍摄 EXIF。

评分时加 `--previews`，每帧默认保存一张按 EXIF 转正的全尺寸 JPEG（质量 100，4:4:4）。如需无损副本，加 `--format png`。整批导出和已有评分补图也支持这个选项。左上角显示整体锐度、重点锐度、加权特征分。若照片根目录有匹配的 `aesthetics.json`，或用 `--aesthetics` 指定了评分表，再加一行紫色美学评分。每行都有独立数值和名次。图上保留完整背景、选区轮廓、各部位 Tenengrad 及同部位排名。副本的 EXIF 评论按行显示美学分、组内名次和理由、锐度汇总及组号。Honeyview 5.38 按 `Tab` 即可查看。完整评分 JSON [内嵌在 XMP](docs/sharpness.md#评分副本的-exif-和-xmp)，可用 `python -m tools.read_score_metadata <评分图路径>` 读取。可指定新目录直接看图，或指定 ZIP 打包。已有评分 JSON 也能[直接补图](docs/sharpness.md#保存评分预览)。

```powershell
.\.venv\Scripts\python.exe -m tools.score_sharpness ..\sample --list ..\archive\2026-12-30\sample-lists\burst_list.txt --request ..\archive\2026-12-30\sample_region_previews\region_request_5513_5514.json --previews ..\sample_score_photos\review
```

### 可选抽查 · 标框位置

查看标有蓝色整体框和橙色重点框的缩略图。该步骤不生成原始像素裁切。

```powershell
.\.venv\Scripts\python.exe -m tools.get_region_previews ..\sample --list ..\archive\2026-12-30\sample-lists\burst_list.txt --request .\examples\region_request.example.json -o ..\region_check.zip
```

### 可选抽查 · 原始像素

在[请求文件](examples/crop_request.example.json)中逐帧指定一个或多个区域。工具从全分辨率 JPEG 读取这些区域，在一张透明 PNG 中保留各部位的原始像素和相对位置。每帧一张 PNG，按组写入 ZIP。可在缩略图或原片坐标中给出各类 Direct 形状，也可按归一化中心和原图尺寸指定矩形。

```powershell
.\.venv\Scripts\python.exe -m tools.get_burst_crops ..\sample --list ..\archive\2026-12-30\sample-lists\burst_list.txt --request .\examples\crop_request.example.json -o ..\sample_crops\example.zip
```

把相同部位在不同帧中的 `region_id` 设为相同值。索引会保存每个区域的原图坐标和裁切图内坐标。详见[标框方法与输出说明](docs/burst-crops.md)。

## 开发路线

第一阶段直接使用全分辨率 JPEG 或 8 位 PNG。按快门间隔和张数切分连拍，查看缩略图检查主体，再在各帧对应的区域比较原始像素和局部锐度。推荐结果单独保存。

第二阶段接入 RAW → JPEG，复用第一阶段的选片工具。Lightroom Classic 导出、MCP 调用和结果回写方式待讨论。

逐组任务、断点续跑和最终评分图导出已通过实拍验证。下一步用更多连拍和盲测检验指标与人工判断的一致性。

[可选的 SAM 3.1 本地分割](docs/regions.md#可选分割)已接入逐组流程。[直升机示例](examples/sam31_exclude.example.json)在同一次标注中给出类别词 `helicopter`、整机粗框、主尾桨排除多边形和四处可比细节。Agent 逐张独立判断，也可以[只给粗框](examples/sam31_request.example.json)、指定前背景点或全程使用 Direct。以下命令可在不安装模型时检查提示和裁切范围。

```powershell
.\.venv\Scripts\python.exe -m tools.segment_regions ..\sample --list ..\archive\2026-12-30\sample-lists\burst_list.txt --request .\examples\sam31_exclude.example.json --plan
```

分割在独立环境运行一次。生成的本地蒙版 ZIP 可作为评分、预览和裁切工具的 `--request` 输入。只使用 Direct 时沿用原有命令和环境。

## 测试

在仓库根目录运行 `.\.venv\Scripts\python.exe -m unittest discover -v`。测试在临时目录生成带 EXIF 的 JPEG 和 PNG，不需要实拍素材。

## 项目资料

- [题材索引与维护约定](spec/README.md) · 新增题材或更新摄影经验通常只需维护 `spec/`
- [SAM 3.1 输入方案与多边形预处理实验](docs/sam31-input.md)
- [分组规则及手工编辑](docs/burst-list.md)
- [示例清单](examples/burst_list.example.txt)
- [工具开发顺序](tools/README.md)
- [模块设计与决策记录](design/README.md) · 分组、蒙版、定位、评分、断点恢复和导出
- [开发进度与待讨论问题](PROJECT_CONTEXT.md)

实拍照片、预览缓存和个人选片结果放在仓库外。
