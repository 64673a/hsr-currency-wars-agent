"""感知层测速:整屏文字识别、认阵容 + 装备栏(第一次看到、像素没变再读;多线程和单线程)。

用法(要先同步过知识库,头像和装备模板在 data/templates/ 下):
    uv run python scripts/bench_perception.py [截图目录] [--repeat 3]
截图目录里放 1920x1080 的备战画面(对局记录 runs/<对局>/debug/ 里有原尺寸截图),默认用 tests/fixtures/board。
每组跑 repeat 遍,报每张图用时的 p50 / p99 / 最慢;并核对多线程和单线程读出的阵容、装备完全一样。
"""

from __future__ import annotations

import argparse
import logging
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def pct(xs: list[float], p: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, round(p / 100 * (len(xs) - 1)))] * 1000


def line(name: str, xs: list[float]) -> str:
    return f"{name:28s} n={len(xs):4d}  p50={pct(xs, 50):7.1f}ms  p99={pct(xs, 99):7.1f}ms  最慢={max(xs) * 1000:7.1f}ms"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("frames", nargs="?", default=str(ROOT / "tests" / "fixtures" / "board"))
    ap.add_argument("--repeat", type=int, default=3)
    args = ap.parse_args()
    logging.disable(logging.WARNING)

    from PIL import Image

    from cwagent import paths
    from cwagent.orchestrator.session import load_equipment, load_portraits
    from cwagent.vision import memo
    from cwagent.vision.board import shop_is_open
    from cwagent.vision.ocr import Ocr

    files = sorted(p for p in Path(args.frames).iterdir() if p.suffix.lower() in (".jpg", ".png"))
    images = [Image.open(p).convert("RGB") for p in files]
    images = [im for im in images if im.size == (1920, 1080)]
    if not images:
        sys.exit("目录里没有 1920x1080 的截图")
    portraits, book = load_portraits(), load_equipment()
    if portraits is None or book is None:
        sys.exit("没有知识库:先运行 cwagent knowledge sync")
    ocr = Ocr()
    print(f"{len(images)} 张截图,文字识别用{ocr.backend},比对线程 {memo.workers()}")

    ocr(images[0])
    full, shops = [], []
    for _ in range(args.repeat):
        shops = []
        for im in images:
            t = time.perf_counter()
            boxes = ocr(im)
            full.append(time.perf_counter() - t)
            shops.append(shop_is_open(boxes))
    print(line("整屏文字识别", full))

    def read_all(workers: int | None) -> tuple[list[float], list[float], list]:
        if workers is not None:
            memo.workers = lambda: workers
        cold, warm, out = [], [], []
        for _ in range(args.repeat):
            p, r = load_portraits(), book.reader(paths.templates_dir() / "equipment")   # 新的,什么都没记住
            for im, shop in zip(images, shops, strict=True):
                t = time.perf_counter()
                board, items = p.read(im, shop_open=shop), r.read(im)
                cold.append(time.perf_counter() - t)
                out.append(([(s.zone, s.index, s.role_id, round(s.score, 6), s.stars, s.cost) for s in board],
                            [(i.index, i.id, round(i.score, 6), i.privileged, i.scripted, i.aha) for i in items]))
            for im, shop in zip(images, shops, strict=True):
                t = time.perf_counter()
                p.read(im, shop_open=shop)
                r.read(im)
                warm.append(time.perf_counter() - t)
        return cold, warm, out

    default = memo.workers
    cold, warm, parallel = read_all(None)
    print(line("阵容+装备栏 第一次看到", cold))
    print(line("阵容+装备栏 像素没变再读", warm))
    cold1, _, sequential = read_all(1)
    memo.workers = default
    print(line("阵容+装备栏 单线程", cold1))
    print("多线程和单线程读出的结果" + ("一致" if parallel == sequential else "不一致!"))


if __name__ == "__main__":
    main()
