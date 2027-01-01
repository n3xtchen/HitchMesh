# HitchMesh AGENTS 指南

本文件记录仓库内已确定的工程与测试约束，供 Agent 与协作者共同遵守。

## 运行时与开发依赖

- `hitchmesh/` 运行时保持**零第三方依赖**（`pyproject.toml` 中 `dependencies = []`，`requires-python = ">=3.10"`），保证 `bin/hm` 软链后免安装直接运行。
- 开发与测试环境统一使用 `uv` + `pytest`，依赖通过 `pyproject.toml` 的 `[dependency-groups] dev` 与 `uv.lock` 管理。
- 命令行入口保留 `bin/hm` 与 `[project.scripts]`（`hm`、`hitchmesh`）双路径，均指向 `hitchmesh.cli:main`。

## 常用入口

- 同步开发环境：`uv sync`
- 运行全部测试：`make test`（内部执行 `uv run pytest` 与 `node --test mods/hitchmesh-handoff/parser.test.mjs`）
- 运行覆盖率：`make coverage`（内部执行 `uv run pytest --cov`，配置见 `pyproject.toml` 的 `[tool.coverage.*]`，含子进程追踪）
- 运行静态检查：`make check`（Python 编译、Shell 语法/shellcheck、JS 语法、`herdr-app check`、旧契约白名单扫描）

## 架构与模块边界约束

- **编排核心模块边界与零第三方依赖**：`hitchmesh/orchestrator/` 运行时保持零第三方依赖（`dependencies = []`），允许复用同包基础模块 `hitchmesh.config`、`hitchmesh.paths` 与核心终端底座 `hitchmesh.herdr`（单一真源，避免重复封装与伪抽象），但严禁直接导入可选模块（`session`、`bundle`、`case_store`、`adapters`），由 `tests/test_optional_deps.py` 的子进程隔离测试强制校验。
- **终端原语收敛与可选钩子**：对 `herdr-core`（`hc`）的子进程调用与退出码语义统一收敛在 `hitchmesh/herdr.py`，由 `hitchmesh/orchestrator/` 直接调用；后续接入第二套终端运行时（如 Rex）时再按真实双后端交集抽象。`orchestrator/hooks.py` 保留 `LifecycleHook` 协议供外部按需扩展；可选模块（`bundle`、`case_store`、各 Adapter）按需懒加载并在缺失时告警降级，不得阻塞核心编排。
- **状态并发锁与安全删除守卫**：修改 `meta.json` 或全局 `index.json` 必须经 `hitchmesh/orchestrator/workspace.py` 的 `_file_lock`（`fcntl.flock` 排他锁）与 `common._atomic_write_text` 原子写入；删除任何运行目录前必须经过 `assert_safe_rmtree_target` 守卫（禁止删除系统/容器目录、含 `.git` 目录以及缺少 `meta.json`/`task.md` 标记的非受管自定义目录）。

## 测试编写约定

- 存量不动，增量用 `pytest`：既有 `unittest.TestCase` 测试保留原样（`pytest` 原生兼容），不做无意义的批量重写。
- 新增测试文件或新增用例统一使用纯 `pytest` 风格：
    - 使用顶层函数 `def test_xxx(...):` 与原生 `assert`；
    - 使用 `tmp_path`、`monkeypatch`、`@pytest.mark.parametrize`、`pytest.raises(...)` 等原生能力；
    - 重构既有测试文件时，顺手迁至纯 `pytest` 风格。

## 相关文档

- [README.md](README.md)
- [系统架构与路径规范](docs/architecture.md)
- [ADR-0001：仓库目录重设计与包化架构](docs/adr/0001-repo-layout.md)
- [ADR-0002：命名体系、契约边界与兼容窗口](docs/adr/0002-naming-and-contracts.md)
- [ADR-0003：基于 herdr-core 托管交互式终端作为唯一编排底座](docs/adr/0003-herdr-core-runtime.md)
- [ADR-0004：单通道等待与文件元信息、原生终态字段校验](docs/adr/0004-single-channel-wait.md)
- [ADR-0005：只读 review 经 CLI 结束 Hook 自动落盘与三级兜底](docs/adr/0005-review-hook-auto-dump.md)
- [ADR-0006：编排核心零依赖模块化拆分与组合根架构](docs/adr/0006-orchestrator-modularization.md)
