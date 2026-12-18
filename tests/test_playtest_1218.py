"""2026-12-18 Gemini 4 Neon A8-20 那局(`runs/20261218-120423_外部-agent`)核对出来的问题。"""

from PIL import Image

from cwagent.brain.ledger import RunLedger, compact_node, node_types
from cwagent.capture import Frame
from cwagent.orchestrator import macros
from cwagent.vision.ocr import TextBox

NODE_DESC = {1: "战斗节点 具有挑战的战斗节点。 狂化状态", 2: "投资策略 可提供随机【投资策略】三选一。", 3: "补给阶段 提供若干组角色和装备的补给包。",
             4: "战斗节点 具有挑战的战斗节点。 狂化状态", 5: "遭遇节点 可选难度的挑战节点。", 6: "奖励节点 难度较低的节点。",
             7: "首领节点 当前位面的首领挑战,请小心应对。"}
NODE_X = {k: round(0.20 + 0.09 * (k - 1), 3) for k in NODE_DESC}


class Clock:
    def __init__(self):
        self.now = 0.0

    def sleep(self, s):
        self.now += s

    def monotonic(self):
        return self.now


class PlaneDevice:
    """位面 3 的位面详情:点节点后说明要过 lag 眼才换(lag 按节点给),swallow 里的节点点了没反应。"""

    def __init__(self, lag=None, swallow=(), prefix=None):
        self.open, self.closed = False, False
        self.shown, self.pending, self.polls = "", None, 0
        self.lag, self.swallow, self.prefix = lag or {}, set(swallow), prefix or {}
        self.clicks = []

    def grab(self):
        return Frame(image=Image.new("RGB", (8, 8)), timestamp=0)

    def click(self, x, y, *, button="left"):
        self.clicks.append(round(x, 3))
        if (round(x, 3), round(y, 3)) == macros.TOP_FIRST_NODE:
            self.open = True
            return
        if (x, y) == macros.CLOSE_X:
            self.open, self.closed = False, True
            return
        k = next((k for k, v in NODE_X.items() if abs(v - x) < 0.01), None)
        if k is None or k in self.swallow:
            return
        self.pending, self.polls = k, 0

    def ocr(self, image, region=None):
        if self.closed:
            return [TextBox("备战阶段", 0.15, 0.06, 0.05, 0.02, 0.9)]
        if not self.open:
            return []
        if self.pending is not None:
            self.polls += 1
            if self.polls > self.lag.get(self.pending, 0):
                k = self.pending
                self.shown, self.pending = f"{self.prefix.get(k, '')}3-{k} {NODE_DESC[k]}", None
        out = [TextBox("位面详情", 0.08, 0.07, 0.05, 0.02, 0.9)]
        if self.shown:
            out.append(TextBox(self.shown, 0.4, 0.7, 0.5, 0.02, 0.9))
        return out


def _survey(monkeypatch, dev, found):
    """found:每次找节点图标(霍夫圆)找到的节点序号。"""
    clock = Clock()
    monkeypatch.setattr(macros.time, "sleep", clock.sleep)
    monkeypatch.setattr(macros.time, "monotonic", clock.monotonic)
    calls = iter(found)
    monkeypatch.setattr(macros, "detail_nodes", lambda image: [NODE_X[k] for k in next(calls)])
    logs = []
    lines = macros.survey_plane(dev, dev.ocr, logs.append)
    return lines, logs


def test_survey_reads_all_nodes_when_panel_lags(monkeypatch):
    """点 3-2 后说明过了 0.6 秒还是 3-1 的:原来当重复丢掉,3-2 就漏了。"""
    dev = PlaneDevice(lag={2: 3})
    lines, logs = _survey(monkeypatch, dev, [range(1, 8), range(1, 8)])
    assert [line.split()[0] for line in lines] == [f"3-{k}" for k in range(1, 8)]
    assert not logs


def test_survey_fills_a_node_the_circle_finder_missed(monkeypatch):
    """两次找图标都漏了 3-2:3-1 和 3-3 都读到了,就点它们中间补读。"""
    dev = PlaneDevice()
    found = [k for k in range(1, 8) if k != 2]
    lines, logs = _survey(monkeypatch, dev, [found, found])
    assert [line.split()[0] for line in lines] == [f"3-{k}" for k in range(1, 8)]
    assert round((NODE_X[1] + NODE_X[3]) / 2, 3) in dev.clicks
    assert not logs


