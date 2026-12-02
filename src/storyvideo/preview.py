"""生成前提示词预览 + 时长/成本预算校验。

两者都是纯函数，只读 spec（不碰远端、不碰磁盘产物），可以在 ``prepare`` 冻结
spec **之前**随便跑、随便改剧本再跑。跟 ``prepare`` 共用同一套编译函数
(``prompts.py``)，预览看到的就是真正会发给模型的文本，不是另一套近似描述。

设计动机：按段落估时长常常严重偏短——按字数实算（台词字数 ÷ 4.5 字/秒，再加反应镜和静默）
往往比标称长出一半以上。这类错误本该在写完对白的当下就被拦下，不必等真人逐段读一遍才发现。
"""

from __future__ import annotations

import math
import re
from typing import Any, Mapping, Sequence

from .prompts import (
    compile_negative_prompt,
    compile_video_prompt,
    frame_request_data,
    line_open_seconds,
    validate_camera_usage,
    video_request_data,
)

CHARS_PER_SECOND = 4.5          # 正常语速（估算的快端）
SLOW_CHARS_PER_SECOND = 3.5     # 偏慢/带情绪停顿（估算的慢端）；容量按慢端核，不按快端赌
HEAD_SECONDS = 0.8              # 开口前的等待（视频提示词要求 0.8 秒内开口）
TAIL_SECONDS = 0.5              # 说完后的反应落点
DEFAULT_TOLERANCE = 0.35  # 全集实算语音允许比声明总时长多出最多 35%
TALKING_RATIO_MAX = 0.85  # 整集里有人在画面里说话的镜占比到这里就提醒：没有无台词镜
TALKING_MIN_SHOTS = 6     # 太短的片段不判
_HAN = re.compile(r"[一-鿿]")


def _dialogue_chars(shot: Mapping[str, Any]) -> int:
    total = 0
    for line in shot.get("lines") or ():
        if not isinstance(line, Mapping):
            continue
        text = line.get("zh") or line.get("en") or ""
        total += len(str(text))
    return total


def shot_duration_budget(shot: Mapping[str, Any]) -> dict[str, Any]:
    """单镜时长核算：台词字数换算的纯语音秒数 vs 声明的 dur。"""

    chars = _dialogue_chars(shot)
    speech_seconds = round(chars / CHARS_PER_SECOND, 2) if chars else 0.0
    speech_slow = round(chars / SLOW_CHARS_PER_SECOND, 2) if chars else 0.0
    dur = float(shot.get("dur") or 0)
    # 可用发声窗口 = 声明时长 - 开口前等待 - 末尾反应（drama-skills「对白预算」：并行动作共享时间，顺序事件累加）
    window = max(0.0, dur - HEAD_SECONDS - TAIL_SECONDS) if chars else dur
    # 快端都装不下 = 装不下；快端装得下、慢端装不下 = 偏紧（语速一慢就赶词）
    overflow = speech_seconds > window + 1e-6 if chars else False
    tight = (not overflow) and chars > 0 and speech_slow > window + 1e-6
    # 纯语音时长也不该离谱地短于声明时长——那通常是空镜/反应镜，允许，但要看得见。
    slack = (dur - speech_seconds) / dur if dur > 0 else 0.0
    return {
        "shot_id": shot.get("id"),
        "dialogue_chars": chars,
        "speech_seconds": speech_seconds,
        "speech_seconds_slow": speech_slow,
        "window_seconds": round(window, 2),
        "declared_dur": dur,
        "overflow": overflow,
        "tight": tight,
        "slack_ratio": round(slack, 2),
    }


def dialogue_schedule(
    shot: Mapping[str, Any], *, lead_seconds: float = HEAD_SECONDS, chinese_only: bool = False,
) -> list[dict[str, Any]]:
    """逐句排一遍开口与说完的时刻（估算）：``[{index, at, start, end, chars, text}]``，index 从 1 起。

    声明了镜内开口秒（``lines[].at``）的句子从那一秒起；没声明的接在前面说完之后，第一句从 ``lead_seconds`` 起
    （默认就是提示词里要求的开头 0.8 秒）。估时和 :func:`shot_duration_budget` 是同一套：字数 ÷ ``CHARS_PER_SECOND``，
    不另造字速。``chinese_only=True`` 时不含汉字的句子按 0 秒算——字速是按中文定标的，纯英文一句话的字符数是词数的
    五六倍，拿来硬拦会冤枉人（生成前硬门用这个口径）。"""

    rows: list[dict[str, Any]] = []
    cursor = float(lead_seconds)
    index = 0
    for line in shot.get("lines") or ():
        if not isinstance(line, Mapping):
            continue
        index += 1
        text = str(line.get("zh") or line.get("en") or "")
        chars = len(text)
        counted = chars if (not chinese_only or _HAN.search(text)) else 0
        at = line_open_seconds(line)
        start = at if at is not None else cursor
        end = start + counted / CHARS_PER_SECOND
        rows.append({"index": index, "at": at, "start": round(start, 2), "end": round(end, 2), "chars": chars, "text": text})
        cursor = max(cursor, end)
    return rows


