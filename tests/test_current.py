"""对局目录里的 current.json(orchestrator/current.py):游戏内悬浮窗据此显示阶段和这一轮的操作进度。"""

import json

from cwagent.orchestrator.current import Current


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_phase_is_written_only_when_it_changes(tmp_path):
    path = tmp_path / "current.json"
    cur = Current(path)
    cur.phase("rule", step=1, screen="prepare", node="1-3")
    since = read(path)["since"]
    path.unlink()
    cur.phase("rule", step=2, screen="prepare", node="1-3")      # 规则处理每一步都会调:没变就不重写
    assert not path.exists()
    cur.phase("decide", step=2, screen="prepare", node="1-3")
    data = read(path)
    assert data["phase"] == "decide" and data["step"] == 2 and data["since"] >= since
    cur.phase("pause", step=3, screen="other", node="1-3", reason="安全停止")
    assert read(path)["reason"] == "安全停止"


def test_progress_tracks_each_action_and_skips_the_rest(tmp_path):
    path = tmp_path / "current.json"
    cur = Current(path)
    decision = {"analysis": "先卖再装", "alternatives": ["不卖"], "model": "m", "episode": 3, "turn": 2}
    progress = cur.act(7, decision, [("卖掉备战席9号", "腾格"), ("装备「幸运星」→ 前台4号", "防生锈"), ("出战", "")])
    data = read(path)
    assert data["phase"] == "act" and data["decision"]["step"] == 7
    assert [a["state"] for a in data["decision"]["actions"]] == ["pending"] * 3
    progress.start(0)
    assert read(path)["decision"]["actions"][0]["state"] == "running"
    progress.end(0, ["卖掉备战席9号"])
    progress.start(1)
    progress.end(1, "装备「幸运星」:失败(没找到)", failed=True)
    progress.skip_rest()
    acts = read(path)["decision"]["actions"]
    assert [a["state"] for a in acts] == ["done", "failed", "skipped"]
    assert acts[0]["receipt"] == "卖掉备战席9号" and acts[1]["reason"] == "防生锈"


def test_notes_keep_the_step_they_were_written(tmp_path):
    path = tmp_path / "current.json"
    cur = Current(path)
    cur.notes("计划:流萤", 5)
    cur.notes("计划:流萤", 9)               # 同样的笔记再写一遍不算更新
    cur.notes("", 10)
    data = read(path)
    assert data["notes"] == "计划:流萤" and data["notes_step"] == 5


def test_without_a_run_directory_nothing_is_written(tmp_path):
    cur = Current(None)
    cur.phase("rule")
    cur.act(1, {}, [("出战", "")]).start(0)
    assert list(tmp_path.iterdir()) == []
