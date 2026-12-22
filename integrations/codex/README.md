# 用 Codex 连接 cwagent

Windows 上运行 `cwagent serve`,Codex 通过同一个 `/mcp` HTTP 端点接入。服务返回文字和原生 MCP 图片块,不需要另起一套服务或读取 Codex 登录凭据。

在运行 Codex 的电脑上安装:

```bash
uv run python integrations/codex/install.py --url 'http://127.0.0.1:8770/mcp?wait=1800&agent=codex'
```

跨电脑时替换为 Windows 的 IP 地址,或使用 SSH 转发的本地地址。注册使用 Codex CLI 的 `codex mcp add`,保留其余服务器配置;`codex mcp add` 设不了工具超时,脚本随后在 `config.toml` 的 `[mcp_servers.cwagent]` 里写入 `tool_timeout_sec = 1920`(战斗期间 `wait` / `act` 一直等到下一个局面,最长 30 分钟(战斗监视的上限),比默认的 60 秒超时长;每次等待超时回来都是一次模型调用);skill 安装到 `$CODEX_HOME/skills/cwagent-play`。`config.example.toml` 给出可选的项目配置。

## 启动目录

在单独的空目录里启动 Codex,不要在 cwagent 的仓库目录里启动:Codex 会把仓库里的 `AGENTS.md`(给开发者的说明)当成指令,开局前先去读几万 token 的设计文档,占掉上下文。

## 使用 Code Mode

Codex 不开 Code Mode 时,每次工具返回按模型的上限截断(常见是 1 万字节或 1 万 token),超出的部分从中间删掉,只留一个标记。规则约 5 万字节,一定会被截掉一段。
开了 Code Mode,模型写 JavaScript 脚本(`exec`)调用工具,返回先交给脚本,模型看到的是脚本输出的内容;skill 里写好了怎么完整输出、读规则时怎么调大单次输出的上限。

开着 Code Mode 时,会话里的工具调用是 `exec` 脚本,而不是直接调用 cwagent 的工具(2026-11-30 实测 Codex 桌面版 0.171 是这样)。没开的,在 `config.toml` 里加(Codex 源码里这一项还标为开发中):

```toml
[features.code_mode]
enabled = true
```

## 开始使用

在重新加载 MCP 配置的 Codex 会话里,先调用 cwagent 的 `status`、`observe` 验证服务和图片。它们不会开始对局。要玩时明确说“用 $cwagent-play 打一局标准博弈 A8-1”。

- `act` 的 `turn` 对应返回的局面轮次,旧轮次不会重复执行。超时后用 `wait` 重取局面。
- 上下文压缩或换会话接手后调用 `rules` 和 `snapshot`。
- 可以在对话里或网页上暂停和继续;暂停期间它会挂着一个 `wait`,网页上点继续后自己接着下。
- 出错时保留现场;返回对局结束后停止,不自动开下一局。
- `observe` 只截图、不发键鼠;必须在 Windows 用户桌面会话中的 serve 调用。

配置依据:OpenAI 官方 Codex MCP 文档 `https://developers.openai.com/codex/mcp`。

## 验证状态

2026-11-16：Windows 用户桌面中的 serve 已返回原生 MCP 图片；Codex 桌面会话直接调用 status、observe，
成功读取登录页截图及标号，running 保持 false。未开始对局，尚未验证完整游玩。

独立 Homebrew Codex CLI 的测试遇到本机 code-mode-host 路径及网络问题，不能据此宣称该安装方式已通过。

2026-11-30:另一台 Windows 上用 Codex 桌面版 0.171(Code Mode)+ GPT-6.2 Astra 完整打了两局 A8-20。复查会话记录发现模型漏看了不少内容:
- 规则只完整读过一次,超过 exec 默认的 1 万 token,中间约 2700 token(经验目录、回合小结与笔记、经济规则、大部分备战操作)被删;
- 模型自己写的输出函数每轮只输出开头约 400 字和「当前界面」以后的部分,适用经验两局分别只看到 40% 和 8%,条目说明只看到 23% 和 14%;
- Codex 在仓库目录里启动,开局前读了设计文档。

2026-12-21 的 A8-20 对局中,62 轮正文和图片均完整交付。开局和压缩后各重复输出了一遍规则,另有 7 次 act 因脚本提前返回而续等 11 次。

游玩 skill 对 Code Mode 的脚本设置 `yield_time_ms=600000` 和 30000 token 的输出上限。脚本还在运行时用 `functions.wait` 续等原 cell,只有 MCP 请求已结束才按服务状态决定是否再取局面。规则在每局开头和压缩后各完整输出一次,截断时从脚本保存的原文补读。更新仓库后需重新安装 skill 或把 `skills/cwagent-play/SKILL.md` 复制到已安装的同名位置,新约定的实机效果待验证。