# ---- 生成前的时长硬门（2026-12-02；思路参考开源项目 Easel 的配音排期：按字数估时，超出片段时长就不让进生成）----
# 「偏紧」「装不下」两档告警只提醒、不拦生成，台词被截要等花了钱才看得见。这里只点名**确定装不下**的镜，
# 在「开始制作」那一刻拦下（可以带确认强行开始）。判据比两档告警都保守，照最宽的算：
#   · 语速取估算的快端 ``CHARS_PER_SECOND``（告警里「偏紧」用的是慢端）；
#   · 不扣开口前的等待，也不扣说完后的反应——假设第 0 秒就开口、说到最后一帧（「装不下」告警要扣掉这 1.3 秒）；
#   · 声明了开口秒的句子按声明的时刻起算（那是作者自己定的，不能再往前挪）；
#   · 说的不是中文的镜不判（字速表按中文定标）。
# 这样还说不完，就是界面上那行「台词 ≈X 秒 / 声明 D 秒」里 X 已经大过 D——生成出来台词一定被截或赶到听不清。


def _speaks_chinese(spec: Mapping[str, Any], shot: Mapping[str, Any]) -> bool:
    """这一镜模型念的是不是中文台词：中文提示词项目念 zh；英文提示词项目里只要有一句带 en，念的就是英文。"""

    if str(spec.get("prompt_language") or "en").strip().lower().startswith("zh"):
        return True
    return not any(isinstance(l, Mapping) and "en" in l for l in (shot.get("lines") or ()))


def dialogue_gate(spec: Mapping[str, Any]) -> list[dict[str, Any]]:
    """台词确定装不下本镜时长的镜：``[{level, role, shots, shot_id, dur, needed_seconds, over_seconds, timed, message}]``。

    形状跟模型能力检查的问题条目（``genkit.capabilities.check_spec`` 的 issues）一致，``level`` 恒为 ``error``、
    ``role`` 恒为 ``dialogue``，界面和命令行按同一套「拦下—点名—可强制」的流程走。纯函数，不读磁盘。"""

    issues: list[dict[str, Any]] = []
    for shot in spec.get("shots", ()):
        if not isinstance(shot, Mapping) or not _speaks_chinese(spec, shot):
            continue
        rows = [r for r in dialogue_schedule(shot, lead_seconds=0.0, chinese_only=True) if r["end"] > r["start"]]
        if not rows:
            continue
        try:
            dur = float(shot.get("dur") or 0)
        except (TypeError, ValueError):
            continue
        needed = max(r["end"] for r in rows)
        over = round(needed - dur, 2)
        if dur <= 0 or over <= 0:
            continue
        shot_id = str(shot.get("id") or "")
        timed = any(r["at"] is not None for r in rows)
        chars = sum(r["chars"] for r in rows)
        if timed:
            longer = math.ceil(needed + TAIL_SECONDS)
            message = (f"{shot_id} 的台词按写明的开口秒排下来要说到第 {needed:g} 秒（正常语速 {CHARS_PER_SECOND:g} 字/秒），"
                       f"本镜只有 {dur:g} 秒，超出 {over:g} 秒——生成出来台词会被截掉；"
                       f"把开口秒提前、拆成两镜，或把本镜时长加到 {longer} 秒以上")
        else:
            longer = math.ceil(needed + HEAD_SECONDS + TAIL_SECONDS)
            message = (f"{shot_id} 的台词 {chars} 字按正常语速（{CHARS_PER_SECOND:g} 字/秒）从第 0 秒说起也要 {needed:g} 秒，"
                       f"本镜只有 {dur:g} 秒，超出 {over:g} 秒——生成出来台词会被截掉；"
                       f"拆成两镜、删词，或把本镜时长加到 {longer} 秒以上")
        issues.append({"level": "error", "role": "dialogue", "shots": [shot_id], "shot_id": shot_id, "dur": dur,
                       "needed_seconds": round(needed, 2), "over_seconds": over, "timed": timed, "message": message})
    return issues


