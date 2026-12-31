---
title: ADR-0002 HitchMesh 命名体系、契约边界与兼容窗口
status: Accepted
date: 2026-12-29
related:
  - docs/adr/0001-repo-layout.md
  - docs/adr/0006-orchestrator-modularization.md
  - docs/architecture.md
  - docs/migration-from-hc.md
---

本决策将 HitchMesh 自有命令、终端标签、运行目录、环境变量与配置路径全面迁移至 `hitchmesh` / `hm` 体系，同时严格保留 `herdr-core` 与 `herdr-app` 外部契约；为避免破坏历史案例与存活任务，在兼容窗口内采用“读兼容、写新契约”策略；为防止 LLM Agent 将 `hm` 与 `hc` 混淆，Skill 文档统一经 `hm term` 调用底层终端操作。

仓库目录与包结构见 [ADR-0001](0001-repo-layout.md)；完整命令路由与路径规范见 [architecture.md](../architecture.md)；本机迁移与验收步骤见 [migration-from-hc.md](../migration-from-hc.md)。

| 决策项 | 结论 |
| --- | --- |
| 命名策略 | 自有契约全面更名为 `hitchmesh` / `hm`，`herdr-core` / `herdr-app` 外部契约零改动 |
| Agent 侧命令面 | Skill 文档只出现 `hm`，所需 `hc` 操作由 `hm term` 封装透传 |
| 配置文件 | 合并原两份配置为单一 `${XDG_CONFIG_HOME:-~/.config}/hitchmesh/config.json`，按 `orchestrator` / `case_store` / `features` 分节 |
| 路径规范 | 全部落盘路径优先读取 `XDG_*` 环境变量，缺省时回退标准默认目录 |
| 兼容策略 | 读兼容新旧契约、只写新契约；逻辑集中于 `hitchmesh/compat.py` 与 Mod 单一辅助函数（`orchestrator/` 独立包化后仅消费规范新契约，见 [ADR-0006](0006-orchestrator-modularization.md)） |
| `case.json` 历史字段 | 永久保留对旧键 `hc_subagent` 的读回退 |

## 1. 背景与问题

HitchMesh 从个人 `~/.agents` 工作区迁出后，自有工具与底层依赖 `herdr-core` 共享 `hc` 前缀，带来三类实际问题：

- **归属边界不清**：`hc-subagent`、`hc-session`、`hc-run-bundle`、`hc-case-store` 与底层终端 CLI `hc` 同源命名，外部协作者与后续维护者难以区分哪些标识符属于 `herdr-core`、哪些属于 HitchMesh。
- **Agent 易混淆命令**：现有 `skills/hc-subagent` 提示词中同时出现编排命令与大量底层终端操作（`hc send` 17 次、`hc read` 8 次、`hc keys` 5 次）。改为 `hm` 后与 `hc` 仅差一个字母，LLM Agent 容易编造 `hc spawn` 或 `hm ls` 等不存在的命令。
- **硬切风险高**：远端 `gdrive` 上已归档的 `case.json` 包含 `hc_subagent` 字段，本机可能存在存活的 `hc.*` 标签终端、`.hc-runs/` 目录、旧任务索引与 shell 中的 `HC_SUBAGENT_*` 环境变量。无兼容窗口的硬切会让历史数据不可见或解析失败。

## 2. 外部契约与自有契约边界

### 2.1 保持不变的外部契约

以下标识符由 `herdr-core` 或 `herdr-app` 定义，更名过程中全部保持原样：

| 类别 | 保持原样的标识符 | 所属系统 |
| --- | --- | --- |
| 终端底层 CLI | `hc`（`hc run`、`hc ls`、`hc get`、`hc wait`、`hc read`、`hc send`、`hc keys`、`hc kill`、`hc rm`、`hc attach`、`hc templates`） | `herdr-core` |
| 终端注入环境变量 | `HC_TERMINAL_ID`、`HC_TERMINAL_SOCKET`、`HC_SOCKET`、`HC_SESSION`、`HC_BIN` | `herdr-core` |
| Socket 默认路径 | `${XDG_RUNTIME_DIR:-${XDG_STATE_HOME:-~/.local/state}}/herdr-core/${HC_SESSION:-default}/default.sock` | `herdr-core` |
| 空间标签与 Mod 目录 | `herdr.space`、`~/.config/herdr-app/mods/` | `herdr-app` |

