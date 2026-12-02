"""识别引擎在无人声片段上的「幻听」套话不算多余语音：那一类会被自动记成重拍，重拍要花钱。"""

from __future__ import annotations

import pytest

from storyvideo.asr_qc import failed_shot_ids, is_hallucinated_credit, judge


@pytest.mark.parametrize("heard", [
    "字幕by索兰娅",
    "字幕 by 索兰娅",
    "字幕由Amara.org社区提供",
    "字幕志愿者 李宗盛",
    "中文字幕志愿者 杨栋梁",
    "请不吝点赞 订阅 转发 打赏支持明镜与点点栏目",
    "谢谢观看",
    "感谢大家的收看。",
    "Thanks for watching!",
    "Thank you so much for watching.",
    "Subtitles by the Amara.org community",
    "优优独播剧场——YoYo Television Series Exclusive",
])
def test_whole_transcript_that_is_a_stock_credit_is_not_stray_speech(heard):
    assert is_hallucinated_credit(heard)
    result = judge("", heard)
    assert result["status"] == "no_lines"
    assert result["hallucination"] is True
    assert result["heard"] == heard   # 听到的原文留着给人看


@pytest.mark.parametrize("heard", [
    "这是谁的包",
    "谢谢观看，下次再见，我们明天继续说这件事",
    "他说字幕做好了没有你去催一下那个负责后期的同事",
    "谢谢你",
    "好的好的",
])
def test_real_speech_in_a_shot_without_lines_is_still_stray(heard):
    assert not is_hallucinated_credit(heard)
    result = judge("", heard)
    assert result["status"] == "stray"
    assert "hallucination" not in result


def test_shots_with_lines_are_judged_as_before():
    # 有台词的镜不走这条豁免：念成了套话照样是没念对
    result = judge("我要五彩斑斓的黑。", "谢谢观看")
    assert result["status"] == "fail" and "hallucination" not in result
    assert judge("谢谢观看", "谢谢观看")["status"] == "pass"


def test_empty_and_short_noise_are_unchanged():
    assert judge("", "")["status"] == "no_lines"
    assert judge("", "嗯")["status"] == "no_lines"
    assert not is_hallucinated_credit("")


def test_hallucinated_rows_are_not_recorded_as_retakes():
    report = {"rows": [{"shot_id": "S1", **judge("", "字幕by索兰娅")}, {"shot_id": "S2", **judge("", "这是谁的包")}]}
    assert failed_shot_ids(report) == ["S2"]


def test_hallucinated_rows_carry_no_speech_times(tmp_path, monkeypatch):
    """跑整份识别时，幻听的那一镜不记开口 / 收口。"""

    from storyvideo import asr_qc

    root = tmp_path / "out"
    (root / "02_video").mkdir(parents=True)
    (root / "02_video" / "S1.mp4").write_bytes(b"x")
    spec = {"id": "EP", "output_root": str(root), "shots": [{"id": "S1", "dur": 4, "lines": []}]}
    heard = asr_qc.Transcript("字幕by索兰娅")
    heard.segments = [{"start": 0.0, "end": 0.6, "text": "字幕by索兰娅", "words": []}]
    heard.duration = 4.0
    report = asr_qc.run_asr_qc(spec, transcribe=lambda path: heard)
    row = report["rows"][0]
    assert row["status"] == "no_lines" and row["hallucination"] is True
    assert row["speech_start"] is None and row["speech_end"] is None
