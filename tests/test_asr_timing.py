"""台词识别记时间：逐句对齐、视频指纹与新旧、处置建议、入出点冲突与建议值、字幕窗优先级、按模型累计的台词实测记录。

识别引擎一律用替身（``transcribe=`` 注入，返回带逐词时间的字典），不加载 faster-whisper；装配 / 后期合成用现有测试的
假 ffmpeg，只看命令与滤镜图。全部是合成数据。"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from genkit import speech_stats
from genkit.capabilities import check_spec
from genkit.settings import Settings
from genkit.store import RunStore
from storyvideo import speech_timing as st
from storyvideo.asr_qc import Transcript, align_lines, char_times, failed_shot_ids, run_asr_qc, snap_to_runs, video_sources
from storyvideo.assembly import assemble_episode
from storyvideo.runtime import ledger_path
from webui import deps, i18n
from webui import revise as R
from webui.app import app
from webui.problems import problem_card
from webui.routers import episodes as episodes_router
from webui.routers import post as post_router

from tests.test_post_layers_vo_silence import _compose_graph, _fake_media, _subtitle_window
from tests.test_storyvideo_assembly import _fake_media_commands, _normalized_spec, _render_filters, _write_source_clips

client = TestClient(app)


def words(text: str, start: float, step: float = 0.25) -> dict:
    """一段识别结果：每个字一个词，从 start 起每字 step 秒（标点跟在前一个字后面，不占时间）。"""

    out, at = [], start
    for ch in text:
        if out and not ch.isalnum():
            out[-1]["text"] += ch
            continue
        out.append({"start": round(at, 3), "end": round(at + step, 3), "text": ch})
        at += step
    return {"start": start, "end": round(at, 3), "text": text, "words": out}


def heard(*segments: dict, duration: float = 8.0) -> dict:
    return {"segments": list(segments), "duration": duration}


# ---------------------------------------------------------------------------- A. 识别结果记时间


def test_char_times_prefers_words_and_falls_back_to_even_split_inside_a_segment():
    chars = char_times([words("我们出发吧。", 1.0)])
    assert [c[0] for c in chars] == list("我们出发吧") and chars[0][1:] == (1.0, 1.25) and chars[-1][2] == 2.25
    coarse = char_times([{"start": 2.0, "end": 4.0, "text": "等一会儿"}])   # 没有逐词时间：段内均分
    assert coarse[0][1:] == (2.0, 2.5) and coarse[-1][1:] == (3.5, 4.0)
    assert char_times([{"start": 0, "end": 1, "text": "……"}]) == []          # 只有标点不算人声


def test_align_lines_gives_each_line_its_window_in_order():
    chars = char_times([words("起床啦。", 1.0), words("早饭好了。", 4.0)])
    first, second = align_lines(["起床啦。", "早饭好了。"], chars)
    assert first == {"start": 1.0, "end": 1.75} and second == {"start": 4.0, "end": 5.0}


def test_align_lines_stretches_over_homophones_at_line_edges():
    # 句尾「钥匙」被听成「要是」：对上的字到「和」为止，句尾按一个字换一个字往外让两个字，收口落在真实的句尾
    chars = char_times([words("出门前记得带上雨伞和要是", 2.0, 0.2)])
    (line,) = align_lines(["出门前记得带上雨伞和钥匙。"], chars)
    assert line == {"start": 2.0, "end": 4.4}


def test_align_lines_leaves_unreliable_lines_empty():
    chars = char_times([words("起床啦今天天气真不错", 1.0)])
    lines = align_lines(["起床啦。", "早饭好了。", "嗯。"], chars)
    assert lines[0] == {"start": 1.0, "end": 1.75}
    assert lines[1] is None          # 这句没念：对上的字不够
    assert lines[2] is None          # 一个字的台词不给时间
    assert align_lines(["起床啦。"], []) == [None]


def _episode(tmp_path: Path, shots: list[dict], **extra) -> dict:
    out = tmp_path / "output" / "story_video" / "EP"
    (out / "02_video").mkdir(parents=True, exist_ok=True)
    for shot in shots:
        (out / "02_video" / f"{shot['id']}.mp4").write_bytes(f"video-{shot['id']}".encode())
    return {"id": "EP", "output_root": str(out), "shots": shots, **extra}


def test_run_asr_qc_records_times_line_windows_and_video_fingerprint(tmp_path):
    spec = _episode(tmp_path, [
        {"id": "S1", "dur": 8, "lines": [{"who": "a", "zh": "起床啦。"}, {"who": "a", "zh": "早饭好了。"}]},
        {"id": "S2", "dur": 6, "lines": [{"who": "a", "zh": "再等一会儿。"}]},
        {"id": "S3", "dur": 4, "lines": []},
    ])
    said = {"S1.mp4": heard(words("起床啦。", 5.0), words("早饭好了。", 6.2)), "S2.mp4": "", "S3.mp4": heard(duration=4.0)}
    report = run_asr_qc(spec, transcribe=lambda p: said[p.name], analyse=lambda _p, _d: (0.4, []))
    s1, s2, s3 = report["rows"]
    assert s1["status"] == "pass" and (s1["speech_start"], s1["speech_end"]) == (5.0, 7.2)
    assert s1["line_times"] == [{"start": 5.0, "end": 5.75}, {"start": 6.2, "end": 7.2}]
    assert s1["timing"] == "words" and s1["duration"] == 8.0 and s1["auto_cut_in"] == 0.4
    video = Path(spec["output_root"]) / "02_video" / "S1.mp4"
    assert s1["video"]["size"] == video.stat().st_size and len(s1["video"]["sha256"]) == 64
    # 只返回文字的识别函数（老替身）：判定照旧，时间全是空
    assert s2["status"] == "silent" and s2["speech_start"] is None and s2["line_times"] == [None] and s2["timing"] is None
    assert s3["status"] == "no_lines" and s3["speech_start"] is None and s3["line_times"] == []
    saved = json.loads((Path(spec["output_root"]) / "manifests" / "asr_qc.json").read_text(encoding="utf-8"))
    assert saved["schema_version"] == 2 and saved["rows"][0]["line_times"] == s1["line_times"]
    assert failed_shot_ids(report) == ["S2"]          # 记不记重摇的口径没变


def test_times_snap_to_the_sound_boundaries_in_the_audio_track(tmp_path):
    # 识别引擎在停顿后第一个字的起点偏早：音轨里 3.16 秒才有声音，识别说 2.74 秒开口 → 校正到 3.16
    runs = [(3.16, 4.16), (5.46, 7.12)]
    assert snap_to_runs(2.74, 4.16, runs) == (3.16, 4.16)
    assert snap_to_runs(5.26, 7.04, runs) == (5.46, 7.04)        # 收口本来就落在有声音的段里：不动
    assert snap_to_runs(5.6, 7.4, runs) == (5.6, 7.12)           # 收口落在静音里：收回到声音结束
    assert snap_to_runs(1.0, 4.0, runs) == (1.0, 4.0)            # 最近的声音边界太远（> 0.6 秒）：不挪
    assert snap_to_runs(2.0, 6.0, [(0.0, 8.0)]) == (2.0, 6.0)    # 全程有环境声：没有可靠的静音边界，用原值
    assert snap_to_runs(3.0, 3.2, [(3.15, 3.4)]) == (3.0, 3.2)   # 校完不足 0.1 秒：说明对不上，用原值
    spec = _episode(tmp_path, [{"id": "S1", "dur": 8, "lines": [{"who": "a", "zh": "你怎么才来？"}, {"who": "a", "zh": "我等了你一个小时。"}]}])
    said = heard({"start": 2.74, "end": 4.16, "text": "你怎么才来?", "words": [
        {"start": 2.74, "end": 3.26, "text": "你"}, {"start": 3.26, "end": 3.52, "text": "怎么"}, {"start": 3.52, "end": 3.86, "text": "才"},
        {"start": 3.86, "end": 4.16, "text": "来?"}]}, words("我等了你一个小时。", 5.26, 0.2))
    (row,) = run_asr_qc(spec, transcribe=lambda p: said, analyse=lambda _p, _d: (2.81, runs))["rows"]
    assert (row["speech_start"], row["speech_end"]) == (3.16, 6.86)
    assert row["line_times"] == [{"start": 3.16, "end": 4.16}, {"start": 5.46, "end": 6.86}] and row["auto_cut_in"] == 2.81


def test_partial_run_keeps_other_shots_rows_in_the_file(tmp_path):
    spec = _episode(tmp_path, [
        {"id": "S1", "dur": 4, "lines": [{"who": "a", "zh": "起床啦。"}]},
        {"id": "S2", "dur": 4, "lines": [{"who": "a", "zh": "早饭好了。"}]},
    ])
    run_asr_qc(spec, transcribe=lambda p: heard(words("起床啦" if p.stem == "S1" else "早饭好了", 1.0)), analyse=lambda *_: (None, []))
    again = run_asr_qc(spec, shots=["S2"], transcribe=lambda p: "", analyse=lambda *_: (None, []))
    assert [r["shot_id"] for r in again["rows"]] == ["S2"]           # 返回值只含这次识别的镜
    rows = st.load_rows(spec["output_root"])
    assert rows["S1"]["status"] == "pass" and rows["S1"]["speech_start"] == 1.0   # 没被冲掉
    assert rows["S2"]["status"] == "silent"
    saved = json.loads((Path(spec["output_root"]) / "manifests" / "asr_qc.json").read_text(encoding="utf-8"))
    assert saved["summary"]["pass"] == 1 and saved["summary"]["fail"] == 1


def test_row_goes_stale_when_the_video_is_regenerated(tmp_path):
    spec = _episode(tmp_path, [{"id": "S1", "dur": 4, "lines": [{"who": "a", "zh": "起床啦。"}]}])
    run_asr_qc(spec, transcribe=lambda p: heard(words("起床啦", 1.0)), analyse=lambda *_: (None, []))
    video = Path(spec["output_root"]) / "02_video" / "S1.mp4"
    row = st.load_rows(spec["output_root"])["S1"]
    assert st.row_fresh(row, video) is True and st.row_fresh(row, video, strict=True) is True
    # 复制出来的同一份字节（修改时间变了）仍然算新鲜：按哈希认
    stat = video.stat()
    os.utime(video, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))
    assert st.row_fresh(row, video) is True
    video.write_bytes(b"video-S1-retake")          # 重出：字节数变了
    assert st.row_fresh(row, video) is False
    video.write_bytes(b"VIDEO-S1")                 # 字节数一样、内容不同：哈希对不上
    assert st.row_fresh(row, video) is False
    assert st.row_fresh({"shot_id": "S1", "status": "pass"}, video) is None    # 老报告没记指纹
    assert st.row_fresh(row, video.with_name("gone.mp4")) is False


# ---------------------------------------------------------------------------- B. 处置建议


def _dub_spec(**shot_extra) -> dict:
    return {
        "cast": {"lin": {"name": "林小满", "voice_tts": {"voice": "zh-CN-XiaoxiaoNeural"}}, "zhou": {"name": "老周"}},
        "shots": [{"id": "S1", "dur": 6, "shot": "中景", "art": "办公室", "lines": [{"who": "lin", "zh": "你怎么才来？"}], **shot_extra}],
    }


def test_advise_covers_keep_listen_dub_and_retake():
    assert st.advise({"status": "pass"})["action"] == "keep"
    assert st.advise({"status": "review", "cer": 0.33})["action"] == "listen"
    assert st.advise({"status": "no_lines"}) is None and st.advise({"status": "missing_video"}) is None and st.advise(None) is None
    spec = _dub_spec()
    wrong = st.advise({"shot_id": "S1", "status": "fail", "cer": 0.8}, spec=spec, shot=spec["shots"][0])
    assert wrong["action"] == "dub" and "字错率 0.8" in wrong["reason"] and wrong["missing_tts"] == [] and wrong["dubbed"] is False
    silent = st.advise({"shot_id": "S1", "status": "silent"}, spec=spec, shot=spec["shots"][0])
    assert silent["action"] == "retake" and "该说话没说" in silent["reason"]
    stray = st.advise({"shot_id": "S2", "status": "stray", "heard": "这是谁的包"})
    assert stray["action"] == "retake" and "这是谁的包" in stray["reason"] and any("静音" in n for n in stray["notes"])


def test_advise_dub_names_unbound_voices_and_lip_risk_and_offscreen_silence():
    spec = _dub_spec(shot="近景特写", lines=[{"who": "zhou", "zh": "你怎么才来？"}])
    advice = st.advise({"shot_id": "S1", "status": "fail", "cer": 0.9}, spec=spec, shot=spec["shots"][0])
    assert advice["action"] == "dub" and advice["missing_tts"] == ["老周"]      # 没绑音色仍建议配音，但点名先去绑
    assert any("老周" in n and "TTS" in n for n in advice["notes"]) and any("口型" in n for n in advice["notes"])
    # 画外说话方式的镜没念台词：不用对口型，直接配音补上
    off = _dub_spec(speech_mode="offscreen_narration")
    assert st.advise({"shot_id": "S1", "status": "silent"}, spec=off, shot=off["shots"][0])["action"] == "dub"
    # 这镜已经在配音名单里：标 dubbed，界面不再给「改走配音」按钮
    on = {**_dub_spec(), "post_graphics": {"dubbing": {"mode": "all"}}}
    done = st.advise({"shot_id": "S1", "status": "fail", "cer": 0.7}, spec=on, shot=on["shots"][0])
    assert done["dubbed"] is True and any("已经在走配音" in n for n in done["notes"])


# ---------------------------------------------------------------------------- C. 入出点冲突与建议


def _row(start: float, end: float, **extra) -> dict:
    return {"shot_id": "S1", "status": "pass", "expected": "你怎么才来？", "speech_start": start, "speech_end": end,
            "line_times": [{"start": start, "end": end}], "duration": 8.0, "auto_cut_in": 0.0, **extra}


def test_cut_suggestion_when_use_seconds_drops_a_line_spoken_at_the_tail():
    shot = {"id": "S1", "dur": 8, "use_seconds": 3, "lines": [{"who": "a", "zh": "你怎么才来？"}]}
    found = st.cut_suggestion(shot, _row(5.2, 7.5))
    assert found["speech"] == [5.2, 7.5] and found["used"] == [0.0, 3.0] and found["tail_cut"] == 4.5 and found["head_cut"] == 0.0
    # 入点 = 开口前 0.35 秒，出点 = 收口后 0.4 秒；两项加起来不超过 dur
    assert found["cut_in"] == 4.85 and found["out"] == 7.9 and found["use_seconds"] == 3.05
    assert found["cut_in"] + found["use_seconds"] <= shot["dur"]
    late = st.cut_suggestion(shot, _row(6.0, 7.9))             # 收口贴着片尾：出点不超过片长
    assert late["out"] == 8.0 and late["cut_in"] == 5.65 and late["use_seconds"] == 2.35


def test_cut_suggestion_when_cut_in_chops_the_start_and_keeps_a_good_out_point():
    shot = {"id": "S1", "dur": 8, "cut_in": 3, "use_seconds": 4, "lines": [{"who": "a", "zh": "你怎么才来？"}]}
    found = st.cut_suggestion(shot, _row(2.0, 5.0))
    assert found["head_cut"] == 1.0 and found["tail_cut"] == 0.0 and found["used"] == [3.0, 7.0]
    assert found["cut_in"] == 1.65 and found["out"] == 7.0          # 原来的出点没截到收口：保留
    ok = {"id": "S1", "dur": 8, "cut_in": 1.5, "use_seconds": 4.5, "lines": shot["lines"]}
    assert st.cut_suggestion(ok, _row(2.0, 5.0)) is None


def test_cut_suggestion_is_silent_when_it_should_be():
    lines = [{"who": "a", "zh": "你怎么才来？"}]
    assert st.cut_suggestion({"id": "S1", "dur": 8, "lines": lines}, _row(5.2, 7.5)) is None          # 两个字段都没写
    short = {"id": "S1", "dur": 8, "use_seconds": 3, "lines": lines}
    assert st.cut_suggestion(short, _row(5.2, 7.5, status="fail")) is None                             # 念错的镜不给入出点建议
    assert st.cut_suggestion(short, _row(5.2, 7.5), {"id": "S2", "audio_carry": True}) is None         # 下一镜接声音（L-cut）是有意的
    assert st.cut_suggestion(short, _row(0.5, 2.9)) is None                                            # 截掉不到容差
    # 没写 cut_in：片中从自动掐头的位置起用——识别时记下的 auto_cut_in 说掐到 3.2 秒，3.2–6.2 秒装得下 3.5–6.0 秒的台词
    assert st.cut_suggestion(short, _row(3.5, 6.0, auto_cut_in=3.2)) is None
    # 老报告没有 auto_cut_in：按装配层可能掐到的最晚位置算，只有怎么掐都保不住才报
    assert st.cut_suggestion(short, _row(3.5, 6.0, auto_cut_in=None)) is None
    assert st.cut_suggestion(short, _row(5.2, 7.5, auto_cut_in=None)) is not None


def test_cut_conflict_becomes_an_edit_problem_card_only_for_fresh_rows(tmp_path):
    spec = _episode(tmp_path, [
        {"id": "S1", "dur": 8, "use_seconds": 3, "lines": [{"who": "a", "zh": "你怎么才来？"}]},
        {"id": "S2", "dur": 4, "lines": []},
    ])
    run_asr_qc(spec, transcribe=lambda p: heard(words("你怎么才来", 5.2, 0.46)) if p.stem == "S1" else "", analyse=lambda *_: (0.0, []))
    (warning,) = st.cut_conflict_warnings(spec)
    assert warning.startswith("shot S1: 台词在 5.2–7.5 秒，本镜片中只用了 0–3 秒，收口被截掉 4.5 秒——把入点 cut_in 改成 4.85、片中时长 use_seconds 改成 3.05")
    card = problem_card(warning)
    assert (card["scope"], card["target"], card["kind"]) == ("shot", "S1", "edit") and "一键采用" in card["fix"]
    # 英文界面：整句和问题卡的两半都翻干净
    i18n._compiled = None
    for text in (warning, card["impact"], card["fix"]):
        out = i18n.tr(text, "en")
        assert out != text and not any("一" <= ch <= "鿿" for ch in out), out
    # 视频重出过：旧时间不再采用，不报
    (Path(spec["output_root"]) / "02_video" / "S1.mp4").write_bytes(b"a new take of S1")
    assert st.cut_conflict_warnings(spec) == []


# ---------------------------------------------------------------------------- D. 字幕窗


def test_recognized_windows_need_every_line_and_the_same_text():
    lines = [{"zh": "起床啦。"}, {"zh": "早饭好了。"}]
    row = {"status": "pass", "expected": "起床啦。早饭好了。", "line_times": [{"start": 1.0, "end": 1.75}, {"start": 1.9, "end": 3.0}]}
    # 比开口早 0.1 秒亮、收口后留 0.3 秒；相邻两句不重叠（后一句开口时前一句收掉）
    assert st.recognized_windows(row, lines) == [(0.9, 1.8), (1.8, 3.3)]
    assert st.recognized_windows({**row, "line_times": [row["line_times"][0], None]}, lines) is None     # 有一句没对上
    assert st.recognized_windows({**row, "status": "fail"}, lines) is None
    assert st.recognized_windows(row, [{"zh": "起床啦。"}, {"zh": "早饭凉了。"}]) is None                 # 识别之后改过台词
    assert st.recognized_windows({"status": "pass", "expected": "起床啦。早饭好了。"}, lines) is None      # 老报告没有时间


def _assembled_windows(tmp_path: Path, spec: dict) -> list[str]:
    font = tmp_path / "font.ttf"
    font.write_bytes(b"font")
    calls: list = []
    with patch("storyvideo.assembly.subprocess.run", side_effect=_fake_media_commands(calls)):
        assemble_episode(spec, font_path=font, trim_head_fn=lambda _p, _d: 0.5,
                         speech_segments_fn=lambda _p: [(1.0, 1.6), (2.4, 3.2)])
    # 只留每条字幕的显示区间：滤镜串里还有随机的临时目录名，整串比不了
    return [",".join(re.findall(r"between\(t,[\d.]+,[\d.]+\)", f)) for f in _render_filters(calls)]


def test_assembly_subtitle_windows_prefer_fresh_recognized_line_times(tmp_path):
    spec = _normalized_spec(tmp_path, subtitle={"display": "speech"})
    _write_source_clips(spec)
    baseline = _assembled_windows(tmp_path, spec)
    assert baseline and all("between(t,0.000,1.500)" in f and "between(t,1.500,3.500)" in f for f in baseline)   # 人声包络的估算
    # 跑过台词识别：两句分别在源片 1.0–1.75 秒、2.4–3.4 秒；入点 0.5 秒，字幕窗随之平移
    said = heard(words("起床啦。", 1.0), words("早饭好了。", 2.4), duration=4.0)
    run_asr_qc(spec, transcribe=lambda p: said, analyse=lambda *_: (0.5, []))
    timed = _assembled_windows(tmp_path, spec)
    assert all("between(t,0.400,1.550)" in f and "between(t,1.800,3.200)" in f for f in timed)
    assert all("between(t,0.000,1.500)" not in f for f in timed)
    # 视频重出过（指纹对不上）：旧时间不能再用，和没有报告时一模一样
    (Path(spec["output_root"]) / "02_video" / "S1.mp4").write_bytes(b"retake" * 300)
    assert _assembled_windows(tmp_path, spec) == baseline


def test_assembly_keeps_explicit_windows_above_recognized_ones(tmp_path):
    raw_lines = [{"who": "su", "en": "Wake up.", "zh": "起床啦。", "subtitle_start_seconds": 2.25, "subtitle_end_seconds": 3.8}]
    spec = _normalized_spec(tmp_path, subtitle={"display": "speech"}, shots=[{
        "id": "S1", "dur": 4, "cast": ["su"], "lines": raw_lines, "shot": "medium", "art": "room", "motion": "speaks"}])
    _write_source_clips(spec)
    run_asr_qc(spec, transcribe=lambda p: heard(words("起床啦。", 0.8), duration=4.0), analyse=lambda *_: (0.0, []))
    font = tmp_path / "font.ttf"
    font.write_bytes(b"font")
    calls: list = []
    with patch("storyvideo.assembly.subprocess.run", side_effect=_fake_media_commands(calls)):
        assemble_episode(spec, font_path=font, trim_head_fn=lambda _p, _d: 0.0, speech_segments_fn=lambda _p: [])
    assert all("between(t,2.250,3.800)" in f for f in _render_filters(calls))


def _post_spec(tmp_path: Path) -> dict:
    root = tmp_path / "output" / "story_video" / "SUB"
    (root / "02_video").mkdir(parents=True)
    for sid in ("S1", "S2"):
        (root / "02_video" / f"{sid}.mp4").write_bytes(f"clip-{sid}".encode())
    fonts = tmp_path / "fonts"
    fonts.mkdir()
    (fonts / "sub.ttf").write_bytes(b"x")
    font = str(fonts / "sub.ttf")
    return {
        "id": "SUB", "output_root": str(root),
        "delivery": {"width": 360, "height": 640, "fps": 12, "crossfade_seconds": 0},
        "subtitle": {"font_path": font, "language": "zh"},
        "cast": {"lin": {"name": "林", "voice_tts": {"engine": "edge", "voice": "zh-CN-XiaoxiaoNeural"}}},
        "post_graphics": {"fonts": {"notebook": font, "ui": font, "subtitle": font}},
        "shots": [
            {"id": "S1", "dur": 6, "lines": [{"who": "lin", "zh": "你怎么才来？"}]},
            {"id": "S2", "dur": 6, "lines": [{"who": "lin", "zh": "走了。"}]},
        ],
    }


def test_post_version_subtitles_follow_recognized_times_except_dubbed_shots(tmp_path, monkeypatch):
    spec = _post_spec(tmp_path)
    _fake_media(monkeypatch, {"S1": 6.0, "S2": 6.0}, final=12.0)
    _manifest, before = _compose_graph(spec, tmp_path)
    assert _subtitle_window(before, "S1.zh.0.txt") == ("0.300", "5.750")          # 没跑过识别：均分槽，从镜头开头就挂着
    said = {"S1": heard(words("你怎么才来", 3.0, 0.4), duration=6.0), "S2": heard(words("走了", 2.0, 0.4), duration=6.0)}
    run_asr_qc(spec, transcribe=lambda p: said[p.stem], analyse=lambda *_: (0.0, []))
    _manifest, after = _compose_graph(spec, tmp_path)
    assert _subtitle_window(after, "S1.zh.0.txt") == ("2.900", "5.300")           # 开口前 0.1 秒到收口后 0.3 秒
    assert _subtitle_window(after, "S2.zh.0.txt") == ("7.900", "9.100")           # 第二镜的起点是 6 秒
    # 配音镜的字幕跟配音的排法走，不跟被压低的原声走
    dubbed = {**spec, "post_graphics": {**spec["post_graphics"], "dubbing": {"mode": "shots", "shots": ["S2"]}}}
    _manifest, mixed = _compose_graph(dubbed, tmp_path)
    assert _subtitle_window(mixed, "S1.zh.0.txt") == ("2.900", "5.300")
    assert _subtitle_window(mixed, "S2.zh.0.txt") == ("6.300", "11.750")


# ---------------------------------------------------------------------------- E. 台词实测记录


@pytest.fixture
def stats_home(tmp_path, monkeypatch):
    monkeypatch.setenv("STORYSTUDIO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("STORYSTUDIO_SPEECH_STATS", "on")
    return tmp_path / "home"


def _samples(statuses: list[str], *, model: str = "m-1", project: str = "EP", late: bool = False) -> list[dict]:
    return [{"project": project, "shot": f"S{i}", "video_sha256": f"{i:064d}", "provider": "x_video", "model": model,
             "status": status, "speech_start": None if status == "silent" else (5.0 if late else 1.0), "duration": 8.0}
            for i, status in enumerate(statuses, 1)]


def test_speech_stats_accumulate_per_source_and_dedupe_reruns(stats_home):
    batch = _samples(["pass", "pass", "review", "fail", "silent"])
    assert speech_stats.record(batch) == 5
    assert speech_stats.record(batch) == 5                      # 同一条视频重跑：覆盖，不重复计数
    speech_stats.record(_samples(["pass"], model="m-2", project="OTHER"))
    stats = speech_stats.summary_for("x_video", "M-1")           # 模型名不分大小写
    assert stats["shots"] == 5 and (stats["pass"], stats["review"], stats["bad"]) == (2, 1, 2)
    assert stats["pass_rate"] == 0.4 and stats["bad_rate"] == 0.4
    assert stats["speech_start_median"] == 1.0 and stats["late_rate"] == 0.0
    assert [(row["model"], row["shots"]) for row in speech_stats.summary()] == [("m-1", 5), ("m-2", 1)]
    speech_stats.record(_samples(["pass", "pass"], project="EP2", late=True))
    assert speech_stats.summary_for("x_video", "m-1")["late_rate"] == 0.333      # 6 条有开口时间的里有 2 条落在镜尾
    saved = (stats_home / "speech_stats.json").read_text(encoding="utf-8")
    assert "EP" not in saved and "台词" not in saved             # 不留项目名，也不存台词文字
    # 视频重出（指纹变了）是一条新样本
    assert speech_stats.record([{**batch[0], "video_sha256": "f" * 64, "status": "fail"}]) == 1
    assert speech_stats.summary_for("x_video", "m-1")["shots"] == 8


def test_speech_stats_stay_untouched_when_switched_off_or_source_unknown(stats_home, monkeypatch):
    assert speech_stats.record([{**_samples(["pass"])[0], "provider": "", "model": ""}]) == 0     # 不知道是谁出的：不记
    assert speech_stats.record(_samples(["no_lines"])) == 0                                          # 无台词镜不算
    monkeypatch.setenv("STORYSTUDIO_SPEECH_STATS", "off")
    assert speech_stats.record(_samples(["pass"])) == 0 and speech_stats.summary() == []
    assert not (stats_home / "speech_stats.json").exists()


def _ledger(tmp_path: Path, spec: dict, sources: dict[str, tuple[str, str]]) -> None:
    path = ledger_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with RunStore(path) as store:
        store.create_run("EP", "storyvideo", "EP", "input", "plan", spec["output_root"])
        for shot_id, (provider, model) in sources.items():
            store.ensure_job("EP", f"video-{shot_id}", "video", f"hash-{shot_id}", Path(spec["output_root"]) / "02_video" / f"{shot_id}.mp4")
            store.mark_submitting("EP", f"video-{shot_id}", provider=provider, model=model)


def test_asr_run_records_stats_by_the_source_the_ledger_remembers(tmp_path, stats_home):
    spec = _episode(tmp_path, [
        {"id": "S1", "dur": 8, "lines": [{"who": "a", "zh": "起床啦。"}]},
        {"id": "S2", "dur": 8, "lines": [{"who": "a", "zh": "早饭好了。"}]},
        {"id": "S3", "dur": 8, "lines": [{"who": "a", "zh": "再等一会儿。"}]},
        {"id": "S4", "dur": 4, "lines": []},
    ], project_root=str(tmp_path))
    _ledger(tmp_path, spec, {"S1": ("x_video", "m-1"), "S2": ("x_video", "m-1"), "S4": ("x_video", "m-1")})   # S3 账本里没有
    assert video_sources(spec) == {"S1": ("x_video", "m-1"), "S2": ("x_video", "m-1"), "S4": ("x_video", "m-1")}
    said = {"S1": heard(words("起床啦", 5.0)), "S2": "", "S3": heard(words("再等一会儿", 1.0)), "S4": heard(duration=4.0)}
    for _ in range(2):                                           # 重跑一遍：样本数不变
        run_asr_qc(spec, transcribe=lambda p: said[p.stem], analyse=lambda *_: (None, []))
    stats = speech_stats.summary_for("x_video", "m-1")
    assert stats["shots"] == 2 and stats["pass"] == 1 and stats["bad"] == 1      # S3 来源不明、S4 无台词，都不计
    assert stats["speech_start_median"] == 5.0 and stats["late_rate"] == 1.0


def _settings_with_video(model: str = "m-1") -> Settings:
    settings = Settings()
    settings.role("video").adapter = "x_video"
    settings.role("video").model = model
    return settings


def test_capability_check_warns_only_with_enough_samples_and_a_high_miss_rate(stats_home):
    spec = {"shots": [{"id": "S1", "dur": 6, "lines": [{"who": "a", "zh": "起床啦。"}]}], "video_params": {}}

    def speech_warnings() -> list[str]:
        return [i["message"] for i in check_spec(spec, _settings_with_video())["issues"] if "台词实测" in i["message"]]

    speech_stats.record(_samples(["fail"] * 7))                  # 7 镜全错：样本不够，不说话
    assert speech_warnings() == []
    speech_stats.record(_samples(["pass"] * 4 + ["fail"] * 4))   # 8 镜、一半念错
    (message,) = speech_warnings()
    assert message == "视频模型 m-1 在本机的台词实测通过率 50%（8 镜，其中念错或没念 4 镜）——台词镜建议走「台词配音」，或换一个视频模型"
    report = check_spec(spec, _settings_with_video())
    assert report["speech_stats"]["shots"] == 8 and report["warnings"] >= 1
    assert all(i["level"] == "warn" for i in report["issues"] if "台词实测" in i["message"])        # 只是提醒，不拦
    i18n._compiled = None
    assert "pass rate of 50%" in i18n.tr(message, "en")
    # 已经全集走配音、或本集没有台词镜：不提醒
    assert not [i for i in check_spec({**spec, "post_graphics": {"dubbing": {"mode": "all"}}}, _settings_with_video())["issues"] if "台词实测" in i["message"]]
    assert not [i for i in check_spec({"shots": [{"id": "S1", "dur": 6, "lines": []}]}, _settings_with_video())["issues"] if "台词实测" in i["message"]]
    speech_stats.record(_samples(["pass"] * 8))                  # 同一批视频重跑后都过了：念错率降到 0，不再提醒
    assert speech_warnings() == []
    assert check_spec(spec, _settings_with_video("m-other"))["speech_stats"] is None


# ---------------------------------------------------------------------------- 接口：详情、改镜、制作中带走识别结果


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("STORYSTUDIO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("STORYSTUDIO_SETTINGS", str(tmp_path / "home" / "settings.json"))
    content_dir = tmp_path / "content" / "story_video"
    content_dir.mkdir(parents=True)
    for module in (deps, episodes_router, post_router):
        monkeypatch.setattr(module, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(deps, "STORYVIDEO_DIR", content_dir)
    monkeypatch.setattr(episodes_router, "STORYVIDEO_DIR", content_dir)
    spec = {
        "id": "TIME-T", "output_root": "output/story_video/TIME-T", "prompt_language": "zh",
        "frame_style": "x", "scene_anchor": "y", "camera": "z", "neg": "n", "subtitle": {"language": "zh"},
        "cast": {"a": {"name": "阿宁", "block": "阿宁：黑发。"}},
        "shots": [
            {"id": "S1", "dur": 8, "use_seconds": 3, "cast": ["a"], "shot": "中景", "art": "a", "motion": "m",
             "lines": [{"who": "a", "zh": "你怎么才来？"}]},
            {"id": "S2", "dur": 4, "cast": ["a"], "shot": "全景", "art": "a", "motion": "m", "lines": [{"who": "a", "zh": "走了。"}]},
        ],
    }
    (content_dir / "TIME-T.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    videos = tmp_path / "output" / "story_video" / "TIME-T" / "02_video"
    videos.mkdir(parents=True)
    for sid in ("S1", "S2"):
        (videos / f"{sid}.mp4").write_bytes(f"clip-{sid}".encode())
    return tmp_path


def _wait(task_id: str) -> dict:
    import time

    deadline = time.time() + 10
    while time.time() < deadline:
        item = client.get(f"/api/tasks/{task_id}").json()
        if item["status"] in ("succeeded", "failed"):
            return item
        time.sleep(0.05)
    raise AssertionError("asr task did not finish")


def _run_asr(monkeypatch, said: dict[str, object]) -> dict:
    import storyvideo.asr_qc as asr_mod

    monkeypatch.setattr(post_router, "readiness", lambda spec: {"asr_available": True, "missing_videos": []})
    monkeypatch.setattr(asr_mod, "transcribe_file", lambda path, model="small", language="zh": asr_mod._as_transcript(said[Path(path).stem]))
    monkeypatch.setattr(asr_mod, "_audio_analysis", lambda _video, _usable: (0.0, []))
    resp = client.post("/api/episodes/storyvideo/TIME-T/asr-qc", json={"record_retakes": False})
    assert resp.status_code == 200, resp.text
    task = _wait(resp.json()["task_id"])
    assert task["status"] == "succeeded", task
    return task["result"]


def test_detail_shows_times_suggestion_and_cut_then_adopting_writes_the_shot(project, monkeypatch):
    result = _run_asr(monkeypatch, {"S1": heard(words("你怎么才来", 5.2, 0.46)), "S2": heard(words("今天天气真不错", 0.5))})
    assert result["suggest"] == {"dub": ["S2"], "retake": [], "listen": [], "cut": ["S1"]}
    detail = client.get("/api/episodes/storyvideo/TIME-T").json()
    s1, s2 = detail["shots"]
    assert (s1["cut_in"], s1["use_seconds"]) == (None, 3.0)
    assert s1["asr"]["fresh"] is True and (s1["asr"]["speech_start"], s1["asr"]["speech_end"]) == (5.2, 7.5)
    assert s1["asr"]["suggest"]["action"] == "keep" and s1["asr"]["line_times"] == [{"start": 5.2, "end": 7.5}]
    assert s1["asr"]["cut"]["cut_in"] == 4.85 and s1["asr"]["cut"]["use_seconds"] == 3.05
    assert s2["asr"]["suggest"]["action"] == "dub" and s2["asr"]["suggest"]["missing_tts"] == ["阿宁"] and s2["asr"]["cut"] is None
    cards = [p for p in detail["problems"] if p["kind"] == "edit"]
    assert len(cards) == 1 and cards[0]["target"] == "S1"
    # 英文界面：建议的原因、补充说明、问题卡两半都是英文（角色名是用户内容，原样留着）
    english = client.get("/api/episodes/storyvideo/TIME-T", headers={"X-StoryStudio-Lang": "en"}).json()
    suggest = english["shots"][1]["asr"]["suggest"]
    assert suggest["reason"].startswith("There is speech but the line is wrong") and "阿宁" in suggest["notes"][0]
    assert suggest["notes"][0].startswith("First bind a TTS voice")
    card = next(p for p in english["problems"] if p["kind"] == "edit")
    assert card["impact"].startswith("the line is spoken at 5.2–7.5 s") and card["fix"].startswith("set cut_in to 4.85")
    # 采用建议入出点：走现成的逐镜 PUT，只带这两个字段，别的字段不动
    put = client.put("/api/episodes/storyvideo/TIME-T/shots/S1", json={"cut_in": s1["asr"]["cut"]["cut_in"], "use_seconds": s1["asr"]["cut"]["use_seconds"]})
    assert put.status_code == 200, put.text
    saved = json.loads((project / "content" / "story_video" / "TIME-T.json").read_text(encoding="utf-8"))["shots"][0]
    assert (saved["cut_in"], saved["use_seconds"], saved["motion"]) == (4.85, 3.05, "m")
    after = client.get("/api/episodes/storyvideo/TIME-T").json()
    assert after["shots"][0]["asr"]["cut"] is None and not [p for p in after["problems"] if p["kind"] == "edit"]
    # 空串 = 清掉；越界的值被 spec 校验拦下、不写盘
    assert client.put("/api/episodes/storyvideo/TIME-T/shots/S1", json={"cut_in": "", "use_seconds": ""}).status_code == 200
    cleared = json.loads((project / "content" / "story_video" / "TIME-T.json").read_text(encoding="utf-8"))["shots"][0]
    assert "cut_in" not in cleared and "use_seconds" not in cleared
    assert client.put("/api/episodes/storyvideo/TIME-T/shots/S1", json={"cut_in": 7.9, "use_seconds": 3}).status_code == 400


def test_detail_marks_the_result_stale_after_the_video_changes(project, monkeypatch):
    _run_asr(monkeypatch, {"S1": heard(words("你怎么才来", 5.2, 0.46)), "S2": heard(words("走了", 1.0))})
    (project / "output" / "story_video" / "TIME-T" / "02_video" / "S1.mp4").write_bytes(b"a different take")
    detail = client.get("/api/episodes/storyvideo/TIME-T").json()
    asr = detail["shots"][0]["asr"]
    assert asr["fresh"] is False and asr["status"] == "pass"         # 判定还在（界面说它过时了）
    assert asr["speech_start"] is None and asr["cut"] is None and asr["suggest"] is None
    assert not [p for p in detail["problems"] if p["kind"] == "edit"]


def test_old_report_without_timing_fields_still_reads(project):
    manifests = project / "output" / "story_video" / "TIME-T" / "manifests"
    manifests.mkdir(parents=True)
    old = {"schema_version": 1, "engine": "faster-whisper", "model": "small", "threshold": 0.3,
           "rows": [{"shot_id": "S1", "status": "pass", "cer": 0.0, "expected": "你怎么才来？", "heard": "你怎么才来"},
                    {"shot_id": "S2", "status": "fail", "cer": 1.0, "expected": "走了。", "heard": "今天天气真不错"}],
           "summary": {"with_lines": 2, "pass": 1, "review": 0, "fail": 1, "stray": 0, "missing_video": 0}}
    (manifests / "asr_qc.json").write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")
    detail = client.get("/api/episodes/storyvideo/TIME-T").json()
    assert detail["asr_summary"] == {"pass": 1, "fail": 1, "review": 0, "stray": 0}
    s1, s2 = (s["asr"] for s in detail["shots"])
    assert s1["status"] == "pass" and s1["fresh"] is None and s1["speech_start"] is None and s1["cut"] is None
    assert s2["suggest"]["action"] == "dub"                           # 建议只看判定，老报告也给
    assert not [p for p in detail["problems"] if p["kind"] == "edit"]
    assert client.get("/api/episodes/storyvideo/TIME-T/post-layers").json()["asr"]["rows"][0]["status"] == "pass"


def test_revise_preview_of_cut_fields_regenerates_nothing_and_rows_travel_with_videos(project, monkeypatch):
    preview = client.post("/api/episodes/storyvideo/TIME-T/revise-edit/preview",
                          json={"mutation": {"kind": "shot_edit", "shot_id": "S1", "cut_in": 4.85, "use_seconds": 3.05}})
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["affected_frames"] == [] and body["affected_videos"] == [] and body["requests"] == {"frames": 0, "videos": 0}
    assert body["reusable_videos"] == ["S1", "S2"]                    # 入出点不进提示词：视频全部带走
    # 新版本带走复用视频的识别结果（字节没变，指纹照样对得上）
    _run_asr(monkeypatch, {"S1": heard(words("你怎么才来", 5.2, 0.46)), "S2": heard(words("走了", 1.0))})
    import shutil

    old_root = project / "output" / "story_video" / "TIME-T"
    new_root = project / "output" / "story_video" / "TIME-T-v2"
    (new_root / "02_video").mkdir(parents=True)
    shutil.copy2(old_root / "02_video" / "S1.mp4", new_root / "02_video" / "S1.mp4")
    R._carry_asr_rows(old_root, new_root, ["S1"])
    rows = st.load_rows(new_root)
    assert list(rows) == ["S1"] and rows["S1"]["speech_start"] == 5.2
    assert st.row_fresh(rows["S1"], new_root / "02_video" / "S1.mp4", strict=True) is True
    saved = json.loads((new_root / "manifests" / "asr_qc.json").read_text(encoding="utf-8"))
    assert saved["summary"]["pass"] == 1 and saved["summary"]["with_lines"] == 1


def test_cli_prints_times_suggestion_and_cut_under_each_row():
    from storyvideo.cli import _asr_notes

    spec = {"shots": [{"id": "S1", "dur": 8, "use_seconds": 3, "lines": [{"who": "a", "zh": "你怎么才来？"}]},
                      {"id": "S2", "dur": 4, "lines": []}]}
    first = _asr_notes(spec, _row(5.2, 7.5))
    assert first[0] == "开口 5.2s · 收口 7.5s" and "建议 cut_in 4.85、use_seconds 3.05" in first[1] and len(first) == 2   # 原声可用的不打建议
    silent = _asr_notes(spec, {"shot_id": "S1", "status": "silent", "cer": 1.0, "speech_start": None})
    assert len(silent) == 1 and silent[0].startswith("建议：该说话没说")
    assert _asr_notes(spec, {"shot_id": "S2", "status": "no_lines", "speech_start": None}) == []


def test_transcript_is_still_a_plain_string_for_old_callers():
    text = Transcript("你怎么才来", [words("你怎么才来", 1.0)], 4.0)
    assert text == "你怎么才来" and isinstance(text, str) and text.duration == 4.0 and len(text.segments) == 1
