"""攻略池(维护者 2026-12-11):人挑过的攻略才给模型;公共表随仓库发布,本机勾选优先;没人维护时自动筛选兜底。"""

import json
import sqlite3

import httpx
import pytest

from cwagent.knowledge.pool import MIN_POOL, OUT, PENDING, POOL, GuidePool, GuidePoolError, Pick, PoolFile


def card(gid, *, title=None, carries=("甲",), use=0, favour=500, author="作者", level="LineupLevelAdvanced",
         board=None, description="写了说明", published="2026-11-20"):
    return {"id": gid, "title": title or f"攻略{gid}", "carries": list(carries), "use_count": use, "favour": favour,
            "likes": 0, "author": author, "level": level, "description": description, "published": published,
            "recommended_augments": ["特战资金"], "environments": ["火药味"],
            "final_board": {"front": [{"name": n} for n in (board or [gid])], "back": []},
            "key_traits": [{"name": "连击", "count": 2}]}


@pytest.fixture
def pool(tmp_path):
    return GuidePool(tmp_path / "guides.yaml", tmp_path / "guides.local.yaml")


def write_public(gp, **kw):
    gp.public_path.write_text(PoolFile(**kw).dump(), encoding="utf-8")


def test_file_roundtrip_and_validation():
    pf = PoolFile(trusted=["甲作者"], blocked=["坏作者"], pool=[Pick("a", "刃", "【标题】带: 冒号", "全试用可玩;刚需风堇")],
                  excluded=[Pick("b", note="刷星琼")])
    text = pf.dump()
    assert text.startswith("# 攻略池") and "- {id: a, carry: 刃" in text     # 一篇一行,方便看 diff
    back = PoolFile.parse(text)
    assert back == pf and back.decision("a") == (POOL, "全试用可玩;刚需风堇") and back.decision("x") is None
    with pytest.raises(GuidePoolError, match="没有 id"):
        PoolFile.parse("pool:\n- {carry: 刃}\n")
    with pytest.raises(GuidePoolError, match="同时在"):
        PoolFile.parse("pool: [{id: a}]\nexcluded: [{id: a}]\n")
    with pytest.raises(GuidePoolError):
        PoolFile.parse("- 列表\n")


def test_status_order_local_public_auto(pool):
    """本机勾选 > 公共表 > 自动排除(黑名单作者、新手引导)> 未审。"""
    write_public(pool, blocked=["坏作者"], pool=[Pick("a"), Pick("b")], excluded=[Pick("c", note="毒")])
    pool.set_local(["b"], OUT, "我不喜欢")
    cards = [card("a"), card("b"), card("c"), card("d", author="坏作者"), card("e", level="LineupLevelNewbeeGuide"),
             card("f"), card("g", author="坏作者")]
    pool.set_local(["g"], POOL)
    st = pool.statuses(cards)
    assert (st["a"].status, st["a"].source) == (POOL, "公共")
    assert (st["b"].status, st["b"].source, st["b"].note) == (OUT, "本机", "我不喜欢")
    assert (st["c"].status, st["c"].note) == (OUT, "毒")
    assert (st["d"].status, st["d"].source, st["d"].note) == (OUT, "自动", "黑名单作者")
    assert st["e"].note == "新手引导" and st["f"].status == PENDING
    assert (st["g"].status, st["g"].source) == (POOL, "本机")          # 玩家自己的勾选优先于黑名单
    assert pool.wanted_ids() == ["a", "g"]                              # 本机排除的 b 不用再拉


def test_set_local_keeps_notes_and_skips_same_as_public(pool):
    write_public(pool, pool=[Pick("a", note="全试用可玩")])
    pool.set_local(["a"], POOL)                     # 和公共表一样:不记在本机
    assert pool.local() == {}
    pool.set_local(["a"], OUT)
    assert pool.local() == {"a": {"pick": OUT, "note": ""}}
    pool.set_local(["a", "b"], POOL, "要自己的星魂")
    pool.set_local(["b"], POOL)                     # note 不给时保留原来的
    assert pool.local()["b"] == {"pick": POOL, "note": "要自己的星魂"}
    pool.set_local(["a", "b"], None)                # 撤掉本机勾选
    assert pool.local() == {} and not pool.local_path.exists()
    with pytest.raises(GuidePoolError):
        pool.set_local(["a"], "maybe")


