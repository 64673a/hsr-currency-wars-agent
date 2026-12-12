import json
import sqlite3

import pytest

from cwagent.brain.ledger import RunLedger
from cwagent.brain.screen_agent import Episode, ScreenAgent
from cwagent.config import ModelEndpoint
from cwagent.knowledge.index import LINK_KINDS, NameIndex
from cwagent.vision.board import SHOP_X
from cwagent.vision.ocr import TextBox
from cwagent.vision.shop import read_shop


@pytest.fixture
def index(tmp_path):
    path = tmp_path / "knowledge.sqlite"
    role = {"cost": 4, "position": "前后台", "traits": [], "skills": [
        {"position": "后台", "name": "我身即刃", "stars": [{"desc": "强化装备最多的队员。"}]}]}
    con = sqlite3.connect(path)
    try:
        with con:
            for kind in LINK_KINDS:
                con.execute(f"CREATE TABLE {kind} (name TEXT, data TEXT)")
            con.executemany("INSERT INTO roles VALUES (?, ?)",
                            [(n, json.dumps(role)) for n in ("千冶•刃", "知更鸟", "知更鸟•晴歌", "银狼LV.999")])
    finally:
        con.close()
    return NameIndex(path, guide_stats=False)


@pytest.mark.parametrize("dot", ["·", "•", "・"])
def test_middle_dot_name_matches_canonical_entry(index, dot):
    blade = index.get("千冶•刃")[0]
    robin = index.get("知更鸟•晴歌")[0]
    assert index.get(f"千冶{dot}刃") == [blade]
    assert index.link([f"千冶{dot}刃4", "千冶•刃", f"知更鸟{dot}晴歌"]) == [blade, robin]
    assert index.mentions(f"等千冶{dot}刃和知更鸟{dot}晴歌，再买知更鸟") == [robin, blade, index.get("知更鸟")[0]]
    assert index.get("银狼LV.999") and not index.get("银狼LV·999")


@pytest.mark.parametrize("dot", ["·", "•", "・"])
def test_shop_middle_dot_includes_role_details_in_prompt(index, dot):
    brain = ScreenAgent(ModelEndpoint(name="m", format="openai"), index, [], "")
    boxes = [TextBox(f"千冶{dot}刃4", SHOP_X[1], 0.282, 0.06, 0.02, 0.9)]
    assert read_shop(boxes)[1] == (2, f"千冶{dot}刃", 4)
    book = RunLedger()
    ep = Episode(id=1, key=("prepare", "1-9"), screen="prepare", node="1-9", role="tactical", max_turns=4)
    text, _ = brain.opening(ep, boxes, ledger=book)
    assert "- [角色] 千冶•刃:4费" in text and "强化装备最多的队员" in text
    assert set(book.entries) == {"千冶•刃"}
    follow, _ = brain.observation(ep, ["复查"], [TextBox("千冶·刃", SHOP_X[1], 0.282, 0.06, 0.02, 0.9)],
                                  screen="prepare")
    assert "## 新出现的条目" not in follow
