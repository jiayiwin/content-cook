"""热点来源表（契约 docs/topics-spec.md §1）：用户自己配置的来源存在本机设置目录，随包的「示例来源」只是一份清单。

* 来源表 ``<设置目录>/topic_sources.json``：``{version, sources: [{id, name, kind, url, mapping, collector, options, sample}]}``。
  跟模型设置一样是这台机器上的配置，不跟着项目数据走；里面没有密钥——这里不抓需要登录的数据，来源也没有地方填凭据。
* 示例来源 ``skills/ai-topic/scripts/sample_sources.json``：**不是默认开启的来源**。界面把它列出来，用户点了「添加」
  才拷一份进来源表；每条都带同一句声明（第三方接口，可用性没有保障，本项目未验证）。仓库里没有任何默认会被请求的地址。

来源的三种形状（``kind``）：``rss``（RSS / Atom 订阅）、``json``（JSON 接口 + 字段映射）、``plugin``（插件登记的
采集器，见 docs/plugins.md）。保存时只做不联网的检查（协议、不带账号密码、不指向本机或内网），域名解析放到抓取那一刻。
"""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from typing import Any, Mapping

from genkit import plugins
from genkit import settings as settings_mod
from genkit.ids import numbered_id
from genkit.paths import resource as _resource

from . import fetch as F

SAMPLES_FILE = ("skills", "ai-topic", "scripts", "sample_sources.json")
MAX_SOURCES = 20
NAME_MAX = 60
OPTIONS_MAX_BYTES = 4000
ID_PREFIX = "src"

