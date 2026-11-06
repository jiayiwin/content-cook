"""分镜字段进编译（2026-11-06）：size / angle 变成镜位句和视频里的机位句，mover 单独一句，近景 / 特写镜换近景版地点块。
没写这些字段的镜一个字不变（提示词金丝雀另守着）。"""

from __future__ import annotations

import copy
from pathlib import Path

import pytest

from storyvideo.prompts import compile_frame_prompt, compile_video_prompt, video_prompt_parts
from storyvideo.spec import SpecError, normalize_spec

ROOT = Path(__file__).resolve().parents[1]


def _spec(zh: bool = True, **extra):
    base = {
        "id": "SBC-T", "output_root": "output/story_video/SBC-T", "prompt_language": "zh" if zh else "en",
        "frame_style": "风格。" if zh else "Style. ", "scene_anchor": "整间办公室：一排排工位，窗外城市夜景。" if zh else "Whole office: rows of desks, city night outside. ",
        "camera": "竖屏。" if zh else "Vertical.", "neg": "n", "subtitle": {"language": "zh"},
        "cast": {
            "lin": {"name": "林小满", "block": "林小满：黑发。" if zh else "Lin: black hair. "},
            "office": {"block": "办公区：一排排工位，窗外城市夜景。" if zh else "Office: rows of desks, city night. ",
                       "block_close": "工位一角：键盘边一杯凉了的奶茶。" if zh else "Desk corner: a cold milk tea by the keyboard. "},
        },
        "shots": [
            {"id": "S1", "dur": 6, "cast": ["lin", "office"], "shot": "正面" if zh else "frontal", "art": "她在工位前。" if zh else "She sits at the desk.",
             "motion": "她抬头。" if zh else "She looks up."},
            {"id": "S2", "dur": 5, "cast": ["lin", "office"], "shot": "正面" if zh else "frontal", "art": "她的脸。" if zh else "Her face.",
             "motion": "她低头看信。" if zh else "She looks down at the letter."},
        ],
    }
    base.update(extra)
    return base


def _with(zh=True, **fields):
    spec = _spec(zh)
    spec["shots"][1].update(fields)
    return normalize_spec(spec, project_root=ROOT)


# ---------------------------------------------------------------------------- 没写字段 = 老写法


def test_without_fields_everything_is_as_before():
    spec = normalize_spec(_spec(), project_root=ROOT)
    frame = compile_frame_prompt(spec, "S2")
    assert "镜位：正面。她的脸。 " in frame
    assert "整间办公室" in frame and "办公区：一排排工位" in frame and "工位一角" not in frame
    parts = video_prompt_parts(spec, "S2")
    assert parts["framing"] == "" and parts["mover"] == ""
    assert "机位：" not in compile_video_prompt(spec, "S2") and "画面里在动的" not in compile_video_prompt(spec, "S2")


# ---------------------------------------------------------------------------- 镜位句 / 机位句 / mover


def test_size_and_angle_lead_the_shot_sentence():
    spec = _with(size="近景", angle="过肩，低机位仰拍")
    frame = compile_frame_prompt(spec, "S2")
    assert "镜位：近景，过肩，低机位仰拍，正面。她的脸。 " in frame
    video = compile_video_prompt(spec, "S2")
    assert "机位：近景，过肩，低机位仰拍。" in video
    # 只写 angle 也成句
    spec = _with(angle="桌面俯视再抬起")
    assert "镜位：桌面俯视再抬起，正面。" in compile_frame_prompt(spec, "S2")
    assert "机位：桌面俯视再抬起。" in compile_video_prompt(spec, "S2")


def test_size_is_translated_for_english_projects():
    spec = _with(zh=False, size="特写", angle="over the shoulder")
    frame = compile_frame_prompt(spec, "S2")
    assert "SHOT: close-up, over the shoulder, frontal. Her face. " in frame
    assert "Framing: close-up, over the shoulder." in compile_video_prompt(spec, "S2")


def test_mover_is_its_own_sentence_after_motion():
    spec = _with(mover="她的手指翻过信纸，身后有人走过。")
    video = compile_video_prompt(spec, "S2")
    assert "她低头看信。 画面里在动的：她的手指翻过信纸，身后有人走过。" in video
    spec = _with(zh=False, mover="her fingers turn the page")
    assert "What moves in this shot: her fingers turn the page." in compile_video_prompt(spec, "S2")


@pytest.mark.parametrize("dialect", ["minimax-h3", "seedance"])
def test_dialects_carry_framing_and_mover(dialect):
    spec = _spec()
    spec["video_params"] = {"model": "MiniMax-H3", "prompt_dialect": dialect}
    spec["shots"][1].update({"size": "特写", "angle": "过肩", "mover": "她的手指翻过信纸"})
    spec = normalize_spec(spec, project_root=ROOT)
    video = compile_video_prompt(spec, "S2")
    assert "机位：特写，过肩" in video
    assert "画面里在动的：她的手指翻过信纸" in video
    assert video.index("机位：特写") < video.index("她低头看信") < video.index("画面里在动的")


# ---------------------------------------------------------------------------- 近景地点块


def test_near_shot_uses_close_blocks():
    spec = _with(size="特写")
    frame = compile_frame_prompt(spec, "S2")
    assert "工位一角：键盘边一杯凉了的奶茶。" in frame and "办公区：一排排工位" not in frame
    # 地点锚：spec 级 scene_anchor_close，shot 级 anchor_close 更优先；中景不换
    spec = _with(size="特写")
    spec["scene_anchor_close"] = "只看得见桌面一角。"
    assert "只看得见桌面一角。" in compile_frame_prompt(spec, "S2") and "整间办公室" not in compile_frame_prompt(spec, "S2")
    spec["shots"][1]["anchor_close"] = "只看得见她面前的信。"
    assert "只看得见她面前的信。" in compile_frame_prompt(spec, "S2")
    spec = _with(size="中景")
    spec["scene_anchor_close"] = "只看得见桌面一角。"
    frame = compile_frame_prompt(spec, "S2")
    assert "整间办公室" in frame and "办公区：一排排工位" in frame and "只看得见桌面一角" not in frame


def test_close_block_fields_must_be_strings():
    spec = _spec()
    spec["cast"]["office"]["block_close"] = ["x"]
    with pytest.raises(SpecError, match=r"cast\.office\.block_close"):
        normalize_spec(spec, project_root=ROOT)
    spec = _spec()
    spec["shots"][0]["anchor_close"] = 3
    with pytest.raises(SpecError, match=r"S1\.anchor_close"):
        normalize_spec(spec, project_root=ROOT)
    spec = _spec()
    spec["scene_anchor_close"] = {"a": 1}
    with pytest.raises(SpecError, match="scene_anchor_close"):
        normalize_spec(spec, project_root=ROOT)
