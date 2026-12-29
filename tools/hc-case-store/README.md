# hc-case-store

跨仓库 `hc-subagent` 案例注册表、本地落盘待传队列、Google Drive（`rclone`）同步以及本地 Markdown 问题台账 CLI，零第三方依赖（仅 Python 3 标准库）。

## 组成与复用

- [hc_case_store.py](./hc_case_store.py)：主 CLI（`register` / `archive` / `upload-one` / `sweep` / `list` / `pull` / `ledger`）。
- [test_hc_case_store.py](./test_hc_case_store.py)：单元测试与本地目录 remote 端到端测试。
- 复用 [hc-run-bundle](../hc-run-bundle/README.md) 完成 `full` + `--with-diff` 打包与 `hc_subagent` 版本元信息采集。

## 配置

默认配置文件路径：`~/.config/hc-case-store/config.json`（可通过 `--config` 或 `HC_CASE_STORE_CONFIG` 覆写）。仓库内不写入任何个人路径。

```json
{
  "rclone_bin": "rclone",
  "rclone_remote": "gdrive:hc-subagent-cases",
  "ledger_dir": "~/.agents/local/notes/hc-subagent",
  "state_dir": "~/.local/share/hc-cases",
  "default_preset": "full",
  "with_diff": true,
  "mirror_ledger": true,
  "sweep_idle_minutes": 30,
  "spool_keep_days": 14
}
```

环境变量覆盖：`HC_CASES_RCLONE_BIN`、`HC_CASES_RCLONE_REMOTE`、`HC_CASES_LEDGER_DIR`、`HC_CASES_STATE_DIR`、`HC_CASES_MIRROR_LEDGER`。

当 `rclone_remote` 不包含 `:` 时，视为本地目录路径（直接文件拷贝/同步），便于离线验证与测试。

## 常用命令

```bash
# 1. 登记运行目录到本机注册表
python3 tools/hc-case-store/hc_case_store.py register \
    --task demo-task --run-dir .hc-runs/demo-task --repo-root "$PWD"

# 2. 打包入本地 spool 并异步上传（hc-subagent cleanup 默认方式）
python3 tools/hc-case-store/hc_case_store.py archive \
    --task demo-task --cwd "$PWD" --run-dir .hc-runs/demo-task --async-upload

# 3. 兜底巡检：重试 pending 队列、补录遗漏目录、清理过期缓存、镜像台账
python3 tools/hc-case-store/hc_case_store.py sweep --dry-run
python3 tools/hc-case-store/hc_case_store.py sweep

# 4. 查询与拉取案例
python3 tools/hc-case-store/hc_case_store.py list --since 2026-12-01
python3 tools/hc-case-store/hc_case_store.py pull --issue ISS-001 --unpack

# 5. 管理本地问题台账
python3 tools/hc-case-store/hc_case_store.py ledger init
python3 tools/hc-case-store/hc_case_store.py ledger new-issue --title "示例问题" --status open
python3 tools/hc-case-store/hc_case_store.py ledger list-issues --status verifying,regressed
python3 tools/hc-case-store/hc_case_store.py ledger sync-index
python3 tools/hc-case-store/hc_case_store.py ledger validate
```

## 运行测试

```bash
python3 -m unittest -v tools/hc-case-store/test_hc_case_store.py
```
