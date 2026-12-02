"""发布稿（人工发布包）：平台约束表、spec 的 publish 块（不进提示词 / 不进 source_hash）、本机检查、审核标记、
AI 起草（替身模型，1 次请求）、交付包里的发布目录，以及接口层与英文规则。

文本模型一律是替身（假 ``scriptgen._dispatch``）；成片是用 ffmpeg lavfi 现场合成的小视频，不放任何真实媒体与真实平台数据。
"""

from __future__ import annotations

import copy
import json
import shutil
import subprocess
import threading
import time
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from storyvideo import publish as P
from storyvideo import scriptgen
from storyvideo.prompts import compile_frame_prompt, compile_video_prompt
from storyvideo.runtime import StoryVideoRunner, frame_request_data, make_step_id, video_request_data
from storyvideo.spec import SpecError, load_spec, normalize_spec, stable_json_hash
from webui import deps, i18n
from webui import export as export_lib
from webui.app import app
from webui.problems import problem_card
from webui.routers import episodes as episodes_router
from webui.routers import export as export_router
from webui.routers import post as post_router
from webui.routers import publish as publish_router

client = TestClient(app)
EID = "PUB-T"
ROOT = Path(__file__).resolve().parents[1]
needs_ffmpeg = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="需要 ffmpeg / ffprobe")


def raw_spec(**extra) -> dict:
    spec = {
        "id": EID, "output_root": f"output/story_video/{EID}", "prompt_language": "zh",
        "title_zh": "迟到的那封信", "logline": "她以为烧掉的信，又回到了门口。",
        "frame_style": "x", "scene_anchor": "y", "camera": "z", "neg": "n",
        "subtitle": {"language": "zh"},
        "cast": {"a": {"name": "林夏", "block": "A：黑发。"}},
        "shots": [
            {"id": "S1", "dur": 4, "cast": ["a"], "shot": "中景", "art": "a", "motion": "m",
             "lines": [{"who": "a", "zh": "这封信不是早就烧了吗？"}]},
            {"id": "S2", "dur": 4, "cast": ["a"], "shot": "近景", "art": "a", "motion": "m", "lines": []},
        ],
    }
    spec.update(extra)
    return spec


def publish_block(**platforms) -> dict:
    return {"platforms": platforms}


DOUYIN_OK = {"title": "烧掉的信又回来了", "description": "凌晨一点，门口多了一封信。", "tags": ["短剧", "悬疑"]}


# ---------------------------------------------------------------- 1. 平台约束表


def test_table_marks_every_number_with_basis_and_confidence_and_leaves_unsure_ones_blank():
    table = P.load_table()
    assert "经验值" in table["meta"]["note"] and "以平台发布页当时的提示为准" in table["meta"]["note"]
    assert "没有向任何平台核实" in table["meta"]["basis"]
    assert {"douyin", "kuaishou", "shipinhao", "xiaohongshu", "bilibili", "youtube_shorts", "tiktok", "other"} <= set(P.platform_ids())
    filled = blank = 0
    for row in table["platforms"]:
        assert P.PLATFORM_ID_RE.fullmatch(row["id"]) and row["label"] and row["title"] in P.TITLE_MODES and row["structure_basis"]
        assert set(row["limits"]) == set(P.LIMIT_KEYS)
        for key, item in row["limits"].items():
            assert item["basis"], (row["id"], key)   # 每一项都说得出依据——包括「为什么没填」
            if item["value"] is None:
                assert item["confidence"] == "未填", (row["id"], key)
                blank += 1
            else:
                assert item["confidence"] in ("高", "中", "低"), (row["id"], key)
                assert P.clean_limit(key, item["value"]) == item["value"]
                filled += 1
    assert filled and blank > filled   # 拿不准的宁可不填：空着的比填了的多
    # 「其他平台」没有任何预设
    assert all(item["value"] is None for item in P.platform("other")["limits"].values())


def test_table_file_ships_with_the_bundle_and_bad_table_is_not_cached(tmp_path, monkeypatch):
    assert '"skills/ai-short-film/scripts/publish_platforms.json",' in (ROOT / "desktop" / "bundle_manifest.py").read_text(encoding="utf-8")
    assert P.TABLE_PATH.is_file() and P.TABLE_PATH.as_posix().endswith("skills/ai-short-film/scripts/publish_platforms.json")
    path = tmp_path / "table.json"
    monkeypatch.setattr(P, "TABLE_PATH", path)
    assert P.platforms() == [] and P.table_payload() is None
    with pytest.raises(P.PublishError, match="平台约束表读不出来"):
        P.load_table()
    # 表坏的时候：稿子照样能过形状校验（不认平台名），检查什么都不查
    assert P.validate(publish_block(douyin={"title": "x"})) == []
    assert P.check_platform("douyin", {"title": "字" * 500}) == []
    path.write_text(json.dumps({"platforms": [{"id": "demo", "label": "演示", "limits": {"title_max": {"value": 5}}}]}), encoding="utf-8")
    assert P.platform_ids() == ["demo"] and P.effective_limits("demo")["title_max"] == 5   # 读失败没被记住，修好就能读


# ---------------------------------------------------------------- 2. 发布块：校验、清洗、不进提示词与指纹


def test_validate_accepts_good_blocks_and_names_what_is_wrong():
    assert P.validate(None) == []
    good = publish_block(douyin={**DOUYIN_OK, "cover": {"kind": "frame", "shot": "S1"}, "memo": "周五晚八点发",
                                 "limits": {"title_max": 40, "tags_max": None, "video_aspects": ["9:16", "3:4"]},
                                 "reviewed": {"hash": "abc", "at": "2026-01-01T00:00:00+08:00"}},
                         bilibili={"cover": {"kind": "poster"}}, other={})
    assert P.validate(good) == []
    bad = P.validate({"platforms": {
        "douyin": {"title": 1, "tags": "x", "cover": {"kind": "x"}, "limits": {"title_max": -1, "video_aspects": ["a"], "zzz": 1,
                                                                             "video_max_seconds": "x"}, "reviewed": 1, "bad": 1},
        "Weibo": {}, "weibo": {}, "kuaishou": []}, "x": 1})
    text = "；".join(bad)
    for needle in ("publish 里不认识的字段：x", "publish.platforms.douyin 里不认识的字段：bad", "publish.platforms.douyin.title 要是文字",
                   "publish.platforms.douyin.tags 要是文字数组", "publish.platforms.douyin.cover 要是", "limits 里不认识的键：zzz",
                   "limits.title_max 要是正整数", "limits.video_aspects 要是画幅数组", "limits.video_max_seconds 要是大于 0 的秒数",
                   "publish.platforms.douyin.reviewed 要是", "平台 id「Weibo」不合法", "不认识的平台「weibo」", "publish.platforms.kuaishou 必须是对象"):
        assert needle in text, needle
    assert P.validate([]) == ["publish 必须是对象：{platforms: {平台: 发布稿}}"]
    assert P.validate({"platforms": []}) == ["publish.platforms 必须是对象：{平台: 发布稿}"]


