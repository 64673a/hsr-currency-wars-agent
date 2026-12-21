"""游戏内悬浮窗:从对局目录整理内容(overlay/state.py)、排版和画图(overlay/render.py)。窗口本身只能在 Windows 上测。"""

import json
import os
import time

from cwagent import proc
from cwagent.overlay.render import Style, compact_window, render, wrap
from cwagent.overlay.state import ActionView, View, build, find_run

ANALYSIS = ("1-9 首领备战，备战席已满，必须先腾格。备战席上 海瑟音、云璃、星期日 都不在 G16 6击破流萤终阵里，卖掉各回 2 金"
            "（共 +6 → 36 金）并腾出 3 格让暂放的角色/道具进场。装备栏的幸运星还没人穿，会触发「库藏生锈」给对方加成，"
            "把它穿到没有装备的忘归人（前台4号）身上。")
NOTES = "开局经济过热(奖励=扑满)。1-3 击破星徽套组 → G16 6击破流萤方向。" * 6


def acts(*states):
    return [ActionView(f"操作{i + 1}", f"理由{i + 1}" * 8, s) for i, s in enumerate(states)]


def test_compact_window_centres_on_the_running_action():
    names = lambda xs: [a.text for a in xs]
    assert names(compact_window(acts("done", "done", "running", "pending", "pending"))) == ["操作2", "操作3", "操作4"]
    assert names(compact_window(acts("running", "pending", "pending", "pending"))) == ["操作1", "操作2", "操作3"]
    assert names(compact_window(acts("done", "done", "done", "running"))) == ["操作2", "操作3", "操作4"]
    assert names(compact_window(acts("pending", "pending", "pending", "pending"))) == ["操作1", "操作2", "操作3"]
    assert names(compact_window(acts("done", "done", "done", "done", "done"))) == ["操作3", "操作4", "操作5"]
    assert names(compact_window(acts("done", "failed", "skipped", "skipped"))) == ["操作1", "操作2", "操作3"]
    assert names(compact_window(acts("done", "running"))) == ["操作1", "操作2"]


def test_wrap_keeps_words_and_punctuation():
    sample = "前台 4 人里只有知更鸟是 2 星，星核猎手 2 档已经开了。G16 6击破流萤" * 4
    for width in (160, 180, 200, 220):
        lines = wrap(sample, 15, width)
        assert len(lines) > 3
        assert not any(line[:1] in "，。、；：？！）" for line in lines)
        assert not any(line.endswith("G1") or line.startswith("6 ") for line in lines)   # G16 不拆开


def view(**kw):
    base = dict(status="正在执行操作", tone="busy", since=time.time() - 3, where="1-9 · 备战",
                meta="第 80 步 · deepseek", analysis=ANALYSIS, actions=acts("done", "done", "running", "pending"),
                notes=NOTES, notes_step=71)
    return View(**{**base, **kw})


def test_render_squeezes_actions_before_cutting_notes():
    style = Style(footer="Ctrl+Alt+F10 停止")
    full = render(view(), style, max_height=2000)
    assert not full.compact_actions and full.notes_cut == 0 and len(full.spinners) == 1
    h = full.image.height
    squeezed = render(view(), style, max_height=h - 40)       # 放不下:操作栏压成 3 行,理由不画了
    assert squeezed.compact_actions and squeezed.notes_cut == 0 and squeezed.image.height <= h - 40
    cut = render(view(), style, max_height=squeezed.image.height - 60)   # 还放不下:截笔记
    assert cut.compact_actions and cut.notes_cut > 0
    assert cut.image.height <= squeezed.image.height - 60
    assert full.image.mode == "RGBA" and full.image.getpixel((0, 0))[3] == 0     # 圆角外面是透明的


def test_render_compact_is_just_the_status_line():
    out = render(view(), Style(), compact=True)
    assert out.image.height < 80 and not out.spinners


def test_render_scales():
    a = render(view(), Style(scale=1.0), max_height=5000).image
    b = render(view(), Style(scale=1.5), max_height=5000).image
    assert b.width == round(a.width * 1.5)


def _run(tmp_path, **meta):
    d = tmp_path / "20261221-100000_m"
    d.mkdir()
    pid = os.getpid()
    (d / "meta.json").write_text(json.dumps({"pid": pid, "pid_started": proc.started(pid), "model": "m", **meta}),
                                 encoding="utf-8")
    return d


