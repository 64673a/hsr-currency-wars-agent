# 货币战争 S2（4.7）角色技能数值数据源与解析说明

本文记录获取《崩坏:星穹铁道》4.7 版本货币战争 S2「入画奇航」全部 63 个角色详细技能数值、机制与星级成长的数据源、下载方式和表间解析逻辑（2026-12-12 实测验证，数值已与游戏内核对无误）。

---

## 一、主数据源：`DimbreathBot/TurnBasedGameData`

- **仓库**：`https://github.com/DimbreathBot/TurnBasedGameData`
- **已验证提交**：`957e082a26122ad5a9f41d7b7746a363c7fcef25`（2026-12-01，`OSPRODWin4.7.0_D17377843_A17211182_L17175930`）
- **覆盖度**：`SeasonID == 2` 共 **63 个角色**（含星神★阿哈 4/5/7 费三个形态，与米游社官方接口 `role_list` 的 `ID` 100% 一一对应），**216 行星级记录**，前后台技能 ID **0 缺失**。

### 获取方式

直接按路径拉取静态 JSON，无需鉴权；请求头务必带 `Accept-Encoding: gzip`（`TextMapCHS.json` 原始 54.5 MB，gzip 压缩后约十几 MB）：

- GitHub Raw：`https://raw.githubusercontent.com/DimbreathBot/TurnBasedGameData/main/<相对路径>`
- 备选 CDN（国内直连）：`https://cdn.jsdelivr.net/gh/DimbreathBot/TurnBasedGameData@main/<相对路径>`
- 如需锁定版本，把 `main` 替换为具体 commit SHA（如 `957e082a26122ad5a9f41d7b7746a363c7fcef25`）。

---

## 二、所需文件清单

### 核心必选表

| 文件路径 | 记录数（4.7.0） | 用途 |
|---|---|---|
| `ExcelOutput/GridFightRoleBasicInfo.json` | 140（S2 占 63） | 角色总表：按 `SeasonID == 2` 筛出 S2 角色，拿 `ID`、`AvatarID`、`Rarity`、`TraitList`、`BackendRankList`、`SpecialAvatarID` |
| `ExcelOutput/GridFightRoleStar.json` | 482（S2 占 216） | 角色各星级配置（1~3 星或 1~4 星）：前后台展示技能 ID 列表、前台技能替换映射、升星属性加成 |
| `ExcelOutput/GridFightFrontSkill.json` | 8,024 | 货币战争前台新增/魔改技能及各技能等级参数 |
| `ExcelOutput/GridFightBackBESkillConfig.json` | 1,062 | 货币战争后台完整技能及各星级参数 |
| `ExcelOutput/GridFightBackSkillExtraDesc.json` | 1,069 | 后台技能施放条件、速度倍率与回能说明（`ConditionDesc` + `ParamList`） |
| `ExcelOutput/GridFightRolePropertyConfig.json` | 57 | 货币战争专属属性名映射（如 `ExtraHeight` → 身高、`ExtraComboRate` → 连击率），用于替换文案里的 `<property>` 标签 |
| `TextMap/TextMapCHS.json` | 492,769 条 | 全量简体中文文案哈希表（key 为字符串形式的数字 Hash） |

### 按需可选表

| 文件路径 | 用途 |
|---|---|
| `ExcelOutput/AvatarConfig.json` | 通过 `AvatarID` 映射角色中文名（或直接沿用现有 `official_api` 的 `role_list`） |
| `ExcelOutput/AvatarSkillConfig.json` / `AvatarSkillTreeConfig.json` | 前台角色未被货币战争改写的**大世界本体技能**（普攻/战技/终结技/天赋/行迹） |
| `ExcelOutput/GridFightBackRoleRank.json`（498 条）+ `GridFightRankSkillModify.json`（184 条） | 后台角色**奇缘星魂**文案与数值（由 `BackendRankList` 关联，S2 共命中 246 条） |
| `ExcelOutput/GridFightRoleSkillRemark.json`（24 条）+ `GridFightRoleSpecSkillRem.json`（39 条） | 特定羁绊/角色（如幻月游戏子羁绊、召唤物）的额外技能备注 |
| 其他顺带可用的 `GridFight*.json` | 羁绊 `GridFightSeasonTraitShow.json`、奇遇伙伴 `GridFightPetPal*.json`、敌人词缀 `GridFightAffixConfig.json`、消耗品 `GridFightConsumables.json`、商店各费用概率 `GridFightRarityWeight.json` |

