"""分镜字段（2026-11-06，对照专业分镜表补的）：size / angle / mover / transition / use_seconds / audio_carry。
三件事：字段可选、老 spec 一个字节不变；写了就按枚举 / 长度 / 范围校验；起草系统提示词与 schema 带上这套规则，
不再要求「把时间用满」。"""

from __future__ import annotations

import copy
from pathlib import Path

import pytest

from storyvideo import scriptgen as G
from storyvideo.spec import SHOT_SIZES, SpecError, normalize_shot_size, normalize_spec

ROOT = Path(__file__).resolve().parents[1]


def _spec(**extra):
    base = {
        "id": "SB-T", "output_root": "output/story_video/SB-T", "prompt_language": "zh",
        "frame_style": "x", "scene_anchor": "y", "camera": "z", "neg": "n", "subtitle": {"language": "zh"},
        "cast": {"lin": {"name": "林小满", "block": "黑发。"}, "zhou": {"name": "周野", "block": "短发。"}},
        "shots": [
            {"id": "S1", "dur": 6, "cast": ["lin", "zhou"], "shot": "中景，平视", "art": "天台夜里",
             "motion": "周野把一封信递到她面前", "lines": [{"who": "zhou", "zh": "我喜欢你很久了。"}]},
            {"id": "S2", "dur": 5, "cast": ["lin"], "shot": "近景，平视", "art": "林小满", "motion": "她低头看信"},
        ],
    }
    base.update(extra)
    return base


def _shot(**fields):
    spec = _spec()
    spec["shots"][1].update(fields)
    return spec


# ---------------------------------------------------------------------------- 老 spec 零变化


def test_old_spec_without_storyboard_fields_is_untouched():
    before = _spec()
    after = normalize_spec(copy.deepcopy(before), project_root=ROOT)
    for shot in after["shots"]:
        for key in ("size", "angle", "mover", "transition", "use_seconds", "audio_carry"):
            assert key not in shot


def test_empty_values_are_dropped_not_kept():
    spec = normalize_spec(_shot(size="", angle="  ", mover=None, transition="", use_seconds=None, audio_carry=None),
                          project_root=ROOT)
    for key in ("size", "angle", "mover", "transition", "use_seconds", "audio_carry"):
        assert key not in spec["shots"][1]


# ---------------------------------------------------------------------------- 景别


def test_size_enum_and_aliases():
    assert SHOT_SIZES == ("大全景", "全景", "中全景", "中景", "近景", "特写")
    assert normalize_shot_size("特写") == "特写"
    assert normalize_shot_size("close-up") == "特写"
    assert normalize_shot_size("Wide shot") == "全景"
    assert normalize_shot_size("MCU") == "近景"
    assert normalize_shot_size("") is None
    with pytest.raises(SpecError):
        normalize_shot_size("中中景")
    spec = normalize_spec(_shot(size=" medium "), project_root=ROOT)
    assert spec["shots"][1]["size"] == "中景"


def test_size_must_be_string_from_enum():
    with pytest.raises(SpecError, match=r"S2\.size"):
        normalize_spec(_shot(size="超特写特写"), project_root=ROOT)
    with pytest.raises(SpecError, match=r"S2\.size"):
        normalize_spec(_shot(size=3), project_root=ROOT)


# ---------------------------------------------------------------------------- 短文本 / 片中秒数 / 声音压过


def test_short_text_fields_are_stripped_and_capped():
    spec = normalize_spec(_shot(angle=" 过肩，低机位仰拍 ", mover="她的手指翻过信纸", transition="跟着动作切"),
                          project_root=ROOT)
    shot = spec["shots"][1]
    assert shot["angle"] == "过肩，低机位仰拍"
    assert shot["mover"] == "她的手指翻过信纸"
    assert shot["transition"] == "跟着动作切"
    with pytest.raises(SpecError, match=r"S2\.mover must be at most 80"):
        normalize_spec(_shot(mover="动" * 81), project_root=ROOT)
    with pytest.raises(SpecError, match=r"S2\.angle must be a short string"):
        normalize_spec(_shot(angle=["过肩"]), project_root=ROOT)


