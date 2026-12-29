# subagent-handoff

面向 [hc-subagent](../../skills/hc-subagent/SKILL.md) 的 `herdr-app` 原生可视化交接看板 Mod，用于观测多轮任务流转、终端状态与交接文档（`.hc-runs/<task-id>/`）。

## 能力概览

- **多源任务发现与跨仓切换**：默认按当前 Space 合并 `.hc-runs/*`、全局索引 `~/.local/state/hc-subagent/index.json`、活终端 `hc.task` 与手动加载目录；任务选择器支持切换「当前 Space / 全部」查看跨仓与已清理记录。
- **宽/窄屏自适应布局（`640px` 断点）**：通过根容器 `on_size_change` 监听当前 Pane 宽度自动切换：
    - **宽屏（≥ `640px`）**：采用「上方横向流程图 + 下方详情区」可拖拽上下分栏；按整轮打包防折行拆断，超过 3 轮默认分段折叠（点旧轮次胶囊展前折后，点「全部展开」铺开全部），支持一键收起为顶部胶囊进度条。
    - **窄屏（< `640px`，如 Split Right）**：取消拖拽分隔条，采用详情优先布局——顶部任务选择器 + `⋯` 菜单（统一收纳 `P0/P1/P2`、`artifact_warnings`、`! retro`、筛选、刷新、`Keep` 与 `Capture`）、单行不折行/不横滚步进条（按整轮区间合并如 `R1–R3`）、其他节点 `blocked`/异常非侵入提示条，以及随节点状态显隐的底部操作栏（等待确认突出 `Peek`，进行中/保活显示 `Send` + `Peek`，已清理自动隐藏）。
    - **窄屏展开态全流程**：点步进条 `▾` 展开覆盖式单列纵向链路（向下连线直接标注 `返修 RN`，`FAIL` 卡片显示 `P0/P1/P2`，展开自动滚至当前节点并支持「回当前」与 `Esc`/`↑`/`↓`/`Enter` 键盘导航）。
- **统一 Session 聚光灯与终端交互**：宽/窄屏默认保持全部节点正常亮度，点击卡片只切换详情；点击 `Session:` 图例开启并锁定同 Session 聚光灯高亮（窄屏收起后保留锁定状态）。详情区支持切换 `Out`、`In` 与活终端 `Live`（含进行中耗时、阻塞预览与无标签子终端按 `parent` 挂载）。

## 安装与卸载

在仓库根目录执行（默认软链到 `~/.config/herdr-app/mods/subagent-handoff`，可通过 `HERDR_APP_HOME` 覆盖）：

```bash
make -C herdr-mods install DRY_RUN=1   # 预演
make -C herdr-mods install             # 创建软链
make -C herdr-mods uninstall           # 移除指向本仓的软链
```

如果目标路径已存在非软链真实目录，`install` 会报错退出以避免覆盖本地改动。

## 打开方式

安装后在 `herdr-app` 命令面板搜索以下条目：

- `Subagent Handoffs (Tab)`：在新 Tab 打开全屏看板（读取当前 Space 真实任务）
- `Subagent Handoffs (Split Right)`：在右侧分屏打开看板（读取当前 Space 真实任务）
- `Subagent Handoffs (Demo)`：在新 Tab 打开内置示例看板（隔离加载 `fixtures/` 中的 3 套案例，不混入日常任务）
- `Subagent Handoffs (Demo · Split Right)`：在右侧分屏直接预览窄屏内置示例（覆盖 4 轮分段折叠/整轮步进条、单轮直过归档、评审异常提示条）

## 校验与测试

```bash
make -C herdr-mods check   # Node 语法检查 + herdr-app check
make -C herdr-mods test    # 运行 parser.test.mjs 单元测试
```

如需在本目录获得 `gpui-kit` 编辑器类型提示，可按需运行 `gpui-shell types herdr-mods/subagent-handoff` 生成本机 `gpui-kit.d.ts`（已被 `.gitignore` 忽略）。
