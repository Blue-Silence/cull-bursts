# 让 GPT 逐组完成选片

直接在 Codex 对话框中操作时，可复制[选片指令模板](../examples/codex_prompts.md)。新建任务填写照片目录，续跑和返工填写 `.culling` 任务目录。

已有手工分组清单时，可以这样让 [cull-bursts](../.agents/skills/cull-bursts/SKILL.md) 新建任务。

> 用 $cull-bursts 为 `D:\Photos\flight` 新建任务，沿用 `D:\Photos\burst_list.txt` 的初始分组。全机照要注意桨尖是否完整，重点比较能识别机身身份的细节。按最终组导出评分照片。

GPT 负责看独立缩略图、补切、写美学分和选区。命令行只执行本地处理，不调用云端 API。原片保持只读。Direct 模式使用项目现有依赖。每个初始组提交成功就能在目标目录下查看该组的全分辨率评分照片。处理后续组时，已发布的照片可以继续打开和比较。

在仓库外用[用户级入口](../README.md#windows-全局使用)运行时，用 `& $run workflow` 代替下文的 `& $py -X utf8 -m tools.workflow`，SAM 提交用 `& $run sam workflow` 和 `--checkpoint $ctx.Checkpoint`。示例中的相对路径需换成调用目录下的实际路径或绝对路径。

评分图按[原文件名](sharpness.md#保存评分预览)导出，返工沿用相同规则。帧号留在清单和 XMP 中。校验旧任务时，对没有 `filename_mode` 的历史图片清单仍检查带帧号的文件名，避免续跑或返工时改名、重绘。

## 新建任务

以下命令在仓库根目录的 PowerShell 中运行。将路径换成自己的目录，同一任务只需初始化一次。任务目录和输出目录应为两个互不包含的新目录，建议放在原片目录旁，避免日后递归扫描到预览和结果。

```powershell
$py = '.\.venv\Scripts\python.exe'
$photos = '..\flight'
$task = '..\flight.culling'
$out = '..\flight_score_photos'
& $py -X utf8 -m tools.workflow init $photos --task $task -o $out --intent '关注驾驶舱和机身编号' --max-interval 0.5 --max-frames 20
```

- 自动初分需要快门间隔和张数上限。`-r` 包含子目录。全画面和主体两次相似度检查均默认开启，阈值各为 0.80。初分只比较相邻帧的全图，主体补切仍比较当前子组内所有先前帧。已有清单沿用原分界。分别用 `--min-similarity`、`--min-subject-similarity` 调节，或用 `--no-similarity`、`--no-subject-split` 关闭。
- 有手工清单时将初分参数替换为 `--list 路径`。保留原顺序、重复项、已有分界以及清单旁的批次号。缺少批次号时新建一个。导入清单只跳过初分，主体补切仍可用。
- 默认读取照片根目录下的 `aesthetics.json`（如有），也可以 `--aesthetics 路径` 指定一份旧表。按原片相对路径带入匹配的行。已有表和清单都不会被修改。
- `--preview-side` 只设置供 GPT 看图的缩略图长边，默认 1536。最终图默认 JPEG 质量 100、4:4:4。可用 `--format png` 无损输出。最终图保留原片转正后的尺寸。

## 审阅与提交

```powershell
& $py -X utf8 -m tools.workflow status $task
& $py -X utf8 -m tools.workflow next $task
```

命令成功时标准输出为 JSON。状态为 `review` 时继续审阅，`pending` 时处理待发布快照，`ready` 时所有照片已导出，`complete` 表示最新清单也已汇总。`next` 仅准备当组，可重复运行。任务中途停止后，从 `status`、`next` 恢复即可。扫描异常保存在任务 `task.json` 的 `notes` 中。

| `next` 字段 | 操作 |
| --- | --- |
| `group` | 初始组号。提交或修正始终传给 `--group` |
| `list` | 当组可编辑清单，仅允许插入空行。补切后再运行一次 `next` |
| `aesthetics` | [美学表](aesthetics.md)路径。为每个源文件填写 0–100 分及一句理由。缺失可保留 `null` |
| `parts[].request` | 为该段新建一份[区域 JSON](regions.md)，沿用 `burst_id`、`regions` 和 `key_weights` |
| `parts[].frames[]` | 逐张看 `preview`。用本段 `frame_id`、原片 `source` 和转正后的 `preview_size` 标注，所有帧均须覆盖。工作流强制要求每个区域带 `source` |
| `reviewed_list` | 截至当组的全局分段清单，供独立预览、分割和裁切命令的 `--list` 读取，由 `next` 刷新 |

### 从看图到标注

1. 逐张看独立缩略图，辨认主角和拍摄意图。补切和评分前，按[题材索引](../spec/README.md)主动读取通用原则、大类通则及适用的专篇。同批复用已读内容，题材变化时补读。没有专篇时使用已有层级和画面证据。用户指定的意图和偏好始终优先。
2. 结合完整画面判断哪些变化值得独立保留，按需插入分界，重跑 `next`。再按[美学评分](aesthetics.md)记录画面优缺点。运动、背景和虚化即使不适合测锐度也会影响美学评价。
3. 区分完整主体与适合测量的像素。沿主体寻找有拍摄价值、能反映失焦、跨帧稳定且分布合理的细节，按段决定部位与权重。不限于 Spec 所列特征。同一轮按需在 `regions` 中加入 Direct 的 `region_type: "exclude"`。排除区对该帧所有 General 和 Key 生效，主体补切只取扣除后的 General。无需为运动部件单独推理。
4. 提交前按[通用自检](../spec/general.md#按组自检选区)和相应题材规范，每个初始组在已看过的缩略图中选 1 张代表帧，有明显变化再选 1 张风险帧。核对有无漏选、背景混入或固定结构误删。发现异常才扩大到相关帧。首轮逐张审阅和标注不变。
5. 对复杂分割、遮挡及旧标注用 `submit --hold` 审核。对照同一批抽查帧检查实际选区及主体补切原因，必要时修改草稿重交。续跑遇到已准备的旧版本，先核对它是否符合当前意图，再决定发布或修订。

Spec 由 GPT 在审片时读取，命令行不解析 Markdown。已有请求、蒙版和评分不会因 Spec 更新而改变。排除区可与 Direct 或 SAM 混用，详见[主体与锐度的范围](regions.md#主体与锐度的范围)。

例如初始第 1 组的 A、B、C 被 GPT 补切成 A 和 B、C。两份请求的 `burst_id` 分别为 1 和 2，B 在第二份请求的 `frame_id` 为 1。两份请求一起用 `--group 1` 提交。下一初始组仍用 `--group 2`，其首段 `burst_id` 为 3。即使 B、C 在本地又被主体相似度拆开，也不会改变第 3 份请求的编号。

```powershell
& $py -X utf8 -m tools.workflow submit $task --group 1
```

默认读取各段 `request` 位置的 JSON，也能用 `--request 路径1 路径2` 按分段顺序传入已有 JSON 或蒙版 ZIP。Direct 形状直接在本地评分。含 `sam31` 提示时，使用有 [SAM 3.1 环境](regions.md#可选分割)的 Python 并传 `--checkpoint` 或设置 `SAM31_CHECKPOINT`。易命名的复杂主体可用[类别文字和整机粗框](../examples/sam31_exclude.example.json)。逐张指定，也可仅给框或前背景点，按需调整 `crop_box`。同名部位复用 `region_id`，常规选片不填 `track_to`。模型只在同一个 `Workflow` 实例内按权重路径复用，每个提示都新建并释放推理状态。也可以在独立环境用 `tools.segment_regions` 和上面的 `reviewed_list` 生成 ZIP，再交给主环境提交。返回的 `reports` 含主体补切结果、锐度、加权分、美学分与排名。使用排除区时核对 `exclusion_ids` 和 `empty_regions`。若仅需修正排除边界，可在待发布蒙版 ZIP 的副本中修订 `regions.json`，用 `--request` 重交，保留原快照并复用模型结果。可选 `--check` 的检查图路径相对返回的 `accepted` 目录，长边上限 1024，不含最终组名、EXIF 和 XMP。

### 首尾定位与复核

同一主体连续可见的分段，GPT 默认采用 D 做局部定位。每段至少三帧，每帧都给出同名 General 和必要的排除区。先在该段的首尾缩略图上核对相同特征，特别是小字、尾标与相邻舷窗。两端若同向偏移，即使模板匹配一致，也可能整段选错。不要用跨组外推得到的坐标代替首尾核对。

在 `workflow submit` 的 JSON 草稿顶层声明要补齐的 ID，例如 `"locate_keys":{"subject":"body","keys":["badge"]}`。这是工作流专用字段。下面的例子中第 2 帧只需要给出主体。已有的中间帧 Key 优先，未列出的 ID 不会补齐。

```json
{
  "burst_id": 1,
  "locate_keys": {"subject": "body", "keys": ["badge"]},
  "key_weights": {"badge": 1},
  "regions": [
    {"frame_id": 1, "source": "A.JPG", "region_id": "body", "region_type": "general", "preview_size": [1536,1024], "sam31": {"text": "helicopter", "box": [100,210,1420,840]}},
    {"frame_id": 1, "source": "A.JPG", "region_id": "badge", "region_type": "key", "preview_size": [1536,1024], "box": [900,530,933,563]},
    {"frame_id": 2, "source": "B.JPG", "region_id": "body", "region_type": "general", "preview_size": [1536,1024], "sam31": {"text": "helicopter", "box": [120,200,1440,830]}},
    {"frame_id": 3, "source": "C.JPG", "region_id": "body", "region_type": "general", "preview_size": [1536,1024], "sam31": {"text": "helicopter", "box": [110,220,1430,850]}},
    {"frame_id": 3, "source": "C.JPG", "region_id": "badge", "region_type": "key", "preview_size": [1536,1024], "box": [909,543,942,576]}
  ]
}
```

- `subject` 指定 SAM 蒙版或带 `preview_size` 的 Direct General。两端的 Key 须为同类型 Direct 矩形或多边形，带真实缩略图尺寸，外接宽高至少 7 px，完整位于画内。中间帧可手动指定。对于只出现几帧、已知中途不可见或不适合匹配的特征，逐张标注并从 `keys` 列表移除。保留原来的权重、并集、挖孔、排除区和单独使用 SAM 的 Key。
- D 用主体蒙版分位中心和内部像素的主轴估计位移及转动。排除线不影响位置估计。首尾模板各在估计角的 ±3° 内试 5 个方向，搜索中心横纵各可移动 24 个缩略图像素。每个部位逐帧独立匹配。矩形宽高在首尾间插值，多边形和孔洞随较近一端的模板一起变换。只有可靠的位置才交给全分辨率评分。
- 若出现弱匹配、多峰、贴边、两端位置不一致或主体轴不明确，`submit` 正常返回 JSON，`state` 为 `key_review`。这次提交不会评分、创建待发布版本或发布任何一段。查看 `key_reviews[].review` 的照片、特征、原因和 `preview`。GPT 直接看图复核，不走 A 或其他校准工具。
- 每个 `review_file` 是只含失败项的 JSON 数组。保留条目顺序、`source`、`frame_id`、`region_id`、`preview_size`，直接在对应条目增加 `"box":[923,522,956,555]`、`polygon`（可带 `holes`）或 `union`。确认该处不可见时增加 `"absent":true`，如实保留缺项。空条目继续等待复核，删除条目不能跳过复核。
- 只改复核文件，原样再次执行 `submit`（保留 `--checkpoint`、`--hold`、`--replace` 等）。同一草稿、分段与权重的蒙版及定位结果保存在 `work` 下的 `keys_...` 目录。部分填完也可以重交查看剩余项。`key_review` 是本次提交的返回值，进度仍停在原处，重启后可用相同提交找回复核路径。更改首尾标注、补切或更换模型后应按新结果复核。
- 通过后，`reports[].key_location` 记录自动定位和复核数量，快照中保存 `key_matches_XXXX.json` 及完整区域请求。无 `locate_keys` 的草稿与已有蒙版 ZIP 沿用显式标注，原有留空含义不变。独立工具使用解析后的完整请求或蒙版包。

### 校准转移的重点区域

本节仅适用于没有声明 `locate_keys` 的既有逐帧草稿。D 请求不进行跨组仿射预检，`--confirm-keys` 无法跳过 D 的复核。

同一主体经变焦、转向后，整体几何变换有时只能对准机身中段。先在当前段选一张代表帧核实每个小特征。沿用的框如果从第一张就有偏差，需要先修正参考帧，或找另一张已对准且显示同一物理部位的照片。工具只读取已有缩略图，按 `source` 查图，参考帧号使用参考请求的段内 `frame_id`。

```powershell
# 用 next 返回的本段 request 路径，示例参考帧为第 3 帧
$request = Join-Path $task 'work\0001\regions_0001.json'
$aligned = Join-Path $task 'work\0001\aligned_0001.json'
& $py -X utf8 -m tools.align_keys $request --frame 3 --keys badge registration -o $aligned
# 核对新草稿后再提交。多段时按 next 的顺序给出全部请求
& $py -X utf8 -m tools.workflow submit $task --group 1 --request $aligned --hold
```

省略 `-o` 只诊断。提供 `-o` 时另存新 JSON，不覆盖文件。参考其他段时加 `--reference <参考JSON> --reference-thumbnails <参考组的thumbnails目录>`。当前请求默认使用旁边的 `thumbnails`，可用 `--thumbnails` 指定。校准只平移指定的带 `preview_size` 的 Direct Key 矩形或多边形，挖孔随外框平移。General、SAM、排除区和权重不变。检查 `adjusted` 的偏移方向和 `review` 中的未决项，尤其是重复图案、过小、贴边、遮挡或形变大的部位。工具使用固定参考帧逐张进行局部模板匹配，拒绝低相关、多个近似峰或反向匹配不一致的结果。移动超过 2 个缩略图像素才会修正。无法可靠匹配时保留原标注，按实际画面重新定位。

`submit` 在分割和评分前检查上一初始组末段与本组首段。存在原请求 JSON 和缩略图、本段至少两帧、至少四个同名简单 Key 符合同一仿射变换时，抽查首尾两帧。某个部位两次都出现明显同向偏移时，命令指出部位及参考文件并停止本次提交，不创建待发布版本。先核实参考帧，再校准或重画。已人工核实原框准确时，`--confirm-keys` 仅跳过此项预检。单张、复杂并集、已有蒙版 ZIP 等情况仍依赖常规看图自检。

## 逐组导出和断点续跑

`submit` 默认完成评分后立即出图。`exported` 列出这次的最终组名和原片，`accepted` 指向含分段清单、请求、蒙版、具名评分、图片索引及 `export.json` 的版本快照。`output` 下每个最终组一个子目录，里面只放评分照片。`done_groups` 统计已提交的初始组，`final_groups` 统计当前有效的最终组。跨会话先查 `status`，再按状态继续。

| 状态 | 下一步 |
| --- | --- |
| `review` | `next` 准备下一个初始组。已提交组无需重新处理 |
| `pending` | 查看 `pending_group`。需要抽查的组先检查，导出失败的组先排除磁盘或路径问题，再用 `publish` 复用快照 |
| `ready` | 本批没有待发布组。执行 `finalize` 汇总 |
| `complete` | 打开 `final_groups.json` 查看当前结果。需要修正时仍可返工 |

### 先抽查再发布

首组、复杂轮廓或多主体场景建议用下面两步代替普通提交。`--hold` 仍为整组生成检查图。优先从 `prepared` 下 `reports[].checks` 找到对应抽查帧，按原片名核对。常规自检无需每组都加 `--hold` 或 `--check`。续跑时可从 `prepared/check_XXXX/manifest.json` 查找。需要修正就修改 `work` 中的草稿，再次提交同组。检查通过后执行第二条命令，复用已保存的评分和蒙版，无需再次加载 SAM。`--check` 单独使用只附带检查图，仍会立即发布。

```powershell
& $py -X utf8 -m tools.workflow submit $task --group 1 --hold
& $py -X utf8 -m tools.workflow publish $task --group 1
```

每次发布先在输出目录旁暂存整组照片并核对文件，再按最终组移动完整子目录。`progress.json` 原子替换成功后，整次提交才生效。进程意外退出时，再次打开任务会按 `publishing.json` 恢复，已提交的目录不会被撤回。分割或评分失败且没有待发布快照时，修正草稿后重新 `submit`。已评分但未出图的旧任务可按 `pending_group` 逐组 `publish`。旧版已完成的任务可以直接返工。

提交、发布和汇总均检查原片大小及修改时间。原片发生变化、目标目录归属不符或新组名被占用时，先排查原因。不要直接编辑快照、进度或历史输出。

## 返工和组号

首次发布按 GPT 补切及主体补切后的顺序从 `0001` 连续编号。每个基础组号永久对应首次发布时的照片范围。用初始组号 `--group N` 修正整个初始 Burst，允许改动其内部的分段数量。若新请求跨过既有基础组边界，工具保留该边界并分别排名。其他初始组的目录、编号、照片和快照保持不变。

```powershell
& $py -X utf8 -m tools.workflow next $task --group 1
# 修改工作稿。如有补切，重跑上面的 next 核对分段、编号和路径。
& $py -X utf8 -m tools.workflow submit $task --group 1 --replace --hold
# 抽查通过后发布
& $py -X utf8 -m tools.workflow publish $task --group 1
```

`--replace` 也可直接发布。每次成功才增加版本号。原始组 `261230-113-0001` 第一次返工为 `261230-113-0001-R1`。第二次返工若仍为一组，用 `261230-113-0001-R2`，若拆成两组，用 `261230-113-0001-R2-01` 和 `261230-113-0001-R2-02`。返工不占用新的基础组号。目录、照片左上角、EXIF 摘要、XMP 和 JSON 的组名相同。多个分段共享 `final_group_id`，用完整组名区分。`version` 和 `piece` 为零时省略对应后缀。

工作稿在 `work/初始组号`，`accepted_requests` 可定位上次发布的请求。使用外部文件时重新指定 `--request`。若前组返工改变了分段数量，重新提交后组前应按最新 `next --group N` 给出的 `burst_id` 和帧号准备请求，保留旧版快照。

## 汇总当前有效版本

```powershell
& $py -X utf8 -m tools.workflow finalize $task
```

`finalize` 校验版本、原片、组名、帧序、评分及图片索引、输出文件存在性和字节数。它只写清单与完成标记，不重新分割、评分或渲染。返工后若任务回到 `ready`，再次汇总即可。汇总完成前，根目录可能仍有上次的清单，以 `status` 和各组发布快照为准。

- `final_groups.json` 和 `burst_list.txt` 仅包含每个初始组的最新有效版本。统计时按清单读取，避免遍历目录重复计入旧版。旧汇总存于任务目录的 `summaries`。
- `reviewed.txt` 为 GPT 补切后、主体补切前的清单。`scores_XXXX.json` 和 `manifest_XXXX.json` 按当前清单的 `burst_id` 编排。`snapshot_burst_id` 保留发布时的请求编号，与快照和当时的评分图 XMP 对应。
- 评分含义、EXIF 摘要和 XMP 读取命令见[评分说明](sharpness.md)。本流程到评分图为止，尚无自动推荐清单或 Lightroom 写回。