def check_duration_budget(
    spec: Mapping[str, Any],
    *,
    slack_tolerance: float | None = DEFAULT_TOLERANCE,
) -> list[str]:
    """整集时长校验，返回告警字符串列表；不告警不代表时长一定「对」，只代表
    没有已知的两类错误：台词装不进声明的镜长，或全集实算时长偏离声明太多。

    ``overflow``（台词装不下）在两条产线上都是真信号——这条不接受关闭：
    装不下是硬事实（多出来的部分要么被截断、要么挤进下一镜），不是风格取舍。

    ``slack_tolerance`` 管两条整集级的提醒：全集实算语音比声明总时长多出太多；以及（2026-11-06 起）
    几乎每一镜都有人在说话、没有无台词的反应镜 / 细节镜 / 空镜。以前这里还有一条单镜的
    「台词只占声明时长 X%，确认不是漏写台词」——它把无台词镜当成异常，而专业分镜表里无台词镜是常态，
    起草规则也不再让台词填满时长，所以撤了。
    慢节奏的朗读类内容（绘本、分级读物）传 ``slack_tolerance=None`` 关掉这两条，只留 overflow。
    """

    warnings: list[str] = []
    shots = [s for s in spec.get("shots", ()) if isinstance(s, Mapping)]
    total_chars = 0
    total_declared = 0.0
    talking = 0
    for shot in shots:
        budget = shot_duration_budget(shot)
        total_chars += budget["dialogue_chars"]
        total_declared += budget["declared_dur"]
        if budget["dialogue_chars"] and str(shot.get("speech_mode") or "") not in ("narration", "offscreen_narration"):
            talking += 1
        if budget["overflow"]:
            warnings.append(
                f"shot {budget['shot_id']}: 台词 {budget['dialogue_chars']} 字 "
                f"≈{budget['speech_seconds']}s 纯语音，超过可用发声窗口 {budget['window_seconds']:g}s"
                f"（声明 {budget['declared_dur']:g}s 扣掉开口等待 {HEAD_SECONDS:g}s 和末尾反应 {TAIL_SECONDS:g}s）——"
                "这镜装不下这些台词，加时长、拆镜或删词；不要靠更快语速硬凑。"
            )
        elif budget["tight"]:
            warnings.append(
                f"shot {budget['shot_id']}: 台词 {budget['dialogue_chars']} 字按偏慢语速要 "
                f"≈{budget['speech_seconds_slow']}s，可用发声窗口只有 {budget['window_seconds']:g}s——"
                "偏紧：语气一慢就赶词，建议加 1–2 秒或把台词减一句。"
            )

    if slack_tolerance is not None and len(shots) >= TALKING_MIN_SHOTS and talking / len(shots) >= TALKING_RATIO_MAX:
        warnings.append(
            f"全集：{len(shots)} 镜里 {talking} 镜都有人在说话（{round(talking / len(shots) * 100)}%），"
            "几乎没有无台词的反应镜 / 细节镜 / 空镜——一句重话之后给听的人一镜反应，关键道具给一镜细节；"
            "无台词镜生成 4–6 秒、片中只用 1–3 秒。"
        )

    total_speech = round(total_chars / CHARS_PER_SECOND, 1)
    if slack_tolerance is not None and total_declared > 0:
        drift = (total_speech - total_declared) / total_declared
        if drift > slack_tolerance:
            warnings.append(
                f"全集：{len(shots)} 镜台词共 {total_chars} 字 ≈{total_speech}s 纯语音，"
                f"比声明的总时长 {total_declared:g}s 多出 {round(drift * 100)}%——"
                "报时长前按这个数字来，不要按段落拍脑袋估。"
            )
    return warnings


def _dialogue_table(shot: Mapping[str, Any]) -> str:
    lines = [line for line in (shot.get("lines") or ()) if isinstance(line, Mapping)]
    if not lines:
        return "_（本镜无台词）_"
    rows = ["| 时间窗 | 说话人 | 台词 |", "|---|---|---|"]
    for line in lines:
        start = line.get("subtitle_start_seconds")
        end = line.get("subtitle_end_seconds")
        window = f"{start:.1f}–{end:.1f}s" if start is not None and end is not None else ""
        text = line.get("zh") or line.get("en") or ""
        rows.append(f"| {window} | {line.get('who', '')} | {text} |")
    return "\n".join(rows)