def test_build_while_executing_and_while_deciding(tmp_path):
    d = _run(tmp_path)
    current = {"phase": "act", "since": time.time() - 2, "step": 80, "screen": "prepare", "node": "1-9",
               "notes": "笔记", "notes_step": 71,
               "decision": {"step": 80, "model": "m", "episode": 14, "turn": 2, "analysis": "局势",
                            "actions": [{"text": "卖掉备战席9号", "reason": "腾格", "state": "done",
                                         "receipt": "卖掉备战席9号(海瑟音)"},
                                        {"text": "出战", "reason": "", "state": "running", "receipt": ""}]}}
    (d / "current.json").write_text(json.dumps(current, ensure_ascii=False), encoding="utf-8")
    found = find_run(tmp_path)
    assert found and found[0] == d and found[2]
    v = build(d, found[1], True, stop_note="本场结算后停止")
    assert v.status == "正在执行操作" and v.where == "1-9 · 备战" and v.stop_note == "本场结算后停止"
    assert [a.text for a in v.actions] == ["卖掉备战席9号(海瑟音)", "出战"]     # 做完的显示程序回执
    assert v.meta == "第 80 步 · 回合 14 第 2 轮 · m" and v.notes_step == 71

    # 下一轮问模型:局势还没写出来时保留上一轮(标「上一轮」),先显示思考
    pending = {"step": 81, "screen": "prepare", "node": "1-9", "started": time.time(), "reasoning": "想一想",
               "analysis": None, "alternatives": None, "acting": False, "episode": 14, "turn": 3, "model": "m"}
    (d / "pending.json").write_text(json.dumps(pending, ensure_ascii=False), encoding="utf-8")
    v = build(d, found[1], True)
    assert v.status == "正在思考" and v.previous and v.thinking == "想一想" and v.analysis == "局势"
    pending.update(analysis="新局势写到一半", reasoning="想好了")
    (d / "pending.json").write_text(json.dumps(pending, ensure_ascii=False), encoding="utf-8")
    v = build(d, found[1], True)
    assert v.status == "正在写局势" and not v.previous and v.analysis == "新局势写到一半" and not v.actions
    assert not v.thinking


def test_build_battle_pause_and_end(tmp_path):
    d = _run(tmp_path)
    (d / "current.json").write_text(json.dumps({"phase": "battle", "since": time.time(), "node": "2-3",
                                                "screen": "battle"}), encoding="utf-8")
    v = build(d, {}, True)
    assert v.status == "战斗中" and v.battle
    (d / "current.json").write_text(json.dumps({"phase": "pause", "reason": "认出了充值界面"}), encoding="utf-8")
    v = build(d, {}, True)
    assert v.status == "已暂停:认出了充值界面" and v.tone == "pause"
    v = build(d, {"result": "settlement", "outcome": "通关"}, False)
    assert v.status == "对局结束:通关(打到结算)" and v.tone == "end"


def test_find_run_shows_an_ended_run_only_briefly(tmp_path):
    d = _run(tmp_path, ended_at="2026-12-21 10:30:00", result="stopped")
    found = find_run(tmp_path)
    assert found and found[0] == d and not found[2]
    assert find_run(tmp_path, now=time.time() + 60) is None
    (d / "meta.json").write_text(json.dumps({"pid": 0}), encoding="utf-8")   # 进程不在、也没结束时间:崩溃留下的
    assert find_run(tmp_path) is None


def test_place_beside_when_there_is_room_else_inside():
    from cwagent.overlay.placement import place

    # 维护者的 2560x1440:游戏客户区在右下,左边空着约 620 像素
    p = place((626, 312, 1920, 1080), (0, 0, 2560, 1392))
    assert p.beside and p.x + 560 <= 626 and p.y == 312 and p.max_height == 1080
    # 1920x1080 屏幕开 1920x1080 窗口:旁边没地方,叠进游戏右侧、顶栏下面
    p = place((0, 0, 1920, 1080), (0, 0, 1920, 1040))
    assert not p.beside and p.x == 1920 - 16 - 560 and p.y == 112 and p.max_height == 1080 - 16 - 112
    assert place((0, 0, 1920, 1080), (0, 0, 1920, 1040), allow_inside=False) is None   # 不能防截屏时不叠进游戏
    p = place((626, 312, 1920, 1080), (0, 0, 2560, 1392), position="inside")
    assert not p.beside
    p = place((0, 0, 1280, 720), (0, 0, 1280, 720), size=1.2)                       # 小窗口按比例缩
    assert abs(p.scale - 720 / 1080 * 1.2) < 1e-9


def test_preview_endpoint_draws_a_sample_without_runs(tmp_path):
    from io import BytesIO

    from fastapi.testclient import TestClient
    from PIL import Image

    from cwagent.config import ConfigStore
    from cwagent.server.app import create_app

    app = create_app(config_store=ConfigStore(tmp_path / "config.yaml"), runs_dir=tmp_path / "runs",
                     device_factory=None, knowledge_path=tmp_path / "k.sqlite", web_dist=tmp_path / "dist",
                     agents_file=tmp_path / "agents.json", prefs_file=tmp_path / "prefs.json")
    with TestClient(app) as client:
        r = client.get("/api/overlay/preview.png?size=1.0&opacity=0.9")
        assert r.status_code == 200
        img = Image.open(BytesIO(r.content))
        assert img.width == 560 and img.mode == "RGBA"
        assert client.get("/api/overlay").json() == {"available": False, "running": False}
        cfg = client.get("/api/config").json()["overlay"]
        assert cfg["enabled"] is False and cfg["position"] == "auto"
        cfg["enabled"] = True
        assert client.put("/api/config", json={"overlay": cfg}).json()["overlay"]["enabled"] is True
