---
title: ADR-0003 基于 herdr-core 托管交互式终端作为唯一编排底座
status: Accepted
date: 2026-12-30
related:
  - docs/adr/0001-repo-layout.md
  - docs/adr/0002-naming-and-contracts.md
  - docs/adr/0004-single-channel-wait.md
  - docs/adr/0006-orchestrator-modularization.md
  - docs/architecture.md
---

本决策确立 HitchMesh 以 `herdr-core`（`hc`）作为唯一底层终端托管运行时，要求所有被编排的子代理在可观测、可接管的交互式终端会话中运行，禁用无头单次模式（如 `claude -p`、`pi -p`）与嵌套 `tmux`。

仓库包结构见 [ADR-0001](0001-repo-layout.md)；命名与外部契约边界见 [ADR-0002](0002-naming-and-contracts.md)；单通道等待与校验契约见 [ADR-0004](0004-single-channel-wait.md)；系统分层见 [architecture.md](../architecture.md)。

| 决策项 | 结论 |
| --- | --- |
| 底层终端控制面 | 统一托管于 `herdr-core`（`hc`），通过 `hm term` 与 `hitchmesh/herdr.py` 封装 |
| 交互形态 | 仅允许持久化交互式终端会话，禁用无头单次模式与嵌套 `tmux` |
| 状态观测与接管 | 依赖 `herdr-core` 的 `OSC 7501` 状态上报与 `attach` 实时接管能力 |
| 跨 Agent 编排 | 通过 `hitchmesh/orchestrator/cli_builder.py` 与角色模板收口不同 CLI 的只读、推理与模型参数（`hitchmesh/adapters/` 负责运行时会话接入与离线提取） |

## 1. 背景与痛点

编码 Agent 协作处理跨模块任务时，常需要并行或串联拉起多个隔离角色（`coord`、`dev`、`review`、`fix`）。直接采用编码 Agent 内置子代理、后台子进程或临时 Shell 拼装，会暴露四类结构性问题：

- **黑盒执行、无法接管**：后台子进程或无头模式下无法实时观察屏幕输出，遇到阻塞弹窗或方向偏差时难以中途介入追问。
- **无法跨 Agent 编排**：单个 CLI 内置子代理绑定自身运行时，难以在同一任务内组合不同 CLI 与模型（例如用高推理模型独立只读评审）。
- **状态监控缺位**：通用终端复用器（如嵌套 `tmux`）缺少结构化运行状态协议，上层编排器只能靠脆弱的屏幕轮询猜测子代理是否空闲或阻塞。
- **参数与隔离割裂**：`agy`、`pi`、`claude`、`codex` 的只读护栏与推理强度参数各不相同，交由 LLM 临时拼装命令容易漂移或越权。

## 2. 备选方案与取舍

| 方案 | 形态 | 优点 | 缺点 | 结论 |
| --- | --- | --- | --- | --- |
| A | 无头后台子进程（`claude -p`、`pi -p` 等） | 启动与输出捕获简单，无终端状态管理成本 | 失去实时可观测性与人工 `attach` 接管能力；无法保留多轮活会话与 Prompt Cache；无 `OSC 7501` 状态上报 | 不采纳 |
| B | 嵌套 `tmux` 会话 | 支持分屏、持久化与人工附着 | 需额外维护会话命名、嵌套按键冲突与屏幕状态轮询；与 `herdr-app` 原生桌面可视化割裂 | 不采纳 |
| C | 基于 `herdr-core`（`hc`）构建编排封装（`hm`） | 终端持久化、`attach` 接管、标签索引与 `OSC 7501` 状态上报由 `herdr-core` 统一提供；天然打通 `herdr-app` 桌面端看板 | 引入对 `herdr-core` 运行时生命周期与终端等待语义的依赖 | **采纳** |

## 3. 决策与理由

选用 `herdr-core` 作为唯一终端托管底座，在 `hitchmesh/herdr.py`、`hitchmesh/wiring.py`（`TerminalBackend` 默认实现）与 `hitchmesh/orchestrator/` 之上收口全部编排操作：

- **全程可观测与可随时接管**：每个子代理运行在带 `hm.task` / `hm.role` 标签的托管终端中，开发者可随时通过终端或 `herdr-app` 桌面端查看进度、附着介入，而无需中断编排链路。
- **跨 CLI 与活会话复用**：同一任务内可自由混编不同 Agent CLI 与模型档位；后续轮次可直接向存活终端派发增量指令，保留上下文与 Prompt Cache。
- **声明式入口降低 LLM 误操作**：所有初始化、拉起、等待、巡检与清理动作收口为确定性子命令（`hm init` / `spawn` / `wait` / `status` / `term` / `cleanup`），并结合角色模板（`coord`、`dev`、`fix`、`review`）消除手拼参数漂移。

## 4. 影响与约束

- **运行时前置依赖**：目标环境需安装并运行 `herdr-core`（`hc`），`hm doctor` 负责校验 socket 与 `hc` 可用性。
- **等待语义收口**：依赖 `herdr-core` 的状态事件与终端读取能力，因此需在编排层补齐防竞态等待与瞬态告警去抖机制（见 [ADR-0004](0004-single-channel-wait.md)）。
- **禁止绕过封装**：Agent 侧统一通过 `hm`（含 `hm term`）操作终端，不再直接拼接无头子进程或嵌套 `tmux` 会话。
