"""对局的结构化结果:最终阵容、羁绊、攻略和本局条件写进 meta.json 的 summary(设计文档 9.1)。"""

import json

from cwagent.brain.screen_agent import Action, Episode
from cwagent.knowledge.guides import Guide
from cwagent.orchestrator import run_summary, session, situation
from cwagent.orchestrator.loop import Runner, Trace
from cwagent.replay import report
from cwagent.vision.board import Slot
from cwagent.vision.hud import Hud
from tests.test_loop import FakeBrain, FakeOcr, Sim

FACTS = situation.RoleFacts(
    traits_of={"那刻夏": ["连击", "学者"], "符玄": ["连击"], "刻律德菈": ["少女乐队"]},
    layers={"连击": [2, 4], "学者": [2], "少女乐队": [1, 4]}, exact={"少女乐队"}, emblems={"连击星徽": "连击"})


def slot(zone, index, name, stars=1, **kw):
    return Slot(zone, index, 0.4, 0.5, name=name, stars=stars, score=0.9, **kw)


def team(board, **kw):
    args = dict(node="3-7", level=9, deployed="3/9", facts=FACTS, equipped={}, trial={}, facts_lines=[], before_ready=True)
    return run_summary.lineup(board, **{**args, **kw})


def meta(runner):
    return json.loads((runner.trace.root / "meta.json").read_text(encoding="utf-8"))


def ready_runner(tmp_path, seen):
    pages = {"prepare": [("备战阶段", 0.24, 0.04), ("3-7", 0.24, 0.07), ("商店", 0.845, 0.909), ("出战", 0.946, 0.694)],
             "fade": []}
    sim = Sim(pages, "prepare", lambda s, a: "fade" if a == ("click", 0.946, 0.694) else None)
    ocr = FakeOcr(sim)
    r = Runner(sim, FakeBrain({}), Trace(tmp_path / "run"), ocr=ocr, log=lambda _: None, settle=False)
    r.in_run, r._node, r._facts, r.prepare.level = True, "3-7", FACTS, 9
    r._last_hud = Hud(node="3-7", hp=80, gold=5, level=9, exp="0/4", deployed="2/9")
    r._board = [slot("front", 0, "符玄")]
    r.portraits = type("P", (), {"read": lambda self, image, **_: seen, "counts": {}})()
    return r, lambda: r._finish_prepare({"step": 1}, [Action(type="ready")], ocr(sim.grab().image), set(), "prepare")


def test_lineup_keeps_stars_equipment_and_unknown_slots():
    out = team([slot("front", 0, "那刻夏", 3), slot("front", 1, None), slot("back", 0, "符玄", 2, stars_unsure=True),
                slot("back", 1, "那刻夏", 1), slot("bench", 0, "刻律德菈", 2), Slot("back", 2, 0.5, 0.6)],
               equipped={"那刻夏": ["永动机·特权"], "刻律德菈": ["轮滑鞋"]}, trial={"符玄": True})
    assert out["front"] == [{"slot": 1, "name": "那刻夏", "stars": 3, "equipment": ["永动机·特权"]},
                            {"slot": 2, "name": None, "stars": 1, "equipment": []}]
    # 同名的两张里装备只记一次(星级高的那张);星级没认准写 null;备战席、空格不算
    assert out["back"] == [{"slot": 1, "name": "符玄", "stars": None, "equipment": [], "trial": True},
                           {"slot": 2, "name": "那刻夏", "stars": 1, "equipment": []}]


def test_active_traits_count_emblems_and_exact_tiers():
    board = [slot("front", 0, "那刻夏"), slot("front", 1, "刻律德菈")]
    assert team(board)["traits"] == [{"name": "少女乐队", "count": 1, "tier": 1}]
    traits = team(board, equipped={"刻律德菈": ["连击星徽"]})["traits"]
    assert {"name": "连击", "count": 2, "tier": 2} in traits
    two = situation.RoleFacts(traits_of={"甲": ["少女乐队"], "乙": ["少女乐队"]}, layers={"少女乐队": [1, 4]}, exact={"少女乐队"})
    assert team([slot("front", 0, "甲"), slot("front", 1, "乙")], facts=two)["traits"] == []   # 恰好 1 或 4 人才激活