### 2.2 全仓更名的 HitchMesh 自有契约

下表路径均优先遵循 XDG 环境变量，表中展示的是未设置 XDG 变量时的默认值。

| 维度 | 旧契约 | 新契约 | 关键联动位置 |
| --- | --- | --- | --- |
| CLI 命令 | `hc-subagent.py`、`hc-session`、`hc_run_bundle.py`、`hc_case_store.py`、`agy_extract.py`、`pi_extract.py` | `hm`（别名 `hitchmesh`） | `bin/hm`、`hitchmesh/cli.py`、`skills/hitchmesh/` |
| 终端 Labels | `hc.task`、`hc.role`、`hc.parent`、`hc.worker`、`hc.round` | `hm.task`、`hm.role`、`hm.parent`、`hm.worker`、`hm.round` | `orchestrator/`、`herdr.py`、`bundle.py`、`compat.py`、`mods/hitchmesh-handoff/{main.js,parser.js}` |
| 运行产物目录 | `<repo>/.hc-runs/<task>`、`/tmp/hc-runs/<task>` | `<repo>/.hm-runs/<task>`、`${XDG_RUNTIME_DIR:-/tmp}/hm-runs/<task>`（非 Git 目录回退） | `orchestrator/workspace.py`、`paths.py`、`main.js`、`.gitignore` |
| 统一配置文件 | `~/.config/hc-subagent/config.json`、`~/.config/hc-case-store/config.json` | `~/.config/hitchmesh/config.json`（`orchestrator` / `case_store` / `features` 三节） | `config.py`、`orchestrator/common.py` |
| 全局任务索引 | `~/.local/state/hc-subagent/index.json` | `~/.local/state/hitchmesh/index.json` | `paths.py`、`INDEX_REL`（`main.js`） |
| Session 缓存目录 | `~/.cache/hc-session/` | `~/.cache/hitchmesh/sessions/` | `session.py`、`adapters/agy/hook.sh`、`adapters/pi/extension.ts` |
| 案例本地状态目录 | `~/.local/share/hc-cases/` | `~/.local/share/hitchmesh/cases/` | `case_store.py`、`paths.py` |
| `agy` Hook 文件与分组 | `~/.gemini/config/hooks/hc-session-agy.sh`（组名 `hc-session`） | `~/.gemini/config/hooks/hm-session-agy.sh`（组名 `hitchmesh-session`） | `ops/install.py` |
| `pi` Extension 文件 | `~/.pi/agent/extensions/hc-session.ts` | `~/.pi/agent/extensions/hm-session.ts` | `ops/install.py` |
| Herdr Mod ID 与目录 | `subagent-handoff` | `hitchmesh-handoff` | `mod.json`、`main.js`、`ops/install.py` |
| Skill 标识 | `hc-subagent` | `hitchmesh` | `skills/hitchmesh/SKILL.md`、`ops/install.py` |
| 案例包版本元信息 | `case.json` 内 `hc_subagent` 字段 | `case.json` 内 `hitchmesh` 字段（检查 `hitchmesh/` 与 `skills/hitchmesh`） | `bundle.py`、`case_store.py`、`compat.py` |
| 默认远端与台账目录示例 | `gdrive:hc-subagent-cases`、`~/.agents/local/notes/hc-subagent` | `gdrive:hitchmesh-cases`、`~/.agents/local/notes/hitchmesh` | `config.py` 文档与示例 |

## 3. Agent 侧命令面收敛

`skills/hitchmesh/SKILL.md` 与 `references/role-prompts.md` 只出现 `hm`，不再让 Agent 直接调用 `hc`。

- 新增 `hm term <subcommand> [args...]`，由 `hitchmesh/herdr.py` 透传给底层 `hc`（覆盖 `send`、`read`、`keys`、`attach`、`wait`、`get`、`kill`、`rm`、`templates`、`ls`）。
- 为降低参数冲突风险，仅当首个位置参数包含 `/` 时将其按 `<task>/<role>[/<worker>]` 选择器解析为目标终端 ID；其余位置参数与选项原样透传给 `hc`。
- 人类用户在交互式终端里仍可直接使用 `hc`，两者互不干扰。

