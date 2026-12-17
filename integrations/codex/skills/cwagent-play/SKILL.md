---
name: cwagent-play
description: 通过 cwagent MCP 游玩或接手崩坏星穹铁道货币战争。只在用户要求开始或接手对局时使用;截图和连通性测试不开始对局。
---

调用 cwagent 的 rules 读取操作和规则,以当前截图和执行结果决策。开始新局用 start_run(不填 difficulty,用设置里的);接手已有对局先用 status、snapshot,再用 wait。

每次 act 填入最近局面的 turn,局势判断放 analysis,操作放 actions(每个带 reason)。自行决定是否用 alternatives 附上其他做法的一句话结论。图片标号只对应当前观察。工具超时后先 wait 获取待回答的局面,不要直接重复上一组操作。

返回等待时继续 wait;返回结算、暂停、停止或错误时汇报。wait、act 带上 start_run 返回的对局编号 run_id。用户明确要求停止时调用 stop_run;要求打完这场或这个位面再停时带 mode(battle / plane),出战前停带 prepare,之后照常 wait 到对局结束。未经新的开局指令,结束后不再开下一局。

上下文压缩后重新调用 rules 和 snapshot。服务按增量交付事实和经历,snapshot 返回完整档案及最近截图。模型的计划写 run_notes,识别冲突写 perception_issues。

只做测试时使用 status、observe、snapshot。observe 不发送键鼠、不创建对局。

工作目录里的 AGENTS.md、docs/ 等是 cwagent 的开发说明,和游玩无关,不需要读。

## Code Mode(用 exec 写脚本调用工具)

cwagent 的工具在 `tools.mcp__cwagent__<工具名>`。脚本输出的内容就是你能看到的全部:

- rules、start_run、wait、act、snapshot 的返回要原样完整输出,不要截取、过滤或只输出其中一部分。返回里只有上次之后新增或变化的内容,之前给过的不再重复,漏掉的部分之后不会再给。图片也要输出。
- 读 rules 和 snapshot 的脚本第一行写 `// @exec: {"max_output_tokens": 20000}`:规则约 1.3 万 token,超过 exec 默认的 1 万,超出的部分会从中间删掉。读完确认最后一行是「(规则全文到此结束)」。

先存一个输出函数,之后每次调用都用它:

```js
store("show", `r=>{for(const b of r.content??[]) b.type==="image" ? image(b) : text(b.text)}`)
eval(load("show"))(await tools.mcp__cwagent__act({turn: 3, analysis: "……", actions: [/* …… */]}))
```
