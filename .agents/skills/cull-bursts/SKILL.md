---
name: cull-bursts
description: 用 AI 选片项目逐组审阅本地 JPEG 或 8 位 PNG 连拍，按拍摄意图补切、评构图、标注主体和重点部位，调用本地锐度评分并导出分组评分图。用户要求执行选片、处理指定批次、续跑选片任务或修正已交组时使用。仅讨论算法、开发工具或比较聊天中几张图片时无需启动任务。
---

# 按拍摄意图逐组审片

在包含 `tools/workflow.py` 的仓库根目录运行。此文件位于仓库的 `.agents/skills/cull-bursts/`。本机从 `D:\AICulling` 进入 `.\ai-culling`，优先使用 `.\.venv\Scripts\python.exe`。用本地终端和查看图片的工具即可。操作前确认用户授权的照片范围。只读原片，所有标注、蒙版和评分图留在本地工作目录。不要把整张原片或整批裁切发给模型。

## 开始或接手

- 已有任务时先看 `status`。根据用户给的路径、原片目录和拍摄意图定位任务。多个候选仍无法区分时再询问。不要为了恢复任务重新初分。
- 新任务将任务目录和评分目录建在原片目录旁，使用未占用的名称。把用户的拍摄意图和重点写进 `--intent`，未指定时按画面判断。采用用户指定的初分参数，缺省时说明先用 0.5 秒、20 张，保留两次相似度检查。初分仅比较相邻帧的全图，留意追拍中逐渐变化的姿态与构图。主体补切仍与当前子组每一帧比较。用户指定了清单时用 `--list 清单路径` 替换两个初分参数。需要时加 `--aesthetics 已有评分文件`。示例中的路径和意图按实际任务替换。

```powershell
$py = '.\.venv\Scripts\python.exe'
$task = '..\flight.culling'
& $py -X utf8 -m tools.workflow init ..\flight --task $task -o ..\flight_score_photos --max-interval 0.5 --max-frames 20 --intent '直升机全机照，关注驾驶舱与编号'
& $py -X utf8 -m tools.workflow status $task
& $py -X utf8 -m tools.workflow next $task
```

`review` 时逐组循环，`pending` 时先处理 `pending_group`，`ready` 时汇总已导出的照片，`complete` 时核对已有结果。`notes_count` 非零时查看任务 `task.json` 中的 `notes`，关注缺失时间、同刻快门等异常。用户只要部分组时按约定范围停止并报告进度。

## 每组照此顺序处理

1. 运行 `next`，读取 `intent`。逐张打开返回的 `parts[].frames[].preview`，照片多时分批查看，保留相邻帧顺序。根据画面作判断，不能根据文件名、相机参数或之前一组的构图猜测。已有工作稿先核对再续写。
2. 同组只保留一张是否会漏掉值得单独保留的主体、视角、动作或场景？需要补切时，仅在 `list` 指向的当组 `burst_list.txt` 插入空行。随后**重跑 `next`**，按新的 `parts` 取 `burst_id` 和从 1 开始的 `frame_id`。不要重命名缩略图、合并不同初始组、移动或删帧。
3. 先填 `aesthetics` 指向的 `aesthetics.json`。保留每行 `source`，逐张给出 `aesthetic_score`（0–100）和一句具体的 `aesthetic_reason`。同批尺度一致。结合主体完整度、姿态、留白、背景干扰和拍摄意图。例如全机照截断机身或重要桨叶要明显扣分，特写按特写意图判断。美学分独立于锐度和组内排名，不强制选出满分。已有人工判断优先保留。确实无法判断时填 `null` 并解释原因。
4. 为每个 `part` 在返回的 `request` 路径写一份 UTF-8 区域 JSON，覆盖每一帧。使用 `next` 返回的 `source` 和 `preview_size`，以转正缩略图左上角为原点。显示工具若再次缩放，先换算回该尺寸。每帧调整位置，保持同名部位和边界口径一致。不要逐帧挑纹理最强的不同位置。
5. 以初始组号 `group` 提交本组所有段。需要发布前抽查时加 `--hold`。核对分段数、缺失值、排名和组名，发布成功后继续 `next`。不要求用户代填 JSON 或逐组确认。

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

