# AI 选片 · 开发交接

更新于 2026-12-31。当前主线已支持从 JPEG / 8 位静态 PNG 连拍到逐组导出全尺寸评分副本。目标是帮助摄影师比较同一拍摄意图下指定部位的细节，由摄影师最终取舍。

## 从哪里接手

| 任务 | 入口 |
| --- | --- |
| 了解技术方案和设计取舍 | [设计索引](design/README.md) → [架构与数据流](design/architecture.md) → 对应模块和决策记录 |
| 运行或接续选片 | [仓库入口](.agents/skills/cull-bursts/SKILL.md)、[指令模板](examples/codex_prompts.md)、[工作流命令](docs/workflow.md) |
| 检查工具、环境和示例 | [项目说明](README.md)、[工具索引](tools/README.md)、[示例清单](examples/burst_list.example.txt) |
| 调整题材判断 | [摄影知识库](spec/README.md)。用户明确的拍摄意图和偏好优先 |
| 查实拍证据或历史批次 | [验证记录](design/validation.md)。历史组号只对对应清单有效 |

本地仓库 `D:\AICulling\ai-culling`，分支 `main`。新开发会话先用 `git status --short --branch` 和 `git log -3 --oneline` 核对最新变更。开发或讨论设计时无需启动选片。仓库维护唯一的全局调用入口，用户目录通过链接指向它。换机按 [Windows 全局使用](README.md#windows-全局使用)重建环境和链接。

## 当前实现与约束

- **原片只读。** 逐张查看转正的独立缩略图。锐度在本地读取全分辨率原片，必要时抽查原像素。核心接口为命令行和 JSON，不绑定特定视觉语言模型。
- **所有 Agent 都遵守[逐帧独立标注](docs/workflow.md#逐帧独立标注)。** 自己指定的框、点、裁切、排除线、主参考特征和失败补标均须看目标帧独立判断。可以复用语义、ID 和权重，禁止组内或跨组复制、变换、插值或批量推算坐标。按组抽查不能代替逐帧判断。
- **区域与定位。** 工作流优先用[紧凑草稿](docs/workflow.md#紧凑标注)和扁平顶点。Direct 和可选 SAM 3.1 可混用。逐张独立分割，同帧统一扣除排除区。稳定部位只交给[本地 D](design/feature-localization.md)跨帧定位，主参考自主选择，最多一次内侧邻帧重试。`key_review` 由 Agent 逐项看图补标。
- **评分和发布。** 先初分，再按拍摄意图和主体相似度补切。仅在最终组内排名。Tenengrad 为主，拉普拉斯方差辅助复核，[Reblur 暂停参与决策](design/decisions/001-reblur.md)。美学独立记录。初始组完成即发布，返工保留永久序号与历史版本。`finalize` 只校验和汇总有效结果。
- **续跑和监控。** 接手任务用 `status` 核对状态。严格只读观察时只读已有文件，避免实例化工作流触发恢复。详见[状态与发布](design/workflow.md)。

## 最近验证与下一步

- 第二次整批试跑 `261230-007` 覆盖 562 张、63 个初始组、68 个最终组。此后更新了定位、EXIF 保留和紧凑标注。新版第 58 组回放复用 20 张既有 SAM 蒙版，17 个模板、323 个定位目标，2 个经重试通过，0 个补标。尚未用全部新改动重跑整批。
- 原始样本在 `..\sample`。历史归档在 `..\archive\2026-12-30`，第 58 组回放在 `..\subject-key-lab\compact_g58`。旧的中止任务已放弃。新整批验收另选未占用的任务和输出目录。
- 基础环境为仓库内 `.venv`，可选推理环境 `..\.venv-sam31`，官方权重 `models\sam3.1_multiplex.pt`。在仓库根目录运行 `.\.venv\Scripts\python.exe -m unittest discover -s tests`。测试可离线运行，不代表当前模型环境已经实测。
- 下一步优先用更多题材做同部位盲测，核对误匹配、遮挡、边缘保留、权重和噪声影响。新增实测写入[验证记录](design/validation.md)，稳定算法维护在 `design/`。

## 未实现或待讨论

- 独立推荐清单 `selection_list.txt`、推荐理由的存储方式、每组保留数量、单张组和并列处理尚未定案。当前的分组和评分清单不等同于推荐清单。
- RAW（含 NEF）转 JPEG、Lightroom Classic 导出与旗标或评级回写、MCP 服务及预览缓存策略均未落地。第一阶段工具可独立使用。
- 热力图、相机 AF 点叠加和 2–4 格同步放大仍是待评估需求。