def test_use_seconds_within_half_second_and_dur():
    spec = normalize_spec(_shot(use_seconds=2), project_root=ROOT)
    assert spec["shots"][1]["use_seconds"] == 2.0
    spec = normalize_spec(_shot(use_seconds=4.999), project_root=ROOT)
    assert spec["shots"][1]["use_seconds"] == 5.0
    for bad in (0.2, 5.5, "3", True, float("nan")):
        with pytest.raises(SpecError, match=r"S2\.use_seconds"):
            normalize_spec(_shot(use_seconds=bad), project_root=ROOT)


def test_audio_carry_is_boolean():
    spec = normalize_spec(_shot(audio_carry=True), project_root=ROOT)
    assert spec["shots"][1]["audio_carry"] is True
    with pytest.raises(SpecError, match=r"S2\.audio_carry"):
        normalize_spec(_shot(audio_carry="yes"), project_root=ROOT)


# ---------------------------------------------------------------------------- 起草层：schema 与系统提示词


def test_draft_schema_declares_storyboard_fields():
    props = G.DRAFT_JSON_SCHEMA["properties"]["shots"]["items"]["properties"]
    assert props["size"]["enum"] == list(SHOT_SIZES)
    for key in ("angle", "mover", "transition"):
        assert props[key]["type"] == "string"
    assert props["use_seconds"]["type"] == "number"


def test_system_prompt_uses_storyboard_rules_not_fill_the_clock():
    prompt = G.build_system_prompt(camera_profile="classic_film", prompt_language="zh")
    # 新规则：dur 是生成秒数、use_seconds 是片中秒数；七项分镜；每镜换角度；画面里一直有东西在动
    assert "dur 是生成秒数，use_seconds 是片中秒数" in prompt
    assert "13. 每一镜都按分镜表写满七项" in prompt
    assert "全片平视正面最多两镜" in prompt
    assert "连续三镜以上都是人在说话就是没拆镜" in prompt
    assert "mover 里写清是什么在动" in prompt
    # 旧规则退场：不再让台词填满时长，也不再说运镜「不是每镜都要有」
    assert "时间基本用满" not in prompt
    assert "台词写得太省了" not in prompt
    assert "运镜是重音" not in prompt
    # 契约规则（12）仍在，且排在 13 之前
    assert prompt.index("12. ") < prompt.index("13. 每一镜")


# ---------------------------------------------------------------------------- 角色清单与连续性


def test_cast_schema_and_rule_ask_for_close_block_and_continuity():
    cast_props = G.DRAFT_JSON_SCHEMA["properties"]["cast"]["additionalProperties"]["properties"]
    assert cast_props["block_close"]["type"] == "string" and cast_props["continuity"]["type"] == "string"
    prompt = G.build_system_prompt(camera_profile="classic_film", prompt_language="zh")
    assert "9. cast 里每个角色/场景给四样" in prompt
    assert "block_close（近景 / 特写镜用" in prompt and "continuity（本集连续性" in prompt


def test_cast_continuity_is_kept_and_type_checked():
    spec = _spec()
    spec["cast"]["lin"]["continuity"] = "全集戴同一副圆框眼镜；S4 起右手缠纱布"
    spec["cast"]["lin"]["block_close"] = "林小满的脸：圆框眼镜，左眉一颗小痣。"
    out = normalize_spec(copy.deepcopy(spec), project_root=ROOT)
    assert out["cast"]["lin"]["continuity"].startswith("全集戴同一副")
    spec["cast"]["lin"]["continuity"] = ["x"]
    with pytest.raises(SpecError, match=r"cast\.lin\.continuity"):
        normalize_spec(spec, project_root=ROOT)
