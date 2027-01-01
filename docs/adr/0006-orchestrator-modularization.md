---
title: ADR-0006 编排核心零依赖模块化拆分与组合根架构
status: Accepted
date: 2026-12-31
related:
  - docs/adr/0001-repo-layout.md
  - docs/adr/0002-naming-and-contracts.md
  - docs/adr/0003-herdr-core-runtime.md
  - docs/adr/0004-single-channel-wait.md
  - docs/adr/0005-review-hook-auto-dump.md
  - docs/architecture.md
---

本决策承接 [ADR-0001](0001-repo-layout.md) 预留的后续演进，将原单文件 `hitchmesh/orchestrator.py` 拆分为零第三方依赖的分层包 `hitchmesh/orchestrator/`，在复用同包基础模块（`compat`/`config`/`paths`）保持单一真源的前提下，通过端口协议（`ports.py` / `hooks.py`）与组合根 `hitchmesh/wiring.py` 实现外部实现与可选模块的依赖倒置，并同步收口 `features` 功能开关、可选模块降级、并发文件锁与安全删除守卫。

| 决策项 | 结论 |
| --- | --- |
| 编排核心边界 | `hitchmesh/orchestrator/` 保持运行时零第三方依赖；允许复用同包基础模块 `hitchmesh.compat`、`hitchmesh.config`、`hitchmesh.paths`（消除双份真相），但严禁直接导入 `herdr`/`session`/`bundle`/`case_store`/`adapters`/`wiring` 等外部实现或可选模块，由 `tests/test_optional_deps.py` 强制守护 |
| 依赖倒置端口 | 通过 `TerminalBackend`、`TranscriptProvider`（`ports.py`）与 `LifecycleHook`（`hooks.py`）解耦外部能力 |
| 组合根装配 | 新增 `hitchmesh/wiring.py`，在 `hitchmesh/cli.py` 启动时调用 `configure_default_orchestrator()` 注入默认实现 |
| 功能开关与降级 | `config.json` 新增顶层 `features` 节（`archive` 默认关闭 opt-in，`transcript_extract` 默认开启）；可选模块缺失时告警并降级 |
| 兼容边界收口 | 通过复用 `compat.py` / `config.py` / `paths.py` 保持全仓单一真源（统一环境变量、标签、路径与配置读兼容窗口），写入侧始终输出规范新契约（`hm.*` / `.hm-runs/`） |
| 并发与删除安全 | `meta.json`/`index.json` 读写加 `fcntl.flock` 排他锁并原子写入；删除前强制 `assert_safe_rmtree_target` 校验 `.git` 与受管标记 |

## 1. 背景与痛点

完成 [ADR-0001](0001-repo-layout.md) 与 [ADR-0002](0002-naming-and-contracts.md) 后，原 `hitchmesh/orchestrator.py` 单文件持续膨胀至 3,000+ 行，暴露四类结构性问题：

- **职责高度混杂**：常量与配置解析、工作区与索引读写、多 CLI 命令组装、产物校验与三级兜底、`init/spawn/wait/status/cleanup/list/prune` 七个子命令全部堆叠在单文件内，改动任一环节都需要通读全文件。
- **直接耦合外围模块**：编排核心直接导入 `herdr.py`、`bundle.py`、`case_store.py`、`session.py`、`adapters`、`config.py`、`paths.py` 与 `compat.py`，既难以替换为其他终端后端（如未来适配 Rex 或测试替身），也导致归档/提取等可选模块异常时波及核心编排。
- **归档默认行为与开关边界模糊**：原先缺少统一的 `features` 配置节，归档软钩子默认触发且难以精细控制；Adapter 禁用与可选模块缺失缺少统一降级契约。
- **并发状态写与自定义目录清理风险**：多子进程并发 `hm spawn` / `hm cleanup` 时同时读写 `meta.json` 或 `index.json` 存在竞态丢失；`--run-dir` 指向自定义目录或含 `.git` 目录时缺少硬性删除护栏。

## 2. 备选方案与取舍