---

## 三、表间关联与解析步骤

### 1. 筛出 S2 角色与星级行

1. 在 `GridFightRoleBasicInfo.json` 中过滤 `SeasonID == 2`，得到 63 个 S2 角色。
   - 角色 `ID` 与现有官方接口 [official_api.py](../src/cwagent/knowledge/official_api.py) 的 `role_list[].id` 完全相同（如 `150302` 真珠、`150102` 火花、`151112`/`151122`/`151132` 星神★阿哈三形态）。
2. 在 `GridFightRoleStar.json` 中按 `row["ID"] == role_id` 取出该角色全部星级行，按 `Star` 升序排列（1~3 星或 1~4 星）。

### 2. 解析前台技能（货币战争专属新增 / 魔改）

每条星级行里有：
- `FrontShowSkillIDList`：游戏内角色详情「前台」页签展示的货币战争专属/改动技能 ID 列表；
- `SkillOverrideSrc` / `SkillOverrideDest`：把角色大世界本体哪些技能 ID 替换为货币战争版（`Src == 0` 表示纯新增技能）。

按 `SkillID` 到 `GridFightFrontSkill.json` 查表，注意 **同一个 `SkillID` 可能有多条不同 `Level` 的记录**（4.7 S2 实测出现 4 种等级集合）：
- `(1,)`：货币战争专属天赋 / 固有行迹（不随技能等级变化，只随星级换 `SkillID`）；
- `(1, 2)`：特殊被动 / 忆灵相关技能；
- `(1..10)`：普攻类改写技能（试用角色通常 Lv5，满级 Lv6）；
- `(1..15)`：战技 / 终结技 / 欢愉技类改写技能（试用角色通常 Lv8，满级 Lv10，星魂可至 Lv12）。

取文案：`SkillName.Hash`（技能名）、`SkillTypeDesc.Hash`（类型：普攻/战技/终结技/天赋/欢愉技/固有行迹）、`SkillDesc.Hash`（详细说明）+ `ParamList`。

### 3. 解析后台技能（完整数值 + 施放条件与速度）

每条星级行里有 `BackShowSkillIDList`（按位置对应同一技能的不同星级，例如真珠 1~4 星普攻分别为 `1503020801`~`1503020804`）。

1. 按 `SkillID` 查 `GridFightBackBESkillConfig.json`（每个 `SkillID` 唯一一条）：
   - `SkillName.Hash`、`SkillTypeDesc.Hash`、`SkillTag.Hash`（单攻/群攻/辅助等）
   - `SkillDesc.Hash` + `ParamList`（详细技能说明与数值；另有 `SimpleSkillDesc.Hash` + `SimpleParamList` 为简述版）
2. 按同一 `SkillID` 查 `GridFightBackSkillExtraDesc.json`（可选，存在时补在技能标题旁）：
   - `ConditionDesc.Hash` + `ParamList`：包含施放时机、后台速度倍率、回能规则（例：「行动时施放。真珠以160%/200%/240%/280%的速度行动。」、「满能量时施放。施放强化普攻后获得30点能量。」）。

### 4. 解析后台奇缘星魂（可选）

取 `GridFightRoleBasicInfo.json` 的 `BackendRankList`，按 `RankID` 查 `GridFightBackRoleRank.json`：
- `Rank`（1~6 魂）、`Name.Hash`、`Desc.Hash`、`Param`（注意此表参数字段叫 `Param` 而不是 `ParamList`）。

---

## 四、文本还原与清洗规范

### 1. 参数占位符替换

对全部 63 个 S2 角色的所有前后台技能及后台星魂做过全量扫描，占位符只有以下 **6 种格式**：

```text
#N[i]    #N[i]%    #N[f1]    #N[f1]%    #N[f2]%    #N[f3]%
```

