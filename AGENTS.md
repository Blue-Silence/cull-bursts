# AI 选片

用户要求实际处理照片目录、续跑选片或修正评分时，先读 [.agents/skills/cull-bursts/SKILL.md](.agents/skills/cull-bursts/SKILL.md)，按 [工作流](docs/workflow.md) 执行。若用户级 `$cull-bursts` 和仓库入口解析到同一项目，按本仓库版本执行一次。已有任务从 `status` 和 `next` 接手。原片只读，锐度在本地计算。

所有 Agent 都遵守[逐帧独立标注](docs/workflow.md#逐帧独立标注)。复用特征语义和权重，禁止从其他帧推算坐标。跨帧定位由工作流内置的 D 完成，失败后直接看目标帧独立补标。

仅讨论设计或开发项目时，从 [PROJECT_CONTEXT.md](PROJECT_CONTEXT.md) 了解进度。不要因此启动整批选片。
