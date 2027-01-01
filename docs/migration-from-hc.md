---
title: HitchMesh 分阶段改造与旧环境迁移手册
date: 2026-12-31
status: Completed
related:
  - docs/adr/0001-repo-layout.md
  - docs/adr/0002-naming-and-contracts.md
  - docs/architecture.md
---

本仓库重构与当前本机环境切换已完成（5/5 阶段已合入 `main`，`./bin/hm doctor` 0 failed / 0 warning）。本文档保留供其他环境迁移、兼容窗口排障与回滚参考。

本文档规定 HitchMesh 从旧 `hc-*` 目录与契约迁移至 `hitchmesh` / `hm` 体系的 5 阶段实施顺序、自动化本机切换命令（`hm migrate` / `hm doctor`）、旧资产盘点清单与回滚方法。

目录与包结构决策见 [ADR-0001](adr/0001-repo-layout.md)；命名、配置与兼容窗口决策见 [ADR-0002](adr/0002-naming-and-contracts.md)。

## 1. 分阶段实施路线与验收标准

仓库改造拆为 5 个独立阶段。每阶段单独提交，当前阶段 `make check` 与 `make test` 全绿后才进入下一阶段。

| 阶段 | 核心交付 | 验收标准 |
| --- | --- | --- |
| 阶段 1：纯搬迁 | 用 `git mv` 迁入 `hitchmesh/`、`tests/`、`mods/`、`skills/`；补 `__init__.py`、`bin/hm`、根 `Makefile`；仅做让测试通过所需的最小 import 与路径修补，**不改任何 `hc.*` 契约字符串** | `make check`、`make test` 全绿；`git log --follow` 可追溯至原文件；旧 `tools/`、`herdr-mods/` 清零 |
| 阶段 2：去路径耦合 | 模块间子进程调用改为包内函数调用；引入 `paths.py`、`config.py`、`herdr.py` 与 Adapter 注册表；删除全部 `parents[N]` 与 `*_SCRIPT` 常量 | `hitchmesh/` 内搜索 `parents[` 与 `_SCRIPT` 常量均无结果；全部测试通过 |
| 阶段 3：契约更名与兼容层 | 按 [ADR-0002](adr/0002-naming-and-contracts.md) 更名；落地 `compat.py` 与 Mod 单一兼容函数；Skill 文档改用 `hm term` | 旧名扫描仅命中 `compat.py`、Mod 兼容函数、迁移代码与文档；`tests/test_compat.py` 覆盖新旧标签、目录、配置与 `case.json` 字段；含 `.hc-runs` / `hc.*` 夹具的 Mod 测试通过 |
| 阶段 4：运维能力与文档 | 实现 `hm install / uninstall / doctor / migrate`；更新 `README.md` 与架构文档 | `tests/test_ops.py` 在临时 `HOME` 下验证 dry-run、幂等与回滚；`make install DRY_RUN=1` 输出符合预期；新增与修改 `.md` 经 `markdownlint-cli2` 0 error |
| 阶段 5：本机切换 | 执行 `hm migrate --from-hc --dry-run` 核对后切换本机环境 | `hm doctor` 全绿：`hm` 可用、`hooks.json` 仅保留 `hitchmesh-session`、Mod 与 Skills 软链指向本仓、无旧安装落点残留 |

## 2. 本机自动化切换流程

第 5 阶段严禁手工逐条删改本机目录，统一使用仓库内的 `hm migrate` 与 `hm doctor` 执行。

### 2.1 前置检查

1. 确认当前工作区已处于阶段 4 验收通过的提交，且 `make check` 与 `make test` 全绿。
2. 确认本机无正在执行中的关键多 Agent 任务；若存在存活的旧 `hc.*` 终端，兼容层仍可读取其状态，但建议待其结束或记录任务 ID 后再切换。

### 2.2 预演与执行

