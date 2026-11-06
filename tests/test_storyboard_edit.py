"""分镜字段进剪辑（2026-11-06）：use_seconds 让一镜在片中比生成时长短、cut_in 定入点、audio_carry 把上一镜没放完的
台词压到本镜画面上（L-cut，字幕一起跟过来）；配乐按镜号定位。没写这些字段时命令与以前逐字相同（老测试守着）。"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from storyvideo import post_layers as pl
from storyvideo.assembly import _split_carry, assemble_episode
from storyvideo.spec import SpecError, normalize_spec
import subprocess

from tests.test_storyvideo_assembly import _ffmpeg_calls, _probe_payload, _write_source_clips


def _fake(calls: list, source_durations: dict[str, float]):
    """假 ffmpeg / ffprobe：源片（02_video 下）按镜号给时长；渲染出来的文件按命令里最后一个 -t 给；
    没有 -t 的产物（拼接、响度）按各路输入之和减交叉淡化给。这样 use_seconds 截短的镜也能过时长核对。"""

    expected: dict[str, float] = {}

    def run(command, **kwargs):
        command = [str(part) for part in command]
        calls.append((command, kwargs))
        target = Path(command[-1])
        if Path(command[0]).name.lower().startswith("ffprobe"):
            if target.parent.name == "02_video":
                duration = source_durations.get(target.stem, 6.0)
            else:
                duration = expected.get(str(target), 6.0)
            return subprocess.CompletedProcess(command, 0, stdout=_probe_payload(target, {"default": duration}), stderr="")
        if command[-2:] != ["null", "-"] and command[-1] != "-":
            if "-t" in command:
                expected[str(target)] = float(command[len(command) - command[::-1].index("-t")])
            else:
                inputs = list(dict.fromkeys(command[i + 1] for i, part in enumerate(command) if part == "-i"))   # 拼接把每条片当两路输入（画面、声音）
                known = [expected.get(x) for x in inputs if expected.get(x) is not None]
                if known:
                    expected[str(target)] = sum(known) - (0.25 * (len(known) - 1) if "xfade" in " ".join(command) else 0.0)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"generated" * 300)
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    return run


def _spec(tmp_path: Path, shots: list[dict]):
    raw = {
        "id": "EP77", "output_root": "output/story_video/EP77",
        "cast": {"su": {"appearance": "adult man"}}, "shots": shots, "audio_mode": "native_seedance_speech",
        "subtitle": {"language": "zh"},
    }
    return normalize_spec(raw, project_root=tmp_path)


def _talk(sid, dur=6, **extra):
    shot = {"id": sid, "dur": dur, "cast": ["su"], "shot": "medium", "art": "room", "motion": "talks",
            "lines": [{"who": "su", "zh": "这钱我不能收。"}, {"who": "su", "zh": "你拿回去。"}]}
    shot.update(extra)
    return shot


def _silent(sid, dur=5, **extra):
    shot = {"id": sid, "dur": dur, "cast": ["su"], "shot": "close", "art": "face", "motion": "listens"}
    shot.update(extra)
    return shot


def _render_commands(calls):
    """逐镜渲染命令（带 -ss 与输出到临时目录 .mp4 的那几条），按镜序。"""

    out = []
    for command, _ in _ffmpeg_calls(calls):
        if "-ss" in command and command[-1].endswith(".mp4") and "-t" in command:
            out.append(command)
    return out


def _flag(command, flag, nth=0):
    positions = [i for i, part in enumerate(command) if part == flag]
    return command[positions[nth] + 1]


def _assemble(tmp_path, spec, *, segments):
    calls: list = []
    sources = {str(shot["id"]): float(shot["dur"]) for shot in spec["shots"]}
    with patch("storyvideo.assembly.subprocess.run", side_effect=_fake(calls, sources)):
        assemble_episode(spec, ffmpeg="ffmpeg", ffprobe="ffprobe",
                         trim_head_fn=lambda _p, _d: 0.0, speech_segments_fn=lambda p: segments.get(Path(p).stem, []))
    return calls


# ---------------------------------------------------------------------------- use_seconds / cut_in


def test_use_seconds_caps_the_clip_and_cut_in_sets_the_in_point(tmp_path):
    spec = _spec(tmp_path, [_silent("S1", dur=6, use_seconds=2, cut_in=1.5), _talk("S2", dur=6)])
    _write_source_clips(spec)
    calls = _assemble(tmp_path, spec, segments={"S2": [(0.2, 2.0), (2.4, 4.0)]})
    s1, s2 = _render_commands(calls)[:2]
    assert _flag(s1, "-ss") == "1.500" and _flag(s1, "-t") == "2.000"
    assert _flag(s2, "-ss") == "0.000" and _flag(s2, "-t") == "6.000"
    # 补帧也按片中时长补
    assert "tpad=stop_mode=clone:stop_duration=2.000" in _flag(s1, "-vf")


def test_cut_in_must_leave_room_inside_dur(tmp_path):
    with pytest.raises(SpecError, match=r"S1\.cut_in"):
        _spec(tmp_path, [_silent("S1", dur=5, use_seconds=3, cut_in=2.5)])
    with pytest.raises(SpecError, match=r"S1\.cut_in"):
        _spec(tmp_path, [_silent("S1", dur=5, cut_in=-1)])
    spec = _spec(tmp_path, [_silent("S1", dur=5, cut_in=0)])
    assert spec["shots"][0]["cut_in"] == 0.0


# ---------------------------------------------------------------------------- audio_carry（L-cut）


def test_split_carry_moves_late_lines_and_speech_tail_to_the_next_shot():
    lines = [{"zh": "一"}, {"zh": "二"}]
    kept, windows, carry = _split_carry(
        source=Path("S1.mp4"), lines=lines, windows=[(0.0, 2.0), (2.0, 4.5)], segments=[(0.2, 1.8), (2.3, 4.2)],
        cut_seconds=0.0, effective_duration=2.0, source_duration=6.0,
    )
    assert kept == [lines[0]] and windows == [(0.0, 2.0)]
    assert carry is not None and carry.lines == (lines[1],)
    assert carry.start_seconds == 2.0 and carry.end_seconds == pytest.approx(4.5)   # max(最后一段人声 4.2 + 0.25, 跟过去的字幕窗尾 4.5)
    assert carry.windows == ((0.0, 2.5),)
    # 截掉的那段里没有人声也没有台词窗 → 没什么可带
    _, _, none = _split_carry(source=Path("S1.mp4"), lines=lines, windows=[(0.0, 1.0), (1.0, 2.0)], segments=[(0.2, 1.8)],
                              cut_seconds=0.0, effective_duration=2.0, source_duration=6.0)
    assert none is None


def test_audio_carry_mixes_previous_tail_over_the_reaction_shot(tmp_path):
    spec = _spec(tmp_path, [_talk("S1", dur=6, use_seconds=2.5), _silent("S2", dur=5, use_seconds=2, audio_carry=True), _silent("S3", dur=5)])
    _write_source_clips(spec)
    calls = _assemble(tmp_path, spec, segments={"S1": [(0.3, 2.0), (2.6, 4.4)]})
    s1, s2, s3 = _render_commands(calls)[:3]
    # S1 片中只用 2.5 秒
    assert _flag(s1, "-t") == "2.500"
    # S2 多了第二路输入：S1 从 2.5 秒起的尾音，长度 = min(4.4 + 0.25 − 2.5, 2.0) = 2.0
    assert s2.count("-i") == 2
    assert _flag(s2, "-ss", 0) == "0.000" and _flag(s2, "-ss", 1) == "2.500" and _flag(s2, "-t", 0) == "2.000"
    assert _flag(s2, "-i", 1).endswith("S1.mp4")
    graph = _flag(s2, "-filter_complex")
    assert "[0:a]volume=0.35[own]" in graph and "amix=inputs=2:duration=first" in graph and "afade=t=out" in graph
    assert "-vf" not in s2 and "-map" in s2
    # 跟过来的那句台词在 S2 上画字幕（S2 自己没有台词）
    assert "drawtext=" in graph
    # S3 没声明 audio_carry，也没有东西留给它：普通渲染
    assert s3.count("-i") == 1 and "-vf" in s3 and "drawtext=" not in _flag(s3, "-vf")


def test_audio_carry_without_leftover_renders_normally(tmp_path):
    spec = _spec(tmp_path, [_talk("S1", dur=6), _silent("S2", dur=5, audio_carry=True)])
    _write_source_clips(spec)
    calls = _assemble(tmp_path, spec, segments={"S1": [(0.3, 2.0), (2.6, 4.4)]})
    s2 = _render_commands(calls)[1]
    assert s2.count("-i") == 1 and "-vf" in s2


# ---------------------------------------------------------------------------- 配乐按镜号


def _items():
    return [
        pl.TimelineItem(kind="shot", item_id="S1", duration=4.0, start=0.0, source=Path("S1.mp4")),
        pl.TimelineItem(kind="ui", item_id="TITLE", duration=2.0, start=4.0, source=Path("t.png")),
        pl.TimelineItem(kind="shot", item_id="S2", duration=6.0, start=6.0, source=Path("S2.mp4")),
    ]


def test_music_rows_resolve_shot_anchors():
    tracks = [
        {"label": "a", "missing": False, "start": 0.0, "end": None, "start_shot": "S2", "start_offset": 0.5, "end_shot": "S2", "end_offset": -1},
        {"label": "b", "missing": False, "start": 1.0, "end": 3.0},
        {"label": "c", "missing": True, "start": 0.0, "end": None, "start_shot": "NOPE"},
    ]
    rows = pl.resolve_music_anchors(tracks, _items())
    assert rows[0]["start"] == 6.5 and rows[0]["end"] == 11.0
    assert rows[1]["start"] == 1.0 and rows[1]["end"] == 3.0      # 按秒写的照旧
    assert rows[2]["start"] == 0.0                                  # 文件缺失的条目不去解析镜号
    with pytest.raises(pl.PostLayerError, match="start_shot"):
        pl.resolve_music_anchors([{"label": "x", "missing": False, "start": 0.0, "end": None, "start_shot": "S9"}], _items())
    with pytest.raises(pl.PostLayerError, match="end_shot"):
        pl.resolve_music_anchors([{"label": "x", "missing": False, "start": 0.0, "end": None, "end_shot": "S9"}], _items())
