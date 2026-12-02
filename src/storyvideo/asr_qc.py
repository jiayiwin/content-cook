"""台词识别质检（ASR QC）——视频出来之后，把每镜的音轨识别成文字，跟 spec 里的台词比对。

有台词的镜里常有相当一部分被模型念错、念成乱语或干脆没念；
成片装配前没有任何一道闸能发现这件事，看成片才听出来。这一层把它变成机器闸：
字错率超过阈值 → 自动记「重摇」，附上「期望 / 听到」，人只需要重出，不用逐条听。

2026-12 起报告里还记**时间**：每镜人声的开口 / 收口（镜内秒）、逐句台词的时间窗、被识别的那条视频的指纹。
视频模型把台词放在镜里哪一段是不确定的（常放到镜尾），这些时间给三处用：入出点会不会截掉台词
（``speech_timing.cut_conflict_warnings``）、字幕窗（装配 / 后期层优先用它）、按模型累计的台词实测记录
（``genkit.speech_stats``）。视频重出后指纹对不上，旧时间一律不再采用。

引擎：faster-whisper（离线，CPU int8）；
模型第一次用会从 HuggingFace 拉一次（small 约 460MB），之后走本地缓存。
纯函数（cer / normalize / judge / align_lines）不依赖模型，可单测；transcribe 才需要模型。
"""

from __future__ import annotations

import difflib
import re
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

DEFAULT_MODEL = "small"
DEFAULT_THRESHOLD = 0.3   # 字错率 ≤ 30% 判通过；ASR 自身对同音字/繁简有噪声，20% 以内基本都是识别噪声
REVIEW_BAND = 0.45        # 30%—45% 判「待人耳复核」（错字以同音字为主、人耳能听懂的那种），不自动记重摇
STRAY_SPEECH_MIN_CHARS = 3  # 无台词镜里识别出 ≥3 个字 → 多余语音（模型自己编了台词）

# 识别引擎的「幻听」：Whisper 在没有人声的片段（纯环境声、纯配乐、静音）上会吐出训练语料里的片尾套话——
# 字幕组署名、求关注、感谢观看。它们不是视频里的人声，不能算「无台词镜冒出了多余语音」：那一类会被自动记成重拍，
# 重拍是要花钱的。只在**整段识别结果就是一句套话**时才当幻听（去掉标点空格后整句匹配）；套话前后还有别的字，
# 说明确实有人在说话，照常算多余语音。真实出片里见过的是第一条（两镜无台词的镜各被识别成同一句字幕署名）。
_HALLUCINATED_CREDITS = re.compile(
    r"(?:(?:中文)?字幕(?:by|由|组|君|志愿者|制作|提供|翻译|校对|来自)?[一-鿿0-9A-Za-z]{0,16}"
    r"|[一-鿿0-9A-Za-z]{0,12}(?:amaraorg|社区提供)[一-鿿0-9A-Za-z]{0,8}"
    r"|请不吝点赞订阅转发打赏[一-鿿0-9A-Za-z]{0,16}"
    r"|(?:谢谢|感谢)(?:大家|各位)?(?:的)?(?:观看|收看|收听|聆听)"
    r"|(?:优优独播剧场|yoyotelevisionseriesexclusive)[一-鿿0-9A-Za-z]{0,40}"
    r"|subtitles?by[0-9A-Za-z]{0,40}"
    r"|(?:thanks|thankyou)(?:somuch)?forwatching)",
    re.IGNORECASE,
)


def is_hallucinated_credit(heard: str) -> bool:
    """整段识别结果是不是一句识别引擎自己编的片尾套话（字幕署名 / 求关注 / 感谢观看）。"""

    text = normalize(heard)
    return bool(text) and _HALLUCINATED_CREDITS.fullmatch(text) is not None
REPORT_SCHEMA = 2         # 2 = 行里带时间与视频指纹；1 = 只有文字（老报告，照常能读）
# 逐句对时间：一句台词里至少这么大比例的字在识别文字里按顺序对上，才给这句时间；不够就留空（宁缺毋滥）
LINE_MATCH_MIN = 0.6
LINE_MIN_CHARS = 2        # 一个字的台词（「嗯」「哦」）对不稳，不给时间
SNAP_SECONDS = 0.6        # 开口 / 收口往音轨里最近的声音边界校正时，最多挪这么远（见 snap_to_runs）

