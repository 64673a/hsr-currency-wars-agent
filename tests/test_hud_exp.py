from cwagent.vision.hud import read_exp
from cwagent.vision.ocr import TextBox


def box(text):
    return TextBox(text, 0.155, 0.878, 0.03, 0.02, 0.9)


def test_exp_reads_normally():
    assert read_exp([box("12/40")], 6) == "12/40"


def test_slash_read_as_one_is_restored_when_the_denominator_matches_the_level():
    """经验条 12/40 的斜杠常被认成 1,读成 12140。"""
    assert read_exp([box("12140")], 6) == "12/40"
    assert read_exp([box("3120")], 5) == "3/20"
    assert read_exp([box("016")], 4) == "0/6"


def test_no_guess_when_it_does_not_fit():
    assert read_exp([box("12140")], 7) is None           # 7 级要 52,分母对不上
    assert read_exp([box("12140")], None) is None        # 等级没读出来
    assert read_exp([box("45140")], 6) is None           # 45 不比 40 小
    assert read_exp([box("12/40")], None) == "12/40"     # 原本就读对的照用
    assert read_exp([TextBox("12140", 0.5, 0.5, 0.03, 0.02, 0.9)], 6) is None   # 不在经验条那里
