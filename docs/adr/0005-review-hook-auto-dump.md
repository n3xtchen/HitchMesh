---
title: ADR-0005 只读 review 经 CLI 结束 Hook 自动落盘与三级兜底
status: Accepted
date: 2026-12-30
related:
  - docs/adr/0002-naming-and-contracts.md
  - docs/adr/0004-single-channel-wait.md
  - docs/adr/0006-orchestrator-modularization.md
  - docs/architecture.md
---

本决策演进 [ADR-0004](0004-single-channel-wait.md) 中的只读 `review` 落盘机制：保持 `review` 角色的 LLM 硬只读护栏不变，将主路径从 `hm wait` 终端屏幕抓取升级为 CLI 生命周期结束 Hook/Extension 确定性自动落盘（一期覆盖 `agy` 与 `pi`），并在 `hm wait` 中建立「磁盘新鲜产物 → Session Transcript 结构化提取 → `hc read` 终端抓屏」三级兜底。

## 1. 背景与问题

ADR-0004 通过 `hm wait --capture-review` 调用 `hc read --lines 700` 抓取终端输出并清洗代写 `review-r<N>.md`，解决了只读 `review` 无法主动写盘的问题，但仍存在三类固有脆弱点：

- **依赖 TUI 渲染与文本清洗**：屏幕抓取依赖 ANSI/TUI 装饰裁剪与 prompt 回显切分，CLI 升级 UI 样式或新增 CLI 时容易失配。
- **行数窗口截头风险**：长评审报告超出 `--read-lines` 窗口时可能截断头部标题与轮次信息。
- **写盘时机绑定在 `hm wait`**：人工交互或未带 `--capture-review` 等待时，磁盘上不会自动生成 `review-r<N>.md`。

## 2. 核心设计契约

### 2.1 严格作用域门控（不影响非 review 角色与普通终端）

- `review` 角色的 LLM 硬只读护栏保持不变（`agy --mode plan`、`pi --exclude-tools edit,write`、`claude --permission-mode plan`、`codex --sandbox read-only`）。
- `hm spawn` 仅在 `--role review` 且目标 `run_dir` 存在时，向子进程注入 `HM_ROLE=review` 与 `HM_RUN_DIR=<run_dir>`：优先探测 `hc run --env`；若 `hc run` 不支持 `--env`，对直接命令使用 `env HM_ROLE=review HM_RUN_DIR=<run_dir> ...` 包装，对命中 `hc` 模板（如默认 `reviewer`）的场景则经 `hc templates --json` 读取并安全展开模板命令（保留模板 `--mode plan` / `--model` 等参数）后再以 `env` 包装，仅对显式 `--template` 且命令不透明的场景输出告警并交由 `hm wait` 兜底。
- `dev` / `fix` / `coord` 及普通交互终端均不注入该环境变量；Hook/Extension 入口严格校验 `HM_ROLE == "review"`、`HM_RUN_DIR` 为有效目录且 `HC_TERMINAL_ID` 非空，其余场景一律零副作用 no-op，不影响现有 session record 记录逻辑。

### 2.2 动态轮次目标文件解析

为适配 R2+ 复工时活终端环境变量不可变，以及多 `review` worker 并行评审时的隔离需求，Hook/Extension 按以下优先级解析写入目标：

1. **按终端隔离指针**：`<HM_RUN_DIR>/.review-target.<safe_terminal_id>`（由 `hm spawn` / `hm wait` 按规范终端 ID 维护，并由 `hm wait` 在退出时（含超时/失败）通过 `finally` 清理其写入的指针；内容为直接相对文件名如 `review-r2.md`；严格校验防 `/`、`\`、`..`、符号链接指针、符号链接/悬空符号链接目标与目录穿越，非法指针按 fail-closed 拒写并记录 `error.log`；若标准轮次指针 `review-r<P>.md` 旧于目录内更新的 `review-prompt-r<N>.md`（`N > P` 且 `mtime` 更新），自动判定陈旧并切至 `review-r<N>.md`）。
2. **动态轮次扫描**：扫描 `<HM_RUN_DIR>/review-prompt-r<N>.md` 的最大整数轮次 `N`，映射到 `<HM_RUN_DIR>/review-r<N>.md`。
3. **通用次级指针兼容**：若无上述两项，检查 `<HM_RUN_DIR>/.review-target`（同样执行防目录穿越校验）。
4. **静默兜底**：均无法确定目标时，Hook 静默跳过，交由 `hm wait` 兜底。

### 2.3 主路径 Adapter 结束 Hook（一期：`agy` + `pi`）

- **`agy`**：`hm install hooks` 在 `hitchmesh-session` 分组中同步注册 `SessionStart`、`PreInvocation` 与 `Stop` 事件，`hm doctor` 同步校验；`hitchmesh/adapters/agy/hook.sh` 在 `hookEventName == "Stop"` 且通过作用域与嵌套子调用守卫后，从 `transcriptPath`（存在同目录 `transcript_full.jsonl` 时优先读取）提取最新一轮最后一条非空 assistant 文本并原子写入目标文件，始终向 stdout 输出 `{}` 并 exit 0。
- **`pi`**：`hitchmesh/adapters/pi/extension.ts` 在 `agent_end` 事件（保持 `tui` 模式与嵌套子调用守卫）中从 `event.messages`（回退 `ctx.sessionManager`）提取最新一轮最后一条非空 assistant 文本，使用临时文件 + `renameSync` 原子写入目标文件，所有异常捕获写入 `error.log`。

### 2.4 `hm wait` 三级兜底

非 `review` 角色行为保持 100% 不变；对 `review` 角色（`--capture-review` 或 `profile == "review"`），终端进入 `idle`/`done` 后按以下顺序收敛，并在 `--json` 的 `checks.capture_source` 中记录命中来源：

| 优先级 | `capture_source` | 行为 |
| --- | --- | --- |
| 1 | `"disk"` | 磁盘已存在新鲜且通过原生字段校验的 `review-r<N>.md`（优先复用 Hook 主路径产物），绝不覆写 |
| 2 | `"session_transcript"` | 经注入的 `TranscriptProvider` 端口（默认 `wiring.AdapterTranscriptProvider` → `hitchmesh.session.validate_record` → `adapters.get_adapter(agent).extract_last_assistant_text`）无损提取最新一轮 assistant 原始 Markdown 并校验 transcript `mtime > since_ts`、轮次、大小与原生结论字段，通过后原子落盘；当 `features.transcript_extract: false`、`HM_TRANSCRIPT_EXTRACT=0`、`HM_DISABLED_ADAPTERS` 禁用对应 agent 或未注入 `TranscriptProvider` 时，自动跳过 Tier-2 并降级至 Tier-3 `terminal_read` |
| 3 | `"terminal_read"` | 仅在无 Hook 产物且 Session Transcript 不可用或校验未通过时，降级执行 `hc read` 终端抓取与清洗校验；校验失败绝不覆写已有文件 |

> 注：当目标 `review-r<N>.md` 尚未存在时，`--profile review` 会自动触发 Tier 2/3 兜底；当磁盘上已存在陈旧（`mtime <= since_ts`）文件时，需显式传入 `--capture-review` 以触发覆盖式三级兜底（未传 `--capture-review` 时按普通验盘报错，避免误覆盖）。

## 3. 影响与后续演进

- 升级后需执行 `hm install hooks` 以在 `~/.gemini/config/hooks.json` 中补齐 `Stop` 事件与更新 `hm-session.ts`，并通过 `hm doctor` 验证。
- 后续接入 `claude` / `codex` 时，可按相同环境变量门控、目标文件解析契约与 `extract.py` 接口平滑扩展。