_STRIP_RE = re.compile(r"[^一-鿿0-9A-Za-z]")


def normalize(text: str) -> str:
    """只留汉字/数字/字母，去标点空格；繁体按常见对照折成简体后再比（ASR 常吐繁体）。"""

    return _STRIP_RE.sub("", _to_simplified(text or ""))


_T2S = str.maketrans(
    "們這說時們來個為裡後開關點東西與過還沒對會麼樣經現們兒問題頭見聽發長間動氣認識覺實體業從嗎啊喔們車門電話錢買賣紅綠燈狗媽爸謝寶貝",
    "们这说时们来个为里后开关点东西与过还没对会么样经现们儿问题头见听发长间动气认识觉实体业从吗啊哦们车门电话钱买卖红绿灯狗妈爸谢宝贝",
)


def _to_simplified(text: str) -> str:
    return text.translate(_T2S)


def cer(expected: str, heard: str) -> float | None:
    """字错率：1 - 最长公共子串块匹配数 / 期望字数。期望为空返回 None。"""

    exp, got = normalize(expected), normalize(heard)
    if not exp:
        return None
    matcher = difflib.SequenceMatcher(None, exp, got, autojunk=False)
    matched = sum(block.size for block in matcher.get_matching_blocks())
    return round(1.0 - matched / len(exp), 3)


def judge(expected: str, heard: str, *, threshold: float = DEFAULT_THRESHOLD) -> dict[str, Any]:
    """一镜的判定。返回 {status: pass|fail|stray|silent|no_lines, cer, expected, heard}。"""

    value = cer(expected, heard)
    if value is None:
        if is_hallucinated_credit(heard):
            # 识别引擎在无人声片段上的套话：不算多余语音，听到的原文留着给人看
            return {"status": "no_lines", "cer": None, "expected": expected, "heard": heard, "hallucination": True}
        stray = len(normalize(heard)) >= STRAY_SPEECH_MIN_CHARS
        return {"status": "stray" if stray else "no_lines", "cer": None, "expected": expected, "heard": heard}
    if not normalize(heard):
        return {"status": "silent", "cer": 1.0, "expected": expected, "heard": heard}
    if value <= threshold:
        status = "pass"
    elif value <= REVIEW_BAND:
        status = "review"
    else:
        status = "fail"
    return {"status": status, "cer": value, "expected": expected, "heard": heard}


class Transcript(str):
    """一次识别的结果。本身就是拼好的文字——老调用方（和测试替身）照旧当 ``str`` 用；
    另带 ``segments``（``[{start, end, text, words: [{start, end, text}]}]``，镜内秒）与音频时长 ``duration``。"""

    segments: tuple[dict[str, Any], ...]
    duration: float | None

    def __new__(cls, text: str, segments: Iterable[Mapping[str, Any]] = (), duration: float | None = None) -> "Transcript":
        self = super().__new__(cls, text)
        self.segments = tuple(dict(s) for s in segments)
        self.duration = duration
        return self


def transcribe_file(path: str | Path, *, model: str = DEFAULT_MODEL, language: str = "zh") -> Transcript:
    """用 faster-whisper 把一个媒体文件的语音识别成文字（各段拼接），并保留每段、每个词的起止时间。

    逐词时间（``word_timestamps``）只多一步对齐，不改解码出的文字；单镜音频只有几秒到十几秒，落在一个 30 秒窗里。"""

    from faster_whisper import WhisperModel  # 延迟导入：没装也不影响其他功能

    if model not in _model_cache:
        _model_cache[model] = WhisperModel(model, device="cpu", compute_type="int8")
    segments, info = _model_cache[model].transcribe(
        str(path), language=language, beam_size=5, vad_filter=True, word_timestamps=True)
    rows: list[dict[str, Any]] = []
    for segment in segments:
        words = [{"start": float(w.start), "end": float(w.end), "text": str(w.word)}
                 for w in (getattr(segment, "words", None) or ())]
        rows.append({"start": float(segment.start), "end": float(segment.end), "text": str(segment.text), "words": words})
    duration = getattr(info, "duration", None)
    return Transcript("".join(r["text"] for r in rows), rows, float(duration) if duration else None)


_model_cache: dict[str, Any] = {}


