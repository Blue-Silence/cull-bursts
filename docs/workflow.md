# 让 GPT 逐组完成选片

在仓库根目录把照片范围、拍摄意图和输出要求交给 [cull-bursts](../.agents/skills/cull-bursts/SKILL.md)。可以这样发起任务。

> 用 $cull-bursts 处理指定的直升机连拍，按现有清单继续。优先看驾驶舱和机身编号，全机照要注意桨尖是否完整。按最终组导出评分照片。

GPT 负责看独立缩略图、补切、写美学分和选区。命令行只执行本地处理，不调用云端 API。原片保持只读。Direct 模式使用项目现有依赖。操作结束时每个最终组在目标目录下有一个子目录，里面是含评分和排名的全分辨率照片，供摄影师复核。

## 新建任务

以下命令在仓库根目录的 PowerShell 中运行。将路径换成自己的目录，同一任务只需初始化一次。任务目录和输出目录应为两个互不包含的新目录，建议放在原片目录旁，避免日后递归扫描到预览和结果。

```powershell
$py = '.\.venv\Scripts\python.exe'
$photos = '..\flight'
$task = '..\flight.culling'
$out = '..\flight_score_photos'
& $py -X utf8 -m tools.workflow init $photos --task $task -o $out --intent '关注驾驶舱和机身编号' --max-interval 0.5 --max-frames 20
```

- 自动初分需要快门间隔和张数上限。`-r` 包含子目录。全画面和主体两次相似度检查均默认开启，阈值各为 0.80。分别用 `--min-similarity`、`--min-subject-similarity` 调节，或用 `--no-similarity`、`--no-subject-split` 关闭。
- 有手工清单时将初分参数替换为 `--list 路径`。保留原顺序、重复项、已有分界以及清单旁的批次号。缺少批次号时新建一个。导入清单只跳过初分，主体补切仍可用。
- 默认读取照片根目录下的 `aesthetics.json`（如有），也可以 `--aesthetics 路径` 指定一份旧表。按原片相对路径带入匹配的行。已有表和清单都不会被修改。
- `--preview-side` 只设置供 GPT 看图的缩略图长边，默认 1536。最终图默认 JPEG 质量 100、4:4:4。可用 `--format png` 无损输出。最终图保留原片转正后的尺寸。

## 审阅与提交

```powershell
& $py -X utf8 -m tools.workflow status $task
& $py -X utf8 -m tools.workflow next $task
```

命令成功时标准输出为 JSON。`review` 代表还有未提交组，`ready` 代表可以汇总，`complete` 代表已导出。`next` 仅准备当组，可重复运行。任务中途停止后，从 `status`、`next` 恢复即可。扫描异常保存在任务 `task.json` 的 `notes` 中。

| `next` 字段 | 操作 |
| --- | --- |
| `group` | 初始组号。提交或修正始终传给 `--group` |
| `list` | 当组可编辑清单，仅允许插入空行。补切后再运行一次 `next` |
| `aesthetics` | [美学表](aesthetics.md)路径。为每个源文件填写 0–100 分及一句理由。缺失可保留 `null` |
| `parts[].request` | 为该段新建一份[区域 JSON](regions.md)，沿用 `burst_id`、`regions` 和 `key_weights` |
| `parts[].frames[]` | 逐张看 `preview`。用本段 `frame_id`、原片 `source` 和转正后的 `preview_size` 标注，所有帧均须覆盖。工作流强制要求每个区域带 `source` |
| `reviewed_list` | 截至当组的全局分段清单，供独立预览、分割和裁切命令的 `--list` 读取，由 `next` 刷新 |

例如初始第 1 组的 A、B、C 被 GPT 补切成 A 和 B、C。两份请求的 `burst_id` 分别为 1 和 2，B 在第二份请求的 `frame_id` 为 1。两份请求一起用 `--group 1` 提交。下一初始组仍用 `--group 2`，其首段 `burst_id` 为 3。即使 B、C 在本地又被主体相似度拆开，也不会改变第 3 份请求的编号。

```powershell
& $py -X utf8 -m tools.workflow submit $task --group 1 --check
```

默认读取各段 `request` 位置的 JSON，也能用 `--request 路径1 路径2` 按分段顺序传入已有 JSON 或蒙版 ZIP。Direct 形状直接在本地评分。含 `sam31` 提示时，使用有 [SAM 3.1 环境](regions.md#可选支线)的 Python 并传 `--checkpoint` 或设置 `SAM31_CHECKPOINT`。每张照片单独写粗框或前背景点，可逐张调整 `crop_box`。同名部位复用 `region_id`，常规选片不填 `track_to`。模型只在同一个 `Workflow` 实例内按权重路径复用，每个提示都新建并释放推理状态。也可以在独立环境用 `tools.segment_regions` 和上面的 `reviewed_list` 生成 ZIP，再交给主环境提交。返回的 `reports` 含主体补切结果、锐度、加权分、美学分与排名。可选 `--check` 的检查图路径相对返回的 `accepted` 目录，长边上限 1024，不含最终组名和 EXIF。

## 恢复、修正与导出

- 每组的工作稿存于 `work/初始组号`。提交会在 `accepted` 保存该次清单、请求、评分、可选蒙版及检查图。所有段成功后才更新 `progress.json`。失败时修复草稿并重试，已接受的版本仍可用。同一任务按组顺序操作，避免多个会话并发提交。
- 导出前可用 `next 任务目录 --group N` 回看工作稿与 `accepted_requests`。修正草稿后用 `submit 任务目录 --group N --replace` 替换，旧版仍保留。使用外部请求时重新指定 `--request`。已有后续提交时不能改变该组的分段数量，以免之后的 `burst_id` 全部错位。
- 提交与导出会校验原片大小和修改时间，原片变动时停止。不要直接改任务的快照、进度文件、派生清单或已接受的文件。任务依赖本机的原片和输出路径。
- 全部组提交后再执行下面的命令。它只读取已接受的请求、蒙版和分数，按最终顺序编号并渲染。导出失败时保留已提交的评分，重试会重新渲染。重复执行已完成的任务直接返回完成状态，不覆盖其他目录。

```powershell
& $py -X utf8 -m tools.workflow finalize $task
```

输出中的 `reviewed.txt` 是 GPT 补切后、主体补切前的清单，和 `scores_XXXX.json`、`manifest_XXXX.json` 的 `burst_id` 对应。`burst_list.txt` 和 `final_groups.json` 是全部补切后的清单及映射。每个 `YYMMDD-随机三位-四位序号` 子目录只放该组评分照片。分数含义与 EXIF 见[评分说明](sharpness.md)。本流程到评分图为止，尚无自动推荐清单或 Lightroom 写回。