解析规则（`N` 为 1-based 索引，对应 `ParamList[N - 1]["Value"]`）：
- 后缀带 `%` 时，先将数值 **乘以 100**，格式化后再拼 `%`；
- `[i]`：四舍五入取整；`[f1]` / `[f2]` / `[f3]`：四舍五入到对应小数位。用真正的四舍五入（`math.floor(x * 10**k + 0.5) / 10**k`），不要用 Python 的 `round()`（它是银行家舍入，28.5 会变成 28）；
- 参数按 float32 存储，有存储误差（如 0.044999998、3.9999998），先四舍五入到 4 位小数去掉误差再格式化；
- 和游戏显示可能差末位 1：实机看到知更鸟 1 星战技试用版 Lv8 参数 43.75% 显示 43%，椒丘 2 星天赋 Lv8 参数 4.375% 显示 4.4%。差这么一点不影响判断，统一按四舍五入（维护者 2026-12-12 定）。

### 2. XML / HTML 标签清洗（含踩坑点）

全量扫描 S2 技能与星魂文案，实际出现过的标签只有以下几类：

1. **纯样式标签**（直接移除标签、保留中间文字）：
   - `<color=#XXXXXXXX>`、`</color>`
   - `<unbreak>`、`</unbreak>`
   - `<u>`、`</u>`
   - 字面 `\n` 转为换行
2. **属性图标标签**（**不要直接正则删掉**，需映射为中文属性名）：
   - `<property type=ExtraHeight display=all>` → `身高`（来自 `GridFightRolePropertyConfig.json` 或官方接口 `role_property_list`）
   - `<property type=ExtraComboRate display=icon>` → `连击率`
   - `<variableproperty name=ExtraSummonPower  display=icon>` → `召唤力`（注意标签名是 **`variableproperty`**、属性名字段是 **`name=`** 且中间带两个空格；且 `ExtraSummonPower` **不在** `GridFightRolePropertyConfig.json` 和官方接口 `role_property_list` 中，需手动补到映射表里）。项目现有的 [clean.py](../src/cwagent/knowledge/clean.py) 只处理了 `<property type=...>`，复用时需把 `<variableproperty name=...>` 一并纳入匹配。

### 3. 多星级合并显示注意事项

- 大多数技能直接按同一占位符把 1~4 星拼成 `100%/125%/180%/280%` 很清晰；
- **例外**：如果原文里相邻几个占位符本身就用 `/` 连接（如真珠欢愉技 `等于1/2/3/4或以上时...造成 #1[f1]%/#2[f1]%/#3[f1]%/#4[f1]%`），逐个占位符再拼 `/` 会变成 16 段斜杠难以阅读。遇到模板里存在 `#a[...]/#b[...]` 结构时，建议改为按星级分行或加括号区分。

---

## 五、最小解析参考代码

