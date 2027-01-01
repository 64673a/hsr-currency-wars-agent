"""战斗期间的监视:不存截图、不问模型,只高频看三样东西(维护者要求,2026-11-15)。

战斗是自动的,原来每 4 秒截一张图、整屏识别一次:大招立绘和特效会挡住行动值,画面认成「其他界面」时还会叫醒模型;
而角色阵亡的提示只停留约 2 秒,定时截图几乎抓不到。现在进入战斗后由这里接管,直到战斗结束:
- 阵亡:画面中间偏上(首领血条下方)弹出鲑红色横幅「受到致命攻击,战斗倒计时减少!」(维护者截图,2026-11-15)。
  每 0.25 秒按颜色找横幅(只看一小块,很便宜),找到再对横幅那一条做文字识别确认;同一条横幅要等它连续两帧消失且距上次计数满 3 秒才再算。
  同样的横幅也用来报敌方机制(对局截图里见过「守护者之影的责罚降临了!」「【堕神之血•亚婆离】受到攻击,所有其他
  敌方目标行动提前并锁定攻击者景元!」),这些记成战斗事件;红色的大招特效颜色也像,靠文字区分。
  实机第一次认出是 2026-11-16(Codex 那局 1-7,runs/20261116-182223_外部-agent/debug/190927-阵亡横幅.jpg):
  颜色 HSV 约 (2, 152, 194),横幅那几行色占比 0.6~1,在阈值内。漏检率还不知道(横幅被大招特效挡住时颜色、文字都可能认不出),
  所以「没认出」不等于没阵亡;也不拿行动值的跳变去补(见 vision/battle.py summarize)。
- 行动值:左侧行动顺序条里的「⧗N 数字」,每秒读一次;被挡住读不到的跳过。阵亡后 0.6 秒再读一次,看掉了多少。
- 进度:顶部节点号旁的百分比,每 2 秒读一次(只识别顶部那一条)。
- 自动战斗:游戏没开自动战斗时角色站着不动,战斗永远打不完(issue #6:外部用户的号没开「沿用自动战斗设置」,奖励节点
  停了 9 分多钟)。每秒看一次左下角的「没开自动」提示(M7A 的模板),连续两次都在就点右上角的自动战斗按钮;
  一场最多点 2 次、两次之间至少隔 12 秒,免得把开着的又关掉(都按 M7A)。
战斗结束:行动值条目(金色六边形)连续 2.5 秒看不到,或者每 8 秒一次的整屏识别认出已经不是战斗界面。
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from ..vision.battle import auto_off, has_marker, read_action_value, read_progress, summarize
from ..vision.ocr import Ocr

POLL = 0.25            # 找横幅的间隔(横幅只停留约 2 秒)
AV_EVERY = 1.0         # 读行动值的间隔
PROGRESS_EVERY = 2.0   # 读进度的间隔
CHECK_EVERY = 8.0      # 整屏识别核对还在不在战斗
GONE_SECONDS = 2.5     # 行动值条目连续这么久看不到就整屏核对一次
RECHECK = 1.5          # 看不到行动值条目时,整屏核对之间至少隔这么久
OTHER_SECONDS = 20.0   # 整屏识别一直认不出是什么界面、行动值条目也不在:交回主循环
MAX_SECONDS = 1800.0   # 一场战斗最长 30 分钟(维护者 2026-11-18 要求,原来 10 分钟)
BANNER_GAP = 1.5       # 非阵亡横幅(敌方机制提示)的最小间隔
DEATH_GAP = 3.0        # 阵亡横幅最小间隔(实机同一条停留约 2~2.5 秒,原来 1.5 秒会把一次阵亡算成两次;也防大招闪断后重算)
DEATH_GONE_FRAMES = 2  # 阵亡横幅连续几帧看不到才算真正消失(防淡出或特效一帧遮挡)
MISS_GAP = 0.75        # 颜色像、文字不是横幅(红色特效)时,隔这么久再识别
MAX_EVENTS = 6         # 最多记几条其他横幅(敌方机制提示)
AV_AFTER_DEATH = 0.6   # 阵亡后隔多久再读行动值
DEBUG_CROPS = 3        # 每局最多存几张横幅小图(核对检测用,只存横幅那一条)

# 横幅位置:由维护者截图对齐顶部关卡进度条换算(1920x1080 约 681~1259, 187~236)。找的范围放宽一些。
BANNER_SCAN = (0.37, 0.12, 0.63, 0.34)    # (x0, y0, x1, y1),只在横幅内部取列,避开两边的首领图标
BANNER_OCR_X = (0.12, 0.88)   # 敌方机制的提示可能很长,横幅跟着变宽
BANNER_ROWS = 30       # 1080 高时横幅约 49 行;首领血条掉血的橙色段颜色接近,但只有约 9 行
BANNER_FILL = 0.35     # 一行里横幅色占比(上下两条满色,中间夹白字的行约 0.45)
BANNER_WORDS = ("致命攻击", "致命", "倒计时减少")
PROGRESS_REGION = (0.30, 0.0, 0.32, 0.07)
AUTO_EVERY = 1.0       # 看自动战斗开没开的间隔
AUTO_TOGGLE = (1764 / 1920, 46 / 1080)   # 右上角自动战斗按钮(M7A currency_wars_ui.AUTO_TOGGLE)
AUTO_TRIES = 2         # 一场最多点几次(M7A MAX_AUTO_ATTEMPTS)
AUTO_RETRY = 12.0      # 点了以后至少隔这么久再点(M7A AUTO_RETRY_SECONDS)


def banner_rows(image: Image.Image) -> tuple[int, int] | None:
    """按颜色找阵亡横幅,返回它在整张图里的(上沿, 下沿)行号;没有返回 None。"""
    W, H = image.size
    x0, y0, x1, y1 = BANNER_SCAN
    crop = np.asarray(image.convert("RGB").crop((int(x0 * W), int(y0 * H), int(x1 * W), int(y1 * H))))
    hsv = cv2.cvtColor(crop, cv2.COLOR_RGB2HSV)
    h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    salmon = ((h <= 8) | (h >= 172)) & (s >= 90) & (s <= 190) & (v >= 150) & (v <= 230)
    rows = salmon.mean(axis=1) >= BANNER_FILL
    need = BANNER_ROWS * H / 1080
    best, start = None, None
    for i, on in enumerate(list(rows) + [False]):
        if on and start is None:
            start = i
        elif not on and start is not None:
            if i - start >= need and (best is None or i - start > best[1] - best[0]):
                best = (start, i)
            start = None
    if best is None:
        return None
    top = int(y0 * H)
    return top + best[0], top + best[1]


def banner_text(image: Image.Image, ocr: Ocr, rows: tuple[int, int]) -> str:
    """横幅那一条的文字(红色特效凑出的同色区域一般认不出字)。"""
    H = image.size[1]
    a, b = rows
    pad = 6 * H / 1080
    region = (BANNER_OCR_X[0], max(0.0, (a - pad) / H), BANNER_OCR_X[1] - BANNER_OCR_X[0], (b - a + 2 * pad) / H)
    # 横幅两端会蹭到左侧行动条、羁绊栏的单个字(实机「……行动提前！霸」「第二阶段羁」),单字的框不要
    return "".join(t.text for t in ocr(image, region) if len(t.text) > 1)


def is_death(text: str) -> bool:
    return any(w in text for w in BANNER_WORDS)


@dataclass
class AutoBattle:
    """同一场战斗重新进入监视时沿用次数和冷却,提示要重新确认。"""
    clicks: int = 0
    retry_at: float = 0.0


@dataclass
class BattleReport:
    curve: list[tuple[int | None, int | None]] = field(default_factory=list)   # (行动值, 进度) 采样
    samples: list[tuple[float, int | None, int | None]] = field(default_factory=list)   # (第几秒, 行动值, 进度),给网页画图
    deaths: list[dict] = field(default_factory=list)   # 每次阵亡:{t: 第几秒, av: 之前的行动值, after: 之后的行动值}
    events: list[str] = field(default_factory=list)    # 其他横幅的文字(敌方机制提示)
    seconds: float = 0.0
    end: str = ""          # 怎么结束的:screen=<界面> / gone / timeout / stopped
    candidates: int = 0    # 颜色像横幅、文字没确认的次数(调检测用)
    auto_clicks: int = 0   # 游戏没开自动战斗、程序点开的次数

    def text(self) -> str:
        """给模型看的一行。阵亡直接写次数、不讲横幅;不写用时和敌方机制提示(维护者 2026-12-06,经历瘦身:
        战斗是自动的,「打断蓄力」这类提示模型用不上,同一句还每场重复)。
        每次阵亡的时刻、行动值变化和提示原文留在 as_dict 里(记录和网页用)。"""
        return ";".join([summarize(self.curve), f"阵亡 {len(self.deaths)} 次" if self.deaths else "无阵亡"])

    def as_dict(self) -> dict:
        return {"samples": self.samples, "deaths": self.deaths, "events": self.events, "seconds": round(self.seconds, 1),
                "end": self.end, "candidates": self.candidates, **({"auto_clicks": self.auto_clicks} if self.auto_clicks else {})}


class BattleWatcher:
    def __init__(self, device, ocr: Ocr, *, classify: Callable[[Image.Image], str], log: Callable[[str], None] = print,
                 stop: Callable[[], bool] = lambda: False, paused: Callable[[], bool] = lambda: False,
                 auto: AutoBattle | None = None, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep, debug: Path | None = None):
        self.device = device
        self.ocr = ocr
        self.classify = classify      # 整屏识别 → 界面名(和主循环同一套)
        self.log = log
        self.stop = stop
        self.paused = paused          # 暂停中照样看战斗(游戏停不下来),只是不点自动战斗
        self.auto = auto or AutoBattle()
        self.clock = clock
        self.sleep = sleep
        self.debug = debug
        self.saved = 0
        self.saved_miss = 0    # 颜色像横幅、文字没确认的存图数(核对为什么漏检用)
        self.saved_frames = 0  # 阵亡横幅那一刻的整张画面

    def _save(self, image: Image.Image, rows: tuple[int, int], label: str) -> None:
        if self.debug is None:
            return
        if label.startswith("候选"):
            if self.saved_miss >= DEBUG_CROPS:
                return
            self.saved_miss += 1
        elif self.saved >= DEBUG_CROPS:
            return
        W = image.size[0]
        a, b = rows
        crop = image.convert("RGB").crop((int(BANNER_OCR_X[0] * W), max(0, a - 10), int(BANNER_OCR_X[1] * W), b + 10))
        self.debug.mkdir(parents=True, exist_ok=True)
        crop.save(self.debug / f"{time.strftime('%H%M%S')}-{label}.jpg", quality=80)
        if not label.startswith("候选"):
            self.saved += 1

    def _save_frame(self, image: Image.Image, label: str) -> None:
        """阵亡横幅那一刻的整张画面(缩到 960 宽),核对检测对不对:是谁倒下、有没有同时漏掉别的横幅。"""
        if self.debug is None or self.saved_frames >= DEBUG_CROPS:
            return
        self.saved_frames += 1
        img = image.convert("RGB").copy()
        img.thumbnail((960, 540))
        self.debug.mkdir(parents=True, exist_ok=True)
        img.save(self.debug / f"{time.strftime('%H%M%S')}-{label}.jpg", quality=80)

    def run(self) -> BattleReport:
        rep = BattleReport()
        start = self.clock()
        next_av = next_progress = start
        last_check = start
        next_banner = start
        next_death = start
        in_death = False       # 同一条阵亡横幅还在屏幕上:必须先消失再出现才算下一次
        death_gone = 0
        marker_seen = start
        other_since: float | None = None
        pending_after: tuple[float, dict] | None = None   # 阵亡后要补读的行动值
        last_av: int | None = None
        next_auto = start
        off_frames = 0         # 连续几次看到「没开自动」
        while True:
            now = self.clock()
            rep.seconds = now - start
            if self.stop():
                rep.end = "stopped"
                return rep
            if rep.seconds > MAX_SECONDS:
                rep.end = "timeout"
                return rep
            image = self.device.grab().image
            # 阵亡横幅
            if in_death:
                if banner_rows(image) is not None:
                    death_gone = 0
                else:
                    death_gone += 1
                    if death_gone >= DEATH_GONE_FRAMES:
                        in_death = False
            elif now >= next_banner:
                rows = banner_rows(image)
                if rows is not None:
                    text = banner_text(image, self.ocr, rows)
                    if is_death(text):
                        in_death = True
                        death_gone = 0
                        if now >= next_death:
                            next_death = now + DEATH_GAP
                            death = {"t": round(rep.seconds, 1), "av": last_av, "after": None}
                            rep.deaths.append(death)
                            pending_after = (now + AV_AFTER_DEATH, death)
                            self._save(image, rows, "阵亡横幅")
                            self._save_frame(image, "阵亡横幅-全图")
                            self.log(f"战斗第 {rep.seconds:.0f} 秒:有角色阵亡(第 {len(rep.deaths)} 次)")
                    elif len(re.findall(r"[\u4e00-\u9fff]", text)) >= 4:   # 伤害数字、「超击破」之类的碎字不算提示
                        next_banner = now + BANNER_GAP
                        if len(rep.events) < MAX_EVENTS and all(SequenceMatcher(None, text, e).ratio() < 0.6
                                                                for e in rep.events):
                            rep.events.append(text)
                            self._save(image, rows, "战斗横幅")
                    else:
                        next_banner = now + MISS_GAP
                        rep.candidates += 1
                        self._save(image, rows, "候选")   # 颜色像、文字不是:存小图,回头查是特效还是真横幅
            # 行动值、进度
            if now >= next_av or (pending_after and now >= pending_after[0]):
                next_av = now + AV_EVERY
                av = read_action_value(image, self.ocr)
                if av is not None:
                    last_av = av
                    rep.curve.append((av, None))
                    rep.samples.append((round(rep.seconds, 1), av, None))
                    if pending_after and now >= pending_after[0]:
                        pending_after[1]["after"] = av
                        pending_after = None
            if now >= next_progress:
                next_progress = now + PROGRESS_EVERY
                progress = read_progress(self.ocr(image, PROGRESS_REGION))
                if progress is not None:
                    rep.curve.append((None, progress))
                    rep.samples.append((round(rep.seconds, 1), None, progress))
            # 自动战斗是切换按钮。暂停前的提示不算,准备点时必须用同一帧核对界面。
            try_auto = False
            if self.paused():
                off_frames = 0
            elif now >= next_auto and self.auto.clicks < AUTO_TRIES:
                next_auto = self.clock() + AUTO_EVERY
                off_frames = off_frames + 1 if auto_off(image) else 0
                if off_frames >= 2 and now >= self.auto.retry_at:
                    try_auto = True
                    off_frames = 0
            # 还在不在战斗
            if has_marker(image):
                marker_seen = now
            gone = now - marker_seen >= GONE_SECONDS
            if try_auto or (gone and now - last_check >= RECHECK) or now - last_check >= CHECK_EVERY:
                last_check = now
                screen = self.classify(image)
                if screen == "battle":
                    other_since = None
                    marker_seen = now
                    # 整屏识别期间可能已切到结算页或自动已开上。临点前必须对同一张新图
                    # 再认界面和提示,避免结算页残留提示把切换按钮关掉。
                    if try_auto:
                        fresh = self.device.grab().image
                        if (self.classify(fresh) == "battle" and auto_off(fresh)
                                and not self.paused() and not self.stop()):
                            self.device.click(*AUTO_TOGGLE)
                            self.auto.retry_at = self.clock() + AUTO_RETRY
                            self.auto.clicks += 1
                            rep.auto_clicks += 1
                            self.log(f"战斗第 {rep.seconds:.0f} 秒:游戏没开自动战斗,点开(第 {self.auto.clicks} 次)")
                elif screen == "other":
                    other_since = other_since or now
                    if now - other_since >= OTHER_SECONDS and now - marker_seen >= GONE_SECONDS:
                        rep.end = "gone"
                        return rep
                else:
                    rep.end = f"screen={screen}"
                    return rep
            self.sleep(max(0.0, POLL - (self.clock() - now)))
