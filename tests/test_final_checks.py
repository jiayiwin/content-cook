"""成片自动验收（storyvideo.final_checks）：每个检查项一对正 / 反例，登记表的「没跑不算通过」，结果清单与过时判定。

媒体全部用 ffmpeg 的 lavfi 现场合成（180×320、24 帧、几秒钟），不往仓库里放任何二进制文件；没有 ffmpeg / ffprobe 时
整组跳过（同 tests/test_post_compose_segmented.py 的约定）。聚合、清单、问题卡这些不碰媒体的逻辑用手工拼的结果测。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from storyvideo import final_checks as fc
from storyvideo.assembly import AssemblyResult
from storyvideo.cli import main as cli_main
from tests.test_storyvideo_runtime import FakeProvider, fake_media, write_episode  # noqa: F401 - fixture re-export

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")
needs_ffmpeg = pytest.mark.skipif(not (FFMPEG and FFPROBE), reason="needs ffmpeg + ffprobe on PATH")
FONT = Path("C:/Windows/Fonts/msyh.ttc")
needs_font = pytest.mark.skipif(not FONT.is_file(), reason="needs a CJK font (msyh.ttc)")

SIZE = "size=180x320:rate=24"
STEREO = "aformat=sample_rates=48000:channel_layouts=stereo"


def moving(seconds: float) -> str:
    return f"testsrc2={SIZE}:duration={seconds}"


def color(name: str, seconds: float) -> str:
    return f"color=c={name}:{SIZE}:duration={seconds}"


def frozen(seconds: float) -> str:
    """一帧画面定格这么多秒。"""

    return f"testsrc2={SIZE}:duration=0.1,tpad=stop_mode=clone:stop_duration={seconds - 0.1}"


def tone(seconds: float, volume: float = 1.94) -> str:
    """440 Hz 正弦；volume=1.94 时整体响度约 -16 LUFS（成片的归一目标）。"""

    return f"sine=frequency=440:sample_rate=48000:duration={seconds},volume={volume},{STEREO}"


def quiet(seconds: float) -> str:
    return f"anullsrc=r=48000:cl=stereo:d={seconds}"


def chain(parts: list[str], *, audio: bool = False) -> str:
    """几段首尾相接成一路 lavfi 源。"""

    if len(parts) == 1:
        return parts[0]
    labels = "".join(f"[p{i}]" for i in range(len(parts)))
    kind = "v=0:a=1" if audio else "v=1:a=0"
    return ";".join(f"{part}[p{i}]" for i, part in enumerate(parts)) + f";{labels}concat=n={len(parts)}:{kind}"


def render(path: Path, video: str, audio: str | None, *extra: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [FFMPEG, "-y", "-loglevel", "error", "-f", "lavfi", "-i", video]
    if audio is not None:
        cmd += ["-f", "lavfi", "-i", audio, "-c:a", "aac", "-ar", "48000", "-ac", "2"]
    cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-r", "24", *extra, str(path)]
    subprocess.run(cmd, check=True)
    return path


RECIPES = {
    # 名字 → (画面, 声音)。good：6 秒会动的画面 + 响度正常的声音，是各项的正例
    "good": (moving(6), tone(6)),
    "black_mid": (chain([moving(2), color("black", 2.5), moving(2)]), tone(6.5)),
    "black_blip": (chain([moving(2), color("black", 1.0), moving(2)]), tone(5)),
    "solid_mid": (chain([moving(2), color("0x1E3A5F", 1.6), moving(2)]), tone(5.6)),
    "frozen_mid": (chain([moving(2), frozen(4), moving(1)]), tone(7)),
    "frozen_short": (chain([moving(2), frozen(1.6), moving(2)]), tone(5.6)),
    "silent_mid": (moving(10), chain([tone(3), quiet(4), tone(3)], audio=True)),
    "silent_long": (moving(13), chain([tone(2), quiet(9), tone(2)], audio=True)),
    "mute": (moving(4), quiet(4)),
    "whisper": (moving(4), tone(4, 0.02)),
    "loud": (moving(4), tone(4, 4)),
    "clipped": (moving(4), tone(4, 40)),
    "audio_long": (moving(4), tone(5.5)),
    "no_audio": (moving(3), None),
}


@pytest.fixture(scope="module")
def clip(tmp_path_factory):
    """按名字现做一段测试片（同一个模块里只做一次）。"""

    root = tmp_path_factory.mktemp("final-check-clips")
    made: dict[str, Path] = {}

    def get(name: str) -> Path:
        if name not in made:
            video, audio = RECIPES[name]
            made[name] = render(root / f"{name}.mp4", video, audio)
        return made[name]

    return get


def expect(**overrides) -> fc.Expectation:
    values = {"kind": "final", "width": 180, "height": 320, "fps": 24.0}
    values.update(overrides)
    return fc.Expectation(**values)


def shots(*rows: tuple[str, str, float, float]) -> tuple[dict, ...]:
    return tuple({"kind": kind, "id": item_id, "start": start, "duration": duration} for kind, item_id, start, duration in rows)


def one(check_id: str, film: Path, e: fc.Expectation, **measure_kwargs) -> dict:
    """量一遍、只跑登记表里的一项。"""

    m = fc.measure(film, **measure_kwargs)
    return fc.evaluate(m, e, only=[check_id])[0]


# ---------------------------------------------------------------------------- 逐项：正例 / 反例（真 ffmpeg）


@needs_ffmpeg
def test_decode_passes_on_a_sound_file_and_fails_on_a_corrupted_one(clip, tmp_path):
    good = one("decode", clip("good"), expect())
    assert good["status"] == "pass" and good["measured"]["frames"] == 144, good

    data = bytearray(clip("good").read_bytes())
    middle = len(data) // 2
    data[middle:middle + 4000] = bytes((i * 7) % 256 for i in range(4000))
    broken = tmp_path / "broken.mp4"
    broken.write_bytes(bytes(data))
    bad = one("decode", broken, expect())
    assert bad["status"] == "fail" and bad["measured"]["errors"] > 0, bad
    assert bad["hint"] and str(tmp_path) not in json.dumps(bad, ensure_ascii=False)     # 本机路径不进结果


@needs_ffmpeg
def test_a_truncated_file_fails_decode_and_everything_else_is_not_run(clip, tmp_path):
    cut = tmp_path / "cut.mp4"
    cut.write_bytes(clip("good").read_bytes()[: clip("good").stat().st_size * 2 // 3])
    rows = {row["id"]: row for row in fc.evaluate(fc.measure(cut), expect())}
    assert rows["decode"]["status"] == "fail"
    assert rows["spec"]["status"] == rows["black"]["status"] == rows["loudness"]["status"] == "skipped"
    assert fc.summarize(list(rows.values()))[0] == "fail"


@needs_ffmpeg
def test_spec_matches_delivery_or_names_what_differs(clip, tmp_path):
    assert one("spec", clip("good"), expect())["status"] == "pass"

    wrong = one("spec", clip("good"), expect(width=1080, height=1920, fps=30.0))
    assert wrong["status"] == "fail"
    assert any("180×320" in note and "1080×1920" in note for note in wrong["notes"])
    assert any("帧率" in note for note in wrong["notes"])

    silent_picture = one("spec", clip("no_audio"), expect())
    assert silent_picture["status"] == "fail" and "没有音轨" in silent_picture["notes"]

    odd = render(tmp_path / "odd.mp4", moving(2), "sine=frequency=440:sample_rate=44100:duration=2", "-ar", "44100", "-ac", "1")
    assert one("spec", odd, expect())["status"] == "warn"          # 规格对、编码口径不是流水线的：只提醒


@needs_ffmpeg
def test_duration_is_checked_against_the_recorded_timeline(clip):
    film = clip("good")                                            # 画面 6.0 秒
    timeline = shots(("shot", "S1", 0.0, 3.0), ("shot", "S2", 3.0, 3.0))
    ok = one("duration", film, expect(duration=6.0, timeline=timeline, spec_shot_ids=("S1", "S2")))
    assert ok["status"] == "pass" and abs(ok["measured"]["difference_seconds"]) < 0.1

    slightly = one("duration", film, expect(duration=6.6, timeline=timeline, spec_shot_ids=("S1", "S2")))
    assert slightly["status"] == "warn"

    short = one("duration", film, expect(duration=9.0, timeline=timeline, spec_shot_ids=("S1", "S2")))
    assert short["status"] == "fail" and "少了 3.00 秒" in short["notes"][0]

    reordered = one("duration", film, expect(duration=6.0, timeline=timeline, spec_shot_ids=("S2", "S1", "S3")))
    assert reordered["status"] == "fail" and "镜序" in reordered["notes"][0]

    unknown = one("duration", film, expect(timeline_missing="这份装配版没有时间线记录"))
    assert unknown["status"] == "skipped" and unknown["message"] == "这份装配版没有时间线记录"


def test_duration_tolerance_grows_with_the_number_of_timeline_items():
    few = expect(timeline=shots(*[("shot", f"S{i}", i * 3.0, 3.0) for i in range(3)]))
    many = expect(timeline=shots(*[("shot", f"S{i}", i * 3.0, 3.0) for i in range(60)]))
    assert fc.duration_tolerance(few) == fc.DURATION_PASS_SECONDS
    assert fc.duration_tolerance(many) == pytest.approx(60 * 0.5 / 24)


@needs_ffmpeg
def test_av_sync_compares_the_two_streams(clip):
    assert one("av_sync", clip("good"), expect())["status"] == "pass"
    bad = one("av_sync", clip("audio_long"), expect())             # 画面 4 秒，声音 5.5 秒
    assert bad["status"] == "fail" and "只有声音没有画面" in bad["notes"][0]
    assert one("av_sync", clip("no_audio"), expect())["status"] == "skipped"


@needs_ffmpeg
def test_loudness_near_target_passes_and_silence_or_clipping_fails(clip):
    ok = one("loudness", clip("good"), expect())
    assert ok["status"] == "pass" and abs(ok["measured"]["integrated_lufs"] - fc.LOUDNESS_TARGET_LUFS) < 1.5, ok

    assert one("loudness", clip("mute"), expect())["status"] == "fail"          # 数字静音
    whisper = one("loudness", clip("whisper"), expect())                        # 归一目标以下 40 dB
    assert whisper["status"] == "fail" and whisper["message"] == "成片几乎没有声音"
    loud = one("loudness", clip("loud"), expect())                              # 约 -10 LUFS：偏大声，只提醒
    assert loud["status"] == "warn" and "偏大声" in loud["notes"][0]
    clipped = one("loudness", clip("clipped"), expect())
    assert clipped["status"] == "fail" and any("削顶" in note for note in clipped["notes"])
    assert one("loudness", clip("no_audio"), expect())["status"] == "skipped"


@needs_ffmpeg
def test_silence_outside_declared_windows_is_reported(clip):
    assert one("silence", clip("good"), expect())["status"] == "pass"

    undeclared = one("silence", clip("silent_mid"), expect())      # 3–7 秒没声
    assert undeclared["status"] == "warn" and undeclared["measured"]["segments"][0][0] == pytest.approx(3.0, abs=0.1)

    declared = one("silence", clip("silent_mid"), expect(silence=((2.9, 7.1),)))
    assert declared["status"] == "pass", declared                   # spec 声明过的静音区间不算

    on_a_card = one("silence", clip("silent_mid"), expect(duration=10.0, timeline=shots(
        ("shot", "S1", 0.0, 3.0), ("ui", "C1", 3.0, 4.0), ("shot", "S2", 7.0, 3.0))))
    assert on_a_card["status"] == "pass", on_a_card                 # 插卡时段本来就是静音轨

    long_gap = one("silence", clip("silent_long"), expect())       # 9 秒没声：等于一整镜没声
    assert long_gap["status"] == "fail" and "9.0 秒" in long_gap["message"]


@needs_ffmpeg
def test_black_outside_cards_is_reported_and_cards_are_excused(clip):
    assert one("black", clip("good"), expect())["status"] == "pass"

    bad = one("black", clip("black_mid"), expect())                # 2.0–4.5 秒黑场
    assert bad["status"] == "fail" and "2.5 秒黑场" in bad["notes"][0]

    card = one("black", clip("black_mid"), expect(duration=6.5, timeline=shots(
        ("shot", "S1", 0.0, 2.0), ("ui", "C1", 2.0, 2.5), ("shot", "S2", 4.5, 2.0))))
    assert card["status"] == "pass", card                           # 这段黑是一张插卡

    blip = one("black", clip("black_blip"), expect(duration=5.0, timeline=shots(("shot", "S1", 0.0, 2.5), ("shot", "S2", 2.5, 2.5))))
    assert blip["status"] == "warn" and "（镜 S1 到 S2）" in blip["notes"][0]


@needs_ffmpeg
def test_black_without_a_timeline_is_only_a_reminder_when_the_spec_has_inserts(clip):
    blind = one("black", clip("black_mid"), expect(kind="post", has_inserts=True))
    assert blind["status"] == "warn" and any("分不出哪些时段是插卡" in note for note in blind["notes"])


@needs_ffmpeg
def test_solid_colour_is_a_reminder_and_cards_are_excused(clip):
    assert one("solid", clip("good"), expect())["status"] == "pass"
    bad = one("solid", clip("solid_mid"), expect())
    assert bad["status"] == "warn" and "整屏一个颜色" in bad["notes"][0]
    card = one("solid", clip("solid_mid"), expect(duration=5.6, timeline=shots(
        ("shot", "S1", 0.0, 2.0), ("ui", "C1", 2.0, 1.6), ("shot", "S2", 3.6, 2.0))))
    assert card["status"] == "pass", card
    # 黑场由「黑场」那一项报，这里不重复报
    assert one("solid", clip("black_mid"), expect())["status"] == "pass"


@needs_ffmpeg
def test_freeze_is_only_a_reminder_and_names_a_freeze_across_a_cut(clip):
    assert one("freeze", clip("good"), expect())["status"] == "pass"

    long_still = one("freeze", clip("frozen_mid"), expect())       # 2–6 秒完全不动
    assert long_still["status"] == "warn" and "完全不动" in long_still["notes"][0]

    # 1.6 秒不动：在一镜中间算正常（静态镜头）；正好压在两镜的切点上就点名
    inside = one("freeze", clip("frozen_short"), expect(duration=5.6, timeline=shots(("shot", "S1", 0.0, 5.6))))
    assert inside["status"] == "pass", inside
    across = one("freeze", clip("frozen_short"), expect(duration=5.6, timeline=shots(("shot", "S1", 0.0, 2.8), ("shot", "S2", 2.8, 2.8))))
    assert across["status"] == "warn" and "跨过了镜 S1 到镜 S2 的切点" in across["notes"][0]

    card = one("freeze", clip("frozen_mid"), expect(duration=7.0, timeline=shots(
        ("shot", "S1", 0.0, 2.0), ("ui", "C1", 2.0, 4.0), ("shot", "S2", 6.0, 1.0))))
    assert card["status"] == "pass", card                           # 不动的那段是一张插卡


@needs_ffmpeg
def test_fresh_flags_shots_regenerated_after_the_film(clip, tmp_path):
    film = tmp_path / "EP_final.mp4"
    shutil.copyfile(clip("good"), film)
    videos = tmp_path / "02_video"
    videos.mkdir()
    stamp = film.stat().st_mtime
    for shot_id in ("S1", "S2"):
        (videos / f"{shot_id}.mp4").write_bytes(b"x")
        os.utime(videos / f"{shot_id}.mp4", (stamp - 60, stamp - 60))
    e = expect(spec_shot_ids=("S1", "S2"), video_dir=videos)
    assert one("fresh", film, e)["status"] == "pass"

    os.utime(videos / "S2.mp4", (stamp + 60, stamp + 60))           # 成片合成之后 S2 又重出过
    stale = one("fresh", film, e)
    assert stale["status"] == "warn" and "S2" in stale["notes"][0] and "S1" not in stale["notes"][0]

    assert one("fresh", film, expect(spec_shot_ids=("S1",), video_dir=tmp_path / "nowhere"))["status"] == "skipped"


# ---------------------------------------------------------------------------- 登记表：没跑不算通过


@needs_ffmpeg
def test_a_check_whose_filter_is_missing_is_not_run_and_the_verdict_is_incomplete(clip):
    m = fc.measure(clip("good"), filters={"scale", "metadata", "ebur128"})      # 这个「ffmpeg」没有黑场 / 冻结 / 静音 / 熵滤镜
    rows = {row["id"]: row for row in fc.evaluate(m, expect(duration=6.0, timeline=shots(("shot", "S1", 0.0, 6.0)), spec_shot_ids=("S1",)))}
    assert rows["decode"]["status"] == "pass" and rows["loudness"]["status"] == "pass"
    for check_id in ("black", "freeze", "silence", "solid"):
        assert rows[check_id]["status"] == "skipped" and "滤镜" in rows[check_id]["message"], rows[check_id]
    verdict, summary = fc.summarize(list(rows.values()))
    assert verdict == "incomplete" and summary["skipped"] >= 4 and summary["fail"] == 0


def test_when_ffmpeg_cannot_run_nothing_that_needs_it_counts_as_passed(tmp_path):
    film = tmp_path / "EP_final.mp4"
    film.write_bytes(b"not really a film" * 100)
    m = fc.measure(film, ffmpeg="definitely-missing-ffmpeg", ffprobe="definitely-missing-ffprobe")
    rows = fc.evaluate(m, expect())
    assert not m.scan_ran and {row["status"] for row in rows} == {"skipped"}
    assert fc.summarize(rows)[0] == "incomplete"


def test_verdict_aggregation_never_reports_pass_when_something_did_not_run():
    def rows(*statuses):
        return [{"status": status} for status in statuses]

    assert fc.summarize(rows("pass", "pass"))[0] == "pass"
    assert fc.summarize(rows("pass", "warn"))[0] == "warn"
    assert fc.summarize(rows("pass", "skipped"))[0] == "incomplete"
    assert fc.summarize(rows("warn", "skipped"))[0] == "incomplete"
    assert fc.summarize(rows("pass", "skipped", "fail"))[0] == "fail"
    assert fc.summarize([])[0] == "incomplete"
    assert fc.summarize(rows("pass", "warn", "fail", "skipped"))[1] == {"pass": 1, "warn": 1, "fail": 1, "skipped": 1, "total": 4}


def test_every_registered_check_has_a_unique_id_a_label_and_tests_in_this_file():
    ids = [check.id for check in fc.CHECKS]
    assert len(ids) == len(set(ids)) and all(check.label for check in fc.CHECKS)
    source = Path(__file__).read_text(encoding="utf-8")
    assert all(f'one("{check_id}"' in source for check_id in ids), "登记表里的每一项都要有成对的正 / 反例"


def test_filter_listing_is_parsed_and_cached(monkeypatch):
    listing = "Filters:\n  T.C = Timeline support\n ... ebur128           A->N       EBU R128 scanner.\n T.. entropy           V->V       Measure.\n"
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout=listing, stderr="")

    monkeypatch.setattr(fc.subprocess, "run", fake_run)
    monkeypatch.setattr(fc, "_FILTERS_CACHE", {})
    assert fc.available_filters("some-ffmpeg") == frozenset({"ebur128", "entropy"})
    assert fc.available_filters("some-ffmpeg") == frozenset({"ebur128", "entropy"}) and len(calls) == 1


# ---------------------------------------------------------------------------- 期望值：只认描述这一份成片的清单


def project(tmp_path: Path, *, shot_ids=("S1", "S2"), **extra) -> dict:
    root = tmp_path / "output" / "story_video" / "EP"
    (root / "manifests").mkdir(parents=True, exist_ok=True)
    spec = {"id": "EP", "output_root": str(root), "delivery": {"width": 180, "height": 320, "fps": 24, "crossfade_seconds": 0},
            "shots": [{"id": shot_id, "dur": 3, "lines": []} for shot_id in shot_ids]}
    spec.update(extra)
    return spec


def write_manifest(spec: dict, name: str, film: Path, **fields) -> None:
    body = {"output": str(film), "size_bytes": film.stat().st_size, "expected_duration_seconds": 6.0,
            "timeline": [{"kind": "shot", "id": "S1", "start": 0.0, "duration": 3.0}, {"kind": "shot", "id": "S2", "start": 3.0, "duration": 3.0}]}
    body.update(fields)
    (Path(spec["output_root"]) / "manifests" / name).write_text(json.dumps(body), encoding="utf-8")


def test_expectation_reads_the_timeline_only_from_a_manifest_that_describes_this_film(tmp_path):
    spec = project(tmp_path, post_graphics={"phone_ui_inserts": [{"id": "C1", "after": "S1"}]})
    film = Path(spec["output_root"]) / "EP_post.mp4"
    film.write_bytes(b"x" * 5000)

    assert fc.build_expectation(spec, "post", film).timeline is None           # 没有清单
    assert "post.json" in fc.build_expectation(spec, "post", film).timeline_missing

    write_manifest(spec, "post.json", film, silence=[{"shot": "S2", "at": 1, "dur": 1, "start": 4.0, "end": 5.0}])
    e = fc.build_expectation(spec, "post", film)
    assert (e.width, e.height, e.fps) == (180, 320, 24.0) and e.duration == 6.0 and len(e.timeline) == 2
    assert e.silence == ((3.85, 5.15),) and e.has_inserts and e.spec_shot_ids == ("S1", "S2")

    film.write_bytes(b"x" * 4000)                                               # 文件换了一份：清单说的不是它
    assert fc.build_expectation(spec, "post", film).timeline is None

    # 装配版读 assembly.json，声明的静音区间与它无关（装配不做静音）
    final = Path(spec["output_root"]) / "EP_final.mp4"
    final.write_bytes(b"y" * 3000)
    write_manifest(spec, "assembly.json", final, silence=[{"start": 1.0, "end": 2.0}])
    assembled = fc.build_expectation(spec, "final", final)
    assert assembled.timeline_source == "assembly.json" and assembled.silence == ()


def test_deliverable_prefers_an_intact_post_film(tmp_path):
    spec = project(tmp_path)
    root = Path(spec["output_root"])
    final, post = root / "EP_final.mp4", root / "EP_post.mp4"
    assert fc.deliverable(spec) == (final, "final")
    final.write_bytes(b"f" * 100)
    post.write_bytes(b"p" * 100)
    assert fc.deliverable(spec) == (post, "post")
    write_manifest(spec, "post.json", post, size_bytes=999)                     # 清单说的不是这一份（残片）
    assert fc.deliverable(spec) == (final, "final")
    assert fc.deliverable(spec, "post") == (post, "post")
    with pytest.raises(fc.FinalCheckError):
        fc.deliverable(spec, "both")


def test_assembly_result_describes_its_timeline_for_the_manifest(tmp_path):
    result = AssemblyResult(tmp_path / "EP_final.mp4", 7.8, 180, 320, 24.0, (), None,
                            timeline=(("S1", 0.0, 4.0), ("S2", 3.75, 4.0)), expected_duration_seconds=7.75)
    manifest = result.manifest(size_bytes=1234)
    assert manifest["size_bytes"] == 1234 and manifest["expected_duration_seconds"] == 7.75
    assert manifest["timeline"] == [{"kind": "shot", "id": "S1", "start": 0.0, "duration": 4.0},
                                    {"kind": "shot", "id": "S2", "start": 3.75, "duration": 4.0}]


def test_runtime_records_the_assembly_timeline_next_to_the_other_manifests(tmp_path, monkeypatch, fake_media):  # noqa: F811
    from storyvideo.runtime import StoryVideoRunner

    write_episode(tmp_path)

    def assemble(spec, **kwargs):
        final = Path(spec["output_root"]) / "EP99_final.mp4"
        final.write_bytes(b"final-media" * 2000)
        return AssemblyResult(final, 4.0, 1080, 1920, 24.0, (), None, timeline=(("S1", 0.0, 4.0),), expected_duration_seconds=4.0)

    monkeypatch.setattr("storyvideo.assembly.assemble_episode", assemble)
    with StoryVideoRunner(tmp_path, provider=FakeProvider()) as runner:
        runner.run("EP99")
        runner.review("EP99", "frames", "pass")
        runner.run("EP99")
        runner.review("EP99", "videos", "pass")
        done = runner.run("EP99")
    assert done["status"] == "awaiting_final_qc"                                # 审片闸的语义一点没变
    manifest = json.loads((Path(done["run_dir"]) / "manifests" / "assembly.json").read_text(encoding="utf-8"))
    assert manifest["timeline"] == [{"kind": "shot", "id": "S1", "start": 0.0, "duration": 4.0}]
    assert manifest["size_bytes"] == (Path(done["run_dir"]) / "EP99_final.mp4").stat().st_size


# ---------------------------------------------------------------------------- 结果清单、过时、问题卡


@needs_ffmpeg
def test_results_are_written_per_film_and_go_stale_when_the_film_or_the_spec_changes(clip, tmp_path):
    spec = project(tmp_path)
    root = Path(spec["output_root"])
    film = root / "EP_final.mp4"
    shutil.copyfile(clip("good"), film)
    write_manifest(spec, "assembly.json", film)

    assert fc.check_status(spec)["result"] is None
    entry = fc.run_final_checks(spec)
    assert entry["kind"] == "final" and entry["verdict"] in ("pass", "incomplete"), fc.format_report(entry)
    by_id = {row["id"]: row for row in entry["checks"]}
    assert by_id["duration"]["status"] == "pass" and by_id["fresh"]["status"] == "skipped"     # 没有镜头视频可比
    assert [row["id"] for row in entry["checks"]] == [check.id for check in fc.CHECKS]

    saved = json.loads((root / "manifests" / "final_checks.json").read_text(encoding="utf-8"))
    assert saved["schema_version"] == 1 and saved["results"]["final"]["fingerprint"]["size_bytes"] == film.stat().st_size
    assert len(saved["results"]["final"]["fingerprint"]["sha256"]) == 64
    assert not list((root / "manifests").glob(".final_checks.json.*"))           # 原子写不留临时文件
    assert str(tmp_path) not in json.dumps(saved["results"]["final"]["checks"], ensure_ascii=False)

    status = fc.check_status(spec)
    assert status["result"]["verdict"] == entry["verdict"] and status["stale"] is False

    changed = dict(spec, delivery={"width": 360, "height": 640, "fps": 24, "crossfade_seconds": 0})
    assert fc.check_status(changed)["stale"] is True                             # 交付设置改了：旧结果过时

    shutil.copyfile(clip("black_mid"), film)                                     # 成片重出了
    status = fc.check_status(spec)
    assert status["stale"] is True and "重新验收" in status["stale_reason"]

    # 另一版成片的结果各存各的：验收后期版不冲掉装配版那一份
    post = root / "EP_post.mp4"
    shutil.copyfile(clip("good"), post)
    fc.run_final_checks(spec, which="post")
    assert set(fc.load_results(spec)) == {"final", "post"}


@needs_ffmpeg
def test_failed_checks_become_problem_cards_until_the_result_goes_stale(clip, tmp_path):
    from webui.problems import KIND_LABELS, problem_card

    spec = project(tmp_path)
    film = Path(spec["output_root"]) / "EP_final.mp4"
    shutil.copyfile(clip("black_mid"), film)
    entry = fc.run_final_checks(spec)
    assert entry["verdict"] == "fail" and [row["id"] for row in fc.failed_checks(entry)] == ["black"]

    problems = fc.final_check_problems(spec)
    assert len(problems) == 1 and problems[0].startswith("全集：成片自动验收没过「黑场」：")
    card = problem_card(problems[0])
    assert card["kind"] == "finalcheck" and KIND_LABELS["finalcheck"] == "成片验收"
    assert card["scope"] == "episode" and "黑场" in card["impact"] and "重新合成" in card["fix"]

    brief = fc.brief(fc.check_status(spec))
    assert brief["verdict"] == "fail" and brief["failed"][0]["label"] == "黑场" and brief["stale"] is False

    shutil.copyfile(clip("good"), film)                                          # 重新合成之后：旧的「不通过」不再挂在问题卡上
    assert fc.final_check_problems(spec) == []
    assert fc.brief(fc.check_status(spec))["stale"] is True


def test_no_film_is_an_error_not_a_result(tmp_path):
    spec = project(tmp_path)
    with pytest.raises(fc.FinalCheckError, match="还没有成片"):
        fc.run_final_checks(spec)
    with pytest.raises(fc.FinalCheckError, match="还没有后期合成版"):
        fc.run_final_checks(spec, which="post")
    assert fc.check_status(spec) == {"kind": None, "file": None, "exists": False, "result": None, "stale": False, "stale_reason": ""}
    assert fc.final_check_problems(spec) == [] and fc.brief(fc.check_status(spec)) is None


# ---------------------------------------------------------------------------- 真流水线：合成出来的成片能过验收，插卡与声明的静音不误报


def _tone_clips(video_dir: Path, n: int, seconds: float) -> None:
    video_dir.mkdir(parents=True, exist_ok=True)
    for i in range(n):
        render(video_dir / f"S{i + 1}.mp4", moving(seconds), tone(seconds))


@needs_ffmpeg
def test_a_composed_post_film_with_a_card_and_declared_silence_has_no_false_alarms(tmp_path):
    from storyvideo import post_layers as pl

    root = tmp_path / "output" / "story_video" / "EP"
    _tone_clips(root / "02_video", 3, 4.0)
    spec = {"id": "EP", "output_root": str(root), "subtitle": {"language": "zh"},
            "delivery": {"width": 180, "height": 320, "fps": 24, "crossfade_seconds": 0.25},
            "shots": [{"id": f"S{i + 1}", "dur": 4.0, "lines": []} for i in range(3)],
            # 一张 4 秒的纯色字幕卡（整屏一个颜色、不动、没声）和一段声明过的 3.5 秒静音：都是合法的
            "post_graphics": {"phone_ui_inserts": [{"id": "C1", "after": "S1", "layout": "card", "screen": "三年后", "dur": 4,
                                                    "motion": "none", "background": "#000000"}],
                              "silence": [{"shot": "S3", "at": 0.3, "dur": 3.5}]}}
    try:
        pl.compose_post(spec, project_root=tmp_path)
    except pl.PostLayerError as exc:                                             # 这台机器上没有可用的中文字体
        pytest.skip(f"post compose unavailable here: {exc}")

    entry = fc.run_final_checks(spec)
    by_id = {row["id"]: row for row in entry["checks"]}
    assert entry["kind"] == "post" and entry["expected"]["timeline_source"] == "post.json"
    assert entry["verdict"] == "pass", fc.format_report(entry)
    assert by_id["silence"]["measured"]["declared"] == 1 and by_id["silence"]["measured"]["detected"] >= 2
    assert by_id["freeze"]["measured"]["detected"] >= 1                          # 卡确实被量到了，只是算合法

    # 同一份成片，假如没有时间线（清单丢了）：卡和静音分不出来，但也只到提醒，不误判成不通过
    (root / "manifests" / "post.json").unlink()
    blind = fc.run_final_checks(spec, write=False)
    blind_by_id = {row["id"]: row for row in blind["checks"]}
    assert blind_by_id["duration"]["status"] == "skipped" and blind["verdict"] == "incomplete"
    assert all(row["status"] != "fail" for row in blind["checks"]), fc.format_report(blind)


@needs_ffmpeg
@needs_font
def test_an_assembled_film_matches_the_timeline_it_recorded(tmp_path):
    from storyvideo.assembly import assemble_episode
    from storyvideo.spec import normalize_spec

    raw = {"id": "ASM", "output_root": "output/story_video/ASM", "cast": {"a": {"appearance": "x"}},
           "audio_mode": "native_seedance_speech", "subtitle": {"language": "zh"},
           "delivery": {"width": 180, "height": 320, "fps": 24, "crossfade_seconds": 0.25},
           "shots": [{"id": f"S{i + 1}", "dur": 4.0, "cast": ["a"], "shot": "medium", "art": "a", "motion": "m", "lines": []}
                     for i in range(3)]}
    spec = normalize_spec(raw, project_root=tmp_path)
    root = Path(spec["output_root"])
    _tone_clips(root / "02_video", 3, 4.0)
    result = assemble_episode(spec, font_path=FONT, trim_head_fn=lambda *_: 0.0)
    assert [row[0] for row in result.timeline] == ["S1", "S2", "S3"] and result.expected_duration_seconds == pytest.approx(11.5, abs=0.2)
    (root / "manifests").mkdir(exist_ok=True)
    (root / "manifests" / "assembly.json").write_text(
        json.dumps(result.manifest(size_bytes=Path(result.final_path).stat().st_size)), encoding="utf-8")

    entry = fc.run_final_checks(spec, which="final")
    by_id = {row["id"]: row for row in entry["checks"]}
    assert entry["verdict"] == "pass", fc.format_report(entry)
    assert abs(by_id["duration"]["measured"]["difference_seconds"]) <= fc.DURATION_PASS_SECONDS
    assert abs(by_id["loudness"]["measured"]["integrated_lufs"] - fc.LOUDNESS_TARGET_LUFS) <= fc.LOUDNESS_TOLERANCE_LU


# ---------------------------------------------------------------------------- 命令行


def _cli_project(tmp_path: Path, film_source: Path | None) -> None:
    write_episode(tmp_path)
    if film_source is not None:
        root = tmp_path / "output" / "story_video" / "EP99"
        root.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(film_source, root / "EP99_final.mp4")


@needs_ffmpeg
def test_cli_final_check_prints_a_report_and_only_strict_changes_the_exit_code(clip, tmp_path, capsys):
    _cli_project(tmp_path, clip("black_mid"))
    assert cli_main(["final-check", "EP99", "--project-root", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "✗ 黑场（不通过）" in out and "EP99: final-check fail" in out

    assert cli_main(["final-check", "EP99", "--project-root", str(tmp_path), "--strict", "--json"]) == 4
    payload = json.loads(capsys.readouterr().out)
    assert payload["verdict"] == "fail" and payload["kind"] == "final" and len(payload["checks"]) == len(fc.CHECKS)


def test_cli_review_final_shows_the_automatic_result_but_records_the_human_decision_anyway(tmp_path, capsys, fake_media):  # noqa: F811
    """自动验收不替人裁决：有「不通过」的项时 ``review final --decision pass`` 照样记通过、退出码照样是 0，只是把结论摆出来。"""

    from storyvideo.spec import load_spec

    write_episode(tmp_path)
    root = tmp_path / "output/story_video/EP99"
    for path in (root / "01_frames/S1.png", root / "02_video/S1.mp4", root / "EP99_final.mp4"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"legacy-media" * 2000)
    base = ["--project-root", str(tmp_path)]
    assert cli_main(["import-legacy", "EP99", "--confirm-existing-artifacts", *base]) == 0
    assert cli_main(["review", "EP99", "frames", "--decision", "pass", *base]) == 0
    assert cli_main(["review", "EP99", "videos", "--decision", "pass", *base]) == 0
    capsys.readouterr()

    assert cli_main(["review", "EP99", "final", "--decision", "pass", *base]) == 0
    captured = capsys.readouterr()
    assert "EP99: ready_to_deliver" in captured.out and "还没做过自动验收" in captured.err

    film = root / "EP99_final.mp4"
    spec = load_spec("EP99", project_root=tmp_path)
    failing = {"kind": "final", "file": film.name, "verdict": "fail", "summary": {"pass": 0, "warn": 0, "fail": 1, "skipped": 0, "total": 1},
               "fingerprint": {"size_bytes": film.stat().st_size, "mtime_ns": film.stat().st_mtime_ns, "sha256": "0" * 64},
               "expect_hash": fc.build_expectation(spec, "final", film).fingerprint(),
               "checks": [{"id": "black", "label": "黑场", "status": "fail", "message": "有 1 段黑场，最长 2.5 秒",
                           "notes": ["0:02.0–0:04.5 有 2.5 秒黑场"], "hint": "重出那一镜后重新合成"}]}
    (root / "manifests" / "final_checks.json").write_text(json.dumps({"schema_version": 1, "results": {"final": failing}}), encoding="utf-8")
    assert cli_main(["review", "EP99", "final", "--decision", "pass", *base]) == 0
    captured = capsys.readouterr()
    assert "EP99: ready_to_deliver" in captured.out
    assert "成片自动验收没过「黑场」：0:02.0–0:04.5 有 2.5 秒黑场" in captured.err


def test_cli_final_check_without_a_film_exits_with_the_input_error_code(tmp_path, capsys):
    _cli_project(tmp_path, None)
    assert cli_main(["final-check", "EP99", "--project-root", str(tmp_path)]) == 2
    assert "还没有成片" in capsys.readouterr().err
