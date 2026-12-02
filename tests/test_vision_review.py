"""看帧自检：文本请求带图（genkit）、逐镜核对单、**程序判定**（模型只说看到了什么）、指纹与过时、一镜一次请求、接口与问题卡「看帧」。

模型一律是替身（假 SDK 客户端 / 假 ``scriptgen._dispatch``）；图是 Pillow 现场画的，视频是 ffmpeg lavfi 现场合成的。
这里验的是程序这一侧的纪律：提示词里不泄露声明、对不上形状的回答丢掉、结果跟着图和声明过时、请求数等于镜数、
不碰审片裁决。真实多模态模型看得准不准，这里验不了。
"""

import copy
import io
import json
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from PIL import Image, PngImagePlugin

from genkit import vision
from genkit.adapters.base import NO_IMAGE_INPUT_MESSAGE, Adapter
from genkit.adapters.openai_compat import OpenAIChat
from genkit.providers import ImageInput, ProviderCommandError, ProviderUnsupported
from storyvideo import scriptgen
from storyvideo import vision_check as VC
from storyvideo.spec import normalize_spec
from webui import deps, i18n
from webui.app import app
from webui.problems import KIND_LABELS, problem_card
from webui.routers import episodes as episodes_router
from webui.routers import project as project_router

client = TestClient(app)
EID = "VR1"
URL = f"/api/episodes/storyvideo/{EID}/vision-check"
_HAN = re.compile(r"[一-鿿]")
_QUOTED = re.compile(r"「[^」]*」|《[^》]*》|\"[^\"]*\"")
HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def png_bytes(width=64, height=96, color=(200, 30, 30), **text_chunks) -> bytes:
    info = PngImagePlugin.PngInfo()
    for key, value in text_chunks.items():
        info.add_text(key, value)
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buffer, format="PNG", pnginfo=info)
    return buffer.getvalue()


# ---- 1. genkit：图片输入的契约、缩图、适配器

def test_image_input_is_bytes_only_and_makes_a_data_url():
    image = ImageInput(b"\xff\xd8abc")
    assert image.as_data_url().startswith("data:image/jpeg;base64,")
    assert not hasattr(image, "path") and not hasattr(image, "name")
    with pytest.raises(ValueError):
        ImageInput(b"")
    with pytest.raises(ValueError):
        ImageInput(b"abc", "text/plain")


def test_encode_image_shrinks_reencodes_and_drops_metadata(tmp_path):
    source = tmp_path / "frame.png"
    source.write_bytes(png_bytes(3000, 1000, Comment="made on a private machine"))
    encoded = vision.encode_image(source)
    assert encoded.mime == "image/jpeg"
    with Image.open(io.BytesIO(encoded.data)) as out:
        assert out.format == "JPEG" and max(out.size) == vision.MAX_SIDE and out.size == (1536, 512)
        assert not out.info.get("Comment") and not out.getexif()
    assert b"private machine" not in encoded.data and str(tmp_path).encode() not in encoded.data
    assert len(encoded.data) < source.stat().st_size * 4       # 纯色图压得很小；只确认没有把原图原样塞进去
    small = vision.encode_image(png_bytes(64, 96))             # 小图不放大；字节也能直接喂
    with Image.open(io.BytesIO(small.data)) as out:
        assert out.size == (64, 96)


def test_encode_image_reports_unreadable_files_without_the_path(tmp_path):
    broken = tmp_path / "secret-folder-name.png"
    broken.write_bytes(b"not an image")
    with pytest.raises(ProviderCommandError) as exc:
        vision.encode_image(broken)
    assert "图片读不出来" in str(exc.value) and "secret-folder-name" not in str(exc.value)


class FakeChatClient:
    """假 openai 客户端：记下每次 chat.completions.create 的参数，回一包固定 JSON。"""

    def __init__(self, error=None):
        self.calls = []
        self.error = error
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        message = SimpleNamespace(content='{"items": []}')
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=None, model="fake-vision")


def chat(tmp_path, **kw):
    fake = FakeChatClient(**kw)
    return OpenAIChat({"api_key": "k", "model": "fake-vision"}, client=fake, cache_dir=tmp_path), fake


def test_chat_without_images_keeps_the_plain_text_message(tmp_path):
    adapter, fake = chat(tmp_path)
    adapter.complete_json("系统", "用户")
    assert fake.calls[0]["messages"] == [{"role": "system", "content": "系统"}, {"role": "user", "content": "用户"}]


def test_chat_with_images_sends_text_plus_data_url_parts_and_no_path(tmp_path):
    source = tmp_path / "frame.png"
    source.write_bytes(png_bytes())
    adapter, fake = chat(tmp_path)
    images = [vision.encode_image(source), vision.encode_image(source)]
    data, meta = adapter.complete_json_with_images("系统", "看图", images)
    assert data == {"items": []} and meta["model"] == "fake-vision" and len(fake.calls) == 1
    content = fake.calls[0]["messages"][1]["content"]
    assert [part["type"] for part in content] == ["text", "image_url", "image_url"]
    assert content[0]["text"] == "看图"
    assert all(part["image_url"]["url"].startswith("data:image/jpeg;base64,") for part in content[1:])
    payload = json.dumps(fake.calls, default=str)
    assert str(tmp_path) not in payload and "frame.png" not in payload and "local:" not in payload
    assert adapter.supports_image_input is True
    with pytest.raises(ValueError):
        adapter.complete_json_with_images("系统", "看图", [])
    with pytest.raises(ValueError):
        adapter.complete_json_with_images("系统", "看图", ["not-an-image-input"])


def test_adapter_base_refuses_images_like_it_refuses_music(tmp_path):
    plain = Adapter({"model": "m"}, cache_dir=tmp_path)
    assert plain.supports_image_input is False
    with pytest.raises(ProviderUnsupported) as exc:
        plain.complete_json_with_images("系统", "看图", [ImageInput(b"x")])
    assert str(exc.value) == NO_IMAGE_INPUT_MESSAGE and "不支持看图" in NO_IMAGE_INPUT_MESSAGE


