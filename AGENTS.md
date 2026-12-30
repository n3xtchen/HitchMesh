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

## 测试编写约定

- 存量不动，增量用 `pytest`：既有 `unittest.TestCase` 测试保留原样（`pytest` 原生兼容），不做无意义的批量重写。
- 新增测试文件或新增用例统一使用纯 `pytest` 风格：
    - 使用顶层函数 `def test_xxx(...):` 与原生 `assert`；
    - 使用 `tmp_path`、`monkeypatch`、`@pytest.mark.parametrize`、`pytest.raises(...)` 等原生能力；
    - 重构既有测试文件时，顺手迁至纯 `pytest` 风格。

## 相关文档

- [README.md](README.md)
- [ADR-0001：仓库目录重设计与包化架构](docs/adr/0001-repo-layout.md)
