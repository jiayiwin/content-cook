"""
Content Cook 宣传视频生产脚本
目标格式：1080×1920，24fps，约 2 分半（12 段，每段至少 8–13 秒，旁白更长时跟着旁白走）

运行：
    python scripts/build_promo.py                        # 用仓库里现成的界面截图（assets/promo/ui_*.jpg）
    python scripts/build_promo.py --screenshots <目录>    # 先用这个目录里的新截图换掉界面图，再出片

--screenshots 目录里按这四个名字放图（png / jpg 都行，缺哪张就沿用仓库里现成的那张）：
    home      工作台首页
    estimate  生成前的预估确认框
    shots     短剧项目的镜头列表
    tasks     任务中心
截图请用随程序附带的示例项目来截，不要带上自己的作品、账号或本机路径——这些图会进仓库。

素材卡片写回 assets/promo/；旁白音频、分段和成片写在数据目录的 output/story_video/CC-PROMO-V1/ 下，不入库。
旁白用 Edge TTS（联网、免费），需要 PATH 里有 ffmpeg。
"""
from __future__ import annotations

import argparse
import math
import shutil
import subprocess
import sys
from pathlib import Path

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:
    sys.exit("需要 Pillow：pip install Pillow")

try:
    import edge_tts  # noqa: F401  （只确认装了；旁白走它的命令行）
except ImportError:
    sys.exit("需要 edge-tts：pip install edge-tts")

# ---------------------------------------------------------------------------
# 路径常量
# ---------------------------------------------------------------------------
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from genkit.paths import code_root, data_root  # noqa: E402

ASSETS = code_root() / "assets" / "promo"                          # 入库的素材卡片与界面图
OUT    = data_root() / "output" / "story_video" / "CC-PROMO-V1"    # 旁白、分段、成片：用户数据，不入库
AUDIO  = OUT / "audio"
SEGS   = OUT / "segments"

W, H = 1080, 1920
FPS = 24

# 字体：按顺序取第一个存在的（Windows 微软雅黑 / macOS 苹方 / Linux Noto CJK）；等宽字体只用来画命令行
FONTS_BOLD = [
    "C:/Windows/Fonts/msyhbd.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
]
FONTS_NORMAL = [
    "C:/Windows/Fonts/msyh.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
]
FONTS_MONO = [
    "C:/Windows/Fonts/consola.ttf",
    "/System/Library/Fonts/Menlo.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
]
ACCENT   = (255, 84, 32)   # #FF5420
FG       = (245, 244, 238) # #F5F4EE
FG_SUB   = (156, 155, 149) # #9C9B95
BG_DARK  = (12, 12, 11)    # #0C0C0B

# ---------------------------------------------------------------------------
# 旁白脚本
# ---------------------------------------------------------------------------
NARRATION = {
    "s2":      "AI 写稿一个地方，AI 画图另一个地方，配音再跳第三个，合成视频再开剪辑软件——忙了一整天，片子还没出。",
    "s3":      "Content Cook。一个本地运行的 AI 创作工作台，十个模块，从选题、剧本到交付包，全流程在一个地方。",
    "local":   "剧本、素材、账本，全在你自己的电脑上。密钥不过中间服务器，数据不出本机——整个工作台是你的，不是别人的。",
    "s4":      "每次生成之前，先给你一张账单——发几条请求，花多少钱，哪些已经有结果可以复用。估算变了系统会拒绝，不会偷偷多发。",
    "ledger":  "每次提交前先写账本，程序崩了也不会重复发请求。同一镜同一提示词出过结果了，直接复用——省钱的不只是预估，是整套机制。",
    "s5":      "三道人工审核关卡，每道通过才继续花后续的钱。配音台词自动核查，字幕错误率超标会自动拦截——不靠人眼一遍遍看。",
    "version": "改了台词或角色描述，系统逐镜比较，只重出受影响的那几镜。上次花钱生成的结果，直接带到新版本——不全部重跑。",
    "postprod":"旁白、字幕、配乐、插卡，全是后期层。制作进行中随时能改，不动生成请求，不多花一分钱。",
    "models":  "文本、生图、语音、视频、配乐，五类模型各接各的。OpenAI 接口、本机的 Ollama、ComfyUI 都能接——不改代码，只换配置。",
    "s6":      "一条命令，从规格文件跑到交付包。崩了可以断点续跑，所有花过的钱都记在台账里，重启不重复扣费。",
    "install": "克隆仓库，pip 装好，一条命令启动，本地窗口打开就能用。不需要 Docker，不需要显卡。",
    "s7":      "MIT 开源，代码完全透明，GitHub 免费获取。",
}

# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------

def run(cmd: list[str], desc: str = "") -> None:
    print(f"  → {desc or ' '.join(cmd[:4])}")
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"    [stderr] {result.stderr[-400:]}")
        raise RuntimeError(f"命令失败: {cmd[0]}")


def _first_font(candidates: list[str], size: int) -> ImageFont.FreeTypeFont:
    for path in candidates:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default()


def audio_seconds(path: Path) -> float:
    result = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                            capture_output=True, text=True)
    try:
        return float(result.stdout.strip())
    except ValueError:
        return 0.0


def font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    return _first_font(FONTS_BOLD if bold else FONTS_NORMAL, size)


def scale_to_fit(img: Image.Image, max_w: int, max_h: int) -> Image.Image:
    """等比缩放，不超过 max_w × max_h"""
    r = min(max_w / img.width, max_h / img.height)
    return img.resize((int(img.width * r), int(img.height * r)), Image.LANCZOS)


def center_on_dark(img: Image.Image, w: int = W, h: int = H,
                   bg: tuple = BG_DARK) -> Image.Image:
    """把 img 居中贴在深色 w×h 画布上"""
    canvas = Image.new("RGB", (w, h), bg)
    x = (w - img.width) // 2
    y = (h - img.height) // 2
    canvas.paste(img, (x, y))
    return canvas


def wrap_text(draw: ImageDraw.ImageDraw, text: str, font_obj: ImageFont.FreeTypeFont,
              max_width: int) -> list[str]:
    """按最大宽度自动换行（每个汉字一个字符宽）"""
    lines: list[str] = []
    current = ""
    for ch in text:
        test = current + ch
        bbox = draw.textbbox((0, 0), test, font=font_obj)
        if bbox[2] > max_width and current:
            lines.append(current)
            current = ch
        else:
            current = test
    if current:
        lines.append(current)
    return lines


# ---------------------------------------------------------------------------
# 步骤 1：复制截图素材，转换为竖版背景图
# ---------------------------------------------------------------------------

def prepare_screenshots(source: Path | None) -> None:
    print("\n[1/7] 准备截图素材")
    if source is None:
        print("  没给 --screenshots，沿用 assets/promo/ 里现成的界面图")
        return
    ss_map = {
        "ui_home.jpg":     "home",       # 首页
        "ui_estimate.jpg": "estimate",   # 预估确认弹窗
        "ui_review.jpg":   "shots",      # 镜头列表
        "ui_tasks.jpg":    "tasks",      # 任务中心
    }
    for dest_name, stem in ss_map.items():
        src = next((source / f"{stem}{ext}" for ext in (".png", ".jpg", ".jpeg") if (source / f"{stem}{ext}").exists()), None)
        dest = ASSETS / dest_name
        if src is None:
            print(f"  ⚠ {source} 里没有 {stem}.png / .jpg，沿用现成的 {dest_name}")
            continue
        img = Image.open(src).convert("RGB")
        # 缩放到最大宽 1080，居中放在 1080×1920 暗色画布
        scaled = scale_to_fit(img, W, H - 300)
        canvas = center_on_dark(scaled)
        canvas.save(dest, quality=95)
        print(f"  ✓ {dest_name}  ({img.width}×{img.height} → 1080×1920)")


# ---------------------------------------------------------------------------
# 步骤 2：生成 S1 / S7 标题卡图片
# ---------------------------------------------------------------------------

