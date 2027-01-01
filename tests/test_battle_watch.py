from functools import partial

import numpy as np
import pytest
from PIL import Image, ImageDraw

from cwagent.capture import Frame
from cwagent.orchestrator import battle_watch as bw
from cwagent.orchestrator import loop
from cwagent.vision import battle
from cwagent.vision.ocr import TextBox


def _frame(banner: bool, hp_bar: bool = True) -> Image.Image:
    """深紫底;首领血条掉血的橙色段(9 行,不该当成横幅);阵亡横幅在 (681~1259, 187~236)。"""
    a = np.zeros((1080, 1920, 3), np.uint8)
    a[:] = (66, 61, 114)
    if hp_bar:
        a[130:139, 300:1700] = (200, 95, 80)
    if banner:
        a[187:236, 681:1259] = (184, 89, 87)
        for x in range(760, 1180, 6):              # 白字:笔画只占一行的一半左右
            a[203:220, x:x + 3] = (248, 236, 223)
    return Image.fromarray(a)


def test_banner_rows():
    assert bw.banner_rows(_frame(False)) is None            # 只有血条那一条
    top, bottom = bw.banner_rows(_frame(True))
    assert abs(top - 187) <= 2 and abs(bottom - 236) <= 2
    half = _frame(True).resize((960, 540))                  # 分辨率不同也按比例找
    top, bottom = bw.banner_rows(half)
    assert abs(top - 93) <= 2 and abs(bottom - 118) <= 2


class _Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += max(s, 0.25)


def test_watcher_counts_deaths_and_events(monkeypatch):
    clock = _Clock()

    def scene(t):
        """(阵亡横幅文字, 行动值, 行动值条目在不在)。"""
        if t >= 6:
            return None, None, False
        banner = None
        if 2.0 <= t < 3.0:
            banner = "受到致命攻击，战斗倒计时减少！"         # 停留约 1 秒,连续几帧都看得到,只算一次
        elif 3.5 <= t < 4.0:
            banner = "onxn819超击破"                         # 伤害数字、特效字凑出的碎字,不算敌方提示
        elif 4.0 <= t < 4.6:
            banner = "守护者之影的责罚降临了！"
        av = 300 - int(t * 5) - (35 if t >= 2.0 else 0)
        return banner, av, True

    class Frame:
        def __init__(self, t):
            self.image = scene(t)

    class Device:
        def grab(self):
            return Frame(clock.t)

    monkeypatch.setattr(bw, "banner_rows", lambda im: (187, 236) if im[0] else None)
    monkeypatch.setattr(bw, "banner_text", lambda im, ocr, rows: im[0])
    monkeypatch.setattr(bw, "read_action_value", lambda im, ocr: im[1])
    monkeypatch.setattr(bw, "has_marker", lambda im: im[2])
    monkeypatch.setattr(bw, "read_progress", lambda boxes: None)
    monkeypatch.setattr(bw, "auto_off", lambda im: False)
    screens = []

    def classify(im):
        screens.append(clock.t)
        return "battle" if im[2] else "battle_end"

    watcher = bw.BattleWatcher(Device(), lambda im, region=None: [], classify=classify, log=lambda m: None,
                               clock=clock, sleep=clock.sleep)
    rep = watcher.run()
    assert len(rep.deaths) == 1
    death = rep.deaths[0]
    # 阵亡前最后一次读数在第 1 秒;阵亡后 0.6 秒补读一次(第 2.75 秒那一帧)
    assert death["t"] == 2.0 and death["av"] == 295 and death["after"] == 300 - int(2.75 * 5) - 35
    assert rep.events == ["守护者之影的责罚降临了！"]
    assert rep.end == "screen=battle_end"
    assert 8.0 <= rep.seconds <= 9.0              # 条目消失 2.5 秒后整屏核对
    assert len(screens) <= 3                       # 整屏识别很少(每 8 秒一次 + 结束时)
    text = rep.text()
    assert "阵亡 1 次" in text and "横幅" not in text and "用时" not in text
    assert "守护者之影" not in text and rep.as_dict()["events"] == ["守护者之影的责罚降临了！"]   # 提示不发给模型,记录里留着


def test_watcher_stops():
    class Device:
        def grab(self):
            raise AssertionError("停了就不该再截图")

    rep = bw.BattleWatcher(Device(), lambda im, region=None: [], classify=lambda im: "battle",
                           stop=lambda: True).run()
    assert rep.end == "stopped"