_PATH = re.compile(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*\Z")
_LOCK = threading.RLock()


class SourceError(ValueError):
    """来源配置不对；``status`` 是接口层该回的 HTTP 状态码。"""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


# ---------------------------------------------------------------------------- 示例来源（随包，只读）


def samples() -> dict[str, Any]:
    """随包的示例来源清单：``{disclaimer, disclaimer_en, samples: [...]}``。读不出来就当没有示例，不拦别的功能。"""

    try:
        raw = json.loads(_resource(*SAMPLES_FILE).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        raw = None
    if not isinstance(raw, Mapping):
        return {"disclaimer": "", "disclaimer_en": "", "samples": []}
    rows = []
    for item in raw.get("samples") or ():
        if not isinstance(item, Mapping) or not item.get("id"):
            continue
        try:
            source = normalize({k: item.get(k) for k in ("name", "kind", "url", "mapping")}, source_id=str(item["id"]))
        except SourceError:
            continue   # 示例自己写坏了：这一条不列出来
        rows.append({**source, "english": str(item.get("english") or ""), "note": str(item.get("note") or ""),
                     "note_en": str(item.get("note_en") or "")})
    return {"disclaimer": str(raw.get("disclaimer") or ""), "disclaimer_en": str(raw.get("disclaimer_en") or ""), "samples": rows}


# ---------------------------------------------------------------------------- 校验


def _mapping(raw: Any) -> dict[str, str]:
    if not isinstance(raw, Mapping):
        raise SourceError("JSON 来源要有字段映射：至少写明标题取哪个字段（mapping.title）")
    out: dict[str, str] = {}
    for key, value in raw.items():
        if key not in F.MAPPING_KEYS:
            raise SourceError(f"字段映射里不认识「{key}」这一项，只能写 {' / '.join(F.MAPPING_KEYS)}")
        text = str(value or "").strip()
        if not text:
            continue
        if not _PATH.fullmatch(text) or len(text) > 200:
            raise SourceError(f"字段映射 {key} 要写成点分路径（如 data.list），只能用字母、数字、下划线、短横线和点")
        out[str(key)] = text
    if not out.get("title"):
        raise SourceError("JSON 来源要有字段映射：至少写明标题取哪个字段（mapping.title）")
    return out


def _options(raw: Any) -> dict[str, Any]:
    if raw in (None, ""):
        return {}
    if not isinstance(raw, Mapping):
        raise SourceError("插件来源的 options 要是一个 JSON 对象")
    try:
        size = len(json.dumps(dict(raw), ensure_ascii=False))
    except (TypeError, ValueError) as exc:
        raise SourceError("插件来源的 options 要是一个 JSON 对象") from exc
    if size > OPTIONS_MAX_BYTES:
        raise SourceError(f"插件来源的 options 太大了，最多 {OPTIONS_MAX_BYTES} 个字符")
    return json.loads(json.dumps(dict(raw), ensure_ascii=False))


def normalize(data: Any, *, source_id: str) -> dict[str, Any]:
    """一条来源的校验 + 归一化（不联网）。"""

    if not isinstance(data, Mapping):
        raise SourceError("来源要是一个 JSON 对象（name / kind / url …）")
    name = F.plain_text(data.get("name"), NAME_MAX)
    if not name:
        raise SourceError("来源要有一个名字")
    kind = str(data.get("kind") or "").strip()
    if kind not in F.KINDS:
        raise SourceError(f"来源种类只能是 {' / '.join(F.KINDS)}，收到「{kind}」")
    source: dict[str, Any] = {"id": source_id, "name": name, "kind": kind, "url": "", "mapping": {}, "collector": "",
                              "options": {}, "sample": str(data.get("sample") or "")[:64]}
    if kind == "plugin":
        collector = str(data.get("collector") or "").strip()
        if not collector or len(collector) > 64:
            raise SourceError("插件来源要选一个采集器——没有可选的就是还没装提供它的插件")
        source["collector"] = collector
        source["options"] = _options(data.get("options"))
        return source
    url = str(data.get("url") or "").strip()
    problem = F.url_problem(url)
    if problem:
        raise SourceError(problem)
    source["url"] = url
    if kind == "json":
        source["mapping"] = _mapping(data.get("mapping"))
    return source


# ---------------------------------------------------------------------------- 来源表（本机设置目录）


def sources_path() -> Path:
    return settings_mod.home_dir() / "topic_sources.json"


def load_sources() -> list[dict[str, Any]]:
    """读来源表；文件不在 = 一条来源都没配（全新安装就是这样：不点不联网）。坏掉的条目跳过，不让整张表打不开。"""

    try:
        raw = json.loads(sources_path().read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw.get("sources") or () if isinstance(raw, Mapping) else ():
        sid = str(item.get("id") or "") if isinstance(item, Mapping) else ""
        if not sid or sid in seen or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,62}", sid):
            continue
        try:
            out.append(normalize(item, source_id=sid))
        except SourceError:
            continue
        seen.add(sid)
    return out[:MAX_SOURCES]


def _save(rows: list[dict[str, Any]]) -> None:
    from storyvideo.state import atomic_write_json

    atomic_write_json(sources_path(), {"version": 1, "sources": rows})


def get_source(source_id: str) -> dict[str, Any]:
    for source in load_sources():
        if source["id"] == source_id:
            return source
    raise SourceError(f"没有这条来源：{source_id}", 404)


def add_source(data: Any) -> dict[str, Any]:
    with _LOCK:
        rows = load_sources()
        if len(rows) >= MAX_SOURCES:
            raise SourceError(f"来源最多 {MAX_SOURCES} 条——先删掉不用的再加")
        source = normalize(data, source_id=numbered_id(ID_PREFIX, [r["id"] for r in rows]))
        rows.append(source)
        _save(rows)
        return source


def update_source(source_id: str, data: Any) -> dict[str, Any]:
    with _LOCK:
        rows = load_sources()
        for index, row in enumerate(rows):
            if row["id"] == source_id:
                # 「是从哪条示例加的」这个标记跟着来源走，改名字 / 地址不会让同一条示例又能再加一份
                body = {**data, "sample": row.get("sample", "")} if isinstance(data, Mapping) else data
                rows[index] = normalize(body, source_id=source_id)
                _save(rows)
                F.forget(source_id)   # 地址 / 映射可能变了：旧缓存不再代表这条来源
                return rows[index]
    raise SourceError(f"没有这条来源：{source_id}", 404)


def delete_source(source_id: str) -> None:
    with _LOCK:
        rows = load_sources()
        kept = [r for r in rows if r["id"] != source_id]
        if len(kept) == len(rows):
            raise SourceError(f"没有这条来源：{source_id}", 404)
        _save(kept)
    F.forget(source_id)


def add_sample(sample_id: str) -> tuple[dict[str, Any], bool]:
    """把一条示例来源拷进来源表。返回 ``(来源, 是不是这次新加的)``——加过的不再加第二份。"""

    sample = next((s for s in samples()["samples"] if s["id"] == sample_id), None)
    if sample is None:
        raise SourceError(f"没有这条示例来源：{sample_id}", 404)
    with _LOCK:
        for row in load_sources():
            if row.get("sample") == sample_id:
                return row, False
    body = {k: sample[k] for k in ("name", "kind", "url", "mapping")}
    return add_source({**body, "sample": sample_id}), True


def collectors() -> list[dict[str, str]]:
    """插件登记的采集器（给「添加插件来源」的下拉）：``[{id, label, hint, plugin}]``。"""

    plugins.ensure_loaded()
    return [{"id": cid, "label": str(meta.get("label") or cid), "hint": str(meta.get("hint") or ""), "plugin": str(meta.get("plugin") or "")}
            for cid, meta in sorted(plugins.trend_collectors().items())]


def public(source: Mapping[str, Any]) -> dict[str, Any]:
    """给界面的一行：来源本身；插件来源附带采集器在不在（种类的人话名在前端的对照表里，跟着界面语言走）。"""

    row = dict(source)
    if source.get("kind") == "plugin":
        row["collector_loaded"] = str(source.get("collector")) in plugins.trend_collectors()
    return row


__all__ = ["SAMPLES_FILE", "MAX_SOURCES", "SourceError", "samples", "normalize", "sources_path", "load_sources",
           "get_source", "add_source", "update_source", "delete_source", "add_sample", "collectors", "public"]