class GatewayError(Exception):
    def __init__(self, message, status_code):
        super().__init__(message)
        self.status_code = status_code


def test_gateway_rejecting_images_becomes_unsupported_only_for_image_requests(tmp_path):
    rejected = GatewayError("Error code: 400 - this model does not support image input", 400)
    adapter, _fake = chat(tmp_path, error=rejected)
    with pytest.raises(ProviderUnsupported) as exc:
        adapter.complete_json_with_images("系统", "看图", [ImageInput(b"x")], stream=False)
    assert str(exc.value).startswith(NO_IMAGE_INPUT_MESSAGE) and "does not support image input" in str(exc.value)
    with pytest.raises(ProviderCommandError):        # 同一句报错、没带图：不是看图的事
        adapter.complete_json("系统", "用户", stream=False)
    other, _fake = chat(tmp_path, error=GatewayError("Error code: 500 - upstream exploded", 500))
    with pytest.raises(ProviderCommandError) as exc:
        other.complete_json_with_images("系统", "看图", [ImageInput(b"x")], stream=False)
    assert not isinstance(exc.value, ProviderUnsupported)


# ---- 2. scriptgen：带图的请求走哪条路

def _text_adapter(monkeypatch, adapter):
    import genkit.router as genkit_router

    monkeypatch.setattr(scriptgen, "scriptgen_backend", lambda: "settings")
    monkeypatch.setattr(genkit_router, "build_provider", lambda *a, **k: SimpleNamespace(text=lambda: adapter))


def test_dispatch_with_images_uses_the_image_entry_and_plain_calls_do_not(monkeypatch):
    seen = []

    class Seeing:
        supports_image_input = True

        def complete_json(self, system, user, **kw):
            seen.append(("plain", kw))
            return {"ok": 1}, {"usage": {"total_tokens": 5}}

        def complete_json_with_images(self, system, user, images, **kw):
            seen.append(("images", len(images)))
            return {"ok": 2}, {"usage": {"total_tokens": 9}}

    _text_adapter(monkeypatch, Seeing())
    assert scriptgen._dispatch("s", "u", json_schema={})[0] == {"ok": 1}
    structured, _cost, tokens, backend = scriptgen._dispatch("s", "u", json_schema={}, images=[ImageInput(b"x")])
    assert structured == {"ok": 2} and tokens == 9 and backend == "settings"
    assert [kind for kind, _ in seen] == ["plain", "images"] and "images" not in seen[0][1]
    assert scriptgen.image_input_problem() is None


def test_dispatch_with_images_fails_loudly_when_the_text_source_cannot_see(monkeypatch):
    class Blind:
        def complete_json(self, system, user, **kw):   # 吞掉多余参数的适配器：绝不能让它「没看图也照答」
            raise AssertionError("a blind adapter must not be asked")

    _text_adapter(monkeypatch, Blind())
    with pytest.raises(ProviderUnsupported) as exc:
        scriptgen._dispatch("s", "u", json_schema={}, images=[ImageInput(b"x")])
    assert str(exc.value) == NO_IMAGE_INPUT_MESSAGE
    assert scriptgen.image_input_problem() == NO_IMAGE_INPUT_MESSAGE


def test_env_proxy_backend_does_not_carry_images(monkeypatch):
    monkeypatch.setattr(scriptgen, "scriptgen_backend", lambda: "openai_proxy")
    with pytest.raises(scriptgen.ScriptGenError) as exc:
        scriptgen._dispatch("s", "u", json_schema={}, images=[ImageInput(b"x")])
    assert str(exc.value) == scriptgen.IMAGE_INPUT_NEEDS_SETTINGS == scriptgen.image_input_problem()
    monkeypatch.setattr(scriptgen, "scriptgen_backend", lambda: "unconfigured")
    assert scriptgen.image_input_problem() is None     # 没配文本模型由「没配」那句去说


# ---- 3. 核对单

def shot(sid, **extra):
    data = {"id": sid, "dur": 5, "cast": ["lin"], "shot": "中景，平视", "art": "候车室，傍晚", "motion": "她抬头", "lines": []}
    data.update(extra)
    return data


def raw_spec(shots=None, **extra):
    data = {
        "id": EID, "output_root": f"output/story_video/{EID}", "title_zh": "末班车",
        "cast": {"lin": {"name": "林小满", "block": "二十岁女生，黑色短发，米色风衣"},
                 "chen": {"name": "陈默", "block": "三十岁男人，灰色夹克"},
                 "hall": {"kind": "scene", "block": "老式候车室"}},
        "shots": shots or [shot("S01"), shot("S02"), shot("S03")],
    }
    data.update(extra)
    return data


def spec_of(root, **kw):
    return normalize_spec(raw_spec(**kw), project_root=root)


def ids(items):
    return [it["id"] for it in items]


def test_default_shot_checks_people_and_the_no_text_promise(tmp_path):
    spec = spec_of(tmp_path)
    frames = VC.build_checklist(spec, "S01", "frames")
    assert ids(frames) == ["people", "no_text"] and frames[0]["declared"]["count"] == 1
    # 视频：没声明可读文字的镜只剩人数——「无文字」和景别 / 视角只在首帧查
    assert ids(VC.build_checklist(spec, "S01", "videos")) == ["people"]
    assert VC.build_checklist(spec, "NOPE", "frames") == [] and VC.build_checklist(spec, "S01", "final") == []