def test_av_jumps_are_not_deaths():
    """阵亡只认横幅(维护者 2026-11-16「别猜」):行动值跳变多半是误读,不再按阵亡算,也不在文字里提。"""
    rep = bw.BattleReport()
    rep.samples = [(0.0, 145, None), (1.0, 105, None), (2.0, 88, None), (3.0, 101, None), (4.0, 55, None)]
    rep.curve = [(a, None) for _, a, _ in rep.samples]
    text = rep.text()
    assert "无阵亡" in text and "骤降" not in text and "按阵亡算" not in text
    rep.deaths = [{"t": 1.0, "av": 145, "after": 105}]
    assert "阵亡 1 次" in rep.text()     # 只写次数(维护者 2026-12-06),时刻和行动值变化留在 as_dict


def test_watcher_turns_on_auto_battle_like_m7a(monkeypatch):
    """游戏没开自动战斗时角色不动(issue #6):连续两次看到「没开自动」才点右上角按钮,一场最多 2 次、间隔至少 12 秒;
    奖励节点没有行动值条目也照样点。"""
    clock = _Clock()
    clicks = []
    turned_on = {"at": None}

    class Device:
        def grab(self):
            return type("F", (), {"image": clock.t})()

        def click(self, x, y, **kw):
            clicks.append((clock.t, round(x, 3), round(y, 3)))

    def off(t):
        if t >= 40:
            return False
        if turned_on["at"] is None and len(clicks) >= 2:
            turned_on["at"] = t
        return turned_on["at"] is None   # 第二次点了之后才开上

    monkeypatch.setattr(bw, "auto_off", off)
    monkeypatch.setattr(bw, "banner_rows", lambda im: None)
    monkeypatch.setattr(bw, "read_action_value", lambda im, ocr: None)
    monkeypatch.setattr(bw, "has_marker", lambda im: False)            # 奖励节点:没有行动值条目
    monkeypatch.setattr(bw, "read_progress", lambda boxes: None)
    watcher = bw.BattleWatcher(Device(), lambda im, region=None: [],
                               classify=lambda t: "battle" if t < 45 else "node_result",
                               log=lambda m: None, clock=clock, sleep=clock.sleep)
    rep = watcher.run()
    assert [(x, y) for _, x, y in clicks] == [(0.919, 0.043)] * 2
    assert clicks[0][0] >= 1.0 and clicks[1][0] - clicks[0][0] >= bw.AUTO_RETRY
    assert rep.auto_clicks == 2 and rep.as_dict()["auto_clicks"] == 2


def test_auto_off_hint_template_matches_bottom_left_only():
    from pathlib import Path

    rng = np.random.default_rng(3)
    canvas = rng.integers(20, 80, (1080, 1920, 3), dtype=np.uint8)
    assert not battle.auto_off(Image.fromarray(canvas))
    template = battle._not_auto()
    h, w = template.shape[:2]
    hinted = canvas.copy()
    hinted[960:960 + h, 60:60 + w] = template[:, :, ::-1]
    assert battle.auto_off(Image.fromarray(hinted))
    elsewhere = canvas.copy()
    elsewhere[500:500 + h, 900:900 + w] = template[:, :, ::-1]
    assert not battle.auto_off(Image.fromarray(elsewhere))
    for name in ("deployed-9-9.jpg", "bench-full-warning.jpg", "turbulence-a.jpg"):
        assert not battle.auto_off(Image.open(Path(__file__).parent / "fixtures" / "board" / name))


class _BattleScene:
    """按时间显示左下角的真实提示模板,只记录点击,不自动让提示消失。"""

    def __init__(self, hint):
        self.clock = _Clock()
        self.hint = hint
        self.clicks = []
        self.blank = Image.new("RGB", (1920, 1080), (66, 61, 114))
        self.hinted = self.blank.copy()
        self.hinted.paste(Image.open(battle.NOT_AUTO).convert("RGB"), (60, 960))

    def grab(self):
        return Frame(image=self.hinted if self.hint(self.clock()) else self.blank, timestamp=self.clock())

    def click(self, x, y, **kw):
        assert (x, y) == bw.AUTO_TOGGLE
        self.clicks.append(self.clock())

    def watch(self, end, *, paused=lambda: False):
        return bw.BattleWatcher(self, lambda im, region=None: [], log=lambda _: None,
                                classify=lambda im: "battle" if self.clock() < end else "node_result",
                                clock=self.clock, sleep=self.clock.sleep, paused=paused).run()

    def runner(self, tmp_path, monkeypatch, ocr):
        watcher = partial(bw.BattleWatcher, clock=self.clock, sleep=self.clock.sleep)
        monkeypatch.setattr(loop, "BattleWatcher", watcher)
        monkeypatch.setattr(loop.time, "sleep", lambda _: None)
        return loop.Runner(self, object(), loop.Trace(tmp_path), ocr=ocr, settle=False)