def test_clean_block_strips_hash_signs_and_never_trusts_a_client_sent_review_mark():
    previous = publish_block(douyin={"title": "旧", "reviewed": {"hash": "kept", "at": "t"}})
    incoming = publish_block(
        douyin={"title": "新标题", "description": "  ", "tags": ["#短剧", " ＃悬疑 ", "", "#"], "cover": {"kind": "frame", "shot": " S1 "},
                "limits": {}, "reviewed": {"hash": "forged", "at": "t"}},
        bilibili={"reviewed": {"hash": "forged", "at": "t"}}, kuaishou={})
    cleaned = P.clean_block(incoming, previous)
    assert cleaned["platforms"]["douyin"] == {"title": "新标题", "tags": ["短剧", "悬疑"], "cover": {"kind": "frame", "shot": "S1"},
                                              "reviewed": {"hash": "kept", "at": "t"}}
    assert cleaned["platforms"]["bilibili"] == {} and cleaned["platforms"]["kuaishou"] == {}   # 选了平台但还没写字：留着，审核标记不认
    assert P.clean_block({"platforms": {}}) is None and P.clean_block(None) is None


def test_publish_block_never_touches_source_hash_prompts_or_request_fingerprints(tmp_path):
    plain = normalize_spec(raw_spec(), project_root=tmp_path)
    with_block = normalize_spec(raw_spec(publish=publish_block(douyin=DOUYIN_OK)), project_root=tmp_path)
    edited = normalize_spec(raw_spec(publish=publish_block(douyin={**DOUYIN_OK, "title": "换了个标题"}, bilibili={"title": "b"})),
                            project_root=tmp_path)
    assert plain["source_hash"] == with_block["source_hash"] == edited["source_hash"] == stable_json_hash(raw_spec())
    assert with_block["publish"] == publish_block(douyin=DOUYIN_OK)   # 块本身原样留在归一化结果里
    for sid in ("S1", "S2"):
        assert compile_frame_prompt(plain, sid) == compile_frame_prompt(edited, sid)
        assert compile_video_prompt(plain, sid) == compile_video_prompt(edited, sid)
        assert frame_request_data(plain, sid) == frame_request_data(edited, sid)
        assert video_request_data(plain, sid) == video_request_data(edited, sid)
    assert [s["source_hash"] for s in plain["shots"]] == [s["source_hash"] for s in edited["shots"]]
    with pytest.raises(SpecError, match="publish.platforms.douyin.title 要是文字"):
        normalize_spec(raw_spec(publish=publish_block(douyin={"title": 3})), project_root=tmp_path)


# ---------------------------------------------------------------- 3. 检查（只做能数的）


def _texts(warnings: list[str]) -> str:
    return "\n".join(warnings)


def test_check_counts_title_description_and_tags_against_the_table():
    entry = {"title": "她" * 34, "description": "简" * 990, "tags": ["短剧", "反 转", "短剧", "悬疑"]}
    out = _texts(P.check_platform("douyin", entry))
    assert "全集：发布稿（抖音）标题 34 字，超过上限 30 字——删掉 4 字" in out
    # 抖音的话题写在简介里：990 + 1 + len("#短剧 #反 转 #短剧 #悬疑")
    assert f"简介加话题标签共 {990 + 1 + len('#短剧 #反 转 #短剧 #悬疑')} 字，超过上限 1000 字" in out
    assert "话题标签「反 转」里有空格或井号" in out and "话题标签「短剧」写了两遍" in out
    assert "话题标签" in out and "个，超过上限" not in out   # 抖音的标签数量上限表里没填：不查
    # B站：标题必填、标签有单独一栏（不算进简介）、数量与单个字数都有上限
    bili = _texts(P.check_platform("bilibili", {"description": "简" * 1999, "tags": ["a" * 21] + [f"t{i}" for i in range(10)]}))
    assert "发布稿（B站）还没写标题" in bili and "话题标签 11 个，超过上限 10 个——删掉 1 个" in bili
    assert "话题标签「" + "a" * 21 + "」有 21 字，超过单个标签的上限 20 字" in bili
    assert "简介" not in bili.replace("简介或", "")   # 1999 字没超 2000，标签不算进去
    # 视频号的短标题有下限；可选，不填不报
    assert "标题 3 字，不到下限 6 字" in _texts(P.check_platform("shipinhao", {"title": "三个字", "description": "x"}))
    assert P.check_platform("shipinhao", {"description": "x"}) == []
    # 没有单独标题栏的平台不查标题
    assert P.check_platform("tiktok", {"title": "字" * 500, "description": "x"}) == []
    # 一个字都没写：只报「还是空的」
    assert P.check_platform("kuaishou", {"memo": "只有备注"}) == ["全集：发布稿（快手）还是空的——写上标题、简介或话题标签，或点「AI 起草」先出一份草稿"]
    assert P.check_platform("douyin", DOUYIN_OK) == []


