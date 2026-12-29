# 任务目标：demo-four-round-rework（4 轮返修示例）

用于直接验证 `subagent-handoff` Mod 的多轮返修与响应式布局：

- 宽屏（≥ 640px）：超过 3 轮默认分段折叠（`R1–R2 (4节点) ▸`）、`全部展开 / 恢复分段折叠`、`↩ FAIL` 跳转评审、Session 聚光灯锁定（`S1` / `S2`）。
- 窄屏（< 640px）：整轮合并单行步进条（`[R1–R3] [F4✓] [R4✓] [final✓]`）、`⋯` 菜单任务级信号（含 `artifact_warnings` 与 `! retro`）、展开态纵向链路与 `Esc/↑/↓/Enter` 键盘导航、归档态自动隐藏底栏。
