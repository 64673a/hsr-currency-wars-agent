import pytest

from cwagent.memory import (
    Cues,
    Memory,
    MemoryError,
    MemoryStore,
    Triggers,
    format_for_prompt,
    recall,
)
from cwagent.memory.retrieve import score


def mem(title, *, entities=(), nodes=(), screens=(), status="approved", confidence="medium", scope=(), **kw):
    return Memory(kind="打法", title=title, content=title + "的说明", status=status, confidence=confidence,
                  triggers=Triggers(entities=list(entities), nodes=list(nodes), screens=list(screens)),
                  scope=list(scope), **kw)


def test_recall_ranking_and_filters():
    piggy = mem("抓猪", entities=["经济严重过热", "次元扑满"], nodes=["reward"])
    feiying = mem("绯英叠层", entities=["绯英"], nodes=["reward"], scope=["战术"])
    reward = mem("奖励节点规则", nodes=["reward"], confidence="high")
    generic = mem("通用原则")
    draft = mem("草稿", entities=["绯英"], status="draft")
    rejected = mem("驳回的", entities=["绯英"], status="rejected")
    pool = [piggy, feiying, reward, generic, draft, rejected]

    cues = Cues(entities={"绯英", "经济严重过热"}, nodes={"reward"}, layer="战术")
    got = recall(pool, cues)
    assert [r.memory.title for r in got] == ["抓猪", "绯英叠层", "奖励节点规则", "通用原则"]
    assert got[0].reasons == ["经济严重过热", "节点:reward"]

    # 选择类决策:绯英那条只限战术层
    got = recall(pool, Cues(entities={"绯英", "经济严重过热"}, layer="选择"))
    assert [r.memory.title for r in got] == ["抓猪", "通用原则"]
    # 子串匹配自由文本(节点名、事件文字)
    got = recall(pool, Cues(texts=["超级次元扑满来袭"], layer="战术"))
    assert got[0].memory.title == "抓猪"
    # 草稿默认不注入,打开后分数靠后
    got = recall(pool, Cues(entities={"绯英"}, layer="事件"), include_draft=True)
    assert [r.memory.title for r in got] == ["草稿", "通用原则"]


def test_recall_votes_limit_and_budget():
    good = mem("被证明有用", entities=["X"], stats={"helped": 5, "hurt": 0})
    bad = mem("被证明有害", entities=["X"], stats={"helped": 0, "hurt": 5})
    assert score(good, Cues(entities={"X"})).score > score(bad, Cues(entities={"X"})).score
    many = [mem(f"m{i}", entities=["X"]) for i in range(10)]
    assert len(recall(many, Cues(entities={"X"}), limit=3)) == 3
    long = [mem("长" * 900, entities=["X"]), mem("长" * 900, entities=["X"])]
    assert len(recall(long, Cues(entities={"X"}), max_chars=1500)) == 1  # 第一条总会放进去
    # 默认不限条数和字数:对上的全给
    assert len(recall(many, Cues(entities={"X"}))) == 10 and len(recall(long, Cues(entities={"X"}))) == 2


def test_format_for_prompt():
    lesson = mem("抓猪", entities=["扑满"], source="维护者")
    text = format_for_prompt(recall([lesson], Cues(entities={"扑满"})))
    assert "[打法] 抓猪" in text and "来源" not in text and "有依据未核实" not in text
    assert format_for_prompt([]) == ""


def test_store_public_local_and_export(tmp_path):
    public = tmp_path / "memories.yaml"
    public.write_text("# 公共记忆\n# 第二行\n\n- id: m-pub\n  kind: 机制\n  title: 公共\n  content: 公共内容\n"
                      "  status: approved\n", encoding="utf-8")
    store = MemoryStore(public, tmp_path / "memory.sqlite")
    assert [m.id for m, where in store.all()] == ["m-pub"]

    local = store.add(mem("本机学到的", entities=["绯英"], status="draft", id="m-local"))
    with pytest.raises(MemoryError):
        store.add(local)
    store.set_status("m-local", "approved")
    store.vote("m-local", helped=True, evidence="run-1/step-3")
    store.vote("m-local", helped=False)
    store.mark_injected(["m-local", "m-local", "nope"])
    m = store.get("m-local")
    assert m.status == "approved" and m.stats.helped == 1 and m.stats.hurt == 1 and m.stats.injected == 2
    assert m.evidence == ["run-1/step-3"]

    # 修改公共记忆:写到本机库,覆盖公共版本
    store.set_status("m-pub", "archived")
    assert dict((x.id, where) for x, where in store.all())["m-pub"] == "本机"

    store.export("m-local")
    text = public.read_text(encoding="utf-8")
    assert text.startswith("# 公共记忆\n# 第二行\n\n") and "本机学到的" in text and "injected" not in text
    assert {x.id for x in MemoryStore(public, tmp_path / "other.sqlite").public()} == {"m-pub", "m-local"}


