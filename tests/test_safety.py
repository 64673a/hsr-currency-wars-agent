"""安全闸:抽卡、商城、充值界面,开局后离开对局,都强制停止(issue #5)。"""

import numpy as np
import pytest
from PIL import Image

from cwagent.orchestrator import entry, safety
from cwagent.orchestrator.screens import classify
from cwagent.vision.ocr import TextBox


def words(*items):
    return [TextBox(text, x, y, .05, .02, .9) for text, x, y in items]


PHONE_MENU = words(("跃迁", .78, .35), ("商城", .86, .35), ("无名勋礼", .72, .55), ("星际和平指南", .8, .62))


@pytest.mark.parametrize("text, x, y", [
    ("扫码支付", .5, .3), ("¥68.00 商品:无名客的荣勋", .5, .4), ("无名客的奖章", .6, .4), ("古老梦华", .1, .2),
    ("跃迁×10", .85, .9), ("跃迁 x1", .7, .9), ("无名勋礼", .08, .05), ("商城", .06, .05),
])
def test_store_gacha_and_payment_pages_stop_any_time(text, x, y):
    assert safety.check("other", None, words((text, x, y)), in_run=False)
    assert safety.check("other", None, words((text, x, y)), in_run=True)


@pytest.mark.parametrize("boxes", [
    pytest.param(words(("扫码 支付", .5, .3)), id="payment-space"),
    pytest.param(words(("扫码", .47, .3), ("支付", .53, .3)), id="payment-split"),
    pytest.param(words(("无名客的", .47, .4), ("荣勋", .53, .4)), id="product-split"),
    pytest.param(words(("无名 勋礼", .08, .05)), id="title-space"),
    pytest.param(words(("跃迁", .8, .9), ("×10", .86, .9)), id="warp-split"),
])
def test_forbidden_text_survives_ocr_spacing_and_adjacent_boxes(boxes):
    """模拟同一行的文字被插入空格或拆成相邻框,没有可用的页面模板。"""
    assert safety.check(classify(boxes), None, boxes, in_run=False)


@pytest.mark.parametrize("boxes", [
    pytest.param(words(("立即获取", .7, .85), ("¥68.00", .7, .8)), id="price-and-get"),
    pytest.param(words(("立即获取", .7, .85), ("Y68.00", .7, .8)), id="misread-price-and-get"),
])
def test_purchase_prompt_without_product_name(boxes):
    """模拟缺少商品名和标题的付费提示,含 ¥ 误读成 Y 的情况。只测组合,不要求单凭价格或「支付」停止。"""
    assert safety.check(classify(boxes), None, boxes, in_run=False)


@pytest.mark.parametrize("boxes", [
    pytest.param(words(("立即获取", .7, .85), ("升级后可领取", .7, .5)), id="reward-only"),
    pytest.param(words(("Y68.00", .7, .8)), id="price-only"),
    pytest.param(words(("立即获取", .7, .85), ("￥089", .7, .8)), id="action-value"),
    pytest.param(words(("立即获取", .7, .85), ("¥68.00", .2, .8)), id="different-column"),
    pytest.param(words(("扫码", .47, .3), ("支付", .53, .4)), id="different-row"),
    pytest.param(words(("扫码", .25, .3), ("支付", .75, .3)), id="far-apart"),
    pytest.param(words(("星穹列车，跃迁！", .5, .5)), id="rail-shop"),
    pytest.param(words(("入画奇航", .82, .38), ("前往参与", .78, .81)), id="no-guide-tab"),
    pytest.param(PHONE_MENU[-2:], id="too-few-entries"),
])
def test_ambiguous_text_does_not_stop(boxes):
    """普通领取文案、零散金额和不相邻的文字都不足以判定付费或离开对局。"""
    assert safety.check(classify(boxes), None, boxes, in_run=True) is None


def test_guide_text_used_by_navigation_also_identifies_leaving_run(monkeypatch):
    """同一组文字已经足以让开局导航点「前往参与」。开局后即使没命中模板,也应认出回到了指南。"""
    image = Image.new("RGB", (1920, 1080))
    monkeypatch.setattr(entry, "targets", lambda _: {})
    monkeypatch.setattr(safety, "_pages", lambda _: [])
    boxes = words(("旷宇纷争", .2, .1), ("入画奇航", .82, .38), ("前往参与", .78, .81))
    screen = classify(boxes)
    assert safety.check(screen, image, boxes, in_run=False) is None
    action, = entry.EntryNavigator().plan(screen, image, boxes, in_run=False)
    assert (action.type, action.x, action.y) == ("click", .78, .81)
    assert safety.check(screen, image, boxes, in_run=True)


