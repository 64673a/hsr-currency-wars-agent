"""阶段 4 验证:角色技能数值抽取/渲染、gamedata 分支同步、分级发送与 MCP 分层补发、第一位面不展开备战席杂牌羁绊、lookup role/trait、局面要点技能变量。"""

from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace

import httpx
import pytest

from cwagent.brain.ledger import RunLedger
from cwagent.brain.screen_agent import LOOKUP_NAMES, Episode, ScreenAgent
from cwagent.config import ModelEndpoint
from cwagent.knowledge.build import build
from cwagent.knowledge.db import write as write_db
from cwagent.knowledge.index import NameIndex
from cwagent.knowledge.role_skills import extract_from_tables, fmt_val, format_role_skills
from cwagent.knowledge.sync import sync_role_skills
from cwagent.orchestrator import situation
from cwagent.orchestrator.loop import Runner, Trace
from cwagent.vision.hud import Hud
from cwagent.vision.ocr import TextBox


def _sample_tables():
    tm = {
        "1": "伤害提高#1[i]%，速度提高#2[f1]%",
        "2": "普攻",
        "3": "破晓",
        "4": "行动时施放，以#1[i]%速度行动",
        "5": "欢愉技",
        "6": "渲染",
        "7": "等于1/2时造成<color=#f29e38ff>#1[f1]%</color>/<color=#f29e38ff>#2[f1]%</color>伤害，依赖<variableproperty name=ExtraSummonPower  display=icon>",
        "8": "战技",
        "9": "咏叹调",
        "10": "前台伤害提高#1[f1]%",
        "11": "生命增幅",
        "12": "速度增幅",
    }
    basic = [{"ID": 1001, "SeasonID": 2}]
    stars = [
        {
            "ID": 1001, "Star": 1,
            "FrontShowSkillIDList": [9001],
            "BackShowSkillIDList": [8001, 8011],
            "GeneralPropertyModifyList": [
                {"PropertyType": "ExtraHPAddedRatio2", "Value": {"Value": 0.15}},
                {"PropertyType": "ExtraSpeedAddedRatio2", "Value": {"Value": 0.1}},
            ],
        },
        {
            "ID": 1001, "Star": 2,
            "FrontShowSkillIDList": [9002],
            "BackShowSkillIDList": [8002, 8012],
            "GeneralPropertyModifyList": [
                {"PropertyType": "ExtraHPAddedRatio2", "Value": {"Value": 0.495}},
                {"PropertyType": "ExtraSpeedAddedRatio2", "Value": {"Value": 0.21}},
            ],
        },
    ]
    front = [
        {"SkillID": 9001, "Level": 1, "SkillTypeDesc": {"Hash": 8}, "SkillName": {"Hash": 9},
         "SkillDesc": {"Hash": 10}, "ParamList": [{"Value": 0.2}]},
        {"SkillID": 9001, "Level": 8, "SkillTypeDesc": {"Hash": 8}, "SkillName": {"Hash": 9},
         "SkillDesc": {"Hash": 10}, "ParamList": [{"Value": 0.4375}]},
        {"SkillID": 9001, "Level": 15, "SkillTypeDesc": {"Hash": 8}, "SkillName": {"Hash": 9},
         "SkillDesc": {"Hash": 10}, "ParamList": [{"Value": 0.8}]},
        {"SkillID": 9002, "Level": 8, "SkillTypeDesc": {"Hash": 8}, "SkillName": {"Hash": 9},
         "SkillDesc": {"Hash": 10}, "ParamList": [{"Value": 0.6125}]},
        {"SkillID": 9002, "Level": 15, "SkillTypeDesc": {"Hash": 8}, "SkillName": {"Hash": 9},
         "SkillDesc": {"Hash": 10}, "ParamList": [{"Value": 0.9}]},
    ]
    back = [
        {"SkillID": 8001, "SkillTypeDesc": {"Hash": 2}, "SkillName": {"Hash": 3},
         "SkillDesc": {"Hash": 1}, "ParamList": [{"Value": 0.285}, {"Value": 0.044999998}]},
        {"SkillID": 8002, "SkillTypeDesc": {"Hash": 2}, "SkillName": {"Hash": 3},
         "SkillDesc": {"Hash": 1}, "ParamList": [{"Value": 0.50}, {"Value": 0.08}]},
        {"SkillID": 8011, "SkillTypeDesc": {"Hash": 5}, "SkillName": {"Hash": 6},
         "SkillDesc": {"Hash": 7}, "ParamList": [{"Value": 0.10}, {"Value": 0.15}]},
        {"SkillID": 8012, "SkillTypeDesc": {"Hash": 5}, "SkillName": {"Hash": 6},
         "SkillDesc": {"Hash": 7}, "ParamList": [{"Value": 0.20}, {"Value": 0.30}]},
    ]
    extra = [
        {"SkillID": 8001, "ConditionDesc": {"Hash": 4}, "ParamList": [{"Value": 1.6}]},
        {"SkillID": 8002, "ConditionDesc": {"Hash": 4}, "ParamList": [{"Value": 2.0}]},
    ]
    props = [
        {"PropertyType": "ExtraHPAddedRatio2", "PropertyName": {"Hash": 11}},
        {"PropertyType": "ExtraSpeedAddedRatio2", "PropertyName": {"Hash": 12}},
    ]
    return basic, stars, front, back, extra, props, tm