```bash
# 1. 只读盘点旧资产与拟执行动作（不写盘）
./bin/hm migrate --from-hc --dry-run

# 2. 确认输出无冲突后执行迁移（自动备份后切换并调用 hm install + hm doctor）
./bin/hm migrate --from-hc

# 3. 验证 PATH 中的 hm 与全量落点状态
hm version
hm doctor
```

### 2.3 迁移命令的行为契约

`hm migrate --from-hc` 必须满足以下 6 条约束：

- **只读盘点**：`--dry-run` 列出全部旧资产的存在状态、软链真实目标以及计划动作，不做任何文件系统写入。
- **备份优先**：正式执行前，将所有待修改或待删除的文件与配置备份至 `${XDG_STATE_HOME:-~/.local/state}/hitchmesh/backups/<timestamp>/`，输出唯一 `backup-id` 供回滚使用。
- **数据迁移不删源**：合并两份旧配置写入 `${XDG_CONFIG_HOME:-~/.config}/hitchmesh/config.json`；复制旧索引与 `~/.local/share/hc-cases/` 至新路径，保留原数据目录作为冷备份，不直接删除历史归档。
- **按安全顺序清理旧安装落点**：先备份并移除 `~/.gemini/config/hooks.json` 中的 `hc-session` 分组，再删除 `hc-session-agy.sh`（防止出现悬空 Hook）；随后删除旧 `pi` Extension、旧 `hc-session` 可执行软链、旧 Mod 软链与旧 Skill 软链。
- **自动部署与体检**：清理完成后自动调用 `hm install` 与 `hm doctor`。
- **幂等**：重复执行 `hm migrate --from-hc` 不产生错误，也不会破坏已迁移的新配置。

## 3. 本机旧资产盘点清单

`hm migrate --from-hc --dry-run` 逐项核对以下资产：

| 类别 | 旧路径 | 迁移处理 | 备份与保护规则 |
| --- | --- | --- | --- |
| CLI 命令 | `~/.local/bin/hc-session` | 移除旧软链，由 `hm install cli` 创建 `hm` / `hitchmesh` | 若非软链则报错中止，由人工确认 |
| `agy` Hook 脚本 | `~/.gemini/config/hooks/hc-session-agy.sh` | 先删 `hooks.json` 分组再删此文件 | 备份至 `backups/<timestamp>/` |
| `agy` Hooks 配置 | `~/.gemini/config/hooks.json`（`hc-session` 分组） | 原子移除 `hc-session` 分组，由 `hm install hooks` 写入 `hitchmesh-session` | 备份修改前完整 `hooks.json` |
| `pi` Extension | `~/.pi/agent/extensions/hc-session.ts` | 删除旧文件，由 `hm install hooks` 部署 `hm-session.ts` | 备份至 `backups/<timestamp>/` |
| Herdr Mod | `~/.config/herdr-app/mods/subagent-handoff` | 解除旧软链，由 `hm install mods` 软链 `hitchmesh-handoff` | 非软链目录报错中止 |
| Skill（编排） | `~/.agents/skills/hc-subagent` | 解除旧软链，由 `hm install skills` 软链 `hitchmesh` | 非软链目录报错中止 |
| Skill（复盘） | `~/.agents/skills/task-retro` | 核对当前软链来源，确认后切换指向本仓 `skills/task-retro` | 非软链目录报错中止，避免误删个人改版 |
| 编排配置 | `~/.config/hc-subagent/config.json` | 迁入新 `config.json` 的 `orchestrator` 节 | 原文件保留并备份 |
| 案例仓配置 | `~/.config/hc-case-store/config.json` | 迁入新 `config.json` 的 `case_store` 节（按提示更新 `state_dir`） | 原文件保留并备份 |
| 全局任务索引 | `~/.local/state/hc-subagent/index.json` | 复制至 `~/.local/state/hitchmesh/index.json` | 原文件保留并备份 |
| 案例本地状态 | `~/.local/share/hc-cases/` | 复制至 `~/.local/share/hitchmesh/cases/` | 原目录保留，不删除 |
| 全局忽略规则 | `git config --global core.excludesfile` 指向的文件 | 若已配置全局 gitignore 且尚未包含 `.hm-runs/`，则追加 | 备份修改前原文件 |