def test_phone_menu_without_template_is_outside_only_after_start(monkeypatch):
    image = Image.new("RGB", (1920, 1080))
    monkeypatch.setattr(entry, "targets", lambda _: {})
    monkeypatch.setattr(safety, "_pages", lambda _: [])
    screen = classify(PHONE_MENU)
    assert safety.check(screen, image, PHONE_MENU, in_run=False) is None
    assert safety.check(screen, image, PHONE_MENU, in_run=True)


def test_phone_menu_entries_and_currency_wars_texts_do_not_stop():
    # 手机菜单里的入口文字(开局导航要经过手机菜单)不在左上角
    assert safety.forbidden("other", None, PHONE_MENU) is None
    # 战斗左侧行动值条的沙漏图标常被读成「¥」;投资策略说明里有「支付」
    assert safety.check("battle", None, words(("￥089", .061, .716)), in_run=True) is None
    assert safety.check("strategy_choice", None, words(("支付10金币,获得1件装备", .5, .5)), in_run=True) is None


@pytest.mark.parametrize("screen", ["home", "mode_select", "mode_resume", "difficulty"])
def test_currency_wars_menus_mean_left_run_only_after_start(screen):
    assert safety.check(screen, None, [], in_run=False) is None
    assert "离开了对局" in safety.check(screen, None, [], in_run=True)


def test_world_template_means_left_run(monkeypatch):
    image = Image.new("RGB", (1920, 1080))
    monkeypatch.setattr(safety, "_pages", lambda _: [])
    monkeypatch.setattr(entry, "targets", lambda _: {"world": (.03, .04)})
    assert safety.check("other", image, [], in_run=False) is None
    assert "大世界" in safety.check("other", image, [], in_run=True)
    # 位置不对的命中不算(对局里的其他界面)
    monkeypatch.setattr(entry, "targets", lambda _: {"world": (.5, .5), "phone_guide": (.2, .2)})
    assert safety.check("other", image, [], in_run=True) is None
    # 货币战争自己的界面不比模板
    monkeypatch.setattr(entry, "targets", lambda _: pytest.fail("已认出的界面不应比模板"))
    assert safety.check("prepare", image, [], in_run=True) is None


def test_warp_and_pass_templates_match_on_the_full_canvas():
    rng = np.random.default_rng(5)
    for name in ("warp", "pass_reward", "pass_mission"):
        canvas = rng.integers(20, 80, (1080, 1920, 3), dtype=np.uint8)
        template = safety.templates()[name]
        h, w = template.shape[:2]
        canvas[30:30 + h, 40:40 + w] = template
        image = Image.fromarray(canvas[:, :, ::-1])
        assert safety.forbidden("other", image, []) == f"{safety.PAGES[name]}界面"
        assert safety.forbidden("prepare", image, []) is None


def test_runner_stops_without_touching_the_game(tmp_path, monkeypatch):
    from cwagent.capture import Frame
    from cwagent.orchestrator.loop import Runner, Trace

    class Device:
        def __init__(self):
            self.actions = []

        def grab(self):
            return Frame(image=Image.new("RGB", (192, 108)), timestamp=0.0)

        def click(self, *a, **kw):
            self.actions.append(("click", a))

        def key(self, *a):
            self.actions.append(("key", a))

    class Brain:
        def opening(self, *a, **kw):
            pytest.fail("安全停止前不应交给模型")

    device = Device()
    page = words(("扫码支付", .5, .3), ("¥68.00", .5, .4), ("商品:无名客的荣勋", .5, .45))
    r = Runner(device, Brain(), Trace(tmp_path / "run"), ocr=lambda image, region=None: page,
               log=lambda _: None, settle=False)
    r.in_run = True
    assert r.step(1) == "pause"
    assert device.actions == []
    assert "支付界面" in (tmp_path / "run" / "meta.json").read_text(encoding="utf-8")