def test_repo_memories_file_is_valid(tmp_path):
    memories = MemoryStore(local_path=tmp_path / "memory.sqlite").public()
    assert len(memories) >= 3 and all(m.status in ("approved", "archived") for m in memories)
    assert len({m.id for m in memories}) == len(memories)
    cues = Cues(entities={"经济严重过热", "绯英"}, nodes={"reward"}, layer="战术")
    titles = [r.memory.title for r in recall(memories, cues)]
    assert any("扑满" in t for t in titles)


def test_reward_alone_does_not_recall_specific_builds(tmp_path):
    memories = MemoryStore(local_path=tmp_path / "memory.sqlite").public()
    hits = recall(memories, Cues(nodes={"reward"}, layer="战术"))
    assert any(r.memory.id == "m-20261114-reward-rules" for r in hits)
    assert not any(r.memory.id in {"m-20261114-piggy-bank", "m-20261116-piggy-chase", "m-20261114-feiying-stack"}
                   for r in hits)


def test_plane_gating_stops_early_memories_in_late_planes(tmp_path):
    """按位面限定的条件经验只在对应位面触发;开局尚未进位面(plane=None)照常触发。
    怪物词条整局都在,按词条触发的经验不限位面(维护者 2026-12-06);通用经验进系统提示词,不参与动态召回。"""
    memories = MemoryStore(local_path=tmp_path / "memory.sqlite").public()
    p1 = {r.memory.id for r in recall(memories, Cues(entities={"第一位面强化", "正当防卫", "能量逃逸"},
                                                     screen="prepare", layer="战术", plane=1), include_generic=False)}
    p2 = {r.memory.id for r in recall(memories, Cues(entities={"第一位面强化", "正当防卫", "能量逃逸"},
                                                     screen="prepare", layer="战术", plane=2), include_generic=False)}
    p3 = {r.memory.id for r in recall(memories, Cues(entities={"第一位面强化", "正当防卫", "能量逃逸"},
                                                     screen="strategy_choice", layer="战略", plane=3), include_generic=False)}
    intro = {r.memory.id for r in recall(memories, Cues(entities={"正当防卫", "能量逃逸"},
                                                        screen="environment_choice", layer="战略", plane=None), include_generic=False)}
    assert {"m-20261116-affix-plane1-buff", "m-20261120-affix-counter-synergy", "m-20261114-energy-escape"} <= p1
    assert "m-20261116-affix-plane1-buff" not in p2
    assert {"m-20261120-affix-counter-synergy", "m-20261114-energy-escape", "m-20261120-invest-econ-and-check"} <= intro
    assert "m-20261120-invest-econ-and-check" not in p3
    assert {"m-20261120-affix-counter-synergy", "m-20261114-energy-escape"} <= p3
    # 无触发条件的通用经验不出现在每回合动态召回里(已常驻系统提示词)
    assert "m-20261120-econ-roll-tempo" not in p1 and "m-20261120-early-transition" not in p1
    # 投资策略提醒每次对同一张策略卡只点一次刷新
    m7 = next(m for m in memories if m.id == "m-20261204-strategy-refresh-use")
    assert "同一张卡每次只点一次" in m7.content


PUBLIC = """# 公共记忆
# 第二行

- id: m-a
  kind: 机制
  title: 甲
  content: |-
    甲的说明
    第二行
  triggers:
    entities: [绯英]   # 行内注释
  status: approved

- id: m-b
  kind: 打法
  title: 乙
  content: 乙的说明
  status: approved
"""