## 4. 环境变量更名映射与新增开关

兼容窗口内，外围模块（`config.py`、`paths.py`、`session.py`、`bundle.py`、`case_store.py`、`ops/`）在新环境变量未设置时回退读取旧环境变量并在 stderr 输出一次弃用告警；`hitchmesh/orchestrator/` 自独立包化后（[ADR-0006](0006-orchestrator-modularization.md)）仅严格读取规范 `HM_*` 环境变量，不再回退 `HC_SUBAGENT_*` / `HC_CALLER_CLI` / `HC_DEFAULT_CLI`。

| 旧环境变量 | 新环境变量 | 作用模块 |
| --- | --- | --- |
| `HC_SUBAGENT_CONFIG`、`HC_CASE_STORE_CONFIG` | `HM_CONFIG`（指向统一配置文件） | `config.py`、`orchestrator/common.py` |
| `HC_SUBAGENT_INDEX_PATH` | `HM_INDEX_PATH` | `paths.py`、`orchestrator/workspace.py` |
| `HC_SUBAGENT_RUN_DIR` | `HM_RUN_DIR` | `paths.py`、`orchestrator/workspace.py`、`bundle.py` |
| `HC_SUBAGENT_RUNS_ROOT` | `HM_RUNS_ROOT` | `paths.py`、`orchestrator/workspace.py`、`bundle.py` |
| `HC_SUBAGENT_TMP_ROOT` | `HM_TMP_ROOT` | `paths.py`、`orchestrator/workspace.py`、`bundle.py` |
| `HC_SUBAGENT_NO_SPACE` | `HM_NO_SPACE` | `orchestrator/commands/spawn.py` |
| `HC_SUBAGENT_NO_ARCHIVE` | `HM_NO_ARCHIVE` | `config.py`、`wiring.py` |
| `HC_CALLER_CLI`、`HC_DEFAULT_CLI` | `HM_CALLER_CLI`、`HM_DEFAULT_CLI` | `orchestrator/cli_builder.py` |
| `HC_SESSION_BIN` | 删除（`bundle` 直接 import `hitchmesh.session`） | 无 |
| `HC_SESSION_CACHE_DIR` | `HM_SESSION_CACHE_DIR` | `paths.py`、`session.py`、`adapters/agy/hook.sh`、`adapters/pi/extension.ts` |
| `HC_SESSION_AGENT_PID` | `HM_SESSION_AGENT_PID` | `session.py`、`adapters/agy/hook.sh` |
| `HC_SESSION_BIN_DIR` | `HM_BIN_DIR` | `ops/install.py` |
| `HC_SESSION_HOOKS_CONFIG`、`HC_SESSION_HOOKS_DIR`、`HC_SESSION_PI_EXT_DIR` | `HM_HOOKS_CONFIG`、`HM_HOOKS_DIR`、`HM_PI_EXT_DIR` | `ops/install.py` |
| `HC_CASES_RCLONE_BIN`、`HC_CASES_RCLONE_REMOTE`、`HC_CASES_LEDGER_DIR`、`HC_CASES_STATE_DIR`、`HC_CASES_MIRROR_LEDGER` | `HM_CASES_RCLONE_BIN`、`HM_CASES_RCLONE_REMOTE`、`HM_CASES_LEDGER_DIR`、`HM_CASES_STATE_DIR`、`HM_CASES_MIRROR_LEDGER` | `case_store.py` |
| 无（新增） | `HM_ARCHIVE` | `wiring.py`、`config.py`（显式开关归档软钩子，`1/0`） |
| 无（新增） | `HM_TRANSCRIPT_EXTRACT` | `orchestrator/artifacts.py`（显式开关 Tier-2 Session Transcript 提取，`1/0`） |
| 无（新增） | `HM_DISABLED_ADAPTERS` | `adapters/__init__.py`（逗号分隔禁用指定 Adapter，如 `agy,pi`） |

