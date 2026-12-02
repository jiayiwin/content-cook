"""发布稿（人工发布包）：成片做完之后，把发到各平台要用的文字和封面准备好、人审过、随交付包导出。

本产品**不做自动发布**：不登录任何平台、不上传、不调平台接口、不打开平台网页。这里只管四件事——

* **平台约束表**（``skills/ai-short-film/scripts/publish_platforms.json``）：标题 / 简介字数、话题标签数量、推荐画幅与时长、
  封面比例。表里每个数都带 ``confidence`` / ``basis``，全部是起草时凭常识与记忆填的经验值，没有向平台核实；拿不准的
  ``value`` 是 null，null 就不检查那一项。项目里可以逐平台覆盖（``publish.platforms.<平台>.limits``）。
* **发布稿**：spec 顶层的 ``publish`` 块，按平台各一份 ``{title, description, tags, cover, memo, limits?, reviewed?}``。
  这一块**不进任何提示词，也不进 ``source_hash``**（``spec.HASH_EXEMPT_KEYS``）：它是成片之后才写的发布文字，
  改它不该让装配指纹变、不该让已经通过的成片作废，所以冻结之后随时能改，不用开新版本。
* **检查**（本机、不花钱，只做能数的）：超字数、标签数量 / 写法、成片画幅与时长不在推荐范围、选的封面不在了 / 比例不对。
  结果是「全集：发布稿（平台）…——…」形状的告警，接口层拆成问题卡（分类「发布稿」）。
* **审核标记**：每个平台的稿子可以标「已审核」，记的是审核那一刻「稿子 + 封面文件 + 成片文件」的哈希；之后三样里任何一样
  变了，哈希对不上，状态自己回到待审核（做法同 ``qc.py`` 按产物哈希保留 / 作废裁决）。

另有一个可选动作 **AI 起草**：一次文本模型请求为选中的平台各起草一份，结果只落在
``<output_root>/manifests/publish_draft.json`` 里当草稿——不写 spec、不覆盖人写的稿子，要人点「填入」再改、再审。
不自动重试；超限的由检查标出来，程序不替模型截断。
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

from genkit.paths import code_root as _code_root

from .spec import stable_json_hash

TABLE_PATH = _code_root() / "skills" / "ai-short-film" / "scripts" / "publish_platforms.json"
BLOCK_KEY = "publish"
# 备注叫 memo 不叫 note：接口响应里的 note 键是给程序自己的提示文案用的，英文界面会拿去过翻译规则——
# 用户写的备注要是也叫 note，碰巧命中规则就会被改写，再保存一次原文就没了（见 webui/i18n.py 的 TEXT_KEYS）
ENTRY_KEYS =("title", "description", "tags", "cover", "memo", "limits", "reviewed")
TEXT_FIELDS = ("title", "description", "memo")
# 上限的三种形状：个数 / 字数（正整数）、秒数（正数）、画幅（["9:16", …]）
COUNT_LIMITS = ("title_min", "title_max", "description_max", "tags_max", "tag_max_chars")
SECOND_LIMITS = ("video_min_seconds", "video_max_seconds")
ASPECT_LIMITS = ("video_aspects", "cover_aspects")
LIMIT_KEYS = COUNT_LIMITS + SECOND_LIMITS + ASPECT_LIMITS
TITLE_MODES = ("required", "optional", "none")
COVER_KINDS = ("poster", "frame")
MAX_TAGS = 100                 # 存盘的硬上限（防手滑贴进一整篇），跟平台的标签数量上限无关
ASPECT_TOLERANCE = 0.03        # 画幅比例差在 3% 以内算同一种（1080×1920 与 1088×1920 这类取整差）
DIALOGUE_MAX_CHARS = 1500      # 起草时带给模型的台词摘要上限
DRAFT_FILENAME = "publish_draft.json"
TASK_KIND = "publish-draft"
REMOTE_COST_NOTE = "发 1 次文本模型请求"
MISSING_TABLE_MESSAGE = "平台约束表读不出来——重装一次程序，或检查 skills/ai-short-film/scripts/publish_platforms.json"
BAD_SHAPE_MESSAGE = "模型没有按发布稿结构返回（缺 platforms 列表，或没有一份能用的稿子）——再试一次，或换文本模型"
NO_PLATFORM_MESSAGE = "先选至少一个要起草的平台"
STALE_DRAFT_NOTE = "剧本改过，这份 AI 草稿是按旧剧本写的——要用就重新起草一次"
# 状态的人话。措辞只说「准备好给人去提交」，绝不说已发布：导出 / 审核都不等于发出去了
STATUS_TEXT = {
    "ready": "已审核，可以拿去提交",
    "pending_review": "待审核",
    "stale": "审核之后改过，待重新审核",
    "has_problems": "有未解决的检查问题",
}
HANDOFF_NOTE = "这些是准备好给人去各平台发布页亲手提交的材料；导出不等于已经发出去，程序不登录、不上传、不替你提交。"

_ASPECT_RE = re.compile(r"^\s*(\d{1,3})\s*[:：]\s*(\d{1,3})\s*$")
# 平台 id 会当交付包里的文件夹名：只收小写字母、数字、下划线
PLATFORM_ID_RE = re.compile(r"[a-z0-9][a-z0-9_]{0,39}")


class PublishError(ValueError):
    """约束表读不出来，或模型没按结构返回。"""


# ---------------------------------------------------------------------------- 平台约束表

# 只缓存读成功的表：读失败（更新程序时文件被占用）不能记一辈子，下次再读
_TABLE_CACHE: dict[str, dict[str, Any]] = {}


def parse_aspect(text: Any) -> float | None:
    """``"9:16"`` → 0.5625；写法不对 = None。"""

    match = _ASPECT_RE.match(str(text or ""))
    if not match or not int(match.group(1)) or not int(match.group(2)):
        return None
    return int(match.group(1)) / int(match.group(2))


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value == value and abs(value) != float("inf")


def clean_limit(key: str, value: Any) -> Any:
    """一个上限值收成合法形状；不合法（含 null）= None = 不检查这一项。"""

    if key in COUNT_LIMITS:
        return int(value) if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None
    if key in SECOND_LIMITS:
        return float(value) if _is_number(value) and value > 0 else None
    if key in ASPECT_LIMITS:
        if not isinstance(value, list):
            return None
        kept = [str(item).strip().replace("：", ":") for item in value if parse_aspect(item) is not None]
        return kept or None
    return None


def _clean_platform(raw: Mapping[str, Any]) -> dict[str, Any] | None:
    pid = str(raw.get("id") or "").strip()
    if not pid:
        return None
    limits: dict[str, dict[str, Any]] = {}
    source = raw.get("limits") if isinstance(raw.get("limits"), Mapping) else {}
    for key in LIMIT_KEYS:
        item = source.get(key) if isinstance(source.get(key), Mapping) else {}
        value = clean_limit(key, item.get("value"))
        limits[key] = {"value": value, "confidence": str(item.get("confidence") or ("未填" if value is None else "低")),
                       "basis": str(item.get("basis") or "")}
    title = str(raw.get("title") or "optional")
    return {"id": pid, "label": str(raw.get("label") or pid), "title": title if title in TITLE_MODES else "optional",
            "tags_inline": raw.get("tags_inline") is not False, "structure_basis": str(raw.get("structure_basis") or ""),
            "limits": limits}


def _read_table(path: str) -> dict[str, Any] | None:
    cached = _TABLE_CACHE.get(path)
    if cached is not None:
        return cached
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("platforms"), list):
        return None
    rows = [row for row in (_clean_platform(p) for p in data["platforms"] if isinstance(p, Mapping)) if row]
    if not rows:
        return None
    meta = data.get("_meta") if isinstance(data.get("_meta"), Mapping) else {}
    table = {"meta": {key: str(meta.get(key) or "") for key in ("id", "note", "basis", "confidence_scale", "counting", "override")},
             "platforms": rows, "by_id": {row["id"]: row for row in rows}}
    _TABLE_CACHE[path] = table
    return table


def load_table() -> dict[str, Any]:
    """随包的平台约束表；读不出来抛 ``PublishError``（表是代码资源，缺了是包坏了，不是用户的项目坏了）。"""

    table = _read_table(str(TABLE_PATH))
    if table is None:
        raise PublishError(MISSING_TABLE_MESSAGE)
    return table


def platforms() -> list[dict[str, Any]]:
    """表里的平台（按表的顺序）；表读不出来 = 空列表。"""

    table = _read_table(str(TABLE_PATH))
    return list(table["platforms"]) if table else []


def platform(pid: Any) -> dict[str, Any] | None:
    table = _read_table(str(TABLE_PATH))
    return table["by_id"].get(str(pid or "")) if table else None


def platform_ids() -> list[str]:
    return [row["id"] for row in platforms()]


def platform_label(pid: Any) -> str:
    row = platform(pid)
    return str(row["label"]) if row else str(pid)


def table_payload() -> dict[str, Any] | None:
    """接口用：表头的说明 + 每个平台的结构与逐项上限（带 confidence / basis）。读不出来 = None。"""

    table = _read_table(str(TABLE_PATH))
    if table is None:
        return None
    return {**table["meta"], "platforms": [dict(row) for row in table["platforms"]]}


# ---------------------------------------------------------------------------- 发布块：校验与清洗


def block_of(spec: Mapping[str, Any] | None) -> dict[str, Any]:
    """spec 里各平台的发布稿 ``{平台: 稿子}``；没写 / 写坏了 = 空。"""

    block = spec.get(BLOCK_KEY) if isinstance(spec, Mapping) else None
    entries = block.get("platforms") if isinstance(block, Mapping) else None
    return {str(pid): dict(entry) for pid, entry in entries.items() if isinstance(entry, Mapping)} if isinstance(entries, Mapping) else {}


def validate(block: Any) -> list[str]:
    """``publish`` 块的形状校验，返回问题清单（空 = 通过）；给 ``spec.normalize_spec`` 和后期块接口共用。
    只查形状——超字数、标签写法这些是检查（``check_platform``），不是校验：稿子写超了照样能存。"""

    if block is None:
        return []
    if not isinstance(block, Mapping):
        return ["publish 必须是对象：{platforms: {平台: 发布稿}}"]
    problems: list[str] = []
    unknown = [str(k) for k in block if k != "platforms"]
    if unknown:
        problems.append(f"publish 里不认识的字段：{'、'.join(unknown)}——只认 platforms")
    entries = block.get("platforms")
    if entries is None:
        return problems
    if not isinstance(entries, Mapping):
        problems.append("publish.platforms 必须是对象：{平台: 发布稿}")
        return problems
    known = platform_ids()
    for pid, entry in entries.items():
        prefix = f"publish.platforms.{pid}"
        if not PLATFORM_ID_RE.fullmatch(str(pid)):
            problems.append(f"publish.platforms 的平台 id「{pid}」不合法——只能用小写字母、数字和下划线")
            continue
        if known and str(pid) not in known:
            problems.append(f"publish.platforms 里不认识的平台「{pid}」——可选：{' / '.join(known)}")
            continue
        if not isinstance(entry, Mapping):
            problems.append(f"{prefix} 必须是对象")
            continue
        unknown = [str(k) for k in entry if k not in ENTRY_KEYS]
        if unknown:
            problems.append(f"{prefix} 里不认识的字段：{'、'.join(unknown)}——只认 {' / '.join(ENTRY_KEYS)}")
        for key in TEXT_FIELDS:
            if entry.get(key) is not None and not isinstance(entry.get(key), str):
                problems.append(f"{prefix}.{key} 要是文字")
        tags = entry.get("tags")
        if tags is not None:
            if not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags):
                problems.append(f"{prefix}.tags 要是文字数组")
            elif len(tags) > MAX_TAGS:
                problems.append(f"{prefix}.tags 最多存 {MAX_TAGS} 个，现在有 {len(tags)} 个")
        cover = entry.get("cover")
        if cover is not None:
            good = (isinstance(cover, Mapping) and cover.get("kind") in COVER_KINDS and all(k in ("kind", "shot") for k in cover)
                    and (cover.get("kind") != "frame" or (isinstance(cover.get("shot"), str) and cover["shot"].strip())))
            if not good:
                problems.append(f"{prefix}.cover 要是 {{kind: poster}} 或 {{kind: frame, shot: 镜号}}")
        limits = entry.get("limits")
        if limits is not None:
            if not isinstance(limits, Mapping):
                problems.append(f"{prefix}.limits 必须是对象")
            else:
                unknown = [str(k) for k in limits if k not in LIMIT_KEYS]
                if unknown:
                    problems.append(f"{prefix}.limits 里不认识的键：{'、'.join(unknown)}——只认 {' / '.join(LIMIT_KEYS)}")
                for key, value in limits.items():
                    if key not in LIMIT_KEYS or value is None or clean_limit(key, value) is not None:
                        continue
                    if key in COUNT_LIMITS:
                        problems.append(f"{prefix}.limits.{key} 要是正整数；不想检查这一项就写 null")
                    elif key in SECOND_LIMITS:
                        problems.append(f"{prefix}.limits.{key} 要是大于 0 的秒数；不想检查这一项就写 null")
                    else:
                        problems.append(f"{prefix}.limits.{key} 要是画幅数组，写成 9:16 这样的比例；不想检查这一项就写 null")
        reviewed = entry.get("reviewed")
        if reviewed is not None and not (isinstance(reviewed, Mapping) and isinstance(reviewed.get("hash"), str) and reviewed["hash"]):
            problems.append(f"{prefix}.reviewed 要是 {{hash, at}}——它由「标为已审核」写入，不要手改")
    return problems


def clean_tag(tag: Any) -> str:
    """标签存盘的写法：去掉首尾空白和开头的 #（半角 / 全角）——# 由程序在导出和计数时加。"""

    return str(tag or "").strip().lstrip("#＃").strip()


