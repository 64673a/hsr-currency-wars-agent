# 用 Pi 下棋

Pi 集成:通过 Pi 原生内置的 Streamable HTTP MCP 连上装游戏那台电脑上的 `cwagent serve`,支持 **执行模型 + 顾问模型双模型分工** 和 **自动续行**。设计见 `docs/TECH_DESIGN.md` 8.2。

集成包含三部分:
- `~/.pi/agent/mcp.json`:接入 `cwagent` MCP 服务(`exposure: "direct"`,隐藏 `hook` 工具,超时 1920 秒,支持 MCP 进度保活);
- `~/.pi/agent/skills/cwagent-play/SKILL.md`:游玩、截断全文补读与双模型协作说明;
- `~/.pi/agent/extensions/cwagent/`:Pi 扩展,提供 `/cwagent`、`/cwagent-models`、`/cwagent-play` 命令、`cwagent_ask_advisor` 工具、按 API 模式决策层自动请教顾问模型,以及 `agent_before_settle` 自动续行。

> [!NOTE]
> Pi(`@earendil-works/pi-coding-agent`,已在 1.10 / 1.12 验证)已原生内置完整的 Streamable HTTP MCP 支持(`pi mcp`)。官方文档说明安装 `pi-mcp-adapter` 会替换并禁用内置 MCP,因此默认直接使用原生 MCP,无需额外安装 npm 包。扩展的工具识别同时也兼容 `pi-mcp-adapter`。

## 安装

1. 装游戏的电脑上运行 `cwagent serve`(或便携包的 `start.bat`)。Pi 在另一台电脑上时,`config.yaml` 里 `server.host` 要设成 `0.0.0.0`,并放行 8770 端口。
2. 在运行 Pi 的电脑上运行安装脚本:

   ```powershell
   python integrations/pi/install.py --url http://127.0.0.1:8770
   ```

   也可以在安装时直接指定执行模型与顾问模型(或加 `--interactive` 从本地模型列表交互选择):

   ```powershell
   python integrations/pi/install.py `
     --url http://127.0.0.1:8770 `
     --executor kimi-coding/k3.2-flash `
     --advisor kimi-coding/k3.1-pro `
     --advisor-thinking high `
     --advisor-roles strategic
   ```

   脚本只会合并 `mcp.json` 中的 `cwagent` 一项,保留其他 MCP 服务器配置。不想装双模型扩展和自动续行时加 `--no-extension`。

3. 验证 MCP 连通性(不需要先开游戏):

   ```powershell
   pi mcp list
   ```

## 选择执行模型与顾问模型

为了不破坏主会话的 Prompt Cache,扩展采用**「快模型常驻执行 + 强模型旁路顾问」**的分工方式:

- **执行模型(Executor)**:常驻主会话,负责常规备战、买卖、站位、合装、弹窗选择与操作执行,整局不断缓存。
- **顾问模型(Advisor)**:独立单次调用(自动带上 `snapshot` 完整档案与当前带标号截图),在以下两类场景介入:
  1. **特定节点自动触发**:对齐内置 API 模式(`src/cwagent/orchestrator/screens.py` 的 `ROLES`),默认在 **`strategic` 战略层** 自动请教顾问,把简洁战略建议直接附在当前回合结果末尾:

     | API 决策层 | 对应界面 | 默认归属 |
     |---|---|---|
     | `strategic` | 投资环境、投资策略、主角光环、主角光环与奇遇详情、替换主角光环、机心巧匠改装、从师 | **自动请教顾问** |
     | `tactical` | 备战、特权赋予卡 | 执行模型(不确定时主动调用 `cwagent_ask_advisor`) |
     | `chooser` | 遭遇节点、补给、幕后茶歇、开拓商店、黑市商店、巡海游侠任命、梦境交织共舞、奇兽花园、骇入效果、选择装备、双龙吟 | 执行模型(可在 `/cwagent` 中勾入自动顾问,或主动调用 `cwagent_ask_advisor`) |
     | `navigator` | 难度选择、其他界面 | 执行模型 |

  2. **不确定时主动询问**:执行模型在备战大转阵、装备合成取舍、D 牌/升人口时机或复杂三选一拿不准时,可主动调用 `cwagent_ask_advisor` 向顾问请教。

