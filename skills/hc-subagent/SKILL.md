---
name: hc-subagent
description: Spawn independent sub-agents (agy, pi, claude, codex) via herdr-core (hc) in single-shot review/fix mode or 3-role orchestrate mode (coord driving dev and review iterations), with per-role CLI/model overrides, Herdr desktop visibility, structured handoffs (.hc-runs/ with /tmp/hc-runs/ fallback), and strict worktree/git boundaries. Use when the user asks to delegate a code review, bug fix, second-opinion review, parallel workers, or a coordinated dev-review workflow via hc or Herdr.
---

# hc-subagent

通过 `hc`（`herdr-core`）调度独立、可观测、可接管的子终端，支持单兵快捷模式（`review` / `fix`）与三角色协调模式（`orchestrate`），默认挂载到当前 Herdr 桌面空间，并通过 [scripts/hc-subagent.py](scripts/hc-subagent.py) 封装初始化、拉起、状态巡检与清理。

所有角色的完整 Prompt 模板与交接文件结构见 [references/role-prompts.md](references/role-prompts.md)。

## 1. 模式选型

| 模式 | 适用场景 | 拓扑结构 |
| --- | --- | --- |
| `review` | 单次独立只读评审（diff、PR/MR、指定文件、异构模型二审） | L0 → 1 个只读终端 |
| `fix` | 范围明确、可直接验证的局部缺陷修复或小改动 | L0 → 1 个修复终端 |
| `orchestrate` | 需要「实现 → 评审 → 返修 → 复审」多轮收敛的复杂改动 | L0 → L1（`coord`）→ L2（`dev` + `review`） |

## 2. 三层受控拓扑与权限边界

仅允许 **1 层嵌套**（L0 → L1 → L2），严禁 L2 再拉起子代理：

```mermaid
flowchart LR
    L0["L0 主会话（冻结范围 / 确认 worktree / 把关 Git 写操作）"] --> L1["L1 协调者 coord（唯一可拉起 L2，最多 3 轮）"]
    L1 -->|"1. 派发并等待停稳"| Dev["L2 开发者 dev（可写范围受限）"]
    L1 -->|"2. dev 停稳后串行唤醒"| Rev["L2 评审者 review（严格只读）"]
```

- **L0（主会话）**：人类交互入口与总控。负责冻结 `task.md`（目标、允许修改范围、验收命令）、派发前确定工作区、启动 L1（或单兵 `review`/`fix`）、接收最终汇报，并把关 `git commit`、合并与收尾清理。
- **L1（协调者 `coord`）**：唯一允许拉起 L2 子终端的角色。自主驱动 `dev → review → 修复 → 复审`（默认最多 3 轮）。必须确保 `dev` 停稳并退出运行命令后再唤醒 `review` 访问同一工作区，防止读写竞争。
- **L2（`dev` 与 `review`）**：严禁嵌套拉起子代理；全程禁止 `git commit`、`git push`、`git worktree add` 或任何分支写操作。`review` 严格只读。

### L1 自治边界与升级条件（L1 → L0）

L1 在 `max_rounds` 上限内自主迭代，仅在以下 4 类情况暂停并向 L0 汇报：

- **达标**：`review` 确认无 `P0`/`P1` 阻断项，且 `dev` 的本地验收命令实际跑通；
- **超轮次**：达到轮次上限（默认 3 轮）仍有未收敛的 `P0`/`P1`；
- **阻塞或报错**：任一 L2 进入 `blocked`（需要人工确认/授权）或 `error`；
- **触及边界**：需要扩大修改范围、新建 worktree，或需要执行任何 Git 写操作。

## 3. Git 与 Worktree 边界对齐

遵循仓库的 [worktree-management](../worktree-management/SKILL.md) 与 `git-delivery-governance` 契约：