def _as_transcript(value: Any) -> Transcript:
    """识别函数的返回值归一：``Transcript`` 原样；``{text, segments, duration}`` 字典照收；纯字符串 = 没有时间。"""

    if isinstance(value, Transcript):
        return value
    if isinstance(value, Mapping):
        segments = [s for s in (value.get("segments") or ()) if isinstance(s, Mapping)]
        text = value.get("text")
        if text is None:
            text = "".join(str(s.get("text") or "") for s in segments)
        duration = value.get("duration")
        return Transcript(str(text), segments, float(duration) if isinstance(duration, (int, float)) and duration > 0 else None)
    return Transcript(str(value or ""))


def _span(unit: Mapping[str, Any]) -> tuple[float, float] | None:
    try:
        start, end = float(unit.get("start")), float(unit.get("end"))
    except (TypeError, ValueError):
        return None
    return (start, end) if end >= start >= 0 else None


def char_times(segments: Sequence[Mapping[str, Any]]) -> list[tuple[str, float, float]]:
    """把识别结果摊成「归一化后的每个字 → (起, 止)」。有逐词时间用逐词（一个词里的几个字均分这个词的时长），
    没有就按整段均分（误差大得多，调用方据 ``timing`` 字段知道是哪种）。标点、空格不占位。"""

    out: list[tuple[str, float, float]] = []
    for segment in segments:
        words = [w for w in (segment.get("words") or ()) if isinstance(w, Mapping)]
        for unit in (words or [segment]):
            chars = normalize(str(unit.get("text") or unit.get("word") or ""))
            span = _span(unit)
            if not chars or span is None:
                continue
            step = (span[1] - span[0]) / len(chars)
            out.extend((ch, span[0] + i * step, span[0] + (i + 1) * step) for i, ch in enumerate(chars))
    return out


def align_lines(lines: Sequence[str], chars: Sequence[tuple[str, float, float]]) -> list[dict[str, float] | None]:
    """把期望台词逐句对到识别出的字上，返回每句的 ``{start, end}``（镜内秒）；对不稳的那句是 None。

    办法：期望台词全部归一化后首尾相接，和识别文字做一次最长公共块匹配（``difflib``，与字错率同一套）；匹配块在两边
    都是单调的，所以各句的时间天然按顺序、不交叉。一句的起点 = 它第一个对上的字的起点，终点 = 最后一个对上的字的终点；
    句首 / 句尾没对上的字（多半是同音字）按「一个字换一个字」向外各让出同样多个识别字，但不越过相邻句对上的字。

    给不出时间（返回 None）的情形：这句归一化后不足 ``LINE_MIN_CHARS`` 个字；对上的字不到 ``LINE_MATCH_MIN``。
    会对偏的情形（调用方要知道）：模型把两句念反了、同一句话念了两遍（只会对上其中一处）、几个人抢话叠在一起；
    逐词时间本身有 ±0.2 秒量级的误差，开口前有长静音时第一个字的起点偏早；没有逐词时间时是段内均分，更粗。"""

    result: list[dict[str, float] | None] = [None] * len(lines)
    heard = "".join(ch for ch, _s, _e in chars)
    normalized = [normalize(text) for text in lines]
    expected = "".join(normalized)
    if not heard or not expected:
        return result
    mapping = [-1] * len(expected)
    for block in difflib.SequenceMatcher(None, expected, heard, autojunk=False).get_matching_blocks():
        for k in range(block.size):
            mapping[block.a + k] = block.b + k
    hits: list[list[int]] = []
    edges: list[tuple[int, int]] = []        # 每句句首 / 句尾没对上的字数
    offset = 0
    for text in normalized:
        span = mapping[offset: offset + len(text)]
        offset += len(text)
        hit = [j for j in span if j >= 0]
        hits.append(hit)
        if hit:
            lead = next(i for i, j in enumerate(span) if j >= 0)
            trail = next(i for i, j in enumerate(reversed(span)) if j >= 0)
            edges.append((lead, trail))
        else:
            edges.append((0, 0))
    for index, (text, hit) in enumerate(zip(normalized, hits)):
        if len(text) < LINE_MIN_CHARS or len(hit) < LINE_MIN_CHARS or len(hit) / len(text) < LINE_MATCH_MIN:
            continue
        previous = next((hits[i][-1] for i in range(index - 1, -1, -1) if hits[i]), -1)
        following = next((hits[i][0] for i in range(index + 1, len(hits)) if hits[i]), len(chars))
        first = max(previous + 1, hit[0] - edges[index][0])
        last = min(following - 1, hit[-1] + edges[index][1])
        result[index] = {"start": round(chars[first][1], 3), "end": round(chars[last][2], 3)}
    return result


