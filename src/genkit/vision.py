"""给文本模型看图之前的准备：把一张本地图片缩小、重新编码成 JPEG，装进 ``ImageInput``。

为什么要缩：2K 首帧的 PNG 一张就是几 MB，base64 之后再涨三分之一，一次带三张就可能撞网关的请求体上限；
而多数多模态模型收到大图也会先在服务端缩到一千多像素再看，多发的像素只是白占流量。长边上限
``MAX_SIDE`` = 1536：竖屏 9:16 的首帧缩成 864×1536，手机屏、招牌上的字还读得出来，JPEG 85 质量下
一张大约 150–350 KB。比它小的图不放大。

重新编码的另一个作用是把元数据洗掉：新图只有像素，不带 EXIF、不带原文件名、不带本机路径。
"""

from __future__ import annotations

import io
from pathlib import Path

from .providers import ImageInput, ProviderCommandError

MAX_SIDE = 1536
JPEG_QUALITY = 85


def encode_image(source: str | Path | bytes, *, max_side: int = MAX_SIDE, quality: int = JPEG_QUALITY) -> ImageInput:
    """本地图片（路径或字节）→ 长边不超过 ``max_side`` 的 JPEG。读不出来抛 ``ProviderCommandError``（人话，不带路径）。"""

    from PIL import Image, UnidentifiedImageError

    try:
        raw = source if isinstance(source, (bytes, bytearray)) else Path(source).read_bytes()
        with Image.open(io.BytesIO(bytes(raw))) as opened:
            image = opened.convert("RGB")       # 透明底 / 调色板图一律压成 RGB；元数据不跟过来
    except (OSError, UnidentifiedImageError, ValueError) as exc:
        raise ProviderCommandError(f"图片读不出来（{type(exc).__name__}）——文件可能坏了，重新生成这张图再试") from exc
    longest = max(image.size)
    if longest > max_side > 0:
        scale = max_side / float(longest)
        image = image.resize((max(1, round(image.width * scale)), max(1, round(image.height * scale))), Image.LANCZOS)
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=int(quality), optimize=True)
    return ImageInput(buffer.getvalue(), "image/jpeg")


__all__ = ["MAX_SIDE", "JPEG_QUALITY", "encode_image"]
