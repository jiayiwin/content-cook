"""台词契约：台词行的镜内开口秒（lines[].at）进三种方言的视频提示词、没声明的镜逐字不变、开口秒的静态检查；
生成前的台词时长硬门（开始制作 / 命令行 prepare 拦下、可强制、已冻结的项目不拦、生成预估里点名）。全是合成数据，不调任何模型。"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from storyvideo import cli as storyvideo_cli
from storyvideo import lint as L
from storyvideo import preview as P
from storyvideo import scriptgen
from storyvideo.prompts import (
    compile_frame_prompt,
    compile_video_prompt,
    frame_request_data,
    line_open_seconds,
    video_prompt_parts,
    video_request_data,
)
from storyvideo.runtime import StoryVideoBlocked, StoryVideoRunner
from storyvideo.spec import SpecError, load_spec, normalize_spec
from webui import deps, generate, i18n
from webui import revise as R
from webui.app import app
from webui.problems import problem_cards
from webui.routers import episodes as episodes_router
from webui.routers import post as post_router
from webui.routers import project as project_router

client = TestClient(app)

FIXED_ZH = "台词必须在开头 0.8 秒内开口"
FIXED_EN = "must BEGIN within the first 0.8 second"
FIXED_H3 = "台词在开头 0.8 秒内开口"
DIALECTS = ("generic", "minimax-h3", "seedance")


def raw_spec(**extra) -> dict:
    spec = {
        "id": "DLG-T", "output_root": "output/story_video/DLG-T", "prompt_language": "zh", "dialogue_prompt": "auto",
        "frame_style": "x", "scene_anchor": "y", "camera": "z", "neg": "n", "subtitle": {"language": "zh"},
        "image_params": {"model": "@image", "aspect_ratio": "9:16", "image_size": "2K"},
        "video_params": {"model": "@video", "resolution": "1080p", "aspect_ratio": "9:16"},
        "cast": {
            "lin": {"name": "林夏", "voice": "清亮的女声", "block": "林夏：黑发。"},
            "zhou": {"name": "周明", "voice": "低沉的男声", "block": "周明：灰色外套。"},
            "office": {"block": "办公区。"},
        },
        "shots": [
            {"id": "S1", "dur": 8, "cast": ["office", "lin", "zhou"], "shot": "中景", "art": "a", "motion": "唯一动作：两人对视。",
             "lines": [{"who": "lin", "zh": "你怎么才来？", "tone": "压着火"}, {"who": "zhou", "zh": "路上堵车了。"}]},
            {"id": "S2", "dur": 5, "cast": ["office", "lin"], "shot": "近景", "art": "a", "motion": "唯一动作：她低头。", "lines": []},
        ],
    }
    spec.update(extra)
    return spec


def norm(tmp_path: Path, raw: dict) -> dict:
    return normalize_spec(copy.deepcopy(raw), project_root=tmp_path)


def timed(raw: dict, *ats, shot: int = 0) -> dict:
    """给某一镜的各句台词依次写上开口秒（None = 这句不写）。"""

    out = copy.deepcopy(raw)
    for line, at in zip(out["shots"][shot]["lines"], ats):
        if at is None:
            line.pop("at", None)
        else:
            line["at"] = at
    return out


def with_dialect(raw: dict, dialect: str, *, lang: str = "zh", mode: str = "auto") -> dict:
    out = copy.deepcopy(raw)
    out["prompt_language"] = lang
    out["dialogue_prompt"] = mode
    out["video_params"] = {**out["video_params"], "prompt_dialect": dialect}
    return out


# ---------------------------------------------------------------------------- spec：归一化与校验


def test_at_is_optional_rounded_and_blank_means_unset(tmp_path):
    spec = norm(tmp_path, timed(raw_spec(), 1.234, 4))
    assert [l.get("at") for l in spec["shots"][0]["lines"]] == [1.23, 4.0]
    for blank in (None, "", "  "):
        raw = raw_spec()
        raw["shots"][0]["lines"][0]["at"] = blank
        assert "at" not in norm(tmp_path, raw)["shots"][0]["lines"][0]
    # 没写这个字段的 spec：归一化结果里一个 at 都没有
    assert all("at" not in l for s in norm(tmp_path, raw_spec())["shots"] for l in s["lines"])
    assert line_open_seconds({"at": 2}) == 2.0 and line_open_seconds({"at": True}) is None and line_open_seconds({}) is None


@pytest.mark.parametrize("bad", [-0.1, 8, 9.5, True, "soon", float("nan"), float("inf")])
def test_at_must_be_a_number_inside_the_shot(tmp_path, bad):
    raw = raw_spec()
    raw["shots"][0]["lines"][0]["at"] = bad
    with pytest.raises(SpecError, match=r"lines\[0\]\.at"):
        norm(tmp_path, raw)


def test_at_must_not_run_backwards(tmp_path):
    with pytest.raises(SpecError, match=r"lines\[1\]\.at .* earlier than the previous timed line"):
        norm(tmp_path, timed(raw_spec(), 4, 1))
    # 同一秒不算倒序（两句撞在一起由 lint 去说）；只有后一句写了也可以
    assert norm(tmp_path, timed(raw_spec(), 2, 2))["shots"][0]["lines"][1]["at"] == 2.0
    assert norm(tmp_path, timed(raw_spec(), None, 3))["shots"][0]["lines"][1]["at"] == 3.0


def test_source_hash_only_moves_when_the_field_is_declared(tmp_path):
    plain = norm(tmp_path, raw_spec())
    again = norm(tmp_path, raw_spec())
    declared = norm(tmp_path, timed(raw_spec(), 1, 4))
    assert plain["source_hash"] == again["source_hash"] != declared["source_hash"]
    assert plain["shots"][1]["source_hash"] == declared["shots"][1]["source_hash"]   # 没碰的镜不动


# ---------------------------------------------------------------------------- 提示词：三种方言


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("lang", ["zh", "en"])
@pytest.mark.parametrize("mode", ["auto", ""])
def test_undeclared_shots_compile_exactly_as_before(tmp_path, dialect, lang, mode):
    """只给 S1 写开口秒：S2（没台词）和「去掉 at 的 S1」跟从没见过这个字段的 spec 逐字相同，首帧提示词也不动。"""

    base = with_dialect(raw_spec(), dialect, lang=lang, mode=mode)
    plain = norm(tmp_path, base)
    declared = norm(tmp_path, timed(base, 1, 4))
    assert compile_video_prompt(declared, "S2") == compile_video_prompt(plain, "S2")
    assert compile_frame_prompt(declared, "S1") == compile_frame_prompt(plain, "S1")
    assert frame_request_data(declared, "S1") == frame_request_data(plain, "S1")
    assert compile_video_prompt(declared, "S1") != compile_video_prompt(plain, "S1")
    parts = video_prompt_parts(plain, "S1")
    assert parts["line_timing"] == "" and all("at" not in line for line in parts["lines"])


def test_generic_auto_block_states_each_line_with_its_second_and_speaker(tmp_path):
    spec = norm(tmp_path, timed(raw_spec(), 1.5, 4))
    text = compile_video_prompt(spec, "S1")
    assert "台词：第 1.5 秒起，林夏用普通话逐字说：「你怎么才来？」（压着火）——清亮的女声；第 4 秒起，周明用普通话逐字说：「路上堵车了。」——低沉的男声。" in text
    assert FIXED_ZH not in text
    assert "每句台词都在写明的那一秒开口，不提前、也不拖到镜尾；前一句说完后一句才开口，开口的只有林夏、周明。" in text
    assert "本镜只有这几句话——没有其他对白、没有旁白、没有配乐、没有背景人声。" in text and "嘴型与台词一致。" in text
    # 没声明的同一镜：老写法原样（固定那句还在，所有台词都记在第一个说话人名下）
    plain = compile_video_prompt(norm(tmp_path, raw_spec()), "S1")
    assert FIXED_ZH in plain and "逐字说" not in plain and "台词：林夏用普通话说：「你怎么才来？」（压着火），然后：「路上堵车了。」" in plain


def test_generic_zero_second_partial_timing_offscreen_and_english(tmp_path):
    raw = timed(raw_spec(), 0, None)
    text = compile_video_prompt(norm(tmp_path, raw), "S1")
    assert "台词：一开场，林夏用普通话逐字说：「你怎么才来？」" in text and "；紧接着，周明用普通话逐字说：「路上堵车了。」" in text
    off = copy.deepcopy(timed(raw_spec(), 1, 4))
    off["shots"][0]["speech_mode"] = "offscreen_narration"
    text = compile_video_prompt(norm(tmp_path, off), "S1")
    assert "第 1 秒起，画外的林夏（不在画面里）用普通话逐字说" in text and "嘴型与台词一致" not in text
    en = norm(tmp_path, with_dialect(timed(raw_spec(), 1.5, 4), "generic", lang="en"))
    text = compile_video_prompt(en, "S1")
    assert 'LINES: at 1.5 s, 林夏 says, word for word: "你怎么才来？" (压着火) - 清亮的女声; at 4 s, 周明 says, word for word: "路上堵车了。"' in text
    assert FIXED_EN not in text and "Each line begins at its stated second" in text and "nobody but 林夏 and 周明 speaks." in text
    assert FIXED_EN in compile_video_prompt(norm(tmp_path, with_dialect(raw_spec(), "generic", lang="en")), "S1")


def test_minimax_h3_puts_the_second_on_the_timeline_and_swaps_the_opening_rule(tmp_path):
    spec = norm(tmp_path, with_dialect(timed(raw_spec(), 1.5, 4), "minimax-h3"))
    text = compile_video_prompt(spec, "S1")
    assert text.splitlines()[0].startswith("integrated_multimodal_description: [Shot 1] ")
    assert "第 1.5 秒，林夏 (S1) 对着画面里的对象开口，嘴型与台词一致，压着火，清亮的女声：<d>[Chinese] 你怎么才来？</d>" in text
    assert "第 4 秒，周明 (S2) 对着画面里的对象开口，嘴型与台词一致，低沉的男声：<d>[Chinese] 路上堵车了。</d>" in text
    assert FIXED_H3 not in text
    assert "前一句说完后一句才开口，开口的只有林夏 (S1)、周明 (S2)；每个字口齿清楚、正常音量以上；本镜只有这几句话" in text
    assert FIXED_H3 in compile_video_prompt(norm(tmp_path, with_dialect(raw_spec(), "minimax-h3")), "S1")
    en = compile_video_prompt(norm(tmp_path, with_dialect(timed(raw_spec(), 0, 4), "minimax-h3", lang="en")), "S1")
    assert "At the very start, 林夏 (S1) speaks on camera" in en and "At 4 s, 周明 (S2) speaks on camera" in en
    assert "nobody but 林夏 (S1) and 周明 (S2) speaks" in en and "starts within 0.8 s" not in en


def test_seedance_puts_the_second_before_the_dialogue_block(tmp_path):
    spec = norm(tmp_path, with_dialect(timed(raw_spec(), 1.5, 4), "seedance"))
    text = compile_video_prompt(spec, "S1")
    assert '第 1.5 秒起，{林夏用中文说："你怎么才来？"}（压着火，清亮的女声）' in text
    assert '第 4 秒起，{周明用中文说："路上堵车了。"}（低沉的男声）' in text
    assert "每句台词都在写明的那一秒开口，不提前、也不拖到镜尾；前一句说完后一句才开口，开口的只有林夏、周明。" in text
    plain = compile_video_prompt(norm(tmp_path, with_dialect(raw_spec(), "seedance")), "S1")
    assert "写明的那一秒" not in plain and '{林夏用中文说："你怎么才来？"}' in plain and "秒起，{" not in plain
    en = compile_video_prompt(norm(tmp_path, with_dialect(timed(raw_spec(), 1.5, 4), "seedance", lang="en")), "S1")
    assert 'At 1.5 s, {林夏 says in Chinese: "你怎么才来？"}' in en and "Each line begins at its stated second" in en


@pytest.mark.parametrize("dialect", DIALECTS)
def test_handwritten_dialogue_shots_get_one_timing_sentence(tmp_path, dialect):
    """台词手写在 motion 里的镜（dialogue_prompt 不是 auto）：不重写台词段，只补一句开口时间；没写开口秒的句子不列。"""

    spec = norm(tmp_path, with_dialect(timed(raw_spec(), 1.5, None), dialect, mode=""))
    text = compile_video_prompt(spec, "S1")
    assert "开口时间：第 1.5 秒，林夏开口说「你怎么才来？」。每句只说一遍，在写明的那一秒开口，不提前、也不拖到镜尾。" in text
    assert "路上堵车了" not in text and "逐字说" not in text and "<d>" not in text and "用中文说" not in text
    plain = compile_video_prompt(norm(tmp_path, with_dialect(raw_spec(), dialect, mode="")), "S1")
    assert "开口时间" not in plain
    en = compile_video_prompt(norm(tmp_path, with_dialect(timed(raw_spec(), 1.5, 4), dialect, lang="en", mode="")), "S1")
    assert 'Line timing: at 1.5 s, 林夏 starts saying "你怎么才来？"; at 4 s, 周明 starts saying "路上堵车了。". Each line is spoken once' in en


def test_changing_the_second_changes_the_video_request_only(tmp_path):
    a = norm(tmp_path, timed(raw_spec(), 1, 4))
    b = norm(tmp_path, timed(raw_spec(), 1, 5))
    assert video_request_data(a, "S1")["prompt"] != video_request_data(b, "S1")["prompt"]
    assert frame_request_data(a, "S1") == frame_request_data(b, "S1")
    assert video_request_data(a, "S2") == video_request_data(b, "S2")


# ---------------------------------------------------------------------------- 静态检查


def test_no_timing_warnings_without_the_field(tmp_path):
    assert L.check_line_timing(norm(tmp_path, raw_spec())) == []
    assert L.check_line_timing(norm(tmp_path, timed(raw_spec(), 1, 4))) == []   # 6 字 ≈1.33s、6 字 ≈1.33s，都装得下


def test_line_running_past_the_usable_duration(tmp_path):
    raw = timed(raw_spec(), 1, 6.5)   # 第二句 6 字 ≈1.33s，6.5 秒起要说到 7.83 秒；8 秒的镜扣 0.5 秒反应只到 7.5 秒
    warnings = L.check_line_timing(norm(tmp_path, raw))
    assert warnings == [
        "shot S1: 台词第 2 句写的是第 6.5 秒开口，按 4.5 字/秒估要说到第 7.83 秒，超出本镜可用的 7.5 秒（时长 8 秒扣掉末尾反应 0.5 秒）"
        "——把这句的开口秒提前、删词，或给本镜加时长"
    ]
    assert warnings[0] in L.check_all(norm(tmp_path, raw))


def test_two_lines_colliding(tmp_path):
    warnings = L.check_line_timing(norm(tmp_path, timed(raw_spec(), 1, 2)))   # 第一句 1 秒起说到 2.33 秒
    assert warnings == [
        "shot S1: 台词第 2 句写的是第 2 秒开口，上一句按 4.5 字/秒估要说到第 2.33 秒，两句撞在一起"
        "——把这句的开口秒推到第 2.33 秒之后，或把上一句提前、删短"
    ]


def test_lines_outside_the_edit_window(tmp_path):
    raw = timed(raw_spec(), 1, 4)
    raw["shots"][0]["cut_in"] = 2
    warnings = L.check_line_timing(norm(tmp_path, raw))
    assert warnings == ["shot S1: 台词第 1 句写的是第 1 秒开口，本镜的剪辑入点 cut_in 是第 2 秒，这句的开头在成片里被剪掉——把开口秒改到入点之后，或把 cut_in 提前"]

    # 写了入点和片中秒数：出点 = 0.5 + 3 = 3.5 秒，第二句 4 秒才开口，整句在出点之后
    raw = timed(raw_spec(), 1, 4)
    raw["shots"][0].update(cut_in=0.5, use_seconds=3)
    warnings = L.check_line_timing(norm(tmp_path, raw))
    assert warnings == [
        "shot S1: 台词第 2 句写的是第 4 秒开口，本镜片中只用到第 3.5 秒（cut_in 0.5 秒 + use_seconds 3 秒），这句整句落在出点之后、成片里听不到"
        "——把开口秒提前、加大 use_seconds，或让下一镜声明 audio_carry 把这句的声音带过去"
    ]
    # 下一镜声明了 audio_carry：这是有意的 L-cut，不报
    carried = copy.deepcopy(raw)
    carried["shots"][1]["audio_carry"] = True
    assert L.check_line_timing(norm(tmp_path, carried)) == []

    # 没写入点：装配按开口前静音自动掐头（第一句 1 秒开口，留 0.35 秒 → 0.65 秒起），出点 0.65 + 4 = 4.65 秒，第二句说到一半
    raw = timed(raw_spec(), 1, 4)
    raw["shots"][0]["use_seconds"] = 4
    warnings = L.check_line_timing(norm(tmp_path, raw))
    assert warnings == [
        "shot S1: 台词第 2 句写的是第 4 秒开口、按 4.5 字/秒估要说到第 5.33 秒，本镜片中只用到第 4.65 秒（自动掐头后约第 0.65 秒起 + use_seconds 4 秒），"
        "这句说到一半就被出点截断——把开口秒提前、加大 use_seconds，或让下一镜声明 audio_carry 把这句的声音带过去"
    ]


def test_voice_over_overlap_uses_the_declared_window(tmp_path):
    """对白写明 4 秒才开口：0–2 秒的旁白不再被说成「与对白同一时段」（没写开口秒时按开头 0.8 秒算，会报）。"""

    raw = raw_spec(voice_over={"lines": [{"shot": "S1", "at": 0, "zh": "那天晚上很冷。"}]})
    raw["shots"][0]["lines"] = [{"who": "lin", "zh": "你怎么才来？"}]
    assert any("同一时段" in w for w in L.check_voice_over(norm(tmp_path, raw)))
    assert not any("同一时段" in w for w in L.check_voice_over(norm(tmp_path, timed(raw, 4))))


def test_timing_warnings_become_dialogue_cards_and_translate(tmp_path):
    raws = []
    raws.append(timed(raw_spec(), 1, 6.5))
    raws.append(timed(raw_spec(), 1, 2))
    for extra in ({"cut_in": 2}, {"cut_in": 0.5, "use_seconds": 3}, {"use_seconds": 4}, {"cut_in": 0.5, "use_seconds": 4.2}):
        raw = timed(raw_spec(), 1, 4)
        raw["shots"][0].update(extra)
        raws.append(raw)
    warnings = [w for raw in raws for w in L.check_line_timing(norm(tmp_path, raw))]
    assert len(warnings) == 6
    cards = problem_cards(warnings)
    assert {c["kind"] for c in cards} == {"dialogue"} and all(c["scope"] == "shot" and c["target"] == "S1" and c["fix"] for c in cards)
    han = __import__("re").compile(r"[一-鿿]")
    i18n._compiled = None
    for warning, card in zip(warnings, cards):
        for text in (warning, card["impact"], card["fix"]):
            out = i18n.tr(text, "en")
            assert out != text and not han.search(out), (text, out)


# ---------------------------------------------------------------------------- 时长硬门：判据


def long_line(chars: int) -> str:
    return ("他把昨天的事从头到尾又讲了一遍" * 10)[:chars]


def gate_spec(tmp_path, chars: int, dur: int = 5, **extra) -> dict:
    raw = raw_spec(**extra)
    raw["shots"][0].update(dur=dur, lines=[{"who": "lin", "zh": long_line(chars)}])
    return norm(tmp_path, raw)


def test_gate_only_fires_when_the_fast_estimate_exceeds_the_whole_shot(tmp_path):
    """5 秒的镜：17 字起「装不下」告警（窗口 3.7 秒），但硬门要到 23 字（≈5.11 秒 > 5 秒）才拦——比两档告警都保守。"""

    assert P.shot_duration_budget(gate_spec(tmp_path, 14)["shots"][0])["tight"] is True
    assert P.dialogue_gate(gate_spec(tmp_path, 14)) == []
    assert P.shot_duration_budget(gate_spec(tmp_path, 20)["shots"][0])["overflow"] is True
    assert P.dialogue_gate(gate_spec(tmp_path, 20)) == []
    assert P.dialogue_gate(gate_spec(tmp_path, 22)) == []          # 22 字 ≈4.89 秒，贴着也算装得下
    issues = P.dialogue_gate(gate_spec(tmp_path, 23))
    assert len(issues) == 1
    issue = issues[0]
    budget = P.shot_duration_budget(gate_spec(tmp_path, 23)["shots"][0])
    assert issue["needed_seconds"] == budget["speech_seconds"] == 5.11       # 和界面上那行「台词 ≈X 秒」是同一个数
    assert (issue["level"], issue["role"], issue["shots"], issue["shot_id"]) == ("error", "dialogue", ["S1"], "S1")
    assert issue["over_seconds"] == 0.11 and issue["dur"] == 5 and issue["timed"] is False
    assert issue["message"] == ("S1 的台词 23 字按正常语速（4.5 字/秒）从第 0 秒说起也要 5.11 秒，本镜只有 5 秒，超出 0.11 秒"
                                "——生成出来台词会被截掉；拆成两镜、删词，或把本镜时长加到 7 秒以上")


def test_gate_counts_declared_seconds_and_skips_non_chinese_speech(tmp_path):
    # 写明 3 秒才开口：9 字 ≈2 秒，3 + 2 = 5 没超；10 字 ≈2.22 秒就超了
    raw = raw_spec()
    raw["shots"][0].update(dur=5, lines=[{"who": "lin", "zh": long_line(9), "at": 3}])
    assert P.dialogue_gate(norm(tmp_path, raw)) == []
    raw["shots"][0]["lines"][0]["zh"] = long_line(10)
    issue = P.dialogue_gate(norm(tmp_path, raw))[0]
    assert issue["timed"] is True and issue["needed_seconds"] == 5.22 and issue["over_seconds"] == 0.22
    assert issue["message"] == ("S1 的台词按写明的开口秒排下来要说到第 5.22 秒（正常语速 4.5 字/秒），本镜只有 5 秒，超出 0.22 秒"
                                "——生成出来台词会被截掉；把开口秒提前、拆成两镜，或把本镜时长加到 6 秒以上")
    # 英文提示词项目、台词带 en：模型念的是英文，字速表按中文定标，不拦
    raw = raw_spec(prompt_language="en", subtitle={"language": "bilingual"})
    raw["shots"][0].update(dur=5, lines=[{"who": "lin", "zh": long_line(40), "en": "I told you not to come back here again, did I not?"}])
    raw["shots"][1]["lines"] = []
    assert P.dialogue_gate(norm(tmp_path, raw)) == []
    # 中文项目里一句纯英文台词：按 0 秒算，不冤枉
    raw = raw_spec()
    raw["shots"][0].update(dur=5, lines=[{"who": "lin", "zh": "I told you not to come back here again, did I not?"}])
    assert P.dialogue_gate(norm(tmp_path, raw)) == []


def test_gate_messages_translate():
    han = __import__("re").compile(r"[一-鿿]")
    i18n._compiled = None
    samples = [
        "S1 的台词 23 字按正常语速（4.5 字/秒）从第 0 秒说起也要 5.11 秒，本镜只有 5 秒，超出 0.11 秒——生成出来台词会被截掉；拆成两镜、删词，或把本镜时长加到 7 秒以上",
        "S3_B 的台词按写明的开口秒排下来要说到第 5.22 秒（正常语速 4.5 字/秒），本镜只有 5 秒，超出 0.22 秒——生成出来台词会被截掉；把开口秒提前、拆成两镜，或把本镜时长加到 6 秒以上",
        episodes_router.DIALOGUE_GATE_MESSAGE,
    ]
    for text in samples:
        out = i18n.tr(text, "en")
        assert out != text and not han.search(out), (text, out)


# ---------------------------------------------------------------------------- 时长硬门：命令行


def write_project(root: Path, raw: dict) -> Path:
    content = root / "content" / "story_video"
    content.mkdir(parents=True, exist_ok=True)
    path = content / f"{raw['id']}.json"
    path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    return path


def overflowing_raw() -> dict:
    raw = raw_spec()
    raw["shots"][0].update(dur=5, lines=[{"who": "lin", "zh": long_line(30)}])
    return raw


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("STORYSTUDIO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("STORYSTUDIO_SETTINGS", str(tmp_path / "home" / "settings.json"))
    monkeypatch.setenv("STORYSTUDIO_PLUGINS", "off")
    for role in ("TEXT", "IMAGE", "VOICE", "VIDEO"):
        for key in ("ADAPTER", "BASE_URL", "API_KEY", "MODEL", "VOICE"):
            monkeypatch.delenv(f"STORYSTUDIO_{role}_{key}", raising=False)
    return tmp_path


def test_cli_prepare_blocks_with_exit_code_3_and_can_be_confirmed(home, capsys):
    write_project(home, overflowing_raw())
    snapshot = home / "output" / "story_video" / "DLG-T" / "manifests" / "episode.snapshot.json"
    assert storyvideo_cli.main(["prepare", "DLG-T", "--project-root", str(home)]) == 3
    err = capsys.readouterr().err
    assert "台词时长检查没通过，1 镜的台词确定装不下本镜时长，没有开始制作" in err
    assert "S1 的台词 30 字" in err and "超出 1.67 秒" in err and "--confirm-dialogue-overflow" in err
    assert not snapshot.exists()                                   # 拦下 = 什么都没冻结
    assert storyvideo_cli.main(["prepare", "DLG-T", "--project-root", str(home), "--confirm-dialogue-overflow"]) == 0
    assert snapshot.is_file()
    capsys.readouterr()
    # 已经冻结的项目再 prepare：不带参数也不拦
    assert storyvideo_cli.main(["prepare", "DLG-T", "--project-root", str(home)]) == 0


def test_runner_gate_is_opt_in_and_passes_fitting_dialogue(home):
    write_project(home, overflowing_raw())
    with StoryVideoRunner(str(home)) as runner:
        with pytest.raises(StoryVideoBlocked, match="台词时长检查没通过"):
            runner.prepare("DLG-T", dialogue_gate=True)
        runner.prepare("DLG-T")                                    # 内部调用（run / 新版本）默认不开这道门
    fitting = raw_spec(id="DLG-OK", output_root="output/story_video/DLG-OK")
    write_project(home, fitting)
    with StoryVideoRunner(str(home)) as runner:
        runner.prepare("DLG-OK", dialogue_gate=True)


# ---------------------------------------------------------------------------- 时长硬门：接口


@pytest.fixture
def project(home, monkeypatch):
    content_dir = home / "content" / "story_video"
    content_dir.mkdir(parents=True)
    for module in (deps, episodes_router, post_router, project_router):
        monkeypatch.setattr(module, "PROJECT_ROOT", home)
    monkeypatch.setattr(deps, "STORYVIDEO_DIR", content_dir)
    monkeypatch.setattr(episodes_router, "STORYVIDEO_DIR", content_dir)
    return home


def test_prepare_endpoint_blocks_names_the_shots_and_force_passes(project):
    write_project(project, overflowing_raw())
    check = client.get("/api/episodes/storyvideo/DLG-T/capability-check").json()
    assert check["errors"] == 0                                    # 能力检查那张清单不受影响
    assert check["dialogue"]["errors"] == 1 and check["dialogue"]["issues"][0]["shots"] == ["S1"]
    assert all(i.get("role") != "dialogue" for i in check["issues"])

    res = client.post("/api/episodes/storyvideo/DLG-T/prepare")
    assert res.status_code == 409
    detail = res.json()["detail"]
    assert detail["message"] == episodes_router.DIALOGUE_GATE_MESSAGE
    issue = detail["check"]["dialogue"]["issues"][0]
    assert issue["shot_id"] == "S1" and issue["over_seconds"] == 1.67 and "拆成两镜" in issue["message"]
    assert not deps.is_locked(str(project / "output" / "story_video" / "DLG-T"))

    en = client.post("/api/episodes/storyvideo/DLG-T/prepare", headers={"X-StoryStudio-Lang": "en"}).json()["detail"]
    assert en["message"].startswith("Some shots' lines definitely cannot fit")
    assert en["check"]["dialogue"]["issues"][0]["message"].startswith("S1: its 30 characters of dialogue need 6.67s")

    assert client.post("/api/episodes/storyvideo/DLG-T/prepare?force=true").status_code == 200
    assert deps.is_locked(str(project / "output" / "story_video" / "DLG-T"))
    # 已经开始制作：清单为空，再点也不拦
    assert client.get("/api/episodes/storyvideo/DLG-T/capability-check").json()["dialogue"] == {"errors": 0, "issues": []}
    assert client.post("/api/episodes/storyvideo/DLG-T/prepare").status_code == 200


def test_prepare_endpoint_passes_when_dialogue_fits(project):
    write_project(project, raw_spec())
    assert client.get("/api/episodes/storyvideo/DLG-T/capability-check").json()["dialogue"] == {"errors": 0, "issues": []}
    assert client.post("/api/episodes/storyvideo/DLG-T/prepare").status_code == 200


def test_estimate_names_only_the_pending_overflowing_shots(project):
    raw = overflowing_raw()
    write_project(project, raw)
    spec = load_spec("DLG-T", project_root=project)
    plain = generate.estimate_plan(load_spec(write_project(project, raw_spec(id="DLG-P", output_root="output/story_video/DLG-P")),
                                             project_root=project), through="videos", only=None)
    assert plain["dialogue_overflow"] == []
    est = generate.estimate_plan(spec, through="videos", only=None)
    assert [o["shot_id"] for o in est["dialogue_overflow"]] == ["S1"]
    assert est["dialogue_overflow"][0]["over_seconds"] == 1.67 and "S1 的台词 30 字" in est["dialogue_overflow"][0]["message"]
    assert generate.estimate_plan(spec, through="frames", only=None)["dialogue_overflow"][0]["shot_id"] == "S1"
    assert generate.estimate_plan(spec, through="videos", only=["S2"])["dialogue_overflow"] == []
    # 点名不进 plan_token：同一批待生成的镜，令牌只看镜号和模型
    fitting = copy.deepcopy(raw)
    fitting["shots"][0]["lines"] = [{"who": "lin", "zh": "好。"}]
    write_project(project, fitting)
    assert generate.estimate_plan(load_spec("DLG-T", project_root=project), through="videos", only=None)["plan_token"] == est["plan_token"]
    # 这一镜的视频已经有了：不在这一批里，也就不点名
    write_project(project, raw)
    video = project / "output" / "story_video" / "DLG-T" / "02_video"
    video.mkdir(parents=True)
    (video / "S1.mp4").write_bytes(b"x")
    assert generate.estimate_plan(load_spec("DLG-T", project_root=project), through="videos", only=None)["dialogue_overflow"] == []
    route = client.get("/api/episodes/storyvideo/DLG-T/generate-estimate?through=frames").json()
    assert [o["shot_id"] for o in route["dialogue_overflow"]] == ["S1"]


# ---------------------------------------------------------------------------- 编辑器与制作中修改


def test_shot_edit_sets_keeps_and_clears_the_second(project):
    write_project(project, raw_spec())
    lines = [{"who": "lin", "zh": "你怎么才来？", "tone": "压着火", "at": 1.5}, {"who": "zhou", "zh": "路上堵车了。", "at": "4"}]
    res = client.put("/api/episodes/storyvideo/DLG-T/shots/S1", json={"lines": lines})
    assert res.status_code == 200, res.text
    shot = res.json()["shot"]
    assert [l["at"] for l in shot["lines"]] == [1.5, 4.0]
    assert "第 1.5 秒起，林夏用普通话逐字说" in shot["video_prompt"]
    saved = json.loads((project / "content" / "story_video" / "DLG-T.json").read_text(encoding="utf-8"))
    assert [l.get("at") for l in saved["shots"][0]["lines"]] == [1.5, 4.0]
    # 不带 at 键 = 没动；null / 空串 = 清掉
    res = client.put("/api/episodes/storyvideo/DLG-T/shots/S1", json={"lines": [{"who": "lin", "zh": "你怎么才来？"}, {"who": "zhou", "zh": "路上堵车了。", "at": None}]})
    assert [l["at"] for l in res.json()["shot"]["lines"]] == [1.5, None]
    res = client.put("/api/episodes/storyvideo/DLG-T/shots/S1", json={"lines": [{"who": "lin", "zh": "你怎么才来？", "at": ""}, {"who": "zhou", "zh": "路上堵车了。"}]})
    assert [l["at"] for l in res.json()["shot"]["lines"]] == [None, None]
    saved = json.loads((project / "content" / "story_video" / "DLG-T.json").read_text(encoding="utf-8"))
    assert all("at" not in l for l in saved["shots"][0]["lines"])
    assert "0.8 秒内开口" in res.json()["shot"]["video_prompt"]
    # 越界：400，不写盘
    res = client.put("/api/episodes/storyvideo/DLG-T/shots/S1", json={"lines": [{"who": "lin", "zh": "你怎么才来？", "at": 8}, {"who": "zhou", "zh": "路上堵车了。"}]})
    assert res.status_code == 400 and "lines[0].at" in res.json()["detail"]


def test_revise_sees_a_timing_change_as_a_video_only_change(project):
    """制作中改开口秒：走 revise，只有这一镜的视频要重出，首帧和别的镜都能复用。"""

    write_project(project, timed(raw_spec(), 1, 4))
    with StoryVideoRunner(str(project)) as runner:
        runner.prepare("DLG-T")
    lines = [{"who": "lin", "zh": "你怎么才来？", "tone": "压着火", "at": 1}, {"who": "zhou", "zh": "路上堵车了。", "at": 5}]
    result = R.preview("DLG-T", {"kind": "shot_edit", "shot_id": "S1", "lines": lines})
    assert result["locked"] is True
    assert result["affected_videos"] == ["S1"] and result["affected_frames"] == []
    assert result["reasons"]["S1"] == "视频请求变了：prompt"
    same = R.preview("DLG-T", {"kind": "shot_edit", "shot_id": "S1", "lines": [dict(l, at=a) for l, a in zip(lines, (1, 4))]})
    assert same["affected_videos"] == [] and same["affected_frames"] == []
    # 清掉开口秒也是一次视频改动（回到固定的「开头 0.8 秒内开口」）
    cleared = R.preview("DLG-T", {"kind": "shot_edit", "shot_id": "S1", "lines": [dict(l, at=None) for l in lines]})
    assert cleared["affected_videos"] == ["S1"]


# ---------------------------------------------------------------------------- 起草：模型写的开口秒不收


def test_model_drafted_timing_is_dropped():
    draft = {"cast": {"lin": {"name": "林夏", "block": "黑发。"}},
             "shots": [{"id": "S1", "dur": 5, "cast": ["lin"], "shot": "近景", "art": "a", "motion": "m",
                        "lines": [{"who": "lin", "zh": "你怎么才来？", "at": 2.5}]}]}
    spec = scriptgen.assemble_spec("DLG-D", draft, camera_profile="", prompt_language="zh")
    assert spec["shots"][0]["lines"] == [{"who": "lin", "zh": "你怎么才来？"}]
    assert '"at"' not in json.dumps(scriptgen.DRAFT_JSON_SCHEMA) and '"at"' not in json.dumps(scriptgen.SHOT_JSON_SCHEMA)