- **新建 worktree 必须前置确认**：默认直接复用当前干净工作区；若需隔离或当前工作区有冲突改动，必须由 L0 先向用户报告并取得确认后执行 `git worktree add`，再把新路径通过 `--cwd` 传给 L1/L2。L1 与 L2 不得自行创建 worktree。
- **Git 写操作归 L0**：L1/L2 仅负责文件改动、验证与只读评审。`git commit`、推送、合并、删除分支或清理 worktree 均由 L0 在人工授权后执行。

## 4. 默认 CLI、模型策略与安全参数

三个角色（`coord`、`dev`、`review`）默认继承调用方当前 CLI 与模型（若无法从终端元数据或 `HC_CALLER_CLI` 识别，则按 `HC_DEFAULT_CLI` > `config.default_cli` > `agy` 回退，并在 stderr 输出 warning），同时支持按角色独立覆写 `--cli`（`agy`、`pi`、`claude`、`codex`）、`--model`、`--effort`、`--thinking`、`--provider`、`--mode` 与可重复 `--extra-arg`。未知的 `--effort`、`--mode`、`--thinking` 值仅向 stderr 输出 warning 并原样透传给目标 CLI。

### 可选零依赖 JSON 配置文件

`spawn` 支持通过标准库 `json` 加载可选配置文件，路径优先级为：

1. `--config <path>`
2. `$HC_SUBAGENT_CONFIG`（非空时）
3. `~/.config/hc-subagent/config.json`（默认路径不存在时静默忽略）

显式指定路径（`--config` 或 `$HC_SUBAGENT_CONFIG`）不存在或无法读取、JSON 解析失败、顶层非对象或字段类型错误时，脚本直接退出（exit code `2`）。未知顶层键、未知 `template_candidates` 角色键、未知 `cli_overrides` CLI 键及未知 `cli_overrides.<cli>` 子键仅向 `stderr` 输出 warning，不阻断执行。

示例配置：

```json
{
  "default_cli": "codex",
  "no_space": false,
  "template_candidates": {
    "review": ["my-reviewer", "reviewer"],
    "dev": []
  },
  "cli_overrides": {
    "codex": {
      "base_args": ["--no-daemon", "--full-auto"],
      "readonly_args": ["--sandbox", "read-only"]
    },
    "pi": {
      "readonly_args": []
    }
  }
}
```

- `default_cli`（`str`）：仅在未传 `--cli` 且无法从调用方元数据 / `HC_CALLER_CLI` 识别时生效；优先级低于 `HC_DEFAULT_CLI`。
- `no_space`（`bool`）：默认 `true`（省略 `herdr.space` 标签）；设为 `false` 时自动探测并附加 `herdr.space` 标签（优先级：`--no-space` / `--space` > `$HC_SUBAGENT_NO_SPACE` > `config.no_space`，`--space` 与 `--no-space` 不可同时使用）。
- `template_candidates`（`dict[str, list[str]]`）：按角色覆写自动匹配的 `hc` 模板名列表；显式传 `[]` 表示该角色不自动匹配模板。
- `cli_overrides.<cli>.base_args`（`list[str]`）：替换该 CLI 的默认基础参数（`codex` 默认为 `["--no-daemon"]`，其他 CLI 默认为 `[]`）；显式传 `[]` 可清空默认基础参数。
- `cli_overrides.<cli>.readonly_args`（`list[str]`）：仅在 `review` 等只读角色且未显式传 `--mode` 时生效，替换内置只读参数；显式传 `[]` 可清空内置只读参数。

### `--extra-arg` 透传

`spawn` 支持可重复传入 `--extra-arg`，用于向目标 CLI 透传额外参数。建议始终使用 `--extra-arg=--flag`（等号形式），避免 `argparse` 将以 `-` / `--` 开头的值误解析为脚本自身选项：

```bash
python3 ~/.agents/skills/hc-subagent/scripts/hc-subagent.py spawn \
    --role dev --task auth-fix --cli codex \
    --extra-arg=--config --extra-arg=foo=bar \
    --prompt "Fix the bug" --dry-run
```

- `--extra-arg` 计入参数覆写（不会自动匹配 `hc` 模板）。
- 参数会插入到各 CLI 的 `prompt` / `agy -i` / `pi --` 之前。
- 若同时显式传 `--template` 与 `--extra-arg`，会在 `stderr` 输出 warning 提示模板模式下 `--extra-arg` 不生效（不阻断执行）。

