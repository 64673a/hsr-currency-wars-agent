<div align="center">

# 货币战争 Agent

**让大模型自主游玩《崩坏:星穹铁道》「货币战争」的 AI agent**

看截图理解局面,由模型决定买卖、站位、装备、升级和各种三选一,再用键鼠操作游戏,一直打到结算。

[![Release](https://img.shields.io/github/v/release/64673a/hsr-currency-wars-agent?label=release)](https://github.com/64673a/hsr-currency-wars-agent/releases)
[![License](https://img.shields.io/github/license/64673a/hsr-currency-wars-agent)](LICENSE)
![Platform](https://img.shields.io/badge/platform-Windows%2010%20%7C%2011-0078D4)
![Python](https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white)
![MCP](https://img.shields.io/badge/MCP-supported-7C3AED)

[快速开始](#快速开始) · [接入外部 agent](#接入外部-agentmcp) · [常见问题](#常见问题) · [设计文档](docs/TECH_DESIGN.md)

</div>

<p align="center">
  <img src="docs/images/run-replay.webp" alt="对局回放:左边是对局列表,中间是带程序标注的游戏截图和逐步记录,右边是模型对这一步的局面判断、操作和本局笔记" width="100%">
  <br>
  <sub>对局记录页的逐步回放:Claude Opus 5.5 经 Claude Code 接入,A8-20 难度通关的一局</sub>
</p>

> [!WARNING]
> 第三方自动化工具违反米哈游用户协议,存在封号风险。请只在小号上使用,后果自负。

> [!NOTE]
> 项目处于开发阶段:已能在 Windows 上全自动打完整局,识别和决策仍在持续改进,胜率不做保证。

## 目录

- [特性](#特性)
- [工作原理](#工作原理)
- [运行要求](#运行要求)
- [安装](#安装)
- [快速开始](#快速开始)
- [接入外部 agent(MCP)](#接入外部-agentmcp)
- [网页界面](#网页界面)
- [知识库、攻略和记忆](#知识库攻略和记忆)
- [命令行](#命令行)
- [常见问题](#常见问题)
- [卸载](#卸载)
- [参与开发](#参与开发)
- [致谢](#致谢)
- [许可证与免责声明](#许可证与免责声明)

## 特性

- **全自动打完整局**:从大世界或货币战争首页出发,自己进入标准博弈、选难度、开局,打完结算后可以接着开下一局。
- **决策过程看得见**:网页上逐步显示截图、模型看到的局面、流式输出的思考和执行的操作;打完的对局可以逐步回放,并生成逐节点报表。
- **不绑定模型厂商**:兼容 OpenAI Chat Completions、OpenAI Responses 和 Anthropic Messages 三种接口格式,官方接口、中转网关、本地部署都能接。每局可以选模型和思考强度,方便对比不同模型。
- **用自己的 agent 工具下棋**:内置 MCP 服务,Claude Code、Codex、DSH、Antigravity 等工具连上来以后,用它们自己的模型和额度做决策。
- **官方数据和攻略**:从米游社官方阵容工具同步角色、羁绊、装备、投资策略、投资环境、主角光环和热门阵容攻略,供模型参考。
- **经验记忆**:游戏经验整理成一条条记忆,对局中按局面把相关的几条提示给模型;也可以添加自己的经验。
- **本地与云游戏**:对局页可选本地 PC 客户端或 Edge/Chrome 中的云·星穹铁道,共用同一套决策流程。
- **实时画面与录像**:在浏览器里低延迟观看游戏画面;本地客户端可把整局画面和游戏声音录成视频,云客户端可录浏览器窗口画面。
- **游戏内悬浮窗**:在游戏窗口上或旁边直接显示模型的局势、每个操作的进度和理由、模型的笔记,坐在游戏前看对局不用切到网页。

## 工作原理

```mermaid
flowchart LR
    G["游戏窗口"] -->|截图| P["感知<br/>界面识别 · OCR · 模板匹配"]
    P -->|过场、加载、固定界面| R["规则处理"]
    P -->|需要判断的界面| M["模型决策<br/>内置模型 或 外部 agent(MCP)"]
    K[("知识库<br/>官方数据 · 攻略 · 记忆")] -.->|按局面检索| M
    R --> A["执行<br/>键鼠 · 虚拟手柄"]
    M --> A
    A -->|操作| G
    A --> T["对局记录"]
    T --> W["网页<br/>观战 · 回放 · 报表"]
```

- **感知**:截图等画面稳定后识别当前界面,用 OCR 和模板匹配读出金币、生命、商店、棋盘、装备等信息,链接到知识库里的条目,并在截图上标出可操作对象的编号。
- **决策**:过场、加载和固定流程由规则直接处理,不调用模型。需要判断的界面按「回合」组织(一个备战阶段或一个选择界面):模型看带标号的截图和整理好的局面,可以查攻略、经验和装备配方,给出一组操作;程序执行后把结果和新画面交回,模型接着判断。回合结束后只在本局档案里留一行摘要,之后每个回合都能看到整局的经历。
- **执行**:界面操作由程序完成并校验结果,失败时重试或暂停,不占用模型的决策轮数。开晶矿用虚拟 Xbox 手柄。

完整设计见 [docs/TECH_DESIGN.md](docs/TECH_DESIGN.md)。

## 运行要求

| 项目 | 要求 |
|---|---|
| 系统 | Windows 10(2004 及以上)或 Windows 11 |
| 游戏 | 《崩坏:星穹铁道》PC 客户端,或 Edge/Chrome 中的云·星穹铁道(国服),简体中文 |
| 画面 | **16:9 窗口**,本地客户端建议 1920×1080,关闭 HDR |
| 权限 | agent 以**管理员身份**运行(本地游戏是提权进程,普通权限发不了键鼠) |
| 运行期间 | 不能锁屏,显示器不能休眠,游戏窗口不能最小化;不要同时操作鼠标键盘 |
| 模型 | 支持图片输入;最好支持工具调用(不支持时可改用 JSON 输出模式) |
| 玩法 | 只支持货币战争 S2「入画奇航」的**标准博弈**,不支持超频博弈 |
| 账号 | 「优势布局」全部激活。agent 按全部激活理解规则(如保险机制、战斗后回复小队生命),没点满时对血量和金币的判断会有偏差;打到 A8 时一般都已点满 |

实时画面需要显卡编码(NVIDIA NVENC 或 AMD AMF),没有时自动改用 CPU 编码,占用会明显变高。

## 安装

### 便携版(推荐)

1. 在 [Releases](https://github.com/64673a/hsr-currency-wars-agent/releases) 下载最新的 `hsr-cw-agent-windows-x64-v*.zip`。
2. 解压到一个固定的文件夹(路径里最好不要有中文和空格)。
3. 双击 `start.bat`。

包里已内置 Python、全部依赖、网页界面、ffmpeg、MediaMTX 和 OCR 模型,不需要另外安装任何东西。第一次运行会请求管理员权限、从官方接口下载游戏数据(约 1 分钟)、安装开晶矿用的虚拟手柄驱动,然后在浏览器打开 http://127.0.0.1:8770 。

便携版按版本发布,可能比源码旧;想用最新的改进请从源码运行。网页左下角显示当前版本,「设置 → 版本」可以检查有没有新版本。更新:关掉程序窗口,删除程序文件夹里的 `python` 文件夹,把新压缩包里的文件复制到原文件夹替换;配置、知识库、记忆和对局记录不在压缩包里,会保留(详见包里的「使用说明.txt」)。

### 从源码运行

需要先安装 [Git](https://git-scm.com/) 和 [uv](https://docs.astral.sh/uv/)。uv 会自动下载项目固定版本的 Python,不需要自己装。

```powershell
git clone https://github.com/64673a/hsr-currency-wars-agent.git
cd hsr-currency-wars-agent
uv sync                           # 安装依赖(含 OCR 模型)
uv run cwagent knowledge sync     # 从米游社官方接口同步游戏数据和攻略(约 1 分钟)
uv run cwagent serve              # 启动,浏览器打开 http://127.0.0.1:8770
```

`cwagent serve` 要在**管理员权限**的终端里运行。第一次启动时会自动下载网页界面、实时画面用的 ffmpeg 和 MediaMTX,并安装虚拟手柄驱动,下载期间网页照常可用。

更新:网页「设置 → 版本」检查到新提交后点「更新」,会自动拉取代码、按需安装依赖、换上新的网页界面并重启服务。也可以手动:

```powershell
git pull
uv sync
uv run cwagent web download       # 换成最新的网页界面
```

## 快速开始

### 1. 接入模型

在网页「设置」页添加厂商(接口格式、地址、API key),从它的模型列表里勾选模型建成模型档案,再点连通性测试,确认能看图、能调用工具。

也可以用命令行:

```powershell
uv run cwagent providers add my-provider -f openai -u https://api.example.com/v1 -k <API key>
uv run cwagent providers models my-provider     # 查看可用模型
uv run cwagent models add my-provider           # 选择模型,建模型档案
uv run cwagent models test                      # 连通性测试
```

配置保存在程序目录的 `config.yaml`(含 API key,不要分享给别人),格式见 [config.example.yaml](config.example.yaml)。设置页还可以给不同的决策环节指定不同的模型,例如界面导航用便宜的快模型。

### 2. 准备游戏

本地客户端:启动游戏,调成窗口模式、1920×1080、关闭 HDR。停在大世界或货币战争首页都可以,agent 会自己导航进去;也可以接着一局没打完的标准博弈。

云客户端:在对局页选「云·星穹铁道」并点「打开云游戏」,在打开的独立浏览器窗口登录并进入游戏。保持窗口可见、未最小化且画面为 16:9;对局中不要切到其他窗口。浏览器登录状态保存在项目的 `data/cloud-browser/`。

开拓者的名字是玩家自己取的,商店和角色详情里显示的是这个名字。在设置页填上它,agent 才能认出开拓者。

### 3. 开始对局

在「对局」页选客户端、模型、思考强度、难度和局数,点「开始」。难度选「最高职级」,或指定职级加层数,如 `A8-1`;指定的还没解锁时按最高职级开局。有没打完的对局时,勾选「继续上一局」就接着打(默认),不勾会先放弃并结算那一局,再按选的难度开新局(命令行 `cwagent play --new`)。

对局开始后,页面左边是实时画面和步骤列表,右边是当前这一步的判断。模型还在思考时这一步就会出现,思考和判断边生成边显示。

### 4. 暂停和停止

在对局页点「暂停对局」,agent 马上不再操作游戏;点「继续对局」从原处接着下。暂停期间动过游戏也没关系,它会重新看画面再决定。战斗中暂停时游戏里的战斗照打,打完后停住。命令行开的局不能暂停。

停止对局:

- 在对局页点「停止」;
- 或按停止快捷键 `Ctrl+Alt+F10`(被其他程序占用时会换成别的组合,以对局页显示的为准);
- 或把鼠标甩到屏幕任意一个角落,立即急停。

遇到无法判断的情况(难度没能调好、连接中断、同一节点反复卡住等),agent 会结束这一局并保留现场,等你处理。认出跃迁(抽卡)、商城、充值界面,或对局中途回到了局外(大世界、货币战争首页等)时,agent 会立即强制停止,不再点任何东西。

## 接入外部 agent(MCP)

`cwagent serve` 在 `http://127.0.0.1:8770/mcp` 提供 MCP 服务。支持 MCP 的 agent 工具连上来以后,用它自己的模型和额度做决策,不需要在这里配置 API key。截图、识别和操作仍由 cwagent 完成,网页照常显示每一步。

### Claude Code

在 Claude Code 里安装插件:

```
/plugin install cwagent --marketplace 64673a/hsr-currency-wars-agent
```

旧版本的 Claude Code 不支持这个写法,分两步:

```
/plugin marketplace add 64673a/hsr-currency-wars-agent
/plugin install cwagent@hsr-currency-wars-agent
```

安装时会询问 cwagent 地址:Claude Code 和游戏在同一台电脑上时,用默认的 `http://127.0.0.1:8770`。然后开始:

```
/cwagent:play A8-1
```

难度可以不写,不写就用设置页里的。对局没结束时它想停下来,插件会让它接着下;中途想停,直接告诉它,或在网页上点停止。详见 [integrations/claude-code](integrations/claude-code/README.md)。

### 其他工具

| 工具 | 接入说明 |
|---|---|
| Codex | [integrations/codex](integrations/codex/README.md) |
| DSH | [integrations/dsh](integrations/dsh/README.md) |
| Antigravity | [integrations/antigravity](integrations/antigravity/README.md) |

也可以先在网页对局页把模型选成「外部 agent(MCP)」点开始,再让 agent 工具接手。局面交出去后 15 分钟没有任何动静,对局会自动暂停。

cwagent 看不到 agent 工具用的是哪个模型、什么思考强度:在对局页选「外部 agent(MCP)」,给连上来过的 agent 填一次,之后它下的对局都会记上;在 agent 工具里换了模型,回网页改一下。上面几个接入的地址里带了 `agent` 参数来区分是谁;自己写 MCP 配置时,在地址后面加 `?agent=<名字>`,没加的都算「未命名」。

## 网页界面

| 页面 | 内容 |
|---|---|
| 对局 | 开始 / 暂停 / 停止对局,游戏实时画面,当前这一局逐步的截图、局面和模型的判断 |
| 对局记录 | 以前的对局:结果、到达的节点、步数;逐步回放,删除记录 |
| 知识库 | 官方数据(角色、羁绊、装备、投资策略、投资环境、主角光环)、攻略、奇遇伙伴、敌人词条,记忆的浏览和审核 |
| 设置 | 厂商、模型档案、各决策环节用哪个模型、运行参数、文字识别设备、游戏内悬浮窗 |

### 从局域网里的其他设备打开

把 `config.yaml` 里的 `server.host` 改成 `0.0.0.0`,并在 Windows 防火墙里放行 TCP 8770 端口,然后用 `http://<这台电脑的局域网 IP>:8770` 打开。

> [!CAUTION]
> 网页没有登录机制,只在可信的局域网里这样做。

### 实时画面

对局页可以看游戏的实时画面(1080p,最高 60fps)。ffmpeg 抓取游戏窗口(被其他窗口挡住也能抓,但不能最小化)、用显卡编码,经 MediaMTX 以 WebRTC 推给浏览器;没人观看时不抓取、不编码。

- **自动安装**:`cwagent serve` 启动时缺少 ffmpeg 或 MediaMTX,会在后台下载到 `data/tools/`(约 200 MB),装好后实时画面自动出现。以管理员身份运行时会同时添加防火墙规则(只放行本地子网访问 UDP 8189)。
- **编码器**:自动选择 NVIDIA(NVENC)或 AMD(AMF)的显卡编码,都不可用时改用 CPU 编码(可以在 `config.yaml` 里调低 `stream.fps`)。
- **不需要实时画面**:`config.yaml` 里设 `stream.enabled: false`,不会下载也不会启动。

<details>
<summary>手动安装 ffmpeg 和 MediaMTX(下载不了 GitHub 时)</summary>

1. 下载 [mediamtx_v1.21.3_windows_amd64.zip](https://github.com/bluenviron/mediamtx/releases/download/v1.21.3/mediamtx_v1.21.3_windows_amd64.zip),把其中的 `mediamtx.exe` 放到 `data/tools/mediamtx/mediamtx.exe`。版本要一致,MediaMTX 的配置格式随版本变化。
2. 下载 [ffmpeg-n8.1-latest-win64-gpl-8.1.zip](https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-n8.1-latest-win64-gpl-8.1.zip),把其中的 `bin/ffmpeg.exe` 放到 `data/tools/ffmpeg/ffmpeg.exe`。其他来源的 ffmpeg 也可以,只要版本不低于 8.1、带 `gfxcapture`(`ffmpeg -filters` 里能看到)。
3. 以管理员身份运行 `uv run cwagent stream setup`,检查文件并添加防火墙规则。

</details>

### 游戏内悬浮窗

在装游戏的这台电脑上看对局时,agent 每次操作都会把游戏切到前台,网页会被盖住。打开「设置 → 游戏内悬浮窗」后,对局进行中会在游戏上显示一块面板:状态和用时、模型的局势、这一轮每个操作的进度(已完成、进行中、待运行)和理由、模型的笔记,模型还在思考时显示思考的最后几行。

- **位置**:默认「自动」,游戏窗口旁边放得下就贴在旁边、不挡游戏;放不下(比如 1920x1080 的屏幕)就叠在游戏画面右侧。也可以固定贴在旁边或叠在游戏里。
- **不影响 agent**:鼠标点击穿过悬浮窗落到游戏上,悬浮窗不会抢走游戏的前台,也不会出现在 agent 的截图、实时画面和录像里。
- **快捷键** `Ctrl+Alt+H`(被占用时换成别的组合,以设置页显示的为准):在完整、只留状态行、隐藏之间切换。战斗中默认只留状态行。
- 只在游戏处于前台时显示,切到别的程序时自动隐藏。内容太多放不下时,操作栏先压成三行(上一个已完成、进行中、下一个待运行)。
- 悬浮窗对所有截屏都不可见:远程桌面、OBS 的显示器采集里也看不到它。需要 Windows 10 2004 及以上;更老的系统只能贴在游戏旁边。

### 对局录像

开局时勾选「录像」(命令行 `cwagent play --record`),整局的客户端画面和对应进程声音会存成对局目录里的 `video.mp4`(1080p60,HEVC 显卡编码)。本地客户端录游戏进程;云客户端录独立浏览器窗口及浏览器进程声音。

- 外部 agent(Claude Code 等)开局时也按网页对局页上的选择录像、按选好的攻略打:先在网页上勾好,再让 agent 开局。
- 录像用的是实时画面那个 ffmpeg,没有时按上面的方法安装。录不了(没有 ffmpeg、游戏没开)时照常开局,只是不录。
- 对局记录里每一步都有精确到毫秒的时刻,`meta.json` 的 `video.started_at` 是录像第 0 秒的时刻,相减就是这一步在录像里的位置。
- 静态画面每小时约 0.5 GB,战斗多时更大,注意硬盘空间。

## 知识库、攻略和记忆

- **游戏数据**:`cwagent knowledge sync` 从米游社官方阵容工具的接口同步,赛季更新后重新同步一次即可(网页知识库页也有同步按钮)。角色各星级技能具体数值由 CI 从 `DimbreathBot/TurnBasedGameData` 抽取并发布在本仓库 `gamedata` 分支的 `role_skills.json`,同步时自动下载到 `data/role_skills.json`(依次尝试 GitHub 和 jsDelivr);若网络无法下载,可手动下载后放到 `data/role_skills.json` 再运行 `cwagent knowledge rebuild`,没有该文件时自动沿用官方简述。
- **攻略**:同步时按热度抓取官方阵容攻略。官方热度榜上低难占位、刷星琼的攻略很多,所以模型只看「攻略池」里人挑过的攻略:维护者精选的公共攻略池在 [knowledge/guides.yaml](knowledge/guides.yaml),随程序更新,便携版点知识库的「同步」时也会换上维护者最新的版本,到手即用;想自己挑的话,在知识库「攻略」页勾选入池或排除,自己的勾选优先。没人挑过的新攻略不给模型,池里能用的太少(比如新赛季刚开始)时自动筛选兜底。整个赛季过期的攻略不入库,本期过期的会标出来。攻略只给模型作方向参考,买谁、怎么站、给谁装备由模型自己判断。设置里可以关掉攻略,看模型不靠攻略时的水平。
- **记忆**:项目维护者整理的公共经验在 [knowledge/memories.yaml](knowledge/memories.yaml),随程序更新;便携版点知识库的「同步」时会一起拿到维护者之后整理的经验,不用等新版本;自己的经验可以在知识库页或用 `cwagent memory add` 添加,采纳后生效。对局中会按当前的角色、节点和界面,把相关的几条提示给模型。对局后自动复盘生成记忆还在开发中。
- **奇遇伙伴、敌人词条**:官方接口没有这些数据,对局中遇到一个记一个。

## 命令行

日常使用网页就够了。下面是命令行能做的事(从源码运行时在前面加 `uv run`,每个命令加 `--help` 查看完整参数):

| 命令 | 用途 |
|---|---|
| `cwagent serve` | 启动后端和网页界面 |
| `cwagent play [--client local|cloud]` | 不开网页,直接在终端里打一局(`--model` 选模型档案,`--effort` 选思考强度) |
| `cwagent cloud open` | 在 Edge 或 Chrome 中打开云·星穹铁道 |
| `cwagent knowledge sync` / `stats` | 同步游戏数据 / 查看本地数据的版本和条目数 |
| `cwagent guides list` / `export` | 列出攻略和在攻略池里的状态 / 把网页上的勾选写进 `knowledge/guides.yaml`(给维护者) |
| `cwagent providers` / `models` | 管理厂商和模型档案 |
| `cwagent memory list` / `add` / `approve` | 查看、添加和采纳记忆 |
| `cwagent memory sync` | 同步 GitHub 上的公共记忆(便携版) |
| `cwagent runs report [对局]` | 生成逐节点报表(写到对局目录的 `report.md`,默认最近一局) |
| `cwagent replay <对局目录> --models a,b` | 把一局里的历史局面原样交给其他模型,只比较回答、不操作游戏 |
| `cwagent web download` | 下载最新的网页界面 |
| `cwagent stream setup` | 安装实时画面用的程序并放行防火墙 |
| `cwagent uninstall` | 撤销对系统的改动(见[卸载](#卸载)) |

<details>
<summary>文件位置</summary>

都在程序目录下:

| 路径 | 内容 |
|---|---|
| `config.yaml` | 厂商(含 API key)、模型档案和运行参数 |
| `data/knowledge.sqlite` | 同步的游戏数据和攻略 |
| `data/role_skills.json` | 角色各星级技能数值缓存(同步时从 `gamedata` 分支下载) |
| `data/memory.sqlite` | 本机积累的记忆 |
| `data/tools/` | 自动下载的 ffmpeg、MediaMTX |
| `runs/<时间>_<模型>/` | 每局的记录:逐步记录 `steps.jsonl`、截图、发给模型的请求、报表 `report.md`、录像 `video.mp4` |

</details>

## 常见问题

<details>
<summary><b>键鼠操作没反应</b></summary>

agent 没有以管理员身份运行。便携版用 `start.bat` 启动;从源码运行时在管理员终端里运行 `cwagent serve`。

</details>

<details>
<summary><b>界面识别错乱、找不到按钮</b></summary>

检查游戏是不是窗口模式 1920×1080、关闭了 HDR、语言是简体中文。显卡驱动或其他软件叠加在游戏画面上的帧数、性能监控最好关掉。

</details>

<details>
<summary><b>网页打开后界面不正常</b></summary>

更新代码后网页界面没跟上,运行 `uv run cwagent web download`。

</details>

<details>
<summary><b>其他设备上看不到实时画面</b></summary>

多半是防火墙拦了 UDP 8189。以管理员身份运行 `uv run cwagent stream setup`,或者手动放行 `data/tools/mediamtx/mediamtx.exe` 的入站 UDP 8189。有虚拟网卡(VPN、加速器)时,在 `config.yaml` 的 `stream.hosts` 里填局域网 IP。

</details>

<details>
<summary><b>对局停在某个界面不动</b></summary>

看对局页最后一步的说明,暂停时会写明原因。手动处理好以后重新开始对局,勾着「继续上一局」时 agent 会接着这一局打。

</details>

## 卸载

**便携版**:双击 `uninstall.bat`。它会卸载 cwagent 装的虚拟手柄驱动、删除防火墙规则,再删除整个文件夹(含配置、知识库和对局记录)。

**从源码运行**:以管理员身份运行

```powershell
uv run cwagent uninstall          # 撤销对系统的改动:卸载虚拟手柄驱动、删除防火墙规则和下载的程序;数据保留
uv run cwagent uninstall --all    # 连同知识库、对局记录、配置(含 API key)、网页界面一起删除
```

- 虚拟手柄驱动只在是 cwagent 装的时候才卸载,电脑上原来就有的(其他软件装的)不动。
- `--all` 之后删掉整个程序文件夹就清理干净了。uv 管理的 Python 是各项目共用的,不会删除;确实不再需要时运行 `uv python uninstall 3.12.13`。

## 参与开发

- **设计文档**:[docs/TECH_DESIGN.md](docs/TECH_DESIGN.md)(数据来源、感知、决策、执行、模型接入、网页、路线图);开发约定见 [AGENTS.md](AGENTS.md)。
- **测试**:`uv run pytest`。识别算法、知识库、模型接入和决策逻辑的测试用截图样本和假接口,不需要开游戏。
- **网页界面**:React + Vite + TypeScript,源码在 `web/`。改了以后运行 `uv run cwagent web build` 重新构建(需要 Node.js 20+)。
- 截图、键鼠和实机对局只能在 Windows 上验证。

## 致谢

特别感谢 **[March7thAssistant](https://github.com/moesnow/March7thAssistant)(三月七小助手,GPL-3.0)**。本项目大量的界面流程和操作方式借鉴自它的货币战争实现,它的实测数据和用户也远比我们多,S2 的界面、流程和规则资料都以它为准:

- **运行方式**:直接定位游戏窗口截图、发送键鼠;后台截图(`PrintWindow`)的做法。云客户端参考其 Android `WebCloudHost` / `bridge.js` 对云游戏画面、输入和逻辑坐标的分层,此处由 Windows 浏览器窗口承载,没有移植它的 bridge 源码。
- **开局导航**:按它的页面关系图和页面图标,从大世界经手机、指南进入货币战争。
- **S2 界面清单**:备战界面上叠的各种面板(开拓商店、黑市、共舞等)及其关闭方法,节点结算和整局结算的判定,断线提示,以及它后续版本新增的界面。
- **识别**:卡面费用色条的调色板、星级的颜色门槛、备战席特殊格(乱流格、锁定)和佩佩的模板、角色头像库(知识同步时下载它的头像和名字表)、认不出的角色点开详情读名字、HUD 区域坐标和读数纠错、商店名字与价格的拆分、商店是否展开和按钮是否点亮的判断、补给卡布局。
- **操作**:晶矿检测与开启时机(手柄用不了时用鼠标划过)、难度列表的切换、操作后按回执等待、拖完把指针移开。

其他:

- [trail-cli](https://github.com/jiwangyihao/trail-cli):S1 时期的货币战争实现,参考了其中的通用规则和备战思路。
- 游戏数据和阵容攻略来自米游社官方阵容工具。
- 用到的开源组件:[RapidOCR](https://github.com/RapidAI/RapidOCR)(文字识别)、[FFmpeg](https://ffmpeg.org/) 和 [MediaMTX](https://github.com/bluenviron/mediamtx)(实时画面与录像)、[ViGEmBus](https://github.com/nefarius/ViGEmBus) 和 [vgamepad](https://github.com/yannbouteiller/vgamepad)(虚拟手柄)、[Arc](https://uiarc.dev)(网页组件)。

## 许可证与免责声明

本项目以 [GPL-3.0-only](LICENSE) 许可发布。

本项目是玩家自制的非官方工具,与米哈游(miHoYo / HoYoverse)无关,也未获其认可。《崩坏:星穹铁道》及相关名称、图像的权利归其各自所有者。使用本工具产生的一切后果由使用者自行承担。
