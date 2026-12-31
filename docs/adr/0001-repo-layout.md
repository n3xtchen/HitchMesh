---
title: ADR-0001 HitchMesh 仓库目录重设计与包化架构
status: Accepted
date: 2026-12-29
related:
  - docs/adr/0002-naming-and-contracts.md
  - docs/adr/0006-orchestrator-modularization.md
  - docs/architecture.md
  - docs/migration-from-hc.md
---

本决策将 HitchMesh 重组为以标准库 Python 包 `hitchmesh/` 为核心的零依赖 Monorepo，通过包内 `import` 替代“按文件路径调子进程”，通过 Adapter 注册表收口多 Agent 扩展，并将安装、诊断与迁移逻辑统一收归 `hitchmesh/ops/`。

命名、契约边界、统一配置与兼容窗口见 [ADR-0002](0002-naming-and-contracts.md)；系统分层与数据流见 [architecture.md](../architecture.md)；分阶段改造与本机切换流程见 [migration-from-hc.md](../migration-from-hc.md)。

> 演进注记：本 ADR 保留仓库初次包化时的历史决策与目录快照；后续 `orchestrator.py` 已按 [ADR-0006](0006-orchestrator-modularization.md) 拆分为零外部依赖的 `hitchmesh/orchestrator/` 分层包与组合根 `hitchmesh/wiring.py`，测试执行器也已演进为 `uv run pytest`（含 `tests/test_optional_deps.py`）。

| 决策项 | 结论 |
| --- | --- |
| 仓库架构形态 | 方案 B：标准库 Python 包 `hitchmesh/` + 薄引导脚本 `bin/hm`，零第三方运行时依赖 |
| 模块耦合方式 | 包内 `import`，删除 `parents[N]`、`*_SCRIPT` 常量与基于路径的回退逻辑 |
| Agent 扩展机制 | `hitchmesh/adapters/` 注册表，新增 Agent 实现 `Adapter` 协议并登记 |
| 测试组织方式 | 集中置于 `tests/`，消除同名模块在同进程测试发现时的冲突 |
| 运维与安装入口 | 逻辑收归 `hitchmesh/ops/`，根目录 `Makefile` 只做薄封装 |
| `orchestrator.py` 内部拆分 | 明确排除在本次范围外，后续另立 ADR（已由 [ADR-0006](0006-orchestrator-modularization.md) 落地） |

## 1. 背景与现状诊断

当前仓库处于从个人 `~/.agents` 工作区迁入独立代码仓后的初始状态，目录结构存在 5 个问题：

- **核心编排引擎与 Skill 包装层倒置**：3,280 行的核心编排器位于 `skills/hc-subagent/scripts/hc-subagent.py`，通过 `SKILL_REPO_ROOT`（`Path(__file__).resolve().parents[3]`）反向指向 `tools/hc-run-bundle` 与 `tools/hc-case-store`。一旦将 `skills/hc-subagent` 独立部署到 `~/.agents/skills/`，跨目录相对路径立即失效。
- **模块间以“路径 + 子进程”耦合**：`hc-subagent.py` 通过 `subprocess` 调用 `HC_RUN_BUNDLE_SCRIPT` 与 `HC_CASE_STORE_SCRIPT`；`hc_run_bundle.py` 以 `REPO_ROOT`（`parents[2]`）拼出 `AGY_EXTRACT_SCRIPT` 与 `PI_EXTRACT_SCRIPT`，并通过 `HC_SESSION_BIN` 或 `PATH` 查找 `hc-session`；`hc_case_store.py` 同样通过 `BUNDLE_SCRIPT` 调用打包器。目录一动就整体失效，测试也只能 mock 子进程。
- **`tools/` 扁平堆砌、职责混杂**：`tools/` 下的 5 个目录混放了运行时 Hook/Extension（`hc-session`）、按 Agent 拆分的会话提取器（`agy-session-extract`、`pi-session-extract`）以及案例打包归档管线（`hc-run-bundle`、`hc-case-store`），后续接入 `claude`、`codex` 时会继续散乱。
- **外部安装面各自为政**：项目实际涉及 `~/.local/bin/`、`~/.agents/skills/`、`~/.gemini/config/hooks*` 与 `~/.pi/agent/extensions/`、`~/.config/herdr-app/mods/` 4 个落点。仓库缺少根目录 `Makefile`，`tools/Makefile`、`herdr-mods/Makefile`、`tools/hc-session/install.sh` 各自维护一套规则，`skills/` 游离在自动化校验与安装之外。
- **仓库工程骨架缺失**：根目录仅有一份两行占位 `README.md`，缺少 `docs/` 与跨组件统一的 `check` / `test` / `install` 入口。

