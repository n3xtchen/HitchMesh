---
title: HitchMesh 系统架构与路径规范
date: 2026-12-29
status: Active
related:
  - docs/adr/0001-repo-layout.md
  - docs/adr/0002-naming-and-contracts.md
  - docs/adr/0003-herdr-core-runtime.md
  - docs/adr/0004-single-channel-wait.md
  - docs/adr/0005-review-hook-auto-dump.md
  - docs/adr/0006-orchestrator-modularization.md
  - docs/migration-from-hc.md
---

本文档描述 HitchMesh 重构后的目标架构（对应 [ADR-0001](adr/0001-repo-layout.md)、[ADR-0002](adr/0002-naming-and-contracts.md)、[ADR-0003](adr/0003-herdr-core-runtime.md)、[ADR-0004](adr/0004-single-channel-wait.md)、[ADR-0005](adr/0005-review-hook-auto-dump.md) 与 [ADR-0006](adr/0006-orchestrator-modularization.md)），覆盖组件分层、命令路由、数据流、Adapter 扩展协议、XDG 路径规范、安全/并发契约与构建校验入口。

## 1. 系统分层与依赖方向

HitchMesh 围绕 `herdr-core`（终端控制面）与 `herdr-app`（原生桌面端）构建多 Agent 编排、会话采集与案例归档能力，运行时零第三方 Python 依赖（要求 Python >= 3.10）。

```mermaid
flowchart TD
    subgraph Entry["入口层"]
        Skill["skills/hitchmesh (薄声明层)"]
        Human["人类终端 / Makefile"]
        Mod["mods/hitchmesh-handoff (herdr-app Mod)"]
    end

    CLI["bin/hm -> hitchmesh.cli"]
    Wiring["wiring.py (组合根)"]

    subgraph Core["编排核心 (零外部依赖)"]
        Orch["orchestrator/ (ports / hooks / workspace / cli_builder / artifacts / commands)"]
    end

    subgraph Pipeline["数据管线与运维"]
        Case["case_store.py"]
        Bundle["bundle.py"]
        Sess["session.py"]
        Ops["ops/ (install / doctor / migrate)"]
    end

    subgraph Base["基础与适配层"]
        Herdr["herdr.py (hm term / hc 封装)"]
        Shared["paths.py / config.py / compat.py"]
        AdapReg["adapters/ (容错注册表)"]
        Agy["adapters/agy (hook.sh + extract.py)"]
        Pi["adapters/pi (extension.ts + extract.py)"]
    end

    HC["herdr-core (hc)"]

    Skill --> CLI
    Human --> CLI
    CLI --> Wiring
    CLI --> Pipeline
    CLI --> Herdr
    CLI --> AdapReg

    Wiring --> Orch
    Wiring --> Herdr
    Wiring --> Sess
    Wiring --> AdapReg
    Wiring --> Shared
    Wiring -. 懒加载/可选 .-> Bundle
    Wiring -. 懒加载/可选 .-> Case

    Case --> Bundle
    Bundle --> Sess
    Bundle --> AdapReg
    Ops --> AdapReg
    Pipeline --> Shared

    Herdr --> HC
    AdapReg --> Agy
    AdapReg --> Pi

    Mod -. 读索引与运行产物 .-> Shared
    Mod -. 读活终端标签 .-> HC
```

依赖约束：

- `skills/` 不得包含核心引擎代码，仅通过 `PATH` 中的 `hm` 与控制面交互。
- `hitchmesh/orchestrator/` 仅依赖 Python 标准库与包内子模块，严禁反向导入同级 `hitchmesh.*`（由 `tests/test_optional_deps.py` 强制验证）；外部能力通过 `ports.py`（`TerminalBackend`、`TranscriptProvider`）与 `hooks.py`（`LifecycleHook`）端口协议由组合根 `hitchmesh/wiring.py` 注入，缺失可选模块时静默告警并降级。
- `hitchmesh/` 内部所有模块间调用均为 Python `import`，禁止以 `subprocess` 拼接仓内脚本路径。
- 对 `herdr-core`（`hc`）的所有外部子进程调用收敛在 `hitchmesh/herdr.py`。
- 对旧 `hc-*` 契约的读兼容逻辑收敛在 `hitchmesh/compat.py` 与 Mod 的单一辅助函数（`orchestrator/` 本身仅消费规范新契约，活终端 `hc.*` 标签经 `herdr.py` 兼容）。

## 2. 命令路由

`bin/hm` 将仓库根目录加入 `sys.path` 后调用 `hitchmesh.cli:main`，同时支持 `python -m hitchmesh` 调用。