def test_check_final_aspect_duration_and_cover():
    vertical = {"width": 1080, "height": 1920, "duration": 61.2}
    assert P.check_platform("douyin", DOUYIN_OK, final=vertical) == []
    assert P.check_platform("douyin", DOUYIN_OK, final={"width": 1088, "height": 1920, "duration": 5}) == []   # 取整差不算
    wide = _texts(P.check_platform("douyin", DOUYIN_OK, final={"width": 1920, "height": 1080, "duration": 5}))
    assert "成片画幅 1920×1080，不在这个平台推荐的 9:16 里" in wide and "这只是推荐，平台不一定拒收" in wide
    shorts = {"title": "t", "description": "d"}
    assert "成片 200.0 秒，超过这个平台的时长上限 180 秒" in _texts(P.check_platform("youtube_shorts", shorts, final={**vertical, "duration": 200}))
    assert P.check_platform("youtube_shorts", shorts, final={**vertical, "duration": 180.0}) == []
    # 量不出宽高时长（ffprobe 用不了）：两项都不查
    assert P.check_platform("youtube_shorts", shorts, final={"width": None, "height": None, "duration": None}) == []
    assert "选的封面文件不在了" in _texts(P.check_platform("douyin", DOUYIN_OK, cover={"exists": False}))
    red = _texts(P.check_platform("xiaohongshu", DOUYIN_OK, cover={"exists": True, "width": 1080, "height": 1920}))
    assert "封面画幅 1080×1920，不在这个平台推荐的 3:4 里" in red
    assert P.check_platform("xiaohongshu", DOUYIN_OK, cover={"exists": True, "width": 1080, "height": 1440}) == []
    assert P.check_platform("douyin", DOUYIN_OK, cover={"exists": True, "width": 100, "height": 100}) == []   # 抖音封面比例没填：不查


def test_project_overrides_replace_or_switch_off_a_limit():
    long_title = {"title": "她" * 34, "description": "x"}
    assert P.check_platform("douyin", long_title)
    assert P.check_platform("douyin", {**long_title, "limits": {"title_max": 40}}) == []      # 平台发布页说 40：按它来
    assert P.check_platform("douyin", {**long_title, "limits": {"title_max": None}}) == []    # null = 不检查
    assert P.effective_limits("douyin", {"limits": {"title_max": None}})["title_max"] is None
    assert P.effective_limits("douyin", {"limits": {"title_max": 40}})["description_max"] == 1000   # 没覆盖的仍用表里的
    assert "超过上限 5 字" in _texts(P.check_platform("other", {"title": "一二三四五六", "limits": {"title_max": 5}}))
    assert "成片 9.0 秒，不到这个平台的时长下限 15 秒" in _texts(P.check_platform(
        "other", {"title": "x", "limits": {"video_min_seconds": 15}}, final={"width": 1080, "height": 1920, "duration": 9}))


def test_every_warning_becomes_a_publish_problem_card():
    tricky = {"title": "她" * 34, "description": "x", "tags": ["播客", "镜头 运镜", "台词"]}   # 标签里故意放别的分类的关键词
    for warning in P.check_platform("douyin", tricky, final={"width": 1920, "height": 1080, "duration": 3}, cover={"exists": False}):
        card = problem_card(warning)
        assert card["kind"] == "publish" and card["scope"] == "episode" and card["impact"].startswith("发布稿（抖音）") and card["fix"]


# ---------------------------------------------------------------- 4. 审核标记：稿子 / 封面 / 成片任何一样变了就失效


def test_review_hash_follows_copy_cover_and_final_but_not_limits():
    base = P.review_hash("douyin", DOUYIN_OK, cover_sha="c1", final_sha="f1")
    assert base == P.review_hash("douyin", {**DOUYIN_OK, "title": DOUYIN_OK["title"] + "  ", "tags": ["#短剧", "悬疑"]}, cover_sha="c1", final_sha="f1")
    assert base == P.review_hash("douyin", {**DOUYIN_OK, "limits": {"title_max": 99}, "reviewed": {"hash": "x"}}, cover_sha="c1", final_sha="f1")
    changed = [
        P.review_hash("douyin", {**DOUYIN_OK, "title": "改了"}, cover_sha="c1", final_sha="f1"),
        P.review_hash("douyin", {**DOUYIN_OK, "description": "改了"}, cover_sha="c1", final_sha="f1"),
        P.review_hash("douyin", {**DOUYIN_OK, "tags": ["短剧"]}, cover_sha="c1", final_sha="f1"),
        P.review_hash("douyin", {**DOUYIN_OK, "memo": "加了备注"}, cover_sha="c1", final_sha="f1"),
        P.review_hash("douyin", {**DOUYIN_OK, "cover": {"kind": "poster"}}, cover_sha="c1", final_sha="f1"),
        P.review_hash("douyin", DOUYIN_OK, cover_sha="c2", final_sha="f1"),
        P.review_hash("douyin", DOUYIN_OK, cover_sha="c1", final_sha="f2"),
        P.review_hash("douyin", DOUYIN_OK, cover_sha="c1", final_sha=None),
        P.review_hash("kuaishou", DOUYIN_OK, cover_sha="c1", final_sha="f1"),
    ]
    assert base not in changed and len(set(changed)) == len(changed)


# ---------------------------------------------------------------- 5. 接口


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("STORYSTUDIO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("STORYSTUDIO_SETTINGS", str(tmp_path / "home" / "settings.json"))
    content = tmp_path / "content" / "story_video"
    content.mkdir(parents=True)
    for module in (deps, episodes_router, post_router, publish_router, export_router):
        monkeypatch.setattr(module, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(deps, "STORYVIDEO_DIR", content)
    monkeypatch.setattr(episodes_router, "STORYVIDEO_DIR", content)
    return tmp_path


def write(root: Path, **extra) -> Path:
    path = root / "content" / "story_video" / f"{EID}.json"
    path.write_text(json.dumps(raw_spec(**extra), ensure_ascii=False), encoding="utf-8")
    return path


def out_dir(root: Path) -> Path:
    return root / "output" / "story_video" / EID


@pytest.fixture(scope="module")
def tiny_videos(tmp_path_factory) -> dict[str, bytes]:
    """两条内容不同的 1 秒竖屏小视频（lavfi 现场合成）：当成片与「重新合成后的成片」。"""

    folder = tmp_path_factory.mktemp("publish-kit-media")
    out: dict[str, bytes] = {}
    for name, color, seconds in (("a", "black", 1), ("b", "red", 2)):
        target = folder / f"{name}.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c={color}:s=270x480:d={seconds}:r=10", "-pix_fmt", "yuv420p",
                        str(target)], check=True, capture_output=True)
        out[name] = target.read_bytes()
    assert len(out["a"]) != len(out["b"])
    return out


def png(path: Path, size: tuple[int, int], color: str = "navy") -> None:
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path)


def put_publish(block: dict):
    return client.put(f"/api/episodes/storyvideo/{EID}/post-layers", json={"publish": block})


def get_publish() -> dict:
    resp = client.get(f"/api/episodes/storyvideo/{EID}/publish")
    assert resp.status_code == 200, resp.text
    return resp.json()