def test_scene_blocks_do_not_count_and_ambiguous_cast_skips_the_head_count(tmp_path):
    spec = spec_of(tmp_path, shots=[shot("S01", cast=["hall", "lin", "chen@x"]), shot("S02", cast=["hall"]), shot("S03", cast=[])],
                   cast={"lin": {"name": "林小满", "block": "女生"}, "chen": {"voice": "v1", "block": "男人", "variants": {"x": {"delta": "湿透"}}},
                         "hall": {"kind": "scene", "block": "候车室"}})
    assert VC.build_checklist(spec, "S01", "frames")[0]["declared"]["count"] == 2
    assert VC.build_checklist(spec, "S02", "frames")[0]["declared"]["count"] == 0       # 空镜：出现人就是多了
    assert VC.build_checklist(spec, "S03", "frames")[0]["declared"]["count"] == 0
    loose = spec_of(tmp_path, shots=[shot("S01", cast=["kid"])], cast={"kid": {"block": "八岁男孩"}})
    # 既没 kind 也没名字和声音：说不准是人还是景，不查人数（否则空口报「多了人」）
    assert ids(VC.build_checklist(loose, "S01", "frames")) == ["no_text"]
    assert VC.build_checklist(loose, "S01", "videos") == []


def test_crowd_and_offscreen_words_relax_one_direction_each(tmp_path):
    spec = spec_of(tmp_path, shots=[shot("S01", art="站台上人群涌动"), shot("S02", motion="门外传来陈默的声音")])
    crowd = VC.build_checklist(spec, "S01", "frames")[0]["declared"]
    assert crowd["allow_more"] is True and crowd["allow_fewer"] is False
    off = VC.build_checklist(spec, "S02", "frames")[0]["declared"]
    assert off["allow_more"] is False and off["allow_fewer"] is True


def test_readable_text_withhold_size_and_angle_items(tmp_path):
    shots = [
        shot("S01", readable_text=[{"surface": "手机屏幕", "text": "剩余 4 天", "language": "zh", "position": "画面中央"}],
             withhold=[{"fact": "凶手是陈默", "carrier": "脸", "until": "S03"}, {"fact": "她听过这句话", "carrier": "台词"},
                       {"fact": "没写载体的事"}],
             size="特写", angle="俯拍，镜头在头顶"),
        shot("S02", size="中景", angle="平视"),
        shot("S03", size="全景", angle="先俯后仰"),
    ]
    spec = spec_of(tmp_path, shots=shots)
    first = VC.build_checklist(spec, "S01", "frames")
    assert ids(first) == ["people", "text-1", "withhold-1", "size", "angle"]      # 声明了可读文字就不查「无文字」
    by = {it["id"]: it for it in first}
    assert by["text-1"]["declared"] == {"surface": "手机屏幕", "text": "剩余 4 天"} and by["text-1"]["label"] == "可读文字「手机屏幕」"
    assert by["withhold-1"]["declared"] == {"carrier": "脸", "fact": "凶手是陈默"}   # 台词载体、没写载体的都不进核对单
    assert by["size"]["declared"]["bucket"] == "tight" and by["angle"]["declared"]["side"] == "high"
    assert ids(VC.build_checklist(spec, "S01", "videos")) == ["people", "text-1", "withhold-1"]
    # S02：保护还在生效（until 之前）；中景 / 平视不在两端，不查
    assert ids(VC.build_checklist(spec, "S02", "frames")) == ["people", "no_text", "withhold-1"]
    # S03：到了揭示镜不再查；全景在远端要查；「先俯后仰」说不上哪一头，不查
    assert ids(VC.build_checklist(spec, "S03", "frames")) == ["people", "no_text", "size"]


def test_prompt_never_tells_the_model_what_was_declared(tmp_path):
    shots = [shot("S01", cast=["lin", "chen"], readable_text=[{"surface": "手机屏幕", "text": "剩余四天暗号", "language": "zh"}],
                  withhold=[{"fact": "凶手是陈默", "carrier": "戒指"}], size="特写", angle="仰拍")]
    spec = spec_of(tmp_path, shots=shots)
    items = VC.build_checklist(spec, "S01", "frames")
    system, user = VC.build_prompt(spec, "S01", "frames", items, ["首帧"])
    text = system + user
    assert "剩余四天暗号" not in text and "特写" not in text and "仰拍" not in text and "2 个" not in text
    assert "手机屏幕" in user and "戒指" in user                      # 载体要告诉它去哪找
    for it in items:
        assert f"[{it['id']}]" in user
    assert "共 1 张" in user and "第 1 张是首帧" in user
    assert "林小满：二十岁女生" in user                               # 有「先不揭示」才带角色外貌
    assert "好不好看" in system and "unsure" in system and str(tmp_path) not in text and EID not in text
    plain = spec_of(tmp_path)
    _s, user2 = VC.build_prompt(plain, "S01", "videos", VC.build_checklist(plain, "S01", "videos"),
                                [VC.image_caption("videos", 0.75), VC.image_caption("videos", 2.5)])
    assert "林小满" not in user2 and "第 2 张是视频第 2.5 秒的一帧" in user2


def test_checklist_hash_follows_declarations_not_unrelated_text(tmp_path):
    base = spec_of(tmp_path, shots=[shot("S01", readable_text=[{"surface": "招牌", "text": "老陈面馆"}])])
    same = spec_of(tmp_path, shots=[shot("S01", motion="她低头看表", readable_text=[{"surface": "招牌", "text": "老陈面馆"}])])
    changed = spec_of(tmp_path, shots=[shot("S01", readable_text=[{"surface": "招牌", "text": "老陈饭馆"}])])
    more_cast = spec_of(tmp_path, shots=[shot("S01", cast=["lin", "chen"], readable_text=[{"surface": "招牌", "text": "老陈面馆"}])])
    h = VC.checklist_hash(base, "S01", "frames")
    assert VC.checklist_hash(same, "S01", "frames") == h
    assert VC.checklist_hash(changed, "S01", "frames") != h and VC.checklist_hash(more_cast, "S01", "frames") != h
    assert VC.checklist_hash(base, "S01", "videos") != h


# ---- 4. 判定：程序比对，不听模型说「一致」