- General 覆盖整体有效主体，尽量剔除背景和非比较对象。Key 选择真正要比较的局部，如鸟眼、羽纹或机身文字。相同部位跨帧复用 `region_id`，同帧 ID 唯一。每段评分前固定一份 `key_weights`，涵盖所有 Key ID，重要部位权重更高。不可见的部位不要捏造，注明缺失。没有适合的重点时只填 General，省略权重。
- Direct 可用整数 `box`（左上含、右下不含）、`polygon`、多边形 `holes` 或 `union` 形状列表。结合 `docs/regions.md`，必要时查 `docs/burst-crops.md`。主体补切依赖 General，`missing_general` 表示该段跳过了这次检查。
- 复杂轮廓可按需在该部位用 `"sam31":{"box":[左,上,右,下]}` 替换 Direct 形状。逐张独立抠图，每张重新指定提示，常规请求省略 `track_to`。多主体重叠时优先选 `points` 前背景点和 `crop_box`。本地默认填补小孔并对较大蒙版轻微外扩。需要保留细小开孔时可在 `sam31` 内设置 `fill_hole_area: 0`，背景贴近且干扰锐度时可设置 `dilate_px: 0`。同组同部位保持一致。检查细桨叶、镂空和相邻主体，必要时修改对应照片的提示后重交该组。只在本机环境和权重可用时使用。机身编号等易标注部位保持 Direct。若用户指定必须用 SAM 而运行失败，保留草稿并说明原因。其他场景可改用 Direct 并说明。不要自动下载权重。

## 提交、抽查和交付

- 普通组执行 `& $py -X utf8 -m tools.workflow submit $task --group 1`。把 `1` 替换为初始 `group`。默认即刻导出。核对 `exported` 和 `output` 下对应目录。用户可在余下组处理时查看照片。`--check` 只额外生成检查图，不暂停发布。
- 首组、复杂轮廓或多主体场景，先执行 `submit $task --group 1 --hold`。当组有 `sam31` 提示时可用 `& ..\.venv-sam31\Scripts\python.exe -X utf8 -m tools.workflow submit $task --group 1 --checkpoint .\models\sam3.1_multiplex.pt --hold`。查看 `prepared` 下 `reports[].checks` 指向的缩略图。续跑可读 `prepared/check_XXXX/manifest.json`。独立分割和裁切命令用 `next` 的 `reviewed_list` 作为 `--list`。只有怀疑评分依据时才按 `docs/burst-crops.md` 抽查个别原尺寸局部。
- `pending` 时检查 `pending_group` 及待发布版本。抽查通过或排除导出故障后，用 `& $py -X utf8 -m tools.workflow publish $task --group 1` 发布，无需再分割和算分。若确需改选区或评分，修正工作稿后重交该组。成功发布前不跳到下一组。
- 修正已发布组时，含任务完成后，先 `next $task --group N`，再用 `submit $task --group N --replace`，需要抽查仍加 `--hold`。补切后重跑 `next`，使用本次返回的分段编号和帧号。外部请求从 `accepted_requests` 查旧版，按需修改副本再传 `--request`。返工保留基础组号与原分界，生成 `-R1` 或 `-R2-01` 等新目录。保留历史，勿直接改快照或进度，勿重交其他组。
- 仅当 `ready` 时运行 `& $py -X utf8 -m tools.workflow finalize $task` 校验和汇总。按最新 `final_groups.json` 中的完整 `group_name` 统计有效组和张数，避免把旧目录算进去。核对评分图和 EXIF。报告任务路径、评分目录、完成张数、有效组数和缺失项。未完成时说明下一组或待发布组及阻碍。更多边界见 `docs/workflow.md`。

比较时以最终组内 Tenengrad 为主，拉普拉斯方差辅助。Reblur 只作实验记录，不参与排名，也不用来打破平局。单张组的加权 100 只表示组内相对值，跨组不可比较。美学独立解释。除非用户另有要求，交给摄影师复核，不做淘汰、写回原片或 Lightroom 操作。
