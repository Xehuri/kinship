# 微信网关（Win11 VM）+ hxy kinship 接入

> 2026-11-19 落地。目标：hxy（dsh2）kinship 实例能收发微信消息、发文件、下载收到的附件。
> 设计参照 kinship 的 QQ 网关/回调脚本模式（事件入库 + 提醒投递 + CLI 取件），但**网关本身就在 Win11 VM 上**，宿主侧不再跑守护进程。

## 一、架构

```
微信客户端（Win11 VM，账号 Xehuri）
  └─ wxauto HTTP 服务  http://192.168.122.8:8766        ← 「网关」
       ├─ 发送：/api/send、/api/send_file、/api/upload
       ├─ 接收：/api/listen/*（AddListenChat，取走即清空）
       └─ 附件：/api/files、/api/file（收件目录 C:\wcf\wxax\inbox）
                    ▲                        │
                    │ 轮询 listen/messages    │ HTTP 上传/下载
                    │                        ▼
宿主机  wechat_relay.py（hxy kinship 常驻脚本，ScriptRunner 托管）
  ├─ 消息入库：<ai>/data/wechat_inbox/messages.jsonl
  ├─ 附件下载：/api/file → <ai>/data/wechat_inbox/<日期>/
  └─ 群 @我 / 私聊 → context.trigger_task("main-task") 提醒主会话
                    ▲
                    │ 读未读 / 发消息 / 发文件
宿主机  wechat CLI（hxy/kinship/wechat → ai/skills/wechat-cli/wechat_cli.py）
```

- 网关不需要认证：只监听 192.168.122.0/24（libvirt 默认 NAT 网段），宿主是唯一消费者。
- 提醒投递沿用 QQ 中继那条“正规通道”：脚本 `context.trigger_task` → 后端 ScriptRunner 按 `ai_backend=dsh` 路由到 hxy 的 kinship-bridge 绑定会话（127.0.0.1:18767）。

## 二、VM 侧网关（C:\wcf\wxax\wxauto_server.py）

在 `server/wechatbot/wxauto/wxauto_server.py` 基础上改的 VM 副本（项目源未动），关键端点：

| 端点 | 用途 |
| --- | --- |
| `GET /api/status` | `{connected, nickname, wxauto_available}` |
| `GET /api/listen/status` | 监听中的会话、待取条数 |
| `GET /api/listen/messages` | 取走监听到的消息（取走即清空） |
| `POST /api/listen/start` | `{"chats":[...],"savepic":true,"savefile":true,"webhook":null}` |
| `GET /api/messages?target=&limit=` | 读某会话历史 |
| `POST /api/send` | `{"target","message"}` |
| `POST /api/send_file` | `{"target","file_path"}`（file_path 必须是 VM 上的路径） |
| `POST /api/upload?name=` | 宿主把文件传进 `C:\wcf\wxax\inbox`，返回 VM 路径 |
| `GET /api/files` / `GET /api/file?path=` | 列出/下载收件目录里的附件（白名单目录） |

监听消息结构：`{id, chat, sender, content, type, time, path, at_me, at_mentions, self_nickname}`，`type` 为 `friend/self/sys/recall/time`。

针对微信 3.9 的三处修补（沿用 2026-11-19 上午的结论并加两条）：