包内 import 已消除仓库根与跨模块脚本定位，不再引入 `HM_HOME` 或 `HM_BIN`。

## 5. 统一配置文件规范

将原先分散的 `~/.config/hc-subagent/config.json` 与 `~/.config/hc-case-store/config.json` 合并为 `${XDG_CONFIG_HOME:-~/.config}/hitchmesh/config.json`，按 `orchestrator`、`case_store` 与 `features` 分节。字段名与语义全部沿用真实键（`KNOWN_CONFIG_KEYS`、`DEFAULT_CONFIG` 与 `KNOWN_FEATURE_KEYS`）。

### 5.1 完整结构与真实键

```json
{
  "orchestrator": {
    "default_cli": "agy",
    "no_space": true,
    "template_candidates": {
      "dev": [],
      "review": []
    },
    "cli_overrides": {
      "agy": {
        "base_args": [],
        "readonly_args": []
      }
    }
  },
  "case_store": {
    "rclone_bin": "rclone",
    "rclone_remote": "",
    "ledger_dir": "",
    "state_dir": "~/.local/share/hitchmesh/cases",
    "default_preset": "full",
    "with_diff": true,
    "mirror_ledger": true,
    "sweep_idle_minutes": 30,
    "spool_keep_days": 14
  },
  "features": {
    "archive": false,
    "transcript_extract": true
  }
}
```

### 5.2 字段核对表

| 分节 | 键 | 类型 | 默认值 | 来源符号 |
| --- | --- | --- | --- | --- |
| `orchestrator` | `default_cli` | `string` | `"agy"` | `KNOWN_CONFIG_KEYS` |
| `orchestrator` | `no_space` | `boolean` | `true` | `KNOWN_CONFIG_KEYS` |
| `orchestrator` | `template_candidates` | `object`（`role -> list[str]`） | `{}` | `KNOWN_CONFIG_KEYS` |
| `orchestrator` | `cli_overrides` | `object`（`cli -> {base_args, readonly_args}`） | `{}` | `KNOWN_CONFIG_KEYS`、`KNOWN_CLI_OVERRIDE_KEYS` |
| `case_store` | `rclone_bin` | `string` | `"rclone"` | `DEFAULT_CONFIG` |
| `case_store` | `rclone_remote` | `string` | `""` | `DEFAULT_CONFIG` |
| `case_store` | `ledger_dir` | `string` | `""` | `DEFAULT_CONFIG` |
| `case_store` | `state_dir` | `string` | `${XDG_DATA_HOME:-~/.local/share}/hitchmesh/cases` | `DEFAULT_CONFIG` |
| `case_store` | `default_preset` | `string` | `"full"` | `DEFAULT_CONFIG` |
| `case_store` | `with_diff` | `boolean` | `true` | `DEFAULT_CONFIG` |
| `case_store` | `mirror_ledger` | `boolean` | `true` | `DEFAULT_CONFIG` |
| `case_store` | `sweep_idle_minutes` | `integer` | `30` | `DEFAULT_CONFIG` |
| `case_store` | `spool_keep_days` | `integer` | `14` | `DEFAULT_CONFIG` |
| `features` | `archive` | `boolean` | `false`（opt-in） | `KNOWN_FEATURE_KEYS` |
| `features` | `transcript_extract` | `boolean` | `true` | `KNOWN_FEATURE_KEYS` |

`features` 开关解析优先级：

- `features.archive`：`HM_NO_ARCHIVE=1`（含旧 `HC_SUBAGENT_NO_ARCHIVE=1`）或 `--no-archive` 强制关闭 > `HM_ARCHIVE=1/0` > `features.archive` > `config.json` 存在 `case_store` 节（或旧 `hc-case-store/config.json` 存在）自动启用 > 默认 `false`。
- `features.transcript_extract`：`HM_TRANSCRIPT_EXTRACT=1/0` > `features.transcript_extract` > 默认 `true`。

### 5.3 加载优先级

