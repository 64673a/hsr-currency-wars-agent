import threading

import pytest

from cwagent.llm.external import EXTERNAL
from cwagent.orchestrator import play_lock, session
from cwagent.server.runs import PlayController


def test_lease_is_exclusive_until_released():
    first = play_lock.acquire("test-lease")
    with pytest.raises(RuntimeError, match="已有对局在操作游戏"):
        play_lock.acquire("test-lease")
    first.release()
    first.release()   # 重复释放不出错
    with play_lock.held("test-lease"):
        with pytest.raises(RuntimeError):
            play_lock.acquire("test-lease")
    play_lock.acquire("test-lease").release()


class _Store:
    def load(self):
        from cwagent.config import AppConfig
        return AppConfig()


class _Runs:
    def list(self):
        return []


def test_web_start_refuses_while_another_play_holds_the_game(monkeypatch):
    """命令行 cwagent play 正在打时,网页开局直接报错,不建对局目录、不碰设备。"""
    made = []
    player = PlayController(_Store(), _Runs(), device_factory=lambda: made.append(1) or object())
    with play_lock.held():
        with pytest.raises(RuntimeError, match="已有对局在操作游戏"):
            player.start(model=EXTERNAL)
    assert made == [] and not player.running


def test_web_play_releases_the_game_when_it_ends(monkeypatch, tmp_path):
    done = threading.Event()

    class Runner:
        outcome, final = None, {}
        trace = type("T", (), {"meta": lambda *a, **k: None})()
        brain = type("B", (), {"endpoint": lambda self, role: type("E", (), {"name": EXTERNAL})()})()

    def fake_run_session(runner, opts, *, record, log, on_result):
        with pytest.raises(RuntimeError):     # 打的过程中别人拿不到操作权
            play_lock.acquire()
        done.set()
        return "stopped"

    monkeypatch.setattr(session, "build_runner", lambda *a, **k: (Runner(), tmp_path / "run"))
    monkeypatch.setattr(session, "run_session", fake_run_session)
    player = PlayController(_Store(), _Runs(), device_factory=lambda: object())
    player.start(model=EXTERNAL)
    player._thread.join(3)
    assert done.is_set()
    play_lock.acquire().release()             # 打完就还回去了


def test_device_error_releases_the_game():
    def broken():
        raise OSError("找不到游戏窗口")

    player = PlayController(_Store(), _Runs(), device_factory=broken)
    with pytest.raises(OSError):
        player.start(model=EXTERNAL)
    play_lock.acquire().release()

