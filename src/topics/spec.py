"""选题卡项目文件：归一化 / 读 / 写 / 编号 / 归档（契约 docs/topics-spec.md §4）。

跟配乐 ``music.spec``、剧本工作台 ``script.spec`` 一个思路：一处边界把形状校验完，后面的模块只认归一化后的字典。
归一化后多两个运行时键 ``output_root``（``output/topics/<ID>``，这个模块目前不产出文件，只是让回收站按统一布局搬）
与 ``project_root``，写盘时去掉（``to_disk``）。

一张选题卡 = 一次「围绕这几条热点 / 这个想法，有哪些切入角度」的探索：

* ``trends``：出卡时勾选的热点的**快照**（标题 / 链接 / 来源 / 热度 / 抓取时间）。热点缓存会被下一次刷新盖掉，
  卡上留一份才说得清「当时是看着什么定的」。
* ``angles``：切入角度。模型出的（``source: model``）和手写的（``hand``）放在一起；每次「出选题卡」都是**追加**，
  从不覆盖已有的角度。分项分是 1–5 的整数，``scored_by`` 记每一项是模型判断还是人改过。
* ``generations``：每次模型请求留一条记录（时间、模型、出了哪几个角度、丢了几个没过校验的）。

总分与结论**不落盘**：读的时候按随包的权重现算（``topics.scoring``），改了权重老卡跟着变。
"""

from __future__ import annotations

import copy
import json
import os
import re
from datetime import date
from pathlib import Path
from typing import Any, Iterable, Mapping

from genkit import trash
from genkit.ids import ID_RE, next_episode_id
from genkit.paths import data_root as _data_root

from . import scoring

MODULE = "topics"
ID_PREFIX = "TP"
CONTENT_DIR = Path("content") / "topics"
OUTPUT_DIR = Path("output") / "topics"

LANGUAGES = ("zh", "en")
# 这个角度更适合拿去做什么（交接时默认跳哪个新建页；只是建议，两个按钮都在）
FORMATS = ("drama", "clip", "either")
FORMAT_LABELS = {"drama": "短剧", "clip": "单条视频", "either": "都可以"}
ANGLE_SOURCES = ("model", "hand")
SCORERS = ("model", "hand")

MAX_TRENDS = 12          # 一张卡最多带几条热点（再多提示词就成了榜单复述）
MAX_ANGLES = 40
MAX_GENERATIONS = 200   # 出卡记录只留最近这么多条
MAX_POINTS = 6
TITLE_MAX = 80
IDEA_MAX = 2000
NOTE_MAX = 500
HOOK_MAX = 300
POINT_MAX = 200
REASON_MAX = 300
COUNT_MIN, COUNT_MAX, DEFAULT_COUNT = 2, 6, 4

_ANGLE_ID = re.compile(r"A(\d+)\Z")


class TopicSpecError(ValueError):
    """选题卡缺字段或形状不对。"""


# ---------------------------------------------------------------------------- 路径 / 编号


def content_dir(project_root: Path) -> Path:
    return Path(project_root) / CONTENT_DIR


def spec_path(project_root: Path, spec_id: str) -> Path:
    return content_dir(project_root) / f"{spec_id}.json"


def existing_ids(project_root: Path) -> list[str]:
    root = content_dir(project_root)
    if not root.is_dir():
        return []
    return sorted(p.stem for p in root.glob("*.json") if p.is_file())


def next_id(existing: Iterable[str], *, today: date | None = None) -> str:
    """TP-20261202-1、TP-20261202-2…（按天编号）。"""

    return next_episode_id(existing, prefix=ID_PREFIX, today=today)


def next_angle_id(existing: Iterable[str]) -> str:
    """A1、A2…：取现有最大序号 + 1（删过的序号不回收，免得「A2」前后指两个不同的角度）。"""

    numbers = [int(m.group(1)) for m in (_ANGLE_ID.match(str(x)) for x in existing) if m]
    return f"A{max(numbers, default=0) + 1}"


# ---------------------------------------------------------------------------- 归一化


def _text(value: Any, field: str, *, limit: int, required: bool = False) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise TopicSpecError(f"{field} 要是文本")
    out = value.strip()
    if required and not out:
        raise TopicSpecError(f"{field} 不能为空")
    if len(out) > limit:
        raise TopicSpecError(f"{field} 太长了，最多 {limit} 个字")
    return out


