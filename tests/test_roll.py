"""roll(D 牌):程序自己反复买目标、刷新,到条件才停(维护者 2026-11-18 要求)。"""

import pytest
from PIL import Image

from cwagent.brain.screen_agent import Action
from cwagent.capture import Frame
from cwagent.orchestrator.prepare import BUY_LAND_WAIT, POLL, STAR_UP_WAIT, PrepareExecutor, _triggers_star_up
from cwagent.vision.board import SHOP_NAME_Y, SHOP_X, Slot
from cwagent.vision.ocr import TextBox

COSTS = {"那刻夏": {1}, "火花": {1}, "流萤": {2}, "黄泉": {4}, "景元": {1}}


class Shop:
    """假游戏:商店按刷新轮次给出 5 张卡;点卡买(金币够、备战席有空位),点刷新换下一轮(2 金币)。"""

    def __init__(self, rounds, gold, bench_free=9):
        self.rounds, self.i, self.gold, self.bench_free = rounds, 0, gold, bench_free
        self.cards = list(rounds[0])
        self.clicks = 0

    def click(self, x, y, button="left"):
        self.clicks += 1
        if abs(y - 0.15) < 0.02:
            slot = min(range(5), key=lambda k: abs(SHOP_X[k] - x))
            card = self.cards[slot]
            if card and self.gold >= card[1] and self.bench_free:
                self.gold -= card[1]
                self.bench_free -= 1
                self.cards[slot] = None
        elif abs(x - 0.842) < 0.03 and abs(y - 0.451) < 0.03 and self.gold >= 2:
            self.gold -= 2
            self.i = min(self.i + 1, len(self.rounds) - 1)
            self.cards = list(self.rounds[self.i])

    def key(self, k):
        if k == "d":
            self.click(0.842, 0.451)

    def grab(self):
        return Frame(image=Image.new("RGB", (8, 8)), timestamp=0)

    def boxes(self, image=None):
        out = [TextBox("收起", 0.845, 0.909, 0.04, 0.03, 0.9), TextBox("刷新", 0.842, 0.451, 0.04, 0.03, 0.9),
               TextBox("2", 0.852, 0.492, 0.01, 0.03, 0.9)]
        y = (SHOP_NAME_Y[0] + SHOP_NAME_Y[1]) / 2
        for k, card in enumerate(self.cards):
            if card:
                out += [TextBox(card[0], SHOP_X[k] - 0.02, y, 0.05, 0.03, 0.9),
                        TextBox(str(card[1]), SHOP_X[k] + 0.05, y, 0.01, 0.03, 0.9)]
        return out


def executor(shop):
    ex = PrepareExecutor(shop, shop.boxes, raw=lambda a, b: "", sleep=lambda s: None)
    ex.roster = lambda: COSTS
    ex._gold = lambda: shop.gold
    return ex


def run(shop, board=None, **roll):
    ex = executor(shop)
    out = ex.run([Action(type="roll", **roll), Action(type="ready")], shop.boxes(), board or [])
    assert out.observe and not out.ready and len(out.results) == 1     # roll 之后这一轮的其他操作不做
    return out.results[0]


def test_roll_until_target_found():
    rounds = [[("火花", 1), ("景元", 1), None, None, None],
              [("景元", 1), None, ("流萤", 2), None, None],
              [("那刻夏", 1), ("那刻夏", 1), ("火花", 1), None, None]]
    shop = Shop(rounds, gold=30)
    text = run(shop, targets=[{"name": "那刻夏"}])
    assert "刷新 2 次" in text and "买到 那刻夏×1" in text and "目标达成" in text and shop.gold == 30 - 4 - 1