def video_stamp(path: str | Path) -> dict[str, Any]:
    """被识别的那条视频的指纹：内容哈希（权威）+ 字节数与修改时间（界面每次刷新都要判新旧，先比这两项，省得反复算哈希）。"""

    from .qc import artifact_sha256

    target = Path(path)
    stat = target.stat()
    return {"sha256": artifact_sha256(target), "size": stat.st_size, "mtime_ns": stat.st_mtime_ns}


def _audio_analysis(video: Path, usable_seconds: float) -> tuple[float | None, list[tuple[float, float]]]:
    """装配层的人声包络分析（同一套函数、同一个阈值），给识别结果补两样东西：

    * 没写 ``cut_in`` 的台词镜装配时会自动掐头——这里算出会掐到第几秒，入出点检查才知道片中实际用的是源片哪一段；
    * 有声音的时间段（``[(起, 止)]``），用来校正开口时间，见 :func:`snap_to_runs`。

    分析不了（没有 ffmpeg、文件读不出）返回 ``(None, [])``，不拦识别。"""

    try:
        from .assembly import _segments_from_envelope, _speech_envelope, _trim_from_envelope

        envelope = _speech_envelope(video, ffmpeg="ffmpeg", timeout_seconds=120.0)
        return round(float(_trim_from_envelope(envelope, usable_seconds)), 3), list(_segments_from_envelope(envelope))
    except Exception:  # noqa: BLE001 - 这只是辅助数字
        return None, []


def snap_to_runs(start: float, end: float, runs: Sequence[tuple[float, float]]) -> tuple[float, float]:
    """用音轨里「有声音的时间段」校正一段人声的起止（镜内秒）。

    识别引擎先切掉静音再解码，切的时候在人声前留了约 0.4 秒的垫头，停顿之后第一个字的起点就会偏早这么多（本机合成的
    样本实测 0.2–0.4 秒）。校正办法：起点落在静音里、且 ``SNAP_SECONDS`` 内就有一段声音开始 → 挪到那段声音的开头；
    终点落在静音里、且之前 ``SNAP_SECONDS`` 内有一段声音刚结束 → 挪到那段声音的结尾。起止本来就落在有声音的段里
    （全程有环境声 / 配乐的片子就是这样）一律不动——那时没有可靠的静音边界，宁可用识别引擎的原值。"""

    def inside(t: float) -> bool:
        return any(a <= t <= b for a, b in runs)

    new_start, new_end = start, end
    if not inside(start):
        ahead = [a for a, _b in runs if start < a <= start + SNAP_SECONDS]
        if ahead:
            new_start = min(ahead)
    if not inside(end):
        behind = [b for _a, b in runs if end - SNAP_SECONDS <= b < end]
        if behind:
            new_end = max(behind)
    return (round(new_start, 3), round(new_end, 3)) if new_end - new_start >= 0.1 else (start, end)


def video_sources(spec: Mapping[str, Any]) -> dict[str, tuple[str, str]]:
    """每镜视频真实是谁出的：``{shot_id: (来源, 模型)}``，从账本 jobs 表读（DESIGN §52，只读打开）。
    没有账本、没提交过、账本没记来源的镜不在结果里——问不到就不猜。"""

    project_root = spec.get("project_root")
    if not project_root:
        return {}
    try:
        from genkit.store import RunStore

        from .runtime import ledger_path
        from .state import make_step_id

        path = ledger_path(project_root)
        if not path.is_file():
            return {}
        run_id = str(spec.get("id") or Path(str(spec["output_root"])).name)
        with RunStore(path, readonly=True) as store:
            if store.get_run(run_id) is None:
                return {}
            jobs = {str(job["step_id"]): job for job in store.snapshot(run_id).get("jobs") or () if job}
        out: dict[str, tuple[str, str]] = {}
        for shot in spec.get("shots", ()):
            if not isinstance(shot, Mapping):
                continue
            job = jobs.get(make_step_id("videos", str(shot.get("id"))))
            if not job or int(job.get("attempt") or 0) <= 0:
                continue
            provider, model = str(job.get("provider") or ""), str(job.get("model") or "")
            if provider or model:
                out[str(shot.get("id"))] = (provider, model)
        return out
    except Exception:  # noqa: BLE001 - 账本读不了不该让识别闸失败
        return {}