## 4. `hm doctor` 验收项

`hm doctor` 以退出码 `0` 表示全部通过，逐项检查以下内容：

- `hm` 与 `hitchmesh` 在 `PATH` 中可解析，且指向当前仓库 `bin/hm`。
- `hc`（`herdr-core`）可执行文件可用；若 `herdr-app` 已安装，执行 Mod 合法性检查。
- `~/.gemini/config/hooks.json` 为合法 JSON，存在 `hitchmesh-session` 分组、目标脚本存在且可执行，且无 `hc-session` 残留分组。
- `~/.pi/agent/extensions/hm-session.ts` 存在，无旧 `hc-session.ts` 残留。
- `~/.config/herdr-app/mods/hitchmesh-handoff` 与 `~/.agents/skills/{hitchmesh,task-retro}` 软链有效且指向当前仓库，无 `subagent-handoff` / `hc-subagent` 残留软链。
- 统一配置文件语法合法、无未知顶层键（允许顶层键：`orchestrator`、`case_store`、`features`）；若检测到仍在使用的旧环境变量或存活的旧 `hc.*` 标签终端，输出告警并标明位置。

## 5. 回滚方法

### 5.1 自动回滚

若切换后发现异常，使用迁移输出中的 `<backup-id>` 一键恢复：

```bash
./bin/hm migrate --from-hc --rollback <backup-id>
```

回滚按相反顺序执行：先执行 `hm uninstall` 移除新软链与 `hitchmesh-session` 分组，再将 `backups/<backup-id>/` 中的 `hooks.json`、旧 Hook/Extension、旧软链记录与配置文件恢复原位。

### 5.2 手工兜底

若 `hm` 自身因环境异常无法运行，可直接从备份目录恢复：

1. 将 `${XDG_STATE_HOME:-~/.local/state}/hitchmesh/backups/<backup-id>/files/hooks.json` 覆盖回 `~/.gemini/config/hooks.json`。
2. 从备份目录还原 `hc-session-agy.sh`、`hc-session.ts` 与旧软链。
3. 移除 `~/.local/bin/{hm,hitchmesh}`、`~/.config/herdr-app/mods/hitchmesh-handoff` 与 `~/.agents/skills/hitchmesh`。

## 6. 兼容窗口常见问题

- **迁移后仍有旧任务在运行**：Python 侧已清退 `hc.*` 与 `.hc-runs/` 读兼容（`herdr.py`、`paths.py`、`orchestrator/`、`bundle.py`、`case_store.py` 均仅识别 `hm.*` 与 `.hm-runs/`）；若仍有历史 `.hc-runs/` 目录需要操作，可通过 `--run-dir` 显式指定路径；`hm doctor` 会检测并告警存活的 `hc.*` 标签终端，`hitchmesh-handoff` Mod 的 `parser.js` 仍保留历史展示读兼容；新发起的任务全部写入 `hm.*` 与 `.hm-runs/`。
- **拉取旧远端案例**：`hm case pull` 与 `hm case ledger` 仅读取 `case.json` 中的 `hitchmesh` 字段；迁移前的旧远端包若无该字段则按空元信息处理，不影响案例正文读取。
- **Shell 配置文件中残留 `HC_*` 变量**：Python 侧全部模块（`orchestrator/`、`config.py`、`bundle.py`、`case_store.py`、`session.py`、`ops/install.py`）均已严格读取 `HM_*` 变量，不再回退读取任何 `HC_SUBAGENT_*` / `HC_CASES_*` / `HC_SESSION_*` / `HC_CALLER_CLI` / `HC_DEFAULT_CLI` 变量；`hm doctor` 会检测环境中残留的旧环境变量并输出 `legacy:env` 告警，迁移后请及时切换为对应的 `HM_*` 变量（完整映射见 [ADR-0002](adr/0002-naming-and-contracts.md) 第 4 节）。