def review(platform: str, reviewed: bool = True):
    return client.post(f"/api/episodes/storyvideo/{EID}/publish/review", json={"platform": platform, "reviewed": reviewed})


def test_get_on_a_project_without_publish_block_is_empty_and_changes_nothing(project):
    path = write(project)
    before = path.read_bytes()
    body = get_publish()
    assert body["platforms"] == {} and body["states"] == {} and body["final"] is None and body["draft"] is None
    assert body["locked"] is False and body["table_error"] == "" and body["task_id"] is None
    assert [p["id"] for p in body["table"]["platforms"]][:2] == ["douyin", "kuaishou"]
    assert body["table"]["platforms"][0]["limits"]["title_max"] == {"value": 30, "confidence": "中", "basis": body["table"]["platforms"][0]["limits"]["title_max"]["basis"]}
    assert "经验值" in body["table"]["note"] and body["cost_note"] == "发 1 次文本模型请求"
    assert body["covers"] == {"poster": {"available": False, "url": None}, "frames": []}
    assert path.read_bytes() == before and not out_dir(project).exists()
    assert client.get("/api/episodes/storyvideo/NOPE/publish").status_code == 404


def test_put_saves_through_post_layers_and_get_reports_counts_and_problem_cards(project):
    path = write(project)
    resp = put_publish(publish_block(
        douyin={"title": "她" * 34, "description": "凌晨一点。", "tags": ["#短剧", "悬疑"], "memo": "周五发",
                "reviewed": {"hash": "forged", "at": "t"}},
        bilibili={}))
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "saved" and resp.json()["changed_keys"] == ["publish"]
    saved = json.loads(path.read_text(encoding="utf-8"))["publish"]
    assert saved["platforms"]["douyin"] == {"title": "她" * 34, "description": "凌晨一点。", "tags": ["短剧", "悬疑"], "memo": "周五发"}
    assert saved["platforms"]["bilibili"] == {}
    body = get_publish()
    douyin = body["states"]["douyin"]
    assert douyin["status"] == "has_problems" and douyin["status_text"] == "有未解决的检查问题" and douyin["reviewed"] is False
    assert douyin["counts"] == {"title": 34, "description": 5 + 1 + len("#短剧 #悬疑"), "tags": 2}
    assert douyin["limits"]["title_max"] == 30 and douyin["cover"] is None and douyin["cover_url"] is None
    assert [c["kind"] for c in douyin["problems"]] == ["publish"] and "标题 34 字，超过上限 30 字" in douyin["problems"][0]["impact"]
    assert body["states"]["bilibili"]["problems"][0]["impact"] == "发布稿（B站）还是空的"
    assert "reviewed" not in body["platforms"]["douyin"] and list(body["states"]) == ["douyin", "bilibili"]
    # 改上限（平台发布页说 40）→ 问题消失，状态回到待审核；空的 platforms = 整块删掉
    assert put_publish(publish_block(douyin={**saved["platforms"]["douyin"], "limits": {"title_max": 40}})).status_code == 200
    state = get_publish()["states"]["douyin"]
    assert state["problems"] == [] and state["status"] == "pending_review" and state["status_text"] == "待审核"
    assert put_publish({"platforms": {}}).status_code == 200
    assert "publish" not in json.loads(path.read_text(encoding="utf-8"))


def test_put_rejects_bad_shapes_and_unknown_cover_shots_without_writing(project):
    path = write(project)
    before = path.read_bytes()
    bad = put_publish(publish_block(douyin={"title": 3}))
    assert bad.status_code == 400 and "publish.platforms.douyin.title 要是文字" in bad.json()["detail"]
    unknown = put_publish(publish_block(weibo={"title": "x"}))
    assert unknown.status_code == 400 and "不认识的平台「weibo」" in unknown.json()["detail"]
    shot = put_publish(publish_block(douyin={"title": "x", "cover": {"kind": "frame", "shot": "../S9"}}))
    assert shot.status_code == 400 and "cover 的 shot「../S9」不是本集的镜号" in shot.json()["detail"]
    assert path.read_bytes() == before


@needs_ffmpeg
def test_review_mark_goes_stale_when_copy_cover_or_final_changes(project, tiny_videos):
    path = write(project)
    out = out_dir(project)
    png(out / "01_frames" / "S1.png", (270, 480))
    png(out / "01_frames" / "S2.png", (270, 480), "maroon")
    assert put_publish(publish_block(douyin={**DOUYIN_OK, "cover": {"kind": "frame", "shot": "S1"}})).status_code == 200

    # 还没有成片：不让标
    refused = review("douyin")
    assert refused.status_code == 400 and "还没有成片" in refused.json()["detail"]
    assert review("bilibili").status_code == 404
    final = out / f"{EID}_final.mp4"
    final.write_bytes(tiny_videos["a"])

    body = review("douyin").json()
    state = body["states"]["douyin"]
    assert state["reviewed"] is True and state["stale"] is False and state["status"] == "ready"
    assert state["status_text"] == "已审核，可以拿去提交" and state["reviewed_at"]
    assert body["final"] == {"kind": "final", "file": f"{EID}_final.mp4", "width": 270, "height": 480, "duration": pytest.approx(1.0, abs=0.2)}
    assert state["cover"] == {"kind": "frame", "shot": "S1", "source": "S1 首帧", "exists": True, "width": 270, "height": 480}
    assert state["cover_url"] == f"/api/episodes/storyvideo/{EID}/artifact/frame/S1"
    mark = json.loads(path.read_text(encoding="utf-8"))["publish"]["platforms"]["douyin"]["reviewed"]
    assert set(mark) == {"hash", "at"} and len(mark["hash"]) == 64

    def state_now() -> dict:
        return get_publish()["states"]["douyin"]

    def saved_entry() -> dict:
        return {k: v for k, v in json.loads(path.read_text(encoding="utf-8"))["publish"]["platforms"]["douyin"].items() if k != "reviewed"}

    # 1) 稿子改了 → 待重新审核；改回去 → 标记又对上了（哈希只看内容）
    assert put_publish(publish_block(douyin={**saved_entry(), "title": "换个标题"})).status_code == 200
    stale = state_now()
    assert stale["reviewed"] is False and stale["stale"] is True and stale["status"] == "pending_review"
    assert stale["status_text"] == "审核之后改过，待重新审核"
    assert put_publish(publish_block(douyin={**saved_entry(), "title": DOUYIN_OK["title"]})).status_code == 200
    assert state_now()["reviewed"] is True
    # 2) 只改上限：不算改稿，审核不失效
    assert put_publish(publish_block(douyin={**saved_entry(), "limits": {"title_max": 25}})).status_code == 200
    assert state_now()["reviewed"] is True
    # 3) 封面换了一镜 → 失效；重新审核 → 通过
    assert put_publish(publish_block(douyin={**saved_entry(), "cover": {"kind": "frame", "shot": "S2"}})).status_code == 200
    assert state_now()["stale"] is True
    assert review("douyin").json()["states"]["douyin"]["reviewed"] is True
    # 4) 封面文件本身重出了（同一镜、内容不同）→ 失效
    png(out / "01_frames" / "S2.png", (270, 484), "olive")
    assert state_now()["stale"] is True
    assert review("douyin").json()["states"]["douyin"]["status"] == "ready"
    # 5) 成片重新合成了 → 失效
    final.write_bytes(tiny_videos["b"])
    assert state_now()["stale"] is True and state_now()["status_text"] == "审核之后改过，待重新审核"
    assert review("douyin").json()["states"]["douyin"]["reviewed"] is True
    # 6) 撤销审核
    undone = review("douyin", reviewed=False).json()["states"]["douyin"]
    assert undone["reviewed"] is False and undone["stale"] is False and undone["status_text"] == "待审核"
    assert "reviewed" not in json.loads(path.read_text(encoding="utf-8"))["publish"]["platforms"]["douyin"]
    # 空稿子不让标
    assert put_publish(publish_block(douyin=saved_entry(), kuaishou={})).status_code == 200
    empty = review("kuaishou")
    assert empty.status_code == 400 and "还是空的" in empty.json()["detail"]