def render_shot_preview(spec: Mapping[str, Any], shot_id: str) -> str:
    """单镜预览：本镜真正会发给模型的完整提示词，加台词表和时长核算。"""

    shot = next(
        (s for s in spec.get("shots", ()) if isinstance(s, Mapping) and s.get("id") == shot_id),
        None,
    )
    if shot is None:
        raise KeyError(f"unknown shot: {shot_id}")

    frame_req = frame_request_data(spec, shot_id)
    video_req = video_request_data(spec, shot_id)
    budget = shot_duration_budget(shot)
    budget_line = (
        f"台词 {budget['dialogue_chars']} 字 ≈{budget['speech_seconds']}s "
        f"/ 声明 {budget['declared_dur']:g}s"
        + ("　⚠ 超时长" if budget["overflow"] else "")
    )

    parts = [
        f"### {shot_id}（{shot.get('dur', '?')}s）",
        "",
        f"cast: {', '.join(shot.get('cast') or ())}",
        f"ref_frame: {shot.get('ref_frame') or '（无，独立首帧）'}",
        f"时长核算: {budget_line}",
        "",
        "**台词**",
        "",
        _dialogue_table(shot),
        "",
        "**首帧提示词（frame，实际会发给模型的完整文本）**",
        "",
        "```",
        frame_req["prompt"],
        "```",
        "",
        "**首帧负向提示词**",
        "",
        "```",
        compile_negative_prompt(spec, shot_id),
        "```",
        "",
        "**视频提示词（video，实际会发给模型的完整文本）**",
        "",
        "```",
        compile_video_prompt(spec, shot_id),
        "```",
        "",
        f"视频模型参数: {video_req['model']} / {video_req['duration']}s / "
        f"{video_req['resolution']} / {video_req['aspect_ratio']}"
        + ("（原生音轨）" if video_req["generate_audio"] else "（无音轨）"),
    ]
    return "\n".join(parts)


def render_preview(
    spec: Mapping[str, Any],
    *,
    shot_ids: Sequence[str] | None = None,
    slack_tolerance: float | None = DEFAULT_TOLERANCE,
) -> str:
    """整集预览：逐镜提示词 + 全局告警（时长预算 + 镜头语言用量）。

    冻结前随便跑；不提交任何远端请求，纯读 spec。``slack_tolerance=None`` 关闭
    「台词占比过低」这条检查——留白/停顿是内容设计的一部分（如朗读类内容）
    时应该关闭，见 ``check_duration_budget`` 的说明。
    """

    shots = spec.get("shots", ())
    ids = list(shot_ids) if shot_ids else [s["id"] for s in shots if isinstance(s, Mapping)]

    duration_warnings = check_duration_budget(spec, slack_tolerance=slack_tolerance)
    camera_warnings = validate_camera_usage(spec)

    header = [
        f"# 预览：{spec.get('id', '(未命名)')}",
        "",
        f"{len(ids)} 镜 · 未冻结，可自由修改剧本后重新预览",
        "",
    ]
    if duration_warnings or camera_warnings:
        header.append("## ⚠ 告警")
        header.append("")
        for w in duration_warnings + camera_warnings:
            header.append(f"- {w}")
        header.append("")
    else:
        header.append("时长与镜头用量均在预算内，无告警。")
        header.append("")

    body = [render_shot_preview(spec, shot_id) for shot_id in ids]
    return "\n\n---\n\n".join(["\n".join(header)] + body)


__all__ = [
    "CHARS_PER_SECOND",
    "check_duration_budget",
    "dialogue_gate",
    "dialogue_schedule",
    "render_preview",
    "render_shot_preview",
    "shot_duration_budget",
]


# ---- 台词清晰度（实拍经验）----
# 语气里写「含糊 / 气声 / 几乎发不出声 / 嘟囔」，Seedance 是字面执行的：真的给你念成乱语；
# 一两个字的台词和画外音短句经常不念或念错。这两类在起草期就拦住，别等成片才听出来。
_UNCLEAR_TONE_WORDS = ("含糊", "气声", "发不出声", "嘟囔", "听不清", "咕哝", "含在嘴里", "气音", "几乎没声")
_MIN_LINE_CHARS = 3


def check_dialogue_clarity(spec: Mapping[str, Any]) -> list[str]:
    import re

    warnings: list[str] = []
    for shot in spec.get("shots", ()):
        if not isinstance(shot, Mapping):
            continue
        shot_id = str(shot.get("id") or "")
        offscreen = str(shot.get("speech_mode") or "") in {"narration", "offscreen_narration"}
        for line in shot.get("lines") or ():
            if not isinstance(line, Mapping):
                continue
            zh = str(line.get("zh") or "")
            tone = str(line.get("tone") or "")
            hits = [w for w in _UNCLEAR_TONE_WORDS if w in tone]
            if hits:
                warnings.append(
                    f"shot {shot_id}: 台词「{zh}」的 tone 含「{'、'.join(hits)}」——模型会字面执行成乱语，"
                    "改成用音量/语速/情绪描述，并保留口齿清楚"
                )
            core = re.sub(r"[^一-鿿0-9A-Za-z]", "", zh)
            if 0 < len(core) < _MIN_LINE_CHARS:
                warnings.append(
                    f"shot {shot_id}: 台词「{zh}」只有 {len(core)} 个字——一两个字的台词模型经常不念或念错，"
                    "合并进相邻句或改成 3 字以上"
                )
            if offscreen and len(core) <= 4:
                warnings.append(
                    f"shot {shot_id}: 画外音短句「{zh}」——画外 + 短句是丢句高发组合，改成看得见嘴的镜或加长到 5 字以上"
                )
    return warnings