def test_survey_clicks_icons_found_on_a_later_frame(monkeypatch):
    """第一眼图标还在动画里只找到 6 个(最后的首领节点没找到),换一帧找到了就补点。"""
    dev = PlaneDevice()
    lines, _ = _survey(monkeypatch, dev, [range(1, 7), range(1, 8)])
    assert [line.split()[0] for line in lines] == [f"3-{k}" for k in range(1, 8)]


def test_survey_reports_what_is_still_missing(monkeypatch):
    dev = PlaneDevice(swallow={2})
    lines, logs = _survey(monkeypatch, dev, [range(1, 8), range(1, 8)])
    assert [line.split()[0] for line in lines] == ["3-1", "3-3", "3-4", "3-5", "3-6", "3-7"]
    assert logs == ["收集节点:还缺第 2 个节点的说明"]


def test_survey_strips_icon_text_before_node_number(monkeypatch):
    """实机读到过「电 1-6 战斗节点」:节点号前面多出的字去掉,不然这个节点的类型不认。"""
    dev = PlaneDevice(prefix={6: "电 ", 7: "■ "})
    lines, _ = _survey(monkeypatch, dev, [range(1, 8), range(1, 8)])
    assert lines[5].startswith("3-6 奖励节点") and lines[6].startswith("3-7 首领节点")
    assert node_types(["电 1-6 战斗节点 具有挑战的战斗节点。"]) == {"1-6": {"battle"}}
    assert compact_node("■ 3-7 首领节点 当前位面的首领挑战") == "3-7 首领节点"


def test_final_node_needs_the_boss_and_nothing_after_it():
    """漏收了 3-2 时,3-1 原来被当成最后一个节点(D56~D61 六轮都这么说)。"""
    led = RunLedger()
    led.node_kinds.update(node_types([f"3-{k} {NODE_DESC[k]}" for k in NODE_DESC if k != 2]))
    assert not led.final_node("3-1")
    assert led.final_node("3-7")
    led2 = RunLedger()
    led2.node_kinds.update(node_types([f"3-{k} {NODE_DESC[k]}" for k in range(1, 7)]))   # 首领节点没收集到
    assert not led2.final_node("3-6")


def test_camera_matches_shop_state():
    """进场时商店已经弹开、镜头还在拉远:后台区域标题在 0.546~0.559(D10、D45、D69),不是展开时的 0.574。"""
    from cwagent.vision.board import camera_matches

    def rows(front, back):
        out = [TextBox("收起", 0.845, 0.908, 0.03, 0.02, 0.9)]
        if front:
            out.append(TextBox("前台区域", 0.505, front, 0.04, 0.02, 0.9))
        if back:
            out.append(TextBox("后台区域", 0.505, back, 0.04, 0.02, 0.9))
        return out

    assert camera_matches(rows(0.385, 0.574), True) is True
    assert camera_matches(rows(0.292, 0.533), False) is True
    assert camera_matches(rows(None, 0.546), True) is False
    assert camera_matches(rows(0.385, 0.559), True) is False
    assert camera_matches(rows(None, None), True) is None


def test_await_camera_waits_until_the_board_settles():
    from types import SimpleNamespace

    from cwagent.orchestrator.loop import Runner
    from cwagent.vision.board import shop_is_open

    seq = iter([0.549, 0.566, 0.574])
    frames = []

    def ocr(image):
        return [TextBox("收起", 0.845, 0.908, 0.03, 0.02, 0.9), TextBox("后台区域", 0.505, next(seq), 0.04, 0.02, 0.9)]

    fake = SimpleNamespace(prepare=SimpleNamespace(shop_now=shop_is_open), _sleep=lambda s: None,
                           _grab=lambda: frames.append(1) or SimpleNamespace(image=None), ocr=ocr,
                           screen_of=lambda image, boxes: "prepare", log=lambda m: None)
    first = ocr(None)
    frame, boxes = Runner._await_camera(fake, 1, None, first)
    assert len(frames) == 2 and any(b.text == "后台区域" and b.y == 0.574 for b in boxes)
    settled = [TextBox("收起", 0.845, 0.908, 0.03, 0.02, 0.9), TextBox("后台区域", 0.505, 0.573, 0.04, 0.02, 0.9)]
    assert Runner._await_camera(fake, 1, None, settled) is None