1. 显式命令行参数 `--config <path>`（文件不存在直接报错退出码 2）。
2. 环境变量 `HM_CONFIG`（外围 `config.py` 在兼容窗口内回退 `HC_SUBAGENT_CONFIG` / `HC_CASE_STORE_CONFIG`，存在但文件缺失报错退出码 2；`orchestrator/common.py` 仅读 `HM_CONFIG`）。
3. 默认路径 `${XDG_CONFIG_HOME:-~/.config}/hitchmesh/config.json`。
4. 兼容回退：外围 `config.py` 在默认路径不存在时，分别读取 `~/.config/hc-subagent/config.json` 与 `~/.config/hc-case-store/config.json` 并输出弃用告警；`orchestrator/common.py` 不再自动回退旧路径（仅在 `--config`/`HM_CONFIG` 显式指向单节旧配置时做自动包裹）；若均不存在则返回各节默认值。

## 6. 兼容窗口：读兼容、写新契约

所有旧契约的读兼容逻辑集中到两个位置：Python 侧的 `hitchmesh/compat.py`，以及 Mod 侧 `mods/hitchmesh-handoff/parser.js` 中的单一辅助函数，禁止散落在业务代码中。自 [ADR-0006](0006-orchestrator-modularization.md) 起，`hitchmesh/orchestrator/` 保持零外部依赖且不再导入 `compat.py`，仅消费规范新契约（活终端 `hc.*` 标签经 `herdr.py` 保持兼容），其余旧契约回退限定在外围模块：

| 契约 | 写入规则 | 读取规则 | 下线条件 |
| --- | --- | --- | --- |
| 终端 Labels | 只写 `hm.*` | `hm.*` 优先，回退 `hc.*`（经 `herdr.py` 覆盖 `status`/`prune`，以及 `bundle`、Mod `parser.js`） | 另行决策；前提为 `hm doctor` 报告无存活旧标签终端 |
| 运行产物目录 | 只写 `.hm-runs/` | `orchestrator/` 仅扫描 `.hm-runs/` 与 `hm-runs/`；`paths.py`、`bundle`、`case_store`、`ops/` 与 Mod `parser.js` 继续读兼容 `.hc-runs/` | 同上，并确认本机无 `.hc-runs/` 残留 |
| 全局任务索引 | 只写新路径 | `orchestrator/` 仅读 `HM_INDEX_PATH` 或新路径；外围 `paths.py` / `ops/migrate.py` 保留旧路径兼容 | `hm migrate` 完成迁移后即可下线 |
| 配置文件 | 只写新文件 | `config.py` 在默认路径不存在时回退读取两份旧配置并告警；`orchestrator/common.py` 不自动回退旧路径 | 同上 |
| 环境变量 | 无 | `orchestrator/` 仅读 `HM_*`；外围模块 `HM_*` 优先，回退 `HC_*` 并在 stderr 告警一次 | 另行决策 |
| `case.json` 版本字段 | 只写 `hitchmesh` | `hitchmesh` 优先，回退 `hc_subagent` | **永久保留**：已上传至远端的历史案例不会被改写 |
| Session 缓存 | 只写新目录 | 不回退 | 缓存由 Hook/Extension 实时写入，可自然重建 |

## 7. 影响与风险

| 风险 | 缓解措施 |
| --- | --- |
| 兼容层长期滞留，演变为双轨维护 | 兼容逻辑仅允许存在于 `compat.py`、Mod 单一辅助函数与 `ops/migrate.py`；`make check` 增加旧名扫描白名单校验 |
| `hm term` 的 `<task>/<role>` 选择器与 `hc` 原生参数冲突 | 仅对首个位置参数包含 `/` 的情况触发选择器解析，其余参数原样透传 |
| 用户已设置旧 `HC_SUBAGENT_CONFIG` 指向单节 JSON | `config.py` 与 `orchestrator/common.py` 识别到顶层不含 `orchestrator` / `case_store` / `features` 节名时，按旧单节格式自动包裹并打印弃用告警 |
| `XDG_RUNTIME_DIR` 在 macOS 上默认未设置 | `paths.py` 与 `orchestrator/common.py` 显式规定回退顺序：非 Git 目录运行产物优先 `HM_TMP_ROOT`，其次 `${XDG_RUNTIME_DIR}/hm-runs`，最后 `/tmp/hm-runs` |