启动策略按优先级执行：

1. **模板优先**：未覆写 CLI/模型/推理参数，且本机 `hc templates` 存在匹配模板（`review` → `reviewer`/`review`，`dev`/`fix` → `implementer`/`dev`/`fix`，`coord` → `coordinator`/`coord`）时优先使用模板。
2. **CLI 安全参数组装**：无匹配模板或指定覆写时，由 `hc-subagent.py spawn` 按 CLI 自动组装交互式参数：
    - `agy`：只读角色自动带 `--mode plan`，支持 `--model`、`--effort`，以 `-i` 传入首条指令。
    - `pi`：默认持久化会话（需临时不落盘时显式传 `--no-session`），只读角色自动带 `--exclude-tools edit,write`，支持 `--provider`、`--model`、`--thinking`，通过 `@file` 附加长指令。
    - `claude`：只读角色自动带 `--permission-mode plan`，支持 `--model`、`--effort`，以交互位置参数启动（禁用 `-p`/`--print` 一次性模式）。
    - `codex`：默认附加 `--no-daemon`（可通过 `cli_overrides.codex.base_args` 覆写，确保命令受 `hc` 管理），只读角色自动带 `--sandbox read-only`，支持 `--model` 与 `--effort`（映射为 `-c model_reasoning_effort=...`）。

## 5. 双向通信与结构化交接协议

### 共享运行目录与产物

所有中间与交付文档统一写入受控运行目录 `<run_dir>`，按优先级自动解析：

1. **显式覆写**：`--run-dir <path>`（或环境变量 `HC_SUBAGENT_RUN_DIR` / `HC_SUBAGENT_RUNS_ROOT`）。
2. **项目内共享目录（默认，Git 仓库内）**：`<主仓根目录>/.hc-runs/<task-id>/`（通过 `git rev-parse --git-common-dir` 解析主仓根，**跨所有 worktree 天然共享**，且将 `.hc-runs/` 写入本机全局 `~/.gitignore_global` 避免污染团队 `.gitignore`）。
3. **统一临时目录（非 Git 目录回退）**：优先读取环境变量 `HC_SUBAGENT_TMP_ROOT`，否则使用 `<tempfile.gettempdir()>/hc-runs/<task-id>/`（如 `/tmp/hc-runs/<task-id>/`，同时在解析既有任务时保留对历史 `/tmp/hc-runs/<task-id>` 与 `/tmp/hc-<task-id>` 的回退）。

| 文件 | 写入方 | 核心内容 |
| --- | --- | --- |
| `meta.json` | 脚本 `init` | 任务元信息（`task_id`、`scope`、`project`、`repo_root`、`workdir`、`created_at`），供 `list` / `prune` 识别归属与生命周期 |
| `task.md` | L0 | 冻结后的任务目标、允许修改范围与排除项、验收命令、最大轮次、约束边界与实际 `runtime_dir` |
| `dev-r<N>.md` | `dev` | 第 N 轮改动文件清单、核心变更说明、实际验证命令与输出 |
| `review-r<N>.md` | `coord` 代写（或支持写入的后端直写） | 第 N 轮按 `P0`/`P1`/`P2` 分级的发现、上轮问题复核结论、是否放行；只读 `review` 直接在终端输出完整 Markdown 报告，由 `hc-subagent.py wait --capture-review --read-lines 700` 采集校验后原子代写 |
| `final.md` | `coord` | 汇总报告：必填 `status` 与 `retro_recommended` 字段、各轮状态、最终改动清单、验证证据、遗留项与人工决策建议 |

### 单通道等待与原生字段校验协议（ADR-004）

