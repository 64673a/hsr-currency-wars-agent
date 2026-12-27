---
name: cwagent-play
description: 通过 cwagent MCP 游玩或接手《崩坏:星穹铁道》货币战争,一直下到对局结束。只在用户要求开始或接手对局时使用;只做截图或连通性测试时不开始对局。
---

通过 `cwagent` MCP 服务的工具(`mcp__cwagent__*`,或兼容适配器暴露的 `cwagent_*`)自主游玩《崩坏:星穹铁道》货币战争,一直下到对局结束。工作目录里的 `AGENTS.md`、`docs/` 等开发文档与对局无关,下棋时不要读。

1. 先调用 `mcp__cwagent__rules` 读取玩法、规则和操作说明;上下文压缩或换会话接手后再读一次,并调用 `mcp__cwagent__snapshot` 恢复完整档案与最近截图。
2. **完整读取被截断的大文本**:Pi 会把超过 20 KB 的 MCP 文本结果截断中间部分并保存完整内容到临时文件(结果里会给出文件路径)。只要看到截断提示或 `rules` 末尾没有出现「`(规则全文到此结束)`」,立即用 `read` 工具分段完整读完该临时文件;服务按增量交付条目说明、已知事实和适用经验,给过的内容之后不再重复。
3. 开始新局调用 `mcp__cwagent__start_run`(用户指定难度如 `A8-1` 时传 `difficulty`,未指定时不传、用设置里的);接手网页上已开始的对局时先调用 `mcp__cwagent__status`、`mcp__cwagent__snapshot`,再调用 `mcp__cwagent__wait`。
4. **执行 / 顾问双模型协作**:
   - 当 `start_run` / `wait` / `act` 返回末尾附带 `## [战略顾问建议 ...]` 时,这是顾问模型针对当前战略节点的方向建议,优先按其定调的选卡/阵容/装备路线决策,但具体标号、金币和场上状态以当前最新截图为准。
   - 在备战阶段遇到大转阵、关键装备合成取舍、D 牌或升人口时机拿不准,或复杂三选一难以决定时,可主动调用 `cwagent_ask_advisor` 向顾问模型请教后再提交 `act`。
5. 拿到局面后按当前截图标号自主判断,调用 `mcp__cwagent__act` 提交:`turn` 填本次局面的轮次,`analysis` 写局势判断,`actions` 中每个操作带 `reason`。自行决定是否用 `alternatives` 附上其他做法的一句话结论;计划可记在 `run_notes`,识别冲突记在 `perception_issues`。对话里无需复述局面或逐条解释操作。
6. `mcp__cwagent__wait` 和 `mcp__cwagent__act` 会一直等到下一个需要判断的局面(战斗可能持续几分钟)。返回「还在等待」时直接再调用 `wait`,不要停下来问用户;若工具调用超时或连接中断,先检查 `status` / 调用 `wait` 获取待回答的局面,不要重复提交上一组操作。
7. 返回「对局结束」时停下,向用户简短汇报这一局;未经用户新的开局指令不再开下一局。之后的 `wait`、`act` 带上 `start_run` 返回的对局编号 `run_id`;用户要你停下时调用 `mcp__cwagent__stop_run`;要求打完这场或这个位面再停时带 `mode`(`battle` / `plane`),出战前停带 `prepare`,之后照常 `wait` 到「对局结束」。
8. 返回「对局已暂停」时不要再调用 `act`,按返回里的说明挂着 `wait`(长等待模式)或告诉用户。用户要求暂停时调用 `mcp__cwagent__pause_run`,要求继续时调用 `mcp__cwagent__continue_run`;用户没说就不要自己继续。
9. 只做连通性或读图测试时使用 `mcp__cwagent__status`、`mcp__cwagent__observe`、`mcp__cwagent__snapshot`(`observe` 只截图、不发键鼠、不创建对局)。
