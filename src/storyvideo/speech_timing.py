"""台词识别报告里的时间怎么用：新旧判断、每镜的处置建议、入出点会不会截掉台词、字幕窗。

报告本身由 ``asr_qc.run_asr_qc`` 写（manifests/asr_qc.json）。这里全是读它的一方，都是纯函数或只读文件：

* :func:`row_fresh` —— 报告里记的视频指纹和现在盘上的那条对不对得上；对不上（视频重出过）的行，时间一律不再采用。
* :func:`advise` —— 在 通过 / 待复核 / 失败 之上给一句处置建议：原声可用、先听一遍、这镜改走配音、重拍。
  只是多出来的信息，不改 ``--record-retakes`` 记不记重摇。
* :func:`cut_suggestion` / :func:`cut_conflict_warnings` —— 某镜声明的 ``cut_in`` / ``use_seconds`` 会截掉识别到的
  台词时给问题卡和建议值。这类检查依赖出片后的识别报告，所以不在 ``lint``（那里只看 spec），在详情接口里接进问题卡。
* :func:`recognized_windows` —— 装配 / 后期层的字幕窗：spec 显式写的 > 这里（新鲜的逐句时间）> 原来的估算。
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Mapping, Sequence

# 入出点建议：入点留在开口前这么多秒（与装配层自动掐头留的 _SPEECH_KEEP_SECONDS 同一个数），出点留在收口后这么多秒
CUT_LEAD_SECONDS = 0.35
CUT_TAIL_SECONDS = 0.4
# 截掉不到这么多不报：逐词时间本身就有 ±0.2 秒量级的误差
CUT_TOLERANCE_SECONDS = 0.15
MIN_USE_SECONDS = 0.5          # spec 对 use_seconds 的下限
# 字幕窗：比开口早一点亮、收口后多留一会儿（人读字比听声慢）
SUBTITLE_LEAD_SECONDS = 0.1
SUBTITLE_TAIL_SECONDS = 0.3
_TIMED_STATUSES = frozenset({"pass", "review"})   # 念的是台词本身的行，时间才代表「台词在哪」
_OFFSCREEN_MODES = frozenset({"narration", "offscreen_narration"})


def load_rows(output_root: str | Path) -> dict[str, dict[str, Any]]:
    """manifests/asr_qc.json 的逐镜结果，按镜号索引；没跑过、读不出都是空。"""

    path = Path(output_root) / "manifests" / "asr_qc.json"
    if not path.is_file():
        return {}
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    rows = report.get("rows") if isinstance(report, Mapping) else None
    return {str(r.get("shot_id")): r for r in (rows or ()) if isinstance(r, dict)}


def row_fresh(row: Mapping[str, Any] | None, video: str | Path, *, strict: bool = False) -> bool | None:
    """这一行识别的是不是盘上现在这条视频。True = 是；False = 视频换过了（旧时间不能再用）；
    None = 老报告没记指纹，说不清（时间字段本来也没有）。

    默认先比字节数和修改时间，都一样就认（界面每次刷新都要判，不反复读整个文件）；修改时间变了、字节数没变再算哈希
    （复制出来的新版本就是这种情况）。``strict=True`` 一律算哈希——装配成片用它，不靠修改时间。"""

    stamp = row.get("video") if isinstance(row, Mapping) else None
    if not isinstance(stamp, Mapping) or not stamp.get("sha256"):
        return None
    target = Path(video)
    try:
        stat = target.stat()
    except OSError:
        return False
    if stat.st_size != stamp.get("size"):
        return False
    if not strict and stat.st_mtime_ns == stamp.get("mtime_ns"):
        return True
    from .qc import artifact_sha256

    try:
        return artifact_sha256(target) == stamp.get("sha256")
    except OSError:
        return False


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        return None
    return float(value)


def _line_texts(shot: Mapping[str, Any]) -> list[str]:
    return [str(line.get("zh") or "") for line in (shot.get("lines") or ()) if isinstance(line, Mapping)]


def speech_window(row: Mapping[str, Any]) -> tuple[float, float] | None:
    """这一镜「台词」落在源片的哪一段：逐句都对上了就取第一句开口到最后一句收口（不算模型多念出来的字），
    否则退到整段人声的开口 / 收口。没有时间返回 None。"""

    times = row.get("line_times")
    if isinstance(times, list) and times and all(isinstance(t, Mapping) for t in times):
        start, end = _number(times[0].get("start")), _number(times[-1].get("end"))
        if start is not None and end is not None and end > start:
            return start, end
    start, end = _number(row.get("speech_start")), _number(row.get("speech_end"))
    return (start, end) if start is not None and end is not None and end > start else None


# ---------------------------------------------------------------------------- 处置建议


def advise(row: Mapping[str, Any] | None, *, spec: Mapping[str, Any] | None = None,
           shot: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
    """一镜的处置建议：``{action, reason, notes, dubbed, missing_tts}``；无台词也没多余人声、没有视频的镜返回 None。

    ``action``：``keep`` 原声可用 · ``listen`` 先人耳听一遍 · ``dub`` 这镜改走配音 · ``retake`` 重拍。规则：

    * 通过 → 原声可用；待复核（多半是同音字）→ 先听一遍。
    * 有人声但念错 → 改走配音：画面已经有了，配音只是后期层的事，不用重出视频。说话角色没绑 TTS 音色时仍然建议配音
      （绑音色不花钱、绑一次全集能用，重拍要花钱还可能再错），但在 ``missing_tts`` / ``notes`` 里点名先去绑；
      这镜露嘴（近景 / 特写）时提醒口型可能对不上。
    * 该说话没说：画面里的嘴没动，配音会穿帮 → 重拍；这一镜本来就是画外说话方式（不用对口型）→ 改走配音。
    * 无台词镜里冒出人声 → 重拍（只想去掉声音可以在后期给这一镜静音）。

    ``spec`` / ``shot`` 不给时只按识别结果判（不知道音色、说话方式、是否已经在配音）。纯函数。"""

    if not isinstance(row, Mapping):
        return None
    status = str(row.get("status") or "")
    if status not in {"pass", "review", "fail", "silent", "stray"}:
        return None
    out: dict[str, Any] = {"action": "keep", "reason": "", "notes": [], "dubbed": False, "missing_tts": []}
    if status == "pass":
        out["reason"] = "原声可用"
        return out
    if status == "review":
        out.update(action="listen", reason="错的多半是同音字，先听一遍：听得懂就留原声，听不懂这镜改走配音")
        return out
    if status == "stray":
        out.update(action="retake", reason=f"无台词镜里冒出了人声「{row.get('heard') or ''}」，建议重拍")
        out["notes"].append("只想去掉这段声音，可以在后期给这一镜加一段静音，不用重拍")
        return out
    sid = str((shot or {}).get("id") or row.get("shot_id") or "")
    offscreen = str((shot or {}).get("speech_mode") or "") in _OFFSCREEN_MODES
    if status == "silent" and not offscreen:
        out.update(action="retake", reason="该说话没说（没识别到人声）：画面里的嘴没动，配音会穿帮，建议重拍")
        return out
    out["action"] = "dub"
    out["reason"] = ("没识别到人声；这一镜是画外说话方式，不用对口型，改走配音把台词补上" if status == "silent"
                     else f"有人声但念错了（字错率 {row.get('cer')}）：画面留着，这镜改走配音")
    if spec is not None and sid:
        from .post_layers import dubbing_plan

        out["dubbed"] = sid in dubbing_plan(spec)["shots"]
        # 「如果只给这一镜开配音」会缺谁的音色、有没有口型风险：借 dubbing_plan 同一套规则，不另写一份
        graphics = spec.get("post_graphics") if isinstance(spec.get("post_graphics"), Mapping) else {}
        probe = {**spec, "post_graphics": {**graphics, "dubbing": {"mode": "shots", "shots": [sid]}}}
        plan = dubbing_plan(probe)
        cast = spec.get("cast") if isinstance(spec.get("cast"), Mapping) else {}
        names = []
        for who in plan["missing_tts_cast"]:
            member = cast.get(who) if isinstance(cast.get(who), Mapping) else {}
            names.append(str(member.get("name") or who))
        out["missing_tts"] = names
        if out["dubbed"]:
            out["notes"].append("这一镜已经在走配音，成片里配音会盖过原声")
        if names:
            out["notes"].append(f"先去角色页给{'、'.join(names)}绑一个 TTS 音色，不绑的话后期合成会被拦下")
        if sid in plan["lip_risk"]:
            out["notes"].append("这一镜露嘴，配音可能对不上口型：介意就重拍，或把它改成画外说话方式")
    return out


# ---------------------------------------------------------------------------- 入出点


def used_window(shot: Mapping[str, Any], row: Mapping[str, Any]) -> tuple[float, float, bool] | None:
    """这一镜在片中用的是源片哪一段：``(入点, 出点, 入点是否确切)``，与装配层同一口径。

    入点：写了 ``cut_in`` 就是它；没写、有台词的镜装配时按人声包络自动掐头——识别时已经用同一套分析记下
    ``auto_cut_in``，有就用；没有（老报告 / 当时没有 ffmpeg）就取装配层可能掐到的最晚位置，这时入点不确切，
    只有「怎么掐都保不住」才算冲突。出点 = 入点 + ``use_seconds``，不超过可用时长。"""

    planned = _number(shot.get("dur"))
    if planned is None or planned <= 0:
        return None
    recorded = _number(row.get("duration"))
    usable = min(planned, recorded) if recorded else planned
    declared = _number(shot.get("cut_in"))
    exact = True
    if declared is not None:
        start = declared
    else:
        auto = _number(row.get("auto_cut_in"))
        if auto is not None:
            start = auto
        else:
            window = speech_window(row)
            onset = window[0] if window else 0.0
            start = max(0.0, min(onset - CUT_LEAD_SECONDS, usable * 0.45))   # 装配层 _trim_from_envelope 的上限
            exact = False
    if not 0 <= start < usable:
        return None
    use = _number(shot.get("use_seconds"))
    end = min(usable, start + use) if use is not None else usable
    return start, end, exact


def cut_suggestion(shot: Mapping[str, Any], row: Mapping[str, Any] | None,
                   next_shot: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
    """声明的 ``cut_in`` / ``use_seconds`` 会不会截掉识别到的台词；会就返回冲突与建议值，不会返回 None。

    只看写了这两个字段之一、识别通过或待复核（念的确实是台词）的镜。开口被入点砍掉、或收口被出点截掉超过
    ``CUT_TOLERANCE_SECONDS`` 才算。下一镜声明了 ``audio_carry`` 时收口被截是有意的（L-cut：声音压到下一镜画面上），不报。

    建议值：入点 = 开口前 ``CUT_LEAD_SECONDS``（原来写的入点没砍到开口就保留原值），出点 = 收口后
    ``CUT_TAIL_SECONDS``、不超过片长（原来的出点没截到收口就保留）；``use_seconds`` = 出点 − 入点。建议总是同时给
    ``cut_in`` 和 ``use_seconds``：入点写死之后，片中用哪一段就不再随自动掐头漂。纯函数。"""

    if not isinstance(row, Mapping) or str(row.get("status") or "") not in _TIMED_STATUSES:
        return None
    declared_in, declared_use = _number(shot.get("cut_in")), _number(shot.get("use_seconds"))
    if declared_in is None and declared_use is None:
        return None
    speech = speech_window(row)
    used = used_window(shot, row)
    if speech is None or used is None:
        return None
    start, end, _exact = used
    planned = float(shot["dur"])
    recorded = _number(row.get("duration"))
    usable = min(planned, recorded) if recorded else planned
    head = declared_in is not None and start > speech[0] + CUT_TOLERANCE_SECONDS
    carried = isinstance(next_shot, Mapping) and next_shot.get("audio_carry") is True
    tail = declared_use is not None and end < min(speech[1], usable) - CUT_TOLERANCE_SECONDS and not carried
    if not head and not tail:
        return None
    new_in = start if (declared_in is not None and not head) else max(0.0, speech[0] - CUT_LEAD_SECONDS)
    new_out = min(usable, speech[1] + CUT_TAIL_SECONDS)
    if not tail:
        new_out = max(new_out, end)
    new_in = min(new_in, max(0.0, usable - MIN_USE_SECONDS))
    cut_in = round(new_in, 2)
    use_seconds = round(max(MIN_USE_SECONDS, new_out - cut_in), 2)
    if cut_in + use_seconds > planned:
        use_seconds = math.floor((planned - cut_in) * 100) / 100
    return {
        "speech": [round(speech[0], 2), round(speech[1], 2)],
        "used": [round(start, 2), round(end, 2)],
        "head_cut": round(start - speech[0], 2) if head else 0.0,
        "tail_cut": round(min(speech[1], usable) - end, 2) if tail else 0.0,
        "cut_in": cut_in,
        "use_seconds": use_seconds,
        "out": round(cut_in + use_seconds, 2),
    }


def cut_conflict_warnings(spec: Mapping[str, Any], rows: Mapping[str, Mapping[str, Any]] | None = None) -> list[str]:
    """入出点会截掉台词的镜，每镜一条 ``shot X: 影响——改法``（进问题卡，分类「剪辑」）。
    只认新鲜的识别结果：视频重出过、或老报告没记指纹的行不报。"""

    output_root = Path(str(spec["output_root"]))
    if rows is None:
        rows = load_rows(output_root)
    if not rows:
        return []
    shots = [s for s in spec.get("shots", ()) if isinstance(s, Mapping)]
    out: list[str] = []
    for index, shot in enumerate(shots):
        sid = str(shot.get("id"))
        row = rows.get(sid)
        if row is None or (shot.get("cut_in") is None and shot.get("use_seconds") is None):
            continue
        if "".join(_line_texts(shot)) != str(row.get("expected") or ""):
            continue   # 识别之后台词改过：这份时间对的是旧台词
        if row_fresh(row, output_root / "02_video" / f"{sid}.mp4") is not True:
            continue
        found = cut_suggestion(shot, row, shots[index + 1] if index + 1 < len(shots) else None)
        if found is None:
            continue
        if found["head_cut"] and found["tail_cut"]:
            what = f"开口被砍掉 {found['head_cut']:g} 秒、收口被截掉 {found['tail_cut']:g} 秒"
        elif found["head_cut"]:
            what = f"开口被砍掉 {found['head_cut']:g} 秒"
        else:
            what = f"收口被截掉 {found['tail_cut']:g} 秒"
        out.append(
            f"shot {sid}: 台词在 {found['speech'][0]:g}–{found['speech'][1]:g} 秒，本镜片中只用了 "
            f"{found['used'][0]:g}–{found['used'][1]:g} 秒，{what}——把入点 cut_in 改成 {found['cut_in']:g}、"
            f"片中时长 use_seconds 改成 {found['use_seconds']:g}（出点 {found['out']:g} 秒）；镜头页的台词识别结果下面可以一键采用"
        )
    return out


# ---------------------------------------------------------------------------- 字幕窗


def recognized_windows(row: Mapping[str, Any] | None, lines: Sequence[Mapping[str, Any]]) -> list[tuple[float, float]] | None:
    """这一镜每句台词的字幕窗（源片时间轴，秒）；任何一句说不准就整镜返回 None，让调用方退回原来的估算。

    条件：识别通过或待复核；报告里的台词就是现在这几句（识别之后没改过台词）；每一句都对上了时间。
    窗 = 这句开口前 ``SUBTITLE_LEAD_SECONDS`` 到收口后 ``SUBTITLE_TAIL_SECONDS``，相邻两句的窗不重叠（后一句开口时
    前一句收掉）。新旧（指纹）由调用方先用 :func:`row_fresh` 判。"""

    if not isinstance(row, Mapping) or str(row.get("status") or "") not in _TIMED_STATUSES or not lines:
        return None
    times = row.get("line_times")
    if not isinstance(times, list) or len(times) != len(lines):
        return None
    if "".join(str(line.get("zh") or "") for line in lines) != str(row.get("expected") or ""):
        return None
    windows: list[tuple[float, float]] = []
    for entry in times:
        if not isinstance(entry, Mapping):
            return None
        start, end = _number(entry.get("start")), _number(entry.get("end"))
        if start is None or end is None or end <= start:
            return None
        windows.append((round(max(0.0, start - SUBTITLE_LEAD_SECONDS), 3), round(end + SUBTITLE_TAIL_SECONDS, 3)))
    for index in range(1, len(windows)):
        if windows[index][0] < windows[index - 1][1]:
            windows[index - 1] = (windows[index - 1][0], windows[index][0])
        if windows[index - 1][1] <= windows[index - 1][0]:
            return None
    return windows


def fresh_windows(rows: Mapping[str, Mapping[str, Any]], shot_id: str, lines: Sequence[Mapping[str, Any]],
                  video: str | Path) -> list[tuple[float, float]] | None:
    """装配 / 后期层用：这一镜有没有可用的识别字幕窗。没有识别报告（``rows`` 空）直接 None，连文件都不碰——
    没跑过台词识别的项目，成片的命令与时间和以前逐字节一样。指纹按哈希严格核对。"""

    row = rows.get(shot_id) if rows else None
    if row is None:
        return None
    windows = recognized_windows(row, lines)
    if windows is None or row_fresh(row, video, strict=True) is not True:
        return None
    return windows


__all__ = ["load_rows", "row_fresh", "speech_window", "advise", "used_window", "cut_suggestion", "cut_conflict_warnings",
           "recognized_windows", "fresh_windows", "CUT_LEAD_SECONDS", "CUT_TAIL_SECONDS", "CUT_TOLERANCE_SECONDS",
           "SUBTITLE_LEAD_SECONDS", "SUBTITLE_TAIL_SECONDS"]
