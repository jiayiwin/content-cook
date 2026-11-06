"""镜头语言 lint（2026-11-06，对照专业分镜表）：连续同景别、连续平视正面、连续全是人在说话、机位不动没写 mover、
静态镜占比；以及 preview 里撤掉单镜「台词只占 X%」、换成整集「几乎每镜都在说话」。每条一个坏例子触发 + 好例子不报。"""

from __future__ import annotations

from storyvideo import lint as L
from storyvideo.preview import check_duration_budget
from webui.problems import problem_card


def _shot(sid, **fields):
    base = {"id": sid, "dur": 5, "cast": ["lin"], "shot": "中景，平视", "art": "林小满", "motion": "她抬头"}
    base.update(fields)
    return base


def _spec(shots):
    return {"cast": {"lin": {"name": "林小满", "block": "黑发。"}}, "shots": shots}


def _line(text="你把钱还我。"):
    return [{"who": "lin", "zh": text}]


# ---------------------------------------------------------------------------- ① 连续同景别


def test_same_size_run_reports_once_at_third_shot():
    spec = _spec([_shot("S1", size="中景"), _shot("S2", size="中景"), _shot("S3", size="中景"), _shot("S4", size="中景")])
    msgs = [m for m in L.check_shot_language(spec) if "景别都是" in m]
    assert msgs == ["shot S3: 连续 3 镜景别都是「中景」（S1→S3）——换景别：全景、半身、脸部特写换着来，或把其中一镜改成插镜"]
    assert problem_card(msgs[0])["kind"] == "camera"
    # 没写 size 时从 shot 散文里抓；中间换一镜就不报
    spec = _spec([_shot("S1", shot="中景，平视"), _shot("S2", shot="中景，俯拍"), _shot("S3", shot="中景，过肩")])
    assert any("景别都是「中景」" in m for m in L.check_shot_language(spec))
    spec["shots"][1]["shot"] = "特写，俯拍"
    assert not any("景别都是" in m for m in L.check_shot_language(spec))


# ---------------------------------------------------------------------------- ② 连续平视正面


def test_flat_frontal_run():
    spec = _spec([_shot("S1", shot="中景，平视，正面"), _shot("S2", size="近景", angle="平视正面"), _shot("S3", shot="特写，平视，正面")])
    msgs = [m for m in L.check_shot_language(spec) if "平视正面" in m]
    assert msgs == ["shot S3: 连续 3 镜都是平视正面（S1→S3）——全片平视正面最多两镜；改成俯拍、仰拍、过肩、从背后或透过前景拍"]
    spec["shots"][1]["angle"] = "过肩"
    assert not any("平视正面" in m for m in L.check_shot_language(spec))
    # 英文
    spec = _spec([_shot(s, shot="medium shot, eye level, frontal") for s in ("S1", "S2", "S3")])
    assert any("平视正面" in m for m in L.check_shot_language(spec))


# ---------------------------------------------------------------------------- ③ 连续全是人在说话


def test_talking_run_needs_a_silent_shot():
    shots = [_shot(f"S{i}", size="近景" if i % 2 else "中景", lines=_line()) for i in range(1, 6)]
    msgs = [m for m in L.check_shot_language(_spec(shots)) if "人在说话" in m]
    assert msgs == ["shot S4: 连续 4 镜都是人在说话（S1→S4）——中间插一镜反应 / 细节 / 空镜，或把一句台词压到下一镜画面上（audio_carry）"]
    assert problem_card(msgs[0])["kind"] == "dialogue"
    # 中间一镜无台词就断了；旁白镜不算「人在说话」
    shots[2].pop("lines")
    assert not any("人在说话" in m for m in L.check_shot_language(_spec(shots)))
    shots[2]["lines"] = _line("那年冬天特别冷。")
    shots[2]["speech_mode"] = "narration"
    assert not any("人在说话" in m for m in L.check_shot_language(_spec(shots)))


# ---------------------------------------------------------------------------- ④⑤ 机位不动没写 mover / 静态占比（只对写了分镜字段的 spec）


def test_static_shot_without_mover_only_for_storyboard_aware_specs():
    old = _spec([_shot("S1"), _shot("S2", size=None), _shot("S3")])
    for shot in old["shots"]:
        shot.pop("size", None)
    assert not any("mover" in m for m in L.check_shot_language(old))
    new = _spec([_shot("S1", size="中景", mover="她起身走出画"), _shot("S2", size="近景"), _shot("S3", size="特写", camera_move="push")])
    msgs = [m for m in L.check_shot_language(new) if "mover" in m]
    assert msgs == ["shot S2: 机位不动，也没写 mover——画面里得有东西在动：人物进出画、焦点、光线、镜前飘过的东西；一样都写不出就是这镜没想好"]
    assert problem_card(msgs[0])["kind"] == "camera"


def test_static_ratio_over_half_reports_once_for_the_episode():
    shots = [_shot(f"S{i}", size="中景" if i % 2 else "近景") for i in range(1, 7)]
    shots[0]["mover"] = "她起身"
    shots[1]["camera_move"] = "push"
    msgs = [m for m in L.check_shot_language(_spec(shots)) if m.startswith("全集")]
    assert msgs == ["全集：6 镜里 4 镜机位不动也没写 mover（67%）——大多数镜要有人或东西进画出画；人不走的镜让别的东西动"]
    shots[2]["mover"] = "窗帘动"
    assert not any(m.startswith("全集") for m in L.check_shot_language(_spec(shots)))
    # 五镜以下不判占比
    assert not any(m.startswith("全集") for m in L.check_shot_language(_spec(shots[:5])))


def test_check_all_includes_shot_language():
    spec = _spec([_shot("S1", size="中景"), _shot("S2", size="中景"), _shot("S3", size="中景")])
    assert any("景别都是「中景」" in m for m in L.check_all(spec))


# ---------------------------------------------------------------------------- preview：撤单镜「台词只占」，换整集「几乎每镜都在说话」


def test_preview_no_longer_nags_single_silent_shots():
    spec = _spec([_shot("S1", dur=8, lines=_line("嗯，好。")), _shot("S2", dur=6)])
    msgs = check_duration_budget(spec)
    assert not any("台词只占" in m for m in msgs)
    assert not any("漏写台词" in m for m in msgs)


def test_preview_flags_an_episode_where_almost_every_shot_talks():
    shots = [_shot(f"S{i}", dur=6, lines=_line("这钱我不能收，你拿回去。")) for i in range(1, 9)]
    shots[7].pop("lines")
    msgs = [m for m in check_duration_budget(_spec(shots)) if "都有人在说话" in m]
    assert msgs == ["全集：8 镜里 7 镜都有人在说话（88%），几乎没有无台词的反应镜 / 细节镜 / 空镜——一句重话之后给听的人一镜反应，关键道具给一镜细节；无台词镜生成 4–6 秒、片中只用 1–3 秒。"]
    assert problem_card(msgs[0])["kind"] == "dialogue"
    # 旁白镜不算在说话；关掉容差就不判；六镜以下不判
    shots[6]["speech_mode"] = "narration"
    assert not any("都有人在说话" in m for m in check_duration_budget(_spec(shots)))
    shots[6].pop("speech_mode")
    assert not any("都有人在说话" in m for m in check_duration_budget(_spec(shots), slack_tolerance=None))
    assert not any("都有人在说话" in m for m in check_duration_budget(_spec(shots[:5])))
