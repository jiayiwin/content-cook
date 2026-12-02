"""routers/final_checks.py：成片自动验收的状态接口、后台任务、合成后的顺手验收，以及详情里的摘要与问题卡、英文文案。

真跑 ffmpeg 的几条用 lavfi 现场合成的小片（没有 ffmpeg 时跳过）；其余用手工写的结果清单。
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from storyvideo import final_checks as fc
from webui import deps, i18n, tasks
from webui.app import app
from webui.routers import episodes as episodes_router
from webui.routers import final_checks as final_checks_router
from webui.routers import post as post_router
from tests.test_storyvideo_runtime import FakeProvider, fake_media  # noqa: F401 - fixture re-export

client = TestClient(app)
FFMPEG = shutil.which("ffmpeg")
needs_ffmpeg = pytest.mark.skipif(not (FFMPEG and shutil.which("ffprobe")), reason="needs ffmpeg + ffprobe on PATH")
EP = "FC-T"
URL = f"/api/episodes/storyvideo/{EP}/final-checks"
_HAN = re.compile(r"[一-鿿]")


@pytest.fixture
def project(tmp_path, monkeypatch):
    content_dir = tmp_path / "content" / "story_video"
    content_dir.mkdir(parents=True)
    for module in (deps, episodes_router, post_router, final_checks_router):
        monkeypatch.setattr(module, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(deps, "STORYVIDEO_DIR", content_dir)
    monkeypatch.setattr(episodes_router, "STORYVIDEO_DIR", content_dir)
    spec = {
        "id": EP, "output_root": f"output/story_video/{EP}", "prompt_language": "zh",
        "frame_style": "x", "scene_anchor": "y", "camera": "z", "neg": "n", "subtitle": {"language": "zh"},
        "delivery": {"width": 180, "height": 320, "fps": 24, "crossfade_seconds": 0},
        "cast": {"a": {"block": "A：黑发。"}},
        "shots": [{"id": "S1", "dur": 4, "cast": ["a"], "shot": "中景", "art": "a", "motion": "m", "lines": []},
                  {"id": "S2", "dur": 4, "cast": ["a"], "shot": "近景", "art": "a", "motion": "m", "lines": []}],
    }
    (content_dir / f"{EP}.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    (tmp_path / "output" / "story_video" / EP / "manifests").mkdir(parents=True)
    return tmp_path


def out(root: Path) -> Path:
    return root / "output" / "story_video" / EP


def make_film(path: Path, *, black: bool = False) -> None:
    """6.5 秒的小片：会动的画面 + 响度正常的声音；``black`` 时中间 2.5 秒是黑场。"""

    size = "size=180x320:rate=24"
    video = (f"testsrc2={size}:duration=2[a];color=c=black:{size}:duration=2.5[b];testsrc2={size}:duration=2[c];[a][b][c]concat=n=3:v=1:a=0"
             if black else f"testsrc2={size}:duration=6.5")
    audio = "sine=frequency=440:sample_rate=48000:duration=6.5,volume=1.94,aformat=sample_rates=48000:channel_layouts=stereo"
    subprocess.run([FFMPEG, "-y", "-loglevel", "error", "-f", "lavfi", "-i", video, "-f", "lavfi", "-i", audio,
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-r", "24", "-c:a", "aac", "-ar", "48000", "-ac", "2",
                    str(path)], check=True)


def wait_task(task_id: str, timeout: float = 30.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        item = client.get(f"/api/tasks/{task_id}").json()
        if item["status"] in ("succeeded", "failed"):
            return item
        time.sleep(0.05)
    raise AssertionError(f"task {task_id} did not finish")


def entry(*, verdict: str = "fail", film: Path | None = None, spec: dict | None = None) -> dict:
    """一份手工写的验收结果（黑场不通过、冻结提醒、时长没跑）。给了 film / spec 就带上对得上的指纹。"""

    checks = [
        {"id": "decode", "label": "能完整解码", "status": "pass", "message": "从头到尾解码没有报错，解出 156 帧画面", "notes": [], "hint": ""},
        {"id": "duration", "label": "时长对得上时间线", "status": "skipped", "notes": [], "hint": "",
         "message": "这份装配版没有时间线记录（旧版本合成的，或文件被换过）——重新合成一次装配版再验收"},
        {"id": "black", "label": "黑场", "status": "fail", "message": "有 1 段黑场，最长 2.5 秒", "notes": ["0:02.0–0:04.5 有 2.5 秒黑场（镜 S1 到 S2）"],
         "hint": "看一下这几处的源片：是模型出了黑帧，还是那一镜没接上；重出那一镜后重新合成"},
        {"id": "freeze", "label": "画面冻结", "status": "warn", "message": "有 1 段画面长时间不动，最长 3.0 秒",
         "notes": ["0:06.0–0:09.0 画面有 3.0 秒完全不动，跨过了镜 S1 到镜 S2 的切点，下一镜的画面可能没接上"],
         "hint": "看一下这几处：静态镜头是正常的；跨切点还不动、或卡在一镜中间，多半是那一镜的源片画面比声音短，重出后重新合成"},
    ]
    body = {"kind": "final", "file": f"{EP}_final.mp4", "verdict": verdict, "checked_at": 1780000000.0, "elapsed_seconds": 1.2,
            "summary": {"pass": 1, "warn": 1, "fail": 1, "skipped": 1, "total": 4}, "checks": checks,
            "fingerprint": {"size_bytes": 0, "mtime_ns": 0, "sha256": "0" * 64}, "expect_hash": ""}
    if film is not None and spec is not None:
        stat = film.stat()
        body["fingerprint"] = {"size_bytes": stat.st_size, "mtime_ns": stat.st_mtime_ns, "sha256": "0" * 64}
        body["expect_hash"] = fc.build_expectation(spec, "final", film).fingerprint()
    return body


def plant_result(root: Path, **kwargs) -> Path:
    """放一份成片和一份指纹对得上的验收结果，返回成片路径。"""

    from storyvideo.spec import load_spec

    film = out(root) / f"{EP}_final.mp4"
    film.write_bytes(b"film" * 4000)
    spec = load_spec(EP, project_root=root)
    (out(root) / "manifests" / "final_checks.json").write_text(
        json.dumps({"schema_version": 1, "results": {"final": entry(film=film, spec=spec, **kwargs)}}, ensure_ascii=False), encoding="utf-8")
    return film


# ---------------------------------------------------------------------------- 状态接口


def test_status_without_a_film_lists_the_checks_and_refuses_to_run(project):
    body = client.get(URL).json()
    assert body["exists"] is False and body["kind"] is None and body["result"] is None and body["stale"] is False
    assert [row["id"] for row in body["checks"]] == [check.id for check in fc.CHECKS]
    assert "不花钱" in body["cost_note"]

    resp = client.post(URL, json={})
    assert resp.status_code == 425 and "还没有成片" in resp.json()["detail"]
    assert client.post(URL, json={"which": "post"}).status_code == 425
    assert client.post(URL, json={"which": "everything"}).status_code == 400
    assert client.get("/api/episodes/storyvideo/NOPE/final-checks").status_code == 404


def test_run_needs_ffmpeg_and_waits_for_a_running_compose(project, monkeypatch):
    (out(project) / f"{EP}_final.mp4").write_bytes(b"film" * 100)
    monkeypatch.setattr(final_checks_router, "_ffmpeg_ok", lambda: False)
    assert client.get(URL).json()["ffmpeg_ok"] is False
    resp = client.post(URL, json={})
    assert resp.status_code == 425 and "ffmpeg" in resp.json()["detail"]

    monkeypatch.setattr(final_checks_router, "_ffmpeg_ok", lambda: True)
    monkeypatch.setattr(tasks, "active_task_id", lambda kind, episode_id: "busy" if kind == "post" else None)
    resp = client.post(URL, json={})
    assert resp.status_code == 409 and "后期合成正在跑" in resp.json()["detail"]


def test_status_reports_a_stored_result_and_marks_it_stale_when_the_film_changes(project):
    film = plant_result(project)
    body = client.get(URL).json()
    assert body["exists"] is True and body["kind"] == "final" and body["stale"] is False and body["note"] == ""
    assert body["result"]["verdict"] == "fail" and body["result"]["checks"][2]["label"] == "黑场"

    film.write_bytes(b"recomposed" * 3000)
    body = client.get(URL).json()
    assert body["stale"] is True and "重新验收" in body["note"]


# ---------------------------------------------------------------------------- 详情：成片审片处的摘要 + 问题卡；不改审片闸


def test_detail_shows_failed_checks_at_the_review_and_in_problem_cards(project):
    film = plant_result(project)
    detail = client.get(f"/api/episodes/storyvideo/{EP}").json()
    brief = detail["final_checks"]
    assert brief["verdict"] == "fail" and brief["stale"] is False
    assert [row["label"] for row in brief["failed"]] == ["黑场"] and [row["id"] for row in brief["warned"]] == ["freeze"]
    assert [row["id"] for row in brief["skipped"]] == ["duration"]
    cards = [card for card in detail["problems"] if card["kind"] == "finalcheck"]
    assert len(cards) == 1 and cards[0]["scope"] == "episode"
    assert cards[0]["impact"].startswith("成片自动验收没过「黑场」") and "重新合成" in cards[0]["fix"]
    # 自动验收不替人裁决：成片的人工裁决原样是「还没裁」
    assert detail["final_qc_decision"] is None

    film.write_bytes(b"recomposed" * 3000)                        # 成片重出：旧的不通过不再挂在问题卡上
    detail = client.get(f"/api/episodes/storyvideo/{EP}").json()
    assert detail["final_checks"]["stale"] is True
    assert not [card for card in detail["problems"] if card["kind"] == "finalcheck"]


def test_detail_survives_a_broken_result_file_and_has_no_summary_before_any_check(project):
    assert client.get(f"/api/episodes/storyvideo/{EP}").json()["final_checks"] is None      # 没有成片
    (out(project) / f"{EP}_final.mp4").write_bytes(b"film" * 100)
    assert client.get(f"/api/episodes/storyvideo/{EP}").json()["final_checks"] is None      # 有成片、还没验收
    (out(project) / "manifests" / "final_checks.json").write_text("{not json", encoding="utf-8")
    resp = client.get(f"/api/episodes/storyvideo/{EP}")
    assert resp.status_code == 200 and resp.json()["final_checks"] is None


# ---------------------------------------------------------------------------- 真跑一遍（后台任务）


@needs_ffmpeg
def test_task_runs_the_checks_and_the_result_shows_up_everywhere(project):
    make_film(out(project) / f"{EP}_final.mp4", black=True)
    resp = client.post(URL, json={})
    assert resp.status_code == 200, resp.text
    task = wait_task(resp.json()["task_id"])
    assert task["status"] == "succeeded" and task["kind"] == "final-check", task
    assert task["result"]["verdict"] == "fail" and task["result"]["failed"] == ["黑场"] and task["result"]["kind"] == "final"

    body = client.get(URL).json()
    by_id = {row["id"]: row for row in body["result"]["checks"]}
    assert body["stale"] is False and body["running_task"] is None
    assert by_id["black"]["status"] == "fail" and by_id["decode"]["status"] == "pass" and by_id["duration"]["status"] == "skipped"
    assert str(project) not in json.dumps(body, ensure_ascii=False)             # 本机绝对路径不往界面上带

    detail = client.get(f"/api/episodes/storyvideo/{EP}").json()
    assert detail["final_checks"]["verdict"] == "fail" and detail["final_qc_decision"] is None
    assert [card["kind"] for card in detail["problems"]].count("finalcheck") == 1


@needs_ffmpeg
def test_auto_check_runs_once_after_composing_and_never_raises(project):
    assert final_checks_router.auto_check(EP) is None                           # 没有成片：不跑
    assert final_checks_router.auto_check("NO-SUCH-PROJECT") is None            # 读不到项目：不抛

    make_film(out(project) / f"{EP}_final.mp4")
    first = final_checks_router.auto_check(EP)
    assert first["kind"] == "final" and first["verdict"] in ("pass", "incomplete") and first["summary"]["fail"] == 0
    assert final_checks_router.auto_check(EP) is None                           # 已有一份没过时的结果：不重跑

    make_film(out(project) / f"{EP}_final.mp4", black=True)                     # 成片重出：再跑一次
    assert final_checks_router.auto_check(EP)["verdict"] == "fail"


def test_post_compose_task_carries_the_automatic_check_and_a_failing_check_does_not_fail_it(project, monkeypatch):
    for sid in ("S1", "S2"):
        (out(project) / "02_video").mkdir(exist_ok=True)
        (out(project) / "02_video" / f"{sid}.mp4").write_bytes(b"fake")
    monkeypatch.setattr(post_router, "readiness", lambda spec: {
        "ffmpeg_ok": True, "asr_available": False, "fonts_ok": True, "fonts_missing": [],
        "videos_total": 2, "missing_videos": [], "has_post_layers": True})

    def fake_compose(spec, **kwargs):
        dest = Path(spec["output_root"]) / f"{spec['id']}_post.mp4"
        dest.write_bytes(b"mp4")
        return {"output": str(dest), "duration_seconds": 8.0, "timeline": [], "vo": [], "ui_inserts": []}

    monkeypatch.setattr(post_router, "compose_post", fake_compose)
    calls = []
    monkeypatch.setattr(final_checks_router, "auto_check", lambda episode_id, which="auto": calls.append((episode_id, which)) or {"verdict": "fail"})
    task = wait_task(client.post(f"/api/episodes/storyvideo/{EP}/post").json()["task_id"])
    # 验收的是刚合成出来的后期版；验收结论再差，合成任务也是成功
    assert task["status"] == "succeeded" and task["result"]["final_check"] == {"verdict": "fail"} and calls == [(EP, "post")]

    # 验收本身出了意外：合成照样算成功
    def boom(spec, **kwargs):
        raise RuntimeError("unexpected")

    monkeypatch.undo()
    for module in (deps, episodes_router, post_router, final_checks_router):
        monkeypatch.setattr(module, "PROJECT_ROOT", project)
    monkeypatch.setattr(final_checks_router, "_ffmpeg_ok", lambda: True)
    monkeypatch.setattr(final_checks_router.final_checks, "run_final_checks", boom)
    assert final_checks_router.auto_check(EP) is None


def test_assembling_through_the_generate_endpoint_checks_the_assembled_film_and_keeps_the_gate(project, monkeypatch, fake_media):  # noqa: F811
    """界面上点「合成成片」：装配完顺手验收刚出来的装配版；审片闸照旧停在「等人看成片」。"""

    from storyvideo.assembly import AssemblyResult
    from storyvideo.runtime import StoryVideoRunner
    from webui import generate

    monkeypatch.setenv("STORYSTUDIO_HOME", str(project / "home"))
    monkeypatch.setenv("STORYSTUDIO_SETTINGS", str(project / "home" / "settings.json"))
    spec_path = project / "content" / "story_video" / f"{EP}.json"
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    spec.update({"video_params": {"model": "video-model", "resolution": "1080p", "generate_audio": True}, "image_params": {"model": "image-model"}})
    spec.pop("delivery")
    spec_path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    provider = FakeProvider()
    monkeypatch.setattr(episodes_router, "build_provider", lambda: provider)
    monkeypatch.setattr(generate, "_provider", lambda: provider)
    monkeypatch.setattr(generate, "SLEEP_SECONDS", 0)
    monkeypatch.setattr(generate, "MAX_WAIT_SECONDS", 0)
    tasks._running.clear()

    def assemble(spec, **kwargs):
        final = Path(spec["output_root"]) / f"{EP}_final.mp4"
        final.write_bytes(b"final-media" * 2000)
        return AssemblyResult(final, 8.0, 1080, 1920, 24.0, (), None, timeline=(("S1", 0.0, 4.0), ("S2", 4.0, 4.0)), expected_duration_seconds=8.0)

    monkeypatch.setattr("storyvideo.assembly.assemble_episode", assemble)
    with StoryVideoRunner(project, provider=provider) as runner:
        runner.run(EP)
        runner.review(EP, "frames", "pass")
        runner.run(EP)
        runner.review(EP, "videos", "pass")

    calls = []
    monkeypatch.setattr(final_checks_router, "auto_check",
                        lambda episode_id, which="auto": calls.append((episode_id, which)) or {"kind": "final", "verdict": "fail"})
    estimate = client.get(f"/api/episodes/storyvideo/{EP}/generate-estimate?through=final").json()
    resp = client.post(f"/api/episodes/storyvideo/{EP}/generate", json={"through": "final", "plan_token": estimate["plan_token"], "wait": True})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert calls == [(EP, "final")] and body["final_check"] == {"kind": "final", "verdict": "fail"}
    assert body["status"] == "awaiting_final_qc"                                 # 验收结论再差，也只是停在人工成片审片闸前
    assert (out(project) / "manifests" / "assembly.json").is_file()


# ---------------------------------------------------------------------------- 英文


def _clean(text: str) -> bool:
    return not _HAN.search(re.sub(r"「[^」]*」|\"[^\"]*\"", "", text))


def test_english_status_has_no_chinese_left(project):
    plant_result(project)
    body = client.get(URL, headers={"X-StoryStudio-Lang": "en"}).json()
    assert body["cost_note"] == "Local ffmpeg checks: no cost, no network"
    texts = [row["label"] for row in body["checks"]]
    for row in body["result"]["checks"]:
        texts += [row["label"], row["message"], row["hint"], *row["notes"]]
    leaks = [text for text in texts if not _clean(text)]
    assert not leaks, leaks
    freeze = next(row for row in body["result"]["checks"] if row["id"] == "freeze")
    assert "across the cut from shot S1 to shot S2" in freeze["notes"][0]
    black = next(row for row in body["result"]["checks"] if row["id"] == "black")
    assert black["notes"][0] == "0:02.0–0:04.5: 2.5 s of black (shots S1 to S2)"

    detail = client.get(f"/api/episodes/storyvideo/{EP}", headers={"X-StoryStudio-Lang": "en"}).json()
    card = next(card for card in detail["problems"] if card["kind"] == "finalcheck")
    assert _clean(card["impact"]) and _clean(card["fix"]) and _clean(card["text"]), card
    assert card["impact"].startswith('Final check "Black picture" failed')


def test_every_message_the_checks_can_produce_has_english():
    """把每个检查项各种结局的句子都造出来过一遍 tr：新加一句没配规则就在这里挂。"""

    e_blind = fc.Expectation(kind="post", width=1080, height=1920, fps=24.0, has_inserts=True)
    timeline = tuple({"kind": "shot", "id": f"S{i}", "start": i * 5.0, "duration": 5.0} for i in range(1, 4))
    e_full = fc.Expectation(kind="post", width=1080, height=1920, fps=24.0, duration=20.0, timeline=timeline, spec_shot_ids=("S1", "S3", "S2"),
                            video_dir=Path("nowhere"))

    def m(**fields) -> fc.Measurements:
        base = dict(path=Path("EP_post.mp4"), size_bytes=1, mtime=0.0, scan_ran=True, returncode=0, frames=100, format_duration=12.0,
                    video={"width": 1080, "height": 1920, "fps": 24.0, "sar": "1:1", "codec": "h264", "pix_fmt": "yuv420p", "duration": 12.0,
                           "start": 0.0, "frames": 100},
                    audio={"codec": "aac", "sample_rate": 48000, "channels": 2, "duration": 12.0, "start": 0.0},
                    black=[], freeze=[], solid=[], silence=[], loudness={"integrated": -16.0, "range": 5.0, "true_peak": -2.0})
        base.update(fields)
        return fc.Measurements(**base)

    spans = [(float(i * 20), float(i * 20 + 9)) for i in range(7)]
    cases = [
        (m(), e_blind), (m(), e_full),
        (m(returncode=1, first_error="moov atom not found", error_count=1), e_blind),
        (m(returncode=1), e_blind),
        (m(error_count=3, first_error="Invalid NAL unit size", frames=90), e_blind),
        (m(frames=None), e_blind),
        (m(probe_error="ffprobe 没跑起来：FileNotFoundError", returncode=1, first_error="x"), e_blind),
        (m(probe_error="ffprobe 的输出读不懂"), e_blind), (m(probe_error="ffprobe 没有报出任何流"), e_blind),
        (m(scan_ran=False, scan_error="ffmpeg 没跑起来（没装，或不在 PATH 里）"), e_blind),
        (m(scan_ran=False, scan_error="ffmpeg 解了 180 秒还没解完，已中止"), e_blind),
        (m(scan_ran=False, scan_error="ffmpeg 没跑起来：PermissionError"), e_blind),
        (m(scan_ran=False, scan_error="成片文件读不到"), e_blind), (m(scan_ran=False), e_blind),
        (m(missing_filters=("blackdetect", "freezedetect", "entropy", "metadata", "ebur128", "silencedetect")), e_blind),
        (m(video=None), e_blind), (m(audio=None), e_blind),
        (m(video={"width": 720, "height": 1280, "fps": 30.0, "sar": "4:3", "codec": "", "pix_fmt": "", "duration": 9.0, "start": 0.5, "frames": 100},
           audio={"codec": "mp3", "sample_rate": 44100, "channels": 1, "duration": 12.0, "start": 0.0}), e_full),
        (m(video={"width": 1080, "height": 1920, "fps": 24.0, "sar": "1:1", "codec": "hevc", "pix_fmt": "yuv420p10le", "duration": 26.0,
                  "start": 0.0, "frames": 100}), e_full),
        (m(video={"width": 1080, "height": 1920, "fps": 24.0, "sar": "1:1", "codec": "h264", "pix_fmt": "yuv420p", "duration": 20.6,
                  "start": 0.0, "frames": 100}, audio={"codec": "aac", "sample_rate": 48000, "channels": 2, "duration": 20.3, "start": 0.0}), e_full),
        (m(video={"width": 1080, "height": 1920, "fps": 24.0, "sar": "1:1", "codec": "h264", "pix_fmt": "yuv420p", "duration": None,
                  "start": 0.0, "frames": None}, format_duration=None), e_full),
        (m(loudness=None), e_blind), (m(loudness={"integrated": None, "range": None, "true_peak": None}), e_blind),
        (m(loudness={"integrated": -45.0, "range": 1.0, "true_peak": -30.0}), e_blind),
        (m(loudness={"integrated": -22.0, "range": 1.0, "true_peak": -0.5}), e_blind),
        (m(loudness={"integrated": -9.0, "range": 1.0, "true_peak": 0.2}), e_blind),
        (m(loudness={"integrated": -16.0, "range": 1.0, "true_peak": None}), e_blind),
        (m(black=spans, freeze=spans, solid=spans, silence=spans, pts_gaps=[(100.0, 101.0)]), e_blind),
        (m(black=spans, freeze=[(8.0, 12.0), (3.0, 7.5)], solid=[(30.0, 32.0)], silence=[(2.0, 6.0)], pts_gaps=[(100.0, 101.0)]), e_full),
        (m(black=None, freeze=None, solid=None, silence=None), e_blind),
    ]
    texts: set[str] = set()
    for measurements, expectation in cases:
        for row in fc.evaluate(measurements, expectation):
            texts.update([row["label"], row["message"], *row["notes"]])
            if row["hint"]:
                texts.add(row["hint"])
    texts.update(check.label for check in fc.CHECKS)
    texts.update(fc.KIND_LABELS.values())
    texts.update(fc.build_expectation({"output_root": "nowhere", "id": "X", "shots": []}, kind, Path("nowhere.mp4")).timeline_missing
                 for kind in fc.KINDS)
    texts.update(["成片在这次验收之后重新合成过（或被换过），结果过时了——重新验收一次",
                  "分镜、交付设置或检查规则在这次验收之后改过，结果过时了——重新验收一次",
                  "这些镜的视频在成片合成之后又换过：S1、S2、S3、S4、S5、S6、S7、S8 等 12 镜", "这些镜的视频在成片合成之后又换过：S2",
                  "全集：成片自动验收没过「黑场」：0:02.0–0:04.5 有 2.5 秒黑场（镜 S2）——重新合成后再验收一次",
                  "读不出这个项目的交付设置，没法验收：delivery.fps must be a number", "还没有后期合成版——先合成它，再做自动验收"])
    assert len(texts) > 70, len(texts)
    i18n._compiled = None
    leaks = {text: i18n.tr(text, "en") for text in sorted(texts) if text and not _clean(i18n.tr(text, "en"))}
    assert not leaks, "\n".join(f"{zh} -> {en}" for zh, en in leaks.items())
