# AGENTS.md

## 项目

- 让 LLM 自主游玩《崩坏:星穹铁道》货币战争 S2「入画奇航」的 agent。
- 权威设计文档:`docs/TECH_DESIGN.md`(只写现状;未做的事在第 12 节路线图,为什么这么定在附录 A)。开始任何工作前先读它;第 1.4、1.5 节是已确定的设计原则和决策,不要擅自改。改了代码要同步改它,不要往正文里追加「某日改……」的补丁段落。
- 现状和版本以设计文档头部和 `pyproject.toml` 为准,这里不记进度。
- 流程不能写死:投资环境、投资策略、奇遇伙伴都会改变节点结构和出现的界面(设计文档 2.3)。奇遇伙伴和怪物词条官方接口没有,对局中遇到一个记一个(本机 `data/companions.local.yaml`、`data/affixes.local.yaml`),核对后用 `cwagent companions export`、`cwagent affixes export` 导出到 `knowledge/`。
- 记忆系统(设计文档 3.6):公共记忆在 `knowledge/memories.yaml`(随仓库发布),本机学到的在 `data/memory.sqlite`。维护者口头告诉你的游戏经验,整理成记忆写进 `knowledge/memories.yaml`,并注明来源和是否已核实。
- 攻略池(设计文档 3.4):模型只看人挑过的攻略。公共精选表在 `knowledge/guides.yaml`(只存 id 和备注,`note` 会进提示词,只写客观前提),本机勾选在 `data/guides.local.yaml`;维护者在网页上勾选后用 `cwagent guides export --from http://<机器>:8770` 收回。
- 官方接口的羁绊说明是简述版,缺的数值手动补在 `knowledge/traits.yaml`(羁绊补充,档位阈值仍以官方为准),出处和冲突项记在 `docs/RULES_EVIDENCE.md`。
- 运行形态:agent 作为一个服务运行在装有游戏的 Windows 上,直接定位游戏窗口截图、发送键鼠。模型有两种接入方式,共用同一个决策循环:内置 API 模式,和外部 agent 经 MCP 接入(`integrations/`,设计文档 8.2)。

## 目录

| 路径 | 内容 |
|---|---|
| `docs/` | `TECH_DESIGN.md` 设计文档;`RULES_EVIDENCE.md` 规则卡和羁绊补充的出处、冲突项、待核实条目(不发给模型);`ROLE_SKILLS_SOURCE.md` 角色技能数值的数据源与解析说明 |
| `src/cwagent/` | agent 本体,模块划分见设计文档 4.1 |
| `knowledge/` | 随仓库发布的知识:规则卡 `rules.md`、公共记忆 `memories.yaml`、攻略池 `guides.yaml`、羁绊补充 `traits.yaml`、奇遇伙伴 `companions.yaml`、怪物词条 `affixes.yaml`、消耗品 `consumables.yaml`、装备补充 `equipment.yaml`(官方接口里没有的装备) |
| `config/` | `regions.yaml`(只给 `cwagent regions check` 校对用,运行时感知不读) |
| `integrations/` | 外部 agent 的接入文件(Claude Code 插件、Codex、DSH、Antigravity),各有 README |
| `packaging/`、`scripts/` | 便携包的启动脚本和构建脚本 |
| `tests/` | 测试和实机截图 fixtures |
| `pyproject.toml`、`uv.lock`、`.python-version` | uv 项目配置 |
| `config.example.yaml` | 配置示例,复制为 `config.yaml`(不入库)后使用 |
| `web/` | 前端。改了源码后要在跑服务的那台机器上重新构建(`cwagent web build`,或 `cd web && npm install && npm run build`);`cwagent serve` 只会在 `web/dist` 不存在时下载 CI 构建的预构建包(`cwagent web download`)、不会重建;源码版「一键更新」会自动换成对应提交的预构建包。前端:React 19 + Vite + TypeScript + Arc(uiarc.dev,shadcn 注册表,组件源码在 `web/src/components/arc/`),`npm run build` 产出 `web/dist/` 由后端托管 |
| `local/` | 维护者的个人开发辅助工具,不入库。存在时先读 `local/AGENTS.md` |

## Python 环境(uv)

- 只用 uv 管理的 Python(`[tool.uv] python-preference = "only-managed"`),版本固定在 `.python-version`(`3.12.13`)。用 `uv sync` 建环境,`uv run` 运行。
- **为什么固定到补丁号**:uv 会建一个次版本号目录联接(如 `cpython-3.12-windows-x86_64-none`)指向真实安装目录,而 Windows 上管理员进程穿不过普通用户建的联接(os error 448)。agent 需要以管理员身份运行(游戏是提权进程),固定补丁号时 `.venv` 直接指向真实目录,不受影响。升级 Python 时改 `.python-version` 里的完整版本号。
- 依赖见 `pyproject.toml`(设计文档 11.1 说明了为什么没有厂商 SDK 和 `pyautogui`)。
- 外部程序(不是 Python 包的)不入库,也不要求用户事先装好:像 ffmpeg、MediaMTX 那样在第一次用到时自动下载到 `data/tools/`,同时在 README 的「需要的第三方程序」里写明用途、版本和手动安装步骤(国内用户可能下载不了 GitHub)。