def answer(item_id, verdict="yes", observed="", why="画面中央"):
    return {"id": item_id, "verdict": verdict, "observed": observed, "why": why}


def judge(tmp_path, answers, gate="frames", **spec_kw):
    spec = spec_of(tmp_path, **spec_kw)
    items = VC.build_checklist(spec, "S01", gate)
    results, stats = VC.evaluate({"items": answers}, items)
    return {r["id"]: r for r in results}, stats


def test_head_count_is_compared_by_the_program(tmp_path):
    two = {"shots": [shot("S01", cast=["lin", "chen"])]}
    got, _ = judge(tmp_path, [answer("people", observed="2")], **two)
    assert got["people"]["outcome"] == "pass"
    got, stats = judge(tmp_path, [answer("people", observed="3 个")], **two)
    assert (got["people"]["outcome"], got["people"]["code"], got["people"]["observed"]) == ("fail", "more", "3") and stats["failed"] == 1
    got, _ = judge(tmp_path, [answer("people", observed=1)], **two)
    assert (got["people"]["outcome"], got["people"]["code"]) == ("fail", "fewer")
    got, _ = judge(tmp_path, [answer("people", "unsure", observed="大概 5")], **two)
    assert got["people"]["outcome"] == "unsure"                     # 看不出不算问题
    crowd = {"shots": [shot("S01", art="站台上人群涌动")]}
    got, _ = judge(tmp_path, [answer("people", observed="7")], **crowd)
    assert got["people"]["outcome"] == "pass"


def test_readable_text_is_transcribed_by_the_model_and_matched_by_the_program(tmp_path):
    kw = {"shots": [shot("S01", readable_text=[{"surface": "手机屏幕", "text": "剩余 4 天 23:59:58", "language": "digits"}])]}
    got, _ = judge(tmp_path, [answer("text-1", observed="剩余4天 23：59：58")], **kw)
    assert got["text-1"]["outcome"] == "pass"                      # 空白、全半角标点不算差别
    got, _ = judge(tmp_path, [answer("text-1", observed="电量 80% 剩余 4 天 23:59:58 确定")], **kw)
    assert got["text-1"]["outcome"] == "pass"                      # 抄多了旁边的字不算错
    got, _ = judge(tmp_path, [answer("text-1", observed="乘余 4 夭 23:59")], **kw)
    assert (got["text-1"]["outcome"], got["text-1"]["code"], got["text-1"]["observed"]) == ("fail", "mismatch", "乘余 4 夭 23:59")
    got, _ = judge(tmp_path, [answer("text-1", "no", observed="随便写的")], **kw)
    assert (got["text-1"]["outcome"], got["text-1"]["code"], got["text-1"]["observed"]) == ("fail", "absent", "")
    got, _ = judge(tmp_path, [answer("text-1", "unsure", observed="糊")], **kw)
    assert got["text-1"]["outcome"] == "unsure"
    # 模型说「看到了」却什么都没抄：没法比，丢掉，不当通过也不当问题
    got, stats = judge(tmp_path, [answer("text-1", "yes", observed="  ")], **kw)
    assert "text-1" not in got and stats["dropped"] == 1 and stats["missing"] == 2


def test_no_text_withhold_size_and_angle_outcomes(tmp_path):
    got, _ = judge(tmp_path, [answer("no_text", "yes", observed="OPEN / 乱码招牌")])
    assert (got["no_text"]["outcome"], got["no_text"]["code"]) == ("fail", "found")
    got, _ = judge(tmp_path, [answer("no_text", "no")])
    assert got["no_text"]["outcome"] == "pass"
    kw = {"shots": [shot("S01", withhold=[{"fact": "凶手是陈默", "carrier": "脸"}], size="全景", angle="仰拍")]}
    got, _ = judge(tmp_path, [answer("withhold-1", "yes"), answer("size", observed="tight"), answer("angle", observed="HIGH")], **kw)
    assert [(got[k]["outcome"], got[k]["code"]) for k in ("withhold-1", "size", "angle")] == [("fail", "revealed"), ("fail", "opposite"), ("fail", "opposite")]
    got, _ = judge(tmp_path, [answer("withhold-1", "no"), answer("size", observed="medium"), answer("angle", observed="level")], **kw)
    assert {got[k]["outcome"] for k in ("withhold-1", "size", "angle")} == {"pass"}     # 只有明显相反才算


def test_malformed_answers_are_dropped_and_counted(tmp_path):
    answers = [
        "不是对象", answer("ghost", observed="1"), answer("people", "maybe", observed="1"),
        answer("people", observed="很多"), answer("no_text", "no"), answer("no_text", "yes", observed="后来又说有字"),
    ]
    got, stats = judge(tmp_path, answers)
    assert list(got) == ["no_text"] and got["no_text"]["outcome"] == "pass"       # 同一条答两次只认第一次
    assert stats == {"asked": 2, "answered": 1, "dropped": 5, "missing": 1, "failed": 0, "unsure": 0}
    results, stats = VC.evaluate("根本不是 JSON 对象", VC.build_checklist(spec_of(tmp_path), "S01", "frames"))
    assert results == [] and stats["missing"] == 2


# ---- 5. 取图、指纹、一镜一次请求

def put_frame(root, sid, color=(200, 30, 30)):
    path = root / "output" / "story_video" / EID / "01_frames" / f"{sid}.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png_bytes(color=color))
    return path


def put_video(root, sid, seconds=2):
    path = root / "output" / "story_video" / EID / "02_video" / f"{sid}.mp4"
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                    f"testsrc=duration={seconds}:size=180x320:rate=10", "-pix_fmt", "yuv420p", str(path)], check=True)
    return path


