# HitchMesh

Harness and orchestrate AI agents across a zero-config mesh.

HitchMesh 是围绕 `herdr-core`（终端控制面 `hc`）与 `herdr-app`（原生桌面端）构建的多 Agent 编排、会话采集与案例归档工具集。核心为标准库 Python 包 `hitchmesh/`（Python >= 3.10，零第三方运行时依赖），通过薄引导脚本 `bin/hm` 提供统一命令 `hm`。

## 目录结构

```text
HitchMesh/
├── pyproject.toml            # PEP 621 项目元数据、hm 入口与 uv/pytest 开发依赖（运行时零依赖）
├── uv.lock                   # uv 依赖锁文件
├── bin/hm                    # 薄引导脚本（软链至 ~/.local/bin/{hm,hitchmesh}）
├── hitchmesh/                # 核心 Python 包（零第三方依赖）
│   ├── cli.py                # 顶层命令行路由
│   ├── wiring.py             # 组合根：注入 Herdr 后端、Transcript 提取与可选归档钩子
│   ├── orchestrator/         # 零外部依赖的多 Agent 编排包（ports/hooks/workspace/cli_builder/artifacts/commands）
│   ├── herdr.py              # herdr-core (hc) 封装与 hm term 透传
│   ├── session.py            # 终端会话 ID 查询
│   ├── bundle.py             # 会话绑定与案例打包
│   ├── case_store.py         # 本地案例暂存、rclone 归档与台账
│   ├── config.py             # 统一配置加载（~/.config/hitchmesh/config.json）
│   ├── paths.py              # XDG 路径与仓库根解析
│   ├── compat.py             # 旧 hc-* 契约读兼容层
│   ├── adapters/             # Agent 适配层（agy、pi）
│   └── ops/                  # install / uninstall / doctor / migrate
├── mods/hitchmesh-handoff/   # herdr-app 原生桌面端可视化 Mod
├── skills/                   # 薄声明层 Skill（hitchmesh、task-retro）
├── tests/                    # 集中单元测试
└── docs/                     # ADR、系统架构与迁移手册
```

## 快速开始

```bash
# 查看版本与命令帮助
./bin/hm version
./bin/hm --help

# 预览安装全部外部落点（不修改文件系统）
make install DRY_RUN=1

# 正式安装 CLI、Hooks/Extensions、Herdr Mod 与 Skills
make install

# 环境自检
make doctor
```

也可按组件单独安装或卸载（`cli` / `hooks` / `mods` / `skills`）：

```bash
make install COMPONENT=cli
make uninstall COMPONENT=hooks DRY_RUN=1
```

## 命令路由

| 命令 | 说明 |
| --- | --- |
| `hm init / spawn / wait / status / cleanup / list / prune` | 多 Agent 任务编排、状态巡检与清理 |
| `hm term <subcommand> [args...]` | 透传 `herdr-core`（`hc`）；首参含 `/` 时按 `<task>/<role>[/<worker>]` 解析终端 ID |
| `hm session get <terminal-id>` | 查询终端当前活跃的 Agent 会话 ID |
| `hm bundle <bind / inspect / pack>` | 绑定会话并打包运行产物与 `case.json` |
| `hm case <register / archive / upload-one / sweep / list / pull / ledger>` | 管理本地与远端案例归档 |
| `hm extract <agent> [args...]` | 提取外部 Agent 离线会话记录（`agy`、`pi`） |
| `hm install / uninstall [cli / hooks / mods / skills] [--dry-run]` | 安装或卸载四类外部落点 |
| `hm doctor [--json]` | 只读诊断安装状态、软链、`hooks.json`、`hc` 可用性与旧契约残留 |
| `hm migrate --from-hc [--dry-run / --rollback <backup-id>]` | 盘点、备份、切换旧 `hc-*` 环境或一键回滚 |
| `hm version` | 输出版本与 Git commit |

### 与旧脚本命令对照

| 旧命令 | 新命令 |
| --- | --- |
| `skills/hc-subagent/scripts/hc-subagent.py <cmd>` | `hm <cmd>` |
| `hc-session get <tid>` | `hm session get <tid>` |
| `tools/hc-run-bundle/hc_run_bundle.py <cmd>` | `hm bundle <cmd>` |
| `tools/hc-case-store/hc_case_store.py <cmd>` | `hm case <cmd>` |
| `tools/agy-session-extract/agy_extract.py <cmd>` | `hm extract agy <cmd>` |
| `tools/pi-session-extract/pi_extract.py <cmd>` | `hm extract pi <cmd>` |

## 外部安装矩阵

| 组件 | 外部落点 | 说明 |
| --- | --- | --- |
| `cli` | `${HM_BIN_DIR:-~/.local/bin}/{hm,hitchmesh}` | 软链至 `bin/hm`，保护非软链文件 |
| `hooks` | `${HM_HOOKS_DIR:-~/.gemini/config/hooks}/hm-session-agy.sh`、`${HM_HOOKS_CONFIG:-~/.gemini/config/hooks.json}`（`hitchmesh-session` 分组）、`${HM_PI_EXT_DIR:-~/.pi/agent/extensions}/hm-session.ts` | 修改 `hooks.json` 前自动备份并原子写入；卸载时先删分组再删脚本 |
| `mods` | `${XDG_CONFIG_HOME:-~/.config}/herdr-app/mods/hitchmesh-handoff` | 软链至 `mods/hitchmesh-handoff` |
| `skills` | `~/.agents/skills/{hitchmesh,task-retro}` | 软链至 `skills/{hitchmesh,task-retro}` |

## 校验与测试

```bash
uv sync        # 同步本地开发环境（.venv + pytest，运行时仍零第三方依赖）
make check     # Python 编译、Shell 语法/shellcheck、JS 语法、herdr-app check、旧契约白名单扫描
make test      # Python pytest（via uv run）与 Herdr Mod Node 测试
make coverage  # 运行 pytest 覆盖率统计（含子进程追踪）
```

## 文档

- [系统架构与路径规范](docs/architecture.md)
- [分阶段改造与旧环境迁移手册](docs/migration-from-hc.md)
- [ADR-0001：仓库目录重设计与包化架构](docs/adr/0001-repo-layout.md)
- [ADR-0002：命名体系、契约边界与兼容窗口](docs/adr/0002-naming-and-contracts.md)
- [ADR-0003：基于 herdr-core 托管交互式终端作为唯一编排底座](docs/adr/0003-herdr-core-runtime.md)
- [ADR-0004：单通道等待与文件元信息、原生终态字段校验](docs/adr/0004-single-channel-wait.md)
- [ADR-0005：只读 review 经 CLI 结束 Hook 自动落盘与三级兜底](docs/adr/0005-review-hook-auto-dump.md)
- [ADR-0006：编排核心零依赖模块化拆分与组合根架构](docs/adr/0006-orchestrator-modularization.md)