def test_4_1_extract_and_formatting():
    # 非银行家四舍五入 + float32 去误差
    assert fmt_val(0.285, "i", True) == "29%"
    assert fmt_val(0.044999998, "f1", True) == "4.5%"

    out = extract_from_tables(*_sample_tables(), official_role_ids={"1001"})
    role = out["roles"]["1001"]
    assert role["stars"] == [1, 2]
    assert "生命增幅+15%/49.5%" in role["star_stats"] and "速度增幅+10%/21%" in role["star_stats"]
    # 前台试用基准 Lv8
    assert role["front"][0]["trial_level"] == 8
    assert "43.8%/61.3%" in role["front"][0]["desc"]
    # 后台普通技能合并成 a/b,带施放条件速度合并
    assert "29%/50%" in role["back"][0]["desc"] and "4.5%/8.0%" in role["back"][0]["desc"]
    assert "160%/200%" in role["back"][0]["cond"]
    # 含 #1/#2 结构的模板(即使中间夹 color 标签)按星级分行,并把 variableproperty 替换成召唤力
    assert "1星:" in role["back"][1]["desc"] and "2星:" in role["back"][1]["desc"]
    assert "召唤力" in role["back"][1]["desc"]

    # 官方 ID 不一致时校验失败
    with pytest.raises(ValueError, match="不一致"):
        extract_from_tables(*_sample_tables(), official_role_ids={"1001", "9999"})


def test_4_2_sync_role_skills_and_fallback(tmp_path):
    target = tmp_path / "role_skills.json"
    payload = {"schema": 1, "roles": {"1001": {"stars": [1, 2], "front": [], "back": []}}}
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json=payload) if "gamedata/role_skills.json" in str(req.url) else httpx.Response(404))
    roles, warn = sync_role_skills(target=target, transport=transport)
    assert warn is None and "1001" in roles and target.exists()

    # raw 和 cdn.jsdelivr.net 都失败时退到 fastly.jsdelivr.net
    seen = []

    def fastly_only(req: httpx.Request) -> httpx.Response:
        seen.append(req.url.host)
        if req.url.host == "fastly.jsdelivr.net" and "@gamedata/role_skills.json" in str(req.url):
            return httpx.Response(200, json=payload)
        raise httpx.ConnectError("connection reset")

    roles_f, warn_f = sync_role_skills(target=target, transport=httpx.MockTransport(fastly_only))
    assert warn_f is None and "1001" in roles_f
    assert seen == ["raw.githubusercontent.com", "cdn.jsdelivr.net", "fastly.jsdelivr.net"]

    # 拉取失败时沿用上次缓存并给带细节的警告
    bad = httpx.MockTransport(lambda req: httpx.Response(503))
    roles2, warn2 = sync_role_skills(target=target, transport=bad)
    assert "1001" in roles2 and warn2 and "沿用上次缓存" in warn2 and "503" in warn2