## 2. 备选方案与取舍

| 方案 | 形态 | 优点 | 缺点 | 结论 |
| --- | --- | --- | --- | --- |
| A | 按职责重排目录（`core/`、`adapters/`），各模块保持独立脚本，`bin/hm` 按路径分发 | 改动面较小，单文件仍可直接运行 | 路径耦合原样保留，只是把 `parents[N]` 换成 `HM_HOME` 回退；`core/case-store/` 含连字符无法 import；`adapters/*/extract.py` 与 `test_extract.py` 同名，同进程发现测试时会冲突 | 不采纳 |
| B | 标准库 Python 包 `hitchmesh/`，`bin/hm` 只做引导 | 模块间直接 `import`，可针对函数写单测；Adapter 注册表天然支持扩展；零第三方依赖、免安装直接运行 | 需要一次性改造 import 与测试入口；模块不再支持单文件直接执行（统一改为 `hm <cmd>` 或 `python -m hitchmesh`） | **采纳** |
| C | 拆分多仓，或引入 `click` / `uv` 等第三方工具链 | 工程边界更彻底 | 与“零依赖、个人工作流工具”的定位不符，安装与分发成本上升 | 不采纳 |

## 3. 目标目录结构

```text
HitchMesh/
├── Makefile                            # 薄封装：check / test / install / uninstall / doctor（DRY_RUN=1 透传 --dry-run）
├── README.md                           # 项目全景、分层架构、快速开始与安装矩阵
├── pyproject.toml                      # PEP 621 元数据、hm 入口与 uv/pytest 开发依赖（运行时零依赖）
├── uv.lock                             # uv 开发依赖锁文件
├── .gitignore                          # 忽略 .hm-runs/、.hc-runs/、mods/*/gpui-kit.d.ts、mods/*/*.error 等
│
├── bin/
│   └── hm                              # 引导脚本：将仓库根加入 sys.path 后调用 hitchmesh.cli:main
│
├── hitchmesh/                          # Python 包（Python >= 3.10，仅标准库）
│   ├── __init__.py                     # __version__
│   ├── __main__.py                     # python -m hitchmesh
│   ├── cli.py                          # 顶层 argparse 与子命令路由
│   ├── paths.py                        # XDG 路径、运行目录、仓库根解析的唯一定义处
│   ├── config.py                       # 统一配置加载（含旧配置回退）
│   ├── compat.py                       # 旧契约读兼容：标签、环境变量、目录、case.json 字段
│   ├── herdr.py                        # herdr-core `hc` 封装（HC_BIN 解析、send/read/keys/wait/kill 等）
│   ├── orchestrator.py                 # 原 skills/hc-subagent/scripts/hc-subagent.py
│   ├── session.py                      # 原 tools/hc-session/hc_session.py
│   ├── bundle.py                       # 原 tools/hc-run-bundle/hc_run_bundle.py
│   ├── case_store.py                   # 原 tools/hc-case-store/hc_case_store.py
│   ├── ops/                            # 安装、诊断与迁移
│   │   ├── __init__.py
│   │   ├── install.py                  # hm install / uninstall [cli|hooks|mods|skills]
│   │   ├── doctor.py                   # hm doctor
│   │   └── migrate.py                  # hm migrate --from-hc
│   └── adapters/                       # 按 Agent CLI 组织的接入与会话提取层
│       ├── __init__.py                 # Adapter 注册表：name -> Adapter
│       ├── base.py                     # Adapter 协议定义
│       ├── agy/
│       │   ├── __init__.py
│       │   ├── extract.py              # 原 tools/agy-session-extract/agy_extract.py
│       │   └── hook.sh                 # 原 tools/hc-session/agy-hook.sh（运行时资产，由 hm install hooks 部署）
│       └── pi/
│           ├── __init__.py
│           ├── extract.py              # 原 tools/pi-session-extract/pi_extract.py
│           └── extension.ts            # 原 tools/hc-session/pi-hc-session.ts（运行时资产）
│
├── tests/                              # 集中测试，消除同名模块冲突
│   ├── test_orchestrator.py
│   ├── test_session.py
│   ├── test_bundle.py
│   ├── test_case_store.py
│   ├── test_compat.py
│   ├── test_cli.py                     # 路由烟雾测试
│   ├── test_ops.py                     # install / doctor / migrate 的 dry-run 与幂等测试
│   └── adapters/
│       ├── test_agy_extract.py
│       └── test_pi_extract.py
│
├── mods/                               # herdr-app 原生桌面端可视化 Mod（原 herdr-mods/）
│   └── hitchmesh-handoff/              # 原 herdr-mods/subagent-handoff/
│       ├── mod.json
│       ├── jsconfig.json
│       ├── main.js
│       ├── parser.js
│       ├── parser.test.mjs
│       ├── fixtures/
│       └── README.md
│
├── skills/                             # 纯薄声明层（供 ~/.agents/skills/ 软链，不内嵌引擎代码）
│   ├── hitchmesh/                      # 原 skills/hc-subagent/（只调用 PATH 中的 hm）
│   │   ├── SKILL.md
│   │   └── references/
│   │       └── role-prompts.md
│   └── task-retro/                     # 保持通用复盘定位不变（同步对 hitchmesh / .hm-runs 的引用）
│       └── SKILL.md
│
└── docs/
    ├── architecture.md                 # 系统分层、数据流与 XDG 路径规范
    ├── migration-from-hc.md            # 分阶段改造与本机切换手册
    └── adr/
        ├── 0001-repo-layout.md         # 本文档
        └── 0002-naming-and-contracts.md
```