def test_roll_to_two_stars_counts_owned_copies():
    """场上已有 1 张、备战席 1 张,凑 2 星只差 1 张;第三轮那两张都不多买。"""
    board = [Slot("front", 0, 0.4, 0.4, name="那刻夏", score=0.9, stars=1),
             Slot("bench", 0, 0.2, 0.8, name="那刻夏", score=0.9, stars=1)]
    rounds = [[("火花", 1), None, None, None, None], [("那刻夏", 1), ("那刻夏", 1), None, None, None]]
    shop = Shop(rounds, gold=20)
    text = run(shop, board, targets=[{"name": "那刻夏", "stars": 2}])
    assert "买到 那刻夏×1" in text and "目标达成" in text and "那刻夏 现有一星的量 3 张" in text


def test_roll_stops_at_refresh_limit_and_keeps_gold():
    rounds = [[("火花", 1), None, None, None, None]] * 30
    shop = Shop(rounds, gold=40)
    text = run(shop, targets=[{"name": "黄泉"}], max_refresh=5)
    assert "刷新 5 次" in text and "上限" in text and shop.gold == 30
    shop = Shop(rounds, gold=40)
    text = run(shop, targets=[{"name": "黄泉"}], keep_gold=33, max_refresh=20)
    assert "刷新 3 次" in text and "低于保底 33 金" in text and shop.gold == 34


def test_roll_any_and_full_bench():
    rounds = [[None, None, None, None, None], [("流萤", 2), ("景元", 1), None, None, None]]
    shop = Shop(rounds, gold=20)
    text = run(shop, targets=[{"name": "景元"}, {"name": "黄泉"}], until="any")
    assert "买到 景元×1" in text and "目标达成" in text
    shop = Shop(rounds, gold=20, bench_free=0)
    text = run(shop, targets=[{"name": "景元"}])
    assert "买不进" in text and "没买到目标" in text


def test_roll_needs_targets():
    import pytest

    with pytest.raises(ValueError):
        Action(type="roll", targets=[])
    with pytest.raises(ValueError):                     # 0 是不按费用停,单独填它就没有要找的
        Action(type="roll", stop_min_cost=0)
    assert Action(type="roll", stop_min_cost=4).stop_min_cost == 4


def test_roll_target_names_matched_to_known_roles():
    """模型写错字(2026-11-20 写成「刻律德拉」)时按最像的角色找并说明;对不上任何角色的不找。"""
    rounds = [[("那刻夏", 1), None, None, None, None]]
    shop = Shop(rounds, gold=10)
    text = run(shop, targets=[{"name": "那刻下"}, {"name": "张三"}])
    assert "没有叫「那刻下」的角色,按「那刻夏」找" in text and "没有叫「张三」的角色,不找" in text
    assert "买到 那刻夏×1" in text and "目标达成" in text
    shop = Shop(rounds, gold=10)
    text = run(shop, targets=[{"name": "张三"}])
    assert text.endswith("没有可找的目标") and shop.clicks == 0


class FoldedShop(Shop):
    """商店其实已经收起(前面装备、合成时被收的),模型决策时那一帧还是展开的。"""

    def __init__(self, rounds, gold):
        super().__init__(rounds, gold)
        self.open = False

    def click(self, x, y, button="left"):
        if abs(x - 0.845) < 0.02 and abs(y - 0.909) < 0.02:
            self.open = not self.open
            return
        if self.open:
            super().click(x, y, button)

    def boxes(self, image=None):
        return super().boxes() if self.open else [TextBox("商店", 0.845, 0.909, 0.04, 0.03, 0.9)]


def test_roll_reads_the_shop_state_from_a_fresh_frame():
    """2026-11-20 那局装备、合成之后 roll 拿着决策时的画面,以为商店开着直接按 D,一次没刷就停了。"""
    rounds = [[("火花", 1), None, None, None, None], [("那刻夏", 1), None, None, None, None]]
    shop = FoldedShop(rounds, gold=10)
    stale = Shop(rounds, gold=10).boxes()            # 展开态的旧画面
    out = executor(shop).run([Action(type="roll", targets=[{"name": "那刻夏"}])], stale, [])
    assert shop.open and "买到 那刻夏×1" in out.results[0] and "刷新 1 次" in out.results[0]