def clean_tags(tags: Any) -> list[str]:
    return [tag for tag in (clean_tag(item) for item in tags) if tag] if isinstance(tags, (list, tuple)) else []


def clean_block(block: Any, previous: Any = None) -> dict[str, Any] | None:
    """界面提交的 ``publish`` 块 → 存盘的样子。

    * 标签去掉开头的 # 和空项；空的文字字段、没选的封面、空的 limits 不存。
    * **审核标记只认盘上已有的**（``previous``）：请求体里带来的 ``reviewed`` 一律丢掉——审核只能走「标为已审核」那个动作，
      由程序按当时的稿子、封面、成片算哈希。稿子改了不用在这里撤标记：哈希对不上，状态自己就回到待审核。
    * 一个平台都没有 = None（调用方把整个键删掉，老项目的样子）。选了平台但还没写字的空稿子保留（它记着「选了这个平台」）。
    """

    entries = block.get("platforms") if isinstance(block, Mapping) else None
    if not isinstance(entries, Mapping):
        return None
    marks = block_of({BLOCK_KEY: previous}) if isinstance(previous, Mapping) else {}
    out: dict[str, Any] = {}
    for pid, entry in entries.items():
        if not isinstance(entry, Mapping):
            continue
        row: dict[str, Any] = {}
        for key in TEXT_FIELDS:
            if isinstance(entry.get(key), str) and entry[key].strip():
                row[key] = entry[key]
        tags = clean_tags(entry.get("tags"))
        if tags:
            row["tags"] = tags
        cover = entry.get("cover")
        if isinstance(cover, Mapping) and cover.get("kind") in COVER_KINDS:
            row["cover"] = {"kind": cover["kind"], "shot": str(cover.get("shot") or "").strip()} if cover["kind"] == "frame" else {"kind": "poster"}
        limits = entry.get("limits")
        if isinstance(limits, Mapping) and limits:
            row["limits"] = dict(limits)
        mark = (marks.get(str(pid)) or {}).get("reviewed")
        if isinstance(mark, Mapping):
            row["reviewed"] = dict(mark)
        out[str(pid)] = row
    return {"platforms": out} if out else None


