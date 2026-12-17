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
