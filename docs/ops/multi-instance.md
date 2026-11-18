# 同机部署第二个 Kinship 实例

> 适用：一台机器上已经有生产 Kinship 实例（后端 + dsh），要为第二位使用者再起一套
> 后端、AI 根、dsh profile 与 Web 入口，同时共用代码检出、Python venv、模型权重和
> 外部服务。跨机部署不适用。
>
> 本文用占位符：`<SHARED_ROOT>`（包含本仓与各实例目录的父目录）、
> `<INSTANCE>`（实例名）、`<INSTANCE_ROOT>`（如 `<SHARED_ROOT>/<INSTANCE>/kinship`）、
> `<INSTANCE_DOMAIN>`（实例公网域名）、`<MAIN_DATA_ROOT>`（主实例数据目录，如
> `<SHARED_ROOT>/kinship-data`）。执行时全部替换成本机实际值。
>
> 代码侧前提：仓库包含 `harness-plugins/packages/kinship-isolation` 与
> `kinship-tools`（2026-11-17 之后），且 dsh 是 `0.2.2-rc.3` 兼容版本。

## 1. 共享与隔离

| 资源 | 处理 |
| --- | --- |
| 代码检出（`<SHARED_ROOT>/server/kinship`） | 共享，只读运行 |
| Python venv（backend / kernel / moss）、Node 24 | 共享 |
| 模型权重（`models.dir`） | 共享，建议只读 |
| MOSS vLLM（如 `127.0.0.1:8100`） | 共享服务；watcher 每实例一个 |
| Caddy / frp / ddns-go | 共享入口，按域名分流 |
| 后端 config、data、auth、日志 | **隔离**，全部放在 `<INSTANCE_ROOT>` |
| AI 根（`data.ai_root`） | **隔离**，独立 git 与记忆 |
| dsh 实例 / `DSH_HOME` / profile / bridge 端口 | **隔离** |
| 管理员账号、service token、bridge token | **隔离** |
| 音频内核进程、kernel state、MOSS watcher state | **隔离**（每实例独立子进程） |

一个实例一个 dsh profile；不要让两个 Kinship 实例共用一个 `DSH_HOME`。

## 2. 端口与目录规划

| 项 | 示例值 | 说明 |
| --- | --- | --- |
| 后端监听 | `127.0.0.1:<INSTANCE_PORT>` | HTTP，由 Caddy 终止 TLS |
| dsh Web | `127.0.0.1:<DSH_PORT>` | 第二位使用者自己的 dsh UI |
| dsh bridge | `127.0.0.1:<BRIDGE_PORT>` | 后端只访问 loopback |
| 实例根 | `<INSTANCE_ROOT>` | 见下 |

```
<INSTANCE_ROOT>/
  config.yaml
  ai/                 # AI 根（data.ai_root）
  auth/               # auth.json + service token
  var/                # data.root：secrets/run/logs
  backend-data/       # 后端 backend/data 的实例副本
  backend-logs/       # 后端 backend/logs 的实例副本
  DEPLOY.md           # 本实例实际值记录（不入公开仓）
```

## 3. 准备 AI 根（必须先于 dsh 重启）

Kinship preset 在组合时读取 `$KINSHIP_AI_ROOT/agents/main.md`，所以 AI 根必须存在。

1. `cp -a <SHARED_ROOT>/server/kinship/ai-template <INSTANCE_ROOT>/ai`。
2. 替换模板占位符：`{AI目录}`、`{主智能体名称}`、`{用户称呼}`、
   `{Python解释器路径}`，以及文档里的 `{用户}`；**不要**替换运行期变量
   （`{date}`、`{昨天日期}`、`{HH}` 等）。替换后 grep 校验零残留。
3. 在 AI 根内 `git init` 并提交基线；运行期数据按模板 `.gitignore` 排除。
4. 需要时执行 `stratum init --root <INSTANCE_ROOT>/ai --name <INSTANCE>`。
5. 生成首版计划：`python analysis/master_plan_seed.py --root <INSTANCE_ROOT>/ai/data --dry-run`
   确认后落盘。
6. 兼容旧脚本：`<INSTANCE_ROOT>/backend/config/auth.json` 软链到
   `<INSTANCE_ROOT>/auth/auth.json`（给仍按 `backend/config/auth.json` 读凭据的
   AI 脚本用）。

## 4. dsh 侧

1. 备份 profile 的 `package.json`、`pnpm-lock.yaml`、`cordis.patch.yml` 和 dsh 环境文件。
2. 构建并安装 `link:` 依赖（不要用 `sync-profile.sh` 的拷贝方式）：

