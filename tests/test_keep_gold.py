"""buy、refresh、buy_exp 的保底金币(keep_gold)和买经验到几级(level)。"""

import pytest

from cwagent.brain.screen_agent import Action, ActInput
from tests.test_roll import Shop, executor

LIMITS = {3: 4, 4: 6, 5: 20, 6: 40}


class ExpShop(Shop):
    """再加上买经验:按 F 扣 price 金、加 4 经验,够了就升级。"""

    def __init__(self, rounds, gold, *, level=3, exp=0, price=4):
        super().__init__(rounds, gold)
        self.level, self.exp, self.price, self.presses = level, exp, price, 0

    def key(self, k):
        if k != "f":
            return super().key(k)
        self.presses += 1
        if self.gold < self.price or self.level >= 10:
            return
        self.gold -= self.price
        self.exp += 4
        while self.level in LIMITS and self.exp >= LIMITS[self.level]:
            self.exp -= LIMITS[self.level]
            self.level += 1


def ex_for(shop):
    ex = executor(shop)
    ex._level = lambda: shop.level
    return ex


def test_buy_respects_keep_gold():
    shop = Shop([[("火花", 1), ("景元", 3), None, None, None]], gold=12)
    out = executor(shop).run([Action(type="buy", slot=2, keep_gold=10)], shop.boxes(), [])
    assert out.results == ["买商店第 2 格(保底 10 金)(景元):没买,做完剩 9 金,低于保底 10 金"]
    assert shop.gold == 12 and shop.cards[1] is not None
    out = executor(shop).run([Action(type="buy", slot=2, keep_gold=9)], shop.boxes(), [])
    assert out.results == ["买商店第 2 格(保底 9 金)(景元)"] and shop.gold == 9


def test_refresh_respects_keep_gold():
    shop = Shop([[("火花", 1), None, None, None, None], [("景元", 1), None, None, None, None]], gold=11)
    out = executor(shop).run([Action(type="refresh", keep_gold=10)], shop.boxes(), [])
    assert out.results == ["刷新商店(保底 10 金):没刷新,做完剩 9 金,低于保底 10 金"] and shop.gold == 11
    out = executor(shop).run([Action(type="refresh", keep_gold=9)], shop.boxes(), [])
    assert shop.gold == 9 and shop.cards[0][0] == "景元"


def test_buy_exp_until_level():
    shop = ExpShop([[None] * 5], gold=40, level=4, exp=2)
    out = executor_run(shop, Action(type="buy_exp", level=5))
    # 4→5 还差 4 经验:买 1 次就到
    assert shop.level == 5 and shop.presses == 1 and out.results[0].startswith("买经验到 5 级:买了 1 次,花 4 金,现在 5 级")
    shop = ExpShop([[None] * 5], gold=40, level=5)
    executor_run(shop, Action(type="buy_exp", level=6))
    assert shop.level == 6 and shop.presses == 5 and shop.gold == 20


def test_buy_exp_stops_at_keep_gold_and_learns_the_price():
    shop = ExpShop([[None] * 5], gold=30, level=5, price=3)
    out = executor_run(shop, Action(type="buy_exp", level=6, keep_gold=20))
    # 第一次按常态 4 金估,之后按实际扣的 3 金:30→27→24→21,再买就到 18 < 20
    assert shop.presses == 3 and shop.gold == 21 and shop.level == 5
    assert "再买一次(约 3 金)就低于保底 20 金" in out.results[0] and not out.ready


def test_buy_exp_reports_when_it_cannot_buy():
    shop = ExpShop([[None] * 5], gold=2, level=5)
    out = executor_run(shop, Action(type="buy_exp", level=6))
    assert shop.presses == 1 and "金币没变,没买上" in out.results[0]
    # 有保底时按估的价格先算:不够就不按
    out = executor_run(shop, Action(type="buy_exp", times=3, keep_gold=0))
    assert shop.presses == 1 and "就低于保底 0 金" in out.results[0]


def test_buy_exp_without_new_fields_presses_as_before():
    shop = ExpShop([[None] * 5], gold=40, level=5)
    out = executor_run(shop, Action(type="buy_exp", times=2))
    assert shop.presses == 2 and out.results[0].startswith("买经验 ×2")


def test_times_and_level_are_exclusive():
    with pytest.raises(ValueError, match="只能二选一"):
        ActInput.model_validate({"analysis": "x", "actions": [
            {"type": "buy_exp", "times": 2, "level": 6, "reason": "升级"}]})


def executor_run(shop, action):
    return ex_for(shop).run([action], shop.boxes(), [])