@needs_ffmpeg
def test_review_with_open_problems_is_recorded_but_status_stays_has_problems(project, tiny_videos):
    write(project)
    (out_dir(project)).mkdir(parents=True)
    (out_dir(project) / f"{EID}_final.mp4").write_bytes(tiny_videos["a"])
    assert put_publish(publish_block(douyin={"title": "她" * 34, "description": "x"})).status_code == 200
    state = review("douyin").json()["states"]["douyin"]
    assert state["reviewed"] is True and state["status"] == "has_problems" and state["status_text"] == "有未解决的检查问题"


def test_frozen_project_can_edit_publish_without_amend_or_touching_assembly(project):
    path = write(project, publish=publish_block(douyin=DOUYIN_OK))   # 冻结时就已经写了发布稿
    with StoryVideoRunner(project) as runner:
        runner.prepare(EID)
        assembly = runner.store.get_job(EID, make_step_id("assembly"))["request_hash"]
        input_hash = runner.store.require_run(EID)["input_hash"]
    snapshot = out_dir(project) / "manifests" / "episode.snapshot.json"
    frozen = snapshot.read_bytes()
    assert "publish" not in json.loads(frozen)   # 快照里不留发布稿：它的 hash 要跟 source_hash 对得上
    assert client.get(f"/api/episodes/storyvideo/{EID}").json()["locked"] is True

    resp = put_publish(publish_block(douyin={**DOUYIN_OK, "title": "冻结之后改的标题"}, bilibili={"title": "B 站版"}))
    assert resp.status_code == 200, resp.text
    # amend 照走，但它看不出任何差别（发布稿不进 source_hash）；接口仍然回「已保存」
    assert resp.json()["locked"] is True and resp.json()["status"] == "saved" and resp.json()["changed_keys"] == ["publish"]
    assert resp.json()["amend"] == {"run_id": EID, "status": "unchanged", "changed_keys": []}
    assert json.loads(path.read_text(encoding="utf-8"))["publish"]["platforms"]["douyin"]["title"] == "冻结之后改的标题"
    assert snapshot.read_bytes() == frozen
    with StoryVideoRunner(project) as runner:
        assert runner.status(EID)["run_id"] == EID          # 没有「项目文件在冻结后被改过」
        assert runner.store.get_job(EID, make_step_id("assembly"))["request_hash"] == assembly
        assert runner.store.require_run(EID)["input_hash"] == input_hash
    assert deps.freeze_state(load_spec(EID, project_root=project))["mismatch"] is None
    assert get_publish()["locked"] is True
    # 发布稿没有把冻结检查弄松：别的字段在冻结之后被改，照旧报「项目文件被改过」
    before = path.read_bytes()
    raw = json.loads(before)
    raw["neg"] = "changed"
    path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    assert deps.freeze_state(load_spec(EID, project_root=project))["mismatch"] == "source_changed"
    path.write_bytes(before)


# ---------------------------------------------------------------- 6. AI 起草（替身模型）


def fake_dispatch(monkeypatch, answer, gate=None):
    seen: dict = {}

    def _fake(system_prompt, user_prompt, *, json_schema):
        seen.update(system=system_prompt, user=user_prompt, schema=json_schema, calls=seen.get("calls", 0) + 1)
        if gate is not None:
            gate.wait(10)
        return copy.deepcopy(answer), None, 321, "settings"

    monkeypatch.setattr(scriptgen, "_dispatch", _fake)
    monkeypatch.setattr(scriptgen, "scriptgen_backend", lambda: "settings")   # 接口起任务前先查文本模型配没配
    return seen