class FakeModel:
    """假 ``scriptgen._dispatch``：按调用顺序回答；``answers`` 里放一个异常就抛它。"""

    def __init__(self, answers, gate=None):
        self.answers = list(answers)
        self.calls = []
        self.gate = gate

    def __call__(self, system_prompt, user_prompt, *, json_schema, images=None):
        self.calls.append({"system": system_prompt, "user": user_prompt, "schema": json_schema, "images": list(images or ())})
        if self.gate is not None:
            self.gate.wait(10)
        reply = self.answers[min(len(self.calls), len(self.answers)) - 1]
        if isinstance(reply, BaseException):
            raise reply
        return copy.deepcopy(reply), None, 111, "settings"


def use_model(monkeypatch, answers, gate=None):
    model = FakeModel(answers, gate)
    monkeypatch.setattr(scriptgen, "_dispatch", model)
    monkeypatch.setattr(scriptgen, "scriptgen_backend", lambda: "settings")
    monkeypatch.setattr(scriptgen, "image_input_problem", lambda: None)
    return model


CLEAN = {"items": [answer("people", observed="1"), answer("no_text", "no")]}
EXTRA_PERSON = {"items": [answer("people", observed="2", why="右侧多出一个背影"), answer("no_text", "no")]}


def write_spec(root, **kw):
    path = root / "content" / "story_video" / f"{EID}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(raw_spec(**kw), ensure_ascii=False), encoding="utf-8")
    return path


def test_check_shot_sends_one_request_with_a_shrunk_frame_and_records_fingerprints(tmp_path, monkeypatch):
    spec = spec_of(tmp_path)
    frame = put_frame(tmp_path, "S01")
    model = use_model(monkeypatch, [EXTRA_PERSON])
    entry = VC.check_shot(spec, "S01", "frames")
    assert len(model.calls) == 1 and model.calls[0]["schema"] is VC.ANSWER_JSON_SCHEMA
    (image,) = model.calls[0]["images"]
    assert isinstance(image, ImageInput) and image.mime == "image/jpeg"
    assert entry["artifact"] == VC.fingerprint(frame) and set(entry["artifact"]) == {"sha256", "size", "mtime_ns"}
    assert entry["checklist_hash"] == VC.checklist_hash(spec, "S01", "frames")
    assert entry["images"] == [{"at": None}] and entry["stats"]["failed"] == 1 and entry["error"] is None
    assert str(tmp_path) not in json.dumps(entry, ensure_ascii=False)          # 落盘的条目里没有本机路径
    with pytest.raises(VC.VisionCheckError):
        VC.check_shot(spec, "S02", "frames")                                    # 没图


@pytest.mark.skipif(not HAS_FFMPEG, reason="需要 ffmpeg / ffprobe")
def test_video_check_samples_three_frames_into_one_request_and_cleans_up(tmp_path, monkeypatch):
    spec = spec_of(tmp_path)
    video = put_video(tmp_path, "S01")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    before = sorted(p.name for p in video.parent.rglob("*"))
    model = use_model(monkeypatch, [{"items": [answer("people", observed="1")]}])
    entry = VC.check_shot(spec, "S01", "videos")
    assert len(model.calls) == 1 and len(model.calls[0]["images"]) == len(VC.VIDEO_SAMPLE_POINTS) == 3
    ats = [row["at"] for row in entry["images"]]
    assert ats == sorted(ats) and 0 < ats[0] < ats[-1] < 2.0
    assert "共 3 张" in model.calls[0]["user"] and "视频第" in model.calls[0]["user"]
    assert list(scratch.iterdir()) == []                                        # 临时帧删干净
    assert sorted(p.name for p in video.parent.rglob("*")) == before            # 项目目录里一个文件都没多
    assert entry["artifact"]["sha256"] == VC.fingerprint(video)["sha256"]


def test_run_check_stores_each_shot_and_one_failure_does_not_stop_the_batch(tmp_path, monkeypatch):
    write_spec(tmp_path)
    for sid in ("S01", "S02", "S03"):
        put_frame(tmp_path, sid)
    model = use_model(monkeypatch, [CLEAN, RuntimeError("upstream 502 bad gateway"), EXTRA_PERSON])
    ticks = []
    result = VC.run_check(EID, "frames", ["S01", "S02", "S03"], project_root=tmp_path, progress=lambda d, t: ticks.append((d, t)))
    assert len(model.calls) == 3 and ticks == [(1, 3), (2, 3), (3, 3)]          # 一镜一次，失败的不重试
    assert result["checked"] == ["S01", "S03"] and result["problems"] == 1
    assert result["failed"] == [{"shot": "S02", "error": "upstream 502 bad gateway"}]
    spec = spec_of(tmp_path)
    assert [VC.shot_state(spec, sid, "frames")["status"] for sid in ("S01", "S02", "S03")] == ["ok", "failed", "problems"]
    assert VC.targets(spec, "frames") == ["S02"] and VC.targets(spec, "frames", only_pending=False) == ["S01", "S02", "S03"]
    assert VC.targets(spec, "frames", ["S03"], only_pending=False) == ["S03"] and VC.targets(spec, "videos") == []
    warnings = VC.check_problems(spec)
    assert warnings == ["shot S03: 看帧自检（模型判断）：本镜声明出场 1 个角色，模型在首帧里数出 2 个，依据「右侧多出一个背影」"
                        "——对照画面数一遍；人数真不对就在审片里记重拍，自检不会替你记"]


def test_a_blind_text_model_aborts_the_batch_instead_of_burning_requests(tmp_path, monkeypatch):
    write_spec(tmp_path)
    for sid in ("S01", "S02", "S03"):
        put_frame(tmp_path, sid)
    model = use_model(monkeypatch, [CLEAN, ProviderUnsupported(NO_IMAGE_INPUT_MESSAGE), CLEAN])
    with pytest.raises(ProviderUnsupported):
        VC.run_check(EID, "frames", ["S01", "S02", "S03"], project_root=tmp_path)
    assert len(model.calls) == 2                                                # 第三镜不再发
    spec = spec_of(tmp_path)
    assert [VC.shot_state(spec, sid, "frames")["status"] for sid in ("S01", "S02", "S03")] == ["ok", "none", "none"]