- **单通道 `idle` 等待**：L2（`dev` / `review`）完成工作后直接停稳进入 `idle` 待命，**不再在正常完成时调用 `hc send` 回执**，避免迟到的 `hc send` 双重唤醒父终端及触发沙盒权限弹窗。`hc send` 仅保留给：父 → 子唤醒活终端（R2+ 复工）与 `coord` → L0 的终态/紧急阻塞升级。
- **脚本收口校验**：统一使用 `hc-subagent.py wait` 调用 `hc wait <addr> --json --timeout <remaining>`，仅在 `state == "live"` 且 `status.state` 为 `idle`/`done` 时才执行落盘校验：
    - 存在性与大小（默认 `--min-bytes 100`）；
    - `mtime` 新鲜度检查（默认优先取同目录 `<role>-prompt-r<N>.md` 的 `mtime`，其次终端创建时间或 `wait` 开始时刻；可通过 `--since` 显式指定或 `--since 0` 关闭）；
    - 原生终态字段轻量校验（`--profile auto|dev|review|final|none`）：`dev` 校验包含验证/测试结果证据，`review` 校验包含 `PASS`/`FAIL`/`CHANGES_REQUESTED`/`APPROVE`，`final` 校验包含 `status` 与 `retro_recommended`；**严禁依赖任何人工 HTML 尾标**。
- **`blocked (auth)` 去抖**：启动初期 `--auth-grace` 窗口（默认 `15` 秒，`0` 关闭）内对瞬态 `auth`/`OAuth` 握手阻塞自动去抖重试；超期或非 `auth` 的 `blocked`（如 `permission`/`question`）立即非 0 失败并透传详情。
- **只读 `review` 终端采集（ADR-002 + ADR-004）**：严格只读模式下的 `review` 不主动调用写文件工具，直接在终端输出完整 Markdown 报告；`hc-subagent.py wait --capture-review --read-lines 700`（建议区间 `600`–`800`）在停稳后采集输出、提取最后一份评审报告、校验结论字段并原子写入 `review-r<N>.md`（目标文件已新鲜且有效时直接复用；校验失败不写坏文件并返回非 0）。
- **禁止 `hc keys` 代批弹窗**：`coord` 严禁使用 `hc keys` 替 L2 批准写文件或越权命令弹窗；异常时先用 `hc read <addr>` 诊断。

## 6. 终端复用、Herdr 可见性与收尾

- **活终端复用**：多轮迭代中，`dev` 与 `review` 默认通过 `hc send` 复用同一活终端；仅当上轮评审触发大幅返工，或需要异构模型做独立二审时，才新开干净的评审终端。
- **Herdr 可见性与统一标签**：默认省略 `herdr.space` 标签（`no_space: true`）；如需挂载到当前 `herdr.space`，可通过显式 `--space <id>`、`$HC_SUBAGENT_NO_SPACE=0` 或配置文件 `no_space: false` 启用（启用后先查 `hc get "$HC_TERMINAL_ID" --json`，兜底 `herdr-app ls`）。统一附加标签：
    - `herdr.space=<space_id>`
    - `hc.task=<task-id>`
    - `hc.role=coord|dev|review|fix`
    - `hc.parent=<parent_id>`
- **保留优先**：达标汇报 L0 后默认保留活终端，方便人类随时 `hc attach` 接管或追问；仅在 L0/用户确认收尾后，执行 `cleanup` 统一 `hc kill && hc rm` 并清理 `<run_dir>`；`init`、`spawn` 与 `cleanup` 会通过非阻断软钩子联动 `hc-run-bundle` 与 `hc-case-store` 完成任务登记、会话 `bind` 与清理前异步归档（可用 `--no-archive` 或 `HC_SUBAGENT_NO_ARCHIVE=1` 跳过）；日常可通过 `list` 与 `prune --dry-run` 巡检并回收项目内 `.hc-runs/` 及 `/tmp/hc-runs/` 中的孤儿目录。

## 7. Launcher 脚本速查

使用 [scripts/hc-subagent.py](scripts/hc-subagent.py)（零外部依赖，Python 3 标准库）：

