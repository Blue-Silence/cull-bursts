---
name: cull-bursts
description: 用 AI 选片项目逐组审阅本地 JPEG 或 8 位 PNG 连拍，按拍摄意图补切、评构图、标注主体和重点部位，调用本地锐度评分并导出分组评分图。用户要求执行选片、处理指定批次、续跑选片任务或修正已交组时使用。仅讨论算法、开发工具或比较聊天中几张图片时无需启动任务。
---

# 按拍摄意图逐组审片

先确认用户授权的范围。只读原片，标注、蒙版和评分图留在本地。不要把整张原片或整批裁切发给视觉语言模型。只要求安装、检查环境或讨论开发时，不运行 `init`、`next`、`submit` 或实际推理。

## 强制逐帧独立标注

所有 Agent 均须遵守，包括首次选片、续跑、复核和返工。

- **凡由 Agent 指定的位置和边界，必须打开目标帧，依据该帧可见内容独立确定。** 包括 SAM 粗框、采样点、裁切框、Direct 主体和重点区域、孔洞、排除区以及 D 失败后的补标。主参考帧也必须独立看图标注。按组抽查不能替代逐帧判断。
- **组内、跨段和跨组均禁止从其他帧复制、预测或批量生成坐标。** 不得自行或借助脚本用平移、缩放、旋转、仿射变换、插值等方式推算，也不得先套框再抽查。可复用语义、特征定义、区域 ID 和权重。允许把同一张图的显示坐标换算回其 `preview_size`。
- 跨帧定位只交给项目工作流的本地算法 D。符合条件的非参考帧 Key 留给 D，不预填猜测值。D 失败直接由 Agent 逐项看本帧重标，禁止另用匹配、跟踪或校准方案。目标帧打不开时先解决读图问题，不得猜测或标为不可见。

## 在任意 Windows 工作目录定位项目

用本次加载的 `SKILL.md` 所在目录作为 `$skillDir`。下面示范用户级入口。若加载的是仓库版，直接用其所在目录的绝对路径。不要从当前照片目录向上猜仓库位置。若两处都出现，核对 `paths` 的 `Repo`，同一仓库只执行一次。指向不同仓库时优先用户明确指定的版本，无法判断时先确认。

```powershell
$skillDir = Join-Path $env:USERPROFILE '.agents\skills\cull-bursts'
$run = Join-Path $skillDir 'scripts\cull.ps1'
$ctx = & $run paths
$ctx
& $run workflow --help
```

启动器先解析目录链接，从真实仓库定位工具和两个 Python 环境。它不改变当前目录。每个新终端重新设置 `$run`、`$ctx` 和任务变量。所有用户路径相对最初工作目录解析，传给后续命令时优先用绝对路径。下文所有 `docs/`、`examples/` 相对于 `$ctx.Repo`，摄影规范从 `$ctx.Spec` 读取。例如 `Get-Content -Encoding UTF8 -LiteralPath (Join-Path $ctx.Repo 'docs\workflow.md')`。文档中的 `python -m tools.工具名` 对应 `& $run 工具名`，检查命令退出码后再继续。

核对解释器、项目、规范、照片和已有任务可读，任务及评分目录的父目录可写。全局链接不授予其他目录权限。若受限，告知具体路径和需要的权限，不在原片目录中改写文件。SAM 可选，`SamFilesPresent` 只表示找到了环境和权重。

## 开始或接手

- 已有任务时先看 `status`。根据用户给的路径、原片目录和拍摄意图定位任务。多个候选仍无法区分时再询问。不要为了恢复任务重新初分。
- 新任务将任务目录和评分目录建在原片目录旁，使用未占用的名称。把用户的拍摄意图和重点写进 `--intent`，未指定时按画面判断。采用用户指定的初分参数，缺省时说明先用 0.5 秒、20 张，保留两次相似度检查。初分仅比较相邻帧的全图，留意追拍中逐渐变化的姿态与构图。主体补切仍与当前子组每一帧比较。全新任务先检查原片目录是否有自动导入的 `aesthetics.json`，避免沿用用户不想保留的旧评分。用户指定了清单时用 `--list 清单路径` 替换两个初分参数。需要时加 `--aesthetics 已有评分文件`。示例中的路径和意图按实际任务替换。

