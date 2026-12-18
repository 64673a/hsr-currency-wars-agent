"""模板比对按像素记住结果、分给几个线程同时比:结果和一个一个比完全一样(2026-12-18)。"""

import threading
from pathlib import Path

import numpy as np
import pytest

from cwagent.vision import memo

FIXTURES = Path(__file__).parent / "fixtures"


def test_pmap_keeps_order_and_falls_back_to_sequential_inside_the_pool():
    assert memo.pmap(lambda x: x * x, range(20)) == [x * x for x in range(20)]
    # 里层再 pmap:线程池里的线程顺序算,不会因为线程都在等里层任务而卡死
    nested = memo.pmap(lambda x: sum(memo.pmap(lambda y: y + x, range(5))), range(30))
    assert nested == [sum(y + x for y in range(5)) for x in range(30)]


def test_pmap_raises_errors():
    def boom(x):
        if x == 3:
            raise ValueError("坏了")
        return x

    with pytest.raises(ValueError):
        memo.pmap(boom, range(6))


def test_pmap_each_keeps_order_for_any_length():
    for n in (0, 1, 2, 7, 23, 200):
        assert memo.pmap_each(lambda x: -x, range(n)) == [-x for x in range(n)]


def test_memo_is_bounded_and_thread_safe():
    m = memo.Memo(size=8)
    threads = [threading.Thread(target=lambda k=k: [m.put((k, i), i) for i in range(100)]) for k in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(m) == 8


def test_digest_tells_apart_one_pixel():
    a = np.zeros((10, 12, 3), np.uint8)
    b = a.copy()
    b[3, 4, 1] = 1
    assert memo.digest(a) == memo.digest(a.copy()) != memo.digest(b)
    assert memo.digest(a[:, :6]) == memo.digest(np.ascontiguousarray(a[:, :6]))   # 视图和连续拷贝一样


def test_board_read_is_the_same_parallel_sequential_and_remembered(monkeypatch, tmp_path):
    """真头像库:同一组画面,一个线程比、几个线程比、第二遍全用记住的结果,读出来的阵容逐格一样。"""
    from PIL import Image

    from cwagent.orchestrator.session import load_portraits

    portraits = load_portraits()
    if portraits is None or not portraits.avatars:
        pytest.skip("本机没有同步知识库和头像模板")
    frames = [(Image.open(FIXTURES / "board" / n).convert("RGB"), "shop" in n)
              for n in ("back6.jpg", "back7.jpg", "deployed-9-9.jpg", "turbulence-a.jpg", "back6-shop.jpg")]

    def read_all():
        return [[(s.zone, s.index, s.role_id, round(s.score, 6), s.stars, s.halo, s.cost, s.mark)
                 for s in portraits.read(f, shop_open=shop)] for f, shop in frames]

    parallel = read_all()
    remembered = read_all()
    assert portraits._memo.hits > 0
    portraits._memo.clear()
    monkeypatch.setattr(memo, "workers", lambda: 1)
    sequential = read_all()
    assert parallel == remembered == sequential


def test_learning_a_card_forgets_remembered_results(tmp_path):
    from cwagent.vision.board import Portraits

    p = Portraits(tmp_path, {"1": "那刻夏"})
    card = np.full((130, 113, 3), 90, np.uint8)
    card[30:100, 20:90] = np.random.default_rng(1).integers(0, 255, (70, 70, 3), dtype=np.uint8)
    assert p._identify_all([card]) == [(None, 0.0)]
    p.learn_card(card, "1")
    assert p._identify_all([card])[0][0] == "1"


def test_equipment_read_is_the_same_parallel_sequential_and_remembered(monkeypatch):
    """仓库里的实机装备栏截图和模板:几个线程比、一个线程比、第二遍用记住的结果,逐格一样。"""
    from cwagent.vision.equipment import EquipmentReader
    from tests.test_equipment import REAL, REAL_CATEGORIES, REAL_NAMES, real_bar

    bars = [real_bar(p.name) for p in sorted(REAL.glob("*.jpg"))]

    def read_all(reader):
        return [[(i.index, i.id, round(i.score, 6), i.privileged, i.scripted, i.aha, i.hacked) for i in reader.read(b)]
                for b in bars]

    reader = EquipmentReader(REAL / "templates", REAL_NAMES, REAL_CATEGORIES)
    parallel = read_all(reader)
    assert sum(1 for bar in parallel for i in bar if i[1]) >= 5      # 真认出了东西
    remembered = read_all(reader)
    assert reader._memo.hits > 0
    monkeypatch.setattr(memo, "workers", lambda: 1)
    sequential = read_all(EquipmentReader(REAL / "templates", REAL_NAMES, REAL_CATEGORIES))
    assert parallel == remembered == sequential
