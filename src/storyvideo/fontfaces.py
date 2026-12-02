"""字体集合（.ttc / .otc）里挑哪一个字面。

一个字体集合文件里装着好几个字面，不指定就用第 0 个。Linux 上最常见的中文字体 Noto CJK 的集合文件，
第 0 个字面是日文字形（JP），简体（SC）排在后面——「直」「骨」「门」这些字会按日文的写法画出来。macOS 的
苹方、宋体集合里也是港 / 台 / 简几个字面装在一起。Windows 的微软雅黑、宋体没有这个问题（两个字面都是简体）。

这里只做两件事：

* ``face_index``：按字面的家族名找简体那个；找不到（或不是集合）就是 0，行为和以前一样。
* ``drawtext_font``：ffmpeg 的 drawtext 只收文件路径、不能指定字面序号，所以要用的字面不是第 0 个时，
  把那个字面单独抽成一个字体文件放进缓存目录。抽取用 fontTools；没装就原样返回集合文件（字形退回
  第 0 个字面，和以前一样），并记一条日志说明怎么补上。

Pillow 画的字（插卡、画面文字、海报）走 ``load_font``。
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

COLLECTION_SUFFIXES = (".ttc", ".otc")
# 家族名里表示「简体中文」的写法：Noto Sans CJK SC / PingFang SC / Songti SC / Source Han Sans SC / …GB…
_SIMPLIFIED = re.compile(r"(?:^|[\s\-_])(?:SC|CN|GB\d*)(?:$|[\s\-_])|Simplified|简体", re.IGNORECASE)
_MAX_FACES = 64   # 集合里的字面数上限：苹方一个文件十几个，留足余量，防坏文件让循环停不下来


def is_collection(path: str | os.PathLike[str]) -> bool:
    return Path(path).suffix.lower() in COLLECTION_SUFFIXES


def _stamp(path: Path) -> tuple[str, int, int]:
    info = path.stat()
    return str(path), info.st_size, info.st_mtime_ns


@lru_cache(maxsize=64)
def _faces(stamp: tuple[str, int, int]) -> tuple[tuple[str, str], ...]:
    from PIL import ImageFont

    names: list[tuple[str, str]] = []
    for index in range(_MAX_FACES):
        try:
            family, style = ImageFont.truetype(stamp[0], 12, index=index).getname()
        except (OSError, ValueError):
            break
        names.append((str(family or ""), str(style or "")))
    return tuple(names)


def faces(path: str | os.PathLike[str]) -> tuple[tuple[str, str], ...]:
    """集合里每个字面的（家族名, 样式名）；不是集合、读不出来都返回空元组。"""

    target = Path(path)
    if not is_collection(target) or not target.is_file():
        return ()
    try:
        return _faces(_stamp(target))
    except OSError:
        return ()


def face_index(path: str | os.PathLike[str]) -> int:
    """要用的字面序号：家族名标着简体的那个（同家族有 Regular 就要 Regular）；没有就 0。"""

    listed = faces(path)
    simplified = [i for i, (family, _style) in enumerate(listed) if _SIMPLIFIED.search(family)]
    if not simplified:
        return 0
    if 0 in simplified:
        return 0   # 第 0 个本来就是简体：不动，免得同一个文件换了字重
    regular = [i for i in simplified if listed[i][1].strip().lower() in ("regular", "normal", "")]
    return (regular or simplified)[0]


def load_font(path: str | os.PathLike[str], size: int) -> Any:
    """``ImageFont.truetype`` 的替身：集合文件自动取简体字面。读不出来照样抛 OSError，由调用方翻成人话。"""

    from PIL import ImageFont

    return ImageFont.truetype(str(path), size, index=face_index(path))


def _cache_root() -> Path:
    from genkit.settings import cache_dir

    return cache_dir() / "fontfaces"


def drawtext_font(path: str | os.PathLike[str]) -> Path:
    """给 ffmpeg drawtext 用的字体文件：要用的字面是第 0 个就原样返回，否则抽成单字面文件（有缓存）。"""

    source = Path(path)
    index = face_index(source)
    if index == 0:
        return source
    try:
        from fontTools.ttLib import TTCollection
    except ImportError:
        logger.warning(
            "字体集合 %s 的第 0 个字面不是简体，字幕会按那个字面的字形画；"
            "装上 fonttools（pip install fonttools）后会自动改用简体字面",
            source.name,
        )
        return source
    stamp = _stamp(source)
    digest = hashlib.sha256(repr((stamp, index)).encode("utf-8")).hexdigest()[:16]
    target = _cache_root() / f"{source.stem}-{index}-{digest}.otf"
    if target.is_file() and target.stat().st_size > 0:
        return target
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(f"{target.name}.{os.getpid()}.part")
        collection = TTCollection(str(source), lazy=True)
        try:
            collection.fonts[index].save(str(partial))
        finally:
            collection.close()
        os.replace(partial, target)
    except Exception as exc:   # noqa: BLE001 —— 抽不出来不该让整条合成失败，退回集合文件
        logger.warning("从字体集合 %s 抽第 %d 个字面失败（%s），退回用整份集合", source.name, index, exc)
        return source
    return target


__all__ = ["COLLECTION_SUFFIXES", "is_collection", "faces", "face_index", "load_font", "drawtext_font"]