```bash
# 1. 初始化任务运行目录（Git 仓内默认 <repo>/.hc-runs/<task-id>/，非 Git 回退 /tmp/hc-runs/<task-id>/）
python3 ~/.agents/skills/hc-subagent/scripts/hc-subagent.py init \
    --task auth-fix \
    --goal "修复 token 刷新竞态并补齐单测" \
    --scope "src/auth/ 及 tests/auth/" \
    --verify "pytest tests/auth/ -q" \
    --workdir "$PWD"

# 2. 预览（--dry-run）或实际拉起 L1 协调者（继承当前 CLI 与模型）
python3 ~/.agents/skills/hc-subagent/scripts/hc-subagent.py spawn \
    --role coord \
    --task auth-fix \
    --cwd "$PWD" \
    --prompt-file .hc-runs/auth-fix/coord-prompt.md \
    --dry-run

# 3. 异构模型拉起只读评审（例：claude 或 pi）
python3 ~/.agents/skills/hc-subagent/scripts/hc-subagent.py spawn \
    --role review \
    --task auth-fix \
    --cwd "$PWD" \
    --cli pi --model anthropic/claude-sonnet-4 --thinking medium \
    --prompt-file .hc-runs/auth-fix/review-prompt-r1.md

# 4. 单通道等待并校验 dev 产物 / 采集只读 review 终端报告（ADR-004）
python3 ~/.agents/skills/hc-subagent/scripts/hc-subagent.py wait \
    --task auth-fix --role dev --expect dev-r1.md --profile dev --timeout 180 --json
python3 ~/.agents/skills/hc-subagent/scripts/hc-subagent.py wait \
    --task auth-fix --role review --expect review-r1.md --profile review \
    --capture-review --read-lines 700 --timeout 180 --json

# 5. 按 hc.task 查看本任务全部终端与运行目录产物
python3 ~/.agents/skills/hc-subagent/scripts/hc-subagent.py status --task auth-fix

# 6. 用户确认收尾后预览并清理任务终端与运行目录
python3 ~/.agents/skills/hc-subagent/scripts/hc-subagent.py cleanup --task auth-fix --clean-dir --dry-run
python3 ~/.agents/skills/hc-subagent/scripts/hc-subagent.py cleanup --task auth-fix --clean-dir
python3 ~/.agents/skills/hc-subagent/scripts/hc-subagent.py cleanup --task auth-fix --clean-dir --no-archive  # 跳过清理前自动归档

# 7. 巡检与安全回收项目内 .hc-runs/ 与 /tmp/hc-runs/ 中的孤儿目录
python3 ~/.agents/skills/hc-subagent/scripts/hc-subagent.py list
python3 ~/.agents/skills/hc-subagent/scripts/hc-subagent.py prune --older-than 7 --dry-run
python3 ~/.agents/skills/hc-subagent/scripts/hc-subagent.py prune --older-than 7
```

## 8. 执行流程

### 单兵模式（`review` / `fix`）

1. 明确范围与验收命令，执行 `init --task <task-id>` 初始化 `<run_dir>`（或直接写入 `.hc-runs/<name>/prompt.md` / `/tmp/hc-runs/<name>/prompt.md`），按 [references/role-prompts.md](references/role-prompts.md) 第 1 节填写指令。
2. 调用 `hc-subagent.py spawn --role review|fix ...` 拉起子终端，确认 `first_message.sent` 不为 `false`。
3. 使用单通道等待命令等待停稳并校验/采集报告（不要让子终端调用 `hc send`）：
    - 只读 `review`：`hc-subagent.py wait --task <task-id> --role review --expect review-r1.md --profile review --capture-review --read-lines 700 --timeout 180`
    - 局部 `fix`：`hc-subagent.py wait --task <task-id> --role fix --expect dev-r1.md --profile dev --timeout 180`（并额外核查 `git status --short`、`git diff` 与真实测试结果）。
4. 向用户交付结论；用户确认收尾后再清理终端与运行目录。

### 三角色串联模式（`orchestrate`）

