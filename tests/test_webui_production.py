"""Read-only production archives: media access, honest summaries and path boundaries."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from webui import deps
from webui.app import app
from webui.routers import episodes as episodes_router
from webui.routers import production as production_router
from webui.routers import project as project_router


EPISODE = "ARCHIVE-T"
BASE = f"/api/episodes/storyvideo/{EPISODE}"
client = TestClient(app)


@pytest.fixture
def archive(tmp_path, monkeypatch):
    content = tmp_path / "content" / "story_video"
    content.mkdir(parents=True)
    for module in (deps, episodes_router, project_router, production_router):
        monkeypatch.setattr(module, "PROJECT_ROOT", tmp_path)
    for module in (deps, episodes_router):
        monkeypatch.setattr(module, "STORYVIDEO_DIR", content)
    spec = {
        "id": EPISODE,
        "output_root": f"output/story_video/{EPISODE}",
        "title_zh": "山里的歌",
        "prompt_language": "zh",
        "production_archive": True,
        "subtitle": {"language": "zh"},
        "image_params": {"model": "@image", "aspect_ratio": "16:9"},
        "video_params": {"model": "@video", "resolution": "720p", "aspect_ratio": "16:9"},
        "cast": {"hill": {"kind": "scene", "block": "清晨的山坡。"}},
        "shots": [{"id": "S1", "dur": 4, "cast": ["hill"], "shot": "远景", "art": "山风吹草。",
                   "motion": "草叶摇动。", "lines": []}],
    }
    spec_file = content / f"{EPISODE}.json"
    spec_file.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    output = tmp_path / "output" / "story_video" / EPISODE
    (output / "manifests").mkdir(parents=True)
    return {"root": tmp_path, "output": output, "spec": spec_file}


def write_archive(archive, **updates):
    output = archive["output"]
    media = {
        "final": ("media/final.mp4", "video/mp4", b"synthetic final movie"),
        "audio": ("media/song.m4a", "audio/mp4", b"synthetic song"),
        "source": ("media/source.mp4", "video/mp4", b"synthetic source clip"),
        "edit": ("media/edit.mp4", "video/mp4", b"synthetic edited clip"),
        "frame": ("media/frame.png", "image/png", b"synthetic frame"),
        "reference": ("media/reference.jpg", "image/jpeg", b"synthetic reference"),
        "notes": ("documents/notes.md", "text/markdown", "风和草的剪辑记录。".encode()),
    }
    files = {}
    for key, (relative, mime, content) in media.items():
        path = output / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        files[key] = {"path": relative, "media_type": mime}
    manifest = {
        "schema_version": 1,
        "origin": "external",
        "title": "山里的歌",
        "stats": {"shot_count": 1, "task_count": 2, "total_credits": 12, "retake_count": 1},
        "final_file": "final",
        "audio_file": "audio",
        "shots": [{"id": "S1", "title": "草坡", "start": 0, "end": 3.2,
                   "video_file": "source", "edit_file": "edit", "frame_file": "frame",
                   "prompt": "山风先吹动前景的草，再掠过树梢。",
                   "model": "demo-video", "takes": [{"key": "take-a", "video_file": "source"}]}],
        "references": [{"id": "hill", "name": "山坡", "file": "reference"}],
        "documents": [{"id": "notes", "title": "剪辑记录", "file": "notes"}],
        "tasks": [{"key": "take-a", "model": "demo-video", "credits": 6},
                  {"key": "take-b", "model": "demo-video", "credits": 6}],
        "files": files,
    }
    manifest.update(updates)
    destination = output / "manifests" / "production.json"
    destination.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    return manifest


def test_missing_archive_is_explicit_and_does_not_create_ledger(archive):
    response = client.get(f"{BASE}/production")
    assert response.status_code == 200, response.text
    assert response.json() == {"exists": False}
    assert client.get(f"{BASE}/production/file/nope").status_code == 404
    assert not (archive["root"] / "output" / "story_video" / "storyvideo.sqlite3").exists()


def test_archive_urls_play_download_and_do_not_expose_file_paths(archive):
    write_archive(archive)
    response = client.get(f"{BASE}/production")
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["exists"] is True
    assert data["final_url"] == f"{BASE}/production/file/final"
    assert data["audio_url"] == f"{BASE}/production/file/audio"
    shot = data["shots"][0]
    assert shot["video_url"] == f"{BASE}/production/file/source"
    assert shot["edit_url"] == f"{BASE}/production/file/edit"
    assert shot["frame_url"] == f"{BASE}/production/file/frame"
    assert shot["takes"][0]["video_url"] == f"{BASE}/production/file/source"
    assert data["references"][0]["url"] == f"{BASE}/production/file/reference"
    assert data["documents"][0]["url"] == f"{BASE}/production/file/notes"
    assert "files" not in data
    assert '"path"' not in json.dumps(data)
    assert str(archive["root"]) not in response.text
    video = client.get(shot["video_url"])
    assert video.status_code == 200 and video.content == b"synthetic source clip"
    assert video.headers["content-type"].startswith("video/mp4")
    assert video.headers["x-content-type-options"] == "nosniff"
    assert video.headers["content-disposition"].startswith("inline")
    doc = client.get(data["documents"][0]["url"])
    assert doc.status_code == 200 and "剪辑记录" in doc.text
    assert not (archive["root"] / "output" / "story_video" / "storyvideo.sqlite3").exists()


def test_media_supports_browser_range_requests_for_seeking(archive):
    write_archive(archive)
    response = client.get(f"{BASE}/production/file/source", headers={"Range": "bytes=2-8"})
    assert response.status_code == 206, response.text
    assert response.content == b"synthetic source clip"[2:9]
    assert response.headers["content-range"] == "bytes 2-8/21"


def test_manifest_cannot_override_playback_urls_or_expose_machine_paths(archive):
    manifest = write_archive(archive)
    manifest["final_url"] = "https://example.invalid/untrusted-final.mp4"
    manifest["shots"][0]["video_url"] = "https://example.invalid/untrusted-source.mp4"
    manifest["shots"][0]["source_path"] = "private-machine-location"
    manifest["shots"][0]["takes"][0]["path"] = "private-take-location"
    (archive["output"] / "manifests" / "production.json").write_text(json.dumps(manifest), encoding="utf-8")
    response = client.get(f"{BASE}/production")
    assert response.status_code == 200, response.text
    assert response.json()["final_url"] == f"{BASE}/production/file/final"
    assert response.json()["shots"][0]["video_url"] == f"{BASE}/production/file/source"
    assert "example.invalid" not in response.text
    assert "private-machine-location" not in response.text
    assert "private-take-location" not in response.text


def test_project_detail_exposes_archive_summary_without_fake_approvals(archive):
    write_archive(archive)
    response = client.get(BASE)
    assert response.status_code == 200, response.text
    summary = response.json()["production_archive"]
    assert summary["exists"] is True
    assert {key: summary[key] for key in ("shot_count", "task_count", "total_credits", "retake_count")} == {
        "shot_count": 1, "task_count": 2, "total_credits": 12, "retake_count": 1,
    }
    assert response.json().get("final_qc_decision") is None
    assert not (archive["root"] / "output" / "story_video" / "storyvideo.sqlite3").exists()


@pytest.mark.parametrize("body", ["{not-json", "[]", '{"schema_version":999,"files":{}}'])
def test_corrupt_or_unsupported_archive_returns_actionable_error(archive, body):
    (archive["output"] / "manifests" / "production.json").write_text(body, encoding="utf-8")
    response = client.get(f"{BASE}/production")
    assert response.status_code == 400, response.text
    assert response.json().get("detail")
    assert str(archive["root"]) not in response.text


def test_missing_media_has_no_broken_preview_link(archive):
    manifest = write_archive(archive)
    (archive["output"] / manifest["files"]["source"]["path"]).unlink()
    response = client.get(f"{BASE}/production")
    assert response.status_code == 200, response.text
    assert response.json()["shots"][0]["video_url"] is None
    assert client.get(f"{BASE}/production/file/source").status_code == 404
    assert client.get(f"{BASE}/production/file/unknown").status_code == 404


@pytest.mark.parametrize("relative", [
    "../outside.mp4", "media/../source.mp4", "media\\source.mp4",
    "C:/example/video.mp4", "C:relative.mp4", "//example/share/video.mp4", "\\\\example\\share\\video.mp4",
])
def test_media_paths_cannot_escape_or_use_platform_specific_path_spellings(archive, relative):
    (archive["output"].parent / "outside.mp4").write_bytes(b"outside project")
    (archive["output"] / "source.mp4").write_bytes(b"inside but forbidden dot-dot spelling")
    write_archive(archive, files={"source": {"path": relative, "media_type": "video/mp4"}})
    assert client.get(f"{BASE}/production/file/source").status_code == 404
    response = client.get(f"{BASE}/production")
    assert response.status_code == 200, response.text
    assert response.json()["shots"][0]["video_url"] is None


def test_absolute_existing_file_is_not_served(archive, tmp_path):
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"private bytes outside output")
    write_archive(archive, files={"source": {"path": outside.as_posix(), "media_type": "video/mp4"}})
    assert client.get(f"{BASE}/production/file/source").status_code == 404


def test_symlink_cannot_escape_project_output(archive, tmp_path):
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"private bytes outside output")
    link = archive["output"] / "linked.mp4"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("The operating system does not permit symlinks for this test user")
    write_archive(archive, files={"source": {"path": "linked.mp4", "media_type": "video/mp4"}})
    assert client.get(f"{BASE}/production/file/source").status_code == 404


@pytest.mark.parametrize("mime", [
    "text/html", "application/xhtml+xml", "image/svg+xml", "text/javascript", "application/javascript",
])
def test_archive_cannot_serve_executable_content_as_same_origin_media(archive, mime):
    write_archive(archive, files={"source": {"path": "media/source.mp4", "media_type": mime}})
    assert client.get(f"{BASE}/production/file/source").status_code == 404
    response = client.get(f"{BASE}/production")
    assert response.status_code == 200, response.text
    assert response.json()["shots"][0]["video_url"] is None


def test_archive_rejects_mutations_without_touching_manifest_or_ledger(archive):
    write_archive(archive)
    before = (archive["output"] / "manifests" / "production.json").read_bytes()
    for method in ("post", "put", "patch", "delete"):
        response = getattr(client, method)(f"{BASE}/production")
        assert response.status_code == 409, response.text
    assert (archive["output"] / "manifests" / "production.json").read_bytes() == before
    assert not (archive["root"] / "output" / "story_video" / "storyvideo.sqlite3").exists()


@pytest.mark.parametrize("method, suffix", [
    ("post", "/generate"), ("post", "/prepare"), ("post", "/import-legacy"),
    ("post", "/review"), ("post", "/post"), ("put", "/cast/hill"),
    ("delete", "/cast/hill"),
])
def test_archive_cannot_enter_native_generation_or_review_flow(archive, method, suffix):
    write_archive(archive)
    response = getattr(client, method)(BASE + suffix)
    assert response.status_code == 409, response.text
    assert not (archive["root"] / "output" / "story_video" / "storyvideo.sqlite3").exists()


def test_archive_guard_does_not_block_normal_project_preparation(archive):
    spec = json.loads(archive["spec"].read_text(encoding="utf-8"))
    spec.pop("production_archive")
    archive["spec"].write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    response = client.post(f"{BASE}/prepare")
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "prepared"