## 在 Windows 上运行与调试

- 截图、键鼠、实机对局只能在 Windows 上验证;知识库、LLM 接入、决策层、感知算法(对截图 fixtures)可以在任何平台开发和测试。
- 在其他电脑上开发时:提交推送后在 Windows 上 `git pull`,再通过 SSH 运行。
- **SSH 会话看不到用户桌面**:在 SSH 里直接启动的进程截图是黑的、键鼠无效。需要接触游戏的进程要启动到用户已登录的桌面会话里,例如用计划任务:`schtasks /Create /TN <名字> /TR "<命令>" /SC ONCE /ST 00:00 /RL HIGHEST /IT /F`,再 `schtasks /Run /TN <名字>`。之后通过日志文件、`runs/` 目录和后端接口观察。
- Windows 的 OpenSSH 默认 shell 是 `cmd.exe`,输出是 GBK,命令前加 `chcp 65001 >nul &` 可改成 UTF-8。复杂的 PowerShell 用 `-EncodedCommand`(UTF-16LE 的 base64)传,避开引号转义。
- 游戏需为窗口模式、关闭 HDR;运行期间 Windows 不能锁屏、显示器不能休眠。

## 约定

- 文档、注释、界面文字用中文。
- `.bat` 文件保持纯 ASCII + CRLF(`.gitattributes` 已设置)。
- 设计文档区分"已实测"和"待核实";待核实的游戏规则数值不要写进代码或规则卡。例外(维护者要求):M7A 的 S2 资料以它为准(实测数据和用户比我们多),S1 时期资料(M7A、trail-cli)里 S2 没变的通用规则也可以先采用,实测不符时再改。
- 规则卡、界面提示、奇遇伙伴的流程影响都会进提示词:只写客观机制和操作事实,不带出处标记(「S1 资料」「维护者告知」、日期等),也不写指挥式打法;出处和待核对项记在 `docs/RULES_EVIDENCE.md`,打法经验写进 `knowledge/memories.yaml`。
- 汇报进度时区分"已在非 Windows 平台验证"和"已在 Windows 实机验证"。
- 做完一项改动就提交,不要攒到最后(维护者要求)。「一项」指一个完整的功能或修复,按用户能感知的变化算,不按文件或层算:它的代码、测试、规则卡、经验条目、文档一起提交。同一件事的收尾(补文档、改措辞、加个小提示)趁还没推送并进原提交(HEAD 是自己刚提交的才 `--amend`,别的会话可能已经在上面提交了);已推送的不改写。互不相关的改动才分开提交。
- 不要在游戏里做不可逆的操作(消耗资源、抽卡、购买等),除非明确要求。

## 前端约定

- 组件库是 Arc(https://uiarc.dev,不是 arcui.dev):组件源码通过 shadcn 注册表复制进 `web/src/components/arc/`,
  新增组件用 `cd web && npx shadcn@latest add @uiarc/<名称>`(注册表配置在 `web/components.json`)。
  组件目录:https://uiarc.dev/llms.txt;写法规范:https://uiarc.dev/r/skills/arc/SKILL.md 及同目录的 design.md、composition.md、checklist.md。
- 用法以组件源码里导出的 Props 类型为准;不要改 `components/arc/` 里的组件内部,布局写在各页面的 CSS Modules 里。
- 规范要点:只用语义 CSS 变量(`--surface`、`--border`、`--text-secondary`、`--accent` 等);字重只用 400/500;不用全大写、眉标、渐变和发光;
  每个页面只有一个主按钮(`Button` 默认是 primary,其他按钮显式写 `variant`);前台操作在原地确认,提示条只用于后台任务。
- 默认日间(浅色)主题,侧栏底部可切到夜间;选择存在浏览器的 `localStorage`(`cw-theme`),`index.html` 在渲染前设好 `data-theme`。强调色紫色(`data-accent="violet"`)。
  两种主题都要能看:颜色只用 Arc 的语义变量,不写死。
- 只考虑电脑端,优先主流 PC 分辨率(浏览器宽 1366–2560),不做手机和窄屏适配。
- **文案规则(维护者要求)**:页面只呈现能帮助用户完成当前任务、理解当前数据或决定下一步操作的信息。
  - 不在页面、面板、表单、弹窗里写常驻的业务规则说明;规则通过控件限制(范围、禁用、隐藏)、字段级校验、提交前确认和失败反馈体现。
  - 删除重复标题、重复按钮含义、实现细节(文件路径、接口格式、存储位置)、接口约束,以及对当前操作没有帮助的解释。
  - 输入格式用占位符示意,不写字段说明;不能执行的操作直接隐藏,而不是禁用后再写原因。
- 共用布局在 `web/src/lib/page.module.css`(页面容器、区块、成组的行、表单网格)。页面容器统一左对齐,宽度用 `narrow` / `wide` 区分。
- `web/src/styles.css` 里的全局 `box-sizing: border-box` 不能删:Arc 组件按 border-box 写尺寸,少了它输入框会溢出、控件高度不一。
- 开发:`uv run cwagent serve` 起后端,`cd web && npm run dev` 起 Vite(代理 `/api`、`/templates` 到 8770)。