def test_results_go_stale_when_the_picture_or_the_declaration_changes(tmp_path, monkeypatch):
    write_spec(tmp_path)
    frame = put_frame(tmp_path, "S01")
    use_model(monkeypatch, [EXTRA_PERSON])
    VC.run_check(EID, "frames", ["S01"], project_root=tmp_path)
    spec = spec_of(tmp_path)
    assert VC.shot_state(spec, "S01", "frames")["status"] == "problems" and len(VC.check_problems(spec)) == 1
    # 同一张图被重新拷了一遍（修改时间变了、内容没变）：不算过时
    data = frame.read_bytes()
    time.sleep(0.02)
    frame.write_bytes(data)
    assert VC.shot_state(spec, "S01", "frames")["status"] == "problems"
    # 没进核对单的字段改了：不算过时
    unrelated = spec_of(tmp_path, shots=[shot("S01", motion="她转身离开"), shot("S02"), shot("S03")])
    assert VC.shot_state(unrelated, "S01", "frames")["status"] == "problems"
    # 声明改了（多了一个出场角色）：过时，不出告警
    recast = spec_of(tmp_path, shots=[shot("S01", cast=["lin", "chen"]), shot("S02"), shot("S03")])
    assert VC.shot_state(recast, "S01", "frames")["status"] == "stale" and VC.check_problems(recast) == []
    # 图重出了：过时，不出告警，重新进入待检
    put_frame(tmp_path, "S01", color=(10, 200, 10))
    state = VC.shot_state(spec, "S01", "frames")
    assert state["status"] == "stale" and state["items"] == [] and VC.check_problems(spec) == []
    assert VC.targets(spec, "frames") == ["S01"]
    # 图没了：既不是问题也不在待检里
    frame.unlink()
    assert VC.shot_state(spec, "S01", "frames")["status"] == "no_image" and VC.targets(spec, "frames") == []


def test_model_without_items_list_fails_only_that_shot(tmp_path, monkeypatch):
    write_spec(tmp_path)
    put_frame(tmp_path, "S01")
    put_frame(tmp_path, "S02")
    use_model(monkeypatch, [{"summary": "看起来都挺好"}, CLEAN])
    result = VC.run_check(EID, "frames", ["S01", "S02"], project_root=tmp_path)
    assert result["checked"] == ["S02"] and result["failed"] == [{"shot": "S01", "error": VC.BAD_SHAPE_MESSAGE}]


# ---- 6. 接口

