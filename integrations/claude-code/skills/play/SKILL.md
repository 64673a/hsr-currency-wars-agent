---
name: play
description: 用 cwagent 下一局《崩坏:星穹铁道》货币战争,一直下到对局结束。用户要玩、开始或接手货币战争对局时使用。
argument-hint: "[难度,如 A8-1 或 最高职级]"
allowed-tools: mcp__plugin_cwagent_cwagent__rules mcp__plugin_cwagent_cwagent__start_run mcp__plugin_cwagent_cwagent__wait mcp__plugin_cwagent_cwagent__act mcp__plugin_cwagent_cwagent__lookup mcp__plugin_cwagent_cwagent__status mcp__plugin_cwagent_cwagent__stop_run mcp__plugin_cwagent_cwagent__pause_run mcp__plugin_cwagent_cwagent__continue_run mcp__plugin_cwagent_cwagent__snapshot mcp__plugin_cwagent_cwagent__observe
hooks:
  PostToolUse:
    - matcher: "mcp__plugin_cwagent_cwagent__.*"
      hooks:
        - type: mcp_tool
          server: "plugin:cwagent:cwagent"
          tool: hook
          input: { event: tool, session: "${session_id}" }
  Stop:
    - hooks:
        - type: mcp_tool
          server: "plugin:cwagent:cwagent"
          tool: hook
          input: { event: stop, session: "${session_id}" }
---

用 cwagent 的工具下一局货币战争,一直下到对局结束。难度:「$ARGUMENTS」(为空时不传 difficulty,用设置里的)。

1. 调用 rules 读玩法和操作说明;上下文被压缩后再读一次,并调用 snapshot 恢复完整档案。
2. 调用 start_run 开始对局。对局已经在网页上开始时改调用 wait。
3. 拿到局面就自己判断,调用 act 提交。局势判断和每个操作的理由分别写在 analysis 和 reason 里。自行决定是否用 alternatives 附上其他做法的一句话结论。对话里无需复述局面或解释操作。
4. wait 和 act 会一直等到下一个需要判断的局面,战斗可能要几分钟。返回「还在等待」时直接再调用 wait,不要停下来问用户;调用被转到后台时不要再调用 cwagent 的工具,直接结束这一轮,结果会自己送回来。
5. 返回「对局结束」后停下,向用户简短汇报这一局;用户要求时才再开一局。之后的 wait、act 带上 start_run 返回的对局编号 run_id;用户要你停下时调用 stop_run;要求打完这场或这个位面再停时带 mode(battle / plane),出战前停带 prepare,之后照常 wait 到「对局结束」。
6. 用户要你暂停时调用 pause_run,要你继续时调用 continue_run。用户也会在网页上暂停和继续:返回「对局已暂停」时不要 act,再调用一次 wait 挂着等,网页上点继续后它会带着局面返回;用户没说就不要自己继续。