def test_ready_writes_the_lineup_seen_before_deploy(tmp_path):
    r, ready = ready_runner(tmp_path, [slot("front", 0, "那刻夏", 2), slot("back", 0, "符玄")])
    r.ledger.equipped = {"那刻夏": ["永动机"]}
    ready()
    got = meta(r)["summary"]           # 出战时就落盘,进程之后被结束也还在
    assert got["lineup"]["before_ready"] and got["lineup"]["node"] == "3-7" and got["lineup"]["level"] == 9
    assert [x["name"] for x in got["lineup"]["front"]] == ["那刻夏"]
    assert got["lineup"]["traits"] == [{"name": "连击", "count": 2, "tier": 2}]
    r.ledger.equipped["那刻夏"].append("轮滑鞋")      # 出战后再变的不影响已经记下的
    assert r.summary()["lineup"]["front"][0]["equipment"] == ["永动机"]
    assert got["guide"] is None and got["guides_used"] == [] and got["from_start"] is False


def test_unread_board_before_ready_is_marked(tmp_path):
    r, ready = ready_runner(tmp_path, None)
    ready()
    got = meta(r)["summary"]["lineup"]
    assert got["before_ready"] is False and got["front"][0]["name"] == "符玄"


def test_choices_guides_and_report(tmp_path):
    r, ready = ready_runner(tmp_path, [slot("front", 0, "那刻夏", 2)])
    r._from_start = True
    for screen, chosen, node, role in (("environment_choice", {"portals": ("群攻邀请", "说明")}, None, ""),
                                       ("strategy_choice", {"augments": ("超额幸运", "说明")}, "1-3", ""),
                                       ("spotlight_choice", {"spotlights": ("脆弱杀手", "说明")}, "1-9", "那刻夏")):
        r.episode = Episode(1, ("k",), screen, node, "chooser", 8)
        r.episode.chosen, r.episode.spotlight_role = chosen, role
        r.close_episode()
    r._companions, r._plane_affixes = ["绷带猫"], {"1": ["能量逃逸"]}
    r._set_guide(Guide(id="g-77", title="连击那刻夏", carries=["那刻夏"], final={}, early=set(), middle=set(), traits=[],
                       environments=[], tempo=[], equip_order={}, idea="", augments=[], use_count=0, hard=True, code="G3"))
    ready()
    s = r.summary()
    assert s["environment"] == "群攻邀请" and s["strategies"] == [{"name": "超额幸运", "node": "1-3"}]
    assert s["spotlights"] == [{"name": "脆弱杀手", "node": "1-9", "role": "那刻夏"}]
    assert s["guide"] == {"id": "g-77", "code": "G3", "title": "连击那刻夏", "by": "model"}
    assert s["guides_used"] == [{"node": "3-7", "id": "g-77", "title": "连击那刻夏"}]
    text = report.render(r.trace.root)
    for part in ("## 最终阵容与本局条件", "前台(3-7 出战时,9 级):那刻夏 2星", "攻略:G3「连击那刻夏」(模型挂的)", "投资环境:群攻邀请",
                 "投资策略:1-3 超额幸运", "主角光环:1-9 脆弱杀手→那刻夏", "奇遇伙伴:绷带猫", "敌人词条:位面 1 能量逃逸"):
        assert part in text
    assert "中途接手" not in text


def test_run_session_writes_summary_and_skips_runs_that_never_started(tmp_path):
    r = Runner(None, FakeBrain({}), Trace(tmp_path / "a"), ocr=object(), settle=False, log=lambda _: None)
    r.run = lambda opts: "stopped"
    session.run_session(r, object(), log=lambda _: None)
    assert "summary" not in meta(r)
    r = Runner(None, FakeBrain({}), Trace(tmp_path / "b"), ocr=object(), settle=False, log=lambda _: None)
    r.in_run, r.run = True, lambda opts: "stopped"
    session.run_session(r, object(), log=lambda _: None)
    assert meta(r)["summary"]["lineup"] is None and meta(r)["summary"]["guide"] is None
    text = (r.trace.root / "report.md").read_text(encoding="utf-8")
    assert "没出战过" in text and "攻略:没挂" in text and "中途接手" in text