| 命令 | 实现模块 | 职责 |
| --- | --- | --- |
| `hm init / spawn / wait / status / cleanup / list / prune` | `hitchmesh.orchestrator`（经 `hitchmesh.wiring` 装配） | 任务目录初始化、拉起子 Agent、等待、状态巡检与清理 |
| `hm term <send / read / keys / attach / wait / get / kill / rm / templates / ls>` | `hitchmesh.herdr` | 透传底层 `hc` 命令；首参含 `/` 时按 `<task>/<role>[/<worker>]` 解析为终端 ID |
| `hm session get` | `hitchmesh.session` | 按终端 ID 查询当前运行的 Agent 会话 ID |
| `hm bundle <bind / inspect / pack>` | `hitchmesh.bundle` | 持久化绑定终端会话并打包运行产物与 `case.json` |
| `hm case <register / archive / upload-one / sweep / list / pull / ledger>` | `hitchmesh.case_store` | 本地案例暂存、通过 `rclone` 归档至远端并维护台账 |
| `hm extract <agent> <subcommand>` | `hitchmesh.adapters.<agent>.extract` | 从外部 Agent 本地存储提取离线会话记录 |
| `hm install / uninstall [cli / hooks / mods / skills] [--dry-run]` | `hitchmesh.ops.install` | 部署或卸载四类外部落点，无参时处理全部组件 |
| `hm doctor` | `hitchmesh.ops.doctor` | 只读检查全部落点、软链、`hooks.json`、`hc` 可用性与旧契约残留 |
| `hm migrate --from-hc [--dry-run / --rollback <backup-id>]` | `hitchmesh.ops.migrate` | 盘点、备份、合并配置与切换旧 `hc-*` 环境 |
| `hm version` | `hitchmesh.cli` | 输出版本号、仓库 commit 与当前运行模式 |

## 3. 核心数据流

一次典型多 Agent 任务的数据流分为 4 个阶段：

1. **编排启动**：调用方执行 `hm init` 与 `hm spawn`，`hitchmesh/cli.py` 先调用 `wiring.configure_default_orchestrator()` 注入默认实现，随后 `hitchmesh/orchestrator/` 在 `<repo>/.hm-runs/<task-id>/`（非 Git 目录回退到 `${XDG_RUNTIME_DIR:-/tmp}/hm-runs/<task-id>/`）写入 `meta.json`，更新全局索引 `${XDG_STATE_HOME:-~/.local/state}/hitchmesh/index.json`，并经 `TerminalBackend`（默认 `wiring.HerdrTerminalBackend` → `herdr.py`）调用 `hc run` 启动子 Agent 终端，打上 `hm.task` / `hm.role` / `hm.parent` / `hm.worker` / `hm.round` 标签。
2. **运行时会话捕获与只读 review 自动落盘**：子 Agent 在 `hc` 终端启动后，已安装的运行时接入资产（`agy` 的 `hook.sh`、`pi` 的 `extension.ts`）读取 `HC_TERMINAL_ID` 与 `HC_TERMINAL_SOCKET`，将 `{agent, session_id, ...}` 原子写入 `${XDG_CACHE_HOME:-~/.cache}/hitchmesh/sessions/<sock_hash>__<terminal_id>.json`。对于由 `hm spawn --role review` 注入 `HM_ROLE=review` 与 `HM_RUN_DIR` 的只读评审终端，轮次结束时经 `agy` `Stop` Hook 或 `pi` `agent_end` Extension 自动将本轮最终 assistant 回复原子落盘至 `<HM_RUN_DIR>/review-r<N>.md`；`hm wait` 按「磁盘新鲜产物 → `TranscriptProvider`（默认 `wiring.AdapterTranscriptProvider`）结构化提取 → `hc read` 终端抓屏」三级兜底收敛（见 [ADR-0005](adr/0005-review-hook-auto-dump.md)）；当 `features.transcript_extract: false`、`HM_TRANSCRIPT_EXTRACT=0`、`HM_DISABLED_ADAPTERS` 禁用对应 agent 或未注入 `TranscriptProvider` 时自动跳过 Tier-2 并降级至终端抓屏。
3. **打包与归档**：任务推进或收尾时，`wiring.ArchiveLifecycleHook` 按 opt-in 开关（`is_archive_enabled()`）懒加载可选模块 `bundle.py` 与 `case_store.py`（模块缺失或执行失败仅输出 warning 并跳过，不阻塞核心编排）。启用后，`bundle.py` 调用 `session.py` 查询活终端对应的会话 ID 并写入运行目录的 `sessions.json`，随后遍历 Adapter 注册表提取完整会话记录，产出包含 `case.json`（含 `hitchmesh` 版本元信息）的案例包；`case_store.py` 负责落本地暂存、经 `rclone` 上传远端并同步本地台账。
4. **桌面端可视化**：`mods/hitchmesh-handoff` 在 `herdr-app` 内读取全局任务索引、运行目录产物与活终端标签，将任务树、轮次与评审结论呈现到侧边面板。