def test_4_3_and_4_4_and_4_5_tiered_roles_mcp_upgrade_plane1_traits_and_lookup(tmp_path):
    skills_data = extract_from_tables(*_sample_tables())["roles"]
    cfg = {
        "season_id": 2,
        "role_list": [
            {
                "id": "1001", "name": "真珠", "rarity": 4, "front_back_type": "Common",
                "trait_details": [{"id": "t1", "name": "连击", "desc": "连击说明"}],
                "skills": [{"front_back_type": "Back", "name": "旧定性", "category_tags": ["辅助"],
                            "skill_stars": [{"star": 1, "desc": "旧定性无数字描述"}]}],
            },
            {
                "id": "1002", "name": "备战杂牌", "rarity": 1, "front_back_type": "Front",
                "trait_details": [{"id": "t2", "name": "冷门羁绊", "desc": "冷门说明"}],
                "skills": [{"front_back_type": "Front", "name": "普攻", "category_tags": ["输出"],
                            "skill_stars": [{"star": 1, "desc": "打一下"}]}],
            },
        ],
        "trait_info_list": [
            {"trait_id": "t1", "trait_name": "连击", "trait_type": 1},
            {"trait_id": "t2", "trait_name": "冷门羁绊", "trait_type": 1},
        ],
        "equipment_list": [], "fight_augment_list": [], "portal_list": [], "spot_light_list": [],
    }
    lineups = [{
        "id": "L1", "title": "测试", "tourn_detail": {"role_stages": [{"traits": [
            {"trait_id": "t1", "layers": [{"layer": 2, "quality": 0, "trait_desc": "连击2档"}]},
            {"trait_id": "t2", "layers": [{"layer": 3, "quality": 0, "trait_desc": "冷门3档"}]},
        ]}]},
    }]
    k = build(cfg, lineups, role_skills=skills_data)
    db = tmp_path / "k.sqlite"
    write_db(db, k, {"config": cfg, "lineups": lineups})
    idx = NameIndex(db, guide_stats=False)

    # 数值版替换定性描述
    ent = idx.get("真珠", kind="roles")[0]
    assert "旧定性无数字描述" not in ent.render("full")
    assert "43.8%/61.3%" in ent.render("front")
    assert "后台技能可用 lookup role 查看" in ent.render("front")
    assert "前台技能可用 lookup role 查看" in ent.render("back")
    assert "43.8%" not in ent.render("brief") and "4费 前后台" in ent.render("brief")

    # 4.3 分级发送 + 4.4 第一位面不展开备战席杂牌羁绊
    brain = ScreenAgent(ModelEndpoint(name="m", format="openai"), idx, [], "")
    book = RunLedger()
    ep = Episode(id=1, key=("prepare", "1-3"), screen="prepare", node="1-3", role="tactical", max_turns=4)
    text, _ = brain.opening(
        ep, [], ledger=book, names=["真珠", "备战杂牌"],
        role_levels={"真珠": "front", "备战杂牌": "brief"},
        field_roles={"真珠"},
    )
    assert "43.8%/61.3%" in text and "后台技能可用 lookup role 查看" in text
    assert "打一下" not in text  # 备战席杂牌只留 brief 一句
    assert "连击2档" in text    # 场上角色的羁绊展开
    assert "冷门3档" not in text  # 第一位面备战席杂牌羁绊不展开!

    # MCP 分层补发:brief → front → back → full(已发 full 后不再重发)
    mcp_book = RunLedger()
    mcp_brain = ScreenAgent(ModelEndpoint(name="ext", format="external"), idx, [], "")
    ep_a = Episode(id=1, key=("prepare", "1-1"), screen="prepare", node="1-1", role="tactical", max_turns=4)
    d1, _ = mcp_brain.opening(ep_a, [], ledger=mcp_book, names=["真珠"], role_levels={"真珠": "brief"}, field_roles=set())
    assert "真珠:4费 前后台" in d1 and "43.8%" not in d1
    ep_b = Episode(id=2, key=("prepare", "1-2"), screen="prepare", node="1-2", role="tactical", max_turns=4)
    d2, _ = mcp_brain.opening(ep_b, [], ledger=mcp_book, names=["真珠"], role_levels={"真珠": "front"}, field_roles={"真珠"})
    assert "43.8%/61.3%" in d2  # 从 brief 升级到 front 自动补发!
    ep_c = Episode(id=3, key=("prepare", "1-3"), screen="prepare", node="1-3", role="tactical", max_turns=4)
    d3, _ = mcp_brain.opening(ep_c, [], ledger=mcp_book, names=["真珠"], role_levels={"真珠": "back"}, field_roles={"真珠"})
    assert "29%/50%" in d3      # 换到后台自动补发后台面!
    ep_d = Episode(id=4, key=("prepare", "1-4"), screen="prepare", node="1-4", role="tactical", max_turns=4)
    d4, _ = mcp_brain.opening(ep_d, [], ledger=mcp_book, names=["真珠"], role_levels={"真珠": "full"}, field_roles={"真珠"})
    assert "新条目说明" in d4
    ep_e = Episode(id=5, key=("prepare", "1-5"), screen="prepare", node="1-5", role="tactical", max_turns=4)
    d5, _ = mcp_brain.opening(ep_e, [], ledger=mcp_book, names=["真珠"], role_levels={"真珠": "front"}, field_roles={"真珠"})
    assert "新条目说明" not in d5  # 已发过 full,升星/换位不再重发!

    # 4.5 lookup role / trait
    assert "role" in LOOKUP_NAMES and "trait" in LOOKUP_NAMES
    runner = Runner(None, brain, Trace(tmp_path / "run"), ocr=object(), log=lambda _: None, settle=False)
    r_out = runner.lookup("role", "真珠")
    assert "43.8%/61.3%" in r_out and "29%/50%" in r_out
    t_out = runner.lookup("trait", "冷门羁绊")
    assert "冷门3档" in t_out