```python
import gzip, json, math, re, urllib.request

BASE = "https://raw.githubusercontent.com/DimbreathBot/TurnBasedGameData/main/"

def fetch_json(relpath: str):
    req = urllib.request.Request(
        BASE + relpath,
        headers={"User-Agent": "Mozilla/5.0", "Accept-Encoding": "gzip"},
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        raw = r.read()
        if r.headers.get("Content-Encoding") == "gzip":
            raw = gzip.decompress(raw)
    return json.loads(raw.decode("utf-8"))

def fmt_val(val: float, spec: str, pct: bool) -> str:
    # 先去掉 float32 存储误差（0.044999998 → 0.045），再四舍五入（不用 round()：它是银行家舍入）
    v = round(val * 100 if pct else val, 4)
    if spec == "i":
        s = str(math.floor(v + 0.5))
    elif spec.startswith("f"):
        k = int(spec[1:])
        s = f"{math.floor(v * 10 ** k + 0.5) / 10 ** k:.{k}f}"
    else:
        s = f"{v:g}"
    return s + ("%" if pct else "")

def render_desc(text: str, param_list: list[dict], prop_names: dict[str, str]) -> str:
    vals = [p["Value"] if isinstance(p, dict) else p for p in (param_list or [])]
    def repl_param(m: re.Match) -> str:
        idx = int(m.group(1)) - 1
        return fmt_val(vals[idx], m.group(2), m.group(3) == "%") if 0 <= idx < len(vals) else m.group(0)
    s = re.sub(r"#(\d+)\[([^\]]+)\](%?)", repl_param, text)
    s = re.sub(
        r"<(?:property|variableproperty)\s+(?:type|name)=(\w+)[^>]*>",
        lambda m: prop_names.get(m.group(1), m.group(1)),
        s,
    )
    s = re.sub(r"</?(?:color(?:=[^>]*)?|unbreak|u)>", "", s)
    return s.replace("\\n", "\n").strip()

# 读取表
basic = [x for x in fetch_json("ExcelOutput/GridFightRoleBasicInfo.json") if x.get("SeasonID") == 2]
stars = fetch_json("ExcelOutput/GridFightRoleStar.json")
front = fetch_json("ExcelOutput/GridFightFrontSkill.json")
back = {x["SkillID"]: x for x in fetch_json("ExcelOutput/GridFightBackBESkillConfig.json")}
extra = {x["SkillID"]: x for x in fetch_json("ExcelOutput/GridFightBackSkillExtraDesc.json")}
props_raw = fetch_json("ExcelOutput/GridFightRolePropertyConfig.json")
textmap = fetch_json("TextMap/TextMapCHS.json")

tm = lambda h: textmap.get(str(h["Hash"]), "") if isinstance(h, dict) and "Hash" in h else ""
prop_names = {
    p["PropertyType"]: tm(p.get("PropertyName"))
    for p in props_raw
    if p.get("PropertyType") and tm(p.get("PropertyName"))
}

# 例：查看真珠 (150302) 1 星后台技能
row_1star = next(x for x in stars if x["ID"] == 150302 and x["Star"] == 1)
for sid in row_1star["BackShowSkillIDList"]:
    sk = back[sid]
    ex = extra.get(sid)
    cond = render_desc(tm(ex["ConditionDesc"]), ex.get("ParamList"), prop_names) if ex and ex.get("ConditionDesc") else ""
    desc = render_desc(tm(sk["SkillDesc"]), sk.get("ParamList"), prop_names)
    print(f"[{tm(sk['SkillTypeDesc'])}] {tm(sk['SkillName'])}", f"({cond})" if cond else "")
    print(" ", desc)
```

---

## 六、备选与参考源速记（2026-12-12 实测）

- **米游社观测枢 Wiki API**（免登录 JSON，但有缺口和笔误）：
  - 列表：`https://api-takumi-static.mihoyo.com/common/blackboard/sr_wiki/v1/home/content/list?app_sn=sr_wiki&channel_id=209`（子频道 `241` 为「员工」，实测 48 条，覆盖约 45/61 个 S2 角色，仍缺 16 个角色；人工录入存在笔误，如真珠 4 星速度错写成 `180%`）
  - 详情：`https://api-takumi-static.mihoyo.com/common/blackboard/sr_wiki/v1/content/info?app_sn=sr_wiki&content_id=<id>`
- **B 站 Wiki MediaWiki API**（**CC BY-NC-SA**，不可直接打包进本 GPL-3.0 仓库）：
  - `https://wiki.biligame.com/sr/api.php?action=query&titles=货币战争/<角色名>&prop=revisions&rvprop=content&rvslots=main&format=json`（59/61 已更新 S2，其中 53 个带完整数值模板）
- **常规角色大世界技能 API**（不含货币战争专属数值）：
  - `https://static.nanoka.cc/hsr/4.7/character.json` 与 `.../4.7/zh/character/<avatar_id>.json`（已同步 4.7 正式服）
  - `https://sr.yatta.moe/api/v2/cn/avatar`
- **解析逻辑参考项目**：`https://github.com/lloggg/-hsr-gridfight-studio`（基于 `TurnBasedGameData` 同提交 `957e082a` 整理的 4.7.0 配队计算器；仓库未声明开源协议，**不要直接拷贝其 `catalog.json`**，只作表关系核对参考）。