进入 Pi 后或在 **cwagent 网页「对局」页** 都可以随时调整(两边共享 `~/.pi/agent/extensions/cwagent/config.json`,网页改完 Pi 扩展自动热重载生效):
- **网页端**:在「对局」页选择「外部 agent(MCP)」→ `agent: pi`,可直接从本机 Pi 实时模型列表中选择**执行模型**、**顾问模型**、按所选模型自动级联的**执行/顾问思考强度**以及**自动顾问节点**。
- **Pi 终端内**:运行 `/cwagent` 或 `/cwagent-models` 在 TUI 菜单中修改,底栏实时显示。
- **启动参数临时覆盖**:`pi --cwagent-executor kimi-coding/k3.2-flash --cwagent-executor-thinking low --cwagent-advisor minimax-cn/MiniMax-M4`。

## 开始

**在单独空目录启动 `pi`**(或加 `--no-context-files`),避免把本仓库的开发文档 `AGENTS.md` 读进下棋上下文:

- 先验证连通性(不开始对局、不发键鼠):让 Pi 调用 `mcp__cwagent__status` 和 `mcp__cwagent__observe`。
- 开始对局:运行 `/cwagent-play A8-1`(不写难度则用设置页默认;若尚未选好双模型会先弹出选择菜单),或直接说「用 cwagent-play 打一局标准博弈 A8-1」。

## 说明

- **20 KB 长文本截断**:Pi 原生 MCP 会把超过 20 KB 的工具文本结果截断中间部分并保存完整内容到临时文件(`rules` 约 30~50 KB)。`cwagent-play` skill 已约定在看到截断或未见「`(规则全文到此结束)`」时自动用 `read` 读完完整文件。
- **顾问超时**:顾问 180 秒没答完就放弃这次咨询,由执行模型自己决定。要改时在 `~/.pi/agent/extensions/cwagent/config.json` 里加 `"advisorTimeoutMs": 300000`(毫秒,最小 1000),重装会保留。
- **顾问规则缓存**:顾问模型首次被调用时会通过 `/mcp` 拉取并缓存一份完整 `rules` 作为稳定系统提示词前缀,兼顾规则理解与 Prompt Cache;新对局开始或会话重启时自动刷新。
- **普通会话隔离**:未进入对局的日常编程会话(即使对话中提到 `cwagent`)不会切换 Pi 默认模型、不显示底栏状态,也不会暴露 `cwagent_ask_advisor` 工具;仅在调用 `/cwagent`、`/cwagent-play`、`/skill:cwagent-play`、传入 `--cwagent-*` 参数,或实际调用对局工具(`start_run`/`wait`/`act`/`continue_run`)时激活。
- **长等待与进度保活**:配置默认 `wait=1800`、`timeout=1920`,且 Pi 原生 MCP 在收到服务端每 30 秒一次的进度通知时会自动重置超时。
- **自动续行**:只有调用过 `cwagent` 对局工具的会话才会触发续行;用户按 Esc 中止、出错、暂停、对局结束或换会话接手时自动放行。

## 验证状态

- 已在 Windows 实机验证(2026-12-27):
  - 连接运行中的《崩坏:星穹铁道》PC 客户端,通过网页「对局」页配置跨套餐双模型(`执行 = kimi-coding/k3.2-flash (low)` + `顾问 = minimax-cn/MiniMax-M4 (high)`),Pi 扩展自动加载、热重载并持续推进实机标准博弈对局(实测连续执行 100+ 步,完整通过投资环境、1-3/2-2 投资策略、1-9 主角光环及一/二位面备战与选择节点至 2-7 首领,100 HP);
  - `tests/test_pi.py` 全量单测(`install.py` 安装与 `mcp.json` 合并、`core.ts` 界面→API 角色映射与 `screens.py` 严格一致、`/api/pi/config` 读写与逐模型思考档位级联、真实 `/mcp` 通信);
  - `pi mcp list` 连接本地 `cwagent serve` 暴露全部 12 个工具(`hook` 隐藏)、`mcp__cwagent__rules` >20KB 截断后经 `read` 完整补读至 `(规则全文到此结束)`、普通会话隔离、`cwagent_ask_advisor` 主动咨询与 `agent_before_settle` 自动续行。