def test_triggers_star_up_rules():
    assert not _triggers_star_up(0, 1) and not _triggers_star_up(1, 1)
    assert _triggers_star_up(2, 1) and _triggers_star_up(5, 1) and _triggers_star_up(8, 1)
    assert not _triggers_star_up(3, 1) and not _triggers_star_up(4, 1)
    # 商店直接刷出的二星卡(一次 +3)本身就是 2 星,只有凑够 9 张合三星时才触发合成动画
    assert not _triggers_star_up(0, 3) and not _triggers_star_up(2, 3) and not _triggers_star_up(3, 3)
    assert _triggers_star_up(6, 3) and _triggers_star_up(8, 3)


def test_roll_waits_for_star_up_or_landing_animation():
    """2026-12-06 那局 2-2、3-2、3-4 三次 roll 凑满 3 张立刻结束,截到升星金光逼出 recheck。"""
    now = [0.0]
    slept = []

    def fake_sleep(s):
        slept.append(s)
        now[0] += s

    # 1) 买第 3 张触发 2 星合成并立刻停下 → 补等 STAR_UP_WAIT
    board = [Slot("front", 0, 0.4, 0.4, name="那刻夏", score=0.9, stars=1),
             Slot("bench", 0, 0.2, 0.8, name="那刻夏", score=0.9, stars=1)]
    shop = Shop([[("那刻夏", 1), None, None, None, None]], gold=20)
    ex = executor(shop)
    ex.sleep, ex.clock = fake_sleep, lambda: now[0]
    ex.run([Action(type="roll", targets=[{"name": "那刻夏", "stars": 2}])], shop.boxes(), board)
    assert slept[-1] == pytest.approx(STAR_UP_WAIT)

    # 2) 只买 1 张 1 星并立刻停下 → 只等落位 BUY_LAND_WAIT
    slept.clear()
    shop = Shop([[("那刻夏", 1), None, None, None, None]], gold=20)
    ex = executor(shop)
    ex.sleep, ex.clock = fake_sleep, lambda: now[0]
    ex.run([Action(type="roll", targets=[{"name": "那刻夏"}])], shop.boxes(), [])
    assert slept[-1] == pytest.approx(BUY_LAND_WAIT)

    # 3) 一直没买到(到刷新上限) → 不多等
    slept.clear()
    shop = Shop([[("火花", 1), None, None, None, None]] * 4, gold=20)
    ex = executor(shop)
    ex.sleep, ex.clock = fake_sleep, lambda: now[0]
    ex.run([Action(type="roll", targets=[{"name": "黄泉"}], max_refresh=2)], shop.boxes(), [])
    assert all(s == POLL for s in slept)

    # 4) 第 1 轮触发升星后,后面又继续刷新耗时超过 STAR_UP_WAIT → 收尾不再重复睡
    slept.clear()

    class SlowRefreshShop(Shop):
        def click(self, x, y, button="left"):
            before = self.i
            super().click(x, y, button)
            if self.i != before:
                now[0] += STAR_UP_WAIT + 0.5

    shop = SlowRefreshShop([[("那刻夏", 1), None, None, None, None], [("火花", 1), None, None, None, None]], gold=20)
    ex = executor(shop)
    ex.sleep, ex.clock = fake_sleep, lambda: now[0]
    ex.run([Action(type="roll", targets=[{"name": "那刻夏", "stars": 2}, {"name": "黄泉"}],
                   until="all", max_refresh=1)], shop.boxes(), board)
    assert all(s == POLL for s in slept)


def test_roll_does_not_estimate_odds_before_refreshing():
    """开刷前不按固定概率表拦(维护者 2026-12-06):环境、策略会改商店概率,刷不刷得出由模型自己判断。
    6 级找 5 费也照刷,当前商店里已有的目标照样先买。"""
    costs = {**COSTS, "克拉拉": {5}}
    shop = Shop([[("火花", 1), None, None, None, None]] * 3, gold=30)
    ex = executor(shop)
    ex.roster = lambda: costs
    ex.level = 6
    res = ex.run([Action(type="roll", targets=[{"name": "克拉拉"}], max_refresh=2)], shop.boxes(), []).results[0]
    assert "刷新 2 次" in res and "刷新到了 2 次的上限" in res and shop.gold == 26