@pytest.mark.parametrize("marker", [False, True], ids=["reward", "summons"])
def test_auto_hint_reaches_watcher_when_ocr_only_reads_node(tmp_path, monkeypatch, marker):
    """奖励节点没有行动值条。多召唤物时模拟条目被挤到 0.717,图标仍在但数字看不清。"""
    game = _BattleScene(lambda t: t < 3)
    if marker:
        for image in (game.blank, game.hinted):
            ImageDraw.Draw(image).regular_polygon((35, 774, 11), 6, fill=(255, 200, 40))
    node = TextBox("1-1", 0.36, 0.03, 0.05, 0.02, 0.9)
    result = TextBox("点击空白加速", 0.5, 0.83, 0.12, 0.02, 0.9)
    runner = game.runner(tmp_path, monkeypatch, lambda im, region=None: [node] if game.clock() < 3 else [result])
    runner.in_run = True
    runner._ready_at = loop.time.monotonic()
    assert battle.auto_off(game.hinted) and battle.has_marker(game.hinted) == marker
    assert battle.read_action_value(game.hinted, runner.ocr) is None
    assert runner.screen_of(game.blank, [node]) == "other"
    assert runner.step(1) == "battle"
    assert len(game.clicks) == 1


@pytest.mark.parametrize("size", [(1366, 768), (1280, 720), (2560, 1440)])
def test_auto_hint_survives_resizing(size):
    """缩放后,左下角的提示仍在原来的相对位置。"""
    game = _BattleScene(lambda t: True)
    assert battle.auto_off(game.hinted.resize(size))
    assert not battle.auto_off(game.blank.resize(size))


def test_auto_hint_disappears_during_screen_check():
    """整屏识别期间已经开上自动,不能再点一次把它关掉。"""
    game = _BattleScene(lambda t: t < 1.5)

    def classify(image):
        game.clock.sleep(0.5)
        return "battle" if game.clock() < 3 else "node_result"

    bw.BattleWatcher(game, lambda im, region=None: [], classify=classify,
                     clock=game.clock, sleep=game.clock.sleep).run()
    assert game.clicks == []


def test_auto_hint_transition_after_classification_does_not_click_result():
    """旧帧还是战斗,临点的新帧已经是结算页时不得点击切换按钮。"""
    # 让提示在 t=1、t=2 两次采样都出现,第二次采样触发整屏识别。
    # 识别旧帧需要一小段时间,这段时间里画面切到结算页,所以临点复核拿到的
    # 新帧不能再点击。t=0 的提示不能参与连续计数,否则会在过渡前正常点一次。
    game = _BattleScene(lambda t: 1 <= t < 2.1)
    calls = 0

    def classify(image):
        nonlocal calls
        calls += 1
        if calls == 1:
            # 第一次识别针对 t=2 的旧帧,执行期间已经跨过结算转场。
            game.clock.sleep(0.2)
            return "battle"
        return "node_result" if game.clock() >= 2.1 else "battle"

    bw.BattleWatcher(game, lambda im, region=None: [], classify=classify,
                     clock=game.clock, sleep=game.clock.sleep).run()
    assert game.clicks == []


def test_resume_requires_fresh_auto_hint_confirmations():
    """暂停期间提示已经消失,恢复后只闪了一次,不能和暂停前那一眼凑成连续两次。"""
    game = _BattleScene(lambda t: t < 0.5 or 4 <= t < 4.5)
    game.watch(end=7, paused=lambda: 0.5 <= game.clock() < 4)
    assert game.clicks == []


@pytest.mark.parametrize("end", [1, 5])
def test_no_auto_click_when_second_hint_is_on_result_screen(end):
    """模拟切换时残留或误检的提示。第二次命中的同一帧已能认出结算页。"""
    game = _BattleScene(lambda t: end - 1 <= t < end + 0.5)
    report = game.watch(end=end)
    assert report.end == "screen=node_result"
    assert game.clicks == []


