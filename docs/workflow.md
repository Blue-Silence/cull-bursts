# 让 Agent 逐组完成选片

[任务状态与发布事务](../design/workflow.md) · [Agent 标注职责](../design/agent.md) · [特征定位算法](../design/feature-localization.md)

工作流使用命令行和 JSON，不依赖特定视觉语言模型、厂商或版本。自动分批需要宿主支持独立上下文的 Subagent。执行者须能看图、读写任务文件和调用本地命令。使用 Codex 时可复制[选片指令模板](../examples/codex_prompts.md)。新建任务填写照片目录，续跑和返工填写 `.culling` 任务目录。

已有手工分组清单时，可以这样让 [cull-bursts](../.agents/skills/cull-bursts/SKILL.md) 新建任务。

> 用 $cull-bursts 为 `D:\Photos\flight` 新建任务，沿用 `D:\Photos\burst_list.txt` 的初始分组。全机照要注意桨尖是否完整，重点比较能识别机身身份的细节。按最终组导出评分照片。

Agent 负责看独立缩略图、补切、写美学分和选区。命令行只执行本地处理，不调用云端 API。原片保持只读。Direct 模式使用项目现有依赖。每个初始组提交成功就能在目标目录下查看该组的全分辨率评分照片。处理后续组时，已发布的照片可以继续打开和比较。