def test_read_prices_on_gold_name_bar():
    """3-1 商店(对局记录缩到 960 宽):1 号克拉拉是 5 费卡,名字栏本身是金色,和金币连成一整条,原来读不出价格。"""
    from pathlib import Path

    from cwagent.vision.ocr import Ocr
    from cwagent.vision.shop import read_prices

    image = Image.open(Path(__file__).parent / "fixtures" / "shop" / "prices-3-1-gold.jpg")
    assert read_prices(image, Ocr()) == {1: 5, 2: 3, 3: 2, 4: 3, 5: 1}   # 克拉拉、飞霄、白露、大丽花、长夜月


def test_read_prices_ignores_highlighted_card_frame():
    """卡片高亮(白边框)时边框竖线排在数字前面,历史对局里 3 读成「13」、4 读成「14」。"""
    from pathlib import Path

    from PIL import ImageDraw

    from cwagent.vision.ocr import Ocr
    from cwagent.vision.shop import SHOP_X, read_prices

    image = Image.open(Path(__file__).parent / "fixtures" / "shop" / "prices-3-1-gold.jpg").resize((1920, 1080))
    draw = ImageDraw.Draw(image)
    for i in (2, 3, 4):
        x = int((SHOP_X[i - 1] + 0.068) * 1920)
        draw.rectangle((x, 60, x + 3, 340), fill=(235, 235, 240))
    assert read_prices(image, Ocr()) == {1: 5, 2: 3, 3: 2, 4: 3, 5: 1}


def test_checked_price_by_cost():
    from cwagent.vision.shop import check_prices, checked_price

    assert checked_price(13, {3}) == 3 and checked_price(11, {1}) == 1 and checked_price(14, {4}) == 4
    assert checked_price(12, {4}) == 12 and checked_price(9, {3}) == 9      # 二星
    assert checked_price(7, {2}) == 7 and checked_price(5, None) == 5 and checked_price(16, {4}) == 16
    cards = [(1, "千冶·刃", 14), (2, "瓦尔特", 1), (3, None, None), (4, "高周波电锯", 3)]
    assert check_prices(cards, {"千冶•刃": {4}, "瓦尔特": {1}}) == [(1, "千冶·刃", 4), (2, "瓦尔特", 1), (3, None, None),
                                                                (4, "高周波电锯", 3)]


def test_buy_with_keep_gold_reads_price_like_the_prompt(monkeypatch):
    """1-2:整屏识别没读出灵砂的价格,模型看到的商店是按金币图标补读的「1 金」,设了保底去买却被拒。"""
    from cwagent.brain.screen_agent import Action
    from cwagent.orchestrator import prepare
    from tests.test_roll import Shop, executor

    class NoPriceText(Shop):
        def boxes(self, image=None):
            return [b for b in super().boxes(image) if not b.text.isdigit() or b.x > 0.84]

    shop = NoPriceText([[("火花", 1), ("景元", 1), None, None, None]], gold=11)
    monkeypatch.setattr(prepare, "read_prices", lambda image, ocr: {1: 1, 2: 1})
    out = executor(shop).run([Action(type="buy", slot=2, keep_gold=10)], shop.boxes(), [])
    assert out.results == ["买商店第 2 格(保底 10 金)(景元)"] and shop.gold == 10