```powershell
$photos = 'D:\Photos\flight'
$task = 'D:\Photos\flight.culling'
$output = 'D:\Photos\flight_review'
& $run workflow init $photos --task $task -o $output --max-interval 0.5 --max-frames 20 --intent '全机照，兼顾动态感、完整性和机身上可辨认的细节'
& $run workflow status $task
& $run workflow next $task
```

`review` 时逐组循环，`pending` 时先处理 `pending_group`，`ready` 时汇总已导出的照片，`complete` 时核对已有结果。`notes_count` 非零时查看任务 `task.json` 中的 `notes`，关注缺失时间、同刻快门等异常。用户只要部分组时按约定范围停止并报告进度。

## 识别题材后主动查阅 Spec

- 看过当组独立缩略图后，在补切、给美学分和选区之前，先识别主角和拍摄意图。用 `Join-Path $ctx.Spec 'README.md'` 定位并打开索引，按索引从 `general.md` 读到适用的大类通则和具体题材。读取文档内容，不能仅凭文件名或示例决定选区。
- 同批已读且未变的内容可以复用。混合题材按主次参考相关路径，题材变化时补读，意图变化时重新判断。没有对应专篇就用已有层级自主判断。续跑或返工时也核对相关 Spec，特别注意已准备但尚未发布的旧标注。
- 用户明确的拍摄意图和偏好优先。按实际画面运用建议，主动发现未列出的特征，不设数量或固定权重。摄影经验及例外维护在 `spec/`，工具支持范围以区域定义（`docs/regions.md#主体与锐度的范围`）为准。

## 每组照此顺序处理

1. 运行 `next`，读取 `intent`。逐张打开返回的 `parts[].frames[].preview`，照片多时分批查看，保留相邻帧顺序。按上节查阅适用 Spec，核对已有工作稿。不能根据文件名、相机参数或之前一组的构图猜测。
2. 同组只保留一张是否会漏掉值得单独保留的主体、视角、动作或场景？需要补切时，仅在 `list` 指向的当组 `burst_list.txt` 插入空行。随后**重跑 `next`**，按新的 `parts` 取 `burst_id` 和从 1 开始的 `frame_id`。不要重命名缩略图、合并不同初始组、移动或删帧。
3. 先填 `aesthetics` 指向的 `aesthetics.json`。保留每行 `source`，逐张给出 `aesthetic_score`（0–100）和一句具体的 `aesthetic_reason`。按意图评价完整画面，包括不参与锐度计算的元素。同批使用一致的美学尺度（`docs/aesthetics.md`），独立于锐度和组内排名，不强制选出满分。已有人工判断优先保留。确实无法判断时填 `null` 并解释原因。
4. 为每个 `part` 在返回的 `request` 路径写一份 UTF-8 区域 JSON，覆盖每一帧。使用 `next` 返回的 `source` 和 `preview_size`，以转正缩略图左上角为原点。保持比较的物理部位和取样标准一致，不要逐帧挑纹理最强的不同位置。
5. 提交前按 `spec/general.md` 的「按组自检选区」和对应题材 Spec 自检一次。每个初始组复用首轮缩略图，稳定时查 1 张代表帧，有明显变化再查 1 张风险帧。看有无漏选特征、混入背景或误删固定结构。画框时核对主参考帧是否圈全图案和边缘，避免错误影响全段。每张仍需看图、评美学、确定主体和排除区。
6. 以初始组号 `group` 提交本组所有段。需要发布前抽查时加 `--hold`。核对分段数、缺失值、排名和组名，发布成功后继续 `next`。不要求用户代填 JSON 或逐组确认。

## 选区与权重

以下仅为单帧格式示例。实际坐标、部位和权重由当前照片和拍摄意图决定。

