import numpy as np
from PIL import Image

from cwagent.orchestrator import battle_watch as bw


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

    from cwagent.vision import battle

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