def _choice(value: Any, field: str, choices: tuple[str, ...], *, default: str) -> str:
    if value is None or (isinstance(value, str) and not value.strip()):
        return default
    text = str(value).strip()
    if text not in choices:
        raise TopicSpecError(f"{field} 只能是 {' / '.join(choices)}，收到「{text}」")
    return text


def _list(raw: Any, field: str, *, limit: int) -> list[Any]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise TopicSpecError(f"{field} 要是数组")
    if len(raw) > limit:
        raise TopicSpecError(f"{field} 最多 {limit} 条，现在有 {len(raw)} 条")
    return raw


def _number(value: Any) -> float | int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        return None
    return value


def _trend(raw: Any, field: str) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise TopicSpecError(f"{field} 要是对象")
    url = _text(raw.get("url"), f"{field}.url", limit=2000)
    if url and not url.lower().startswith(("http://", "https://")):
        url = ""    # 链接只留 http / https；别的协议当没有（界面不会把它渲染成可点的链接）
    return {
        "title": _text(raw.get("title"), f"{field}.title", limit=200, required=True),
        "url": url,
        "source": _text(raw.get("source"), f"{field}.source", limit=64),
        "source_name": _text(raw.get("source_name"), f"{field}.source_name", limit=60),
        "heat": _number(raw.get("heat")),
        "heat_text": _text(raw.get("heat_text"), f"{field}.heat_text", limit=24),
        "published_at": _text(raw.get("published_at"), f"{field}.published_at", limit=40) or None,
        "fetched_at": _number(raw.get("fetched_at")),
    }


def _scores(raw: Any, field: str, table: Mapping[str, Any]) -> dict[str, int]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise TopicSpecError(f"{field} 要是对象")
    low, high = table["scale"]["min"], table["scale"]["max"]
    out: dict[str, int] = {}
    for key, value in raw.items():
        if value is None or value == "":
            continue    # 没打这一项：留空，总分就不合成
        if not scoring.valid_score(value, table):
            raise TopicSpecError(f"{field}.{key} 要是 {low} 到 {high} 的整数")
        out[str(key)] = int(value)
    return out


def _by_dimension(raw: Any, field: str, *, limit: int, choices: tuple[str, ...] | None = None) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise TopicSpecError(f"{field} 要是对象")
    out: dict[str, str] = {}
    for key, value in raw.items():
        if choices is not None:
            text = _choice(value, f"{field}.{key}", choices, default="")
        else:
            text = _text(value, f"{field}.{key}", limit=limit)
        if text:
            out[str(key)] = text
    return out


