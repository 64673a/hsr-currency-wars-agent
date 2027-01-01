"""安全闸:认出抽卡、商城、充值界面,或开局后离开了对局,就强制停止、保留现场(设计文档 7.1)。

- 抽卡、商城、充值、无名勋礼:任何时候都不在本程序的操作路径上(开局导航只经过大世界、手机菜单、星际和平指南、
  货币战争首页),出现就说明点错了。2026-12-14 issue #5:外部用户的一局里模型误退出对局后在局外连点,
  进了无名勋礼的付费页,弹出 ¥68 的扫码支付框。
- 开局后又回到局外(大世界、手机菜单、指南、货币战争首页、模式菜单、难度选择):继续交给模型只会越点越远。
  续局和重开只在开局前处理(loop.py 的 mode_resume)。

判据都要求「只在这些页面上出现」:手机菜单里有「跃迁」「商城」「无名勋礼」的入口文字,开局导航要经过手机菜单,
所以标题文字只认页面左上角,入口模板沿用开局导航的位置限制。
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import replace
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from ..device import UserInterrupt
from ..vision.files import imread
from ..vision.ocr import TextBox, find
from . import entry

ASSETS = Path(__file__).resolve().parents[1] / "assets" / "m7a" / "safety"
MATCH = 0.88

# 不认「¥数字」:战斗左侧行动值条的沙漏图标常被读成「¥」「￥」(109 局记录里 26 次,如「￥089」),也不认单独的「支付」
# (投资策略说明里有「支付金币」这类说法)
PAYMENT = r"扫码支付|微信支付|支付宝"
PRICE = re.compile(r"[¥￥Y]\d+\.\d{2}")
# 商城、充值、无名勋礼付费档的商品名
STORE = r"古老梦华|列车补给凭证|星琼兑换|无名客的荣勋|无名客的奖章"
WARP_BUTTON = r"^跃迁[×xX*](1|10)$"                  # 跃迁页底部「跃迁 ×1」「跃迁 ×10」
TITLE = r"^(跃迁|商城|无名勋礼)$"
TITLE_REGION = (0.0, 0.0, 0.25, 0.12)                # 系统页面左上角的标题(手机菜单里的同名入口不在这里)
PAGES = {"warp": "跃迁(抽卡)", "pass_reward": "无名勋礼", "pass_mission": "无名勋礼"}

LEFT_SCREENS = {"home": "货币战争首页", "mode_select": "货币战争模式菜单", "mode_resume": "货币战争模式菜单",
                "abandon_confirm": "货币战争模式菜单", "difficulty": "难度选择"}
LEFT_PAGES = {"world": "大世界", "phone_guide": "手机菜单", "guide2": "星际和平指南", "guide3": "星际和平指南",
              "guide4": "星际和平指南", "guide5": "星际和平指南", "guide5_tab": "星际和平指南",
              "homepage": "货币战争首页", "click_enter": "游戏登录页"}


class SafetyStop(UserInterrupt):
    """穿过操作失败重试和宏的异常处理,把触发安全闸的那一帧交回主循环。"""

    def __init__(self, reason: str, screen: str, image: Image.Image, boxes: list[TextBox]):
        super().__init__(reason)
        self.screen, self.image, self.boxes = screen, image, boxes


class GuardedDevice:
    """所有执行器共用。只在真正发输入前复查,不打断已按下的点击或拖拽。"""

    def __init__(self, device, before_input: Callable[[], None]):
        self._device = device
        self._before_input = before_input

    def __getattr__(self, name):
        op = getattr(self._device, name)   # 保留 move、手柄等可选能力的 hasattr 判断
        if name not in ("click", "move", "drag", "scroll", "key", "pad_enter", "pad_press",
                        "pad_press_triggers", "pad_exit"):
            return op

        def guarded(*args, **kwargs):
            self._before_input()
            return op(*args, **kwargs)
        return guarded


@lru_cache(maxsize=1)
def templates() -> dict[str, np.ndarray]:
    return {p.stem: imread(str(p)) for p in ASSETS.glob("*.png")}


def _pages(image: Image.Image) -> list[str]:
    picture = cv2.cvtColor(np.asarray(image.convert("RGB").resize((1920, 1080))), cv2.COLOR_RGB2BGR)
    out = []
    for name, template in templates().items():
        if template is None:
            continue
        _, score, _, _ = cv2.minMaxLoc(cv2.matchTemplate(picture, template, cv2.TM_CCOEFF_NORMED))
        if score >= MATCH:
            out.append(name)
    return out


def _fragments(boxes: list[TextBox]) -> list[TextBox]:
    """仅供安全闸匹配。保留单框,另试同一行紧邻的两个框,不跨行、跨栏拼字。"""
    parts = sorted((replace(b, text="".join(b.text.split())) for b in boxes), key=lambda b: b.x)
    out = parts.copy()
    for i, left in enumerate(parts):
        for right in parts[i + 1:]:
            if abs(left.y - right.y) > min(left.h, right.h) * 0.4:
                continue
            gap = right.x - left.x - (left.w + right.w) / 2
            if -0.005 <= gap <= 0.015:
                out.append(replace(left, text=left.text + right.text, x=(left.x + right.x) / 2))
            break
    return out


def forbidden(screen: str, image: Image.Image | None, boxes: list[TextBox]) -> str | None:
    """抽卡、商城、充值界面:返回认出的依据,否则返回 None。文字每步都查;模板只在认不出的界面(other)上比,
    货币战争自己的界面不用花这个时间。"""
    boxes = _fragments(boxes)
    if (b := find(boxes, PAYMENT)) is not None:
        return f"支付界面(「{b.text}」)"
    if (b := find(boxes, STORE)) is not None:
        return f"商城或充值界面(「{b.text}」)"
    # 缺少商品名时,要求独立的两位小数金额和相邻的获取按钮同时出现。¥ 有时被读成 Y。
    for price in boxes:
        if PRICE.fullmatch(price.text) and any(b.text == "立即获取" and abs(b.x - price.x) < 0.08
                                               and abs(b.y - price.y) < 0.10 for b in boxes):
            return f"付费界面(「{price.text}」「立即获取」)"
    if (b := find(boxes, WARP_BUTTON)) is not None:
        return f"跃迁(抽卡)界面(「{b.text}」)"
    if (b := find(boxes, TITLE, region=TITLE_REGION)) is not None:
        return f"{b.text}界面"
    if screen == "other" and image is not None and image.width >= 640:
        for name in _pages(image):
            return f"{PAGES[name]}界面"
    return None


def left_run(screen: str, image: Image.Image | None, boxes: list[TextBox]) -> str | None:
    """开局后认出已经回到局外:返回是哪个界面,否则返回 None。只对开局后调用。"""
    if screen in LEFT_SCREENS:
        return LEFT_SCREENS[screen]
    if screen != "other":
        return None
    if entry.guide_tab(boxes) and entry.participate(boxes):
        return "星际和平指南"
    menu = {b.text for b in boxes if 0.65 <= b.x <= 0.95 and 0.25 <= b.y <= 0.96}
    if "星际和平指南" in menu and len(menu & {"跃迁", "商城", "无名勋礼"}) >= 2:
        return "手机菜单"
    if image is None or image.width < 640:
        return None
    for name, (x, y) in entry.targets(image).items():
        if name == "world" and not (x < 0.1 and y < 0.1):
            continue
        if name == "phone_guide" and not (0.65 <= x <= 0.95 and 0.25 <= y <= 0.96):   # 同开局导航
            continue
        if name in LEFT_PAGES:
            return LEFT_PAGES[name]
    return None


def check(screen: str, image: Image.Image | None, boxes: list[TextBox], *, in_run: bool) -> str | None:
    """要强制停止时返回给人看的原因。"""
    if screen == "battle":
        return None
    why = forbidden(screen, image, boxes)
    if why:
        return f"认出{why},已强制停止,没有再操作;请人工处理"
    if in_run and (where := left_run(screen, image, boxes)):
        return f"开局后离开了对局(现在在{where}),已强制停止,没有再操作;请人工处理"
    return None