def test_retry_interval_starts_at_actual_click(monkeypatch):
    """第一次点击前多花半秒取图。点击一直没生效,两次实际点击仍要隔满 12 秒。"""
    game = _BattleScene(lambda t: t < 30)
    grab = game.grab

    def slow_grab():
        if game.clock() == 1:
            game.clock.sleep(0.5)
        return grab()

    monkeypatch.setattr(game, "grab", slow_grab)
    game.watch(end=30)
    assert len(game.clicks) == bw.AUTO_TRIES
    assert game.clicks[1] - game.clicks[0] >= bw.AUTO_RETRY


def test_reentering_same_battle_does_not_reset_auto_click_limit(tmp_path, monkeypatch):
    """同场中途一段时间既看不到提示又读不到战斗文字,交回主循环再认出战斗仍算同一场。"""
    game = _BattleScene(lambda t: t < 15 or 40 <= t < 50)

    def ocr(image, region=None):
        t = game.clock()
        if 15 <= t < 40:
            return []
        if t >= 50:
            return [TextBox("点击空白加速", 0.5, 0.83, 0.12, 0.02, 0.9)]
        return [TextBox("1-1", 0.36, 0.03, 0.05, 0.02, 0.9), TextBox("0%", 0.42, 0.03, 0.05, 0.02, 0.9)]

    runner = game.runner(tmp_path, monkeypatch, ocr)
    assert runner.step(1) == "battle"
    assert len([t for t in game.clicks if t < 15]) == bw.AUTO_TRIES
    if game.clock() < 50:   # 监视中途返回,下一步仍是同一个节点,没经过结算或备战
        game.clock.t = max(40, game.clock())
        assert runner.step(2) == "battle"
    assert len(game.clicks) == bw.AUTO_TRIES


def test_reentering_battle_keeps_cooldown_but_new_battle_starts_fresh(tmp_path, monkeypatch):
    game = _BattleScene(lambda t: True)
    node = "1-1"
    end = 3

    def ocr(image, region=None):
        text = node + " 0%" if game.clock() < end else "失去网络连接，是否尝试重新连接"
        return [TextBox(text, 0.36, 0.03, 0.05, 0.02, 0.9)]

    runner = game.runner(tmp_path, monkeypatch, ocr)
    assert runner.step(1) == "battle"
    assert len(game.clicks) == 1
    end = 8
    assert runner.step(2) == "battle"
    assert len(game.clicks) == 1
    node, end = "1-2", 13
    assert runner.step(3) == "battle"
    assert len(game.clicks) == 2


def test_watcher_does_not_double_count_long_or_occluded_death_banner(monkeypatch):
    """实机同一条阵亡横幅停留超过 1.5 秒(甚至穿插大招动画),或中途被特效遮挡几帧:都只算一次;
    真正消失并超过冷却后再弹出才算下一次。"""
    clock = _Clock()
    DEATH = "受到致命攻击，战斗倒计时减少！"

    def scene(t):
        if t >= 15.0:
            return None, False
        # 第 1 次阵亡:横幅连续停留 3.5 秒(1.0~4.5),超过 DEATH_GAP 也不重算
        if 1.0 <= t < 4.5:
            return DEATH, True
        # 第 2 次阵亡:横幅在 6.0~8.25 停留 2.25 秒,其中 6.75~7.25 被大招闪断 2 帧,仍只算一次
        if (6.0 <= t < 6.75) or (7.25 <= t < 8.25):
            return DEATH, True
        # 第 3 次阵亡:10.0~12.0(距第 2 次 4.0 秒,且中间已消失),应正常计入
        if 10.0 <= t < 12.0:
            return DEATH, True
        return None, True

    class Device:
        def grab(self):
            return type("F", (), {"image": scene(clock.t)})()

    monkeypatch.setattr(bw, "banner_rows", lambda im: (187, 236) if im[0] else None)
    monkeypatch.setattr(bw, "banner_text", lambda im, ocr, rows: im[0])
    monkeypatch.setattr(bw, "read_action_value", lambda im, ocr: 100)
    monkeypatch.setattr(bw, "has_marker", lambda im: im[1])
    monkeypatch.setattr(bw, "read_progress", lambda boxes: None)
    monkeypatch.setattr(bw, "auto_off", lambda im: False)

    rep = bw.BattleWatcher(Device(), lambda im, region=None: [],
                           classify=lambda im: "battle" if im[1] else "battle_end",
                           log=lambda m: None, clock=clock, sleep=clock.sleep).run()
    assert [d["t"] for d in rep.deaths] == [1.0, 6.0, 10.0]
    assert "阵亡 3 次" in rep.text()