1. 主窗口类名是 `WeChatMainWndForPC`（不是微信 4.x 的 `Qt5*`）。
2. 会话被监听后会以独立 `ChatWnd` 窗口打开，发送/发文件必须用 `who=` 参数，读消息要走 `wxauto.elements.ChatWnd`。
3. **附件真实落盘路径要靠找回**：wxauto 的 `savepic/savefile` 会打开图片查看器/另存为对话框，微信会把文件存到系统默认目录（实测 `C:\Users\KVMUSER\Documents`），而 `msg.content` 里给的是预测路径。网关用 `_resolve_media_path()` 在收件目录 + Documents/Pictures/Desktop/Downloads 里找文件：按预测路径里的 14 位时间戳匹配，**允许 ±5 秒偏差**（微信实际落盘常比预测晚 1 秒，16:16 那张就是这么丢的），±60 秒内唯一候选兜底，仍对不上就放弃（不拿别的图冒充）；找到后 `_adopt_file()` 复制进收件目录。解析成功：`content` 归一成 `[图片]`/`[文件]`、`path` 指向真实文件；解析失败：`content` 也归一，`path` 为 null、`path_hint` 保留预测路径便于排查。宿主中继只认 `path`，不再拿 `content` 里的路径去下载。
4. **断流防护**（2026-11-19 16:35 加）：① 装好的 `wxauto/elements.py` 给单条附件下载包了 try/except，一张图下载超时不再拖垮整批消息；② 网关看门狗每 4 秒点掉「消息已被撤回」模态框、关闭停留超 45 秒的 `ImagePreviewWnd`。历史事故：16:30 一个撤回弹窗导致连续 `监听出错: 下载超时`，消息断流约 3 分钟。
5. `at_me` 判定（2026-11-19 15:09 修正）：先剥掉引用块（`\n引用 … 的消息 : …` 形态），再按 `@名字\u2005` 解析出被 @ 的名单，只有名字等于本人昵称、「昵称 + 空格」开头的群昵称（如 `Xehuri bot`）、或 `@所有人` 才算 @我。旧实现只要内容含 U+2005 就判 true，会把「@别人」和「引用别人带 @ 的消息」误判成 @我，已废弃。

## 三、宿主侧：hxy kinship

### 1) 中继脚本 `hxy/kinship/ai/data/tasks/wechat_relay.py`

常驻脚本（frontmatter `name: 微信消息中继`，`trigger_rate_per_min: 20`），ScriptRunner 热加载自动拉起：

- 每 2 秒 `GET /api/listen/messages`；按 `id` 去重（`.wechat_relay_state.json` 保留最近 3000 条）。
- 每条消息写入 `ai/data/wechat_inbox/messages.jsonl`。
- 附件：`/api/file` 流式下载到 `ai/data/wechat_inbox/<YYYY-MM-DD>/`，写入 `path_local`；`content` 形如 Windows 路径时也当附件处理。
- 判定：`type=friend` 且（`at_me` 或私聊）→ `context.trigger_task("main-task", prompt=<Axeuh-home-system>…【微信群@我】/【微信私聊】…)`；普通群消息只入库不提醒。
- 未监听的会话（例如新好友私聊）由网关的**未读补抓线程**兜底：每 10 秒 `GetSessionList()` 找未读>0 且未被监听的会话（跳过腾讯新闻/微信团队/文件传输助手，每轮最多 2 个），读最近 N 条并入同一消息队列，`source=unread_watch`；中继照常按 @我/私聊规则决定是否提醒（2026-11-19 15:17 加）。
- 20 秒心跳；网关异常指数退避（2s→60s），重连后靠 `id` 去重补漏。
- 沙箱限制：`script_sandbox` 只允许白名单模块，`urllib.request/parse/error` 不在白名单（`urllib` 顶层在，子模块不在），所以 HTTP 用 `requests`。

### 2) CLI `hxy/kinship/wechat` → `ai/skills/wechat-cli/wechat_cli.py`

| 命令 | 说明 |
| --- | --- |
| `wechat status` | 网关状态 + 监听状态 |
| `wechat chats` | 微信会话列表 |
| `wechat unread [--chat X] [--no-mark] [--json]` | 读本地未读（默认读完标记已读） |
| `wechat messages --chat X --limit N` | 直连网关读历史 |
| `wechat send --to X --text "..."` | 发文本 |
| `wechat send-file --to X --path /本地/文件` | 先 `/api/upload` 上传到 VM，再 `/api/send_file` |
| `wechat download --all / --msg <id> / --path <VM 路径>` | 下载附件到本地 inbox |

技能说明：`ai/skills/wechat-cli/SKILL.md`（kinship AI 用）与 `hxy/.dsh/skills/wechat-cli/SKILL.md`（dsh agent 用）。

## 四、验证证据（2026-11-19 14:33–14:50）

