"""安全闸:抽卡、商城、充值界面,开局后离开对局,都强制停止(issue #5)。"""

import numpy as np
import pytest
from PIL import Image

from cwagent.orchestrator import entry, safety
from cwagent.vision.ocr import TextBox


def words(*items):
    return [TextBox(text, x, y, .05, .02, .9) for text, x, y in items]


@pytest.mark.parametrize("text, x, y", [
    ("扫码支付", .5, .3), ("¥68.00 商品:无名客的荣勋", .5, .4), ("无名客的奖章", .6, .4), ("古老梦华", .1, .2),
    ("跃迁×10", .85, .9), ("跃迁 x1", .7, .9), ("无名勋礼", .08, .05), ("商城", .06, .05),
])
def test_store_gacha_and_payment_pages_stop_any_time(text, x, y):
    assert safety.check("other", None, words((text, x, y)), in_run=False)
    assert safety.check("other", None, words((text, x, y)), in_run=True)


def test_phone_menu_entries_and_currency_wars_texts_do_not_stop():
    # 手机菜单里的入口文字(开局导航要经过手机菜单)不在左上角
    menu = words(("跃迁", .78, .35), ("商城", .86, .35), ("无名勋礼", .72, .55), ("星际和平指南", .8, .62))
    assert safety.forbidden("other", None, menu) is None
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