@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("STORYSTUDIO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("STORYSTUDIO_SETTINGS", str(tmp_path / "home" / "settings.json"))
    content = tmp_path / "content" / "story_video"
    content.mkdir(parents=True, exist_ok=True)
    for module in (deps, episodes_router, project_router):
        monkeypatch.setattr(module, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(deps, "STORYVIDEO_DIR", content)
    monkeypatch.setattr(episodes_router, "STORYVIDEO_DIR", content)
    return tmp_path


def wait_task(task_id, timeout=20.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        record = client.get(f"/api/tasks/{task_id}").json()
        if record.get("status") in ("succeeded", "failed"):
            return record
        time.sleep(0.05)
    raise AssertionError("task did not finish")


def test_get_before_anything_is_checked_and_the_400s(project, monkeypatch):
    write_spec(project)
    monkeypatch.setattr(scriptgen, "scriptgen_backend", lambda: "unconfigured")
    got = client.get(URL).json()
    assert set(got) == {"gate", "review", "stale", "note", "blocked", "shots", "plans", "cost_note", "problems", "task_id"}
    assert got["review"] is None and got["stale"] is False and got["problems"] == [] and got["task_id"] is None
    assert got["blocked"] is True and got["note"] == deps.NO_TEXT_MODEL
    assert [s["status"] for s in got["shots"]] == ["no_image"] * 3 and got["plans"]["pending"]["shots"] == []
    assert client.post(URL, json={"gate": "frames"}).status_code == 400            # 没配文本模型
    assert client.post(URL, json={"gate": "frames"}).json()["detail"] == deps.NO_TEXT_MODEL
    model = use_model(monkeypatch, [CLEAN])
    r = client.post(URL, json={"gate": "frames"})
    assert r.status_code == 400 and r.json()["detail"] == "没有可检的镜：首帧还没生成，或者都已经检过且没有变化"
    assert client.post(URL, json={"gate": "final"}).status_code == 400 and client.get(URL + "?gate=final").status_code == 400
    r = client.post(URL, json={"gate": "frames", "shots": ["S01", "S99"]})
    assert r.status_code == 400 and "S99" in r.json()["detail"] and "S01" not in r.json()["detail"]
    assert client.post("/api/episodes/storyvideo/NOPE/vision-check", json={}).status_code == 404
    assert client.get("/api/episodes/storyvideo/NOPE/vision-check").status_code == 404
    monkeypatch.setattr(scriptgen, "image_input_problem", lambda: NO_IMAGE_INPUT_MESSAGE)
    put_frame(project, "S01")
    r = client.post(URL, json={"gate": "frames"})
    assert r.status_code == 400 and r.json()["detail"] == NO_IMAGE_INPUT_MESSAGE     # 文本来源不带图：一次请求都不发
    assert client.get(URL).json()["note"] == NO_IMAGE_INPUT_MESSAGE
    assert model.calls == []


def test_batch_check_states_its_request_count_and_fills_cards_and_badges(project, monkeypatch):
    write_spec(project)
    put_frame(project, "S01")
    put_frame(project, "S02")                                                       # S03 还没出首帧
    model = use_model(monkeypatch, [CLEAN, EXTRA_PERSON])
    got = client.get(URL).json()
    assert got["plans"]["pending"] == {"shots": ["S01", "S02"], "cost_note": "发 2 次文本模型请求（2 镜，一镜一次，带图）"}
    assert got["cost_note"] == got["plans"]["pending"]["cost_note"] and got["blocked"] is False and got["note"] == ""
    assert [s["status"] for s in got["shots"]] == ["none", "none", "no_image"]
    r = client.post(URL, json={"gate": "frames"})
    assert r.status_code == 200, r.text
    assert r.json()["shots"] == ["S01", "S02"] and r.json()["requests"] == 2
    assert r.json()["cost_note"] == "发 2 次文本模型请求（2 镜，一镜一次，带图）"
    task = wait_task(r.json()["task_id"])
    assert task["status"] == "succeeded", task
    assert task["kind"] == "vision-check" and task["module"] == "drama" and task["params"] == {"gate": "frames", "shots": ["S01", "S02"]}
    assert task["result"] == {"gate": "frames", "requests": 2, "checked": 2, "failed": [], "fail_count": 1}
    assert task["progress"] == {"done": 2, "total": 2}
    assert len(model.calls) == 2 and all(len(c["images"]) == 1 for c in model.calls)   # 说发 2 次就是 2 次

    manifests = project / "output" / "story_video" / EID / "manifests"
    saved = json.loads((manifests / "vision_check.json").read_text(encoding="utf-8"))
    assert set(saved["shots"]) == {"S01", "S02"} and str(project) not in json.dumps(saved, ensure_ascii=False)
    assert not (manifests / "qc.json").exists()                                     # 不记重拍、不碰任何裁决

    got = client.get(URL).json()
    assert [s["status"] for s in got["shots"]] == ["ok", "problems", "no_image"]
    assert got["review"]["checked"] == 2 and got["review"]["fail_count"] == 1 and got["stale"] is False
    assert got["plans"]["pending"]["shots"] == [] and got["plans"]["all"]["shots"] == ["S01", "S02"]
    assert got["cost_note"] == "发 2 次文本模型请求（2 镜，一镜一次，带图）"            # 没有待检的：默认说「全部重检」的量
    bad = next(i for i in got["shots"][1]["items"] if i["outcome"] == "fail")
    assert bad["message"] == "看帧自检（模型判断）：本镜声明出场 1 个角色，模型在首帧里数出 2 个，依据「右侧多出一个背影」"
    assert [(c["kind"], c["scope"], c["target"]) for c in got["problems"]] == [("vision", "shot", "S02")]
    one = client.get(URL + "?gate=frames&shot=S01").json()
    assert [s["id"] for s in one["shots"]] == ["S01"] and one["problems"] == [] and one["plans"]["all"]["shots"] == ["S01"]

    detail = client.get(f"/api/episodes/storyvideo/{EID}").json()
    assert [c["target"] for c in detail["problems"] if c["kind"] == "vision"] == ["S02"]
    assert [s["vision"]["frames"] for s in detail["shots"]] == [
        {"status": "ok", "fail_count": 0}, {"status": "problems", "fail_count": 1}, {"status": "no_image", "fail_count": 0}]
    assert detail["shots"][1]["frame_qc_decision"] is None                           # 裁决还是人的事

    again = client.post(URL, json={"gate": "frames"})                                # 都检过、没变化：不再花请求
    assert again.status_code == 400 and len(model.calls) == 2
    redo = client.post(URL, json={"gate": "frames", "shots": ["S02"], "only_pending": False})
    assert redo.status_code == 200 and redo.json()["requests"] == 1
    assert redo.json()["cost_note"] == "发 1 次文本模型请求（1 镜，一镜一次，带图）"
    assert wait_task(redo.json()["task_id"])["status"] == "succeeded" and len(model.calls) == 3

    en = client.get(URL, headers={"X-StoryStudio-Lang": "en"}).json()
    assert en["cost_note"] == "Sends 2 text model requests (2 shots, one request per shot, with images)"
    assert en["problems"][0]["impact"].startswith(
        "Frame self-check (model judgement): characters declared on screen: 1; the model counted 2 in the first frame")
    assert en["shots"][1]["items"][0]["message"] == en["problems"][0]["impact"]
    assert en["shots"][1]["items"][0]["label"] == "Characters on screen"


def test_untouched_project_detail_has_no_vision_work(project):
    write_spec(project)
    put_frame(project, "S01")
    detail = client.get(f"/api/episodes/storyvideo/{EID}").json()
    assert all(s["vision"] is None for s in detail["shots"])
    assert not any(c["kind"] == "vision" for c in detail["problems"])


def test_regenerated_frame_makes_the_result_stale_and_drops_its_card(project, monkeypatch):
    write_spec(project)
    put_frame(project, "S01")
    use_model(monkeypatch, [EXTRA_PERSON])
    assert wait_task(client.post(URL, json={"gate": "frames"}).json()["task_id"])["status"] == "succeeded"
    assert len(client.get(URL).json()["problems"]) == 1
    put_frame(project, "S01", color=(1, 2, 250))
    got = client.get(URL).json()
    assert got["stale"] is True and got["note"] == "有 1 镜的图重出过或声明改过，自检结果过时——重新检一次"
    assert got["problems"] == [] and got["shots"][0]["status"] == "stale" and got["plans"]["pending"]["shots"] == ["S01"]
    detail = client.get(f"/api/episodes/storyvideo/{EID}").json()
    assert not any(c["kind"] == "vision" for c in detail["problems"]) and detail["shots"][0]["vision"]["frames"]["status"] == "stale"


def test_second_post_while_running_is_409_and_all_failed_marks_the_task_failed(project, monkeypatch):
    write_spec(project)
    put_frame(project, "S01")
    gate = threading.Event()
    use_model(monkeypatch, [RuntimeError("Error code: 429 - rate limit exceeded")], gate=gate)
    first = client.post(URL, json={"gate": "frames"})
    assert first.status_code == 200, first.text
    try:
        second = client.post(URL, json={"gate": "frames"})
        assert second.status_code == 409 and "已经在跑" in second.json()["detail"]
        assert client.get(URL).json()["task_id"] == first.json()["task_id"]
    finally:
        gate.set()
    task = wait_task(first.json()["task_id"])
    assert task["status"] == "failed" and "被服务商限流" in task["error"] and "rate limit exceeded" in task["error"]
    got = client.get(URL).json()
    assert got["shots"][0]["status"] == "failed" and "被服务商限流" in got["shots"][0]["error"]
    assert got["plans"]["pending"]["shots"] == ["S01"]                               # 失败的算待检，人来决定要不要再点


def test_local_text_role_gets_the_free_cost_note(project, monkeypatch):
    from genkit import local as local_mod

    write_spec(project)
    put_frame(project, "S01")
    use_model(monkeypatch, [CLEAN])
    monkeypatch.setattr(local_mod, "role_local", lambda role, settings=None: role == "text")
    assert client.get(URL).json()["cost_note"] == "本地生成，不花钱（1 次请求）"
    r = client.post(URL, json={"gate": "frames"})
    assert r.json()["cost_note"] == "本地生成，不花钱（1 次请求）"
    wait_task(r.json()["task_id"])


@pytest.mark.skipif(not HAS_FFMPEG, reason="需要 ffmpeg / ffprobe")
def test_video_gate_runs_through_the_api(project, monkeypatch):
    write_spec(project)
    put_video(project, "S01")
    model = use_model(monkeypatch, [{"items": [answer("people", observed="3", why="第 2 张左边多两个人")]}])
    r = client.post(URL, json={"gate": "videos"})
    assert r.status_code == 200 and r.json()["shots"] == ["S01"]
    assert wait_task(r.json()["task_id"])["status"] == "succeeded"
    assert len(model.calls) == 1 and len(model.calls[0]["images"]) == 3
    got = client.get(URL + "?gate=videos").json()
    assert got["shots"][0]["status"] == "problems" and len(got["shots"][0]["images"]) == 3
    assert got["problems"][0]["impact"].startswith("看帧自检（模型判断）：本镜声明出场 1 个角色，模型在视频抽帧里数出 3 个")
    assert client.get(URL).json()["shots"][0]["status"] == "no_image"                # 首帧那道闸不受影响


# ---- 7. 问题卡分类与英文

def test_every_warning_shape_is_a_vision_card_and_translates(tmp_path):
    assert KIND_LABELS["vision"] == "看帧"
    rows = [
        {"kind": "people", "code": "more", "observed": "3", "declared": {"count": 2}, "why": "右侧多出一个背影"},
        {"kind": "people", "code": "fewer", "observed": "1", "declared": {"count": 2}, "why": ""},
        {"kind": "text", "code": "mismatch", "observed": "乘余 4 夭", "declared": {"surface": "手机屏幕", "text": "剩余 4 天"}, "why": "屏幕中央"},
        {"kind": "text", "code": "absent", "observed": "", "declared": {"surface": "手机屏幕", "text": "剩余 4 天"}, "why": "屏幕是黑的"},
        {"kind": "no_text", "code": "found", "observed": "OPEN", "declared": {}, "why": "背景招牌——很清楚「真的」"},
        {"kind": "withhold", "code": "revealed", "observed": "", "declared": {"carrier": "脸", "fact": "凶手是陈默"}, "why": "正脸对着镜头"},
        {"kind": "size", "code": "opposite", "observed": "tight", "declared": {"size": "全景", "bucket": "wide"}, "why": "只有一张脸"},
        {"kind": "size", "code": "opposite", "observed": "wide", "declared": {"size": "特写", "bucket": "tight"}, "why": ""},
        {"kind": "angle", "code": "opposite", "observed": "low", "declared": {"angle": "俯拍", "side": "high"}, "why": "看得到下巴"},
    ]
    i18n._compiled = None
    for gate in VC.GATES:
        for row in rows:
            text = VC.warning(row, "S03", gate)
            card = problem_card(text)
            assert (card["kind"], card["scope"], card["target"]) == ("vision", "shot", "S03") and card["fix"], text
            assert text.count("——") == 1                                              # 模型写的「——」不能把卡切乱
            for piece in (text, card["impact"], card["fix"]):
                out = i18n.tr(piece, "en")
                assert out != piece and not _HAN.search(_QUOTED.sub("", out)), (piece, out)
    first = i18n.tr(VC.warning(rows[2], "S03", "frames"), "en")
    assert first.startswith('shot S03: Frame self-check (model judgement): the readable text declared on "手机屏幕" is "剩余 4 天"; '
                            'in the first frame the model read "乘余 4 夭" — check it against the picture')
    assert i18n.tr(VC.warning(rows[5], "S03", "videos"), "en").startswith(
        'shot S03: Frame self-check (model judgement): a sampled video frame shows the withheld "脸"; what must stay hidden is "凶手是陈默"')


def test_messages_shown_in_the_ui_have_english():
    i18n._compiled = None
    texts = [
        NO_IMAGE_INPUT_MESSAGE, scriptgen.IMAGE_INPUT_NEEDS_SETTINGS, episodes_router.VISION_GATE_MESSAGE, VC.NO_FFMPEG_MESSAGE,
        VC.BAD_SHAPE_MESSAGE, VC.STALE_NOTE.format(n=3), VC.NOTHING_TO_CHECK.format(what="视频"), VC.REMOTE_COST_NOTE.format(n=1),
        VC.REMOTE_COST_NOTE.format(n=12), "首帧文件不在了——先生成这一镜", "这一镜没有可核对的声明", "3 镜全部失败：被服务商限流（Error code: 429）",
        f"{NO_IMAGE_INPUT_MESSAGE}（服务商原话：Error code: 400 - no image input）", "出场人数", "画面无文字", "景别", "视角",
        "可读文字「手机屏幕」", "先不揭示「脸」",
    ]
    for text in texts:
        out = i18n.tr(text, "en")
        assert out != text and not _HAN.search(_QUOTED.sub("", out)), (text, out)