def test_take_waits_until_the_item_lands_in_the_bag():
    """1-9:拿了折叠小刀紧接着合成碎星斩舰刀,装备栏里还没有它,报「凑不齐材料」。拿到的是装备就等它进装备栏。"""
    from types import SimpleNamespace

    from cwagent.orchestrator.prepare import PrepareExecutor, PrepareResult

    head = [TextBox("简易武装箱", 0.535, 0.056, 0.05, 0.02, 0.9), TextBox("请选择1个", 0.535, 0.091, 0.05, 0.02, 0.9)]
    cards = [TextBox(t, x, 0.31, 0.05, 0.02, 0.9)
             for t, x in (("以太钻头", 0.308), ("折叠小刀", 0.460), ("量产型装甲", 0.611), ("幸运星", 0.762))]

    class Dev:
        def __init__(self):
            self.panel, self.grabs_after, self.closed = False, 0, False

        def grab(self):
            if self.closed:
                self.grabs_after += 1
            return Frame(image=Image.new("RGB", (8, 8)), timestamp=0)

        def click(self, x, y, **k):
            if abs(y - 0.80) < 0.01:
                self.panel = True
            elif self.panel and abs(y - 0.23) < 0.01:
                self.panel, self.closed = False, True

        def drag(self, *a, **k):
            pass

    dev = Dev()
    ex = PrepareExecutor(dev, lambda image, region=None: head + cards if dev.panel else [], raw=lambda a, b: "",
                         sleep=lambda s: None)
    ex.book = SimpleNamespace(by_name={"折叠小刀": 1, "幸运星": 2})
    ex.equipment = SimpleNamespace(read=lambda image: [1, 2] if dev.grabs_after >= 4 else [1])
    got = ex.take(PrepareResult(), 0.228, 0.80, "折叠小刀")
    assert got == "拿到 折叠小刀(来自简易武装箱)" and dev.grabs_after >= 4


def test_waits_for_dance_popup_after_first_dream_tier():
    """2-7:最后一步把黄泉拖上前台凑成 2 梦境交织,共舞弹窗晚一会儿才出来,模型拿到旧界面只能 recheck。"""
    from cwagent.brain.screen_agent import Action
    from cwagent.orchestrator.prepare import POPUP_TRIES, PrepareExecutor
    from cwagent.orchestrator.situation import RoleFacts
    from cwagent.vision.board import Slot

    class Dev:
        def __init__(self):
            self.drags = []

        def drag(self, *a, **k):
            self.drags.append(a)

        def grab(self):
            return Frame(image=Image.new("RGB", (8, 8)), timestamp=0)

    dance = [TextBox("梦境交织", 0.5, 0.06, 0.05, 0.02, 0.9), TextBox("选择2名角色进行共舞", 0.5, 0.1, 0.1, 0.02, 0.9)]
    dev, looks = Dev(), []

    def ocr(_image):
        if not dev.drags:
            return []
        looks.append(1)
        return dance if len(looks) >= POPUP_TRIES + 3 else []

    ex = PrepareExecutor(dev, ocr=ocr, raw=lambda a, b: "", sleep=lambda s: None)
    facts = RoleFacts(traits_of={"花火": ["梦境交织"], "黄泉": ["梦境交织", "群攻"]}, layers={"梦境交织": [2, 3, 4, 5]})
    ex.trait_tiers = facts.tiers
    ex.deployed = "9/10"
    board = [Slot("front", 0, 0.47, 0.451, name="花火", score=0.9), Slot("bench", 0, 0.229, 0.845, name="黄泉", score=0.9)]
    r = ex.run([Action(type="move", zone="bench", index=1, to_zone="front", to_index=2)], [], board)
    assert any("弹出了「梦境交织共舞」" in x for x in r.results), r.results
    assert ex.tiers_seen["梦境交织"] == {2}


def test_confirm_waits_until_the_button_lights_up(monkeypatch):
    """2-3 补给:选卡后紧接着点「确认」,按钮还没亮,点了没用,多花一轮。"""
    from types import SimpleNamespace

    from cwagent.orchestrator import loop
    from cwagent.orchestrator.loop import Runner

    states = iter([False, False, True])
    grabs = []
    monkeypatch.setattr(loop, "lit", lambda image, b: next(states))
    monkeypatch.setattr(loop.time, "sleep", lambda s: None)
    fake = SimpleNamespace(_last_screen="supply", _grab=lambda: grabs.append(1) or SimpleNamespace(image=None))
    Runner._wait_lit(fake, TextBox("确认", 0.88, 0.91, 0.05, 0.03, 0.9))
    assert len(grabs) == 3
    fake._last_screen = "prepare"           # 只管选项界面
    Runner._wait_lit(fake, TextBox("确认", 0.88, 0.91, 0.05, 0.03, 0.9))
    assert len(grabs) == 3
