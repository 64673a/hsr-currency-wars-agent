"""奇兽花园:选项、详情面板、奇美能量的识别,以及凑到新档后等免费招聘的弹窗。

文字取自 2026-11-30 那局(20261130-203219_deepseek-v4.1-flash)1-1 的整屏识别。
"""

import re

from cwagent.brain.screen_agent import Action
from cwagent.orchestrator.prepare import GARDEN_POPUP_TRIES, POPUP_TRIES, PrepareExecutor
from cwagent.orchestrator.screens import classify
from cwagent.orchestrator.situation import RoleFacts
from cwagent.vision import garden
from cwagent.vision.board import Slot
from cwagent.vision.ocr import TextBox


def boxes(*texts: str) -> list[TextBox]:
    out = []
    for t in texts:
        m = re.fullmatch(r"\(([\d.]+),([\d.]+)\) (.*)", t)
        out.append(TextBox(m.group(3), float(m.group(1)), float(m.group(2)), 0.05, 0.02, 0.9))
    return out


# 第 15 步:刚弹出的「选择奇美拉」
POPUP = boxes(
    "(0.168,0.065) 备战阶段", "(0.545,0.071) 奇兽花园", "(0.168,0.100) 1-1", "(0.545,0.124) 选择奇美拉",
    "(0.079,0.230) 奇兽花园", "(0.292,0.243) x", "(0.373,0.243) 十", "(0.505,0.243) x", "(0.585,0.244) 十",
    "(0.717,0.243) x", "(0.083,0.261) 3/5/7/10", "(0.748,0.301) 我方小队普攻/战技伤害增幅提升", "(0.068,0.308) 连击",
    "(0.296,0.325) 让奇美拉去打工赚钱！", "(0.539,0.324) 我方小队治疗/护盾强度提升10%。", "(0.684,0.326) 16%。",
    "(0.068,0.339) 1/2", "(0.247,0.372) 金币", "(0.473,0.372) 车厘比斯", "(0.678,0.372) 努努斯",
    "(0.608,0.422) 详情", "(0.821,0.422) 详情", "(0.252,0.495) へ收起", "(0.777,0.504) 请选择奇美拉",
    "(0.776,0.553) 确认选择", "(0.155,0.878) 0/4",
)
# 第 16 步:车厘比斯的详情面板(盖住了第三张卡)
CHERRY = boxes(
    "(0.730,0.062) 车厘比斯", "(0.918,0.062) 日", "(0.545,0.071) 奇兽花园", "(0.719,0.094) 奇美拉",
    "(0.545,0.124) 选择奇美拉", "(0.741,0.164) 我方小队治疗/护盾强度提升10%。", "(0.713,0.222) 连携效果",
    "(0.754,0.267) 风堇和小伊卡攻击后，我方小队获得3%", "(0.718,0.292) 伤害增幅，可叠加99层。",
    "(0.296,0.325) 让奇美拉去打工赚钱！", "(0.539,0.324) 我方小队治疗/护盾强度提升10%。",
    "(0.713,0.348) “想做大家的小太阳~”", "(0.247,0.372) 金币", "(0.473,0.372) 车厘比斯", "(0.609,0.422) 详情",
    "(0.777,0.554) 确认选择",
)
# 第 19 步:努努斯的详情面板(左边露出第三张卡的半行效果)
NUNUS = boxes(
    "(0.836,0.062) 努努斯", "(0.545,0.071) 奇兽花园", "(0.833,0.094) 奇美拉", "(0.545,0.124) 选择奇美拉",
    "(0.866,0.164) 我方小队普攻/战技伤害增幅提升16%。", "(0.827,0.222) 连携效果",
    "(0.855,0.268) 那刻夏额外获得20%战技伤害增幅", "(0.717,0.301) 我方小队普攻/战技", "(0.817,0.324) “到上课时间了嗷!",
    "(0.684,0.326) 16%。", "(0.247,0.372) 金币", "(0.473,0.372) 车厘比斯", "(0.679,0.372) 努努斯",
    "(0.609,0.422) 详情", "(0.777,0.554) 确认选择",
)
# 第 24 步:1-2 备战,左上的花园面板
BOARD = boxes("(0.245,0.043) 备战阶段", "(0.079,0.230) 奇兽花园", "(0.243,0.270) 当前没有任何奇美拉",
              "(0.298,0.296) 0/4", "(0.155,0.878) 2/4")


def test_read_options():
    opts = garden.read_options(POPUP)
    assert [(c.name, c.effect) for c in opts] == [
        ("金币", "让奇美拉去打工赚钱！"),
        ("车厘比斯", "我方小队治疗/护盾强度提升10%。"),
        ("努努斯", "我方小队普攻/战技伤害增幅提升16%。"),
    ]
    assert opts[0].detail is None and opts[1].detail == (0.608, 0.422) and opts[2].detail == (0.821, 0.422)
    assert (opts[2].x, opts[2].y) == (0.678, 0.372)


def test_read_detail():
    assert garden.read_detail(POPUP) is None
    assert garden.read_detail(CHERRY) == ("我方小队治疗/护盾强度提升10%。",
                                          "风堇和小伊卡攻击后，我方小队获得3%伤害增幅，可叠加99层。")
    assert garden.read_detail(NUNUS) == ("我方小队普攻/战技伤害增幅提升16%。", "那刻夏额外获得20%战技伤害增幅")
    assert classify(CHERRY) == classify(NUNUS) == classify(POPUP) == "garden"