def wait_task(task_id: str, timeout: float = 20.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        record = client.get(f"/api/tasks/{task_id}").json()
        if record.get("status") in ("succeeded", "failed"):
            return record
        time.sleep(0.05)
    raise AssertionError("task did not finish")


def start_draft(platforms: list[str]):
    return client.post(f"/api/episodes/storyvideo/{EID}/publish/draft", json={"platforms": platforms})


ANSWER = {"platforms": [
    {"id": "douyin", "title": "信" * 40, "description": "她以为烧掉的信，又回到了门口。", "tags": ["#短剧", "悬疑", 7]},
    {"id": "bilibili", "title": "迟到的那封信", "description": "一封不该出现的信。", "tags": ["短剧"]},
    {"id": "xiaohongshu", "title": "没人要的平台", "description": "x", "tags": []},      # 没要它：丢掉
    {"id": "tiktok", "title": 5, "description": "x", "tags": []},                        # 形状不对：这一份不要
]}


def test_draft_sends_exactly_one_request_and_only_writes_the_draft_file(project, monkeypatch):
    path = write(project, publish=publish_block(douyin={"title": "人写的标题", "limits": {"title_max": 35}}))
    before = path.read_bytes()
    seen = fake_dispatch(monkeypatch, ANSWER)
    assert start_draft([]).status_code == 400 and start_draft(["nope"]).status_code == 400
    resp = start_draft(["tiktok", "bilibili", "douyin", "douyin"])
    assert resp.status_code == 200, resp.text
    assert resp.json()["platforms"] == ["douyin", "bilibili", "tiktok"] and resp.json()["cost_note"] == "发 1 次文本模型请求"
    record = wait_task(resp.json()["task_id"])
    assert record["status"] == "succeeded" and record["kind"] == "publish-draft" and record["module"] == "drama"
    assert record["result"]["platforms"] == ["douyin", "bilibili"] and record["result"]["missing"] == ["tiktok"]
    assert seen["calls"] == 1                                   # 恰好一次请求，缺了一个平台也不补发
    assert path.read_bytes() == before                          # 不写项目文件：人写的标题还在
    # 提示词：剧名、梗概、带角色名的台词、每个平台当前生效的上限（抖音标题被项目覆盖成 35）
    assert "剧名：迟到的那封信" in seen["user"] and "林夏：这封信不是早就烧了吗？" in seen["user"]
    assert "- douyin（抖音）：标题不超过 35 字" in seen["user"] and "- tiktok（TikTok）：没有单独的标题栏" in seen["user"]
    assert "不交代结局" in seen["system"] and "不会替你截断" in seen["system"] and seen["schema"] == P.DRAFT_JSON_SCHEMA
    saved = json.loads((out_dir(project) / "manifests" / "publish_draft.json").read_text(encoding="utf-8"))
    assert saved["platforms"]["douyin"] == {"title": "信" * 40, "description": "她以为烧掉的信，又回到了门口。", "tags": ["短剧", "悬疑"]}
    assert saved["requested"] == ["douyin", "bilibili", "tiktok"] and saved["usage_tokens"] == 321

    draft = get_publish()["draft"]
    assert draft["stale"] is False and draft["note"] == "" and draft["missing"] == ["tiktok"]
    assert draft["platforms"]["douyin"]["title"] == "信" * 40    # 超限也不截断
    assert [c["impact"] for c in draft["platforms"]["douyin"]["problems"]] == ["发布稿（抖音）标题 40 字，超过上限 35 字"]   # 由程序标出来
    assert draft["platforms"]["bilibili"]["problems"] == []
    # 剧本改了 → 草稿标成「按旧剧本写的」
    write(project, title_zh="改了剧名")
    stale = get_publish()["draft"]
    assert stale["stale"] is True and stale["note"] == P.STALE_DRAFT_NOTE


def test_draft_with_a_bad_shape_fails_once_and_keeps_the_previous_draft(project, monkeypatch):
    write(project)
    fake_dispatch(monkeypatch, ANSWER)
    assert wait_task(start_draft(["douyin"]).json()["task_id"])["status"] == "succeeded"
    kept = (out_dir(project) / "manifests" / "publish_draft.json").read_bytes()
    for answer in ({"summary": "写好了"}, {"platforms": [{"id": "douyin", "title": "", "description": "", "tags": []}]},
                   {"platforms": [{"id": "douyin", "title": "t", "description": "d", "tags": "短剧"}]}):
        seen = fake_dispatch(monkeypatch, answer)
        failed = wait_task(start_draft(["douyin"]).json()["task_id"])
        assert failed["status"] == "failed" and failed["error"] == P.BAD_SHAPE_MESSAGE and seen["calls"] == 1   # 不自动重试
    assert (out_dir(project) / "manifests" / "publish_draft.json").read_bytes() == kept


def test_draft_without_a_text_model_is_400_and_starts_no_task(project, monkeypatch):
    write(project)
    monkeypatch.setattr(scriptgen, "text_model_available", lambda: False)
    no_model = start_draft(["douyin"])
    assert no_model.status_code == 400 and "文本模型" in no_model.json()["detail"]
    assert get_publish()["task_id"] is None and get_publish()["draft"] is None


def test_second_draft_while_one_is_running_is_409(project, monkeypatch):
    write(project)
    gate = threading.Event()
    fake_dispatch(monkeypatch, ANSWER, gate=gate)
    first = start_draft(["douyin"])
    assert first.status_code == 200
    try:
        assert start_draft(["douyin"]).status_code == 409
        assert get_publish()["task_id"] == first.json()["task_id"]
    finally:
        gate.set()
    assert wait_task(first.json()["task_id"])["status"] == "succeeded"


def test_verify_draft_never_truncates_or_rewrites():
    drafted, missing = P.verify_draft(ANSWER, ["douyin", "bilibili", "tiktok"])
    assert list(drafted) == ["douyin", "bilibili"] and missing == ["tiktok"]
    assert drafted["douyin"]["title"] == "信" * 40
    with pytest.raises(P.PublishError):
        P.verify_draft({"platforms": "x"}, ["douyin"])
    with pytest.raises(P.PublishError):
        P.verify_draft(["x"], ["douyin"])


# ---------------------------------------------------------------- 7. 交付包


def fake_outputs(root: Path) -> Path:
    out = out_dir(root)
    png(out / "01_frames" / "S1.png", (270, 480))
    png(out / "01_frames" / "S2.png", (270, 480), "maroon")
    (out / "02_video").mkdir()
    (out / "02_video" / "S1.mp4").write_bytes(b"mp4-S1")
    (out / "manifests").mkdir()
    (out / "manifests" / "run_state.json").write_text("{}", encoding="utf-8")
    (out / "manifests" / "publish_draft.json").write_text(json.dumps({"platforms": {}}), encoding="utf-8")   # AI 草稿不进包
    (root / "storyvideo.sqlite3").write_bytes(b"ledger")
    home = root / "home" / ".storystudio"
    home.mkdir(parents=True, exist_ok=True)
    (home / "settings.json").write_text('{"api_key": "SECRET-KEY-DECOY"}', encoding="utf-8")
    return out


OLD_LAYOUT = {"spec.json", "prompts.md", "ai_disclosure.md", "manifest.json", "checksums.sha256", "final.mp4",
              "frames/S1.png", "frames/S2.png", "videos/S1.mp4"}


def package_files(dest: Path) -> set[str]:
    return {p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file()}


def test_package_without_publish_block_is_exactly_the_old_layout(project):
    path = write(project)
    out = fake_outputs(project)
    (out / f"{EID}_final.mp4").write_bytes(b"final-bytes")
    dest = out / "09_export" / f"{EID}-20260101-1200"
    summary = export_lib.build_package(load_spec(EID, project_root=project), json.loads(path.read_text(encoding="utf-8")), dest)
    assert package_files(dest) == OLD_LAYOUT
    manifest = json.loads((dest / "manifest.json").read_text(encoding="utf-8"))
    assert "publish" not in manifest and "publish" not in summary
    assert not any(f["path"].startswith("publish") for f in manifest["files"])


@needs_ffmpeg
def test_package_with_publish_block_adds_copy_cover_checks_and_status(project, tiny_videos, monkeypatch):
    path = write(project)
    out = fake_outputs(project)
    (out / f"{EID}_final.mp4").write_bytes(tiny_videos["a"])
    monkeypatch.setenv("HOME", str(project / "home"))
    monkeypatch.setenv("USERPROFILE", str(project / "home"))
    assert put_publish(publish_block(
        douyin={**DOUYIN_OK, "cover": {"kind": "frame", "shot": "S1"}, "memo": "周五晚八点发，放进「悬疑」合集"},
        bilibili={"title": "", "description": "只有简介", "tags": ["短剧", "悬疑"], "cover": {"kind": "poster"}},
        xiaohongshu={"title": "她" * 25, "description": "x", "limits": {"title_max": 22}},
    )).status_code == 200
    assert review("douyin").json()["states"]["douyin"]["status"] == "ready"

    dest = out / "09_export" / f"{EID}-20260101-1200"
    summary = export_lib.build_package(load_spec(EID, project_root=project), json.loads(path.read_text(encoding="utf-8")), dest)
    files = package_files(dest)
    added = {"publish/README.md", "publish/douyin/post.md", "publish/douyin/checks.json", "publish/douyin/cover.png",
             "publish/bilibili/post.md", "publish/bilibili/checks.json", "publish/xiaohongshu/post.md", "publish/xiaohongshu/checks.json"}
    assert files == OLD_LAYOUT | added          # 白名单：多出来的只有发布目录
    assert (dest / "publish" / "douyin" / "cover.png").read_bytes() == (out / "01_frames" / "S1.png").read_bytes()
    assert export_lib.verify_checksums(dest) == []
    assert summary["publish"] == [{"id": "douyin", "status": "ready"}, {"id": "xiaohongshu", "status": "has_problems"},
                                  {"id": "bilibili", "status": "has_problems"}]

    manifest = json.loads((dest / "manifest.json").read_text(encoding="utf-8"))
    rows = {row["id"]: row for row in manifest["publish"]["platforms"]}
    assert rows["douyin"]["status"] == "ready" and rows["douyin"]["status_text"] == "已审核，可以拿去提交"
    assert rows["douyin"]["reviewed"] is True and rows["douyin"]["problems"] == 0 and rows["douyin"]["cover"] is True
    assert rows["douyin"]["folder"] == "publish/douyin"
    assert rows["bilibili"]["status"] == "has_problems" and rows["bilibili"]["cover"] is False and rows["bilibili"]["problems"] == 2
    assert rows["xiaohongshu"]["status"] == "has_problems" and rows["xiaohongshu"]["reviewed"] is False
    assert "不等于已经发出去" in manifest["publish"]["note"]
    assert json.loads((dest / "spec.json").read_text(encoding="utf-8"))["publish"]["platforms"]["douyin"]["title"] == DOUYIN_OK["title"]

    post = (dest / "publish" / "douyin" / "post.md").read_text(encoding="utf-8")
    assert "# 抖音 · 发布稿 · 迟到的那封信" in post and "- 状态：已审核，可以拿去提交" in post
    # 标题 / 简介 / 话题标签各成一段围栏块，整段复制即可
    assert f"## 标题\n\n```text\n{DOUYIN_OK['title']}\n```" in post
    assert f"## 简介\n\n```text\n{DOUYIN_OK['description']}\n```" in post
    assert "## 话题标签\n\n```text\n#短剧 #悬疑\n```" in post
    assert "cover.png（来自 S1 首帧）" in post and "周五晚八点发" in post and "没有发现超限" in post
    assert "ai_disclosure.md" in post and "由发布的人按平台当时的规定决定" in post
    bili = (dest / "publish" / "bilibili" / "post.md").read_text(encoding="utf-8")
    assert "```text\n短剧\n悬疑\n```" in bili and "一行一个" in bili           # 有单独标签栏的平台：一行一个、不带 #
    assert "选的是 海报，但文件不在了" in bili and "还没写标题" in bili and "选的封面文件不在了" in bili
    checks = json.loads((dest / "publish" / "xiaohongshu" / "checks.json").read_text(encoding="utf-8"))
    assert checks["status"] == "has_problems" and "标题 25 字，超过上限 22 字" in checks["problems"][0]
    assert checks["limits"]["title_max"] == {"value": 22, "from": "project", "confidence": "项目里填的", "basis": "项目里按平台发布页的提示填的"}
    assert checks["limits"]["description_max"]["from"] == "table" and checks["limits"]["description_max"]["confidence"] == "高"
    readme = (dest / "publish" / "README.md").read_text(encoding="utf-8")
    assert "| 抖音 | 已审核，可以拿去提交 | 0 |" in readme and "它不表示已经提交" in readme

    # 措辞：整个发布目录和 manifest 的发布块里没有任何一句说「已发布 / 发布成功」
    said = "\n".join((dest / rel).read_text(encoding="utf-8") for rel in added if not rel.endswith(".png")) + json.dumps(manifest["publish"], ensure_ascii=False)
    for word in ("已发布", "发布成功", "已提交", "已经发布", "published"):
        assert word not in said, word
    # 设置 / 密钥 / 账本 / manifests（含 AI 草稿）永不进包
    with zipfile.ZipFile(dest.parent / f"{dest.name}.zip") as archive:
        names = archive.namelist()
        blob = b"".join(archive.read(n) for n in names)
    assert f"{dest.name}/publish/douyin/post.md" in names
    assert not any("settings" in n or "sqlite" in n or "manifests" in n or "publish_draft" in n for n in names)
    assert b"SECRET-KEY-DECOY" not in blob and str(project).encode() not in blob


@needs_ffmpeg
def test_export_endpoint_carries_publish_statuses(project, tiny_videos):
    write(project, publish=publish_block(douyin=DOUYIN_OK))
    out = fake_outputs(project)
    (out / f"{EID}_final.mp4").write_bytes(tiny_videos["a"])
    created = client.post(f"/api/episodes/storyvideo/{EID}/export")
    assert created.status_code == 200, created.text
    task = wait_task(created.json()["task_id"])
    assert task["status"] == "succeeded" and task["result"]["publish"] == [{"id": "douyin", "status": "pending_review"}]


# ---------------------------------------------------------------- 8. 英文界面：告警、状态、校验、接口文案都翻得干净

_HAN = __import__("re").compile(r"[一-鿿]")
_QUOTED = __import__("re").compile(r"「[^」]*」|《[^》]*》|\"[^\"]*\"")


def _clean(text: str) -> bool:
    return not _HAN.search(_QUOTED.sub("", text))


def _sample_warnings() -> list[str]:
    out: list[str] = []
    wide = {"width": 1920, "height": 1080, "duration": 400}
    tiny = {"width": 1080, "height": 1920, "duration": 2}
    long_entry = {"title": "她" * 120, "description": "简" * 6000, "tags": ["播客", "两 段", "播客", "超" * 30] + [f"t{i}" for i in range(20)]}
    limits = {"limits": {"video_min_seconds": 5, "video_max_seconds": 60, "cover_aspects": ["1:1"], "tags_max": 3, "tag_max_chars": 4,
                         "title_max": 10, "description_max": 50}}
    for pid in P.platform_ids():
        out += P.check_platform(pid, {})
        out += P.check_platform(pid, long_entry, final=wide, cover={"exists": False})
        out += P.check_platform(pid, {**long_entry, **limits}, final=wide, cover={"exists": True, "width": 1080, "height": 1920})
        out += P.check_platform(pid, {"title": "短", "description": "正文", "tags": [], "limits": {"title_min": 6, "video_min_seconds": 5}}, final=tiny)
        out += P.check_platform(pid, {"description": "正文", "tags": []})
    return sorted(set(out))


def test_every_warning_translates_whole_and_as_card_halves():
    warnings = _sample_warnings()
    assert len(warnings) > 60
    for needle in ("还是空的", "还没写标题", "标题 120 字，超过上限", "不到下限 6 字", "简介 6000 字，超过上限", "简介加话题标签共", "个，超过上限",
                   "里有空格或井号", "超过单个标签的上限", "写了两遍", "成片画幅 1920×1080", "超过这个平台的时长上限", "不到这个平台的时长下限",
                   "选的封面文件不在了", "封面画幅 1080×1920"):
        assert any(needle in w for w in warnings), needle   # 样本覆盖了全部十五种告警，不是同一条换平台名
    i18n._compiled = None
    for warning in warnings:
        whole = i18n.tr(warning, "en")
        assert whole != warning and _clean(whole), (warning, whole)
        card = problem_card(warning)
        for half in (card["impact"], card["fix"]):
            got = i18n.tr(half, "en")
            assert got != half and _clean(got), (half, got)
    sample = i18n.tr("全集：发布稿（抖音）话题标签「短剧」写了两遍——删掉重复的那个", "en")
    assert sample == 'Whole episode: Publishing copy (Douyin): hashtag "短剧" appears twice — remove the duplicate'   # 用户写的标签原样留着
    assert i18n.tr("发布稿（YouTube Shorts）标题 120 字，超过上限 100 字", "en") == \
        "Publishing copy (YouTube Shorts): the title is 120 characters, over the limit of 100"


def test_status_labels_validation_and_router_messages_translate():
    i18n._compiled = None
    texts = [*P.STATUS_TEXT.values(), P.STALE_DRAFT_NOTE, P.MISSING_TABLE_MESSAGE, P.BAD_SHAPE_MESSAGE, P.NO_PLATFORM_MESSAGE,
             "这个平台还没有保存过发布稿——先写好并保存，再来审核", "这份发布稿还是空的，没有可审的内容——先写好并保存",
             "还没有成片：审核看的是稿子、封面和成片这一整份——先合成成片，再标为已审核",
             *[row["label"] for row in P.platforms() if _HAN.search(row["label"])]]
    shape = P.validate({"platforms": {
        "douyin": {"title": 1, "tags": "x", "cover": {"kind": "x"}, "limits": {"title_max": -1, "video_aspects": ["a"], "zzz": 1,
                                                                             "video_max_seconds": "x"}, "reviewed": 1, "bad": 1},
        "bilibili": {"tags": ["t"] * 101, "limits": []}, "Weibo": {}, "weibo": {}, "kuaishou": []}, "x": 1})
    shape += P.validate([]) + P.validate({"platforms": []}) + ["publish.platforms.douyin.cover 的 shot「S9」不是本集的镜号"]
    assert len(shape) >= 17
    texts += shape + [f"改动没通过校验，没有写盘：{message}" for message in shape]
    for text in texts:
        got = i18n.tr(text, "en")
        assert got != text and _clean(got), (text, got)


def test_api_answers_in_english_under_the_language_header(project):
    write(project)
    assert put_publish(publish_block(douyin={"title": "她" * 34, "description": "x"})).status_code == 200
    body = client.get(f"/api/episodes/storyvideo/{EID}/publish", headers={"X-StoryStudio-Lang": "en"}).json()
    state = body["states"]["douyin"]
    assert state["label"] == "Douyin" and state["status_text"] == "Has unresolved check problems"
    assert state["problems"][0]["impact"] == "Publishing copy (Douyin): the title is 34 characters, over the limit of 30"
    assert state["warnings"][0].startswith("Whole episode: Publishing copy (Douyin)")
    assert body["platforms"]["douyin"]["title"] == "她" * 34          # 用户写的稿子不翻
    bad = client.put(f"/api/episodes/storyvideo/{EID}/post-layers", json={"publish": publish_block(douyin={"title": 3})},
                     headers={"X-StoryStudio-Lang": "en"})
    assert bad.json()["detail"] == "The change failed validation and was not saved: publish.platforms.douyin.title must be text"
