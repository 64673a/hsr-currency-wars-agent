import threading

from cwagent.orchestrator.phase_timing import PhaseTiming, measured


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def test_nested_phases_subtract_children_from_self_time():
    clock = Clock()
    t = PhaseTiming(clock)
    with t.during("act:buy"):
        clock.now += 1
        with t.during("ocr"):
            clock.now += 2
        with t.during("ocr"):
            clock.now += 0.5
        clock.now += 0.5
    snap = t.snapshot()
    assert snap["act:buy"] == {"count": 1, "self_s": 1.5, "elapsed_s": 4.0}
    assert snap["ocr"] == {"count": 2, "self_s": 2.5, "elapsed_s": 2.5}
    t.clear()
    assert t.snapshot() == {}


def test_other_threads_are_not_recorded():
    """MCP 的 observe 等在别的线程里用同一个 OCR 时不记进主循环这一步。"""
    t = PhaseTiming()
    worker = threading.Thread(target=lambda: t.during("ocr").__enter__())
    worker.start()
    worker.join()
    t.end()
    assert t.snapshot() == {}


def test_measured_records_only_when_the_object_has_phases():
    class Thing:
        phases = None

        @measured("crystals")
        def open(self):
            return "ok"

    thing = Thing()
    assert thing.open() == "ok"
    thing.phases = PhaseTiming()
    assert thing.open() == "ok" and thing.phases.snapshot()["crystals"]["count"] == 1


def test_exception_still_closes_the_phase():
    t = PhaseTiming()
    try:
        with t.during("act:move"):
            raise ValueError
    except ValueError:
        pass
    assert t.snapshot()["act:move"]["count"] == 1 and t._stack == []


def test_report_splits_offline_time_by_phase(tmp_path):
    import json

    from cwagent.replay import report

    def phase(n, s):
        return {"count": n, "self_s": s, "elapsed_s": s}

    steps = [
        {"step": 1, "screen": "prepare", "node": "1-1", "decision": {"model_s": 20},
         "timing": {"total": 50, "model": 20, "battle": 0, "program": 30,
                    "phases": {"ocr": phase(10, 12), "settle": phase(4, 6), "act:buy": phase(2, 3)}}},
        {"step": 2, "screen": "battle", "node": "1-1",
         "timing": {"total": 120, "model": 0, "battle": 118, "program": 2, "phases": {"ocr": phase(40, 30)}}},
        {"step": 3, "screen": "strategy_choice", "decision": {"model_s": 10},
         "timing": {"total": 15, "model": 10, "battle": 0, "program": 5, "phases": {"ocr": phase(2, 1)}}},
    ]
    run = tmp_path / "run"
    run.mkdir()
    (run / "steps.jsonl").write_text("\n".join(json.dumps(r) for r in steps) + "\n", encoding="utf-8")
    text = report.render(run)
    assert "## 场外用时" in text
    assert "- 整局 3:05,战斗 1:58,场外 1:07" in text
    assert "等模型 0:30(决策 2 轮,平均每轮 15.0 秒),程序处理 0:37" in text
    # 战斗那一步的识别不算进场外;阶段按净用时从多到少排,剩下的记「未归入阶段」
    assert "| 文字识别 | 12 | 0:13 | 37% |" in text
    assert text.index("文字识别") < text.index("等画面静止") < text.index("备战操作 buy")
    assert "| 未归入阶段 | | 0:13 |" in text