```json
{
  "burst_id": 1,
  "key_weights": {"cockpit": 3, "number": 2},
  "regions": [
    {"frame_id": 1, "source": "A.JPG", "region_id": "body", "region_type": "general", "preview_size": [1536, 1024], "polygon": [[210,490],[420,340],[1190,300],[980,560],[380,640]]},
    {"frame_id": 1, "source": "A.JPG", "region_id": "cockpit", "region_type": "key", "preview_size": [1536, 1024], "box": [385,405,520,500]},
    {"frame_id": 1, "source": "A.JPG", "region_id": "number", "region_type": "key", "preview_size": [1536, 1024], "box": [670,412,750,460]}
  ]
}
```

- 区分完整主体与实际测锐度的部位。按 Spec 在同一次标注中写 General、Key 和需要的排除区。主体补切比较扣除后的显式 General，整体锐度还会并入扣除后的 Key。美学始终看完整画面。
- 从主体各处主动寻找值得比较的 Key，兼顾拍摄价值、细节敏感性、跨帧可比性和空间分布。不要为省事遗漏有价值的特征。相同部位跨帧复用 `region_id`，同帧 ID 唯一。按实际意图在每段评分前定一份覆盖所有 Key ID 的 `key_weights`。不可见的部位如实留缺，缺少正权重部位时加权分为空。没有合适的重点时只填 General，省略权重。
- Direct 可用整数 `box`（左上含、右下不含）、`polygon`、多边形 `holes` 或 `union` 形状列表。结合 `docs/regions.md`，必要时查 `docs/burst-crops.md`。主体补切依赖 General，`missing_general` 表示该段跳过了这次检查。
- 对易命名且轮廓复杂的主体，优先尝试 `"sam31":{"text":"类别词","box":[左,上,右,下]}`。文字用简短明确的类别名，粗框覆盖目标，用于裁切和选择实例。仍可单独用粗框，或用 `points` 前背景点配 `crop_box` 区分相邻目标。逐张独立指定提示，选片时必须省略 `track_to`。参见实拍请求（`examples/sam31_exclude.example.json`），按当前照片和分段清单重新定位。
- 独立运动、刻意模糊或干扰区域可在同帧追加 `"region_type":"exclude"` 的 Direct 矩形、多边形或并集。给它独立 ID，沿用本帧坐标，不配权重。它统一从所有 General 和 Key 扣除，无需为排除再调模型。远离主体可粗画，交叠处顺着可见边缘加点，分段绕开应保留的结构。不要用零权重或 SAM 负点替代明确排除。
- SAM 默认填补小孔并对较大蒙版轻微外扩。需要保留细小开孔时可在 `sam31` 内设置 `fill_hole_area: 0`，背景贴近且干扰锐度时可设置 `dilate_px: 0`。同组同部位保持一致。只在本机环境和权重可用时使用。若用户指定必须用 SAM 而运行失败，保留草稿并说明原因。其他场景可改用 Direct 并说明。不要自动下载权重。

## 单参考定位与复核

- 同一主体连续可见、至少 2 帧且有稳定特征的分段，默认用 D。Agent 在看过本段所有照片后，选一张主体清晰、关键图案可见、姿态有代表性的主参考帧。条件相近时优先靠近中间，允许选任意一帧。不要固定帧号或预先按锐度排名选帧。
- 每帧独立标注同名 General（SAM 或 Direct）及排除区。仅在主参考帧标好待定位的 Direct Key 矩形或多边形，带实际 `preview_size`。在草稿顶层加入 `"locate_keys":{"subject":"body","keys":["badge","number"],"reference_frame_id":2}`。将示例换为实际 ID 和本轮 `next` 给出的段内帧号（从 1 开始）。已手标的同帧 Key 优先。易遮挡或难以稳定对应的特征不列入 `keys`，逐帧独立判断。单张或无可靠主体轴时照常逐张标注。
- D 先从主参考独立定位每个缺项。失败时本地只用靠近主参考一侧的相邻帧重试一次，且该帧同一特征必须直接匹配成功。Agent 无需提供相邻帧坐标。查看评分图左上角的主参考文件名，粉色框对应邻帧重试，具体来源见 `frames[].key_location.via`。按组抽查时优先检查重复图案、细小文字和重试位置。
- `submit` 返回 `state: key_review` 时，本组尚未评分。Agent 逐项打开 `key_reviews` 中的 `review[].preview`，独立定位失败的特征。只在各自的 `review_file` 原条目里补 `box`、`polygon` 或 `union`，确实不可见才填 `"absent":true`。保持条目顺序及标识，无需让用户处理。原样重跑同一条 `submit`，保留原参数和草稿，复用蒙版及已定位特征。中途恢复时对已有草稿重新提交即可查看剩余项。详见 `docs/workflow.md` 的「单参考定位与复核」。

