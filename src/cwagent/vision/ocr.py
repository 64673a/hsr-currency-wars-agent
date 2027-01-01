"""文字识别(RapidOCR)。坐标全部归一化到 0~1,与截图分辨率无关。

Windows 上默认用显卡(DirectML,M7A 的默认做法)跑,用哪块显卡在网页设置里选(配置的 ocr 段);同一套检测参数下
显卡和 CPU 读出的文字逐框一致(2026-11-20 Windows 实测)。显卡初始化失败时退回 CPU。识别模型按填充宽度并批
(_GroupedRec):实机备战画面整屏一次从约 0.39 秒降到约 0.24 秒(2026-12-18,RTX 5060 Ti)。
同样的设置在进程里共用一个引擎:加载模型、初始化显卡都要时间,网页的只读截图不必每次重来。
"""

from __future__ import annotations

import hashlib
import logging
import re
import sys
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, replace

from PIL import Image, ImageDraw


@dataclass(frozen=True)
class TextBox:
    text: str
    x: float       # 中心点
    y: float
    w: float
    h: float
    score: float

    def __str__(self) -> str:
        return f"({self.x:.3f},{self.y:.3f}) {self.text}"


_ENGINES: dict[tuple[str, str | None], tuple[object, str]] = {}   # (设备, 显卡名字) →(引擎, 实际用的设备)
_BUILD = threading.Lock()
_RUN = threading.Lock()     # 同一个引擎不并发调用(DirectML 不支持同一会话并发推理)
_SETTINGS: dict = {"device": "gpu", "adapter": None}   # 配置里的 ocr 段(serve 启动、保存设置时更新)


def configure(device: str, adapter: str | None) -> None:
    """设置之后新建的 Ocr 用哪种设备、哪块显卡(已经建好的引擎不变,下一局开始时生效)。"""
    _SETTINGS.update(device=device, adapter=adapter)


def directml_available() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import onnxruntime

        return "DmlExecutionProvider" in onnxruntime.get_available_providers()
    except Exception:  # noqa: BLE001 - 装的不是带 DirectML 的 onnxruntime 就当没有
        return False


def _warmup_image() -> Image.Image:
    """预热用的图:第一次在显卡上跑要编译程序,带几个字才会把检测和识别都跑一遍。"""
    img = Image.new("RGB", (320, 96), "white")
    ImageDraw.Draw(img).text((20, 30), "0123 OCR", fill="black")
    return img.resize((640, 192))