在仓库外用[用户级入口](../README.md#windows-全局使用)运行时，用 `& $run workflow` 代替下文的 `& $py -X utf8 -m tools.workflow`，SAM 提交用 `& $run sam workflow` 和 `--checkpoint $ctx.Checkpoint`。示例中的相对路径需换成调用目录下的实际路径或绝对路径。

评分图按[原文件名](sharpness.md#保存评分预览)导出，返工沿用相同规则。帧号留在清单和 XMP 中。校验旧任务时，对没有 `filename_mode` 的历史图片清单仍检查带帧号的文件名，避免续跑或返工时改名、重绘。

## 选片工具白名单

选片全程仅用内置终端（PowerShell）、文件读写和图片查看工具，运行项目已有 Python 环境及可选 SAM 环境中的本地工具。主 Agent 可额外使用内置 Subagent 调度。新建、续跑、复核、返工与汇总适用同一限制。

禁止直接或间接调用 MCP 工具、Node.js 或其 REPL、浏览器、联网服务和其他运行时。遇到问题先检查项目入口、路径权限、UTF-8 编码、命令退出码与当前工作稿。用内置图片查看器检查预览，遵守[逐帧独立标注](#逐帧独立标注)。不临时安装依赖、不请求启用额外工具。若仍受阻，保留进度并说明具体原因，不能跳过审阅或猜测标注。

## 串行交接与恢复

同一次选片只用一个任务目录和一套输出。下文的命令按角色执行。主 Agent 初始化、派发、核对进度、处理异常和汇总。执行批次的 Subagent 负责组内全部工作，包含补切出的每段及每个最终组。命令行工具不创建 Agent，也不替调用者限制批次上界。

### 主 Agent

1. 新建时按下节执行一次 `init`。接手前确认没有运行中的执行者或相关命令，再查 `status`。仅观察时只读现有文件，包括 `progress.json` 的 `done`。构造工作流时发现 `publishing.json` 会尝试恢复，连 `status` 也不能拿来旁路轮询。
2. 优先处理 `pending_group`，否则在 `review` 取 `next_group`。以该**初始组**为起点，终点为所在十组区间的末组、`total_groups` 和用户授权上限三者中的最小值。区间固定为 1–10、11–20 等。续跑到 36 时只派 36–40。试跑前三组只派 1–3。单独返工仅派用户授权的目标，记录原 `revision`，不把返工扩展到同批其他组。若待发布组超出授权范围，不越权发布或跳过。
3. 每批通过内置调度新建不继承父对话历史的 Subagent（Codex 指定 `fork_turns="none"`）。使用唯一的批次及尝试名称，不唤醒已结束的会话处理下一批。每次明确传递以下内容，不依赖历史对话或上一终端的变量。

   ```text
   角色为执行批次的 Subagent。任务 <绝对路径>，初始组 <首组> 至 <末组>（含），<正常续跑或指定返工>。
   项目 <仓库绝对路径>。独立读 <SKILL.md 绝对路径>、docs/workflow.md 和适用的摄影 Spec。
   拍摄意图和其他用户要求 <实际内容>。只用内置终端、文件、图片查看及项目 Python/SAM 环境。
   禁止 MCP、Node.js、浏览器和再委派。每组立即发布。到末组或受阻即停止，只报简短进度和异常。
   ```

4. 等待本批结束。超时后检查执行者状态并继续等待，不能据此推断退出。用户要求暂停时停止派发。异常中断后先确认原执行者及其外部命令均已停止，再进入交接。无法确认时不得并发重试。
5. 交接时重新查 `status`，按已提交记录核实结果。即使摘要丢失也不重绘。范围内尚有未完成组时，用全新上下文接续原批剩余范围。正常完成后才派下一批。返工以目标版本变化为准，不能靠 `done_groups` 判断。相同组同一步连续失败两次且无进展时，保留现场并报告。权限不足、宿主不提供独立上下文等明确阻碍直接报告。
6. 只有主 Agent 能在 `ready` 时执行 `finalize`。已完成任务核对最新清单即可。试跑到达上限且整批还未完成时，保留断点，报告下一个初始组。

### 执行批次的 Subagent

独立读取委派中给出的入口和本文，定位环境，核对任务路径、意图、范围与 `status`。按[题材索引](../spec/README.md)阅读通用及对应题材规范。每次准备工作稿前检查初始组号。禁止越界 `next`、重复初始化、再次委派或自行汇总。发现状态与委派冲突时报告主 Agent 重新核对。

| 接手现场 | 当前组的操作 |
| --- | --- |
| `review`，有或没有工作稿 | `next` 取回本组当前分段、预览和路径。先核对已有美学表、标注与补标文件，只补缺失工作。重交同一有效稿可恢复参考推荐、模板审核或定位复核。不要自动确认未看过的模板 |
| `pending`，包括批次末组 | 先核对本版本的 `prepared` 和已有推荐，按需抽查、补全并 `publish`。渲染失败可复用快照。仅确需修改标注或评分时才重交并按新版本推荐 |
| 当前组发布成功 | 按 `exported` 和已提交记录确认所有子组已发布。若已到授权末组或整批已就绪，立即交接，不准备下一组 |
| 受阻或任务已完成 | 等相关命令结束，说明断点和异常。若命令仍在运行，明确告知主 Agent 不得接手 |

只返回本批初始组范围、已发布组数、最终组数、张数、断点和重要异常。图像、逐帧标注、评分与推荐保留在原有文件中。详见[分批决策](../design/decisions/008-serial-batches.md)。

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
- `--preview-side` 只设置供 Agent 看图的缩略图长边，默认 1536。最终图默认 JPEG 质量 100、4:4:4。可用 `--format png` 无损输出。最终图保留原片转正后的尺寸。

## 审阅与提交

```powershell
& $py -X utf8 -m tools.workflow status $task
& $py -X utf8 -m tools.workflow next $task
```

命令成功时标准输出为 JSON。状态为 `review` 时继续审阅，`pending` 时处理待发布快照，`ready` 时所有照片已导出，`complete` 表示最新清单也已汇总。`next` 仅准备当组，可重复运行。`submit` 还可能返回 `key_reference`（确认主参考并标注 Key）、`reference_review`（逐项核对主参考模板）或 `key_review`（逐项补标），三者均为本次响应，不会推进发布状态。任务中途停止后，从 `status`、`next` 恢复即可。扫描异常保存在任务 `task.json` 的 `notes` 中。

| `next` 字段 | 操作 |
| --- | --- |
| `group` | 初始组号。提交或修正始终传给 `--group` |
| `list` | 当组可编辑清单，仅允许插入空行。补切后再运行一次 `next` |
| `aesthetics` | [美学表](aesthetics.md)路径。为每个源文件填写 0–100 分及一句理由。缺失可保留 `null` |
| `annotation_guidance` | 所有 Agent 都须遵守的逐帧标注要求，续跑或返工时同样适用 |
| `parts[].request` | 每段一份[紧凑草稿](#紧凑标注)，也可沿用[标准区域 JSON](regions.md) |
| `parts[].frames[]` | 逐张看 `preview`。用本段 `frame_id`、原片 `source` 和转正后的 `preview_size` 标注，所有帧均须覆盖。`frames` 用完整 `source` 作键，标准请求中每个区域须带 `source` |
| `reviewed_list` | 截至当组的全局分段清单，供独立预览、分割和裁切命令的 `--list` 读取，由 `next` 刷新 |

### 逐帧独立标注

**所有 Agent 必须逐张打开目标图像，依据本帧独立判断自己负责的位置和边界。** 本规则适用于组内、跨段、跨组和返工。主参考帧的特征和失败后的补标也遵守本规则。

| 任务 | 坐标来源 |
| --- | --- |
| SAM 主体粗框、前背景点和裁切范围 | Agent 查看当前帧，独立确定可见范围 |
| Direct 的 General、Key、排除区、并集和孔洞 | Agent 依据本帧真实边界绘制，包含主参考帧的特征 |
| 稳定特征在其他帧的位置 | 交由工作流内置的本地 D 算法定位。草稿留空，不写推测坐标 |
| D 失败项 | Agent 逐项打开该帧 `preview`，独立补标或确认不可见。无法读图先解决访问问题 |

可跨帧复用语义信息、特征定义、区域 ID 和权重。Agent 不得复制其他帧的坐标，也不得通过平移、缩放、旋转、仿射变换、插值等方式预测或批量生成坐标。用脚本或外部工具套框后再抽查也违反本规则。同一帧的显示坐标可换算到其 `preview_size`。同一帧已确认的结果可在续跑时复用。

### 从看图到标注

1. 逐张看独立缩略图，辨认主角和拍摄意图。补切和评分前，按[题材索引](../spec/README.md)主动读取通用原则、大类通则及适用的专篇。同批复用已读内容，题材变化时补读。没有专篇时使用已有层级和画面证据。用户指定的意图和偏好始终优先。
2. 结合完整画面判断哪些变化值得独立保留，按需插入分界，重跑 `next`。再按[美学评分](aesthetics.md)记录画面优缺点。运动、背景和虚化即使不适合测锐度也会影响美学评价。
3. 区分完整主体与适合测量的像素。沿主体寻找有拍摄价值、跨帧可比的[有效细节](../spec/general.md#有效细节原则)，不限于 Spec 所列特征。按[信息独立性](../spec/general.md#信息独立性原则)和空间分布保留可比部位，合并前确认线索确实重复。每段[按拍摄意图分配权重](../spec/general.md#按拍摄意图分配权重)，主次分明时用整数拉开比例，示例区间仅供参考。首轮按需在本帧 `exclude` 中填写 Direct 形状（标准请求使用 `region_type: "exclude"`）。排除区对该帧所有 General 和 Key 生效，主体补切只取扣除后的 General。无需为运动部件单独推理。
4. 有稳定跨帧部位时，按[单参考定位与复核](#单参考定位与复核)先交主体和排除区，查看每段推荐的唯一主参考图，核实或换帧再标注 Key。
5. 最终提交前按[通用自检](../spec/general.md#按组自检选区)和相应题材规范，每个初始组在已看过的缩略图中选 1 张代表帧，有明显变化再选 1 张风险帧。按段核对归一化后核心与辅助特征的合计占比，检查漏选、同一局部重复加权、背景混入和固定结构误删。发现异常才扩大到相关帧。抽查不能替代首轮逐帧独立标注，也不能替代对 D 失败项的逐项复核。
6. 对复杂分割、遮挡及旧标注用 `submit --hold` 审核。对照同一批抽查帧检查实际选区及主体补切原因，必要时修改草稿重交。续跑遇到已准备的旧版本，先核对它是否符合当前意图，再决定发布或修订。

Spec 由 Agent 在审片时读取，命令行不解析 Markdown。已有请求、蒙版和评分不会因 Spec 更新而改变。排除区可与 Direct 或 SAM 混用，详见[主体与锐度的范围](regions.md#主体与锐度的范围)。

例如初始第 1 组的 A、B、C 被 Agent 补切成 A 和 B、C。两份请求的 `burst_id` 分别为 1 和 2，B 在第二份请求的 `frame_id` 为 1。两份请求一起用 `--group 1` 提交。下一初始组仍用 `--group 2`，其首段 `burst_id` 为 3。即使 B、C 在本地又被主体相似度拆开，也不会改变第 3 份请求的编号。

```powershell
& $py -X utf8 -m tools.workflow submit $task --group 1
```

默认读取各段 `request` 位置的 JSON，也能用 `--request 路径1 路径2` 按分段顺序传入已有 JSON 或蒙版 ZIP。Direct 形状直接在本地评分。含 `sam31` 提示时，使用有 [SAM 3.1 环境](regions.md#可选分割)的 Python 并传 `--checkpoint` 或设置 `SAM31_CHECKPOINT`。易命名的复杂主体可用[类别文字和整机粗框](../examples/sam31_exclude.example.json)。逐张指定，也可仅给框或前背景点，按需调整 `crop_box`。同名部位复用 `region_id`，Agent 选片不填 `track_to`。SAM 模型实例只在同一个 `Workflow` 内按权重路径复用。两轮提交之间可直接复用已落盘的主体蒙版。实际推理时每个提示都新建并释放推理状态。也可以在独立环境用 `tools.segment_regions` 和上面的 `reviewed_list` 生成 ZIP，再交给主环境提交。返回的 `reports` 含主体补切结果、锐度、加权分、美学分与排名。使用排除区时核对 `exclusion_ids` 和 `empty_regions`。若仅需修正排除边界，可在待发布蒙版 ZIP 的副本中修订 `regions.json`，用 `--request` 重交，保留原快照并复用模型结果。可选 `--check` 的检查图路径在待发布时相对 `prepared`，发布后相对 `accepted` 目录，长边上限 1024，不含最终组名、EXIF 和 XMP。

### 紧凑标注

每段使用一份 `frames` 草稿。复制本轮 `next` 的完整 `source` 字符串作为照片键，含相对子目录和扩展名。以 `general`、`key`、`exclude` 分类，再用部位 ID 对应一个形状。没有的类别省略。保证精度的前提下优先选参数少的形状，排除区精细标注与保留结构的分界。以下示例展示一张照片的结构。

```json
{
  "key_weights": {"badge": 1},
  "frames": {
    "flight/A.JPG": {
      "general": {"body": {"sam31": {"text": "helicopter", "box": [100,210,1420,840]}}},
      "key": {"badge": {"circle": [918,545,17]}},
      "exclude": {
        "main_rotor": {"polygon": [0,80,1500,80,1400,370,80,320]},
        "tail_rotor": {"union": [{"ellipse": [1300,440,45,32,25]}, {"stroke": [1315,428,1380,390,14]}]}
      }
    }
  }
}
```

工作流按当前分段清单和缩略图索引补齐 `burst_id`、段内 `frame_id`、`source`、`preview_size`、`region_type` 和 `region_id`。使用逐张转正预览的坐标，不按 JSON 键顺序编号，不推断任何空间位置。每段原片必须各出现一次，同一帧的 ID 跨类别唯一。路径与本段不符、重复字段、手写冲突字段或同时提供 `regions` 都会报错。顶层可保留正确的 `burst_id`。仅支持原片尺寸的 `center` 加 `size` 继续用标准格式。

`frames` 仅供 `workflow submit` 的 JSON 输入，包括 `--request`、复核重交与返工。草稿保留原文，分割、定位、评分和快照使用展开后的标准请求。单独调用分割、预览或评分工具时用标准 `regions` 或已解析的 ZIP。两种 JSON 均可使用[扁平多边形](regions.md#多边形和并集)。

### 单参考定位与复核

同一主体连续可见且有稳定特征时，默认分两轮标注，再核对主参考模板并启动 D。每次均提交整个初始组，保持同一组号、请求路径、模型路径以及 `--hold`、`--replace` 等参数。

**第一轮选主参考。** 逐张看片、美学记录和手工补切后，按段逐帧填同名 General 和必要的 Exclude。多帧段在草稿顶层只给 `locate_keys` 的 `subject`，暂不写 Key、权重或参考帧号。未声明 `locate_keys` 的段视为显式标注，可能直接发布。单张和无需 D 的段按原方式一次写完。

```json
{
  "locate_keys": {"subject": "body"},
  "frames": {
    "A.JPG": {"general": {"body": {"sam31": {"text": "helicopter", "box": [100,210,1420,840]}}}},
    "B.JPG": {"general": {"body": {"sam31": {"text": "helicopter", "box": [121,201,1447,826]}}}},
    "C.JPG": {"general": {"body": {"sam31": {"text": "helicopter", "box": [108,217,1432,855]}}}}
  }
}
```

运行 `submit`。若至少一段需要推荐，返回 `state: key_reference`。每个待标段在 `references` 中只有一项，含 `burst_id`、`request`、`subject`、`frame_id`、`source`、`preview`、`preview_size` 和 `tenengrad`。用指定 General 扣除排除区后在转正原片上测量。取段内最高值，完全并列时选更靠近时间中点的一张，再同距取较早帧。整组停在正式定位、评分与发布之前，不生成待发布版本。中断后重交同一草稿即可取回推荐。

**第二轮标注特征。** 默认只查看每段推荐的这一张。若有遮挡、关键图案缺失或姿态不合适，可自行按 `next` 的同段预览另选任意帧。独立打开实际参考图，按工作流预览原尺寸标注（默认长边 1536）。不得缩小或拼图后估计坐标再放大。可将同帧局部放大查看。在原请求中保留主体与排除区，补上特征、权重和完整定位规则后重新 `submit`。若调整了主体或排除区，先重交修订后的首轮稿。更换参考帧或修订排除区时，未变的主体提示可复用同一模型的 SAM 蒙版。参考身份和预评分均不增加最终分数。

在 `workflow submit` 的 JSON 草稿顶层写 `locate_keys`。`reference_frame_id` 取本轮 `next` 返回的段内帧号，从 1 开始。每段至少两帧，每帧独立标注主体和必要的排除区。仅在主参考帧标注要交给 D 的特征。已独立标注的其他帧 Key 始终优先。没有列入 `keys` 的部位不会自动补齐。

下例中，Agent 选了本段第 2 帧 B.JPG，D 分别在 A.JPG 与 C.JPG 找徽标。示例数字仅演示输入结构。

```json
{
  "locate_keys": {"subject": "body", "keys": ["badge"], "reference_frame_id": 2},
  "key_weights": {"badge": 1},
  "frames": {
    "A.JPG": {"general": {"body": {"sam31": {"text": "helicopter", "box": [100,210,1420,840]}}}},
    "B.JPG": {
      "general": {"body": {"sam31": {"text": "helicopter", "box": [121,201,1447,826]}}},
      "key": {"badge": {"circle": [934,537,16]}}
    },
    "C.JPG": {"general": {"body": {"sam31": {"text": "helicopter", "box": [108,217,1432,855]}}}}
  }
}
```

**启动 D 前核对主参考。** 补完 Key 后 `submit` 返回 `state: reference_review`。每个待核对的段只生成实际主参考的一张带框图，无需重跑 SAM 或解码全尺寸原片。

1. Agent 按 `reference_reviews[].preview_size` 原尺寸打开 `preview`，禁止二次缩小。依照 `keys` 顺序逐一核实 K1、K2 等位置和物理部位。检查引线指向的框，必要时对照同帧原预览或局部放大。图中只画交给 D 的模板，未扣除 Exclude，后续评分图仍按原方式检查。
2. 若有错误，修改对应 `request` 中的模板并重交，核实新图。核对全部通过后由 Agent 在原命令后追加 `--approve-reference` 和已看过的 `review_id`，多段用空格分隔。无需用户确认，禁止用脚本自动确认。

```powershell
# 仅在 Agent 看过上一步返回的带框图并完成核对后执行。保留原命令的其他参数。
& $py -X utf8 -m tools.workflow submit $task --group 1 --approve-reference $reviewId
```

只要还有未确认的段，本组就不会开始 D、正式评分或发布。换参考、改模板或补切后，旧标识不能确认新图。未改模板的失败补标、仅调权重和断点重交可复用确认。`--confirm-keys` 仅处理旧草稿偏移提示。

- `subject` 指定每张同名的 SAM 或 Direct General。主参考的每个模板须为带实际 `preview_size` 的单个 Direct Key 形状（矩形、多边形、圆、旋转椭圆或圆头线段，`frames` 自动补尺寸），完整位于画内，外接宽高至少 7 px。孔洞随多边形一起转动。遮挡、独立运动、明显形变或不稳定的部位不列入 `keys`，按本帧情况独立标注。单张、无可靠主轴或无合适参考时仍可使用显式选区，包括并集、孔洞和独立 SAM Key。
- D 先用排除前的主体蒙版估计分位中心与主轴转角，逐张独立搜索。固定模板尺寸，在估计角 ±3° 内试 5 个方向，横纵各搜索 ±48 个预览像素。灰度归一化相关系数低于 0.70、纹理不足、峰值贴边、无效几何或主轴不明确均拒绝。低于 0.90 时须比其他位置高至少 0.07。达到 0.90 时采用唯一最高峰，数值并列仍交复核。系数不是正确概率。
- 对失败特征，D 只允许重试一次。目标在参考帧之前就用后一张，在其之后就用前一张。该邻帧的同一特征必须由主参考直接匹配成功。用邻帧的实际图案和位置、两张各自的主体姿态按相同规则重新搜索。手标、补标、重试结果均不向外传递。不会跨段重试，也不会再次运行 SAM。
- 仍未解决时，`submit` 返回 `state: key_review`，整组暂不评分、建立待发布版本或导出。查看 `key_reviews[].review` 的照片、特征、原因与 `preview`。Agent 仅查看目标帧独立重标，不自行添加其他匹配、跟踪或坐标推算步骤。
- 每个 `review_file` 是只含失败项的 JSON 数组。保留条目顺序、`source`、`frame_id`、`region_id`、`preview_size`，直接在对应条目增加 `"box":[923,522,956,555]`、`polygon`（可带 `holes`）、`circle`、`ellipse`、`stroke` 或 `union`。细节因失焦变糊但部位仍可定位时，看本帧独立补标同一物理部位，沿用段内取样标准和权重。仅在确认该处不可见时增加 `"absent":true`，如实保留缺项。空条目继续等待复核，删除条目不能跳过复核。
- 只改复核文件，原样再次执行 `submit`（保留 `--checkpoint`、`--hold`、`--replace` 等）。同一草稿、分段与权重的蒙版及定位结果保存在 `work` 下的 `keys_...` 目录。部分填完也可以重交查看剩余项。`key_review` 是本次提交的返回值，进度仍停在原处，重启后可用相同提交找回复核路径。更换主参考帧、调整草稿、补切或更换模型后应按新结果复核。
- 通过后，`reports[].key_location` 在命中首轮推荐时保留 `recommendation`，实际用帧以 `reference` 为准。另记录自动成功总数 `located`（含重试成功）、重试数 `retried`、重试成功数 `rescued` 和最终需复核数 `reviewed`。快照中保存 `key_matches_XXXX.json` 及完整区域请求。每张评分图左上角显示主参考文件名并标出参考帧本身。粉色框对应邻帧重试成功的特征，旁注来源文件名。评分 JSON、图片清单和图片 XMP 的逐帧 `key_location` 保留参考信息与按特征 ID 索引的 `via`，全尺寸 EXIF 摘要同步显示来源。主体补切后仍指向原分段中的真实参考帧。
- 已选好参考帧并填完定位规则的完整草稿可以直接提交进入主参考核对。无 `locate_keys` 的草稿与已有蒙版 ZIP 沿用显式标注。旧双参考草稿若仍有完全匹配的定位缓存，可原样提交完成复核。旧草稿无缓存时须看图选择主参考，填入 `reference_frame_id`，只保留经独立确认的显式特征。既有快照无需重算。

### 旧草稿偏移提示

对未声明 `locate_keys` 的逐帧草稿，`submit` 可能检测到与上一组布局近似且首尾同向偏移的部位。该检查只报警，不提供替代坐标。Agent 须逐张查看本段受影响的照片，根据各自画面重新标注。仅当逐帧确认原框准确、属于误报时才可用 `--confirm-keys`。该选项不能跳过 D 的失败复核。未触发提示也必须遵守逐帧独立标注规则。

## 组内推荐

新任务在 `init` 可指定 `--pick-ratio 0.25 --reserve-ratio 0.50`（默认）。两项都是**累计比例**，满足 `0 < pick_ratio <= reserve_ratio <= 1`。只想要评分图可加 `--no-selection`。旧任务没有该配置时沿用原来的发布方式。

- 以 Agent 补切、主体补切、返工保留边界全部生效后的最终组为单位。单张跳过。其余每组 1 张 `pick`，前两档合计为组大小乘第一比例向上取整，三档合计为组大小乘第二比例向上取整。按累计人数之差得到 `alt` 和 `reserve` 数。8 张默认分配 1、1、2，另 4 张无标记。
- `submit` 评分完成后，有需要推荐的组就返回 `pending`。`status` 和 `next` 也会返回同一份 `selection_context` 与 `selection_file` 路径。前者按组列出名额、归一化权重、各帧美学理由、组内排名、各 Key 的 Tenengrad 和可用的定位信息。只在同一组比较相同特征，分数接近时可查 `prepared/scores_XXXX.json` 原值。
- Agent 根据拍摄意图选出有代表性的照片。兼顾清晰度、关键细节、构图、遮挡和时机，证据矛盾或难以判断时才复看相关帧。只改 `selection_file` 中的 `selections`，每张入选图写一条，保留原有 `revision`。使用该段的帧号和相对路径，主体补切后也不重新编号。下面是一组 4 张的默认示例。

```json
{
  "revision": "保留文件中的原值",
  "selections": [
    {"burst_id": 2, "frame_id": 3, "source": "A/DSC_5513.JPG", "tier": "pick", "reason": "尾号最清晰，主桨完整"},
    {"burst_id": 2, "frame_id": 4, "source": "A/DSC_5514.JPG", "tier": "reserve", "reason": "主桨舒展，编号稍软"}
  ]
}
```

核实后立即运行 `python -m tools.workflow publish $task --group 1`，组号使用 `pending_group`。发布前校验版本、帧身份、重复选择、档位、单行理由及每个最终组的名额。错误时修正推荐文件再发布。改选区、补切或更改评分须重新 `submit`，按新分组和分数重新推荐。已发布的所有原片仍可逐张复核。

完成整批 `finalize` 后，输出根目录的 `selection_list.txt` 为 UTF-8 制表符分隔表，按有效组和档位排列。列依次为 `group_name`、`tier`、`source`（相对原片根目录）、`preview`（相对评分目录）和 `reason`。同一档按帧序列出。单张组及未标记照片仍在完整清单中。

## 逐组导出和断点续跑

`submit` 完成评分后，有待推荐组或指定 `--hold` 时先返回待发布版本，其他情况直接出图。`exported` 列出这次的最终组名和原片，`accepted` 指向含分段清单、请求、蒙版、具名评分、图片索引及 `export.json` 的版本快照。`output` 下每个最终组一个子目录，里面只放评分照片。`done_groups` 统计已提交的初始组，`final_groups` 统计当前有效的最终组。跨会话先查 `status`，再按状态继续。

| 状态 | 下一步 |
| --- | --- |
| `review` | `next` 准备下一个初始组。已提交组无需重新处理 |
| `pending` | 查看 `pending_group`。完成所需抽查与[组内推荐](#组内推荐)，导出失败的组先排除磁盘或路径问题，再用 `publish` 复用快照 |
| `ready` | 本批没有待发布组。执行 `finalize` 汇总 |
| `complete` | 打开 `final_groups.json` 查看当前结果。需要修正时仍可返工 |

### 先抽查再发布

首组、复杂轮廓或多主体场景建议用下面两步代替普通提交。`--hold` 仍为整组生成检查图。优先从 `prepared` 下 `reports[].checks` 找到对应抽查帧，按原片名核对。常规自检无需每组都加 `--hold` 或 `--check`。续跑时可从 `prepared/check_XXXX/manifest.json` 查找。需要修正就修改 `work` 中的草稿，再次提交同组。检查通过并完成组内推荐后执行第二条命令，复用已保存的评分和蒙版，无需再次加载 SAM。`--check` 只附带检查图，不改变推荐和发布条件。

```powershell
& $py -X utf8 -m tools.workflow submit $task --group 1 --hold
& $py -X utf8 -m tools.workflow publish $task --group 1
```

每次发布先在输出目录旁暂存整组照片并核对文件，再按最终组移动完整子目录。`progress.json` 原子替换成功后，整次提交才生效。进程意外退出时，再次打开任务会按 `publishing.json` 恢复，已提交的目录不会被撤回。分割或评分失败且没有待发布快照时，修正草稿后重新 `submit`。已评分但未出图的旧任务可按 `pending_group` 逐组 `publish`。旧版已完成的任务可以直接返工。

提交、发布和汇总均检查原片大小及修改时间。原片发生变化、目标目录归属不符或新组名被占用时，先排查原因。除指定的推荐草稿外，不要直接编辑快照、进度或历史输出。

## 返工和组号

首次发布按 Agent 补切及主体补切后的顺序从 `0001` 连续编号。每个基础组号永久对应首次发布时的照片范围。用初始组号 `--group N` 修正整个初始 Burst，允许改动其内部的分段数量。若新请求跨过既有基础组边界，工具保留该边界并分别排名。其他初始组的目录、编号、照片和快照保持不变。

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
- `reviewed.txt` 为 Agent 补切后、主体补切前的清单。`scores_XXXX.json` 和 `manifest_XXXX.json` 按当前清单的 `burst_id` 编排。`snapshot_burst_id` 保留发布时的请求编号，与快照和当时的评分图 XMP 对应。
- 评分含义、EXIF 摘要和 XMP 读取命令见[评分说明](sharpness.md)。使用[组内推荐](#组内推荐)时，另有当前版本的推荐清单。暂不写回 Lightroom。
