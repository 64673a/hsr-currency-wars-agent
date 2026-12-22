---
name: cwagent-play
description: 通过 cwagent MCP 游玩或接手崩坏星穹铁道货币战争。只在用户要求开始或接手对局时使用;截图和连通性测试不开始对局。
---

调用 cwagent 的 rules 读取操作和规则,以当前截图和执行结果决策。开始新局用 start_run(不填 difficulty,用设置里的);接手已有对局先用 status、snapshot,再用 wait。

每次 act 填入最近局面的 turn,局势判断放 analysis,操作放 actions(每个带 reason)。自行决定是否用 alternatives 附上其他做法的一句话结论。图片标号只对应当前观察。工具超时后先 wait 获取待回答的局面,不要直接重复上一组操作。

返回等待时继续 wait;返回「对局结束」(结算、停止、出错等)时汇报。wait、act 带上 start_run 返回的对局编号 run_id。用户明确要求停止时调用 stop_run;要求打完这场或这个位面再停时带 mode(battle / plane),出战前停带 prepare,之后照常 wait 到对局结束。未经新的开局指令,结束后不再开下一局。

返回「对局已暂停」时不要 act,再调用一次 wait 挂着等,用户在网页上点继续后它会带着局面返回。用户在对话里要求暂停时调用 pause_run,要求继续时调用 continue_run;用户没说就不要自己继续。

上下文压缩后重新调用 rules 和 snapshot。服务按增量交付事实和经历,snapshot 返回完整档案及最近截图。模型的计划写 run_notes,识别冲突写 perception_issues。

只做测试时使用 status、observe、snapshot。observe 不发送键鼠、不创建对局。

工作目录里的 AGENTS.md、docs/ 等是 cwagent 的开发说明,和游玩无关,不需要读。

## Code Mode(用 exec 写脚本调用工具)

每段调用 start_run、act、wait 或 snapshot 的脚本都用下例的首行。战斗期间等 600 秒再让出控制权。所有返回的文字和图片都要原样完整输出,局面只给增量,不要过滤、缩写或丢图。

开局前或接手时用下面的脚本读一次规则并保存输出函数。压缩后再执行一次,另取 snapshot 恢复档案。

```js
// @exec: {"yield_time_ms": 600000, "max_output_tokens": 30000}
store("show", `r=>{for(const b of r.content??[]) b.type==="image" ? image(b) : text(b.text)}`)
const rules = await tools.mcp__cwagent__rules({})
store("rules", rules)
eval(load("show"))(rules)
```

看到「(规则全文到此结束)」且没有截断提示就已读全。同一局同一上下文内不要再次调用或分块重印规则。确有截断时提高输出上限,从 load("rules") 补读缺失内容。规则变更或读取失败时重新获取。

每次操作的脚本示例(参数按实际局面填写):

```js
// @exec: {"yield_time_ms": 600000, "max_output_tokens": 30000}
eval(load("show"))(await tools.mcp__cwagent__act({run_id: "本局编号", turn: 3, analysis: "……", actions: [/* …… */]}))
```

- 返回 Script running 和 cell ID 时,原脚本仍在执行。用 functions.wait 续等同一个 cell_id,设置 yield_time_ms 为 600000、max_tokens 为 30000。不要另调 cwagent 的 wait、重发 act 或重复开局。
- 脚本已结束且服务返回「还在等待」或 MCP 工具超时,才用 tools.mcp__cwagent__wait 继续取局面。用户要求停止时仍优先按前述约定处理。
