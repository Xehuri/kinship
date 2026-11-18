# PC 采集引擎 (pc-sensor)

Windows 上由桌面端内置的采集引擎：采集前台窗口 / 无人 / 锁屏并上报后端，另附本地数据预览源。
它不再是独立应用——**由桌面端以子进程启动，经 stdin/stdout 行分隔 JSON-RPC 通讯，不监听端口、没有网页**。
功能、协议、配置详见 `README.md`；本文件只写 agent 工作约束。

## 结构

| 路径 | 职责 |
|------|------|
| `pc_sensor_app.py` | 入口：只支持 `--stdio`；日志、数据目录、父进程看门狗、启停编排 |
| `pc_sensor/ipc.py` | JSON-RPC 分发、`ready`/`status` 事件、EOF 收尾（方法表见 README） |
| `pc_sensor/manager.py` | 采集编排、配置持久化、上传队列驱动 |
| `pc_sensor/uploader.py` / `transport.py` / `pairing.py` | 后端上报、端点选择、配对 |
| `pc_sensor/window_tracker.py` / `idle_tracker.py` / `secret_store.py` | 前台窗口 / 空闲锁屏 / DPAPI |
| `pc_sensor/preview/` | 本地预览（截屏、OCR、剪贴板、活跃度、应用时间线），零上传、只存内存 |
| `tests/` | pytest 单元/集成测试（Linux 可跑，Windows-only 用 skip 标注） |

## 硬规则

- **本机零 HTTP**：引擎不得 import fastapi/uvicorn，不得 bind/listen 任何端口，不得提供网页或静态资源；一切对外交互只走 stdio 协议。
- **零上传（预览）**：`pc_sensor/preview/` 不得 import 或引用 `uploader` / `transport` / `manager`，不得把截图、OCR 文本、剪贴板内容写入磁盘（只有 `preview_config.json` 配置可落盘），不得发起任何对外网络请求。`tests/test_pc_preview_zero_upload.py` 守这条线。
- **协议字段冻结**：stdout 只允许契约里的响应/事件形状；日志只写文件与 stderr；单条 JSON 行不得超过 16 MiB；内部异常转 `error.code="internal"`，不得让进程退出。
- **启动参数**：桌面端固定传 `--stdio --data-dir <dir> --parent-pid <pid>`；`--silent` / `--no-tray` 仅为兼容保留。
- **凭据**：密码明文不落盘（只允许 DPAPI 密文）；`auth.token` 只返回内存快照，不写日志；不得把 Token 放进文件名/URL 或日志。
- **进程管理**：结束进程只按 PID，禁止 `pkill` / `killall`；引擎必须响应 stdin EOF、`shutdown` 与 SIGINT/SIGTERM 三条退出路径。
- **依赖**：新增依赖要同时更新 `requirements.txt`、`desktop/scripts/pc-sensor-requirements.txt`（staging 只认 `name==version`）与 `desktop/scripts/verify-pc-sensor-runtime.mjs` 的体积上限；staged 运行时随安装包分发，体积变化必须显式说明。
- **文档**：改协议/字段/配置时同步 `desktop/README.md` 与根 `CHANGELOG.md`（两者由 lead 维护的发布面）。

## 测试

```bash
# 纯 Python 测试（Linux 可跑；Windows-only 用例自动 skip）
python -m pytest tests -q

# 真实 stdio 冒烟（手动）
python pc_sensor_app.py --stdio --data-dir /tmp/pc-sensor-data
```

桌面端侧的类型检查、单测、e2e 见 `desktop/AGENTS.md`。