```bash
export PATH=<NODE_BIN>:$PATH
REPO=<SHARED_ROOT>/server/kinship/harness-plugins
(cd "$REPO" && npm run build)
DSH_HOME=<DSH_HOME> dsh plugin --profile web add \
  "link:$REPO" \
  "link:$REPO/packages/kinship-bridge" \
  "link:$REPO/packages/kinship-ui" \
  "link:$REPO/packages/kinship-plan" \
  "link:$REPO/packages/kinship-plan-scheduler" \
  "link:$REPO/packages/kinship-compact" \
  "link:$REPO/packages/kinship-task-compat" \
  "link:$REPO/packages/kinship-tools" \
  "link:$REPO/packages/kinship-isolation"
```

3. 在 dsh 环境文件里增加：

```
KINSHIP_AI_ROOT=<INSTANCE_ROOT>/ai
KINSHIP_PLAN_ROOT=<INSTANCE_ROOT>/ai/data
KINSHIP_BRIDGE_PORT=<BRIDGE_PORT>
KINSHIP_BRIDGE_POLICY=first
KINSHIP_BRIDGE_REBIND_ON_MISSING=1
KINSHIP_PLAN_MODE=live
```

4. 重启该 dsh 实例，确认 `<BRIDGE_PORT>` 监听、`<DSH_HOME>/kinship/bridge-token`
   已生成，`GET /v1/health` 返回 `unbound`（还没有 Kinship 会话）。
5. 在 dsh UI 建工作区指向 `<INSTANCE_ROOT>/ai`，新建 **Kinship preset** 会话；
   bridge 自动绑定后 `GET /v1/health` 变为 `status=bound`。

## 5. 后端实例

### 5.1 config.yaml 关键项

以 `config.example.yaml` 为底（不要复制主实例含个人值的配置），覆盖：

```yaml
server: {host: 127.0.0.1, port: <INSTANCE_PORT>}
ssl: {enabled: false}
ai_backend: dsh
dsh:
  url: http://127.0.0.1:<BRIDGE_PORT>
  token_file: <DSH_HOME>/kinship/bridge-token
data:
  ai_root: <INSTANCE_ROOT>/ai
  root: <INSTANCE_ROOT>/var
models: {dir: <SHARED_ROOT>/kinship-data/models}
kernel:
  device: gpu
  cuda_visible_devices: "<GPU_INDEX>"
  state_dir: <INSTANCE_ROOT>/backend-data/kernel_state
moss: {enabled: false}          # 启用时再配 data_root/state_dir
qq_gateway: {enabled: false}    # 无独立机器人账号时关闭
p2p: {enabled: false}
unknown_speaker: {enabled: false}
onboarding: {allow_model_download: false}
```

MOSS 若启用，必须同时设置每实例的 `moss.data_root` 与 `moss.state_dir`，否则两个
watcher 会抢同一份数据/状态。

### 5.2 认证与 onboarding

不走浏览器向导时：

1. 用后端 venv 直接调用 `auth.create_first_user(username, password)` 创建首个管理员，
   再 `auth.ensure_service_token()` 生成 AI 脚本用的 service token。
2. 预置 `<INSTANCE_ROOT>/backend-data/onboarding_state.json`（v4、`completed: true`，
   `completed_steps` 含 welcome/account/dependencies/clients/finish，
   `skipped_steps` 含 kernel/kernel_models/xiaomi/qq/moss/loom）。
3. 校验 `/auth/setup-status` 返回 `needs_setup: false`，登录 API 可用。

### 5.3 systemd unit

代码、venv、模型共享；实例数据通过环境变量与私有挂载命名空间隔离：

```
[Service]
User=<USER>
WorkingDirectory=<SHARED_ROOT>/server/kinship/backend
Environment=CONFIG_PATH=<INSTANCE_ROOT>/config.yaml
Environment=AXEUH_CONFIG_PATH=<INSTANCE_ROOT>/config.yaml
Environment=AXEUH_PROJECT_ROOT=<SHARED_ROOT>/server/kinship
Environment=AXEUH_DATA_ROOT=<INSTANCE_ROOT>/var
Environment=AXEUH_MODELS_DIR=<SHARED_ROOT>/kinship-data/models
Environment=AXEUH_AUTH_STATE_DIR=<INSTANCE_ROOT>/auth
Environment=AXEUH_KERNEL_STATE_DIR=<INSTANCE_ROOT>/backend-data/kernel_state
Environment=AXEUH_ONBOARDING_STATE=<INSTANCE_ROOT>/backend-data/onboarding_state.json
Environment=AXEUH_AI_DATA_DIR=<INSTANCE_ROOT>/ai/data
Environment=AEUH_FRONTEND_DIST=<SHARED_ROOT>/server/kinship/frontend/mobile/dist
Environment=PYTHONUNBUFFERED=1
ExecStart=<VENV>/bin/python -m core.hot_server
```

后端默认日志目录 `backend/logs` 与若干 `backend/data` 路径是硬编码的。主实例把
这两个目录做成了软链时，第二实例的 unit 要用 **systemd BindPaths 在该 unit 的私有挂载
命名空间内**把软链目标换成实例目录：

