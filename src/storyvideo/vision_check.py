"""看帧自检：首帧 / 视频出来之后，让能看图的文本模型按一张**封闭的核对单**看图作答，程序再拿答案和项目文件的声明比对。

技术质检（``media`` / ``qc``）只管编码和尺寸，画面里到底画了什么以前全靠人审：声明了可读文字出来却是乱字，
场景锚图把不该出现的人带进画面，声明「先不揭示」的脸被画了出来。这一层跟按题材审稿（DESIGN §49）、剧本工艺审稿
同一条纪律——模型逐条判、程序核对、结果带指纹、对象变了就过时——只是审的对象从文字换成了图。

**核对单是程序出的，不让模型自由找毛病。** 条目只来自项目文件里已经声明、又能在一张图上判断的事实：

- ``people``：本镜声明出场几个角色（``shot.cast`` 里的角色，场景 / 道具块不算），模型数画面里有几个；
- ``text-N``：每条 ``shot.readable_text`` 一条——模型把载体上看到的字**抄出来**，程序和声明的文字比对；
- ``no_text``：没声明可读文字的镜，编译器写的是「画面中不出现任何文字」——模型看到了字就抄出来（只查首帧）；
- ``withhold-N``：本镜生效的「先不揭示」（``prompts.active_withholds``）里写了载体的，载体露没露；
- ``size`` / ``angle``：声明的景别在远 / 近两端、视角写了俯 / 仰时，画面是不是**明显相反**（只查首帧）。

**模型只回答看到了什么，不知道声明是什么。** 提示词里不写声明的文字、人数、景别——模型数数、抄字、选档，
「对不对」由 ``evaluate`` 判：这样模型没法顺着声明说「一致」。每条回答 yes / no / unsure 加一句依据；
``unsure``（看不出）不算问题；编号对不上、答了两次、``observed`` 填的不是要求的形状的回答直接丢掉并计数。

不做的事：好不好看、像不像 AI 脸这类没有声明依据的评价；两张图里是不是同一个人（跨镜一致性，误判率高）。

**检什么图。** 首帧（``01_frames/<镜>.png``）：花视频的钱之前就能发现画面不对，最值钱。视频（``02_video/<镜>.mp4``）
用 ffmpeg 在时长的 15% / 50% / 85% 各抽一帧——开头那一帧跟首帧几乎一样，不重复看；抽出来的帧放在系统临时目录，
用完即删，不往项目目录里写任何图。图发出去之前缩到长边 1536 并重编码（``genkit.vision``），不带路径和元数据。

**一镜一次请求**（视频的三帧在同一次请求里）。不自动重试；一镜失败记下人话原因，不拖累整批；文本模型不会看图
这类「整批都会撞同一堵墙」的错误直接让任务失败，不再把剩下的请求白发出去。

结果落在 ``<output_root>/manifests/vision_check.json``，逐镜逐闸记被检文件的指纹（sha256 + 大小 + 修改时间）和
核对单的哈希：图重出了、或相关声明改了，这一条就过时，过时的结果不出告警。只有程序判为不符的条目进问题卡
（分类「看帧」，句头「看帧自检（模型判断）」）——**不记重拍、不改任何裁决**，人看过再决定。
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from . import genre_review as GR
from . import scriptgen
from .prompts import active_withholds, readable_text_entries, shot_cast_ids
from .spec import load_spec, stable_json_hash

GATES = ("frames", "videos")
GATE_LABELS = {"frames": "首帧", "videos": "视频"}
# 告警句里说「哪张图」：视频看的是抽出来的帧，不是整段
GATE_SUBJECTS = {"frames": "首帧", "videos": "视频抽帧"}
TASK_KIND = "vision-check"
MANIFEST_FILENAME = "vision_check.json"
MANIFEST_VERSION = 1
# 提示词或判定规则改了就加一：旧结果的核对单哈希对不上，自动过时
PROMPT_VERSION = 1
ANSWERS = ("yes", "no", "unsure")
OUTCOMES = ("pass", "fail", "unsure")
# 视频在时长的这几个位置各抽一帧
VIDEO_SAMPLE_POINTS = (0.15, 0.5, 0.85)
FRAME_TIMEOUT_SECONDS = 60.0
WARNING_LEAD = "看帧自检（模型判断）："
REMOTE_COST_NOTE = "发 {n} 次文本模型请求（{n} 镜，一镜一次，带图）"
STALE_NOTE = "有 {n} 镜的图重出过或声明改过，自检结果过时——重新检一次"
NOTHING_TO_CHECK = "没有可检的镜：{what}还没生成，或者都已经检过且没有变化"
NO_FFMPEG_MESSAGE = "没找到 ffmpeg，视频要用它抽帧——把 ffmpeg 放进 PATH 再试"
BAD_SHAPE_MESSAGE = "模型没有按核对单的结构返回（缺 items 列表）——再试一次，或换文本模型"
WHY_MAX = 80
OBSERVED_MAX = 120
_FIX = {
    "people": "对照画面数一遍；人数真不对就在审片里记重拍，自检不会替你记",
    "text": "对照画面核对；字真不对就重拍这一镜，或改走后期画面文字",
    "no_text": "对照画面核对；是乱字就重拍这一镜，确实要这行字就把它声明成可读文字",
    "withhold": "对照画面核对；真露了就重拍这一镜，或在正文里写明背对、被遮挡",
    "size": "对照画面核对；真反了就重拍这一镜，或把声明改成实际要的",
    "angle": "对照画面核对；真反了就重拍这一镜，或把声明改成实际要的",
}
# 景别只查两端：声明远景别（全身 / 大环境）出来却是近景别，或反过来。中全景 / 中景夹在中间，怎么判都算不上「相反」，不查
_SIZE_BUCKET = {"大全景": "wide", "全景": "wide", "近景": "tight", "特写": "tight"}
_SIZE_SEEN = {"wide": "远景别", "tight": "近景别"}
_ANGLE_SEEN = {"high": "俯视", "low": "仰视"}
_ANGLE_HIGH = ("俯", "鸟瞰", "顶拍", "high angle", "high-angle", "top-down", "top down", "overhead", "bird")
_ANGLE_LOW = ("仰", "low angle", "low-angle", "worm")
# 正文里写了人群 / 路人：画面里比声明的角色多出人来是应该的，不查「多了人」
_CROWD_WORDS = ("人群", "路人", "行人", "群众", "众人", "围观", "观众", "宾客", "乘客", "顾客", "食客", "人来人往", "熙熙攘攘",
                "群演", "同事们", "同学们", "士兵们", "孩子们", "crowd", "passers", "bystander", "pedestrian", "audience", "onlooker")
# 正文里写了画外 / 不入画：出场角色不全在画面里是应该的，不查「少了人」
_OFFSCREEN_WORDS = ("画外", "不入画", "未入画", "不出镜", "门外", "电话那头", "电话里", "听筒里", "只闻其声", "传来",
                    "off-screen", "offscreen", "off screen", "out of frame")
# 这些载体不是画面里看得见的东西，图上判不了
_AUDIO_CARRIERS = ("台词", "声音", "嗓音", "语气", "旁白", "对白", "口音", "名字", "voice", "dialogue", "line")

AnswerSchema = dict[str, Any]
ANSWER_JSON_SCHEMA: AnswerSchema = {
    "type": "object",
    "required": ["items"],
    "properties": {
        "items": {
            "type": "array",
            "description": "核对单上的每一条回答一次",
            "items": {
                "type": "object",
                "required": ["id", "verdict", "observed", "why"],
                "properties": {
                    "id": {"type": "string", "description": "条目编号，照抄方括号里的那个"},
                    "verdict": {"type": "string", "enum": list(ANSWERS)},
                    "observed": {"type": "string", "description": "按条目要求填：数字 / 照抄的文字 / 指定的词之一；没要求就留空"},
                    "why": {"type": "string", "description": "一句话依据：在哪张图的哪个位置看到了什么"},
                },
            },
        },
    },
}


class VisionCheckError(ValueError):
    """这一镜检不了（图不在、抽帧失败、模型没按结构返回）。消息是给界面的人话。"""


# ---- 被检的文件与它的指纹

def artifact_path(spec: Mapping[str, Any], gate: str, shot_id: str) -> Path:
    root = Path(str(spec["output_root"]))
    return root / "01_frames" / f"{shot_id}.png" if gate == "frames" else root / "02_video" / f"{shot_id}.mp4"


# (路径, 大小, 修改时间) → sha256：文件没动就不重算。同内容被重新拷过一遍（修改时间变了）才会走到这里
_SHA_CACHE: dict[tuple[str, int, int], str] = {}


def _sha256(path: Path, size: int, mtime_ns: int) -> str:
    key = (str(path), size, mtime_ns)
    cached = _SHA_CACHE.get(key)
    if cached is None:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        cached = _SHA_CACHE[key] = digest.hexdigest()
    return cached


def fingerprint(path: Path) -> dict[str, Any]:
    """被检文件的指纹。只有内容哈希、大小和修改时间——不记路径。"""

    stat = path.stat()
    return {"sha256": _sha256(path, stat.st_size, stat.st_mtime_ns), "size": stat.st_size, "mtime_ns": stat.st_mtime_ns}


def same_artifact(path: Path, saved: Any) -> bool:
    """现在的文件还是当时检的那一份吗。大小和修改时间都没变就认定没变（不读文件）；变了再比内容哈希。"""

    if not isinstance(saved, Mapping) or not saved.get("sha256"):
        return False
    try:
        stat = path.stat()
    except OSError:
        return False
    if stat.st_size != saved.get("size"):
        return False
    if stat.st_mtime_ns == saved.get("mtime_ns"):
        return True
    try:
        return _sha256(path, stat.st_size, stat.st_mtime_ns) == saved.get("sha256")
    except OSError:
        return False


# ---- 核对单

def _find_shot(spec: Mapping[str, Any], shot_id: str) -> Mapping[str, Any] | None:
    for shot in spec.get("shots") or ():
        if isinstance(shot, Mapping) and str(shot.get("id")) == str(shot_id):
            return shot
    return None


def _shot_text(shot: Mapping[str, Any]) -> str:
    return " ".join(str(shot.get(key) or "") for key in ("shot", "art", "motion")).lower()


def declared_characters(spec: Mapping[str, Any], shot: Mapping[str, Any]) -> list[dict[str, str]] | None:
    """本镜声明出场的角色（去重、去变体）：``[{id, name, block}]``。场景 / 道具块不算。

    角色的认法跟角色页一致：写了 ``kind`` 就看它是不是 ``character``，没写就看有没有名字或声音。
    既没写 ``kind`` 也没有名字和声音的成员判断不了是人还是景（手写的老项目里两种都有）——本镜只要出现一个这样的成员，
    就返回 ``None``：声明的人数说不准，「人数」这一条不查，免得凭空报多了人。
    """

    cast = spec.get("cast") or {}
    out: list[dict[str, str]] = []
    for member_id in dict.fromkeys(shot_cast_ids(shot)):
        member = cast.get(member_id)
        if not isinstance(member, Mapping):
            continue
        explicit = str(member.get("kind") or "").strip()
        if explicit:
            if explicit != "character":
                continue
        elif not (member.get("name") or member.get("voice")):
            return None
        out.append({"id": member_id, "name": str(member.get("name") or member_id), "block": str(member.get("block") or "").strip()})
    return out


def _angle_side(text: str) -> str | None:
    low = text.lower()
    high, down = any(w in low for w in _ANGLE_HIGH), any(w in low for w in _ANGLE_LOW)
    if high == down:        # 都没写，或两个都写了（「先俯后仰」）：说不上该是哪一头
        return None
    return "high" if high else "low"


def build_checklist(spec: Mapping[str, Any], shot_id: str, gate: str) -> list[dict[str, Any]]:
    """这一镜在这道闸要核对的条目：``[{id, kind, label, question, declared}]``，没有可核对的 = 空列表。

    ``question`` 是给模型看的（不含声明的值）；``declared`` 是程序比对用的声明，``label`` 是界面上的短名。
    """

    shot = _find_shot(spec, shot_id)
    if shot is None or gate not in GATES:
        return []
    items: list[dict[str, Any]] = []
    text = _shot_text(shot)

    characters = declared_characters(spec, shot)
    if characters is not None:
        items.append({
            "id": "people", "kind": "people", "label": "出场人数",
            "question": (
                "数一数画面里的角色：人、动物、拟人角色都算；只露出背影、侧脸、手或半个身子的也算一个；"
                "远处虚化的路人，照片、屏幕、海报、镜子里的人像不算。多张图取数量最多的那一张。"
                "observed 填阿拉伯数字。verdict：数得清填 yes；太暗、太糊、挤在一起数不清填 unsure。"
            ),
            "declared": {"count": len(characters), "allow_more": any(w in text for w in _CROWD_WORDS),
                         "allow_fewer": any(w in text for w in _OFFSCREEN_WORDS)},
        })

    entries = readable_text_entries(shot)
    for index, entry in enumerate(entries, 1):
        where = f"「{entry['surface']}」" + (f"（大致位置：{entry['position']}）" if entry["position"] else "")
        items.append({
            "id": f"text-{index}", "kind": "text", "label": f"可读文字「{entry['surface']}」",
            "question": (
                f"找到这个载体：{where}。把它上面的文字照抄到 observed。"
                "verdict：载体在画面里、上面有认得出的字，填 yes；画面里找不到这个载体，或它上面没有字，填 no（observed 留空）；"
                "有字但糊到认不出，填 unsure。多张图取字最清楚的那一张。"
            ),
            "declared": {"surface": entry["surface"], "text": entry["text"]},
        })
    if not entries and gate == "frames":
        items.append({
            "id": "no_text", "kind": "no_text", "label": "画面无文字",
            "question": (
                "画面里有没有清楚可辨的文字、字母或数字？招牌、屏幕、标签、包装、字幕、水印都算；"
                "糊成一团、认不出是哪个字的纹理不算。verdict：有填 yes，并把看到的字照抄到 observed（多处用 / 隔开）；"
                "没有填 no；拿不准填 unsure。"
            ),
            "declared": {},
        })

    index = 0
    for entry in active_withholds(spec, str(shot_id)):
        carrier = entry["carrier"]
        if not carrier or any(w in carrier.lower() for w in _AUDIO_CARRIERS):
            continue        # 没写载体只有一句事实（「凶手是陈默」）图上判不了；台词 / 声音不是画面里的东西
        index += 1
        items.append({
            "id": f"withhold-{index}", "kind": "withhold", "label": f"先不揭示「{carrier}」",
            "question": (
                f"有一样东西要确认露没露出来：「{carrier}」（它关系到这件事：{entry['fact']}；只看跟这件事有关的那个人或物，"
                "画面里别人的不算）。它在画面里清楚可见、认得出来吗？verdict：清楚可见填 yes；不在画面里，或被遮挡、背对、"
                "糊到认不出，填 no；拿不准填 unsure。多张图里只要有一张清楚可见就填 yes。observed 留空。"
            ),
            "declared": {"carrier": carrier, "fact": entry["fact"]},
        })

    if gate == "frames":
        size = str(shot.get("size") or "")
        if size in _SIZE_BUCKET:
            items.append({
                "id": "size", "kind": "size", "label": "景别",
                "question": (
                    "这张图的景别是哪一档？wide = 看得到人物全身或大片环境；medium = 人物大约膝盖或腰部以上；"
                    "tight = 胸口以上、一张脸，或某个局部 / 物件占满画面。observed 只填 wide / medium / tight 之一。"
                    "verdict：判断得出填 yes，判断不出填 unsure。"
                ),
                "declared": {"size": size, "bucket": _SIZE_BUCKET[size]},
            })
        angle = str(shot.get("angle") or "").strip()
        side = _angle_side(angle) if angle else None
        if side:
            items.append({
                "id": "angle", "kind": "angle", "label": "视角",
                "question": (
                    "镜头是从什么高度看过去的？high = 明显从上往下俯视；level = 大致平视；low = 明显从下往上仰视。"
                    "observed 只填 high / level / low 之一。verdict：判断得出填 yes，判断不出填 unsure。"
                ),
                "declared": {"angle": angle, "side": side},
            })
    return items


def _context(spec: Mapping[str, Any], shot: Mapping[str, Any], items: Sequence[Mapping[str, Any]]) -> str:
    """给模型的背景：只有核对单里有「先不揭示」时才带本镜角色的一行外貌，好让它知道那件事说的是画面里的谁。"""

    if not any(it["kind"] == "withhold" for it in items):
        return ""
    characters = declared_characters(spec, shot) or []
    rows = [f"- {c['name']}：{c['block'][:80]}" for c in characters if c["block"]]
    if not rows:
        return ""
    return "本镜登记的出场角色（只为让你知道画面里的人大概是谁，不用判断像不像）：\n" + "\n".join(rows)


def checklist_hash(spec: Mapping[str, Any], shot_id: str, gate: str, items: Sequence[Mapping[str, Any]] | None = None) -> str:
    """核对单的稳定哈希：条目（问法 + 声明）+ 背景 + 规则版本。相关声明改了、规则升级了 = 结果过时；
    没进核对单的字段（动作、台词、负向词）怎么改都不影响。"""

    items = list(items) if items is not None else build_checklist(spec, shot_id, gate)
    shot = _find_shot(spec, shot_id) or {}
    return stable_json_hash({
        "version": PROMPT_VERSION, "gate": gate, "context": _context(spec, shot, items),
        "items": [{k: it[k] for k in ("id", "kind", "question", "declared")} for it in items],
    })


# ---- 提示词

def image_caption(gate: str, at: float | None) -> str:
    return "首帧" if gate == "frames" or at is None else f"视频第 {at:g} 秒的一帧"


def build_prompt(spec: Mapping[str, Any], shot_id: str, gate: str, items: Sequence[Mapping[str, Any]],
                 captions: Sequence[str]) -> tuple[str, str]:
    """返回 ``(system_prompt, user_prompt)``。提示词里没有任何声明的值，也没有文件名和路径。"""

    system_prompt = (
        "你是影视画面的核对员。我给你同一个镜头的一张或几张图，和一张核对单。只做一件事：看图，按核对单逐条回答你实际看到了什么。\n\n"
        "规则（每条都要守）：\n"
        "1. 只回答核对单上的条目，每条回答一次，id 照抄方括号里的编号。核对单之外的事一律不评：好不好看、像不像 AI 生成、"
        "构图和光线、人物是不是同一个人，都不要说。\n"
        "2. 只写图里看得见的。看不清、被挡住、太暗太糊、拿不准，就把 verdict 填 unsure——不要猜，猜错比不答更糟。\n"
        "3. verdict 只能是 yes / no / unsure，每条的含义写在条目里。\n"
        "4. observed 按条目要求填（数字、照抄的文字，或指定的几个词之一）；条目没要求就留空串。抄文字时看到什么抄什么："
        "不纠正错字，不补全，不翻译，认不出的字用 □ 代替。\n"
        "5. why 用一句话说依据：在哪张图的哪个位置看到了什么，不超过 40 个字。\n"
        "6. 给了多张图时，它们是同一镜按时间先后抽的帧；条目里写了怎么综合就照它综合。\n\n"
        "你的回答会被程序拿去和制作方的记录比对。你不知道记录写的是什么，也不需要猜。"
    )
    shot = _find_shot(spec, shot_id) or {}
    parts = [f"这一镜的图共 {len(captions)} 张：" + "；".join(f"第 {i} 张是{c}" for i, c in enumerate(captions, 1)) + "。"]
    context = _context(spec, shot, items)
    if context:
        parts.append(context)
    parts.append("核对单：\n" + "\n".join(f"[{it['id']}] {it['question']}" for it in items))
    return system_prompt, "\n\n".join(parts)


# ---- 判定：模型说看到了什么，程序判对不对

def _clip(value: Any, limit: int) -> str:
    text = re.sub(r"\s+", " ", str(value).strip()) if isinstance(value, (str, int, float)) and not isinstance(value, bool) else ""
    return text[:limit]


def _as_count(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if 0 <= value <= 99 else None
    match = re.fullmatch(r"\s*(\d{1,2})\s*(?:个|人|名)?\s*", str(value or ""))
    return int(match.group(1)) if match else None


def _same_text(declared: str, observed: str) -> bool:
    """声明的字在不在模型抄下来的字里：去掉空白、标点、符号，英文不分大小写；抄多了（把旁边的字也抄上）不算错。"""

    want, got = GR.normalize_quote(declared), GR.normalize_quote(observed)
    if not want:       # 声明的全是标点符号（「？？？」）：只能按原样比
        return declared.strip() in observed
    return want in got


def _judge(item: Mapping[str, Any], answer: str, observed: Any) -> tuple[str, str, str] | None:
    """一条回答 → ``(outcome, code, observed 的规范写法)``；回答的形状不对返回 ``None``（丢掉）。

    ``code`` 只在 fail 时有意义：more / fewer / mismatch / absent / found / revealed / opposite。
    """

    kind, declared = item["kind"], item["declared"]
    if answer == "unsure":
        return "unsure", "", _clip(observed, OBSERVED_MAX)
    if kind == "people":
        count = _as_count(observed)
        if count is None:
            return None
        if count > declared["count"] and not declared["allow_more"]:
            return "fail", "more", str(count)
        if count < declared["count"] and not declared["allow_fewer"]:
            return "fail", "fewer", str(count)
        return "pass", "", str(count)
    if kind == "text":
        seen = _clip(observed, OBSERVED_MAX)
        if answer == "no":
            return "fail", "absent", ""
        if not seen:
            return None
        return ("pass", "", seen) if _same_text(declared["text"], seen) else ("fail", "mismatch", seen)
    if kind == "no_text":
        if answer == "no":
            return "pass", "", ""
        seen = _clip(observed, OBSERVED_MAX)
        return ("fail", "found", seen) if seen else None
    if kind == "withhold":
        return ("fail", "revealed", "") if answer == "yes" else ("pass", "", "")
    if kind in ("size", "angle"):
        allowed = ("wide", "medium", "tight") if kind == "size" else ("high", "level", "low")
        seen = str(observed or "").strip().lower()
        if seen not in allowed:
            return None
        want = declared["bucket"] if kind == "size" else declared["side"]
        opposite = {"wide": "tight", "tight": "wide", "high": "low", "low": "high"}[want]
        return ("fail", "opposite", seen) if seen == opposite else ("pass", "", seen)
    return None


def evaluate(structured: Any, items: Sequence[Mapping[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """结构校验 + 判定。返回 ``(逐条结果, {asked, answered, dropped, missing, failed, unsure})``。

    - 不是对象、编号不在核对单上、``verdict`` 不认识、同一条答了两次、``observed`` 不是这条要的形状：丢掉，计 ``dropped``；
    - 核对单上有、模型没答（或答的被丢了）：计 ``missing``，不当成问题；
    - 其余按 ``_judge`` 判成 pass / fail / unsure。模型写的字截短后原样留着，进告警句之前再清洗。
    """

    by_id = {str(it["id"]): it for it in items}
    raw_items = structured.get("items") if isinstance(structured, Mapping) else None
    kept: dict[str, dict[str, Any]] = {}
    dropped = 0
    for raw in raw_items if isinstance(raw_items, list) else ():
        if not isinstance(raw, Mapping):
            dropped += 1
            continue
        item_id = str(raw.get("id") or "").strip().strip("[]")
        answer = str(raw.get("verdict") or "").strip().lower()
        item = by_id.get(item_id)
        if item is None or answer not in ANSWERS or item_id in kept:
            dropped += 1
            continue
        judged = _judge(item, answer, raw.get("observed"))
        if judged is None:
            dropped += 1
            continue
        outcome, code, observed = judged
        kept[item_id] = {
            "id": item_id, "kind": item["kind"], "label": item["label"], "declared": dict(item["declared"]),
            "answer": answer, "observed": observed, "why": _clip(raw.get("why"), WHY_MAX),
            "outcome": outcome, "code": code,
        }
    results = [kept[str(it["id"])] for it in items if str(it["id"]) in kept]
    stats = {
        "asked": len(items), "answered": len(results), "dropped": dropped, "missing": len(items) - len(results),
        "failed": sum(1 for r in results if r["outcome"] == "fail"),
        "unsure": sum(1 for r in results if r["outcome"] == "unsure"),
    }
    return results, stats


# ---- 取图：首帧直接缩；视频抽帧到临时目录

def _video_frames(video: Path, workdir: Path) -> list[tuple[float, Path]]:
    """在时长的几个位置各抽一帧到 ``workdir``（调用方给的临时目录，用完整个删）。返回 ``[(秒, 文件)]``。"""

    from .media import MediaValidationError, probe_media

    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        raise VisionCheckError(NO_FFMPEG_MESSAGE)
    try:
        duration = probe_media(video, ffprobe=ffprobe).duration_seconds
    except MediaValidationError as exc:
        raise VisionCheckError("视频读不出来——文件可能坏了，重新生成这一镜的视频再试") from exc
    if duration <= 0:
        raise VisionCheckError("视频读不出时长——文件可能坏了，重新生成这一镜的视频再试")
    out: list[tuple[float, Path]] = []
    for index, point in enumerate(VIDEO_SAMPLE_POINTS, 1):
        at = round(duration * point, 2)
        target = workdir / f"frame_{index}.png"
        # -n：目标已存在就拒绝写（临时目录是新建的，不会撞；撞了宁可失败也不覆盖）
        command = [ffmpeg, "-n", "-hide_banner", "-loglevel", "error", "-ss", f"{at:.2f}", "-i", str(video),
                   "-frames:v", "1", "-update", "1", str(target)]
        try:
            proc = subprocess.run(command, capture_output=True, timeout=FRAME_TIMEOUT_SECONDS, check=False, shell=False)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if proc.returncode == 0 and target.is_file() and target.stat().st_size > 0:
            out.append((at, target))
    if not out:
        raise VisionCheckError("视频抽不出帧（ffmpeg）——文件可能坏了，重新生成这一镜的视频再试")
    return out


def load_images(path: Path, gate: str) -> list[tuple[float | None, Any]]:
    """被检文件 → ``[(秒 或 None, ImageInput)]``：缩好、重编码好、不带路径。视频的临时帧在这里面删干净。"""

    from genkit.vision import encode_image

    if gate == "frames":
        return [(None, encode_image(path))]
    with tempfile.TemporaryDirectory(prefix="vision_check_") as tmp:
        return [(at, encode_image(frame)) for at, frame in _video_frames(path, Path(tmp))]


# ---- 落盘与读取

def manifest_path(spec: Mapping[str, Any]) -> Path:
    return Path(str(spec["output_root"])) / "manifests" / MANIFEST_FILENAME


def load_manifest(spec: Mapping[str, Any]) -> dict[str, Any]:
    """``{version, shots: {镜号: {frames: 条目, videos: 条目}}}``；没检过或文件坏了 = 空壳。"""

    path = manifest_path(spec)
    data: Any = None
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
    if not isinstance(data, dict) or not isinstance(data.get("shots"), dict):
        return {"version": MANIFEST_VERSION, "shots": {}}
    return data


def _entry(manifest: Mapping[str, Any], shot_id: str, gate: str) -> dict[str, Any] | None:
    row = (manifest.get("shots") or {}).get(str(shot_id))
    entry = row.get(gate) if isinstance(row, Mapping) else None
    return entry if isinstance(entry, dict) else None


def _store(spec: Mapping[str, Any], shot_id: str, gate: str, entry: Mapping[str, Any]) -> None:
    """读-改-写一条。同一个项目同一时间只有一个自检任务在跑（任务层拦着），不会有两个写者。"""

    from .state import atomic_write_json

    manifest = load_manifest(spec)
    manifest["version"] = MANIFEST_VERSION
    manifest["shots"].setdefault(str(shot_id), {})[gate] = dict(entry)
    path = manifest_path(spec)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(path, manifest)


# ---- 状态：这一镜检过没有、过时没有、有没有问题

def shot_state(spec: Mapping[str, Any], shot_id: str, gate: str, manifest: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """一镜在一道闸的自检状态。``status``：

    ``no_image`` 图还没生成；``no_items`` 这一镜没有可核对的声明；``none`` 有图没检过；``stale`` 检过但图或声明变了；
    ``failed`` 上次这一镜的请求失败了；``problems`` 有不符的条目；``ok`` 都对上了（或模型看不出）。
    """

    manifest = manifest if manifest is not None else load_manifest(spec)
    path = artifact_path(spec, gate, shot_id)
    items = build_checklist(spec, shot_id, gate)
    entry = _entry(manifest, shot_id, gate)
    base: dict[str, Any] = {"id": str(shot_id), "gate": gate, "asked": len(items), "checked_at": None, "items": [],
                            "images": [], "stats": None, "error": None, "model": "", "fail_count": 0}
    if not path.is_file():
        return {**base, "status": "no_image"}
    if not items:
        return {**base, "status": "no_items"}
    if entry is None:
        return {**base, "status": "none"}
    base.update(checked_at=entry.get("checked_at"), model=str(entry.get("model") or entry.get("backend") or ""))
    if entry.get("checklist_hash") != checklist_hash(spec, shot_id, gate, items) or not same_artifact(path, entry.get("artifact")):
        return {**base, "status": "stale"}
    if entry.get("error"):
        return {**base, "status": "failed", "error": str(entry["error"])}
    results = [dict(r) for r in entry.get("items") or () if isinstance(r, Mapping)]
    for row in results:
        if row.get("outcome") == "fail":
            row["message"] = _impact(row, gate)
    fails = sum(1 for r in results if r.get("outcome") == "fail")
    return {**base, "status": "problems" if fails else "ok", "items": results, "fail_count": fails,
            "images": list(entry.get("images") or ()), "stats": entry.get("stats")}


def targets(spec: Mapping[str, Any], gate: str, shots: Sequence[str] | None = None, *, only_pending: bool = True,
            manifest: Mapping[str, Any] | None = None) -> list[str]:
    """这次要检哪几镜（= 要发几次请求）：有图、有可核对的声明；``only_pending`` 时只要没检过 / 过时 / 上次失败的。"""

    manifest = manifest if manifest is not None else load_manifest(spec)
    wanted = None if shots is None else {str(s) for s in shots}
    out: list[str] = []
    for shot in spec.get("shots") or ():
        if not isinstance(shot, Mapping):
            continue
        sid = str(shot.get("id"))
        if wanted is not None and sid not in wanted:
            continue
        status = shot_state(spec, sid, gate, manifest)["status"]
        if status in ("no_image", "no_items"):
            continue
        if only_pending and status in ("ok", "problems"):
            continue
        out.append(sid)
    return out


# ---- 跑：一镜一次请求

def _default_error_text(exc: BaseException) -> str:
    from genkit.logmask import mask

    return mask(str(exc).strip() or type(exc).__name__)[:600]


def _aborts_batch(exc: BaseException) -> bool:
    """这个错误是不是「下一镜也一定撞」：文本模型不会看图、没配好、余额耗尽（限流不算，下一镜可能就过了）。"""

    from genkit.providers import ProviderNotConfigured, ProviderRateLimited, ProviderUnsupported, QuotaExhausted

    if isinstance(exc, (ProviderUnsupported, ProviderNotConfigured, scriptgen.ScriptGenError)):
        return True
    return isinstance(exc, QuotaExhausted) and not isinstance(exc, ProviderRateLimited)


def check_shot(spec: Mapping[str, Any], shot_id: str, gate: str) -> dict[str, Any]:
    """检一镜：取图 → **一次**带图的文本模型请求 → 判定。返回要落盘的条目（不写盘）。"""

    path = artifact_path(spec, gate, shot_id)
    items = build_checklist(spec, shot_id, gate)
    if not path.is_file():
        raise VisionCheckError(f"{GATE_LABELS[gate]}文件不在了——先生成这一镜")
    if not items:
        raise VisionCheckError("这一镜没有可核对的声明")
    stamp = fingerprint(path)                       # 先取指纹再读图：读图期间文件被换掉，结果会被判过时而不是张冠李戴
    images = load_images(path, gate)
    captions = [image_caption(gate, at) for at, _image in images]
    system_prompt, user_prompt = build_prompt(spec, shot_id, gate, items, captions)
    structured, _cost, usage_tokens, backend = scriptgen._dispatch(
        system_prompt, user_prompt, json_schema=ANSWER_JSON_SCHEMA, images=[image for _at, image in images],
    )
    if not isinstance(structured, Mapping) or not isinstance(structured.get("items"), list):
        raise VisionCheckError(BAD_SHAPE_MESSAGE)
    results, stats = evaluate(structured, items)
    return {
        "checked_at": time.time(), "artifact": stamp, "checklist_hash": checklist_hash(spec, shot_id, gate, items),
        "images": [{"at": at} for at, _image in images], "items": results, "stats": stats,
        "model": GR._model_name(backend), "backend": backend, "usage_tokens": usage_tokens, "error": None,
    }


def run_check(
    episode_id: str, gate: str, shot_ids: Sequence[str], *, project_root: str | Path | None = None,
    progress: Callable[[int, int], None] | None = None, error_text: Callable[[BaseException], str] | None = None,
) -> dict[str, Any]:
    """按给定的镜逐个检，每镜检完立刻落盘（中途断了，已检的不丢）。返回 ``{gate, total, checked, failed, problems}``。

    一镜失败：把人话原因记进这一镜的条目，接着检下一镜；``_aborts_batch`` 认定整批都会失败的错误直接抛出去。
    不重试任何一镜。
    """

    spec = load_spec(episode_id, project_root=project_root)
    describe = error_text or _default_error_text
    total = len(shot_ids)
    checked: list[str] = []
    failed: list[dict[str, str]] = []
    problems = 0
    for done, shot_id in enumerate(shot_ids, 1):
        try:
            entry = check_shot(spec, shot_id, gate)
        except Exception as exc:  # noqa: BLE001 - 一镜失败不拖累整批
            if _aborts_batch(exc):
                raise
            message = describe(exc)
            path = artifact_path(spec, gate, shot_id)
            entry = {"checked_at": time.time(), "artifact": fingerprint(path) if path.is_file() else None,
                     "checklist_hash": checklist_hash(spec, shot_id, gate), "error": message}
            failed.append({"shot": str(shot_id), "error": message})
        else:
            checked.append(str(shot_id))
            problems += int(entry["stats"]["failed"])
        _store(spec, shot_id, gate, entry)
        if progress is not None:
            progress(done, total)
    return {"gate": gate, "total": total, "checked": checked, "failed": failed, "problems": problems}


# ---- 告警：只有程序判为不符、且没过时的条目进问题卡（分类「看帧」）

def _q(text: Any) -> str:
    return f"「{GR._clean(text)}」"


def _impact(row: Mapping[str, Any], gate: str) -> str:
    """一条不符的结果 → 告警句的前半（「——」之前）。模型写的字都放在「」里，先过 ``_clean``。"""

    subject = GATE_SUBJECTS[gate]
    declared = row.get("declared") if isinstance(row.get("declared"), Mapping) else {}
    kind, code, observed = row.get("kind"), row.get("code"), row.get("observed")
    why = f"，依据{_q(row['why'])}" if GR._clean(row.get("why")) else ""
    if kind == "people":
        body = (f"本镜声明出场 {declared.get('count')} 个角色，模型在{subject}里"
                + ("数出" if code == "more" else "只数出") + f" {observed} 个{why}")
    elif kind == "text" and code == "absent":
        body = f"{_q(declared.get('surface'))}上声明的可读文字{_q(declared.get('text'))}没有出现在{subject}里{why}"
    elif kind == "text":
        body = f"{_q(declared.get('surface'))}上声明的可读文字是{_q(declared.get('text'))}，模型在{subject}里看到的是{_q(observed)}"
    elif kind == "no_text":
        body = f"本镜没有声明可读文字，模型却在{subject}里看到了文字{_q(observed)}{why}"
    elif kind == "withhold":
        body = f"{subject}里露出了先不揭示的{_q(declared.get('carrier'))}，要藏的是{_q(declared.get('fact'))}{why}"
    elif kind == "size":
        body = f"本镜声明的景别是「{declared.get('size')}」，模型在{subject}里看到的是{_SIZE_SEEN.get(str(observed), '另一头')}{why}"
    else:
        body = f"本镜声明的视角是{_q(declared.get('angle'))}，模型在{subject}里看到的是{_ANGLE_SEEN.get(str(observed), '另一头')}{why}"
    return WARNING_LEAD + body


def warning(row: Mapping[str, Any], shot_id: str, gate: str) -> str:
    """「shot S03: 看帧自检（模型判断）：「手机屏幕」上声明的可读文字是「…」，模型在首帧里看到的是「…」——对照画面核对；…」"""

    return f"shot {shot_id}: {_impact(row, gate)}——{_FIX.get(str(row.get('kind')), _FIX['size'])}"


def check_problems(spec: Mapping[str, Any], manifest: Mapping[str, Any] | None = None, *,
                   gates: Sequence[str] = GATES, shot: str | None = None) -> list[str]:
    """没过时的自检里判为不符的条目 → 告警字符串（问题卡「看帧」），按镜的顺序、先首帧后视频。"""

    manifest = manifest if manifest is not None else load_manifest(spec)
    if not manifest.get("shots"):
        return []
    out: list[str] = []
    for item in spec.get("shots") or ():
        if not isinstance(item, Mapping):
            continue
        sid = str(item.get("id"))
        if shot is not None and sid != str(shot):
            continue
        for gate in gates:
            if _entry(manifest, sid, gate) is None:
                continue
            state = shot_state(spec, sid, gate, manifest)
            if state["status"] == "problems":
                out += [warning(row, sid, gate) for row in state["items"] if row.get("outcome") == "fail"]
    return out


def shot_badges(spec: Mapping[str, Any], shot_id: str, manifest: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """镜头列表的角标用：``{frames: {status, fail_count}, videos: {…}}``（不带明细）。"""

    out: dict[str, dict[str, Any]] = {}
    for gate in GATES:
        state = shot_state(spec, shot_id, gate, manifest)
        out[gate] = {"status": state["status"], "fail_count": state["fail_count"]}
    return out


def check_state(spec: Mapping[str, Any], gate: str, shot: str | None = None) -> dict[str, Any]:
    """接口用：``{gate, review, stale, note, shots, plans, warnings}``。

    ``review`` 是这个范围（整集，或 ``shot`` 指定的一镜）里最近一次检的概况，没检过 = ``None``；
    ``plans`` 是两种批量的目标：``pending``（没检过 / 过时 / 上次失败）与 ``all``（有图的全部重检），值是镜号列表。
    """

    manifest = load_manifest(spec)
    ids = [str(s.get("id")) for s in spec.get("shots") or () if isinstance(s, Mapping)]
    if shot is not None:
        ids = [i for i in ids if i == str(shot)]
    rows = [shot_state(spec, sid, gate, manifest) for sid in ids]
    done = [r for r in rows if r["status"] in ("ok", "problems", "failed")]
    stale = [r for r in rows if r["status"] == "stale"]
    review = None
    if done or stale:
        latest = max(done or stale, key=lambda r: r["checked_at"] or 0)
        review = {"created_at": latest["checked_at"], "model": latest["model"], "checked": len(done), "stale": len(stale),
                  "fail_count": sum(r["fail_count"] for r in done), "failed": sum(1 for r in done if r["status"] == "failed")}
    return {
        "gate": gate,
        "review": review,
        "stale": bool(stale),
        "note": STALE_NOTE.format(n=len(stale)) if stale else "",
        "shots": rows,
        "plans": {"pending": targets(spec, gate, ids, only_pending=True, manifest=manifest),
                  "all": targets(spec, gate, ids, only_pending=False, manifest=manifest)},
        "warnings": check_problems(spec, manifest, gates=(gate,), shot=shot),
    }


__all__ = [
    "VisionCheckError", "GATES", "GATE_LABELS", "TASK_KIND", "MANIFEST_FILENAME", "PROMPT_VERSION", "ANSWER_JSON_SCHEMA",
    "VIDEO_SAMPLE_POINTS", "REMOTE_COST_NOTE", "STALE_NOTE", "NOTHING_TO_CHECK", "NO_FFMPEG_MESSAGE", "BAD_SHAPE_MESSAGE",
    "artifact_path", "fingerprint", "same_artifact", "declared_characters", "build_checklist", "checklist_hash",
    "image_caption", "build_prompt", "evaluate", "load_images", "manifest_path", "load_manifest", "shot_state", "targets",
    "check_shot", "run_check", "warning", "check_problems", "shot_badges", "check_state",
]