def test_write_public_replaces_only_that_entry(tmp_path):
    """导出只换文件里对应的那一条,其他条目的注释和写法原样不动;新的接在末尾。"""
    public = tmp_path / "memories.yaml"
    public.write_text(PUBLIC, encoding="utf-8")
    store = MemoryStore(public, tmp_path / "memory.sqlite")
    changed = store.get("m-a").model_copy(update={"status": "archived", "content": "新说明\n第二行"})
    store.write_public([changed, mem("丙", entities=["花火", "星期日"], id="m-c")])
    text = public.read_text(encoding="utf-8")
    assert text.startswith("# 公共记忆\n# 第二行\n\n- id: m-a\n")
    assert "  content: |-\n    新说明\n    第二行\n" in text and "status: archived" in text
    assert "- id: m-b\n  kind: 打法\n  title: 乙\n  content: 乙的说明\n  status: approved\n\n- id: m-c\n" in text
    assert "entities: [花火, 星期日]" in text and "created" not in text and "stats" not in text
    assert [m.id for m in store.public()] == ["m-a", "m-b", "m-c"]
    assert store.get("m-a").status == "archived"

    # 改最后一条:文件末尾不多出空行
    store.write_public([store.get("m-c").model_copy(update={"title": "丙二"})])
    assert public.read_text(encoding="utf-8").endswith("  title: 丙二\n  content: 丙的说明\n  triggers:\n"
                                                       "    entities: [花火, 星期日]\n  status: approved\n  confidence: medium\n")


def test_export_and_prune_local_copies(tmp_path):
    """导出后本机副本删掉;和公共文件一样的本机副本会盖住公共文件以后的修改,启动时清掉。"""
    public = tmp_path / "memories.yaml"
    public.write_text(PUBLIC, encoding="utf-8")
    store = MemoryStore(public, tmp_path / "memory.sqlite")
    store.set_status("m-a", "archived")          # 本机改了公共记忆
    store.add(mem("本机新的", id="m-new"))
    store.export("m-a")
    assert [m.id for m in store.local()] == ["m-new"] and store.get("m-a").status == "archived"

    store.save(store.get("m-b"))                  # 内容和公共一样的副本(时间戳不同)
    store.save(store.get("m-new").model_copy(update={"title": "改过"}))
    assert store.prune_local() == ["m-b"]
    assert {m.id for m in store.local()} == {"m-new"}


def test_replace_public_diff_and_validation(tmp_path):
    public = tmp_path / "memories.yaml"
    public.write_text(PUBLIC, encoding="utf-8")
    store = MemoryStore(public, tmp_path / "memory.sqlite")
    remote = PUBLIC.replace("乙的说明", "乙的新说明").replace("- id: m-a", "- id: m-z").replace("title: 甲", "title: 甲二")
    assert store.replace_public(remote) == {"added": ["甲二"], "updated": ["乙"], "removed": ["甲"]}
    assert public.read_text(encoding="utf-8") == remote

    with pytest.raises(MemoryError, match="先更新程序"):    # 远端多了当前程序不认识的字段:整份不换
        store.replace_public(remote + "  weight: 3\n")
    assert public.read_text(encoding="utf-8") == remote


def test_sync_from_github(tmp_path, monkeypatch):
    import httpx

    from cwagent import paths
    from cwagent.memory.sync import SyncUnavailable, sync

    public = tmp_path / "memories.yaml"
    public.write_text(PUBLIC, encoding="utf-8")
    store = MemoryStore(public, tmp_path / "memory.sqlite")
    store.save(store.get("m-b").model_copy(update={"content": "乙的新说明"}))   # 本机改过,和远端改成一样
    store.set_status("m-a", "archived")                                         # 本机改过,远端没改:留着
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.host)
        if request.url.host == "raw.githubusercontent.com":
            raise httpx.ConnectError("被墙了")
        assert request.url.path.endswith("/knowledge/memories.yaml")
        return httpx.Response(200, text=PUBLIC.replace("乙的说明", "乙的新说明"))

    monkeypatch.setattr(paths, "is_git_checkout", lambda: False)
    r = sync(store, transport=httpx.MockTransport(handler))
    assert seen == ["raw.githubusercontent.com", "cdn.jsdelivr.net"] and "jsdelivr" in r["source"]
    assert r["updated"] == ["乙"] and r["pruned"] == ["m-b"]
    assert [m.id for m in store.local()] == ["m-a"]

    monkeypatch.setattr(paths, "is_git_checkout", lambda: True)
    with pytest.raises(SyncUnavailable):
        sync(store, transport=httpx.MockTransport(handler))