def sample_frame() -> Image.Image:
    """测速用的 1920x1080 画面:四十来行字,识别量和备战界面差不多。"""
    from PIL import ImageFont

    img = Image.new("RGB", (1920, 1080), (30, 24, 48))
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.load_default(size=28)
    except TypeError:   # 没有 FreeType 时只有固定大小的点阵字
        font = ImageFont.load_default()
    for i in range(44):
        draw.text((60 + (i % 4) * 460, 40 + (i // 4) * 92), f"Lv.{i % 9 + 1}  {i * 7}/{i + 30}  G{i * 13}",
                  fill="white", font=font)
    return img


def _plain_dml_options() -> None:
    """rapidocr 把配置里的 dml_ep_cfg 原样(OmegaConf 的 DictConfig)交给 onnxruntime,onnxruntime 只认 dict,
    报错后悄悄退回 CPU(2026-11-20 Windows 实测,指定显卡编号时):转成普通 dict 再交。"""
    from rapidocr.inference_engine.onnxruntime import provider_config

    original = provider_config.ProviderConfig.dml_ep_cfg
    if getattr(original, "plain", False):
        return

    def dml_ep_cfg(self):
        return dict(original(self))

    dml_ep_cfg.plain = True
    provider_config.ProviderConfig.dml_ep_cfg = dml_ep_cfg


def _on_gpu(ocr) -> bool | None:
    """检测和识别两个模型实际是不是在 DirectML 上跑(onnxruntime 建不了时会退回 CPU 而不报错);看不出来时返回 None。"""
    try:
        return all(getattr(ocr, part).session.session.get_providers()[0] == "DmlExecutionProvider"
                   for part in ("text_det", "text_rec"))
    except Exception:  # noqa: BLE001 - rapidocr 内部结构变了就看不出来
        return None


class _GroupedRec:
    """识别模型的包装:把填充宽度相同的文字块并成一批推理,每块的输入张量与 rapidocr 原来的分批完全一样。

    rapidocr 按宽高比排序后每 rec_batch_num(6)块一批,批内补零到这一批最宽的那块(至少 320 宽)。一整屏
    四十来块就是七八次推理,显卡上每次的固定开销比算的时间还长(2026-12-18 Windows 实测:识别 210ms,
    并批后约 100ms)。这里先照原样分好「每块会被补到多宽」,再把同宽的块交给原识别器一次认完:同一组里
    最宽的那块一定在组里,所以原识别器算出的补零宽度不变,结果与原来逐字一致。"""

    def __init__(self, inner):
        self._inner = inner

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def __call__(self, args):
        import numpy as np
        from rapidocr.ch_ppocr_rec.typings import TextRecInput

        inner = self._inner
        size = inner.rec_batch_num
        imgs = [args.img] if isinstance(args.img, np.ndarray) else list(args.img)
        if args.return_word_box or len(imgs) <= size:
            return inner(args)
        ratios = np.array([im.shape[1] / float(im.shape[0]) for im in imgs])
        order = np.argsort(ratios)           # 与 rapidocr 同样的排序,分出同样的批
        _, height, width = inner.rec_image_shape[:3]
        groups: dict[float, list[int]] = {}
        for beg in range(0, len(imgs), size):
            chunk = [int(i) for i in order[beg:beg + size]]
            groups.setdefault(max(width / height, *(ratios[i] for i in chunk)), []).extend(chunk)
        txts, scores, words = [""] * len(imgs), [0.0] * len(imgs), [None] * len(imgs)
        elapse = 0.0
        out = None
        for members in groups.values():
            inner.rec_batch_num = len(members)
            try:
                out = inner(TextRecInput(img=[imgs[i] for i in members], return_word_box=False))
            finally:
                inner.rec_batch_num = size
            elapse += out.elapse or 0.0
            for k, i in enumerate(members):
                txts[i], scores[i], words[i] = out.txts[k], out.scores[k], out.word_results[k]
        return replace(out, imgs=imgs, txts=tuple(txts), scores=tuple(scores), word_results=tuple(words),
                       elapse=elapse)


def _group_rec(ocr) -> None:
    """让引擎的识别模型按填充宽度并批(见 _GroupedRec);rapidocr 内部结构变了就保持原样。"""
    load = getattr(ocr, "_load_rec_model", None)
    if load is None:
        return
    try:
        rec = load()
        if not isinstance(rec, _GroupedRec) and hasattr(rec, "rec_batch_num") and hasattr(rec, "rec_image_shape"):
            ocr.text_rec = _GroupedRec(rec)
    except Exception as e:  # noqa: BLE001 - 并不了批只是慢一点
        logging.getLogger(__name__).warning("文字识别没能按宽度并批,照原样分批:%s", e)


def engine(device: str = "gpu", adapter: str | None = None) -> tuple[object, str]:
    """进程里共用的识别引擎和它实际用的设备(「显卡:<名字>」或「CPU」)。

    device=gpu:用 DirectML 跑在名为 adapter 的显卡上(没指定或没有这块时选专用显存最大的);DirectML 不可用、
    初始化或预热失败时退回 CPU。device=cpu:只用 CPU。"""
    key = (device, adapter)
    with _BUILD:
        if key not in _ENGINES:
            logging.getLogger("RapidOCR").setLevel(logging.WARNING)
            from rapidocr import RapidOCR

            from .adapters import list_adapters, pick

            built = None
            if device == "gpu" and directml_available():
                chosen = pick(list_adapters(), adapter)
                params: dict = {"EngineConfig.onnxruntime.use_dml": True}
                if chosen is not None:
                    _plain_dml_options()
                    params["EngineConfig.onnxruntime.dml_ep_cfg"] = {"device_id": chosen.index}
                try:
                    gpu = RapidOCR(params=params)
                    gpu(_warmup_image(), use_det=True, use_cls=False, use_rec=True)
                    if _on_gpu(gpu) is False:
                        raise RuntimeError("onnxruntime 没能把模型放到显卡上")
                    built = (gpu, f"显卡:{chosen.name}" if chosen is not None else "显卡")
                except Exception as e:  # noqa: BLE001 - 显卡用不了就用 CPU,不影响对局
                    logging.getLogger(__name__).warning("文字识别用显卡(DirectML)初始化失败,改用 CPU:%s", e)
            _ENGINES[key] = built or (RapidOCR(), "CPU")
            _group_rec(_ENGINES[key][0])
        return _ENGINES[key]


class Ocr:
    def __init__(self, min_score: float = 0.55, device: str | None = None, adapter: str | None = None):
        """device / adapter 不给时按 configure() 设的(配置里的 ocr 段)。"""
        self.min_score = min_score
        self.device = device or _SETTINGS["device"]
        self.adapter = adapter if device else _SETTINGS["adapter"]
        self._engine = None

    def _get(self):
        if self._engine is None:
            self._engine = engine(self.device, self.adapter)[0]
        return self._engine

    @property
    def backend(self) -> str:
        """实际用的设备:「显卡:<名字>」或「CPU」(会先把引擎建好)。"""
        self._get()
        return engine(self.device, self.adapter)[1]

    def __call__(self, image: Image.Image, region: tuple[float, float, float, float] | None = None) -> list[TextBox]:
        """识别整张图或其中一个区域(x, y, 宽, 高,归一化)。返回的坐标仍相对整张图。"""
        img = image.convert("RGB")
        W, H = img.size
        ox = oy = 0.0
        if region:
            x, y, w, h = region
            box = (round(x * W), round(y * H), round((x + w) * W), round((y + h) * H))
            img = img.crop(box)
            ox, oy = box[0] / W, box[1] / H
        # 不做方向分类:游戏界面上没有倒着的字,分类器反而会把短数字判成倒置再翻过来认
        # (2026-11-18 那局「9/9」被认成「6/6」,3-4 到 3-7 上场人数一直报错)
        run = self._get()
        with _RUN:
            res = run(img, use_det=True, use_cls=False, use_rec=True)
        out: list[TextBox] = []
        if res.boxes is None:
            return out
        for pts, text, score in zip(res.boxes, res.txts, res.scores, strict=False):
            if score < self.min_score or not text.strip():
                continue
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            out.append(TextBox(text=text.strip(), x=ox + (min(xs) + max(xs)) / 2 / W, y=oy + (min(ys) + max(ys)) / 2 / H,
                               w=(max(xs) - min(xs)) / W, h=(max(ys) - min(ys)) / H, score=float(score)))
        out.sort(key=lambda b: (round(b.y, 2), b.x))
        return out

    def line(self, image: Image.Image, *, min_score: float = 0.9) -> str:
        """已定位的单行文字直接识别,避免检测器漏掉单个数字。"""
        run = self._get()
        with _RUN:
            res = run(image.convert("RGB"), use_det=False, use_cls=False, use_rec=True)
        return "".join(text for text, score in zip(res.txts or [], res.scores or [], strict=False)
                       if score >= max(self.min_score, min_score)).strip()


def find(boxes: list[TextBox], pattern: str, *, region: tuple[float, float, float, float] | None = None) -> TextBox | None:
    """第一个文字匹配正则 pattern(且中心落在 region 内)的框。"""
    rx = re.compile(pattern)
    for b in boxes:
        if region and not (region[0] <= b.x <= region[0] + region[2] and region[1] <= b.y <= region[1] + region[3]):
            continue
        if rx.search(b.text):
            return b
    return None


def has(boxes: list[TextBox], *patterns: str) -> bool:
    return all(find(boxes, p) for p in patterns)


class Aliased:
    """把界面文字里的别名换成知识库里的名字后再交出去,其余照原样。开拓者在商店、补给、角色详情里显示的是
    玩家自己取的名字(M7A 也要用户配置这个名字:currencywars_remembrance_trailblazer_name)。"""

    def __init__(self, ocr, aliases: dict[str, str]):
        self.ocr = ocr
        self.aliases = {k.strip(): v for k, v in aliases.items() if k.strip()}

    def __call__(self, image: Image.Image, region: tuple[float, float, float, float] | None = None) -> list[TextBox]:
        boxes = self.ocr(image, region) if region is not None else self.ocr(image)
        return self.resolve(boxes)

    def resolve(self, boxes: list[TextBox]) -> list[TextBox]:
        """同一帧可先用原文检查安全,再把角色名换成知识库里的名字。"""
        if not self.aliases:
            return boxes
        return [replace(b, text=self.aliases[b.text]) if b.text in self.aliases else b for b in boxes]

    def line(self, image: Image.Image, *, min_score: float = 0.9) -> str:
        text = self.ocr.line(image, min_score=min_score)
        return self.aliases.get(text, text)


CACHE_SIZE = 128              # 识别结果缓存的条数
CACHE_LINE_PIXELS = 120_000   # line() 只缓存这么大以内的小图(已裁好的单行数字)


class Timed:
    """记下识别了几次、一共用了多久(每一步的耗时统计用),识别本身原样转给被包的 OCR。

    像素完全一样的图(或同一块区域)再识别时直接用上次的结果:同一帧里几处代码各自读同一块(金币、商店、HUD)
    很常见,识别对同样的像素结果也一样,所以没有副作用。键是图的尺寸、模式、区域和像素摘要,不留整张画面;
    只缓存识别出东西的结果,最多 CACHE_SIZE 条。只对内置的 OCR 生效(测试里的假识别器按外部状态返回结果)。"""

    def __init__(self, ocr):
        self.ocr = ocr
        self.calls = 0
        self.seconds = 0.0
        self.hits = 0        # 用了缓存的次数(不算进 calls / seconds)
        self.phases = None   # 主循环的分阶段计时(orchestrator/phase_timing.py),有就把每次识别记成「ocr」阶段
        inner = ocr.ocr if isinstance(ocr, Aliased) else ocr
        self._cacheable = isinstance(inner, Ocr)
        self._cache: OrderedDict[tuple, tuple[TextBox, ...] | str] = OrderedDict()

    def _start(self) -> float:
        if self.phases is not None:
            self.phases.begin("ocr")
        return time.perf_counter()

    def _count(self, started: float, hit: bool = False) -> None:
        if hit:
            self.hits += 1
        else:
            self.calls += 1
            self.seconds += time.perf_counter() - started
        if self.phases is not None:
            self.phases.end()

    def _key(self, kind: str, image: Image.Image, extra, region=None) -> tuple | None:
        if not self._cacheable:
            return None
        source = image
        if region is not None:
            W, H = image.size
            x, y, w, h = region
            source = image.crop((round(x * W), round(y * H), round((x + w) * W), round((y + h) * H)))
        elif kind == "line" and image.width * image.height > CACHE_LINE_PIXELS:
            return None
        digest = hashlib.blake2b(source.tobytes(), digest_size=16).digest()
        return kind, image.size, image.mode, tuple(region) if region is not None else None, extra, digest

    def _cached(self, key: tuple | None):
        if key is None or key not in self._cache:
            return None
        self._cache.move_to_end(key)
        return self._cache[key]

    def _save(self, key: tuple | None, value) -> None:
        if key is None or not value:
            return
        self._cache[key] = value
        self._cache.move_to_end(key)
        while len(self._cache) > CACHE_SIZE:
            self._cache.popitem(last=False)

    def __call__(self, image: Image.Image, region: tuple[float, float, float, float] | None = None) -> list[TextBox]:
        started = self._start()
        hit = False
        try:
            key = self._key("boxes", image, None, region)
            cached = self._cached(key)
            if cached is not None:
                hit = True
                return list(cached)
            boxes = self.ocr(image, region) if region is not None else self.ocr(image)
            self._save(key, tuple(boxes))
            return boxes
        finally:
            self._count(started, hit)

    def line(self, image: Image.Image, *, min_score: float = 0.9) -> str:
        started = self._start()
        hit = False
        try:
            key = self._key("line", image, min_score)
            cached = self._cached(key)
            if cached is not None:
                hit = True
                return cached
            text = self.ocr.line(image, min_score=min_score)
            self._save(key, text)
            return text
        finally:
            self._count(started, hit)
