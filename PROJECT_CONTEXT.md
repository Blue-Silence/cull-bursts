# AI 选片 · 开发交接

更新于 2027-01-01。当前主线已支持从 JPEG / 8 位静态 PNG 连拍到逐组导出全尺寸评分副本。目标是帮助摄影师比较同一拍摄意图下指定部位的细节，由摄影师最终取舍。

## 从哪里接手

| 任务 | 入口 |
| --- | --- |
| 了解技术方案和设计取舍 | [设计索引](design/README.md) → [架构与数据流](design/architecture.md) → 对应模块和决策记录 |
| 运行或接续选片 | [仓库入口](.agents/skills/cull-bursts/SKILL.md)、[指令模板](examples/codex_prompts.md)、[工作流命令](docs/workflow.md) |
| 检查工具、环境和示例 | [项目说明](README.md)、[工具索引](tools/README.md)、[示例清单](examples/burst_list.example.txt) |
| 人工选片后复制 NEF | [CopySelectedNEF 编译与使用](tools/CopySelectedNEF/README.md) · [匹配与校验](design/export.md#人工选片后复制-nef)。独立 Windows 工具，按已选 JPG 查找原片，不参与 RAW 解码或选片调度 |
| 调整题材判断 | [摄影知识库](spec/README.md)。用户明确的拍摄意图和偏好优先 |
| 查实拍证据或历史批次 | [验证记录](design/validation.md)。历史组号只对对应清单有效 |

本地仓库 `D:\AICulling\ai-culling`，分支 `main`。新开发会话先用 `git status --short --branch` 和 `git log -3 --oneline` 核对最新变更。开发或讨论设计时无需启动选片。仓库维护唯一的全局调用入口，用户目录通过链接指向它。换机按 [Windows 全局使用](README.md#windows-全局使用)重建环境和链接。

## 当前实现与约束

- **选片工具。** 所有执行者遵守[白名单](docs/workflow.md#选片工具白名单)。仅用内置终端、文件读写、图片查看和项目 Python/SAM 环境，主 Agent 另可调度 Subagent。禁用 MCP、Node.js、浏览器及间接调用。该约束不改变宿主审批策略。
- **原片只读。** 逐张查看转正的独立缩略图。锐度在本地读取全分辨率原片，必要时抽查原像素。核心接口为命令行和 JSON，不绑定特定视觉语言模型。
- **所有 Agent 都遵守[逐帧独立标注](docs/workflow.md#逐帧独立标注)。** 自己指定的框、点、裁切、排除线、主参考特征和失败补标均须看目标帧独立判断。可以复用语义、ID 和权重，禁止组内或跨组复制、变换、插值或批量推算坐标。按组抽查不能代替逐帧判断。
- **Key 选择与权重。** 所有题材都按[有效细节](spec/general.md#有效细节原则)和[信息独立性](spec/general.md#信息独立性原则)保留可比部位。标注时让[选区边界](spec/general.md#选区边界与跨帧可比性)尽量避开高反差结构，给跨帧定位留出余量。Agent [按拍摄意图分配权重](spec/general.md#按拍摄意图分配权重)，主次分明时用整数拉开比例，区间仅供参考。提交前按段核对核心和辅助特征的合计占比、漏选和重复加权。某帧失焦但仍能定位时保留原部位和权重。评分仍按原比例归一化、线性加权。
- **区域与定位。** 工作流优先用[紧凑草稿](docs/workflow.md#紧凑标注)和扁平顶点。Direct 和可选 SAM 3.1 可混用。逐张独立分割，同帧统一扣除排除区。稳定部位只交给[本地 D](design/feature-localization.md)跨帧定位，默认[两轮标注](design/decisions/005-reference-prescore.md)。第一轮只填 `locate_keys.subject` 和各帧主体、排除区，`key_reference` 每段只推荐一张主体最锐的预览。Agent 可改选同段其他帧。第二轮补实际参考帧、模板及权重，复用主体蒙版。标注与[模板核对](design/decisions/006-template-review.md)禁止二次缩小。`reference_review` 每段只画实际主参考一张，Agent 逐项核实后以 `--approve-reference` 确认，再启动 D。定位最多一次内侧邻帧重试。`key_review` 由 Agent 逐项看图补标。
- **评分和发布。** 先初分，再按拍摄意图和主体相似度补切。仅在最终组内排名。Tenengrad 为主，拉普拉斯方差辅助复核，[Reblur 暂停参与决策](design/decisions/001-reblur.md)。美学独立记录。初始组完成即发布，返工保留永久序号与历史版本。`finalize` 只校验和汇总有效结果。
- **组内推荐。** 新任务默认在每个最终多张组给 1 张首选，算上备选累计 25%，再含次备选累计 50%。比例可调。评分后若 `pending` 带 `selection_file`，Agent 读 `selection_context` 填档位与理由并立即发布。单张跳过，可选 `--no-selection`。见[决策 007](design/decisions/007-selections.md)。
- **评分图。** 推荐在左上角占一行，同时写入 EXIF、XMP 和 JSON。汇总的 `selection_list.txt` 仅含有效版本。部位标签在扣除排除区前的主体和 Key 并集之外就近摆放，无空位才最小化遮挡。 Key 名称后显示归一化权重。缺少正权重部位时左上角红条列出缺失比例与部位，默认等权时用黄条提示。见[显示规则](design/export.md#重点标签与缺失提示)。评分和排名规则未变。
- **分批与交接。** 主 Agent 初始化并[每 10 个初始组](design/decisions/008-serial-batches.md)新建无父对话历史的 Subagent，串行执行。子任务独立读规范，逐组完成全部子组再发布。主 Agent 等待时只读已有文件。确认上一执行者和命令已退出后用 `status` 接手，优先恢复 `pending_group`，仅派原范围的剩余组。仅主 Agent 在 `ready` 时汇总。详见[中断处理](docs/workflow.md#串行交接与恢复)。

## 最近验证与下一步

- CopySelectedNEF 使用系统 `File.Copy`，复制完成后独立读取原片和副本计算 SHA-256。已在 PowerShell 7 编译。实拍只读预览中，128 张已选 JPG 在 562 张 NEF 中均有唯一匹配。临时样本验证了只读原片、同名冲突、重复运行和校验失败清理。另在临时测试版中故意改写副本，确认程序拒绝损坏的文件。
- [第四轮试跑](design/validation.md#第四轮整批选片与交接验证)已用原调度完成 562 张、63 个初始组和 68 个最终组。新调度已验证独立上下文的串行创建，尚待整批实拍验收。下列回放记录描述各自当时的验证范围。
- [组内推荐实拍回放](design/validation.md#组内推荐与标签避让)覆盖第三轮 4 个初始组、47 张、5 个最终组。默认选出 5 张首选、8 张备选、11 张次备选。复用已确认的模板与原有 SAM 蒙版，尚未在整批新标注上验收。
- [主参考核对回放](design/validation.md#主参考模板核对)覆盖第三轮 50 段。只测了生成、确认和回放路径，尚未整批验证 Agent 看图耗时与漏检率。
- [主参考预评分](design/validation.md#主参考预评分)与完整评分器在第三轮 413 张原片上逐张一致。另以第 22 段 3 张原片实测两轮标注、SAM 复用、D 补标和发布汇总。尚未整批验证新流程，推荐最锐帧不保证减少补标。
- 第三轮试跑 `261231-773` 的[权重对照](design/validation.md#相对权重对照)覆盖前 50 个初始组、54 个最终组、413 张。只复用已有测量值，尚未评估新指引下 Agent 自主选用整数比例的效果。
- [次要细节保留复测](design/validation.md#次要细节保留复测)覆盖 4 组 32 张，复用既有蒙版和候选框，四组加权第一名均未变。第 58 组补回机身条纹和机轮后共 13 项，247 处定位全部通过。尚未验证全新标注时的漏选率。
- 第 58 组用既有评分和蒙版重新渲染 DSC_5957 全尺寸 JPEG，核对权重及排名。另在内存中移除 DSC_5948 的尾标测试缺失提示，未改历史记录或重跑整批。
- 第二次整批试跑 `261230-007` 覆盖 562 张、63 个初始组、68 个最终组。此后更新了定位、EXIF 保留和紧凑标注。此前的几何简化回放在第 58 组复用 20 张既有 SAM 蒙版，17 个模板、323 个定位目标，2 个经重试通过，0 个补标。尚未用全部新改动重跑整批。
- 原始样本在 `..\sample`。历史归档在 `..\archive\2026-12-30`，第 58 组回放在 `..\subject-key-lab\compact_g58`。旧的中止任务已放弃。新整批验收另选未占用的任务和输出目录。
- 基础环境为仓库内 `.venv`，可选推理环境 `..\.venv-sam31`，官方权重 `models\sam3.1_multiplex.pt`。在仓库根目录运行 `.\.venv\Scripts\python.exe -m unittest discover -s tests`。测试可离线运行，不代表当前模型环境已经实测。
- 下一步优先用更多题材做同部位盲测，核对误匹配、遮挡、边缘保留、权重和噪声影响。新增实测写入[验证记录](design/validation.md)，稳定算法维护在 `design/`。

## 未实现或待讨论

- RAW（含 NEF）转 JPEG、Lightroom Classic 导出与旗标或评级回写、MCP 服务及预览缓存策略均未落地。第一阶段工具可独立使用。
- 热力图、相机 AF 点叠加和 2–4 格同步放大仍是待评估需求。