```
BindPaths=<INSTANCE_ROOT>/backend-data:<CANONICAL_MAIN_BACKEND_DATA>
BindPaths=<INSTANCE_ROOT>/backend-logs:<CANONICAL_MAIN_BACKEND_LOGS>
```

注意 destination 写软链解析后的真实目录；这些 bind 只对当前 unit 的 namespace 生效，
主实例不受影响。启动后必须用
`nsenter -t <PID> -m ls <CANONICAL_MAIN_BACKEND_DATA>` 与宿主机对照，确认两边的
文件列表不同，且主实例的日志/数据 mtime 不变。

## 6. 公网入口

1. Caddy 增加站点（HTTP upstream，TLS 终止在 Caddy）：

```
<INSTANCE_DOMAIN>, https://<INSTANCE_DOMAIN>:8443 {
    import accesslog <INSTANCE_DOMAIN>
    tls <CERT_PATH>/fullchain.pem <CERT_PATH>/privkey.pem
    reverse_proxy 127.0.0.1:<INSTANCE_PORT>
}
```

2. 证书：若域名不在现有通配证书覆盖范围内，用 lego DNS-01 单独签发，并把
   `renew` 行加入现有续期脚本；不要只手工签一次。
3. DNS：显式 A（frp 入口 IPv4）与 AAAA（家宽 IPv6）都要有；AAAA 加入 ddns-go
   的 ipv6 域名列表，否则地址变化后会失联。加 AAAA 时必须同时保留显式 A。
4. `caddy validate` 后 `systemctl reload caddy`；验证 IPv4 443 与 IPv6 8443 两条链路。
5. 入口只暴露 Caddy；后端只 bind loopback。

## 7. 首次启动与验证

1. `systemctl start <INSTANCE_UNIT>`；`/health` 返回 `dsh.online` 且 `session_id`
   是 Kinship 会话。
2. bridge `GET /v1/health` 为 `bound`；`GET /v1/kinship/tool-auth` 为 `configured`。
3. dsh 面板 Kinship 页：概览显示绑定会话；排异页显示预期的提示词段/工具限制。
4. 公网 `https://<INSTANCE_DOMAIN>/health`、`/mobile/`、`/login` 可用；IPv4 与
   IPv6 都要测。
5. 从后端发一条测试消息，确认 AI 回复；确认主实例的 `/health`、bridge、日志仍正常。
6. 确认 `<INSTANCE_ROOT>/backend-logs/backend.log` 在增长，主实例日志没有新实例的
   写入。

## 8. Android App 接入

新实例的后端地址要在 App 的 **网络层** 里添加：协议 `https`、主机为
`<INSTANCE_DOMAIN>`、端口 `443`（IPv4/frp）或 `8443`（IPv6）、路径 `/`、TLS 系统。
保存后点「测试并应用」，当前连接地址必须变成该域名；若仍显示 `127.0.0.1`，见
[troubleshoot.md](troubleshoot.md) 症状 21。

## 9. 回滚

1. `systemctl disable --now <INSTANCE_UNIT>`，保留实例目录。
2. 删除 Caddy 站点文件并 `caddy validate && systemctl reload caddy`。
3. dsh：恢复 profile 三件套备份与旧环境文件，`dsh plugin --profile web remove` 九个
   link 包，重启该 dsh 实例。
4. DNS 记录与 ddns-go 列表按需移除。
5. 主实例无需任何操作；若主实例也重启，先确认它的 profile 已声明
   `kinship-tools` / `kinship-isolation` 的 `link:` 依赖，否则 preset 会缺包。

## 10. 已知坑

- **主 profile 缺少新包**：只要 dsh 的 Kinship preset 已包含 `kinship-tools` /
  `kinship-isolation`，该 profile 就必须声明对应 `link:` 依赖；否则重启 dsh 会让
  preset 激活失败。第二实例安装前先检查主实例是否已补齐。
- **BindPaths 的 destination**：写软链目标而不是软链路径；否则可能覆盖主实例数据。
- **AI 根模板**：`.gitignore` 默认只忽略 `data/plan/master*.json`，不忽略
  `master.md` 等运行产物时，按实例补 `.git/info/exclude`。
- **MOSS 双实例**：两个 watcher 必须使用不同的 `moss.data_root` 与
  `moss.state_dir`，vLLM 服务可共享。
- **内核**：每个实例独立进程与 state_dir；GPU 显存与 CPU 亲和要规划，避免与主实例
  抢占同一张卡的峰值显存。
- **App 旧版本**：网络层已配置但登录仍打 `127.0.0.1` 的旧 APK 不要继续分发；使用包含
  2026-11-18 修复（commit `59a0315`）的构建。

## 相关文档

- dsh 单实例接入手册：[dsh-production-rollout.md](dsh-production-rollout.md)
- 故障排查：[troubleshoot.md](troubleshoot.md)
- AI 运行时选择：[../dev/ai-runtimes.md](../dev/ai-runtimes.md)
- 外部 harness 契约：[../dev/adapter-contract.md](../dev/adapter-contract.md)