def _record_speech_stats(spec: Mapping[str, Any], rows: Sequence[Mapping[str, Any]]) -> None:
    """把这次识别里有台词的镜记进本机的「台词实测记录」（按来源 + 模型累计，``genkit.speech_stats``）。
    只记账本里查得到来源的镜；记不进去（目录不可写等）不影响识别结果。"""

    try:
        from genkit import speech_stats

        sources = video_sources(spec)
        samples = []
        for row in rows:
            source = sources.get(str(row.get("shot_id")))
            sha = (row.get("video") or {}).get("sha256") if isinstance(row.get("video"), Mapping) else None
            if source is None or not sha or row.get("status") not in speech_stats.COUNTED_STATUSES:
                continue
            samples.append({"project": str(spec.get("id") or ""), "shot": str(row.get("shot_id")), "video_sha256": sha,
                            "provider": source[0], "model": source[1], "status": row.get("status"),
                            "speech_start": row.get("speech_start"), "duration": row.get("duration")})
        if samples:
            speech_stats.record(samples)
    except Exception:  # noqa: BLE001
        return


def summarize_rows(rows: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    return {
        "with_lines": sum(1 for r in rows if r["status"] in {"pass", "review", "fail", "silent"}),
        "pass": sum(1 for r in rows if r["status"] == "pass"),
        "review": sum(1 for r in rows if r["status"] == "review"),
        "fail": sum(1 for r in rows if r["status"] in {"fail", "silent"}),
        "stray": sum(1 for r in rows if r["status"] == "stray"),
        "missing_video": sum(1 for r in rows if r["status"] == "missing_video"),
    }


def run_asr_qc(
    spec: Mapping[str, Any],
    *,
    shots: Iterable[str] | None = None,
    threshold: float = DEFAULT_THRESHOLD,
    model: str = DEFAULT_MODEL,
    transcribe: Callable[[Path], Any] | None = None,
    analyse: Callable[[Path, float], tuple[float | None, Sequence[tuple[float, float]]]] | None = None,
) -> dict[str, Any]:
    """对一集已生成的视频逐镜识别并判定。不改任何状态，只返回报告并写 manifests/asr_qc.json。

    ``transcribe`` 可注入（测试用）；默认走 faster-whisper。它可以返回 :class:`Transcript`、``{text, segments, duration}``
    字典，或只返回一段文字（那就没有时间，行里时间字段全是 null）。``analyse(视频, 可用秒数)`` 也可注入：返回
    ``(没写 cut_in 时装配会自动掐到第几秒, 音轨里有声音的时间段)``，默认用装配层的人声包络（:func:`_audio_analysis`）。

    每行除了判定，还记：``speech_start`` / ``speech_end``（人声开口 / 收口，镜内秒，没识别出人声为 null）、
    ``line_times``（逐句台词的 ``{start, end}``，对不稳为 null，办法与失效情形见 :func:`align_lines`）、
    ``timing``（``words`` 逐词 / ``segments`` 只有分段 / null）、``duration``（音频时长）、``auto_cut_in``、
    ``video``（被识别的那条视频的指纹，见 :func:`video_stamp`）。有台词的镜的开口 / 收口再按音轨里的声音边界校正一次
    （:func:`snap_to_runs`）。

    只识别一部分镜（``shots``）时，文件里其余镜上次的结果原样留着（新旧靠指纹判），返回值仍只含这次识别的镜。
    """

    from .state import atomic_write_json

    output_root = Path(spec["output_root"])
    wanted = set(shots) if shots else None
    fn = transcribe or (lambda p: transcribe_file(p, model=model))
    analyse = analyse or _audio_analysis
    rows: list[dict[str, Any]] = []
    for shot in spec.get("shots", ()):
        if not isinstance(shot, Mapping):
            continue
        shot_id = str(shot.get("id"))
        if wanted is not None and shot_id not in wanted:
            continue
        video = output_root / "02_video" / f"{shot_id}.mp4"
        lines = [str(line.get("zh") or "") for line in (shot.get("lines") or ()) if isinstance(line, Mapping)]
        expected = "".join(lines)
        if not video.is_file():
            rows.append({"shot_id": shot_id, "status": "missing_video", "cer": None, "expected": expected, "heard": ""})
            continue
        heard = _as_transcript(fn(video))
        chars = char_times(heard.segments)
        row: dict[str, Any] = {"shot_id": shot_id, **judge(expected, str(heard), threshold=threshold)}
        if row.get("hallucination"):
            chars = []   # 识别引擎自己编的套话不是人声：不记开口 / 收口，免得被当成真有人说话
        row["speech_start"] = round(chars[0][1], 3) if chars else None
        row["speech_end"] = round(chars[-1][2], 3) if chars else None
        row["line_times"] = align_lines(lines, chars)
        row["timing"] = (("words" if any(s.get("words") for s in heard.segments) else "segments") if chars else None)
        row["duration"] = round(heard.duration, 3) if heard.duration else None
        row["auto_cut_in"] = None
        if lines and chars:
            try:
                planned = float(shot.get("dur"))
                auto_cut, runs = analyse(video, min(planned, heard.duration) if heard.duration else planned)
            except (TypeError, ValueError):
                auto_cut, runs = None, []
            row["auto_cut_in"] = auto_cut
            if runs:
                # 停顿之后第一个字的起点偏早：往音轨里最近的声音边界校正（每句各校一次，句与句的先后不会乱）
                row["speech_start"], row["speech_end"] = snap_to_runs(row["speech_start"], row["speech_end"], runs)
                row["line_times"] = [
                    dict(zip(("start", "end"), snap_to_runs(t["start"], t["end"], runs))) if t else None
                    for t in row["line_times"]
                ]
        try:
            row["video"] = video_stamp(video)
        except OSError:
            row["video"] = None
        rows.append(row)
    report = {
        "schema_version": REPORT_SCHEMA,
        "engine": "faster-whisper",
        "model": model,
        "threshold": threshold,
        "rows": rows,
        "summary": summarize_rows(rows),
    }
    manifest = output_root / "manifests" / "asr_qc.json"
    stored = report
    if wanted is not None:
        # 只识别了一部分镜：别把其余镜上次的结果冲掉（文件是这一集唯一的一份识别记录）
        fresh = {r["shot_id"]: r for r in rows}
        kept = {str(r.get("shot_id")): r for r in _previous_rows(manifest) if str(r.get("shot_id")) not in fresh}
        order = [str(s.get("id")) for s in spec.get("shots", ()) if isinstance(s, Mapping)]
        merged = [fresh.get(sid) or kept.get(sid) for sid in order]
        merged = [r for r in merged if r is not None]
        stored = {**report, "rows": merged, "summary": summarize_rows(merged)}
    atomic_write_json(manifest, stored)
    _record_speech_stats(spec, rows)
    return report


def _previous_rows(manifest: Path) -> list[dict[str, Any]]:
    import json

    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = data.get("rows") if isinstance(data, Mapping) else None
    return [r for r in (rows or ()) if isinstance(r, dict) and r.get("status")]


def failed_shot_ids(report: Mapping[str, Any], *, include_stray: bool = True) -> list[str]:
    bad = {"fail", "silent"} | ({"stray"} if include_stray else set())
    return [r["shot_id"] for r in report.get("rows", ()) if r.get("status") in bad]


def retake_reason(row: Mapping[str, Any]) -> str:
    status = row.get("status")
    if status == "silent":
        return f"ASR 质检：没有识别到语音（期望「{row.get('expected')}」）"
    if status == "stray":
        return f"ASR 质检：无台词镜里出现语音「{row.get('heard')}」"
    return f"ASR 质检：字错率 {row.get('cer')}（期望「{row.get('expected')}」，听到「{row.get('heard')}」）"


__all__ = ["cer", "judge", "normalize", "run_asr_qc", "failed_shot_ids", "retake_reason", "transcribe_file",
           "Transcript", "char_times", "align_lines", "video_stamp", "video_sources", "summarize_rows", "snap_to_runs", "REPORT_SCHEMA"]