def _angle(raw: Any, field: str, table: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise TopicSpecError(f"{field} 要是对象")
    angle_id = _text(raw.get("id"), f"{field}.id", limit=16, required=True)
    if not ID_RE.fullmatch(angle_id):
        raise TopicSpecError(f"{field}.id 只能用英文、数字、下划线、点、短横线")
    points = [_text(p, f"{field}.points[{i}]", limit=POINT_MAX) for i, p in
              enumerate(_list(raw.get("points"), f"{field}.points", limit=MAX_POINTS))]
    scores = _scores(raw.get("scores"), f"{field}.scores", table)
    source = _choice(raw.get("source"), f"{field}.source", ANGLE_SOURCES, default="hand")
    scored_by = _by_dimension(raw.get("scored_by"), f"{field}.scored_by", limit=8, choices=SCORERS)
    return {
        "id": angle_id,
        "title": _text(raw.get("title"), f"{field}.title", limit=TITLE_MAX, required=True),
        "hook": _text(raw.get("hook"), f"{field}.hook", limit=HOOK_MAX),
        "points": [p for p in points if p],
        "format": _choice(raw.get("format"), f"{field}.format", FORMATS, default="either"),
        "stage": _choice(raw.get("stage"), f"{field}.stage", tuple(scoring.stage_ids(table)), default=scoring.UNKNOWN_STAGE),
        "scores": scores,
        "reasons": _by_dimension(raw.get("reasons"), f"{field}.reasons", limit=REASON_MAX),
        # 每一项分数是谁给的：没写的按这个角度的来源算（模型出的 = 模型判断，手写的 = 人给的）
        "scored_by": {key: scored_by.get(key, source) for key in scores},
        "why": _text(raw.get("why"), f"{field}.why", limit=REASON_MAX),
        "risk": _text(raw.get("risk"), f"{field}.risk", limit=REASON_MAX),
        "source": source,
        "created_at": _number(raw.get("created_at")),
    }


def _generation(raw: Any, field: str) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise TopicSpecError(f"{field} 要是对象")
    angles = [str(a) for a in _list(raw.get("angles"), f"{field}.angles", limit=MAX_ANGLES)]
    dropped = raw.get("dropped")
    return {
        "at": _number(raw.get("at")),
        "model": _text(raw.get("model"), f"{field}.model", limit=120),
        "backend": _text(raw.get("backend"), f"{field}.backend", limit=40),
        "angles": angles,
        "dropped": int(dropped) if isinstance(dropped, int) and not isinstance(dropped, bool) and dropped > 0 else 0,
        "note": _text(raw.get("note"), f"{field}.note", limit=NOTE_MAX),
    }


def normalize(data: Mapping[str, Any], *, project_root: str | os.PathLike[str] | None = None,
              spec_id: str | None = None) -> dict[str, Any]:
    """校验 + 补默认值。``spec_id`` 给了就覆盖 / 补上 id（新建时用）。"""

    if not isinstance(data, Mapping):
        raise TopicSpecError("项目文件要是一个 JSON 对象")
    root = Path(project_root).expanduser().resolve(strict=False) if project_root is not None else _data_root()
    raw = copy.deepcopy(dict(data))
    identifier = str(spec_id if spec_id is not None else raw.get("id") or "").strip()
    if not identifier:
        raise TopicSpecError("id 不能为空——新建时由服务端编号")
    if not ID_RE.fullmatch(identifier):
        raise TopicSpecError("id 只能用英文、数字、下划线、点、短横线")
    file_module = str(raw.get("module") or "").strip()
    if file_module and file_module != MODULE:
        raise TopicSpecError(f"项目文件的 module 是「{file_module}」，跟这个模块（{MODULE}）对不上")
    table = scoring.load()
    trends = [_trend(t, f"trends[{i}]") for i, t in enumerate(_list(raw.get("trends"), "trends", limit=MAX_TRENDS))]
    angles = [_angle(a, f"angles[{i}]", table) for i, a in enumerate(_list(raw.get("angles"), "angles", limit=MAX_ANGLES))]
    seen: set[str] = set()
    for angle in angles:
        if angle["id"] in seen:
            raise TopicSpecError(f"angles 里的 id「{angle['id']}」重复了")
        seen.add(angle["id"])
    idea = _text(raw.get("idea"), "idea", limit=IDEA_MAX)
    title = _text(raw.get("title"), "title", limit=TITLE_MAX)
    if not title:
        # 标题可以不填：用想法的第一行，或第一条热点的标题顶上（列表和「最近」里总得有个能认的名字）
        seed = (idea.splitlines()[0] if idea else "") or (trends[0]["title"] if trends else "")
        title = seed[:TITLE_MAX].strip()
    if not title:
        raise TopicSpecError("title 不能为空")
    normalized: dict[str, Any] = {
        "id": identifier,
        "module": MODULE,
        "title": title,
        "language": _choice(raw.get("language"), "language", LANGUAGES, default="zh"),
        "idea": idea,
        "note": _text(raw.get("note"), "note", limit=NOTE_MAX),
        "archived": bool(raw.get("archived")) if isinstance(raw.get("archived"), (bool, type(None))) else False,
        "trends": trends,
        "angles": angles,
        "generations": [_generation(g, f"generations[{i}]") for i, g in
                        enumerate(_list(raw.get("generations"), "generations", limit=MAX_GENERATIONS))],
    }
    normalized["output_root"] = str((root / OUTPUT_DIR / identifier).resolve(strict=False))
    normalized["project_root"] = str(root)
    return normalized


def to_disk(spec: Mapping[str, Any]) -> dict[str, Any]:
    return {k: copy.deepcopy(v) for k, v in spec.items() if k not in ("output_root", "project_root")}


# ---------------------------------------------------------------------------- 读 / 写 / 归档


def load(spec_id: str, *, project_root: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    root = Path(project_root).expanduser().resolve(strict=False) if project_root is not None else _data_root()
    if not ID_RE.fullmatch(str(spec_id or "")):
        raise TopicSpecError(f"没有这张选题卡：{spec_id}")
    path = spec_path(root, spec_id)
    if not path.is_file():
        raise TopicSpecError(f"没有这张选题卡：{spec_id}")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except OSError as exc:
        raise TopicSpecError(f"读不了项目文件 {path}：{exc}") from exc
    except json.JSONDecodeError as exc:
        raise TopicSpecError(f"项目文件不是合法的 JSON（{path} 第 {exc.lineno} 行）") from exc
    if isinstance(data, Mapping) and str(data.get("id") or "") not in ("", spec_id):
        raise TopicSpecError(f"项目文件里的 id「{data.get('id')}」跟文件名 {spec_id} 对不上")
    return normalize(data, project_root=root, spec_id=spec_id)


def save(spec: Mapping[str, Any]) -> Path:
    """归一化后的 spec 原子写盘（``to_disk`` 形状）；返回路径。"""

    from storyvideo.state import atomic_write_json

    target = spec_path(Path(str(spec["project_root"])), str(spec["id"]))
    atomic_write_json(target, to_disk(spec))
    return target


def archive(spec_id: str, *, project_root: Path) -> dict[str, Any]:
    """删除 = 归档到 ``.webui_deleted/topics/<ID>__<时间>/``（回收站里能恢复），不是 ``os.remove``。实现在 ``genkit.trash``。"""

    path = spec_path(project_root, spec_id)
    if not ID_RE.fullmatch(str(spec_id or "")) or not path.is_file():
        raise TopicSpecError(f"没有这张选题卡：{spec_id}")
    return trash.archive(Path(project_root), MODULE, spec_id)


# ---------------------------------------------------------------------------- 角度：查找 / 交接


def find_angle(spec: Mapping[str, Any], angle_id: str) -> dict[str, Any]:
    for angle in spec.get("angles") or ():
        if angle.get("id") == angle_id:
            return angle
    raise TopicSpecError(f"这张选题卡里没有这个角度：{angle_id}")


def handoff(spec: Mapping[str, Any], angle_id: str) -> dict[str, Any]:
    """「用这个选题起草」带过去的东西：一个标题 + 一段能直接放进「大致方向」的文字。只是预填，不发起任何请求。"""

    angle = find_angle(spec, angle_id)
    english = spec.get("language") == "en"
    labels = (("Topic", "Angle", "Key points", "Based on trending", "From topic card")
              if english else ("选题", "切入角度", "要点", "参考的热点", "来自选题卡"))
    colon = ": " if english else "："
    lines = [f"{labels[0]}{colon}{angle['title']}"]
    if angle.get("hook"):
        lines.append(f"{labels[1]}{colon}{angle['hook']}")
    if angle.get("points"):
        lines.append(f"{labels[2]}{colon.strip()}")
        lines.extend(f"- {point}" for point in angle["points"])
    trend_titles = [t["title"] for t in spec.get("trends") or ()][:3]
    if trend_titles:
        lines.append(f"{labels[3]}{colon}{(', ' if english else '、').join(trend_titles)}")
    lines.append(f"（{labels[4]} {spec['id']} / {angle['id']}）" if not english else f"({labels[4]} {spec['id']} / {angle['id']})")
    return {
        "topic_id": spec["id"], "topic_title": spec["title"], "angle_id": angle["id"],
        "title": angle["title"], "hook": angle.get("hook") or "", "points": list(angle.get("points") or ()),
        "format": angle.get("format") or "either", "language": spec.get("language") or "zh",
        "direction": "\n".join(lines),
    }


__all__ = [
    "MODULE", "ID_PREFIX", "CONTENT_DIR", "OUTPUT_DIR", "LANGUAGES", "FORMATS", "FORMAT_LABELS", "ANGLE_SOURCES", "SCORERS",
    "MAX_TRENDS", "MAX_ANGLES", "MAX_GENERATIONS", "MAX_POINTS", "TITLE_MAX", "IDEA_MAX", "NOTE_MAX", "HOOK_MAX", "POINT_MAX", "REASON_MAX",
    "COUNT_MIN", "COUNT_MAX", "DEFAULT_COUNT", "TopicSpecError", "content_dir", "spec_path", "existing_ids", "next_id",
    "next_angle_id", "normalize", "to_disk", "load", "save", "archive", "find_angle", "handoff",
]