| 方案 | 形态 | 优点 | 缺点 | 结论 |
| --- | --- | --- | --- | --- |
| A | 仅按子命令拆分 `orchestrator/`，保留对同级 `hitchmesh.*` 的直接导入 | 拆分工作量较小 | 依赖方向仍然僵硬；无法独立隔离测试编排核心；可选模块与旧兼容逻辑继续渗透进核心 | 不采纳 |
| B | `orchestrator/` 零第三方依赖分层（复用同包 `compat`/`config`/`paths` 单一真源）+ `ports.py`/`hooks.py` 端口协议 + `wiring.py` 组合根注入 | 依赖方向单向清晰，可替换终端后端与提取器，可选模块天然可裁剪与降级，避免配置与兼容逻辑双份真相 | 需要引入组合根装配与 `features` 开关，并在 `__init__.py` 保留过渡期符号重导出 | **采纳** |

## 3. 核心架构决策

### 3.1 `hitchmesh/orchestrator/` 分层结构

将编排核心拆分为无环分层包结构：运行时零第三方依赖，允许复用同包基础模块 `hitchmesh.compat`、`hitchmesh.config`、`hitchmesh.paths`，但严禁直接导入终端后端、会话提取或归档等外部/可选模块：

- `common.py`：复用 `compat`/`config`/`paths` 的常量与配置加载（将 `ConfigError` 统一映射为 `LauncherError`），并提供编排专用正则、`LauncherError` 与 `_atomic_write_text` 原子写入。
- `ports.py`：`TerminalBackend` 与 `TranscriptProvider` 协议定义、全局注入注册表及 `get_current_terminal_id()` 统一查询入口。
- `hooks.py`：`LifecycleHook` 协议（`on_task_init`、`on_worker_spawn`、`on_task_cleanup`）与非阻断事件分发器（单钩子异常仅输出 stderr warning）。
- `workspace.py`：运行目录解析、`assert_safe_rmtree_target`、`meta.json`、`index.json`、`.review-target.<safe_tid>` 指针与 `scan_run_entries`。
- `cli_builder.py`：编排配置加载、调用方 CLI/模型推断与多 CLI（`agy`/`pi`/`claude`/`codex`）命令参数组装。
- `artifacts.py`：产物存在性/新鲜度/原生终态字段校验（`validate_artifact_content`）及经 `TranscriptProvider` 的 Tier-2 提取调度。
- `commands/{init,spawn,wait,status,cleanup,runs}.py`：各子命令实现（`runs.py` 承载 `list` 与 `prune`）。
- `parser.py`：顶层 argparse 参数定义与 `main()` 入口。
- `__init__.py`：对外提供 `configure(backend=..., transcript_provider=..., lifecycle_hooks=...)` 装配入口，并保留既有测试所需的过渡期符号重导出。

### 3.2 组合根 `hitchmesh/wiring.py`

在 `hitchmesh/cli.py` 执行编排命令前调用 `wiring.configure_default_orchestrator()`，统一装配三类默认实现：

- **`HerdrTerminalBackend`**：将 `hitchmesh/herdr.py` 适配为 `TerminalBackend`，把 `HerdrError` 转换为 `LauncherError`。
- **`AdapterTranscriptProvider`**：组合 `hitchmesh/session.py` 与 `hitchmesh/adapters` 注册表（调用 `adapter.extract_last_assistant_text`），实现 `TranscriptProvider`。
- **`ArchiveLifecycleHook`**：通过 `importlib.import_module` 懒加载可选模块 `hitchmesh.bundle` 与 `hitchmesh.case_store`，在 `is_archive_enabled()` 为真时执行非阻断登记、会话 `bind` 与清理前归档；模块缺失或执行失败时仅打印 warning，不中断核心编排。

### 3.3 `features` 配置开关与可选模块降级

`config.json` 顶层合法节扩展为 `("orchestrator", "case_store", "features")`，其中 `features` 支持两项布尔开关：