# ---------------------------------------------------------------------------- 计数与检查


def char_count(text: Any) -> int:
    """字数 = 去掉首尾空白后的字符数（一个汉字、字母、标点各算 1）。界面的实时计数用同一个口径。"""

    return len(str(text or "").strip())


def tags_text(tags: Any, *, inline: bool = True) -> str:
    """标签拼成能直接贴的样子：写在简介里的平台是「#a #b」，有单独标签栏的平台一行一个、不带 #。"""

    cleaned = clean_tags(tags)
    return " ".join(f"#{tag}" for tag in cleaned) if inline else "\n".join(cleaned)


def description_count(entry: Mapping[str, Any], *, inline: bool) -> int:
    """简介占的字数；话题写在简介里的平台把「#a #b」连同中间隔开的一格也算进去。"""

    body = char_count(entry.get("description"))
    tags = len(tags_text(entry.get("tags"), inline=True)) if inline else 0
    return body + tags + (1 if body and tags else 0)


def effective_limits(pid: Any, entry: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """这个平台实际拿来检查的上限：表里的值，被项目里的 ``limits`` 逐项覆盖（写 null = 不检查）。"""

    row = platform(pid)
    out = {key: (row["limits"][key]["value"] if row else None) for key in LIMIT_KEYS}
    overrides = entry.get("limits") if isinstance(entry, Mapping) and isinstance(entry.get("limits"), Mapping) else {}
    for key, value in overrides.items():
        if key in out:
            out[key] = clean_limit(key, value)
    return out


def aspect_fits(width: Any, height: Any, aspects: Any) -> bool:
    if not (_is_number(width) and _is_number(height) and width > 0 and height > 0):
        return True   # 量不出来的不判
    ratio = width / height
    wanted = [value for value in (parse_aspect(item) for item in (aspects or ())) if value]
    return not wanted or any(abs(ratio - value) / value <= ASPECT_TOLERANCE for value in wanted)


def is_empty(entry: Mapping[str, Any]) -> bool:
    return not char_count(entry.get("title")) and not char_count(entry.get("description")) and not clean_tags(entry.get("tags"))


_FIX_LIMIT = "或在「按发布页改上限」里填平台当时提示的数"


def check_platform(
    pid: Any,
    entry: Mapping[str, Any],
    *,
    limits: Mapping[str, Any] | None = None,
    final: Mapping[str, Any] | None = None,
    cover: Mapping[str, Any] | None = None,
) -> list[str]:
    """一个平台的发布稿对照约束表的检查，返回告警字符串（空 = 没发现问题）。只做能数的；上限是 None 的那一项不查。

    ``final``：成片的 ``{width, height, duration}``（没有成片 / 量不出来 = None，画幅与时长两项不查）；
    ``cover``：选的封面 ``{exists, width, height}``（没选 = None）。
    """

    row = platform(pid) or {"label": str(pid), "title": "optional", "tags_inline": True}
    limits = dict(limits) if limits is not None else effective_limits(pid, entry)
    head = f"全集：发布稿（{row['label']}）"
    out: list[str] = []
    if is_empty(entry):
        return [f"{head}还是空的——写上标题、简介或话题标签，或点「AI 起草」先出一份草稿"]

    title = char_count(entry.get("title"))
    if row["title"] == "required" and not title:
        out.append(f"{head}还没写标题——补上标题，这个平台的标题是必填的")
    if title and row["title"] != "none":
        if limits.get("title_max") and title > limits["title_max"]:
            out.append(f"{head}标题 {title} 字，超过上限 {limits['title_max']} 字——删掉 {title - limits['title_max']} 字，{_FIX_LIMIT}")
        if limits.get("title_min") and title < limits["title_min"]:
            out.append(f"{head}标题 {title} 字，不到下限 {limits['title_min']} 字——补到 {limits['title_min']} 字，{_FIX_LIMIT}")

    inline = bool(row["tags_inline"])
    tags = clean_tags(entry.get("tags"))
    body = description_count(entry, inline=inline)
    if limits.get("description_max") and body > limits["description_max"]:
        what = "简介加话题标签共" if inline and tags else "简介"
        out.append(f"{head}{what} {body} 字，超过上限 {limits['description_max']} 字——删掉 {body - limits['description_max']} 字，{_FIX_LIMIT}")
    if limits.get("tags_max") and len(tags) > limits["tags_max"]:
        out.append(f"{head}话题标签 {len(tags)} 个，超过上限 {limits['tags_max']} 个——删掉 {len(tags) - limits['tags_max']} 个，{_FIX_LIMIT}")
    seen: set[str] = set()
    for tag in tags:
        if re.search(r"[\s#＃]", tag):
            out.append(f"{head}话题标签「{tag}」里有空格或井号——写成一个连续的词，井号由程序在导出时加")
        elif limits.get("tag_max_chars") and len(tag) > limits["tag_max_chars"]:
            out.append(f"{head}话题标签「{tag}」有 {len(tag)} 字，超过单个标签的上限 {limits['tag_max_chars']} 字——缩短这个标签，{_FIX_LIMIT}")
        if tag.casefold() in seen:
            out.append(f"{head}话题标签「{tag}」写了两遍——删掉重复的那个")
        seen.add(tag.casefold())

    if final:
        width, height, seconds = final.get("width"), final.get("height"), final.get("duration")
        if limits.get("video_aspects") and not aspect_fits(width, height, limits["video_aspects"]):
            out.append(f"{head}成片画幅 {int(width)}×{int(height)}，不在这个平台推荐的 {' / '.join(limits['video_aspects'])} 里——"
                       "换一个平台发，或按这个画幅另出一版；这只是推荐，平台不一定拒收")
        if _is_number(seconds) and seconds > 0:
            if limits.get("video_max_seconds") and seconds > limits["video_max_seconds"] + 0.05:
                out.append(f"{head}成片 {seconds:.1f} 秒，超过这个平台的时长上限 {limits['video_max_seconds']:g} 秒——剪短再发，{_FIX_LIMIT}")
            if limits.get("video_min_seconds") and seconds < limits["video_min_seconds"] - 0.05:
                out.append(f"{head}成片 {seconds:.1f} 秒，不到这个平台的时长下限 {limits['video_min_seconds']:g} 秒——换一个平台发，{_FIX_LIMIT}")

    if cover is not None:
        if not cover.get("exists"):
            out.append(f"{head}选的封面文件不在了——重新选一张封面，海报或某一镜的首帧")
        elif limits.get("cover_aspects") and not aspect_fits(cover.get("width"), cover.get("height"), limits["cover_aspects"]):
            out.append(f"{head}封面画幅 {int(cover['width'])}×{int(cover['height'])}，不在这个平台推荐的 {' / '.join(limits['cover_aspects'])} 里——"
                       "换一张，或到平台发布页上裁；这只是推荐")
    return out


# ---------------------------------------------------------------------------- 封面、成片、审核标记

# sha256 / ffprobe 的结果按 (路径, 字节数, 修改时间) 记在内存里：发布稿页每次打开都要算状态，成片动辄上百 MB，不能回回重算
_SHA_CACHE: dict[tuple[str, int, int], str] = {}
_PROBE_CACHE: dict[tuple[str, int, int], dict[str, Any] | None] = {}
_CACHE_MAX = 64


def _stat_key(path: Path) -> tuple[str, int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return (str(path), stat.st_size, stat.st_mtime_ns)


def file_sha256(path: str | Path | None) -> str | None:
    """文件内容的 sha256；文件不在 / 读不了 = None。"""

    if path is None:
        return None
    target = Path(path)
    key = _stat_key(target) if target.is_file() else None
    if key is None:
        return None
    if key not in _SHA_CACHE:
        digest = hashlib.sha256()
        try:
            with target.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
        except OSError:
            return None
        if len(_SHA_CACHE) >= _CACHE_MAX:
            _SHA_CACHE.clear()
        _SHA_CACHE[key] = digest.hexdigest()
    return _SHA_CACHE[key]


def final_info(path: str | Path | None, kind: str = "") -> dict[str, Any] | None:
    """成片的宽高、时长与哈希；成片不在 = None。ffprobe 用不了时宽高时长是 None（画幅与时长两项就不查），哈希照算。"""

    if path is None or not Path(path).is_file():
        return None
    target = Path(path)
    key = _stat_key(target)
    if key is None:
        return None
    if key not in _PROBE_CACHE:
        from .media import MediaValidationError, probe_media

        try:
            info = probe_media(target)
            probed: dict[str, Any] | None = {"width": info.width, "height": info.height, "duration": info.duration_seconds}
        except MediaValidationError:
            probed = None
        if len(_PROBE_CACHE) >= _CACHE_MAX:
            _PROBE_CACHE.clear()
        _PROBE_CACHE[key] = probed
    probed = _PROBE_CACHE[key] or {}
    return {"kind": kind, "file": target.name, "width": probed.get("width"), "height": probed.get("height"),
            "duration": probed.get("duration"), "sha256": file_sha256(target)}


def cover_file(spec: Mapping[str, Any], cover: Any) -> tuple[Path | None, str]:
    """选的封面指向哪个文件：``(路径或 None, 人话来源)``。海报 = 最新一张成品；首帧 = ``01_frames/<镜>.png``。
    镜号必须是本集真有的镜——它会拼进路径，不认识的一律当「文件不在了」。"""

    if not isinstance(cover, Mapping):
        return None, ""
    if cover.get("kind") == "poster":
        from .poster import latest_poster_path

        return latest_poster_path(spec), "海报"
    if cover.get("kind") == "frame":
        shot = str(cover.get("shot") or "")
        known = {str(s.get("id")) for s in spec.get("shots", ()) if isinstance(s, Mapping)}
        if shot not in known:
            return None, f"{shot} 首帧"
        return Path(str(spec["output_root"])) / "01_frames" / f"{shot}.png", f"{shot} 首帧"
    return None, ""


def cover_info(spec: Mapping[str, Any], cover: Any) -> dict[str, Any] | None:
    """选的封面的现状 ``{kind, shot, source, exists, width, height, sha256, path}``；没选封面 = None。"""

    if not isinstance(cover, Mapping) or cover.get("kind") not in COVER_KINDS:
        return None
    path, source = cover_file(spec, cover)
    exists = bool(path and path.is_file())
    width = height = None
    if exists:
        try:
            from PIL import Image

            with Image.open(path) as image:
                width, height = image.size
        except Exception:  # noqa: BLE001 - 封面读不出尺寸只是不查比例，不该让整页状态挂掉
            width = height = None
    return {"kind": cover["kind"], "shot": str(cover.get("shot") or "") if cover["kind"] == "frame" else "", "source": source,
            "exists": exists, "width": width, "height": height, "sha256": file_sha256(path) if exists else None,
            "path": path if exists else None}


def review_hash(pid: Any, entry: Mapping[str, Any], *, cover_sha: str | None, final_sha: str | None) -> str:
    """「审的是哪一份」的稳定哈希：这个平台的稿子（标题 / 简介 / 标签 / 备注 / 封面选的是谁）+ 封面文件 + 成片文件。
    三样里改了任何一样，哈希就变，审核标记自动失效。项目里覆盖的上限不算：它只影响检查，不改要贴出去的东西。"""

    cover = entry.get("cover") if isinstance(entry.get("cover"), Mapping) else None
    return stable_json_hash({
        "platform": str(pid),
        "title": str(entry.get("title") or "").strip(),
        "description": str(entry.get("description") or "").strip(),
        "tags": clean_tags(entry.get("tags")),
        "memo": str(entry.get("memo") or "").strip(),
        "cover": {"kind": cover.get("kind"), "shot": str(cover.get("shot") or "")} if cover else None,
        "cover_sha256": cover_sha,
        "final_sha256": final_sha,
    })


def platform_state(spec: Mapping[str, Any], pid: str, entry: Mapping[str, Any], final: Mapping[str, Any] | None) -> dict[str, Any]:
    """一个平台的发布稿现在的样子：检查告警、审核状态、实际用的上限、字数、封面。"""

    row = platform(pid) or {"label": pid, "title": "optional", "tags_inline": True}
    cover = cover_info(spec, entry.get("cover"))
    limits = effective_limits(pid, entry)
    warnings = check_platform(pid, entry, limits=limits, final=final, cover=cover)
    current = review_hash(pid, entry, cover_sha=cover.get("sha256") if cover else None, final_sha=final.get("sha256") if final else None)
    mark = entry.get("reviewed") if isinstance(entry.get("reviewed"), Mapping) else None
    reviewed = bool(mark) and mark.get("hash") == current
    stale = bool(mark) and not reviewed
    status = "has_problems" if warnings else ("ready" if reviewed else "pending_review")
    return {
        "id": pid, "label": row["label"], "status": status,
        "status_text": STATUS_TEXT["stale" if status == "pending_review" and stale else status],
        "reviewed": reviewed, "stale": stale, "reviewed_at": str(mark.get("at") or "") if mark else "",
        "warnings": warnings, "limits": limits, "hash": current,
        "counts": {"title": char_count(entry.get("title")), "description": description_count(entry, inline=bool(row["tags_inline"])),
                   "tags": len(clean_tags(entry.get("tags")))},
        "cover": {key: cover[key] for key in ("kind", "shot", "source", "exists", "width", "height")} if cover else None,
        "cover_path": cover.get("path") if cover else None,
    }


def states(spec: Mapping[str, Any], final: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """spec 里写了发布稿的每个平台的状态，按约束表的平台顺序排（表里没有的排最后）。"""

    entries = block_of(spec)
    order = {pid: index for index, pid in enumerate(platform_ids())}
    return [platform_state(spec, pid, entries[pid], final) for pid in sorted(entries, key=lambda p: (order.get(p, len(order)), p))]


def review_mark(current_hash: str, now: datetime | None = None) -> dict[str, str]:
    return {"hash": current_hash, "at": (now or datetime.now()).astimezone().isoformat(timespec="seconds")}


# ---------------------------------------------------------------------------- AI 起草（一次文本模型请求）

DRAFT_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["platforms"],
    "properties": {
        "platforms": {
            "type": "array",
            "description": "每个要写的平台一项",
            "items": {
                "type": "object",
                "required": ["id", "title", "description", "tags"],
                "properties": {
                    "id": {"type": "string", "description": "平台 id，照抄给你的那个"},
                    "title": {"type": "string", "description": "标题；没有单独标题栏的平台给空字符串"},
                    "description": {"type": "string", "description": "简介正文，不带 # 标签"},
                    "tags": {"type": "array", "items": {"type": "string"}, "description": "话题标签，每个是一个连续的词，不带 #"},
                },
            },
        },
    },
}


def _dialogue_digest(spec: Mapping[str, Any]) -> str:
    """台词与旁白按出场顺序排成「谁：说了什么」，带到 ``DIALOGUE_MAX_CHARS`` 字为止——给模型知道这一集讲了什么，不必全文。"""

    cast = spec.get("cast") if isinstance(spec.get("cast"), Mapping) else {}
    rows: list[str] = []
    for shot in spec.get("shots") or ():
        if not isinstance(shot, Mapping):
            continue
        for line in shot.get("lines") or ():
            if isinstance(line, Mapping) and str(line.get("zh") or line.get("en") or "").strip():
                who = str(line.get("who") or "")
                member = cast.get(who) if isinstance(cast.get(who), Mapping) else {}
                rows.append(f"{member.get('name') or who or '旁白'}：{str(line.get('zh') or line.get('en')).strip()}")
    narration = spec.get("voice_over") if isinstance(spec.get("voice_over"), Mapping) else {}
    for line in narration.get("lines") or ():
        if isinstance(line, Mapping) and str(line.get("zh") or "").strip():
            rows.append(f"旁白：{str(line['zh']).strip()}")
    text = "\n".join(rows)
    return text if len(text) <= DIALOGUE_MAX_CHARS else text[:DIALOGUE_MAX_CHARS].rstrip() + "\n……（后面的台词略）"


def draft_material(spec: Mapping[str, Any]) -> dict[str, Any]:
    """起草看的全部材料：剧名、梗概、单集契约的前提与钩子、台词摘要。也拿它算「草稿是不是按旧剧本写的」。"""

    contract = spec.get("episode_contract") if isinstance(spec.get("episode_contract"), Mapping) else {}
    return {
        "title": str(spec.get("title_zh") or spec.get("title_en") or spec.get("id") or "").strip(),
        "logline": str(spec.get("logline") or "").strip(),
        "premise": str(contract.get("premise") or "").strip(),
        "hook": str(contract.get("hook") or "").strip(),
        "dialogue": _dialogue_digest(spec),
    }


def _platform_brief(pid: str, limits: Mapping[str, Any]) -> str:
    row = platform(pid) or {"label": pid, "title": "optional", "tags_inline": True}
    parts: list[str] = []
    if row["title"] == "none":
        parts.append("没有单独的标题栏，title 给空字符串")
    else:
        span = [f"不少于 {limits['title_min']} 字"] if limits.get("title_min") else []
        span += [f"不超过 {limits['title_max']} 字"] if limits.get("title_max") else []
        parts.append("标题" + ("、".join(span) if span else "没有给上限，宁短勿长"))
    if limits.get("description_max"):
        parts.append(f"简介不超过 {limits['description_max']} 字" + ("（话题标签的字数也算在里面）" if row["tags_inline"] else ""))
    else:
        parts.append("简介没有给上限，写两三句就够")
    parts.append(f"话题标签不超过 {limits['tags_max']} 个" if limits.get("tags_max") else "话题标签 3 到 5 个")
    if limits.get("tag_max_chars"):
        parts.append(f"单个标签不超过 {limits['tag_max_chars']} 字")
    return f"- {pid}（{row['label']}）：" + "；".join(parts)


def build_draft_prompt(spec: Mapping[str, Any], pids: list[str]) -> tuple[str, str]:
    """返回 ``(system_prompt, user_prompt)``。平台的字数与标签上限照当前生效的值（表 + 项目覆盖）写给模型。"""

    system_prompt = (
        "你在给一集竖屏短剧写发到各平台时用的文字：标题、简介、话题标签。成片已经做完，你只写发布文字，不改剧情。\n\n"
        "规则（每条都要守）：\n"
        "1. 只根据给你的剧名、梗概和台词摘要来写；不编造剧里没有的情节和人物，不写奖项、播放量、更新时间这类没有依据的话。\n"
        "2. 标题和简介要让没看过的人想点开：点出人物的处境和悬念，不交代结局，不说出反转的答案。\n"
        "3. 给你的每个平台各写一份，id 照抄；按它的字数和标签数量写，写了「没有单独的标题栏」的平台 title 给空字符串。\n"
        "4. tags 是话题标签数组：每个标签是一个连续的词，不带 #、不带空格；先放题材和看点，不放与内容无关的热词。\n"
        "5. description 里不写 # 标签（标签只放在 tags 里），不写求点赞求关注的套话，也不写「AI 生成」的标注——"
        "那由发布的人按平台规定处理。\n"
        "6. 用剧本的语言写。\n\n"
        "你写的只是草稿，之后有人改、有人审；超出上限的地方程序会标出来，不会替你截断。"
    )
    material = draft_material(spec)
    entries = block_of(spec)
    user_parts = [f"剧名：{material['title']}"]
    for label, key in (("一句话梗概", "logline"), ("这一集的前提", "premise"), ("开场钩子", "hook")):
        if material[key]:
            user_parts.append(f"{label}：{material[key]}")
    if material["dialogue"]:
        user_parts.append("台词摘要（按出场顺序）：\n" + material["dialogue"])
    user_parts.append("要写的平台：\n" + "\n".join(_platform_brief(pid, effective_limits(pid, entries.get(pid))) for pid in pids))
    return system_prompt, "\n\n".join(user_parts)


def verify_draft(structured: Any, pids: list[str]) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """模型返回的结构校验：``({平台: {title, description, tags}}, 没给出能用稿子的平台)``。

    只收要的平台；title / description 必须是文字、tags 必须是数组（里面不是文字的项丢掉），形状不对的那一份整份不要。
    **不截断、不改字**：超了上限照原样留着，由检查标出来。一份能用的都没有就抛 ``PublishError``。
    """

    items = structured.get("platforms") if isinstance(structured, Mapping) else None
    if not isinstance(items, list):
        raise PublishError(BAD_SHAPE_MESSAGE)
    out: dict[str, dict[str, Any]] = {}
    for item in items:
        if not isinstance(item, Mapping):
            continue
        pid = str(item.get("id") or "").strip()
        if pid not in pids or pid in out:
            continue
        if not isinstance(item.get("title"), str) or not isinstance(item.get("description"), str) or not isinstance(item.get("tags"), list):
            continue
        row = {"title": item["title"].strip(), "description": item["description"].strip(),
               "tags": clean_tags([tag for tag in item["tags"] if isinstance(tag, str)])}
        if is_empty(row):
            continue
        out[pid] = row
    if not out:
        raise PublishError(BAD_SHAPE_MESSAGE)
    return out, [pid for pid in pids if pid not in out]


def draft_path(spec: Mapping[str, Any]) -> Path:
    return Path(str(spec["output_root"])) / "manifests" / DRAFT_FILENAME


def load_draft(spec: Mapping[str, Any]) -> dict[str, Any] | None:
    path = draft_path(spec)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("platforms"), dict) else None


def wanted_platforms(pids: Any) -> list[str]:
    """请求里要起草的平台：去重、只留表里有的，按表的顺序。"""

    asked = {str(pid) for pid in pids} if isinstance(pids, (list, tuple)) else set()
    return [pid for pid in platform_ids() if pid in asked]


def run_draft(episode_id: str, pids: list[str], *, project_root: str | Path | None = None) -> dict[str, Any]:
    """一次文本模型请求 → 结构校验 → 写 ``manifests/publish_draft.json``。返回写下的记录。不写 spec、不重试。"""

    from . import scriptgen
    from .genre_review import _model_name
    from .spec import load_spec
    from .state import atomic_write_json

    spec = load_spec(episode_id, project_root=project_root)
    load_table()
    pids = wanted_platforms(pids)
    if not pids:
        raise PublishError(NO_PLATFORM_MESSAGE)
    system_prompt, user_prompt = build_draft_prompt(spec, pids)
    structured, cost_usd, usage_tokens, backend = scriptgen._dispatch(system_prompt, user_prompt, json_schema=DRAFT_JSON_SCHEMA)
    drafted, missing = verify_draft(structured, pids)
    record = {
        "model": _model_name(backend),
        "backend": backend,
        "created_at": time.time(),
        "requested": pids,
        "platforms": drafted,
        "missing": missing,
        "material_hash": stable_json_hash(draft_material(spec)),
        "usage_tokens": usage_tokens,
        "cost_usd": cost_usd,
    }
    path = draft_path(spec)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(path, record)
    return record


def draft_state(spec: Mapping[str, Any]) -> dict[str, Any] | None:
    """接口用：上次的 AI 草稿 + 是否按旧剧本写的 + 每份草稿按当前上限查出来的告警（只查文字，不查成片与封面）。没起草过 = None。"""

    record = load_draft(spec)
    if record is None:
        return None
    entries = block_of(spec)
    stale = str(record.get("material_hash") or "") != stable_json_hash(draft_material(spec))
    rows: dict[str, Any] = {}
    for pid, row in record["platforms"].items():
        if not isinstance(row, Mapping) or platform(pid) is None:
            continue
        draft = {"title": str(row.get("title") or ""), "description": str(row.get("description") or ""), "tags": clean_tags(row.get("tags"))}
        rows[str(pid)] = {**draft, "warnings": check_platform(pid, draft, limits=effective_limits(pid, entries.get(pid)))}
    return {"created_at": record.get("created_at"), "model": str(record.get("model") or ""), "platforms": rows,
            "missing": [str(pid) for pid in (record.get("missing") or ())], "stale": stale, "note": STALE_DRAFT_NOTE if stale else ""}


# ---------------------------------------------------------------------------- 导出：给人复制粘贴的文字


def _fenced(text: str) -> list[str]:
    return ["```text", str(text or "").replace("```", "'''"), "```", ""]


def post_markdown(spec: Mapping[str, Any], entry: Mapping[str, Any], state: Mapping[str, Any], *, cover_file_name: str = "") -> str:
    """一个平台的发布稿：标题、简介、话题标签各成一段围栏块（整段复制即可），再跟封面、备注、检查结果。"""

    row = platform(state["id"]) or {"label": state["id"], "title": "optional", "tags_inline": True}
    title = spec.get("title_zh") or spec.get("title_en") or spec.get("id")
    lines = [f"# {row['label']} · 发布稿 · {title}", "",
             f"- 状态：{state['status_text']}",
             f"- 说明：{HANDOFF_NOTE}",
             "- AI 生成标注：平台通常要求给 AI 生成的内容打标；怎么标由发布的人按平台当时的规定决定，可参考包里的 ai_disclosure.md。",
             ""]
    if row["title"] != "none" or str(entry.get("title") or "").strip():
        lines += ["## 标题", ""] + _fenced(str(entry.get("title") or "").strip())
        if row["title"] == "none":
            lines += ["（这个平台没有单独的标题栏：要用就并进简介的开头。）", ""]
    lines += ["## 简介", ""] + _fenced(str(entry.get("description") or "").strip())
    lines += ["## 话题标签", ""] + _fenced(tags_text(entry.get("tags"), inline=bool(row["tags_inline"])))
    lines += [("（这个平台的话题写在简介里：把上面这一段接在简介后面，贴进同一栏。）" if row["tags_inline"]
               else "（这个平台有单独的标签栏：一行一个，逐个填进去。）"), ""]
    cover = state.get("cover")
    lines += ["## 封面", ""]
    if cover and cover_file_name:
        lines.append(f"{cover_file_name}（来自 {cover.get('source') or '项目'}）")
    elif cover:
        lines.append(f"选的是 {cover.get('source') or '一张图'}，但文件不在了，没有带进包里。")
    else:
        lines.append("没有选封面：到平台发布页上从视频里挑一帧，或回到项目里选一张再导出。")
    lines.append("")
    if str(entry.get("memo") or "").strip():
        lines += ["## 备注", "", str(entry["memo"]).strip(), ""]
    lines += ["## 检查结果", ""]
    if state["warnings"]:
        lines += [f"- {warning.split('：', 1)[-1]}" for warning in state["warnings"]]
    else:
        lines.append("- 没有发现超限：按约束表里填了的项查过。")
    lines += ["", "> 上限是经验值，以平台发布页当时的提示为准；表里没填的项没有检查。", ""]
    return "\n".join(lines)


def readme_markdown(spec: Mapping[str, Any], rows: list[Mapping[str, Any]]) -> str:
    """发布目录的说明：这是什么、每个平台的状态、AI 标注去哪看。"""

    title = spec.get("title_zh") or spec.get("title_en") or spec.get("id")
    lines = [f"# 发布稿 · {title}", "", HANDOFF_NOTE, "",
             "每个平台一个文件夹：post.md 里标题、简介、话题标签各成一段，整段复制到平台发布页对应的栏里；"
             "cover.png 是选好的封面（选了且文件在才有）；checks.json 是这个平台的检查结果与用到的上限。", "",
             "| 平台 | 状态 | 检查问题 |", "|---|---|---|"]
    lines += [f"| {row['label']} | {row['status_text']} | {len(row['warnings'])} |" for row in rows]
    lines += ["",
              "- 「已审核，可以拿去提交」= 有人看过这一份稿子、封面和成片，之后没再改过。它不表示已经提交。",
              "- 平台通常要求给 AI 生成的内容打标：怎么标由发布的人按平台当时的规定决定，工具清单与说明见上一级的 ai_disclosure.md。",
              "- 字数与标签上限是经验值，以平台发布页当时的提示为准；表里没填的项没有检查。", ""]
    return "\n".join(lines)


def checks_payload(state: Mapping[str, Any]) -> dict[str, Any]:
    """随包的检查结果：状态、告警、实际用的上限（连同表里的置信度与依据；项目里覆盖过的标 ``from: project``）。"""

    row = platform(state["id"])
    limits: dict[str, Any] = {}
    for key in LIMIT_KEYS:
        table = (row["limits"][key] if row else None) or {"value": None, "confidence": "未填", "basis": ""}
        value = state["limits"].get(key)
        overridden = value != table["value"]
        limits[key] = {"value": value, "from": "project" if overridden else "table",
                       "confidence": "项目里填的" if overridden else table["confidence"],
                       "basis": "项目里按平台发布页的提示填的" if overridden else table["basis"]}
    return {"schema_version": 1, "platform": state["id"], "label": state["label"], "status": state["status"],
            "status_text": state["status_text"], "reviewed": state["reviewed"], "reviewed_at": state["reviewed_at"],
            "problems": list(state["warnings"]), "counts": dict(state["counts"]), "limits": limits,
            "note": "上限是经验值，以平台发布页当时的提示为准；value 为 null 的项没有检查。"}


__all__ = [
    "PublishError", "TABLE_PATH", "PLATFORM_ID_RE", "BLOCK_KEY", "ENTRY_KEYS", "LIMIT_KEYS", "COUNT_LIMITS", "SECOND_LIMITS", "ASPECT_LIMITS",
    "TITLE_MODES", "COVER_KINDS", "TASK_KIND", "REMOTE_COST_NOTE", "MISSING_TABLE_MESSAGE", "BAD_SHAPE_MESSAGE",
    "NO_PLATFORM_MESSAGE", "STALE_DRAFT_NOTE", "STATUS_TEXT", "HANDOFF_NOTE", "DRAFT_JSON_SCHEMA",
    "parse_aspect", "clean_limit", "load_table", "platforms", "platform", "platform_ids", "platform_label", "table_payload",
    "block_of", "validate", "clean_tag", "clean_tags", "clean_block", "char_count", "tags_text", "description_count",
    "effective_limits", "aspect_fits", "is_empty", "check_platform", "file_sha256", "final_info", "cover_file", "cover_info",
    "review_hash", "platform_state", "states", "review_mark", "draft_material", "build_draft_prompt", "verify_draft",
    "draft_path", "load_draft", "wanted_platforms", "run_draft", "draft_state", "post_markdown", "readme_markdown", "checks_payload",
]