## 4. 关键结构决策

- **核心引擎与 Skill 声明分离**：`skills/hitchmesh/` 仅保留 `SKILL.md` 与 `references/role-prompts.md`，提示词与示例统一调用 `hm <subcommand>`。引擎目录变动不再影响已部署的 Skill。
- **包内 import，路径只在一处定义**：模块间直接 `from hitchmesh import bundle` 调用函数，不再以子进程拼路径调用脚本；运行时资产（`hook.sh`、`extension.ts`）通过 `Path(__file__).parent` 在所属 Adapter 包内定位。所有 XDG 目录、运行目录与仓库根解析集中在 `hitchmesh/paths.py`。
- **`bin/hm` 只做引导**：脚本将仓库根加入 `sys.path` 后调用 `hitchmesh.cli:main`，使仓库内直接运行、软链到 `~/.local/bin/hm`、`pipx install -e .` 三种方式行为一致，且无需引入 `HM_HOME` 或 `HM_BIN`。
- **Adapter 注册表**：每个 Agent 在 `hitchmesh/adapters/<agent>/` 内聚离线提取器与运行时资产，并向注册表声明 `Adapter` 协议；`bundle.py` 与 `ops/install.py` 通过注册表遍历能力，不再写死 `agy` / `pi` 路径（协议细节见 [architecture.md](../architecture.md)）。
- **运维能力进包，Makefile 做薄封装**：安装、卸载、诊断与迁移统一实现在 `hitchmesh/ops/`，可用标准 `unittest` 在临时 `HOME` 下测试 `dry-run`、幂等与回滚。安装前可直接执行 `./bin/hm install`，不存在自举问题。根目录 `Makefile` 只透传命令，同时承担跨语言检查（Python、Shell、Node、`herdr-app check`）。

## 5. 文件迁移映射