def test_suggestions(pool):
    """待审时的建议排除理由,也是兜底时自动筛选的规则:刷奖励的、没人用又收藏少或信息不全的、阵容和更好的一篇一样的。"""
    write_public(pool, trusted=["大佬"], pool=[Pick("in")])
    cards = [card("in", board=["甲", "乙"], use=0, favour=10),
             card("dup", board=["乙", "甲"], use=999),                       # 和池里那篇阵容一样
             card("farm", title="【7奇兽花园】一次解锁羁绊1000+星琼", use=50),
             card("cold", favour=199), card("thin", favour=5000, description=""),
             card("new", favour=3, author="大佬"),                            # 信任作者的新攻略:收藏少也不建议排除
             card("hot", board=["丙"], use=10), card("hot2", board=["丙"], use=5)]
    hints = pool.suggestions(cards)
    assert hints["dup"] == "最终阵容和「攻略in」一样" and hints["farm"] == "像刷奖励、图鉴的攻略"
    assert hints["cold"] == hints["thin"] == "没人用,收藏少或信息不全"
    assert hints["hot2"] == "最终阵容和「攻略hot」一样"
    assert {"in", "new", "hot"}.isdisjoint(hints)


def test_select_groups_by_carry_and_falls_back(pool):
    many = [Pick(f"p{i}") for i in range(MIN_POOL)]
    write_public(pool, pool=[Pick("a1"), Pick("b1"), Pick("a2", note="要奇缘星魂"), *many])
    cards = [card("a1", carries=["刃"]), card("b1", carries=["黄泉"]), card("a2", carries=["刃"]),
             *[card(p.id, carries=[f"角色{i}"]) for i, p in enumerate(many)], card("x", use=99)]
    sel = pool.select(cards)
    assert not sel.fallback and [c["id"] for c in sel.cards][:3] == ["a1", "a2", "b1"]   # 同一主 C 排在一起
    assert sel.notes == {"a2": "要奇缘星魂"} and "x" not in [c["id"] for c in sel.cards]   # 未审的不给模型

    # 新赛季:池里的 id 都过期了,只剩两篇能用 → 加上自动筛选的,排除过的照样不要
    pool.set_local(["y"], OUT)
    few = [card("a1", carries=["刃"]), card("x", use=99, board=["x"]), card("y", use=500, board=["y"]),
           card("z", use=1, favour=0, description="", board=["z"]), card("w", use=50, board=["x"])]
    sel = pool.select(few)
    assert sel.fallback and [c["id"] for c in sel.cards] == ["a1", "x", "z"]   # w 和 x 阵容一样


def test_export_and_prune(pool):
    write_public(pool, pool=[Pick("a", "刃", "旧标题", "旧前提"), Pick("b")], excluded=[Pick("c")])
    pool.set_local(["a"], POOL, "新前提")
    pool.set_local(["b"], OUT, "低难")
    pool.set_local(["c", "d"], POOL)
    out = pool.export(pool.local(), {"d": ("黄泉", "新攻略")})
    pf = pool.public()
    assert [(p.id, p.note) for p in pf.pool] == [("a", "新前提"), ("c", ""), ("d", "")]   # 已有的原地替换,新的接在后面
    assert pf.pool[0].title == "旧标题" and pf.pool[2].carry == "黄泉"
    assert [(p.id, p.note) for p in pf.excluded] == [("b", "低难")]
    assert out == {"pool": ["旧标题", "c", "新攻略"], "out": ["b"]}
    assert sorted(pool.prune_local()) == ["a", "b", "c", "d"] and pool.local() == {}


def test_replace_public_from_github(pool):
    write_public(pool, pool=[Pick("a", title="甲"), Pick("b", title="乙")])
    pool.set_local(["c"], POOL)
    with pytest.raises(GuidePoolError, match="可能要先更新程序"):
        pool.replace_public("pool: 不是列表\n")
    assert [p.id for p in pool.public().pool] == ["a", "b"]               # 读不了就不换
    diff = pool.replace_public(PoolFile(pool=[Pick("a", title="甲"), Pick("c", title="丙")]).dump())
    assert diff == {"added": ["丙"], "removed": ["乙"]}
    assert pool.prune_local() == ["c"]