1. **L0 冻结与建档**：确认工作区路径（如需新建 worktree 先请示用户），优先读取目标仓 `Makefile` / `AGENTS.md` 的测试入口并做最小化探活确认验收命令在本机可执行，再运行 `hc-subagent.py init --task <task-id> ...` 获取 `<run_dir>`（默认 `<主仓根目录>/.hc-runs/<task-id>`，非 Git 回退 `/tmp/hc-runs/<task-id>`）并补全 `<run_dir>/task.md`。
2. **L0 启动 L1**：按 [references/role-prompts.md](references/role-prompts.md) 第 2.1 节写入 `<run_dir>/coord-prompt.md`，运行 `hc-subagent.py spawn --role coord --task <task-id> ...`。
3. **L1 自主串联 L2**：L1 读取 `<run_dir>/task.md`，严格串行驱动 `dev`（写入 `dev-r<N>.md` 并停在 `idle`，`coord` 用 `hc-subagent.py wait` 校验）→ 停稳后唤醒只读 `review`（在终端打印完整报告并停在 `idle`，`coord` 用 `hc-subagent.py wait --capture-review --read-lines 700` 采集校验并原子代写 `review-r<N>.md`）→ 未清零 `P0`/`P1` 则先落盘 `*-prompt-r<N>.md` 再复用终端返修与复审（默认最多 3 轮）。
4. **L1 升级或交付 L0**：满足达标、超轮次、阻塞/报错或触及边界时，L1 写入含 `status` 与 `retro_recommended` 字段的 `<run_dir>/final.md` 并 `hc send <L0_ID>` 汇报，保留 L2 活终端。
5. **L0 复核与收尾**：L0 阅读 `final.md` 并抽检仓库 `git diff` 与验证证据；若 `retro_recommended: yes` 或本轮出现多轮返修、`P0` 缺陷、环境契约偏差，可在清理前按需调用 [task-retro](../task-retro/SKILL.md) Skill 蒸馏规则提案；经用户确认后依次处理 Git 提交/合并及 `hc-subagent.py cleanup --task <task-id> --clean-dir`。

## 9. Gotchas

- **禁止嵌套 `tmux`**：`hc` 原生持久化终端并支持 `hc attach`，不要在子终端外再套 `tmux`。
- **统一走单通道 `hc-subagent.py wait`**：禁止用 `sleep` 轮询业务执行，也不要要求 L2 在正常完成时调用 `hc send`（避免迟到回执双重唤醒与沙盒弹窗）。
- **校验 `first_message.sent`**：带首条任务启动时若 `first_message.sent` 为 `false`，先用 `hc read <t>` 检查信任/权限弹窗并处理，不要盲目重发。
- **`blocked (auth)` 启动去抖**：`wait` 默认提供 `--auth-grace 15`（`0` 关闭）过滤启动瞬态 OAuth/auth 握手阻塞；超期或 `permission`/`question` 等真实弹窗会立即非 0 失败并透传详情。
- **严禁 `coord` 用 `hc keys` 放行弹窗**：若 L2 触发写文件或越权命令弹窗，`coord` 必须暂停并先 `hc read` 诊断后升级 L0，绝不能代为按确认键。
- **只读 `review` 采集行数**：采集完整评审报告时使用 `--read-lines 700`（建议范围 `600`–`800`），避免行数过小截断长报告；校验失败不会写坏目标文件。
- **生命周期状态不等于验收通过**：`idle` / `done` 仅代表轮次静默；L1/L0 必须以元信息、原生终态字段、`git diff` 与实际命令输出为准（不依赖人工 HTML 尾标）。
- **子终端生命周期**：子终端默认随父终端退出而结束；仅在需要脱离父进程存活时显式传入 `--outlive-parent`。
- **保持 `OSC 7501` 状态上报**：使用交互式 CLI 启动（避免 `pi -p`、`claude -p`），确保 `hc wait` 与 Herdr 桌面能准确识别 `working`、`blocked`、`done`、`error`。
- **可选可视化看板**：若使用 `herdr-app` 桌面端，可通过仓库内的 [subagent-handoff Mod](../../herdr-mods/subagent-handoff/README.md) 实时观测流程图、评审结论与交接文档。