## 提交、抽查和交付

- 旧稿疑似套框或提交提示跨组偏移时，逐张打开本段受影响的照片，独立重标相关部位。只有逐帧确认原框准确时才可用 `--confirm-keys` 确认误报。该参数不能跳过 D 复核。
- 普通组执行 `& $run workflow submit $task --group 1`。常规自检无需额外生成检查图或重复运行 SAM。把 `1` 替换为初始 `group`。默认即刻导出。核对 `exported` 和 `output` 下对应目录。用户可在余下组处理时查看照片。`--check` 只额外生成检查图，不暂停发布。
- 首组、复杂轮廓或多主体场景，先执行 `submit $task --group 1 --hold`。当组有 `sam31` 提示时可用 `& $run sam workflow submit $task --group 1 --checkpoint $ctx.Checkpoint --hold`。从 `prepared` 下 `reports[].checks` 按 `source` 对照本组抽查帧的实际蒙版，优先核实交叠边界、漏选和误删，核对 `exclusion_ids`、`empty_regions` 和补切结果。若仅排除线有误，可复制待发布蒙版 ZIP，在副本 `regions.json` 修正 Direct 项，用 `--request` 重交各段，保留原快照。续跑可读 `prepared/check_XXXX/manifest.json`。独立分割和裁切命令用 `next` 的 `reviewed_list` 作为 `--list`。只有怀疑评分依据时才按 `docs/burst-crops.md` 抽查个别原尺寸局部。
- `pending` 时检查 `pending_group` 及待发布版本。抽查通过或排除导出故障后，用 `& $run workflow publish $task --group 1` 发布，无需再分割和算分。若确需改选区或评分，修正工作稿后重交该组。成功发布前不跳到下一组。
- 修正已发布组时，含任务完成后，先 `next $task --group N`，再用 `submit $task --group N --replace`，需要抽查仍加 `--hold`。补切后重跑 `next`，使用本次返回的分段编号和帧号。外部请求从 `accepted_requests` 查旧版，按需修改副本再传 `--request`。返工保留基础组号与原分界，生成 `-R1` 或 `-R2-01` 等新目录。保留历史，勿直接改快照或进度，勿重交其他组。
- 仅当 `ready` 时运行 `& $run workflow finalize $task` 校验和汇总。按最新 `final_groups.json` 中的完整 `group_name` 统计有效组和张数，避免把旧目录算进去。按 `manifest_*.json` 的 `source` 和 `preview` 核对评分图。EXIF 评论用于查看摘要，核对单张完整评分可用 `& $run read_score_metadata <评分图路径>` 读取内嵌 XMP。全尺寸评分图沿用原文件名，转格式时改扩展名，同目录重名时工具会加后缀，交付时提示这些例外。不要改名或根据文件名前缀推断帧号。报告任务路径、评分目录、完成张数、有效组数和缺失项。未完成时说明下一组或待发布组及阻碍。更多边界见 `docs/workflow.md`。

比较时以最终组内 Tenengrad 为主，拉普拉斯方差辅助。Reblur 只作实验记录，不参与排名，也不用来打破平局。单张组的加权 100 只表示组内相对值，跨组不可比较。美学独立解释。除非用户另有要求，交给摄影师复核，不做淘汰、写回原片或 Lightroom 操作。