def test_advisor_uses_pool_and_hides_popularity(tmp_path, pool):
    from cwagent.knowledge.guides import GuideAdvisor, brief, card as guide_card

    db = tmp_path / "k.sqlite"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE guides (data TEXT)")
    many = [Pick(f"p{i}") for i in range(MIN_POOL)]
    for c in [card("hot", carries=["帕姆王"], use=99999), card("blade", carries=["刃"], use=0, favour=9000),
              card("x", carries=["黄泉"]), *[card(p.id, carries=["景元"]) for p in many]]:
        con.execute("INSERT INTO guides VALUES (?)", (json.dumps(c, ensure_ascii=False),))
    con.commit()
    con.close()
    write_public(pool, pool=[Pick("blade", note="刚需风堇"), Pick("x"), *many])
    adv = GuideAdvisor(db, pool)
    assert [g.id for g in adv.guides][:2] == ["blade", "x"] and not adv.fallback
    assert adv.find("G1").id == "blade" and adv.find("hot") is None      # 不在池里的找不到
    text = brief(adv.find("G1"))
    assert "前提:刚需风堇" in text and "收藏" not in text and "使用" not in text
    assert "  前提:刚需风堇" in guide_card(adv.find("G1"))
    assert [g.id for g in adv.search("景元")][:2] == ["p0", "p1"]         # 同分时按编号


def test_sync_public_replaces_memories_and_pool(tmp_path, pool, monkeypatch):
    """便携版同步知识库时先从 GitHub 换上最新的公共记忆和攻略池;连不上不算同步失败。"""
    from cwagent import paths
    from cwagent.knowledge.sync import sync_public
    from cwagent.memory import MemoryStore

    monkeypatch.setattr(paths, "is_git_checkout", lambda: False)

    memories = MemoryStore(tmp_path / "memories.yaml", tmp_path / "memory.sqlite")
    files = {"memories.yaml": "- id: m-x\n  kind: 机制\n  title: 远端\n  content: 远端说明\n  status: approved\n",
             "guides.yaml": PoolFile(pool=[Pick("a", title="甲")]).dump()}

    def handler(request):
        name = request.url.path.rsplit("/", 1)[-1]
        return httpx.Response(200, text=files[name]) if name in files else httpx.Response(404)

    notes = sync_public(memories=memories, pool=pool, transport=httpx.MockTransport(handler))
    assert notes == ["公共记忆:新增 1 条", "攻略池:入池 1 篇"]
    assert [m.title for m in memories.public()] == ["远端"] and pool.public().pool[0].id == "a"
    notes = sync_public(memories=memories, pool=pool, transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    assert notes[0].startswith("公共记忆没有更新") and notes[1].startswith("攻略池没有更新")
    assert pool.public().pool[0].id == "a"


def test_pool_endpoints(tmp_path, pool):
    from fastapi.testclient import TestClient

    from cwagent.config import ConfigStore
    from cwagent.knowledge.build import build
    from cwagent.knowledge.db import write
    from cwagent.memory import MemoryStore
    from cwagent.server import create_app
    from tests.fixtures.official_sample import lineup
    from tests.fixtures.official_sample import config as official_config

    kpath = tmp_path / "k.sqlite"
    write(kpath, build(official_config(), [lineup("L1", extra="a"), lineup("L2", use=0, favour=0, extra="b")]), {})
    write_public(pool, trusted=["作者"], pool=[Pick("L1", note="全试用可玩")])
    app = create_app(config_store=ConfigStore(tmp_path / "config.yaml"), knowledge_path=kpath,
                     templates_dir=tmp_path / "tpl", web_dist=tmp_path / "dist", guide_pool=pool,
                     memory_store=MemoryStore(tmp_path / "m.yaml", tmp_path / "m.sqlite"), sync_fn=lambda **kw: {})
    client = TestClient(app)
    r = client.get("/api/guide-pool").json()
    assert r["fallback"] and r["synced"] and r["min_pool"] == MIN_POOL       # 池里只有 1 篇:兜底
    rows = {x["id"]: x for x in r["items"]}
    assert (rows["L1"]["status"], rows["L1"]["source"], rows["L1"]["code"]) == (POOL, "公共", "G1")
    assert rows["L2"]["status"] == PENDING and rows["L2"]["trusted"] and rows["L2"]["suggest"] == ""
    r = client.post("/api/guide-pool", json={"ids": ["L2"], "pick": "out", "note": "低难"}).json()
    assert {x["id"]: x["status"] for x in r["items"]}["L2"] == OUT
    assert client.get("/api/guide-pool/local").json() == [
        {"id": "L2", "pick": "out", "note": "低难", "carry": "甲", "title": "阵容L2"}]
    assert client.post("/api/guide-pool", json={"ids": ["L2"], "pick": "maybe"}).status_code == 400
    assert [g["id"] for g in client.get("/api/guides").json()] == ["L1"]    # 开局可指定的只有池里的