## 4. Adapter 协议与扩展方式

每个外部 Agent 的运行时接入资产与离线会话提取器内聚在 `hitchmesh/adapters/<agent>/`，实现 `hitchmesh/adapters/base.py` 定义的协议：

```python
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol


@dataclass(frozen=True)
class InstallAsset:
    source: Path
    target_kind: str        # "agy-hook" / "pi-extension" / 后续扩展类型
    target_name: str


class Adapter(Protocol):
    name: str                                                   # "agy" / "pi" / 后续 "claude" / "codex"
    dir_flag: str                                               # 供 bundle 传递离线提取目录参数
    missing_status: str                                         # 会话文件缺失时的状态标识
    missing_hint: str                                           # 会话文件缺失时的提示文案

    def extract_cli(self, argv: list[str]) -> int: ...          # hm extract <name> 入口

    def extract_last_assistant_text(
        self, session_id: str, *, min_mtime: float | None = None
    ) -> str | None: ...                                        # 供 TranscriptProvider Tier-2 提取

    def collect_session(self, run_dir: Path, meta: dict[str, Any]) -> dict[str, Any] | None: ...  # 供 bundle 采集会话

    def runtime_assets(self) -> list[InstallAsset]: ...         # 供 hm install hooks 部署
```

`hitchmesh/adapters/__init__.py` 采用容错懒加载注册表：单个内置 Adapter 模块缺失（`ImportError`）时自动跳过，不影响其余 Adapter 与核心编排；运行时也可通过逗号分隔的 `HM_DISABLED_ADAPTERS`（如 `HM_DISABLED_ADAPTERS=agy,pi`）显式禁用指定 Adapter。

接入新 Agent（如 `claude`、`codex`）的步骤：

1. 新建 `hitchmesh/adapters/<agent>/`，实现 `__init__.py`、`extract.py` 及所需的运行时 Hook/Extension 文件。
2. 在 `hitchmesh/adapters/__init__.py` 的注册表中登记一行。
3. 在 `tests/adapters/test_<agent>_extract.py` 补充提取与解析测试。

完成上述三步后，`hm extract <agent>`、`bundle.py` 会话采集与 `hm install hooks` 自动识别新 Adapter，无需修改核心模块代码。

## 5. XDG 路径与外部安装矩阵

所有运行时路径由 `hitchmesh/paths.py` 统一解析，优先读取显式环境变量，其次 `XDG_*`，最后回退标准默认目录。

### 5.1 运行时数据路径

| 用途 | 环境变量覆写 | XDG 默认路径 |
| --- | --- | --- |
| 统一配置文件 | `HM_CONFIG` | `${XDG_CONFIG_HOME:-~/.config}/hitchmesh/config.json` |
| 全局任务索引 | `HM_INDEX_PATH` | `${XDG_STATE_HOME:-~/.local/state}/hitchmesh/index.json` |
| 迁移备份目录 | 无 | `${XDG_STATE_HOME:-~/.local/state}/hitchmesh/backups/<timestamp>/` |
| Session 缓存目录 | `HM_SESSION_CACHE_DIR` | `${XDG_CACHE_HOME:-~/.cache}/hitchmesh/sessions/` |
| 案例本地状态与暂存 | `HM_CASES_STATE_DIR` | `${XDG_DATA_HOME:-~/.local/share}/hitchmesh/cases/` |
| Git 仓库运行产物 | `HM_RUN_DIR` / `HM_RUNS_ROOT` | `<git-main-root>/.hm-runs/<task-id>/` |
| 非 Git 目录运行产物 | `HM_TMP_ROOT` | `${XDG_RUNTIME_DIR:-/tmp}/hm-runs/<task-id>/` |

### 5.2 外部安装落点

