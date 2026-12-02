"""成片自动验收——成片（装配版 ``<id>_final.mp4`` / 后期合成版 ``<id>_post.mp4``）出来之后的一组本机内容级检查。

以前成片之后只有技术质检（编码、尺寸、时长、有没有音轨）和人工成片审片闸：没声音、某段全黑、音画时长对不上、
中间卡住不动，都要人从头看到尾才发现。这一层把「不用看懂画面就能量出来」的毛病先量一遍，全部用 ffmpeg / ffprobe，
不花钱、不联网。它**不替人裁决**：不自动通过、也不拦 ``review final``，只把结果摆在成片审片的地方。

组织方式（借的是「小门禁 + 登记表 + 聚合报告」的思路，阈值按本仓库的流水线重新定）：

* 每个检查项是一个独立的小函数 ``check_xxx(量到的数, 期望值) -> 结果``，登记在 ``CHECKS``；
* 结果四态：``pass`` 通过 / ``warn`` 提醒 / ``fail`` 不通过 / ``skipped`` 没跑。**没跑不算通过**——缺 ffmpeg 滤镜、
  缺时间线记录、缺音轨而量不了的项记 ``skipped``，聚合结论是 ``incomplete``（没跑全），不是 ``pass``；
* 期望值不自己重算：交付宽高 / 帧率走 ``assembly.delivery_settings``；时间线、期望时长、声明的静音区间读合成时
  写下的清单（后期版 ``manifests/post.json``，装配版 ``manifests/assembly.json``），而且只在清单描述的就是这一份
  成片（文件名与字节数对得上）时才用；
* 量只量两次：一次 ffprobe 读流信息，一次 ffmpeg 把全片从头解到尾、同时跑全部检测滤镜（画面先缩到 320 宽再检测）。
  长片不进内存：ffmpeg 流式解码，本进程只拿到几行检测日志和每帧一行的统计；
* 结果写进 ``manifests/final_checks.json``（原子写），按成片种类各存一份，记被检文件的指纹（字节数、修改时间、
  sha256）和期望值的指纹；成片重出、或 spec / 合成清单变了，旧结果算过时。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import time
from typing import Any

from .assembly import AssemblyError, _ffprobe_beside, delivery_settings, ffmpeg_reason
from .spec import stable_json_hash
from .state import atomic_write_json

SCHEMA_VERSION = 1
# 检查项或阈值改了就加一：旧结果的期望指纹对不上，界面提示过时、让人重跑一遍
CHECKS_VERSION = 1
MANIFEST_NAME = "final_checks.json"
KINDS = ("post", "final")
KIND_LABELS = {"post": "后期合成版", "final": "装配版"}

PASS, WARN, FAIL, SKIPPED = "pass", "warn", "fail", "skipped"
STATUS_LABELS = {PASS: "通过", WARN: "提醒", FAIL: "不通过", SKIPPED: "没跑"}
VERDICT_LABELS = {"pass": "全部通过", "warn": "有提醒", "fail": "有不通过的项", "incomplete": "没跑全"}


class FinalCheckError(AssemblyError):
    """自动验收跑不了（没有成片、spec 的交付设置读不出）。检查项「不通过」不抛这个，它是结果。"""


# --------------------------------------------------------------------------- 阈值（依据写在每一条旁边）

# 画面先缩到这么宽再检测：黑场 / 冻结 / 纯色都是整屏级的现象，320 宽足够分辨，检测耗时却降到解码耗时的零头
SCAN_WIDTH = 320

# 时长：后期版每一项先各自归一化到帧格再拼，逐项最多差半帧，项数多了会累加；所以容差随项数放宽，最少 0.25 秒。
# 合成当场只按**容器**时长核对、容差 1 秒（post_layers.compose_post / assembly.assemble_episode），画面流短了一大截
# 它看不见（见 tests/test_post_compose_segmented.py 里「61.4 秒的时间线只剩 35.0 秒有画面」那条）——这里核的是画面流。
DURATION_PASS_SECONDS = 0.25
DURATION_FAIL_SECONDS = 1.0

# 音画等长：正常成片实测画面与声音只差 0.05 秒左右（AAC 帧补齐）；差到 0.2 秒以上人能察觉片尾有声无画 / 有画无声
AV_PASS_SECONDS = 0.2
AV_FAIL_SECONDS = 0.5
AV_START_SECONDS = 0.1           # 两路的起点差：超过这个数整片音画错位

# 响度：两版成片最后都过单遍 loudnorm=I=-16:TP=-1.5（assembly「normalise final audio」、post_layers 的 master 链）。
# 单遍 loudnorm 不是精确归一，台词稀疏的片会偏一两个 LU，所以 ±3 LU 内算通过；低于 -30 LUFS 只可能是
# 「几乎没有声音」（归一之后还比目标低 14 LU）。真峰值被限在 -1.5，AAC 编码过冲通常不到 0.5 dB：
# 超过 -1.0 提醒，到了 -0.1 以上就是削顶。
LOUDNESS_TARGET_LUFS = -16.0
LOUDNESS_TOLERANCE_LU = 3.0
LOUDNESS_SILENT_LUFS = -30.0
TRUE_PEAK_WARN_DBTP = -1.0
TRUE_PEAK_FAIL_DBTP = -0.1

# 长静音：归一之后环境声都在 -50 dB 以上，低于它就是没声。台词间的气口不到 2 秒；3 秒以上没声才提醒；
# 8 秒以上（比声明静音的上限 5 秒、比多数镜的时长都长）等于一整镜没声，记不通过。
# spec 声明的静音区间（post_graphics.silence，后期版）与插卡时段（卡本身配的是静音轨）不算。
SILENCE_NOISE_DB = -50.0
SILENCE_WARN_SECONDS = 3.0
SILENCE_FAIL_SECONDS = 8.0

# 黑场：98% 的像素亮度低于 6%（暗夜戏的亮度在这之上，实测 0x10–0x30 的暗渐变不会被判成黑）。
# 模型出的镜偶尔带零点几秒的黑起；0.5 秒以上提醒，2 秒以上（半个镜头都是黑的）记不通过。插卡时段不算。
BLACK_PIXEL_THRESHOLD = 0.06
BLACK_PICTURE_RATIO = 0.98
BLACK_WARN_SECONDS = 0.5
BLACK_FAIL_SECONDS = 2.0

# 纯色：亮度直方图的归一化熵 ≤0.02 = 整屏一个颜色（实拍 / 生成画面在 0.3 以上，纯色卡上压一行字是 0.03 左右）。
# 解码坏掉的灰帧 / 绿帧、废片会是这样；有的转场会闪一下白，所以 1 秒以上才提醒。黑场已经单独报，插卡时段不算。
SOLID_ENTROPY = 0.02
SOLID_WARN_SECONDS = 1.0

# 冻结：静态镜头是合法的，所以这一项只到「提醒」。生成的镜哪怕定机位也有细微运动和颗粒，逐帧完全相同
# （平均差 < 0.1%）持续 3 秒以上才提醒；跨过镜头切点仍然不动更可疑（下一镜的画面没接上），切点两侧各 0.5 秒
# 不动就报。时间戳断档（中间没有帧，播放时卡住）按同样的口径算进来。插卡时段与黑场不算。
FREEZE_NOISE = 0.001
FREEZE_DETECT_SECONDS = 1.0
FREEZE_WARN_SECONDS = 3.0
FREEZE_CUT_SIDE_SECONDS = 0.5
PTS_GAP_SECONDS = 0.5            # 相邻两帧的时间戳差到这么多才算断档（恒定帧率的成片本来一个都不该有）

# 镜头视频的修改时间比成片晚这么多秒以上，才算「成片合成之后又换过」（留一点文件系统时间精度的余量）
FRESH_SLACK_SECONDS = 2.0

# 时间线上给插卡 / 声明静音留的边：交叉溶解进出卡的那几帧也算卡的
_EDGE_SECONDS = 0.15
_MAX_NOTES = 5                   # 一项里最多列几处，其余只报个数
_SCAN_TIMEOUT_FLOOR = 180.0


# --------------------------------------------------------------------------- 期望值


@dataclass(frozen=True)
class Expectation:
    """从 spec 与合成清单得到的期望值。``timeline`` 为 None = 没有这份成片的时间线记录（原因在 ``timeline_missing``）。"""

    kind: str
    width: int
    height: int
    fps: float
    crossfade: float = 0.0
    duration: float | None = None
    timeline: tuple[Mapping[str, Any], ...] | None = None      # [{kind: shot|ui, id, start, duration}]
    timeline_source: str = ""
    timeline_missing: str = ""
    silence: tuple[tuple[float, float], ...] = ()               # 声明的静音区间（绝对秒）
    spec_shot_ids: tuple[str, ...] = ()
    has_inserts: bool = False                                   # spec 里写了插卡（没有时间线时分不出哪段是卡）
    video_dir: Path | None = None

    def cards(self) -> list[tuple[float, float]]:
        return [(float(row["start"]) - _EDGE_SECONDS, float(row["start"]) + float(row["duration"]) + _EDGE_SECONDS)
                for row in (self.timeline or ()) if row.get("kind") == "ui"]

    def cuts(self) -> list[tuple[float, str, str]]:
        """相邻两镜之间的切点（交叉溶解的中点）与两侧的镜号；一侧是插卡的不算。"""

        rows = list(self.timeline or ())
        out: list[tuple[float, str, str]] = []
        for prev, cur in zip(rows, rows[1:]):
            if prev.get("kind") != "shot" or cur.get("kind") != "shot":
                continue
            prev_end = float(prev["start"]) + float(prev["duration"])
            out.append(((prev_end + float(cur["start"])) / 2, str(prev["id"]), str(cur["id"])))
        return out

    @property
    def blind_to_cards(self) -> bool:
        """后期版、spec 里有插卡、却没有时间线：分不出哪段黑 / 静 / 不动是合法的插卡，相关的项最多只到提醒。"""

        return self.timeline is None and self.has_inserts and self.kind == "post"

    def fingerprint(self) -> str:
        return stable_json_hash({
            "checks_version": CHECKS_VERSION, "kind": self.kind, "delivery": [self.width, self.height, self.fps],
            "duration": self.duration, "timeline": [dict(row) for row in (self.timeline or ())] if self.timeline is not None else None,
            "silence": [list(span) for span in self.silence], "shots": list(self.spec_shot_ids), "inserts": self.has_inserts,
        })


def _output_root(spec: Mapping[str, Any]) -> Path:
    return Path(str(spec["output_root"]))


def _read_manifest(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _matching_manifest(root: Path, name: str, film: Path) -> dict[str, Any] | None:
    """合成清单 ``manifests/<name>`` ——只在它描述的就是 ``film`` 这一份（文件名、字节数都对得上）时返回。"""

    manifest = _read_manifest(root / "manifests" / name)
    if manifest is None:
        return None
    recorded = manifest.get("size_bytes")
    if isinstance(recorded, bool) or not isinstance(recorded, int) or recorded <= 0:
        return None
    if Path(str(manifest.get("output") or "")).name != film.name:
        return None
    try:
        return manifest if film.stat().st_size == recorded else None
    except OSError:
        return None


def _post_intact(root: Path, post: Path) -> bool:
    """与界面同一条规则（webui.deps.post_output_intact）：清单记了字节数就按字节数核对，没记的老项目照旧当成片。"""

    manifest = _read_manifest(root / "manifests" / "post.json")
    recorded = (manifest or {}).get("size_bytes")
    if manifest is None or isinstance(recorded, bool) or not isinstance(recorded, int) or recorded <= 0:
        return True
    if Path(str(manifest.get("output") or "")).name != post.name:
        return True
    try:
        return post.stat().st_size == recorded
    except OSError:
        return False


def deliverable(spec: Mapping[str, Any], which: str = "auto") -> tuple[Path, str]:
    """被检的成片与种类。``auto`` = 交付版：后期合成版在、而且是清单描述的那一份时用它，否则装配版。"""

    root = _output_root(spec)
    post = root / f"{spec.get('id')}_post.mp4"
    final = root / f"{spec.get('id')}_final.mp4"
    if which == "post":
        return post, "post"
    if which == "final":
        return final, "final"
    if which != "auto":
        raise FinalCheckError(f"成片种类只能是 auto / post / final，收到「{which}」")
    if post.is_file() and _post_intact(root, post):
        return post, "post"
    return final, "final"


def _timeline_rows(raw: Any) -> tuple[Mapping[str, Any], ...] | None:
    if not isinstance(raw, list) or not raw:
        return None
    rows: list[Mapping[str, Any]] = []
    for item in raw:
        if not isinstance(item, Mapping):
            return None
        try:
            start, duration = float(item["start"]), float(item["duration"])
        except (KeyError, TypeError, ValueError):
            return None
        if not (math.isfinite(start) and math.isfinite(duration)) or start < 0 or duration <= 0:
            return None
        rows.append({"kind": str(item.get("kind") or "shot"), "id": str(item.get("id")), "start": round(start, 3),
                     "duration": round(duration, 3)})
    return tuple(rows)


def build_expectation(spec: Mapping[str, Any], kind: str, film: Path) -> Expectation:
    """期望值：交付设置来自 spec（``delivery_settings``，与装配 / 后期合成同一口径），时间线来自合成清单。"""

    width, height, fps, crossfade = delivery_settings(spec)
    root = _output_root(spec)
    pg = spec.get("post_graphics") if isinstance(spec.get("post_graphics"), Mapping) else {}
    has_inserts = bool([x for x in (pg.get("phone_ui_inserts") or ()) if isinstance(x, Mapping)])
    shot_ids = tuple(str(s.get("id")) for s in spec.get("shots", ()) if isinstance(s, Mapping))
    source = "post.json" if kind == "post" else "assembly.json"
    manifest = _matching_manifest(root, source, film)
    rows = _timeline_rows((manifest or {}).get("timeline"))
    duration: float | None = None
    silence: list[tuple[float, float]] = []
    missing = ""
    if rows is None:
        missing = ("这份后期合成版和合成清单 post.json 对不上（旧版本合成的，或文件被换过）——重新合成一次后期版再验收"
                   if kind == "post" else
                   "这份装配版没有时间线记录（旧版本合成的，或文件被换过）——重新合成一次装配版再验收")
    else:
        raw_duration = (manifest or {}).get("expected_duration_seconds")
        if isinstance(raw_duration, (int, float)) and not isinstance(raw_duration, bool) and raw_duration > 0:
            duration = float(raw_duration)
        else:
            duration = max(float(row["start"]) + float(row["duration"]) for row in rows)
        for entry in ((manifest or {}).get("silence") or ()) if kind == "post" else ():
            try:
                start, end = float(entry["start"]), float(entry["end"])
            except (KeyError, TypeError, ValueError):
                continue
            if end > start:
                silence.append((round(start - _EDGE_SECONDS, 3), round(end + _EDGE_SECONDS, 3)))
    return Expectation(
        kind=kind, width=width, height=height, fps=fps, crossfade=crossfade, duration=duration, timeline=rows,
        timeline_source=source if rows is not None else "", timeline_missing=missing, silence=tuple(silence),
        spec_shot_ids=shot_ids, has_inserts=has_inserts, video_dir=root / "02_video",
    )


# --------------------------------------------------------------------------- 量：一次 ffprobe + 一次 ffmpeg


@dataclass
class Measurements:
    """两次子进程量到的全部数。某一类检测没做（缺滤镜、没有那一路流）时对应字段是 None。"""

    path: Path
    size_bytes: int = 0
    mtime: float = 0.0
    # ffprobe
    probe_error: str = ""
    format_duration: float | None = None
    video: dict[str, Any] | None = None
    audio: dict[str, Any] | None = None
    # ffmpeg 全片解码 + 检测
    scan_ran: bool = False
    scan_error: str = ""             # ffmpeg 没能启动 / 超时：这一遍没有结果
    returncode: int | None = None
    scan_seconds: float = 0.0
    error_count: int = 0
    first_error: str = ""
    frames: int | None = None
    pts_gaps: list[tuple[float, float]] = field(default_factory=list)
    black: list[tuple[float, float]] | None = None
    freeze: list[tuple[float, float]] | None = None
    solid: list[tuple[float, float]] | None = None
    silence: list[tuple[float, float]] | None = None
    loudness: dict[str, float | None] | None = None
    missing_filters: tuple[str, ...] = ()

    @property
    def video_seconds(self) -> float | None:
        return (self.video or {}).get("duration")

    @property
    def audio_seconds(self) -> float | None:
        return (self.audio or {}).get("duration")

    @property
    def end(self) -> float:
        return float(self.video_seconds or self.format_duration or 0.0)


_FILTERS_CACHE: dict[str, frozenset[str] | None] = {}
# 这一遍用得到的滤镜：缺哪个，靠它的那一项就记「没跑」
_VIDEO_DETECTORS = ("blackdetect", "freezedetect", "entropy")
_AUDIO_DETECTORS = ("ebur128", "silencedetect")


def available_filters(ffmpeg: str = "ffmpeg") -> frozenset[str] | None:
    """这个 ffmpeg 带哪些滤镜（``ffmpeg -filters``，每个可执行文件只问一次）；ffmpeg 跑不起来返回 None。"""

    if ffmpeg in _FILTERS_CACHE:
        return _FILTERS_CACHE[ffmpeg]
    try:
        done = subprocess.run([ffmpeg, "-hide_banner", "-filters"], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=30, shell=False, check=False)
    except (OSError, subprocess.TimeoutExpired):
        _FILTERS_CACHE[ffmpeg] = None
        return None
    names: set[str] = set()
    for line in done.stdout.splitlines():
        parts = line.split()
        # 「 T.. entropy   V->V   Measure video frames entropy.」：第二列是名字，第三列是 输入->输出
        if len(parts) >= 3 and "->" in parts[2]:
            names.add(parts[1])
    result = frozenset(names) if done.returncode == 0 and names else None
    _FILTERS_CACHE[ffmpeg] = result
    return result


def _float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _rate(value: Any) -> float | None:
    text = str(value or "").strip()
    if "/" in text:
        top, bottom = text.split("/", 1)
        a, b = _float(top), _float(bottom)
        return a / b if a is not None and b else None
    return _float(text)


def _probe(m: Measurements, ffprobe: str) -> None:
    try:
        done = subprocess.run([ffprobe, "-v", "error", "-show_streams", "-show_format", "-of", "json", str(m.path)],
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=60, shell=False, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        m.probe_error = f"ffprobe 没跑起来：{type(exc).__name__}"
        return
    if done.returncode != 0:
        m.probe_error = _clean_line(ffmpeg_reason(done.stderr or done.stdout), m.path)
        return
    try:
        payload = json.loads(done.stdout)
    except ValueError:
        m.probe_error = "ffprobe 的输出读不懂"
        return
    streams = payload.get("streams") if isinstance(payload, dict) else None
    if not isinstance(streams, list):
        m.probe_error = "ffprobe 没有报出任何流"
        return
    m.format_duration = _float((payload.get("format") or {}).get("duration"))
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if video is not None:
        frames = _float(video.get("nb_frames"))
        m.video = {
            "width": int(_float(video.get("width")) or 0), "height": int(_float(video.get("height")) or 0),
            "fps": _rate(video.get("avg_frame_rate")) or _rate(video.get("r_frame_rate")),
            "sar": str(video.get("sample_aspect_ratio") or ""), "codec": str(video.get("codec_name") or "").lower(),
            "pix_fmt": str(video.get("pix_fmt") or "").lower(), "duration": _float(video.get("duration")),
            "start": _float(video.get("start_time")) or 0.0, "frames": int(frames) if frames is not None else None,
        }
    if audio is not None:
        m.audio = {
            "codec": str(audio.get("codec_name") or "").lower(), "sample_rate": int(_float(audio.get("sample_rate")) or 0),
            "channels": int(_float(audio.get("channels")) or 0), "duration": _float(audio.get("duration")),
            "start": _float(audio.get("start_time")) or 0.0,
        }


_LEVEL = re.compile(r"\[(info|error|warning|fatal|panic|verbose|debug)\]\s?")
_INSTANCE = re.compile(r"^\[[^\]]* @ [0-9A-Fa-fx]+\]\s*")
_BLACK = re.compile(r"black_start:(\S+)\s+black_end:(\S+)")
_FREEZE_START = re.compile(r"freezedetect\.freeze_start:\s*(\S+)")
_FREEZE_END = re.compile(r"freezedetect\.freeze_end:\s*(\S+)")
_SILENCE_START = re.compile(r"silence_start:\s*(\S+)")
_SILENCE_END = re.compile(r"silence_end:\s*(\S+)")
_PTS_TIME = re.compile(r"pts_time:(\S+)")
_ENTROPY_KEY = "lavfi.entropy.normalized_entropy.normal.Y"
_LOUD_I = re.compile(r"\bI:\s+(-?inf|-?[0-9.]+)\s+LUFS")
_LOUD_LRA = re.compile(r"\bLRA:\s+(-?inf|-?[0-9.]+)\s+LU")
_LOUD_PEAK = re.compile(r"\bPeak:\s+(-?inf|-?[0-9.]+)\s+dBFS")


def _clean_line(line: str, film: Path) -> str:
    """ffmpeg 的一行报错 → 能放进结果里的样子：去掉实例前缀与级别标签，成片的本机绝对路径只留文件名，截到 160 字。"""

    text = _LEVEL.sub("", _INSTANCE.sub("", " ".join(str(line).split())))
    for form in (str(film), film.as_posix()):
        text = text.replace(form, film.name)
    return text if len(text) <= 160 else text[:157] + "…"


def _scan_command(m: Measurements, ffmpeg: str, filters: frozenset[str]) -> list[str]:
    """把全片从头解到尾、同时跑全部检测的那一条命令。没有的滤镜不接，由登记表把靠它的项记成没跑。"""

    graph: list[str] = []
    maps: list[str] = []
    if m.video is not None:
        chain = [f"scale='min({SCAN_WIDTH},iw)':-2:flags=fast_bilinear"] if "scale" in filters else []
        if "blackdetect" in filters:
            chain.append(f"blackdetect=d={BLACK_WARN_SECONDS:g}:pic_th={BLACK_PICTURE_RATIO:g}:pix_th={BLACK_PIXEL_THRESHOLD:g}")
        if "freezedetect" in filters:
            chain.append(f"freezedetect=n={FREEZE_NOISE:g}:d={FREEZE_DETECT_SECONDS:g}")
        if "metadata" in filters and "entropy" in filters:
            # 每帧往标准输出打两行：时间戳（数帧、找断档）和亮度熵（找纯色）。metadata 只在帧上带着这个键时才打，
            # 所以没有 entropy 滤镜时这一段不接——那时不数帧、不查断档，解码那一项只看退出码和报错
            chain.append(f"entropy,metadata=mode=print:key={_ENTROPY_KEY}:file=-")
        graph.append("[0:v:0]" + (",".join(chain) or "null") + "[v]")
        maps += ["-map", "[v]"]
    if m.audio is not None:
        chain = []
        if "ebur128" in filters:
            chain.append("ebur128=peak=true:framelog=quiet")
        if "silencedetect" in filters:
            chain.append(f"silencedetect=n={SILENCE_NOISE_DB:g}dB:d={min(SILENCE_WARN_SECONDS, 1.0):g}")
        graph.append("[0:a:0]" + (",".join(chain) or "anull") + "[a]")
        maps += ["-map", "[a]"]
    # level+info：每行带 [error] / [info] 级别标签——解码报错和检测滤镜的日志（info 级）才分得开
    return [ffmpeg, "-hide_banner", "-nostdin", "-nostats", "-loglevel", "level+info", "-i", str(m.path),
            "-filter_complex", ";".join(graph), *maps, "-f", "null", "-"]


def _parse_frames(m: Measurements, stdout: str) -> None:
    frames = 0
    previous: float | None = None
    current: float | None = None
    solid_start: float | None = None
    solid: list[tuple[float, float]] = []
    for line in stdout.splitlines():
        if line.startswith("frame:"):
            found = _PTS_TIME.search(line)
            current = _float(found.group(1)) if found else None
            frames += 1
            if current is not None and previous is not None and current - previous >= PTS_GAP_SECONDS:
                m.pts_gaps.append((round(previous, 3), round(current, 3)))
            if current is not None:
                previous = current
        elif line.startswith(_ENTROPY_KEY) and current is not None:
            value = _float(line.partition("=")[2])
            if value is not None and value <= SOLID_ENTROPY:
                if solid_start is None:
                    solid_start = current
            elif solid_start is not None:
                solid.append((round(solid_start, 3), round(current, 3)))
                solid_start = None
    if solid_start is not None and previous is not None:
        solid.append((round(solid_start, 3), round(max(previous, m.end), 3)))
    m.frames = frames
    m.solid = solid


def _parse_log(m: Measurements, stderr: str, filters: frozenset[str]) -> None:
    black: list[tuple[float, float]] = []
    freeze: list[tuple[float, float]] = []
    silence: list[tuple[float, float]] = []
    freeze_open: float | None = None
    silence_open: float | None = None
    for line in stderr.splitlines():
        if "[error]" in line or "[fatal]" in line or "[panic]" in line:
            m.error_count += 1
            if not m.first_error:
                m.first_error = _clean_line(line, m.path)
            continue
        found = _BLACK.search(line)
        if found:
            start, end = _float(found.group(1)), _float(found.group(2))
            if start is not None and end is not None:
                black.append((start, end))
            continue
        found = _FREEZE_START.search(line)
        if found:
            freeze_open = _float(found.group(1))
            continue
        found = _FREEZE_END.search(line)
        if found:
            end = _float(found.group(1))
            if freeze_open is not None and end is not None:
                freeze.append((freeze_open, end))
            freeze_open = None
            continue
        found = _SILENCE_END.search(line)       # 同一行里先有 silence_end，再有 silence_duration
        if found:
            end = _float(found.group(1))
            if silence_open is not None and end is not None:
                silence.append((max(0.0, silence_open), end))
            silence_open = None
            continue
        found = _SILENCE_START.search(line)
        if found:
            silence_open = _float(found.group(1))
    # 不动 / 没声一直持续到片尾时，滤镜只报了开头
    if freeze_open is not None:
        freeze.append((freeze_open, max(freeze_open, m.end)))
    if silence_open is not None:
        silence.append((max(0.0, silence_open), max(silence_open, float(m.audio_seconds or m.end))))
    if m.video is not None:
        m.black = black if "blackdetect" in filters else None
        m.freeze = freeze if "freezedetect" in filters else None
    if m.audio is not None:
        m.silence = silence if "silencedetect" in filters else None
        if "ebur128" in filters:
            # ffmpeg 配置滤镜图时可能先打一份空的 Summary，取最后一份
            summary = stderr[stderr.rfind("Summary:"):] if "Summary:" in stderr else ""
            values = {}
            for key, pattern in (("integrated", _LOUD_I), ("range", _LOUD_LRA), ("true_peak", _LOUD_PEAK)):
                found = pattern.search(summary)
                values[key] = _float(found.group(1)) if found and "inf" not in found.group(1) else None
            m.loudness = values if summary else None


def measure(
    film: str | Path,
    *,
    ffmpeg: str = "ffmpeg",
    ffprobe: str | None = None,
    filters: Iterable[str] | None = None,
    timeout_seconds: float | None = None,
) -> Measurements:
    """量一份成片：一次 ffprobe（流信息）+ 一次 ffmpeg（全片解码，同时黑场 / 冻结 / 纯色 / 静音 / 响度）。

    ``filters`` 是这个 ffmpeg 带的滤镜名（默认问 ``ffmpeg -filters``；测试里可以传一个缺了某几个的集合）。
    任何一步失败都不抛，记在 ``Measurements`` 里，由各检查项决定是「不通过」还是「没跑」。"""

    path = Path(film)
    m = Measurements(path=path)
    try:
        stat = path.stat()
        m.size_bytes, m.mtime = stat.st_size, stat.st_mtime
    except OSError:
        m.probe_error = m.scan_error = "成片文件读不到"
        return m
    _probe(m, ffprobe or _ffprobe_beside(ffmpeg))
    have = frozenset(filters) if filters is not None else available_filters(ffmpeg)
    if have is None:
        m.scan_error = "ffmpeg 没跑起来（没装，或不在 PATH 里）"
        return m
    m.missing_filters = tuple(name for name in (*_VIDEO_DETECTORS, *_AUDIO_DETECTORS, "metadata") if name not in have)
    # 连流信息都读不出（或一路流都没有）：没法接检测滤镜，解码这一遍照跑一次，只为拿到一句报错原因
    plain = bool(m.probe_error) or (m.video is None and m.audio is None)
    if plain:
        command = [ffmpeg, "-hide_banner", "-nostdin", "-nostats", "-loglevel", "level+info", "-i", str(path), "-f", "null", "-"]
    else:
        command = _scan_command(m, ffmpeg, have)
    timeout = timeout_seconds if timeout_seconds is not None else max(_SCAN_TIMEOUT_FLOOR, 4.0 * float(m.format_duration or 0.0))
    started = time.monotonic()
    try:
        done = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout, shell=False, check=False)
    except subprocess.TimeoutExpired:
        m.scan_error = f"ffmpeg 解了 {timeout:g} 秒还没解完，已中止"
        return m
    except OSError as exc:
        m.scan_error = f"ffmpeg 没跑起来：{type(exc).__name__}"
        return m
    m.scan_seconds = round(time.monotonic() - started, 3)
    m.scan_ran = True
    m.returncode = done.returncode
    _parse_log(m, done.stderr or "", have)
    if not plain and m.video is not None and "metadata" in have and "entropy" in have:
        _parse_frames(m, done.stdout or "")
    return m


# --------------------------------------------------------------------------- 小工具


def _clock(seconds: float) -> str:
    """片中位置：分:秒.十分秒（``1:02.3``）。"""

    tenths = int(round(max(0.0, float(seconds)) * 10))
    return f"{tenths // 600}:{(tenths % 600) / 10:04.1f}"


def _subtract(span: tuple[float, float], holes: Sequence[tuple[float, float]]) -> list[tuple[float, float]]:
    """``span`` 里挖掉 ``holes`` 之后剩下的几段。"""

    pieces = [span]
    for hole_start, hole_end in holes:
        nxt: list[tuple[float, float]] = []
        for start, end in pieces:
            if hole_end <= start or hole_start >= end:
                nxt.append((start, end))
                continue
            if hole_start > start:
                nxt.append((start, hole_start))
            if hole_end < end:
                nxt.append((hole_end, end))
        pieces = nxt
    return pieces


def _outside(spans: Sequence[tuple[float, float]], holes: Sequence[tuple[float, float]], minimum: float) -> list[tuple[float, float]]:
    """各段挖掉合法时段后、仍不短于 ``minimum`` 秒的部分，按起点排。"""

    out = [piece for span in spans for piece in _subtract(span, holes) if piece[1] - piece[0] >= minimum - 1e-6]
    return sorted(out)


def _where(e: Expectation, start: float, end: float) -> str:
    """这一段落在哪几镜上（没有时间线就不说）：「（镜 S3）」「（镜 S3 到 S5）」。"""

    hit = [str(row["id"]) for row in (e.timeline or ()) if row.get("kind") == "shot"
           and float(row["start"]) < end - 0.05 and float(row["start"]) + float(row["duration"]) > start + 0.05]
    if not hit:
        return ""
    return f"（镜 {hit[0]}）" if len(hit) == 1 else f"（镜 {hit[0]} 到 {hit[-1]}）"


def _span_notes(e: Expectation, spans: Sequence[tuple[float, float]], template: str) -> list[str]:
    notes = [template.format(a=_clock(a), b=_clock(b), d=b - a, where=_where(e, a, b)) for a, b in spans[:_MAX_NOTES]]
    if len(spans) > _MAX_NOTES:
        notes.append(f"还有 {len(spans) - _MAX_NOTES} 处没有列出")
    return notes


def _result(status: str, message: str, *, notes: Sequence[str] = (), hint: str = "", measured: Mapping[str, Any] | None = None,
            thresholds: Mapping[str, Any] | None = None) -> dict[str, Any]:
    return {"status": status, "message": message, "notes": list(notes), "hint": hint if status in (WARN, FAIL) else "",
            "measured": dict(measured or {}), "thresholds": dict(thresholds or {})}


_BLIND_NOTE = "没有这份成片的时间线记录，分不出哪些时段是插卡，这一项最多只作提醒"


def _cap_when_blind(e: Expectation, status: str, notes: list[str]) -> str:
    if status == FAIL and e.blind_to_cards:
        notes.append(_BLIND_NOTE)
        return WARN
    return status


# --------------------------------------------------------------------------- 检查项（每项一个小函数）


def check_decode(m: Measurements, e: Expectation) -> dict[str, Any]:
    """能完整解码：交给人看之前先确认文件没坏。ffmpeg 退出码非 0、解码途中有 error 级日志、解出的帧数比容器记的少，都算。"""

    notes: list[str] = []
    container = (m.video or {}).get("frames")
    measured = {"frames": m.frames, "container_frames": container, "errors": m.error_count, "scan_seconds": m.scan_seconds}
    if m.returncode not in (0, None):
        notes.append(f"ffmpeg 没能把成片读到底（退出码 {m.returncode}）：{m.first_error or '没有给出原因'}")
    elif m.error_count:
        notes.append(f"解码途中报了 {m.error_count} 处错误，第一处：{m.first_error}")
    if m.probe_error and not notes:
        notes.append(f"ffprobe 读不出这份成片：{m.probe_error}")
    if m.frames is not None and container and m.frames < container - 1:
        notes.append(f"容器里记着 {container} 帧，只解出 {m.frames} 帧，少了 {container - m.frames} 帧")
    if notes:
        return _result(FAIL, "成片文件有损坏，解码不完整", notes=notes, measured=measured,
                       hint="重新合成一次；还报错就看日志里是哪一镜的源片坏了，重出那一镜")
    if m.frames is None:
        return _result(PASS, "从头到尾解码没有报错", measured=measured)
    return _result(PASS, f"从头到尾解码没有报错，解出 {m.frames} 帧画面", measured=measured)


def check_spec(m: Measurements, e: Expectation) -> dict[str, Any]:
    """规格对得上：分辨率、帧率、画幅（像素宽高比）与 spec 的交付设置一致，有音轨。编码口径与流水线不同只提醒。"""

    video, audio = m.video, m.audio
    measured = {"width": (video or {}).get("width"), "height": (video or {}).get("height"), "fps": (video or {}).get("fps"),
                "sar": (video or {}).get("sar"), "video_codec": (video or {}).get("codec"), "pix_fmt": (video or {}).get("pix_fmt"),
                "audio_codec": (audio or {}).get("codec"), "sample_rate": (audio or {}).get("sample_rate"),
                "channels": (audio or {}).get("channels")}
    expected = {"width": e.width, "height": e.height, "fps": e.fps}
    fails: list[str] = []
    warns: list[str] = []
    if video is None:
        fails.append("没有画面流")
    else:
        if (video["width"], video["height"]) != (e.width, e.height):
            fails.append(f"分辨率是 {video['width']}×{video['height']}，交付设置要 {e.width}×{e.height}")
        fps = video.get("fps")
        # 1% 以内算一致：23.976 对 24 这种写法差异不报，25 对 24 要报
        if fps is None or abs(fps - e.fps) > 0.01 * e.fps:
            fails.append(f"帧率是 {fps or 0:g}，交付设置要 {e.fps:g}")
        if video.get("sar") not in ("", "1:1", "0:1", "n/a"):
            fails.append(f"像素宽高比是 {video['sar']}，不是 1:1，播放时画面会被拉伸")
        if (video.get("codec"), video.get("pix_fmt")) != ("h264", "yuv420p"):
            warns.append(f"视频编码是 {video.get('codec') or '未知'} / {video.get('pix_fmt') or '未知'}，"
                         "流水线出的是 h264 / yuv420p，有的平台和播放器不认")
    if audio is None:
        fails.append("没有音轨")
    elif (audio.get("sample_rate"), audio.get("channels")) != (48000, 2):
        warns.append(f"音轨是 {audio.get('sample_rate')} Hz、{audio.get('channels')} 声道，流水线出的是 48000 Hz 双声道")
    if fails:
        return _result(FAIL, "成片规格与交付设置不一致", notes=fails + warns, measured=measured, thresholds=expected,
                       hint="重新合成一次；如果手工换过成片文件，换回流水线合成的那一份")
    if warns:
        return _result(WARN, "成片的编码口径与流水线的出片口径不一样", notes=warns, measured=measured, thresholds=expected,
                       hint="这份成片不像是流水线合成的原件；要交付的话重新合成一次")
    return _result(PASS, f"{e.width}×{e.height}、{e.fps:g} 帧/秒，有音轨，与交付设置一致", measured=measured, thresholds=expected)


def duration_tolerance(e: Expectation) -> float:
    """时长容差：逐项归一化到帧格，每项最多差半帧，随时间线的项数放宽；最少 ``DURATION_PASS_SECONDS``。"""

    items = len(e.timeline or ())
    return round(max(DURATION_PASS_SECONDS, items * 0.5 / max(1.0, e.fps)), 3)


def check_duration(m: Measurements, e: Expectation) -> dict[str, Any]:
    """时长对得上时间线：画面流的时长与合成时算出的时间线总长在容差内；成片里的镜序与现在的分镜一致。"""

    if e.timeline is None or e.duration is None:
        return _result(SKIPPED, e.timeline_missing or "没有这份成片的时间线记录，这一项没跑")
    actual = m.video_seconds if m.video_seconds is not None else m.format_duration
    if actual is None:
        return _result(SKIPPED, "读不出画面的时长，这一项没跑")
    tolerance = duration_tolerance(e)
    fail_at = max(DURATION_FAIL_SECONDS, 2 * tolerance)
    diff = actual - e.duration
    measured = {"video_seconds": round(actual, 3), "expected_seconds": round(e.duration, 3), "difference_seconds": round(diff, 3),
                "container_seconds": m.format_duration}
    thresholds = {"pass_within_seconds": tolerance, "fail_beyond_seconds": fail_at}
    hint = "重新合成一次；镜头增删、改过时长之后，旧成片不会自动更新"
    notes: list[str] = []
    if abs(diff) > tolerance:
        side = "少了" if diff < 0 else "多了"
        notes.append(f"画面有 {actual:.2f} 秒，时间线是 {e.duration:.2f} 秒，{side} {abs(diff):.2f} 秒")
    in_film = [str(row["id"]) for row in e.timeline if row.get("kind") == "shot"]
    reordered = bool(e.spec_shot_ids) and tuple(in_film) != e.spec_shot_ids
    if reordered:
        notes.append(f"成片里的镜序和现在的分镜对不上：成片是 {'、'.join(in_film)}，分镜是 {'、'.join(e.spec_shot_ids)}")
    if reordered or abs(diff) > fail_at:
        return _result(FAIL, "成片与时间线不一致", notes=notes, hint=hint, measured=measured, thresholds=thresholds)
    if notes:
        return _result(WARN, "成片时长与时间线差得比平时多", notes=notes, hint=hint, measured=measured, thresholds=thresholds)
    return _result(PASS, f"画面 {actual:.2f} 秒，时间线 {e.duration:.2f} 秒，差 {abs(diff):.2f} 秒（容差 {tolerance:.2f} 秒）",
                   measured=measured, thresholds=thresholds)


def check_av_sync(m: Measurements, e: Expectation) -> dict[str, Any]:
    """音画等长：画面流与声音流的时长差、起点差在容差内（差多了就是片尾有声无画 / 有画无声，或整片错位）。"""

    if m.video is None or m.audio is None:
        return _result(SKIPPED, "没有音轨，比不了音画时长" if m.audio is None else "没有画面流，比不了音画时长")
    video, audio = m.video_seconds, m.audio_seconds
    if video is None or audio is None:
        return _result(SKIPPED, "读不出音画两路各自的时长，这一项没跑")
    diff = video - audio
    start_diff = float(m.video.get("start") or 0.0) - float(m.audio.get("start") or 0.0)
    measured = {"video_seconds": round(video, 3), "audio_seconds": round(audio, 3), "difference_seconds": round(diff, 3),
                "start_difference_seconds": round(start_diff, 3)}
    thresholds = {"pass_within_seconds": AV_PASS_SECONDS, "fail_beyond_seconds": AV_FAIL_SECONDS, "start_within_seconds": AV_START_SECONDS}
    notes: list[str] = []
    if diff < -AV_PASS_SECONDS:
        notes.append(f"画面比声音短 {-diff:.2f} 秒（画面 {video:.2f} 秒，声音 {audio:.2f} 秒），片尾这段只有声音没有画面")
    elif diff > AV_PASS_SECONDS:
        notes.append(f"声音比画面短 {diff:.2f} 秒（画面 {video:.2f} 秒，声音 {audio:.2f} 秒），片尾这段没有声音")
    if abs(start_diff) > AV_START_SECONDS:
        notes.append(f"画面从 {float(m.video.get('start') or 0):.2f} 秒开始、声音从 {float(m.audio.get('start') or 0):.2f} 秒开始，"
                     f"起点差 {abs(start_diff):.2f} 秒，音画会错位")
    hint = "重新合成一次；还这样就查是哪一镜的源片音画不等长"
    if abs(diff) > AV_FAIL_SECONDS:
        return _result(FAIL, "画面和声音不一样长", notes=notes, hint=hint, measured=measured, thresholds=thresholds)
    if notes:
        return _result(WARN, "画面和声音的时长差得比平时多", notes=notes, hint=hint, measured=measured, thresholds=thresholds)
    return _result(PASS, f"画面 {video:.2f} 秒，声音 {audio:.2f} 秒，差 {abs(diff):.2f} 秒", measured=measured, thresholds=thresholds)


def check_loudness(m: Measurements, e: Expectation) -> dict[str, Any]:
    """响度：整体响度落在归一目标（-16 LUFS）附近、真峰值不削顶、不是近乎无声。"""

    if m.audio is None:
        return _result(SKIPPED, "没有音轨，量不了响度")
    if m.loudness is None:
        return _result(SKIPPED, "没有量到响度，这一项没跑")
    integrated, peak = m.loudness.get("integrated"), m.loudness.get("true_peak")
    measured = {"integrated_lufs": integrated, "true_peak_dbtp": peak, "range_lu": m.loudness.get("range")}
    thresholds = {"target_lufs": LOUDNESS_TARGET_LUFS, "tolerance_lu": LOUDNESS_TOLERANCE_LU, "silent_below_lufs": LOUDNESS_SILENT_LUFS,
                  "true_peak_warn_dbtp": TRUE_PEAK_WARN_DBTP, "true_peak_fail_dbtp": TRUE_PEAK_FAIL_DBTP}
    hint = "检查各镜源片有没有声音、后期层的音量设置，再重新合成"
    # ebur128 在整条都低于门限时报 -70.0 LUFS、峰值 -inf：就是数字静音
    if integrated is None or integrated <= -69.9:
        return _result(FAIL, "成片几乎没有声音", notes=["整条音轨量不出响度（数字静音）"], hint=hint, measured=measured, thresholds=thresholds)
    if integrated < LOUDNESS_SILENT_LUFS:
        return _result(FAIL, "成片几乎没有声音", notes=[f"整体响度只有 {integrated:.1f} LUFS，目标是 {LOUDNESS_TARGET_LUFS:g}"],
                       hint=hint, measured=measured, thresholds=thresholds)
    notes: list[str] = []
    status = PASS
    off = integrated - LOUDNESS_TARGET_LUFS
    if abs(off) > LOUDNESS_TOLERANCE_LU:
        status = WARN
        notes.append(f"整体响度 {integrated:.1f} LUFS，比目标 {LOUDNESS_TARGET_LUFS:g} {'低' if off < 0 else '高'} {abs(off):.1f}，"
                     f"{'偏小声' if off < 0 else '偏大声'}")
    if peak is not None and peak >= TRUE_PEAK_FAIL_DBTP:
        status = FAIL
        notes.append(f"真峰值 {peak:.1f} dBTP，已经削顶")
    elif peak is not None and peak > TRUE_PEAK_WARN_DBTP:
        status = WARN if status == PASS else status
        notes.append(f"真峰值 {peak:.1f} dBTP，离削顶不到 1 dB")
    if status == FAIL:
        return _result(FAIL, "成片的声音削顶了", notes=notes, hint=hint, measured=measured, thresholds=thresholds)
    if status == WARN:
        return _result(WARN, "成片的响度偏离了归一目标", notes=notes, hint=hint, measured=measured, thresholds=thresholds)
    peak_text = f"{peak:.1f} dBTP" if peak is not None else "量不出"
    return _result(PASS, f"整体响度 {integrated:.1f} LUFS（目标 {LOUDNESS_TARGET_LUFS:g}），真峰值 {peak_text}",
                   measured=measured, thresholds=thresholds)


def check_silence(m: Measurements, e: Expectation) -> dict[str, Any]:
    """长静音段：不在声明的静音区间 / 插卡时段里，却连续几秒近乎无声。"""

    if m.audio is None:
        return _result(SKIPPED, "没有音轨，查不了静音段")
    if m.silence is None:
        return _result(SKIPPED, "没有量到静音段，这一项没跑")
    allowed = [*e.silence, *e.cards()]
    spans = _outside(m.silence, allowed, SILENCE_WARN_SECONDS)
    thresholds = {"noise_db": SILENCE_NOISE_DB, "warn_seconds": SILENCE_WARN_SECONDS, "fail_seconds": SILENCE_FAIL_SECONDS}
    measured = {"segments": [[round(a, 2), round(b, 2)] for a, b in spans], "declared": len(e.silence), "detected": len(m.silence)}
    if not spans:
        return _result(PASS, f"没有超过 {SILENCE_WARN_SECONDS:g} 秒的意外静音（声明的静音区间和插卡时段不算）",
                       measured=measured, thresholds=thresholds)
    longest = max(b - a for a, b in spans)
    notes = _span_notes(e, spans, "{a}–{b} 有 {d:.1f} 秒没有声音{where}")
    status = _cap_when_blind(e, FAIL if longest >= SILENCE_FAIL_SECONDS else WARN, notes)
    return _result(status, f"有 {len(spans)} 段意外的静音，最长 {longest:.1f} 秒", notes=notes, measured=measured, thresholds=thresholds,
                   hint="听一下这几处：是源片本来就没声，还是合成时丢了声音；有意留白就在后期层的 silence 里声明，之后不再提醒")


def check_black(m: Measurements, e: Expectation) -> dict[str, Any]:
    """黑场：插卡时段之外出现的连续黑画面。"""

    if m.video is None:
        return _result(SKIPPED, "没有画面流，查不了黑场")
    if m.black is None:
        return _result(SKIPPED, "没有量到黑场，这一项没跑")
    spans = _outside(m.black, e.cards(), BLACK_WARN_SECONDS)
    thresholds = {"warn_seconds": BLACK_WARN_SECONDS, "fail_seconds": BLACK_FAIL_SECONDS, "pixel_threshold": BLACK_PIXEL_THRESHOLD,
                  "picture_ratio": BLACK_PICTURE_RATIO}
    measured = {"segments": [[round(a, 2), round(b, 2)] for a, b in spans], "detected": len(m.black)}
    if not spans:
        return _result(PASS, f"没有超过 {BLACK_WARN_SECONDS:g} 秒的黑场（插卡时段不算）", measured=measured, thresholds=thresholds)
    longest = max(b - a for a, b in spans)
    notes = _span_notes(e, spans, "{a}–{b} 有 {d:.1f} 秒黑场{where}")
    status = _cap_when_blind(e, FAIL if longest >= BLACK_FAIL_SECONDS else WARN, notes)
    return _result(status, f"有 {len(spans)} 段黑场，最长 {longest:.1f} 秒", notes=notes, measured=measured, thresholds=thresholds,
                   hint="看一下这几处的源片：是模型出了黑帧，还是那一镜没接上；重出那一镜后重新合成")


def check_solid(m: Measurements, e: Expectation) -> dict[str, Any]:
    """纯色画面：整屏一个颜色（不是黑）持续一秒以上——多半是解码坏了的灰帧 / 绿帧或废片。只到提醒。"""

    if m.video is None:
        return _result(SKIPPED, "没有画面流，查不了纯色画面")
    if m.solid is None:
        return _result(SKIPPED, "没有量到纯色画面，这一项没跑")
    spans = _outside(m.solid, [*(m.black or ()), *e.cards()], SOLID_WARN_SECONDS)
    thresholds = {"warn_seconds": SOLID_WARN_SECONDS, "entropy_at_most": SOLID_ENTROPY}
    measured = {"segments": [[round(a, 2), round(b, 2)] for a, b in spans], "detected": len(m.solid)}
    if not spans:
        return _result(PASS, f"没有超过 {SOLID_WARN_SECONDS:g} 秒的纯色画面（黑场和插卡时段不算）", measured=measured, thresholds=thresholds)
    longest = max(b - a for a, b in spans)
    notes = _span_notes(e, spans, "{a}–{b} 有 {d:.1f} 秒整屏一个颜色{where}")
    if e.blind_to_cards:
        notes.append(_BLIND_NOTE)
    return _result(WARN, f"有 {len(spans)} 段整屏纯色的画面，最长 {longest:.1f} 秒", notes=notes, measured=measured, thresholds=thresholds,
                   hint="看一下这几处：整屏纯色多半是源片解码坏了，或那一镜出了废片")


def check_freeze(m: Measurements, e: Expectation) -> dict[str, Any]:
    """画面冻结：长时间逐帧完全相同，或中间没有帧。静态镜头是合法的，所以只到提醒；跨过镜头切点仍不动的单独点名。"""

    if m.video is None:
        return _result(SKIPPED, "没有画面流，查不了画面冻结")
    if m.freeze is None:
        return _result(SKIPPED, "没有量到画面冻结，这一项没跑")
    legal = [*(m.black or ()), *(m.solid or ()), *e.cards()]
    pieces = _outside(m.freeze, legal, FREEZE_DETECT_SECONDS)
    notes: list[str] = []
    reported: list[tuple[float, float]] = []
    cuts = e.cuts()
    for start, end in pieces:
        crossed = next(((prev, cur) for at, prev, cur in cuts
                        if start <= at - FREEZE_CUT_SIDE_SECONDS and end >= at + FREEZE_CUT_SIDE_SECONDS), None)
        if crossed is not None:
            reported.append((start, end))
            notes.append(f"{_clock(start)}–{_clock(end)} 画面有 {end - start:.1f} 秒完全不动，跨过了镜 {crossed[0]} 到镜 {crossed[1]} 的切点，"
                         "下一镜的画面可能没接上")
        elif end - start >= FREEZE_WARN_SECONDS:
            reported.append((start, end))
            notes.append(f"{_clock(start)}–{_clock(end)} 画面有 {end - start:.1f} 秒完全不动{_where(e, start, end)}")
    for start, end in _outside(m.pts_gaps, e.cards(), PTS_GAP_SECONDS):
        reported.append((start, end))
        notes.append(f"{_clock(start)}–{_clock(end)} 有 {end - start:.1f} 秒没有画面帧（时间戳断档），播放时会卡住")
    thresholds = {"warn_seconds": FREEZE_WARN_SECONDS, "across_cut_side_seconds": FREEZE_CUT_SIDE_SECONDS, "noise": FREEZE_NOISE,
                  "pts_gap_seconds": PTS_GAP_SECONDS}
    measured = {"segments": [[round(a, 2), round(b, 2)] for a, b in sorted(reported)], "detected": len(m.freeze), "pts_gaps": len(m.pts_gaps)}
    if not reported:
        return _result(PASS, f"没有超过 {FREEZE_WARN_SECONDS:g} 秒的静止画面（插卡时段不算）", measured=measured, thresholds=thresholds)
    longest = max(b - a for a, b in reported)
    if len(notes) > _MAX_NOTES:
        notes = notes[:_MAX_NOTES] + [f"还有 {len(notes) - _MAX_NOTES} 处没有列出"]
    if e.blind_to_cards:
        notes.append(_BLIND_NOTE)
    return _result(WARN, f"有 {len(reported)} 段画面长时间不动，最长 {longest:.1f} 秒", notes=notes, measured=measured, thresholds=thresholds,
                   hint="看一下这几处：静态镜头是正常的；跨切点还不动、或卡在一镜中间，多半是那一镜的源片画面比声音短，重出后重新合成")


def check_fresh(m: Measurements, e: Expectation) -> dict[str, Any]:
    """成片比镜头新：成片合成之后又重出 / 换过的镜头视频不在这份成片里。按文件修改时间比，只到提醒。"""

    ids = [str(row["id"]) for row in (e.timeline or ()) if row.get("kind") == "shot"] or list(e.spec_shot_ids)
    if e.video_dir is None or not ids:
        return _result(SKIPPED, "找不到镜头视频，比不了新旧")
    newer: list[str] = []
    seen = 0
    for shot_id in ids:
        try:
            stamp = (e.video_dir / f"{shot_id}.mp4").stat().st_mtime
        except OSError:
            continue
        seen += 1
        if stamp > m.mtime + FRESH_SLACK_SECONDS:
            newer.append(shot_id)
    if not seen:
        return _result(SKIPPED, "找不到镜头视频，比不了新旧")
    measured = {"newer_shots": newer, "shots_seen": seen}
    if newer:
        listed = "、".join(newer[:8]) + (f" 等 {len(newer)} 镜" if len(newer) > 8 else "")
        return _result(WARN, "成片可能不是用现在这批镜头合的", notes=[f"这些镜的视频在成片合成之后又换过：{listed}"],
                       hint="重新合成一次，成片才会用上新的镜头", measured=measured)
    return _result(PASS, "成片是在所有镜头视频之后合成的", measured=measured)


# --------------------------------------------------------------------------- 登记表与聚合


@dataclass(frozen=True)
class Check:
    """登记表的一行：``filters`` 是这一项离不开的 ffmpeg 滤镜；``scan`` = 要靠全片解码那一遍；``probe`` = 要靠 ffprobe。"""

    id: str
    label: str
    fn: Callable[[Measurements, Expectation], dict[str, Any]]
    filters: tuple[str, ...] = ()
    scan: bool = False
    probe: bool = False


CHECKS: tuple[Check, ...] = (
    Check("decode", "能完整解码", check_decode, scan=True),
    Check("spec", "规格对得上", check_spec, probe=True),
    Check("duration", "时长对得上时间线", check_duration, probe=True),
    Check("av_sync", "音画等长", check_av_sync, probe=True),
    Check("loudness", "响度", check_loudness, filters=("ebur128",), scan=True, probe=True),
    Check("silence", "长静音段", check_silence, filters=("silencedetect",), scan=True, probe=True),
    Check("black", "黑场", check_black, filters=("blackdetect",), scan=True, probe=True),
    Check("solid", "纯色画面", check_solid, filters=("entropy", "metadata"), scan=True, probe=True),
    Check("freeze", "画面冻结", check_freeze, filters=("freezedetect",), scan=True, probe=True),
    Check("fresh", "成片比镜头新", check_fresh),
)
CHECK_LABELS = {check.id: check.label for check in CHECKS}


def run_check(check: Check, m: Measurements, e: Expectation) -> dict[str, Any]:
    """跑登记表里的一项。前置条件不满足（ffmpeg 没跑起来、缺滤镜、流信息读不出）时记「没跑」并说原因——不算通过。"""

    if check.scan and not m.scan_ran:
        body = _result(SKIPPED, f"{m.scan_error or 'ffmpeg 没跑起来'}，这一项没跑")
    elif check.probe and m.probe_error:
        body = _result(SKIPPED, "ffprobe 读不出这份成片，这一项没跑")
    else:
        lacking = [name for name in check.filters if name in m.missing_filters]
        if lacking:
            body = _result(SKIPPED, f"这个 ffmpeg 没有 {' / '.join(lacking)} 滤镜，这一项没跑——换一个完整版的 ffmpeg 再验收")
        else:
            body = check.fn(m, e)
    return {"id": check.id, "label": check.label, **body}


def evaluate(m: Measurements, e: Expectation, *, only: Iterable[str] | None = None) -> list[dict[str, Any]]:
    wanted = set(only) if only is not None else None
    return [run_check(check, m, e) for check in CHECKS if wanted is None or check.id in wanted]


def summarize(checks: Sequence[Mapping[str, Any]]) -> tuple[str, dict[str, int]]:
    """聚合结论：有不通过 → ``fail``；否则有没跑的 → ``incomplete``（没跑不算通过）；否则有提醒 → ``warn``；全过才 ``pass``。"""

    summary = {status: sum(1 for row in checks if row.get("status") == status) for status in (PASS, WARN, FAIL, SKIPPED)}
    summary["total"] = len(checks)
    if summary[FAIL]:
        verdict = "fail"
    elif summary[SKIPPED] or not checks:
        verdict = "incomplete"
    elif summary[WARN]:
        verdict = "warn"
    else:
        verdict = "pass"
    return verdict, summary


# --------------------------------------------------------------------------- 结果清单


def manifest_path(spec: Mapping[str, Any]) -> Path:
    return _output_root(spec) / "manifests" / MANIFEST_NAME


def load_results(spec: Mapping[str, Any]) -> dict[str, Any]:
    """``manifests/final_checks.json`` 里各成片种类的结果 ``{kind: entry}``；文件不在、坏了都返回空表。"""

    data = _read_manifest(manifest_path(spec)) or {}
    results = data.get("results")
    return {kind: entry for kind, entry in results.items() if kind in KINDS and isinstance(entry, dict)} if isinstance(results, dict) else {}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _file_stamp(path: Path) -> dict[str, int]:
    stat = path.stat()
    return {"size_bytes": int(stat.st_size), "mtime_ns": int(stat.st_mtime_ns)}


def run_final_checks(
    spec: Mapping[str, Any],
    *,
    which: str = "auto",
    ffmpeg: str = "ffmpeg",
    ffprobe: str | None = None,
    filters: Iterable[str] | None = None,
    write: bool = True,
) -> dict[str, Any]:
    """对一条成片跑全部检查项，返回这一份成片的结果并（默认）原子写进 ``manifests/final_checks.json``。

    不改任何审片裁决、不动成片文件。``which``：``auto`` 交付版 / ``post`` 后期合成版 / ``final`` 装配版。"""

    film, kind = deliverable(spec, which)
    if not film.is_file():
        if which == "auto":
            raise FinalCheckError("还没有成片——先合成装配版或后期合成版，再做自动验收")
        raise FinalCheckError(f"还没有{KIND_LABELS[kind]}——先合成它，再做自动验收")
    started = time.monotonic()
    expect = build_expectation(spec, kind, film)
    before = _file_stamp(film)
    m = measure(film, ffmpeg=ffmpeg, ffprobe=ffprobe, filters=filters)
    checks = evaluate(m, expect)
    verdict, summary = summarize(checks)
    entry = {
        "kind": kind,
        "file": film.name,
        "fingerprint": {**before, "sha256": _sha256(film)},
        "expect_hash": expect.fingerprint(),
        "checked_at": round(time.time(), 3),
        "elapsed_seconds": round(time.monotonic() - started, 3),
        "expected": {"width": expect.width, "height": expect.height, "fps": expect.fps, "duration_seconds": expect.duration,
                     "timeline_source": expect.timeline_source, "timeline_items": len(expect.timeline or ())},
        "measured": {"duration_seconds": m.format_duration, "video_seconds": m.video_seconds, "audio_seconds": m.audio_seconds,
                     "frames": m.frames, "scan_seconds": m.scan_seconds},
        "verdict": verdict,
        "summary": summary,
        "checks": checks,
    }
    # 量的这段时间里成片被换掉了（另一边正好重新合成完）：结果对不上现在这份文件，不落盘
    if write and _file_stamp(film) == before:
        results = load_results(spec)
        results[kind] = entry
        atomic_write_json(manifest_path(spec), {"schema_version": SCHEMA_VERSION, "results": results})
    return entry


def check_status(spec: Mapping[str, Any], *, which: str = "auto") -> dict[str, Any]:
    """只读：这条成片有没有验收结果、结果过时了没有。不跑 ffmpeg，只读清单、看文件的字节数与修改时间。

    返回 ``{kind, file, exists, result, stale, stale_reason}``；``result`` 为 None = 还没验收过这一版。"""

    film, kind = deliverable(spec, which)
    exists = film.is_file()
    out: dict[str, Any] = {"kind": kind if exists else None, "file": film.name if exists else None, "exists": exists,
                           "result": None, "stale": False, "stale_reason": ""}
    if not exists:
        return out
    entry = load_results(spec).get(kind)
    if entry is None:
        return out
    out["result"] = entry
    recorded = entry.get("fingerprint") if isinstance(entry.get("fingerprint"), Mapping) else {}
    try:
        stamp = _file_stamp(film)
    except OSError:
        return out
    if (recorded.get("size_bytes"), recorded.get("mtime_ns")) != (stamp["size_bytes"], stamp["mtime_ns"]):
        out["stale"], out["stale_reason"] = True, "成片在这次验收之后重新合成过（或被换过），结果过时了——重新验收一次"
        return out
    try:
        current = build_expectation(spec, kind, film).fingerprint()
    except AssemblyError:
        return out
    if entry.get("expect_hash") != current:
        out["stale"], out["stale_reason"] = True, "分镜、交付设置或检查规则在这次验收之后改过，结果过时了——重新验收一次"
    return out


def failed_checks(entry: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    return [row for row in ((entry or {}).get("checks") or ()) if isinstance(row, Mapping) and row.get("status") == FAIL]


def final_check_problems(spec: Mapping[str, Any], status: Mapping[str, Any] | None = None) -> list[str]:
    """问题卡用的告警句：当前交付版、结果没过时、而且有「不通过」的项时，每项一句 ``全集：影响——改法``。
    提醒和没跑的项不进问题卡（成片页的验收卡上看得到）；结果过时了也不进——那是「该重跑」，不是成片有问题。
    ``status`` 是已经读好的 ``check_status(spec)``（详情接口读一次、摘要和问题卡共用）。"""

    if status is None:
        try:
            status = check_status(spec)
        except (AssemblyError, OSError, KeyError, TypeError, ValueError):
            return []
    if status.get("result") is None or status.get("stale"):
        return []
    out: list[str] = []
    for row in failed_checks(status["result"]):
        detail = (row.get("notes") or [row.get("message") or ""])[0]
        hint = str(row.get("hint") or "重新合成后再验收一次")
        out.append(f"全集：成片自动验收没过「{row.get('label')}」：{detail}——{hint}")
    return out


def brief(status: Mapping[str, Any]) -> dict[str, Any] | None:
    """成片审片处用的一小份摘要：结论、是否过时、不通过 / 提醒的项各一句。还没验收过返回 None。"""

    entry = status.get("result")
    if not isinstance(entry, Mapping):
        return None
    rows = [row for row in (entry.get("checks") or ()) if isinstance(row, Mapping)]

    def pick(state: str) -> list[dict[str, Any]]:
        return [{"id": row.get("id"), "label": row.get("label"), "message": row.get("message")} for row in rows if row.get("status") == state]

    return {"kind": entry.get("kind"), "verdict": entry.get("verdict"), "stale": bool(status.get("stale")),
            "summary": dict(entry.get("summary") or {}), "failed": pick(FAIL), "warned": pick(WARN), "skipped": pick(SKIPPED),
            "checked_at": entry.get("checked_at")}


def format_report(entry: Mapping[str, Any]) -> str:
    """命令行用的纯文本报告。"""

    marks = {PASS: "✓", WARN: "△", FAIL: "✗", SKIPPED: "-"}
    summary = entry.get("summary") or {}
    lines = [f"{KIND_LABELS.get(str(entry.get('kind')), entry.get('kind'))} {entry.get('file')}："
             f"{VERDICT_LABELS.get(str(entry.get('verdict')), entry.get('verdict'))}"
             f"（通过 {summary.get(PASS, 0)}，提醒 {summary.get(WARN, 0)}，不通过 {summary.get(FAIL, 0)}，没跑 {summary.get(SKIPPED, 0)}；"
             f"用时 {float(entry.get('elapsed_seconds') or 0):.1f} 秒）"]
    for row in entry.get("checks") or ():
        lines.append(f"{marks.get(row.get('status'), '?')} {row.get('label')}（{STATUS_LABELS.get(row.get('status'), row.get('status'))}）："
                     f"{row.get('message')}")
        lines.extend(f"    · {note}" for note in row.get("notes") or ())
        if row.get("hint"):
            lines.append(f"    → {row['hint']}")
    return "\n".join(lines)


__all__ = [
    "CHECKS", "CHECK_LABELS", "CHECKS_VERSION", "Check", "Expectation", "FinalCheckError", "KIND_LABELS", "MANIFEST_NAME",
    "Measurements", "STATUS_LABELS", "VERDICT_LABELS", "available_filters", "brief", "build_expectation", "check_status",
    "deliverable", "duration_tolerance", "evaluate", "failed_checks", "final_check_problems", "format_report", "load_results",
    "manifest_path", "measure", "run_check", "run_final_checks", "summarize",
]