def test_energy_only_on_the_garden_panel():
    assert garden.energy(BOARD) == (0, 4)
    assert garden.energy(POPUP) is None           # 左下的 0/4 是经验,不是奇美能量


def test_describe():
    text = garden.describe(garden.read_options(POPUP), {"努努斯": garden.read_detail(NUNUS)})
    assert "1. 金币 (0.247,0.372):让奇美拉去打工赚钱！(这张卡没有「详情」)" in text
    assert "3. 努努斯 (0.678,0.372):我方小队普攻/战技伤害增幅提升16%。 连携效果:那刻夏额外获得20%战技伤害增幅" in text
    assert "车厘比斯" in text and "详情没读到" in text


def facts() -> RoleFacts:
    return RoleFacts(traits_of={"那刻夏": ["奇兽花园", "连击"], "长夜月": ["奇兽花园"], "赛飞儿": ["奇兽花园"],
                                "黑天鹅": ["梦境交织"]},
                     layers={"奇兽花园": [3, 5, 7, 10]})


def test_tiers_count_unique_members():
    f = facts()
    assert f.tiers("奇兽花园", ["那刻夏", "长夜月"]) == set()
    assert f.tiers("奇兽花园", ["那刻夏", "长夜月", "赛飞儿", "黑天鹅"]) == {3}
    assert f.tiers("奇兽花园", ["那刻夏", "那刻夏", "长夜月"]) == set()


class Dev:
    def __init__(self):
        self.drags = []

    def drag(self, *a, **k):
        self.drags.append(a)

    def grab(self):
        from PIL import Image

        from cwagent.capture import Frame

        return Frame(image=Image.new("RGB", (8, 8)), timestamp=0)


def run_move(seen: set[int], appear_at: int):
    """赛飞儿从备战席上场凑成 3 奇兽花园;拖完以后第 appear_at 眼才出现弹窗。返回(结果, 拖完以后看了几眼)。"""
    dev = Dev()
    looks = []

    def ocr(_image):
        if not dev.drags:
            return []
        looks.append(1)
        return POPUP if len(looks) >= appear_at else []

    ex = PrepareExecutor(dev, ocr=ocr, raw=lambda a, b: "", sleep=lambda s: None)
    f = facts()
    ex.garden_tiers = lambda names: f.tiers("奇兽花园", names)
    ex.garden_seen = set(seen)
    ex.deployed = "2/3"
    board = [Slot("front", 0, 0.47, 0.451, name="那刻夏", score=0.9),
             Slot("front", 1, 0.53, 0.451, name="长夜月", score=0.9),
             Slot("bench", 0, 0.229, 0.845, name="赛飞儿", score=0.9)]
    r = ex.run([Action(type="move", zone="bench", index=1, to_zone="back", to_index=1)], [], board)
    return r, len(looks), ex


def test_waits_longer_for_first_garden_tier():
    """2026-11-30 那局 1-1:最后一步把第三个奇兽花园角色拖上场,约 2.6 秒后才弹窗,程序已经把旧界面交给了模型。"""
    r, looks, ex = run_move(set(), appear_at=POPUP_TRIES + 3)
    assert any("弹出了「奇兽花园」" in x for x in r.results), r.results
    assert r.observe and ex.garden_seen == {3}
    assert looks <= GARDEN_POPUP_TRIES + 2


def test_tier_seen_before_only_glances_briefly():
    """这局已经凑到过 3 档:不会再弹免费招聘,最后一步上场后不多等(移动只看像素确认)。"""
    r, looks, _ = run_move({3}, appear_at=POPUP_TRIES + 3)
    assert not any("弹出了" in x for x in r.results), r.results
    assert looks <= 1          # 拖完核对用的那一眼,没有再等弹窗


def test_runner_reads_chimera_details_before_asking(tmp_path, monkeypatch):
    """弹窗出来后程序逐个点「详情」读连携效果、点空白关掉,模型拿到的清单里已经有连携效果(不用自己一张张点)。"""
    from PIL import Image

    from cwagent.capture import Frame
    from cwagent.orchestrator import loop
    from cwagent.orchestrator.loop import Runner, Trace

    class Device:
        def __init__(self):
            self.clicks, self.screen = [], POPUP

        def click(self, x, y):
            self.clicks.append((x, y))
            if (x, y) == (0.608, 0.422):
                self.screen = CHERRY
            elif (x, y) == (0.821, 0.422):
                self.screen = NUNUS
            elif (x, y) == garden.DETAIL_CLOSE:
                self.screen = POPUP

        def grab(self):
            return Frame(image=Image.new("RGB", (8, 8)), timestamp=0.0)

    class Brain:
        system = ""

    monkeypatch.setattr(loop.time, "sleep", lambda _: None)
    device = Device()
    r = Runner(device, Brain(), Trace(tmp_path / "run"), ocr=lambda _image: device.screen, log=lambda _: None)
    fresh = r._read_chimeras(1, POPUP)
    assert fresh is not None and fresh[1] is POPUP
    assert device.clicks == [(0.608, 0.422), garden.DETAIL_CLOSE, (0.821, 0.422), garden.DETAIL_CLOSE]
    assert r._chimeras["努努斯"][1] == "那刻夏额外获得20%战技伤害增幅"
    # 读过的不再点;模型自己打开了详情面板时也不去动
    assert r._read_chimeras(2, POPUP) is None and r._read_chimeras(3, CHERRY) is None
    assert len(device.clicks) == 4