def make_title_cards() -> None:
    print("\n[2/7] 渲染标题卡")

    # S1 HOOK
    img = Image.new("RGB", (W, H), BG_DARK)
    draw = ImageDraw.Draw(img)
    f56 = font(56, bold=True)
    f52 = font(52, bold=True)
    line1 = "做一条短视频，"
    line2 = "你要开几个网站？"
    # line1 白色，line2 橙色
    b1 = draw.textbbox((0, 0), line1, font=f56)
    b2 = draw.textbbox((0, 0), line2, font=f52)
    total_h = (b1[3] - b1[1]) + 24 + (b2[3] - b2[1])
    y = (H - total_h) // 2 - 60
    draw.text(((W - (b1[2] - b1[0])) // 2, y), line1, font=f56, fill=FG)
    y += (b1[3] - b1[1]) + 24
    draw.text(((W - (b2[2] - b2[0])) // 2, y), line2, font=f52, fill=ACCENT)
    img.save(ASSETS / "title_hook.png")
    print("  ✓ title_hook.png")

    # S7 CTA
    img = Image.new("RGB", (W, H), BG_DARK)
    draw = ImageDraw.Draw(img)
    f60 = font(60, bold=True)
    f32 = font(32)
    f24 = font(24)
    lines_cta = [
        ("Content Cook",                    f60, ACCENT),
        ("MIT 开源，免费使用",              f32, FG),
        ("github.com/aviorAlon/content-cook", f24, FG_SUB),
    ]
    heights = [draw.textbbox((0, 0), t, font=f)[3] - draw.textbbox((0, 0), t, font=f)[1]
               for t, f, _ in lines_cta]
    gaps = [32, 20]
    total_h = sum(heights) + sum(gaps)
    y = (H - total_h) // 2
    for i, (text, f, color) in enumerate(lines_cta):
        b = draw.textbbox((0, 0), text, font=f)
        draw.text(((W - (b[2] - b[0])) // 2, y), text, font=f, fill=color)
        y += heights[i] + (gaps[i] if i < len(gaps) else 0)
    img.save(ASSETS / "title_cta.png")
    print("  ✓ title_cta.png")


# ---------------------------------------------------------------------------
# 步骤 3：生成 S2「混乱桌面」占位帧（深色 + 散乱工具名）
# ---------------------------------------------------------------------------

def make_chaos_frame() -> None:
    print("\n[3/7] 渲染 S2 混乱桌面帧（代替 AI 生成）")
    import random
    random.seed(42)

    img = Image.new("RGB", (W, H), (8, 8, 7))
    draw = ImageDraw.Draw(img)

    tools = [
        "ChatGPT", "MidJourney", "Runway", "Pika",
        "剪映", "CapCut", "ElevenLabs", "Suno",
        "Stable Diffusion", "DALL·E", "Kling", "Hailuo",
        "Canva", "Adobe Premiere", "DaVinci", "FFmpeg",
        "Notion", "腾讯文档", "语雀", "石墨文档",
    ]
    colors = [(120, 100, 80), (90, 85, 75), (100, 95, 85), (110, 90, 70)]
    for _ in range(80):
        t = random.choice(tools)
        sz = random.randint(18, 36)
        f = font(sz)
        x = random.randint(20, W - 200)
        y = random.randint(60, H - 80)
        c = random.choice(colors)
        draw.text((x, y), t, font=f, fill=c)

    # 中心光晕（蓝白，模拟屏幕辉光）
    for radius in range(300, 0, -20):
        alpha = int((300 - radius) * 0.08)
        draw.ellipse(
            [(W // 2 - radius, H // 2 - radius),
             (W // 2 + radius, H // 2 + radius)],
            outline=(80, 100, 140, alpha),
        )

    # 中心大字
    fc = font(44, bold=True)
    msg = "15 个 AI 工具"
    b = draw.textbbox((0, 0), msg, font=fc)
    draw.text(((W - (b[2] - b[0])) // 2, H // 2 - 60), msg, font=fc,
              fill=(180, 170, 160))
    msg2 = "一天还没出片"
    b2 = draw.textbbox((0, 0), msg2, font=fc)
    draw.text(((W - (b2[2] - b2[0])) // 2, H // 2 + 20), msg2, font=fc,
              fill=(160, 90, 60))

    img.save(ASSETS / "chaos_bg.jpg", quality=90)
    print("  ✓ chaos_bg.jpg")


# ---------------------------------------------------------------------------
# 步骤 3b：生成概念说明卡片（本地隐私 / 版本 / 后期层 / 多模型 / 安装）
# ---------------------------------------------------------------------------

def _info_card(filename: str, heading: str, body: str, sub: str = "") -> None:
    """深色背景概念卡：橙色标题 + 白色正文 + 灰色副文"""
    img = Image.new("RGB", (W, H), BG_DARK)
    draw = ImageDraw.Draw(img)
    f_h = font(52, bold=True)
    f_b = font(36)
    f_s = font(28)

    bh = draw.textbbox((0, 0), heading, font=f_h)
    h_w, h_h = bh[2] - bh[0], bh[3] - bh[1]
    body_lines = wrap_text(draw, body, f_b, W - 120)
    sub_lines = sub.split("\n") if sub else []

    gap = 40
    total_h = h_h + gap
    for ln in body_lines:
        lb = draw.textbbox((0, 0), ln, font=f_b)
        total_h += lb[3] - lb[1] + 12
    if sub_lines:
        total_h += gap
        for ln in sub_lines:
            ls = draw.textbbox((0, 0), ln, font=f_s)
            total_h += ls[3] - ls[1] + 8

    y = (H - total_h) // 2
    draw.text(((W - h_w) // 2, y), heading, font=f_h, fill=ACCENT)
    y += h_h + gap

    for ln in body_lines:
        lb = draw.textbbox((0, 0), ln, font=f_b)
        draw.text(((W - (lb[2] - lb[0])) // 2, y), ln, font=f_b, fill=FG)
        y += lb[3] - lb[1] + 12

    if sub_lines:
        y += gap
        for ln in sub_lines:
            ls = draw.textbbox((0, 0), ln, font=f_s)
            draw.text(((W - (ls[2] - ls[0])) // 2, y), ln, font=f_s, fill=FG_SUB)
            y += ls[3] - ls[1] + 8

    img.save(ASSETS / filename)
    print(f"  ✓ {filename}")


def _install_card(filename: str) -> None:
    """仿终端风格的安装命令卡"""
    img = Image.new("RGB", (W, H), (8, 8, 7))
    draw = ImageDraw.Draw(img)

    box_x, box_y, box_w, box_h = 60, 680, W - 120, 460
    draw.rectangle([box_x, box_y, box_x + box_w, box_y + box_h],
                   fill=(18, 20, 18), outline=(50, 50, 44), width=2)
    for i, c in enumerate([(195, 75, 75), (195, 155, 75), (75, 175, 75)]):
        cx = box_x + 22 + i * 32
        draw.ellipse([cx, box_y + 16, cx + 14, box_y + 30], fill=c)

    f_m = _first_font(FONTS_MONO, 26)

    # 与 README 的安装步骤一致：目前只支持在克隆目录里可编辑安装，没有 PyPI 包
    cmd_lines = [
        ("$ git clone https://github.com/aviorAlon/content-cook.git", (140, 220, 140)),
        ('$ pip install -e ".[desktop]"',                             (140, 220, 140)),
        ("$ storystudio",                                             ACCENT),
    ]
    y = box_y + 90
    for text, color in cmd_lines:
        draw.text((box_x + 32, y), text, font=f_m, fill=color)
        bm = draw.textbbox((0, 0), text, font=f_m)
        y += bm[3] - bm[1] + 44

    f_h = font(50, bold=True)
    heading = "克隆 · 安装 · 启动"
    bh = draw.textbbox((0, 0), heading, font=f_h)
    draw.text(((W - (bh[2] - bh[0])) // 2, box_y - 110), heading, font=f_h, fill=ACCENT)

    f_s = font(28)
    sub = "不需要 Docker  不需要显卡"
    bs = draw.textbbox((0, 0), sub, font=f_s)
    draw.text(((W - (bs[2] - bs[0])) // 2, box_y + box_h + 44), sub, font=f_s, fill=FG_SUB)

    img.save(ASSETS / filename)
    print(f"  ✓ {filename}")


def make_info_cards() -> None:
    print("\n[4/7] 渲染概念说明卡")
    _info_card("local_card.png",
               heading="数据不出本机",
               body="剧本、素材、账本，全在你自己的电脑上",
               sub="密钥不过中间服务器\n整个工作台是你的，不是别人的")
    _info_card("version_card.png",
               heading="只重出受影响的镜",
               body="改了台词 → 逐镜对比 → 只重出相关镜",
               sub="上次花钱生成的结果直接复用\n不全部重跑，不重复扣费")
    _info_card("postprod_card.png",
               heading="后期层",
               body="旁白  •  字幕  •  配乐  •  插卡",
               sub="制作进行中随时改\n不动生成请求  不多花一分钱")
    _info_card("models_card.png",
               heading="五类模型，各接各的",
               body="文本  生图  语音  视频  配乐",
               sub="OpenAI 接口 / Ollama / ComfyUI\n不改代码，只换配置")
    _install_card("install_card.png")


# ---------------------------------------------------------------------------
# 步骤 4：生成旁白 MP3
# ---------------------------------------------------------------------------

def _tts(key: str, text: str) -> None:
    out = AUDIO / f"{key}.mp3"
    if out.exists():
        print(f"  ✓ {key}.mp3（已存在，跳过）")
        return
    edge_cli = shutil.which("edge-tts") or shutil.which("edge-tts.exe")
    if not edge_cli:
        edge_cli = Path(sys.executable).parent / "Scripts" / "edge-tts.exe"
    if not Path(str(edge_cli)).exists():
        edge_cli = Path(sys.executable).parent / "edge-tts.exe"
    cmd = [
        str(edge_cli),
        "--voice", "zh-CN-YunxiNeural",
        "--rate=-4%",
        "--pitch=-4Hz",
        "--text", text,
        "--write-media", str(out),
    ]
    run(cmd, f"TTS {key}")
    print(f"  ✓ {key}.mp3")


def gen_voiceover() -> None:
    print("\n[5/7] 生成旁白音频（Edge TTS CLI）")
    for k, v in NARRATION.items():
        _tts(k, v)
    # 重编码保证 MP3 可 seek（edge-tts 输出的流式 MP3 ffmpeg 读不了）
    for k in NARRATION:
        mp3 = AUDIO / f"{k}.mp3"
        raw = AUDIO / f"{k}_raw.mp3"
        if raw.exists():
            continue  # 已经重编码过
        fixed = AUDIO / f"{k}_fixed.mp3"
        cmd = ["ffmpeg", "-y", "-i", str(mp3),
               "-c:a", "libmp3lame", "-b:a", "128k", str(fixed)]
        run(cmd, f"重编码 {k}_fixed.mp3")
        mp3.rename(raw)
        fixed.rename(mp3)


# ---------------------------------------------------------------------------
# 步骤 5：把每张静态图 + 音频合成成对应的视频片段
# ---------------------------------------------------------------------------

def image_to_seg(src_img: Path, seg_name: str, duration: int,
                 audio: Path | None = None,
                 zoom: bool = False,
                 audio_delay: float = 0.5) -> Path:
    """把一张图转成 MP4 片段，可选叠音频。duration 是最短时长：旁白比它长就把这一段拉长到旁白说完，不截句尾"""
    out = SEGS / f"{seg_name}.mp4"
    if audio and audio.exists():
        duration = max(duration, math.ceil(audio_delay + audio_seconds(audio) + 0.3))
    # 视频滤镜：等比缩放到 1080×1920，轻微缩放进来（Ken Burns）
    if zoom:
        vf = (f"scale={W}:{H}:force_original_aspect_ratio=decrease,"
              f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:color=black,"
              f"zoompan=z='min(zoom+0.0004,1.04)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
              f":d={duration * FPS}:fps={FPS}:s={W}x{H}")
    else:
        vf = (f"scale={W}:{H}:force_original_aspect_ratio=decrease,"
              f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:color=black")

    if audio and audio.exists():
        # apad 把旁白音频补到视频等长，避免音频比视频短
        fc = (f"[0:v]{vf},fps={FPS}[v];"
              f"[1:a]adelay={int(audio_delay*1000)}|{int(audio_delay*1000)},"
              f"apad=whole_dur={duration}[a]")
        cmd = [
            "ffmpeg", "-y",
            "-loop", "1", "-i", str(src_img),
            "-i", str(audio),
            "-filter_complex", fc,
            "-map", "[v]", "-map", "[a]",
            "-t", str(duration),
            "-c:v", "libx264", "-preset", "fast", "-crf", "23",
            "-c:a", "aac", "-b:a", "128k",
            "-pix_fmt", "yuv420p",
            str(out),
        ]
    else:
        # 纯静音段，用 anullsrc 补齐
        fc = (f"[0:v]{vf},fps={FPS}[v];"
              f"anullsrc=r=44100:cl=stereo[a]")
        cmd = [
            "ffmpeg", "-y",
            "-loop", "1", "-i", str(src_img),
            "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
            "-filter_complex", f"[0:v]{vf},fps={FPS}[v]",
            "-map", "[v]", "-map", "1:a",
            "-t", str(duration),
            "-c:v", "libx264", "-preset", "fast", "-crf", "23",
            "-c:a", "aac", "-b:a", "128k",
            "-pix_fmt", "yuv420p",
            str(out),
        ]
    run(cmd, f"生成 {seg_name}.mp4 ({duration}s)")
    return out


def build_segments() -> None:
    print("\n[6/7] 合成视频片段")

    _s = image_to_seg  # 简写
    _s(ASSETS / "chaos_bg.jpg",    "s02_pain",      12, audio=AUDIO / "s2.mp3",      zoom=True,  audio_delay=0.0)
    _s(ASSETS / "ui_home.jpg",     "s03_reveal",    12, audio=AUDIO / "s3.mp3",      zoom=True,  audio_delay=0.5)
    _s(ASSETS / "local_card.png",  "s04_local",     10, audio=AUDIO / "local.mp3",   zoom=False, audio_delay=0.3)
    _s(ASSETS / "ui_estimate.jpg", "s05_saving",    13, audio=AUDIO / "s4.mp3",      zoom=False, audio_delay=0.5)
    _s(ASSETS / "ui_tasks.jpg",    "s06_ledger",    12, audio=AUDIO / "ledger.mp3",  zoom=True,  audio_delay=0.3)
    _s(ASSETS / "ui_review.jpg",   "s07_quality",   13, audio=AUDIO / "s5.mp3",      zoom=False, audio_delay=0.5)
    _s(ASSETS / "version_card.png","s08_version",   11, audio=AUDIO / "version.mp3", zoom=False, audio_delay=0.3)
    _s(ASSETS / "postprod_card.png","s09_postprod", 10, audio=AUDIO / "postprod.mp3",zoom=False, audio_delay=0.3)
    _s(ASSETS / "models_card.png", "s10_models",    12, audio=AUDIO / "models.mp3",  zoom=False, audio_delay=0.3)
    _s(ASSETS / "ui_tasks.jpg",    "s11_auto",      12, audio=AUDIO / "s6.mp3",      zoom=True,  audio_delay=0.5)
    _s(ASSETS / "install_card.png","s12_install",    8, audio=AUDIO / "install.mp3", zoom=False, audio_delay=0.3)
    _s(ASSETS / "title_cta.png",   "s13_cta",       10, audio=AUDIO / "s7.mp3",      zoom=False, audio_delay=1.0)


# ---------------------------------------------------------------------------
# 步骤 6：拼接所有片段，0.2s 叠化，输出成品
# ---------------------------------------------------------------------------

def assemble() -> None:
    print("\n[7/7] 拼接成片")
    seg_names = [
        "s02_pain", "s03_reveal", "s04_local",
        "s05_saving", "s06_ledger", "s07_quality",
        "s08_version", "s09_postprod", "s10_models",
        "s11_auto", "s12_install", "s13_cta",
    ]
    segs = [SEGS / f"{n}.mp4" for n in seg_names]
    for s in segs:
        if not s.exists():
            print(f"  ⚠ 缺少片段 {s.name}，跳过拼接")
            return

    n = len(segs)
    inputs: list[str] = []
    for s in segs:
        inputs.extend(["-i", str(s)])

    # 用 filter_complex concat，确保所有片段的音视频流都被正确拼接
    stream_refs = "".join(f"[{i}:v][{i}:a]" for i in range(n))
    fc = f"{stream_refs}concat=n={n}:v=1:a=1[outv][outa]"

    out_file = OUT / "cc_promo_v1.mp4"
    cmd = [
        "ffmpeg", "-y",
    ] + inputs + [
        "-filter_complex", fc,
        "-map", "[outv]", "-map", "[outa]",
        "-c:v", "libx264", "-preset", "medium", "-crf", "20",
        "-c:a", "aac", "-b:a", "192k",
        "-movflags", "+faststart",
        str(out_file),
    ]
    run(cmd, f"最终输出 → {out_file.name}")
    print(f"\n✅ 成品：{out_file}")
    print(f"   大小：{out_file.stat().st_size / 1024 / 1024:.1f} MB")


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="Content Cook 宣传视频生产脚本")
    parser.add_argument("--screenshots", type=Path, default=None,
                        help="放新界面截图的目录（home / estimate / shots / tasks，png 或 jpg）；不给就沿用 assets/promo/ 里现成的")
    parser.add_argument("--assets-only", action="store_true", help="只重出 assets/promo/ 里的图，不配音、不出片")
    args = parser.parse_args()
    if args.screenshots is not None and not args.screenshots.is_dir():
        sys.exit(f"--screenshots 不是目录：{args.screenshots}")

    print("=" * 56)
    print("Content Cook 宣传视频生产脚本")
    print("=" * 56)
    ASSETS.mkdir(parents=True, exist_ok=True)
    prepare_screenshots(args.screenshots)
    make_title_cards()
    make_chaos_frame()
    make_info_cards()
    if args.assets_only:
        print(f"\n只出素材：{ASSETS}")
        return
    AUDIO.mkdir(parents=True, exist_ok=True)
    SEGS.mkdir(parents=True, exist_ok=True)
    gen_voiceover()
    build_segments()
    assemble()


if __name__ == "__main__":
    main()