def test_4_6_situation_skill_variables(tmp_path):
    db = tmp_path / "k.sqlite"
    con = sqlite3.connect(db)
    for t in ("roles", "traits", "equipment"):
        con.execute(f"CREATE TABLE {t} (id TEXT, name TEXT, summary TEXT NOT NULL DEFAULT '{{}}', data TEXT)")
    con.executemany("INSERT INTO roles (id, name, summary, data) VALUES (?, ?, ?, '{}')", [
        ("1", "符玄", json.dumps({"traits": ["小小巨人"]})),
        ("2", "花火", json.dumps({"traits": ["小小巨人"]})),
        ("3", "缇宝", json.dumps({"traits": ["小小巨人"]})),
        ("4", "景元", json.dumps({"traits": ["召唤"]})),
        ("5", "遐蝶", json.dumps({"traits": ["召唤"]})),
    ])
    con.executemany("INSERT INTO traits (id, name, data) VALUES (?, ?, ?)", [
        ("t1", "小小巨人", json.dumps({"layers": [
            {"count": 2, "desc": "获得1点【身高】。"}, {"count": 3, "desc": "获得2点身高。"}]})),
        ("t2", "召唤", json.dumps({"layers": [
            {"count": 2, "desc": "20%前/后台强度。1点【召唤力】。"}]})),
    ])
    con.commit()
    con.close()

    facts = situation.RoleFacts.load(db)
    slot = lambda z, i, n: SimpleNamespace(zone=z, index=i, name=n, stars=1, empty=False)
    board = [slot("front", 0, "符玄"), slot("back", 0, "花火"), slot("back", 1, "缇宝"),
             slot("front", 1, "景元"), slot("back", 2, "遐蝶")]
    equipped = {"符玄": ["永动机", "反重力皮靴"], "景元": ["火力风暴潮"]}
    text = situation.render(board=board, hud=Hud(node="2-2", hp=80, gold=30, level=5, exp="0/20", deployed="5/5"),
                            shop=[], two_star=set(), facts=facts, equipped=equipped)
    assert "- 技能变量:" in text
    assert "身高 2(小小巨人 3 档)" in text
    assert "召唤力 1(召唤 2 档)" in text
    assert "已穿戴装备 3 件(程序记录,以截图为准)" in text