| 开关 | 默认值 | 环境变量覆写 | 降级与回退规则 |
| --- | --- | --- | --- |
| `features.archive` | `false`（opt-in） | `HM_NO_ARCHIVE=1`（最高优先级关闭）> `HM_ARCHIVE=1/0` | 未显式配置时，若 `config.json` 存在 `case_store` 节（或旧 `hc-case-store/config.json` 存在）则自动回退启用，否则保持关闭 |
| `features.transcript_extract` | `true` | `HM_TRANSCRIPT_EXTRACT=1/0` | 关闭、未注入 `TranscriptProvider` 或对应 agent 被 `HM_DISABLED_ADAPTERS` 禁用时，自动跳过 Tier-2 并降级至 Tier-3 终端抓屏 |

同时，`hitchmesh/adapters/__init__.py` 采用容错懒加载：内置 Adapter 模块缺失时自动跳过，并支持通过逗号分隔的 `HM_DISABLED_ADAPTERS`（如 `HM_DISABLED_ADAPTERS=agy,pi`）按需禁用特定 Adapter。

### 3.4 兼容边界与单一真源

经奥卡姆评审收敛，原初版本在 `orchestrator/common.py` 与 `workspace.py` 中复制了 `compat.py`、`config.py` 与 `paths.py` 的环境变量/配置/临时目录枚举逻辑，造成双份真相。现行架构统一由 `compat.py` / `config.py` / `paths.py` 作为全仓单一真源：

- **`orchestrator/` 核心**：直接复用 `hitchmesh.compat`、`hitchmesh.config`、`hitchmesh.paths` 处理环境变量、统一配置加载、功能开关与临时运行目录枚举，写入侧始终输出规范新契约（`hm.*` / `.hm-runs/` / `~/.local/state/hitchmesh/index.json`）。
- **外部实现与可选模块**：`herdr.py`、`session.py`、`adapters/`、`bundle.py`、`case_store.py` 仍严格通过 `ports.py` / `hooks.py` 与 `wiring.py` 注入，不向 `orchestrator/` 反向渗透。

### 3.5 并发文件锁与安全删除守卫

- **并发锁**：`workspace.py` 提供基于 `fcntl.flock(LOCK_EX)` 的 `_file_lock` 上下文管理器，对 `meta.json`（`<run_dir>/.meta.json.lock`）与全局 `index.json`（`~/.local/state/hitchmesh/.index.json.lock`）的读-改-写周期加排他锁，并配合 `_atomic_write_text`（同目录临时文件 + `fsync` + `os.replace`）防止并发覆盖或半写损坏。
- **删除守卫**：`assert_safe_rmtree_target(target)` 在 `hm cleanup --clean-dir` 与 `hm prune` 执行递归删除前强制校验，拒绝删除：
    - 根目录 `/`、`$HOME`、`/tmp`、系统临时目录及各 `hm-runs` 容器目录本身；
    - 任何包含 `.git` 的目录；
    - 不在受管容器（`.hm-runs/` 或 `hm-runs/`）直接子级且缺少 `meta.json` 与 `task.md` 标记的自定义目录。

## 4. 影响与约束

- **隔离红线**：`hitchmesh/orchestrator/` 仅允许依赖 Python 标准库、同包基础模块 `hitchmesh.config`、`hitchmesh.paths` 与核心终端底座 `hitchmesh.herdr`，禁止直接导入 `session`/`bundle`/`case_store`/`adapters` 等可选模块，`tests/test_optional_deps.py` 在隔离环境下持续校验该约束。
- **后续演进（2027-01-01 补充）**：鉴于短期内 `herdr` 是唯一核心底座，且原 `TerminalBackend` 端口与 `wiring.py` 存在纯透传与 Herdr 契约泄漏（如 `detect_herdr_space`、`list_hc_templates`、`hc run` 原始命令），已移除 `hitchmesh/wiring.py` 与 `hitchmesh/orchestrator/ports.py`，将终端原语（`supports_env_injection`、`current_terminal_id`、`wait_terminal`、`read_terminal`、`kill_terminal`、`remove_terminal`）收回 `hitchmesh/herdr.py`，待接入第二个真实终端后端（如 Rex）时再按双后端最小交集重新抽象。
- **历史文档同步**：`README.md`、`AGENTS.md`、`docs/architecture.md`、[ADR-0001](0001-repo-layout.md)~[ADR-0005](0005-review-hook-auto-dump.md)、`docs/migration-from-hc.md` 与 `skills/hitchmesh/` 同步更新至新分层与契约。