def test_roll_smart_brakes_and_no_loop_on_current_shop():
    """刷中智能刹车:只在刷新后的新商店生效;7 级及以下 4 费+停、8 级 5 费停、9 级起不按费用停;
    差 1 张升星、攻略缺卡停;stop_min_cost 改费用、填 0 不按费用停;只填 stop_min_cost 刷到这个费用;修间隔号。"""
    costs = {
        "火花": {1}, "那刻夏": {1}, "云璃": {2}, "椒丘": {3},
        "寒鸦": {4}, "千冶·刃": {4}, "卡芙卡": {5},
    }

    def make(rounds, *, gold=30, level=7, guide=()):
        shop = Shop(rounds, gold=gold)
        ex = executor(shop)
        ex.roster = lambda: costs
        ex.guide_roles = lambda: set(guide)
        ex.level = level
        return shop, ex

    # 1) 7 级:当前商店已有 4 费寒鸦不触发刹车(防死循环),刷出第 2 轮的 4 费千冶•刃(间隔号不同)才停
    shop, ex = make([[("寒鸦", 4), None, None, None, None],
                     [("椒丘", 3), ("千冶•刃", 4), None, None, None]], level=7)
    r1 = ex.run([Action(type="roll", targets=[{"name": "那刻夏"}], max_refresh=5)], shop.boxes(), []).results[0]
    assert "刷新 1 次" in r1 and "千冶•刃(4费)" in r1 and "停下来给你看" in r1

    # 2) 8 级:4 费寒鸦不停,刷到 5 费卡芙卡才停
    shop, ex = make([[("火花", 1), None, None, None, None],
                     [("寒鸦", 4), None, None, None, None],
                     [("卡芙卡", 5), None, None, None, None]], level=8)
    r2 = ex.run([Action(type="roll", targets=[{"name": "那刻夏"}], max_refresh=5)], shop.boxes(), []).results[0]
    assert "刷新 2 次" in r2 and "卡芙卡(5费)" in r2 and "寒鸦" not in r2

    # 3) 8 级手动指定 stop_min_cost=4:4 费也停
    shop, ex = make([[("火花", 1), None, None, None, None],
                     [("寒鸦", 4), None, None, None, None]], level=8)
    r3 = ex.run([Action(type="roll", targets=[{"name": "那刻夏"}], stop_min_cost=4, max_refresh=5)],
                shop.boxes(), []).results[0]
    assert "刷新 1 次" in r3 and "寒鸦(4费)" in r3

    # 4) 差 1 张升星 + 攻略最终阵容缺卡
    board = [Slot("front", 0, 0.4, 0.4, name="云璃", score=0.9, stars=1),
             Slot("bench", 0, 0.2, 0.8, name="云璃", score=0.9, stars=1)]
    shop, ex = make([[("火花", 1), None, None, None, None],
                     [("云璃", 2), ("椒丘", 3), None, None, None]], level=8, guide={"椒丘"})
    r4 = ex.run([Action(type="roll", targets=[{"name": "那刻夏"}], max_refresh=5)], shop.boxes(), board).results[0]
    assert "云璃(再买1张升2星)" in r4 and "椒丘(攻略最终阵容缺卡)" in r4

    # 5) 只填 stop_min_cost(不填 targets):刷到 4 费才停,不买
    shop, ex = make([[("火花", 1), None, None, None, None],
                     [("椒丘", 3), None, None, None, None],
                     [("千冶•刃", 4), None, None, None, None]], level=8)
    r5 = ex.run([Action(type="roll", stop_min_cost=4, max_refresh=5)], shop.boxes(), []).results[0]
    assert "刷新 2 次" in r5 and "千冶•刃(4费)" in r5 and "没买到目标" in r5 and shop.gold == 26

    # 6) 间隔号归一化:目标写「千冶·刃」能直接买到商店的「千冶•刃」
    shop, ex = make([[("千冶•刃", 4), None, None, None, None]], level=8)
    r6 = ex.run([Action(type="roll", targets=[{"name": "千冶·刃"}], max_refresh=3)], shop.boxes(), []).results[0]
    assert "买到 千冶" in r6 and "目标达成" in r6

    # 7) 9 级起默认不按费用停:5 费卡芙卡刷出来也接着刷,直到目标
    shop, ex = make([[("火花", 1), None, None, None, None],
                     [("卡芙卡", 5), ("寒鸦", 4), None, None, None],
                     [("那刻夏", 1), None, None, None, None]], level=9)
    r7 = ex.run([Action(type="roll", targets=[{"name": "那刻夏"}], max_refresh=5)], shop.boxes(), []).results[0]
    assert "刷新 2 次" in r7 and "目标达成" in r7 and "卡芙卡" not in r7
    # 9 级手动指定 stop_min_cost 照样停
    shop, ex = make([[("火花", 1), None, None, None, None],
                     [("卡芙卡", 5), None, None, None, None]], level=9)
    r7b = ex.run([Action(type="roll", targets=[{"name": "那刻夏"}], stop_min_cost=5, max_refresh=5)],
                 shop.boxes(), []).results[0]
    assert "刷新 1 次" in r7b and "卡芙卡(5费)" in r7b

    # 8) stop_min_cost=0:7 级 4 费、5 费都不停;差 1 张升星、攻略缺卡照样停
    shop, ex = make([[("火花", 1), None, None, None, None],
                     [("寒鸦", 4), ("卡芙卡", 5), None, None, None],
                     [("云璃", 2), ("椒丘", 3), None, None, None]], level=7, guide={"椒丘"})
    r8 = ex.run([Action(type="roll", targets=[{"name": "那刻夏"}], stop_min_cost=0, max_refresh=5)],
                shop.boxes(), board).results[0]
    assert "不按费用停" in r8 and "刷新 2 次" in r8 and "云璃(再买1张升2星)" in r8 and "椒丘(攻略最终阵容缺卡)" in r8
    assert "寒鸦" not in r8 and "卡芙卡" not in r8


