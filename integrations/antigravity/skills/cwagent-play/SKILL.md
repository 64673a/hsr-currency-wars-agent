---
name: cwagent-play
description: 通过 cwagent MCP 游玩或接手《崩坏:星穹铁道》货币战争,一直下到对局结束。只在用户要求开始或接手对局时使用;只做截图或连通性测试时不开始对局。
---

通过 `cwagent` MCP 服务的工具自主游玩《崩坏:星穹铁道》货币战争,一直下到对局结束。如果工具按需加载(Lazy),先按 `<mcp_servers>` 中实际注册的服务名(插件安装为 `cwagent_cwagent`,手动合并配置为 `cwagent`)读取对应目录的工具 schema,再经 `call_mcp_tool` 调用。工作目录里的 `AGENTS.md`、`docs/` 等开发文档与对局无关,下棋时不要读。

一局从开局到结算都在同一个会话里下完,不要中途换会话或交给子代理接力。

1. 先调用 `rules` 读取玩法、规则和操作说明;上下文压缩后再读一次,并调用 `snapshot` 恢复完整档案与最近截图。
2. **完整读取转存文件与处理截断**:服务按增量交付条目说明、已知事实和适用经验,给过的内容之后不再重复。
   - 返回提示已转存到 `output.txt`(`The output was large and was saved to: ...`,或截断提示中附有完整文件路径)时,用 `read_file` 完整读完该文件(过长时按行分段读完;读 `rules` 时确认最后一行是「`(规则全文到此结束)`」);返回末尾带 `[Resource offloaded to file:///.../media_0.jpg]` 时,决策前先用 `read_file` 查看该截图,以截图为一手事实。
   - 读截图时带 `ImageOptions: {"MediaResolution": "medium"}`;看不清某处细节时再用 `high` 重读这一张。历史截图不要重读。
   - 一次返回同时有 `output.txt` 和 `media_0.jpg` 时,在同一轮里并行读取;开头读几个工具 schema 也并行。`read_file` 一次最多返回 46080 字节,`rules` 和 `snapshot` 的转存文件常常超过,没读完时按提示用 `ByteOffset` 接着读。
   - 若返回仅出现 `<truncated ...>` 而没有转存文件路径:对局中的局面返回改调 `snapshot` 获取完整档案与最近截图(特定条目、攻略或经验也可调 `lookup` 补查)。
3. 开始新局调用 `start_run`(用户指定难度如 `A8-1` 时传 `difficulty`,未指定时不传、用设置里的);接手已开始的对局时依次调用 `rules`、`snapshot`、`wait`(知道 `run_id` 就带上)。
4. 拿到局面后按当前截图标号自主判断,调用 `act` 提交:`turn` 填本次局面的轮次,`analysis` 写局势判断,`actions` 中每个操作带 `reason`。自行决定是否用 `alternatives` 附上其他做法的一句话结论;计划可记在 `run_notes`,识别冲突记在 `perception_issues`。对话里无需复述局面或逐条解释操作。
5. `wait` 和 `act` 会等到下一个需要判断的局面,一次调用可能持续几分钟到半小时,战斗期间不返回是正常的。返回「还在等待」时直接再调用 `wait`,不要停下来问用户;若工具调用超时或连接中断,先检查 `status` / 调用 `wait` 获取待回答的局面,不要重复提交上一组操作。
6. 返回「对局结束」时停下,向用户简短汇报这一局;未经用户新的开局指令不再开下一局。之后的 `wait`、`act` 带上 `start_run` 返回的对局编号 `run_id`;用户要你停下时调用 `stop_run`;要求打完这场或这个位面再停时带 `mode`(`battle` / `plane`),出战前停带 `prepare`,之后照常 `wait` 到「对局结束」。
7. 返回「对局已暂停」时不要再调用 `act`,按返回里的说明告诉用户。用户要求暂停时调用 `pause_run`,要求继续时调用 `continue_run`;用户没说就不要自己继续。按返回里的说明需要挂着等时,再调用一次 `wait`,用户在网页上点继续后它会带着局面返回。
8. 只做连通性或读图测试时使用 `status`、`observe`、`snapshot`(`observe` 只截图、不发键鼠、不创建对局)。