| 能力 | 证据 |
| --- | --- |
| 发文本 | `wechat send --to 文件传输助手 --text …` → `{"success":true,"method":"wxauto"}`；`/api/messages` 回读可见；微信窗口截图确认 |
| 发文件 | `wechat send-file --to 文件传输助手 --path /tmp/wx-1408.png` → 上传 808081 字节 → 发送成功，历史里出现 `[图片]` |
| 消息入库 | 私聊自测消息 → `messages.jsonl` 新增 `{"chat":"Xehuri","content":"中继自检 14:43",...}`；`wechat unread` 能读 |
| 下载附件 | `wechat download --path 'C:\wcf\wxax\inbox\probe.txt'` → 落到 `data/wechat_inbox/2026-11-19/probe.txt`（44 字节） |
| 群 @ 实时提醒 | 用户在群里 @ 账号发「@Xehuri 123456789」→ 中继日志 `14:42:07 触发任务: target=main-task prompt_chars=296`、`已提醒: 快乐一嘎子` |
| 附件真实路径找回 | `_resolve_media_path` 把预测路径解析成 Documents 里的真实文件：`微信图片_20261119144218.jpg`（561220 字节）与 `微信图片_20261119145104.jpg`（470071 字节）都正确认领进 `C:\wcf\wxax\inbox` |
| 收到的图片自动落盘 | 用户在群里发的两张图：中继自动写成 `content=[图片]` + `path_local=.../2026-11-19/微信图片_*.jpg`，本地 `file` 确认是 1080x2400 JPEG；`wechat download --all` 只补未下载的附件 |
| 引用/@别人不误触 | 2026-11-19 15:09 修：25 条真实消息里 2 条误判（`@果理理\u2005猪`、`你人身攻击我\n引用  的消息 : @果理理\u2005猪`）修正为 false，真实 @我（含 `@Xehuri bot`）仍为 true；VM 上 `_at_me` 边界用例 7/7 PASS |
| 附件时间戳漂移 | 2026-11-19 16:16 用户发的图预测路径时间戳 `…161635`、实际落盘 `…161636`，严格匹配漏掉 → 网关解析失败、宿主拿到 404；16:20 改成 ±5 秒容差并收紧兜底，同一张图解析成 `C:\Users\KVMUSER\Documents\微信图片_20261119161636.jpg`（436437 字节）并下载成功 |
| 私聊兜底补抓 | 2026-11-19 15:17 实测：好友「铭和硬质合金」私聊「你好」——网关日志 `[未读补抓] 铭和硬质合金`，中继 `已提醒: 铭和硬质合金 | 你好`，随后 agent 经 `/api/send` 回了消息 |
| 中继存活 | 网关多次重启后中继自动续跑（PID 2737883），自检消息 5 秒内进 `messages.jsonl` |

## 五、运维

```bash
# 网关
curl -s http://192.168.122.8:8766/api/status
curl -s http://192.168.122.8:8766/api/listen/status
# 重启网关（VM 内，会重开微信窗口并自动恢复监听）
ssh -i ~/.ssh/id_ed25519_win11 KVMUSER@192.168.122.8 'powershell -NoProfile -ExecutionPolicy Bypass -File C:\wcf\restart_wxauto.ps1'

# 中继（ScriptRunner 托管，热加载；看日志）
journalctl -u axeuh-kinship-hxy -n 200 | grep 微信消息中继
# 本机收件箱
ls -lt /mnt/d/Users/Axeuh/Desktop/Axeuh-server/hxy/kinship/ai/data/wechat_inbox/
```

## 六、限制

- 纯 UI 自动化：VM 里 Windows 会话必须保持登录、不锁屏；微信报错或掉登录时网关 `connected:false`。
- 被监听的会话在微信主窗口列表里不可见（独立窗口），`/api/sessions` 只剩未监听会话。
- 群消息只有昵称没有 wxid；无撤回/群成员管理。
- 群 @ 判定是文本启发式（`@昵称`/`@所有人`/U+2005），改群昵称后可能漏判。
- 附件保存依赖微信“另存为”对话框，路径靠时间戳找回；极端情况下（同秒多图）可能取错，已在 30 分钟窗口内按扩展名+时间戳收敛。
- 非官方接口，仍有封号风险，避免高频批量发送。