def test_roll_reads_each_shop_once():
    """刹车用这一轮开头读到的商店,不为它再读一遍(名字认不出、价格漏检时重读要 OCR)。"""
    shop = Shop([[("火花", 1), None, None, None, None],
                 [("景元", 1), None, None, None, None],
                 [("那刻夏", 1), None, None, None, None]], gold=30)
    ex = executor(shop)
    ex.level = 8
    reads = []
    real = ex._shop_cards
    ex._shop_cards = lambda boxes: reads.append(1) or real(boxes)
    res = ex.run([Action(type="roll", targets=[{"name": "那刻夏"}], max_refresh=5)], shop.boxes(), []).results[0]
    assert "刷新 2 次" in res and "目标达成" in res and len(reads) == 3


def test_roll_ignores_one_misread_folded_glance():
    """刷新后有一眼把右下角读成「商店」(升星动画等),商店其实开着:不能当成收起而停下、少报一次刷新。"""

    class Flicker(Shop):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            self.flicker = False

        def click(self, x, y, button="left"):
            before = self.i
            super().click(x, y, button)
            self.flicker = self.flicker or self.i != before

        def boxes(self, image=None):
            if self.flicker:
                self.flicker = False
                return [TextBox("商店", 0.845, 0.909, 0.04, 0.03, 0.9)]
            return super().boxes(image)

    rounds = [[("火花", 1), None, None, None, None]] * 4 + [[("那刻夏", 1), None, None, None, None]]
    shop = Flicker(rounds, gold=40)
    text = run(shop, targets=[{"name": "那刻夏"}])
    assert "刷新 4 次" in text and "买到 那刻夏×1" in text and "目标达成" in text
