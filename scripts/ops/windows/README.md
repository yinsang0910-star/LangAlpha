# Aodink Windows 运维脚本 / Windows operations scripts

本目录收编 Windows 原生部署与调度脚本，全部纳入版本控制，**不含任何密钥或本机密码**：
数据库密码、Redis 密码等从 `<仓库根>\.env` 读取，路径与 owner 通过参数或环境变量覆盖。
All scripts are versioned; no secret or machine password lives here. Credentials come from
`<repo>\.env`; paths and owner are parameters or environment variables.

## 脚本 / Scripts

| 文件 | 用途 |
| --- | --- |
| `start-aodink.ps1` | 按序启动 PG(5433) → Redis(6379) → backend(8000) → web(5173)。WMI `Win32_Process.Create` + `ShowWindow=0` 无黑窗，幂等。健康检查查 `/health`、`/api/v1/autopilot/config` 与前端 `/`（不再查已删的 `/aodink`）。启动前按 8 MB 轮转各组件日志（见下）。若 `.env` 配了 `FUTU_OPEND_ADAPTER_TOKEN`，还会免黑窗启动可选的本机 7783 富途 MCP 适配器；未配完全跳过。 |
| `stop-aodink.ps1` | 反序停止富途适配器（仅在配置了 token 且端口在监听时）→ web → backend → redis → pg；PID 文件只含数字，仅在该 PID 正监听目标端口或为其祖先时才结束，避免复用 PID 误杀。 |
| `start-services.vbs` | 隐藏启动 `start-aodink.ps1`（任务 `Aodink-Services` 使用）。 |
| `run-autopilot.cmd` / `.vbs` | 自动交易周期包装：调用 `scripts\ops\check_trading_day.py --require-open` 预检；休市、节假日或非开盘时段跳过选股，改跑轻量账本对账；失败写入 `logs\autopilot-failures.log`。支持 `--market hk|us|cn`、`--owner-id`、`--trigger`、`--force`、`--home`、`--repo`。 |
| `run-ledger-sync.cmd` / `.vbs` | 账本同步包装：每日运行；休市日默认仍执行轻量对账（`--require-trading-day` 可改为跳过）。 |
| `run-prune-runs.cmd` / `.vbs` | 旧运行明细清理包装：调用 `scripts\ops\prune_old_runs.py`；保留天数来自 `--days` 或 owner 的 `ops:retention` 私有资产，两者都无时只打印统计不删除。 |
| `install-aodink-tasks.ps1` | 一键注册计划任务（`-DryRun` 只打印不注册）：`Aodink-Services`（登录）、`Aodink-Autopilot-HK`（09:25–16:15 每 5 分钟）、`Aodink-Autopilot-US`（21:25–05:05 每 5 分钟，跨冬令/夏令）、`Aodink-Ledger-Sync`（每日 17:10）、`Aodink-Prune-Runs`（每周日 04:10）。 |
| `../check_trading_day.py` | 复用 `market_protocol.calendars` 的交易日/开盘检查；退出码 0=开市/交易日、1=休市或非开盘、2=参数错误；`--force` 调试强制放行。 |
| `../prune_old_runs.py` | 清理超出保留窗口的 `rotation_run_item` 与 `autopilot_run.summary` 中 `skipped_intents`/`reconciliation` 数组（只留计数）；不动运行记录本身与 `autopilot_order` 订单台账。`--days N`、`--dry-run`、`--owner-id`；保留天数也可由 owner 的 active 私有资产 `scope={"ops":"retention"}`、`structured={"run_detail_days": N}` 提供；均未配置时只打印行数。 |

## 环境变量 / Environment

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `AODINK_REPO` | 仓库根（脚本上三级目录） | 代码与 `.venv` 所在目录 |
| `AODINK_NATIVE_ROOT` | `D:\Aodink-native` | 运行数据/日志/pgdata/redis 所在目录（`--home` 参数可覆盖） |
| `AODINK_OWNER_ID` | `local-dev-user` | 自动交易与账本同步的 owner（`--owner-id` 可覆盖） |

`.env` 中的 `DB_*`、`REDIS_PASSWORD`、`FUTU_OPEND_*` 由包装脚本加载；任务参数里不写密码。

可选富途 MCP 适配器（端口 7783）只认 `.env`：配 `FUTU_OPEND_ADAPTER_TOKEN` 即由 `start-aodink.ps1` 免黑窗拉起、`stop-aodink.ps1` 按归属停止（`FUTU_OPEND_ADAPTER_LISTEN` 可改监听地址，默认 `127.0.0.1:7783`；交易工具另需 `FUTU_OPEND_ADAPTER_ENABLE_ORDER_TOOLS=1`，仅 SIMULATE）。未配 token 时启动/停止脚本完全跳过它，副驾仍走只读 ledger 通道。

## 用法 / Usage

```powershell
# 启动 / 停止（普通 PowerShell 即可）
powershell -ExecutionPolicy Bypass -File scripts\ops\windows\start-aodink.ps1
powershell -ExecutionPolicy Bypass -File scripts\ops\windows\stop-aodink.ps1

# 查询交易日（今天 2027-01-01 元旦：退出码 1）
python scripts\ops\check_trading_day.py --market hk
python scripts\ops\check_trading_day.py --market hk --date 2027-01-04   # 正常交易日：退出码 0
python scripts\ops\check_trading_day.py --market us --require-open --at 2027-01-04T22:30:00+08:00

# 注册/预览计划任务（注册需管理员 PowerShell）
powershell -ExecutionPolicy Bypass -File scripts\ops\windows\install-aodink-tasks.ps1 -DryRun
powershell -ExecutionPolicy Bypass -File scripts\ops\windows\install-aodink-tasks.ps1
```

## 无黑窗与失败日志 / Hidden launch and failure logs

- 所有常驻进程由 WMI `Win32_Process.Create` 配合 `Win32_ProcessStartup.ShowWindow=0` 拉起，不继承调用方管道、不弹黑色控制台窗口。
- 计划任务动作统一为 `wscript.exe //B //Nologo <vbs>`，`.vbs` 再以窗口样式 0 启动对应 `.cmd`/PowerShell。
- 自动交易包装的非零退出记录到 `<Root>\logs\autopilot-failures.log`，完整输出在 `<Root>\logs\autopilot.log` 与 `<Root>\logs\ledger-sync.log`。

## 日志轮转与数据保留 / Log rotation and retention

- 轮转：`run-autopilot.cmd`、`run-ledger-sync.cmd`、`run-prune-runs.cmd` 在写日志前检查 `LOG_MAX_BYTES=8388608`（8 MB），超出即把当前日志 `move /Y` 为 `<name>.1`（只保留一份旧档，不删除业务记录）；`start-aodink.ps1` 的 `Rotate-Log` 对 `start-progress.log`、`postgres.log`、`pg-ctl-start.log`、`redis-stdout.log`、`backend.log`、`backend.err.log`、`frontend.log`、`frontend.err.log` 及适配器日志做同样轮转。
- 数据保留：`Aodink-Prune-Runs` 每周调用 `prune_old_runs.py`；未设置 `--days` 且 owner 没有 active 的 `ops:retention` 资产时只输出统计，不做任何删除；可随时手工 `--dry-run` 预演。