| 组件 | 安装命令 | 外部落点 | 部署方式与保护策略 |
| --- | --- | --- | --- |
| `cli` | `hm install cli` | `${HM_BIN_DIR:-~/.local/bin}/{hm,hitchmesh}` | 软链至 `bin/hm`；已有非软链文件报错不覆盖 |
| `hooks` | `hm install hooks` | `${HM_HOOKS_DIR:-~/.gemini/config/hooks}/hm-session-agy.sh`、`${HM_HOOKS_CONFIG:-~/.gemini/config/hooks.json}`（`hitchmesh-session` 分组）、`${HM_PI_EXT_DIR:-~/.pi/agent/extensions}/hm-session.ts` | 修改 `hooks.json` 前自动备份并原子写入；卸载时先删分组再删脚本，避免悬空 Hook |
| `mods` | `hm install mods` | `~/.config/herdr-app/mods/hitchmesh-handoff` | 软链至 `mods/hitchmesh-handoff`；已有非软链目录报错不覆盖 |
| `skills` | `hm install skills` | `~/.agents/skills/{hitchmesh,task-retro}` | 软链至 `skills/{hitchmesh,task-retro}`；保护非软链目录 |

### 5.3 功能开关与运行时环境变量

`config.json` 支持顶层 `features` 节（`archive`、`transcript_extract`），并与运行时环境变量共同控制可选能力与底层工具路径：

| 配置 / 环境变量 | 默认值 | 优先级与行为说明 |
| --- | --- | --- |
| `features.archive` / `HM_ARCHIVE` / `HM_NO_ARCHIVE` | `false`（opt-in） | 优先级：`HM_NO_ARCHIVE=1`（含旧 `HC_SUBAGENT_NO_ARCHIVE=1`）或 `hm cleanup --no-archive` 强制关闭 > `HM_ARCHIVE=1/0` > `config.json` 中 `features.archive` > `config.json` 存在 `case_store` 节（或旧 `hc-case-store/config.json` 存在）自动启用 > 默认关闭 |
| `features.transcript_extract` / `HM_TRANSCRIPT_EXTRACT` | `true` | 优先级：`HM_TRANSCRIPT_EXTRACT=1/0` > `config.json` 中 `features.transcript_extract` > 默认开启；关闭时跳过 Tier-2 Session Transcript 提取并降级至终端抓屏 |
| `HM_DISABLED_ADAPTERS` | 空 | 逗号分隔的 Adapter 名单（如 `agy,pi`），命中后 `adapters.get_adapter` / `list_adapters` 忽略对应 Adapter |
| `HC_BIN` | `PATH` 中的 `hc` | 覆写 `hitchmesh/herdr.py`（`find_hc_bin` / `resolve_hc_bin`）调用的 `herdr-core` 可执行文件路径 |

### 5.4 安全删除守卫与并发锁契约

- **安全删除守卫（`assert_safe_rmtree_target`）**：`hm cleanup --clean-dir` 与 `hm prune` 执行递归删除前统一经 `hitchmesh/orchestrator/workspace.py` 校验，拒绝删除：
    - 系统根目录 `/`、`$HOME`、`/tmp`、系统临时目录及各 `hm-runs` 容器目录本身（以及 `.hm-runs` / `hm-runs` 名称本身）；
    - 任何包含 `.git` 文件或目录的路径；
    - 不在受管容器（`.hm-runs/` 或 `hm-runs/`）直接子级且缺少 `meta.json` 与 `task.md` 任一标记的自定义目录。
- **并发文件锁（`fcntl.flock`）**：对 `<run_dir>/meta.json`（锁文件 `<run_dir>/.meta.json.lock`）与全局 `index.json`（锁文件 `~/.local/state/hitchmesh/.index.json.lock`）的读-改-写更新统一经 `_file_lock` 获取排他锁，并配合 `common._atomic_write_text`（同目录临时文件 + `fsync` + `os.replace`）防止并发子进程写覆盖或损坏。

## 6. 构建、校验与测试入口

根目录 `Makefile` 作为统一入口，所有写操作目标均支持 `DRY_RUN=1` 透传至 `--dry-run`。

| 目标 | 实际执行内容 |
| --- | --- |
| `make check` | `python3 -m compileall hitchmesh tests` + `sh -n` / `shellcheck`（`hitchmesh/adapters/*/hook.sh`）+ `node --check` 与 `herdr-app check`（`mods/*`，未安装时跳过）+ 兼容层旧名白名单扫描 |
| `make test` | `uv run pytest` + `node --test mods/hitchmesh-handoff/parser.test.mjs` |
| `make coverage` | `uv run pytest --cov --cov-report=term-missing:skip-covered`（含子进程覆盖率追踪） |
| `make install` | `./bin/hm install`（可选 `COMPONENT=<name>`，取值 `cli` / `hooks` / `mods` / `skills`） |
| `make uninstall` | `./bin/hm uninstall`（保留用户配置、台账与缓存目录） |
| `make doctor` | `./bin/hm doctor` |