| 原路径 | 目标路径 | 迁移说明 |
| --- | --- | --- |
| `skills/hc-subagent/scripts/hc-subagent.py` | `hitchmesh/orchestrator.py` | 从 `skills/` 抽离；对 bundle / case-store 的子进程调用改为函数调用；`hc` 调用收敛到 `hitchmesh/herdr.py` |
| `skills/hc-subagent/scripts/test_hc_subagent.py` | `tests/test_orchestrator.py` | 改为包导入，mock 目标由子进程改为函数 |
| `skills/hc-subagent/SKILL.md` | `skills/hitchmesh/SKILL.md` | 切换为 `name: hitchmesh`，改用 `hm` 与 `.hm-runs/` |
| `skills/hc-subagent/references/role-prompts.md` | `skills/hitchmesh/references/role-prompts.md` | 同上 |
| `skills/task-retro/SKILL.md` | `skills/task-retro/SKILL.md` | 保留目录与 Skill 名，同步文内引用 |
| `tools/hc-session/hc_session.py` | `hitchmesh/session.py` | 查询逻辑保留；`hooks.json` 原子更新逻辑移入 `hitchmesh/ops/install.py` |
| `tools/hc-session/test_hc_session.py` | `tests/test_session.py`、`tests/test_ops.py` | 按查询与安装职责拆分 |
| `tools/hc-session/agy-hook.sh` | `hitchmesh/adapters/agy/hook.sh` | 归入 `agy` Adapter 目录作为运行时资产 |
| `tools/hc-session/pi-hc-session.ts` | `hitchmesh/adapters/pi/extension.ts` | 归入 `pi` Adapter 目录作为运行时资产 |
| `tools/hc-session/install.sh`、`uninstall.sh` | `hitchmesh/ops/install.py` | 合并为 `hm install hooks` / `hm uninstall hooks`，保留 `--dry-run`、备份与原子写入行为 |
| `tools/hc-session/README.md` | `docs/architecture.md` 与对应模块 docstring | 拆入架构文档与代码说明 |
| `tools/agy-session-extract/agy_extract.py` | `hitchmesh/adapters/agy/extract.py` | 由 `hm extract agy` 调用 |
| `tools/agy-session-extract/test_agy_extract.py` | `tests/adapters/test_agy_extract.py` | 改为包导入 |
| `tools/pi-session-extract/pi_extract.py` | `hitchmesh/adapters/pi/extract.py` | 由 `hm extract pi` 调用 |
| `tools/pi-session-extract/test_pi_extract.py` | `tests/adapters/test_pi_extract.py` | 改为包导入 |
| `tools/agy-session-extract/README.md`、`tools/pi-session-extract/README.md` | `docs/architecture.md` 的 Adapter 章节 | 合并 |
| `tools/hc-run-bundle/hc_run_bundle.py` | `hitchmesh/bundle.py` | 删除 `REPO_ROOT`、`AGY_EXTRACT_SCRIPT`、`PI_EXTRACT_SCRIPT`、`HC_SESSION_BIN` 查找，改用注册表与 `hitchmesh.session` |
| `tools/hc-run-bundle/test_hc_run_bundle.py` | `tests/test_bundle.py` | 改为包导入并同步断言 |
| `tools/hc-case-store/hc_case_store.py` | `hitchmesh/case_store.py` | 删除 `BUNDLE_SCRIPT`，改为调用 `hitchmesh.bundle`；配置读取改走 `hitchmesh/config.py` |
| `tools/hc-case-store/test_hc_case_store.py` | `tests/test_case_store.py` | 改为包导入并同步断言 |
| `tools/hc-run-bundle/README.md`、`tools/hc-case-store/README.md` | `docs/architecture.md` 的数据管线章节 | 合并 |
| `herdr-mods/subagent-handoff/` | `mods/hitchmesh-handoff/` | 迁入 `mods/` 并同步契约 |
| `tools/Makefile`、`herdr-mods/Makefile` | 根目录 `Makefile` | 收敛为单一入口；Mod 软链安装逻辑移入 `hm install mods` |

## 6. 影响与风险

正面影响：

- Skill 可独立部署，引擎位置变化不再影响 Skill。
- 新增 Agent 的改动范围收敛到单个 Adapter 目录与注册表一行。
- 测试直接针对函数编写，`hc` 调用集中在 `herdr.py`，mock 点唯一。
- 安装与诊断逻辑纳入单测覆盖，减少 Shell 脚本与 Python 代码双套维护。

代价与风险：

| 风险 | 缓解措施 |
| --- | --- |
| 模块不再支持 `python tools/xxx.py` 单文件运行 | 统一改为 `hm <cmd>` 或 `python -m hitchmesh <cmd>`，在 `README.md` 给出命令对照表 |
| 大范围搬迁与改名混在一起，导致 `git log --follow` 断裂且难以审阅 | 阶段 1 只做 `git mv` 与最小 import 修补且测试全绿；阶段 2 去路径耦合；阶段 3 再改契约名（详见 [migration-from-hc.md](../migration-from-hc.md)） |
| `orchestrator.py` 仍有约 3,280 行 | 本 ADR 不拆分该模块，避免把结构重构与逻辑拆解混在同一批次；后续按 `commands` / `index` / `spawn` 拆分另立 ADR（现已由 [ADR-0006](0006-orchestrator-modularization.md) 完成拆分） |
