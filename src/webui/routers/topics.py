"""选题接口（契约 docs/topics-spec.md §5）。

热点来源与热点（用户点了才联网，不花钱）：

* ``GET    /api/topics/sources``                 我的来源（带缓存状态）+ 随包的示例来源 + 插件采集器 + 上限
* ``POST   /api/topics/sources``                 添加一条来源（``{name, kind, url, mapping?, collector?, options?}``）
* ``POST   /api/topics/sources/samples/{sid}``   把一条示例来源加进来（加过的不再加第二份）
* ``PUT/DELETE /api/topics/sources/{sid}``       改 / 删一条来源（缓存一起清）
* ``GET    /api/topics/trends``                  本机缓存里的热点，按来源分组，带新鲜 / 过期 / 失败 / 没抓过
* ``POST   /api/topics/trends/refresh``          ``{source_ids?, force?}`` 抓一次（后台任务 topics-fetch；每条来源 1 次联网请求）

选题卡：

* ``GET  /api/topics``                           列表（标题 / 热点数 / 角度数 / 最高分与结论 / 是否归档）
* ``GET  /api/topics/next-id``                   自动编号（TP-）
* ``GET  /api/topics/options``                   打分维度与分档（随包数据）、形态、语言、上限、示例、出卡的 cost_note
* ``POST /api/topics``                           新建（``{title?, idea?, note?, language?, picks?: [{source, id}]}``；不调用模型）
* ``POST /api/topics/examples/create``           复制示例
* ``GET/PUT/DELETE /api/topics/{id}``            详情（角度带程序合成的总分与结论）/ 整体保存 / 归档到回收站
* ``POST /api/topics/{id}/generate``             ``{count?, note?}`` 出选题卡（后台任务 topics-draft，**1 次**文本模型请求，不重试）
* ``GET  /api/topics/{id}/handoff?angle=A1``     「用这个选题起草」的预填内容（标题 + 一段大致方向）；只读

所有任务 ``module="topics"``。测试注入点：``DISPATCH``（文本模型）；联网那一侧的注入点在 ``topics.fetch``。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from genkit import local as local_mod
from genkit import trash
from genkit.ids import is_valid_id
from genkit.paths import resource as _resource
from topics import craft as C
from topics import fetch as F
from topics import scoring
from topics import sources as SRC
from topics import spec as S

from .. import deps, tasks

router = APIRouter(prefix="/api/topics", tags=["topics"])

MODULE = "topics"
BASE = "/api/topics"
EXAMPLES_DIR = _resource("examples", "topics")
EXAMPLE_DEFAULT = "office_cat_monday"
KINDS = {"draft": C.TASK_KIND, "fetch": "topics-fetch"}
FETCH_TARGET = "trends"          # 抓热点这个任务不属于哪张选题卡，任务记录里的「项目」填这个
BUSY_EDIT = "正在出选题卡，等它结束再改——不然刚出的角度和你的改动会互相盖掉"
NO_SOURCES = "还没有配置热点来源——先在「热点来源」里添加一条"

# 测试注入点（None = 用真实实现）。文本模型是这个模块唯一会花钱的地方。
DISPATCH: Callable[..., Any] | None = None


# ---------------------------------------------------------------------------- 辅助


def _root() -> Path:
    return deps.PROJECT_ROOT


def _note(**fields: Any) -> None:
    task_id = tasks.current_task_id()
    if task_id:
        tasks.note(task_id, **fields)


def _relative(path: Path) -> str:
    try:
        return path.relative_to(_root()).as_posix()
    except ValueError:
        return str(path)


def _table() -> dict[str, Any]:
    try:
        return scoring.load()
    except scoring.ScoringDataError as exc:
        raise HTTPException(500, str(exc)) from exc


def _load(spec_id: str) -> dict[str, Any]:
    _table()   # 打分数据坏了先说清楚（500），别让它被当成「没有这张卡」
    try:
        return S.load(spec_id, project_root=_root())
    except S.TopicSpecError as exc:
        raise HTTPException(404, str(exc)) from exc


def _write(body: dict[str, Any], *, spec_id: str) -> dict[str, Any]:
    _table()
    try:
        normalized = S.normalize(body, project_root=_root(), spec_id=spec_id)
    except S.TopicSpecError as exc:
        raise HTTPException(400, f"改动没通过校验，没有写盘：{exc}") from exc
    S.save(normalized)
    return normalized


def _taken_ids() -> list[str]:
    # 自动编号时回收站里的 id 也算占用：删一个再建一个，新项目要是拿到刚删的 id，回收站里那一份就再也恢复不回来
    return S.existing_ids(_root()) + trash.archived_ids(_root(), MODULE)


def _fresh_id(requested: str | None) -> str:
    spec_id = str(requested or "").strip() or S.next_id(_taken_ids())
    if not is_valid_id(spec_id):
        raise HTTPException(400, "项目 id 只能用英文、数字、下划线、点、短横线")
    if S.spec_path(_root(), spec_id).exists():
        raise HTTPException(409, f"选题卡 {spec_id} 已经存在，换一个 id")
    return spec_id


def _busy(spec_id: str) -> dict[str, str | None]:
    return {"draft": tasks.active_task_id(KINDS["draft"], spec_id)}


def _angle_rows(spec: dict[str, Any], table: dict[str, Any]) -> list[dict[str, Any]]:
    """角度 + 程序合成的总分与结论（不落盘）。"""

    return [{**angle, **scoring.summarize(angle.get("scores"), table)} for angle in spec.get("angles") or ()]


def _best(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    scored = [r for r in rows if r.get("total") is not None]
    if not scored:
        return None
    top = max(scored, key=lambda r: r["total"])
    return {"angle": top["id"], "title": top["title"], "total": top["total"], "verdict": top["verdict"],
            "verdict_name": top["verdict_name"], "verdict_name_en": top["verdict_name_en"]}


def _draft_cost_note() -> str:
    return local_mod.cost_note_for("text", 1, C.REMOTE_COST_NOTE)


def _draft_cost_free() -> bool:
    """文本角色现在配的是不是本机来源（确认框据此多写一句「不花钱」）。读不出设置按「不是」——宁可多说一句会花钱。"""

    return bool(local_mod.role_local("text"))


def _detail(spec: dict[str, Any]) -> dict[str, Any]:
    table = _table()
    rows = _angle_rows(spec, table)
    return {
        "id": spec["id"], "module": MODULE, "title": spec["title"],
        "spec": S.to_disk(spec),
        "angles": rows,
        "best": _best(rows),
        "busy": _busy(spec["id"]),
        "cost_note": _draft_cost_note(),
        "cost_free": _draft_cost_free(),
        "limits": {"count": [S.COUNT_MIN, S.COUNT_MAX], "angles": S.MAX_ANGLES, "trends": S.MAX_TRENDS},
    }


class SourceBody(BaseModel):
    name: str = ""
    kind: str = ""
    url: str = ""
    mapping: dict[str, Any] | None = None
    collector: str = ""
    options: dict[str, Any] | None = None


class RefreshRequest(BaseModel):
    source_ids: list[str] | None = None
    force: bool = False


class GenerateRequest(BaseModel):
    count: int | None = None
    note: str | None = None


class ExampleCreateRequest(BaseModel):
    name: str | None = None
    id: str | None = None


# ---------------------------------------------------------------------------- 热点来源


def _source_rows() -> list[dict[str, Any]]:
    cache = F.load_cache()["sources"]
    rows = []
    for source in SRC.load_sources():
        entry = cache.get(source["id"]) or {}
        rows.append({**SRC.public(source), "state": F.state_of(entry),
                     "error": str(entry.get("error") or "") if entry.get("status") == "failed" else "",
                     "fetched_at": entry.get("fetched_at"), "count": len(entry.get("items") or ())})
    return rows


def _sources_payload() -> dict[str, Any]:
    rows = _source_rows()
    added = {r.get("sample") for r in rows if r.get("sample")}
    samples = SRC.samples()
    samples["samples"] = [{**s, "added": s["id"] in added} for s in samples["samples"]]
    return {
        "sources": rows, "samples": samples, "collectors": SRC.collectors(), "kinds": list(F.KINDS),
        "mapping_keys": list(F.MAPPING_KEYS),
        "limits": {"sources": SRC.MAX_SOURCES, "items": F.MAX_ITEMS, "megabytes": F.MAX_BYTES // 1024 // 1024,
                   "fresh_hours": F.FRESH_SECONDS // 3600, "min_interval": F.MIN_INTERVAL},
    }


@router.get("/sources")
def list_sources() -> dict[str, Any]:
    """只读本机文件，不联网。"""

    return _sources_payload()


@router.post("/sources")
def add_source(body: SourceBody) -> dict[str, Any]:
    try:
        source = SRC.add_source(body.model_dump())
    except SRC.SourceError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    return {"source": SRC.public(source), **_sources_payload()}


@router.post("/sources/samples/{sample_id}")
def add_sample(sample_id: str) -> dict[str, Any]:
    """把示例来源拷进来源表。只是登记，**不会**顺手去抓——抓取要用户再点一次「刷新热点」。"""

    try:
        source, created = SRC.add_sample(sample_id)
    except SRC.SourceError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    return {"source": SRC.public(source), "created": created, **_sources_payload()}


@router.put("/sources/{source_id}")
def put_source(source_id: str, body: SourceBody) -> dict[str, Any]:
    try:
        source = SRC.update_source(source_id, body.model_dump())
    except SRC.SourceError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    return {"source": SRC.public(source), **_sources_payload()}


@router.delete("/sources/{source_id}")
def delete_source(source_id: str) -> dict[str, Any]:
    try:
        SRC.delete_source(source_id)
    except SRC.SourceError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    return _sources_payload()


# ---------------------------------------------------------------------------- 热点


@router.get("/trends")
def list_trends() -> dict[str, Any]:
    """本机缓存里的热点（不联网）。``state``：fresh / stale / failed / never；失败的来源以前抓成过就照样给旧条目。"""

    groups = F.trends_view(SRC.load_sources())
    return {"groups": groups, "total": sum(g["count"] for g in groups), "fresh_hours": F.FRESH_SECONDS // 3600,
            "busy": tasks.active_task_id(KINDS["fetch"], FETCH_TARGET)}


def _fetch_cost_note(count: int) -> str:
    return f"向 {count} 条来源各发 1 次联网请求；不调用模型，不花钱"


def _run_fetch(source_ids: list[str], force: bool) -> dict[str, Any]:
    wanted = set(source_ids)
    rows = [s for s in SRC.load_sources() if s["id"] in wanted]
    result = F.refresh(rows, force=force, note=_note)
    reason = deps.all_failed_message(result, unit="条来源", done_key="fetched")
    if reason:
        raise F.FetchError(reason)   # 一条都没抓成：任务记 failed（部分失败照常返回，逐条原因在 result 和缓存里）
    return result


@router.post("/trends/refresh")
def refresh_trends(req: RefreshRequest | None = None) -> dict[str, Any]:
    """抓一次热点。**这是这个模块唯一会联网的入口**，只在用户点了之后调用；不重试、不定时。"""

    req = req or RefreshRequest()
    sources = SRC.load_sources()
    if not sources:
        raise HTTPException(400, NO_SOURCES)
    known = {s["id"] for s in sources}
    wanted = [str(sid) for sid in req.source_ids] if req.source_ids else [s["id"] for s in sources]
    missing = [sid for sid in wanted if sid not in known]
    if missing:
        raise HTTPException(404, f"没有这条来源：{missing[0]}")
    try:
        task_id = tasks.start(KINDS["fetch"], FETCH_TARGET, lambda: _run_fetch(wanted, bool(req.force)),
                              params={"source_ids": wanted, "force": bool(req.force)}, module=MODULE)
    except tasks.TaskBusy as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"task_id": task_id, "count": len(wanted), "cost_note": _fetch_cost_note(len(wanted))}


# ---------------------------------------------------------------------------- 选题卡：列表 / 编号 / 选项 / 新建


@router.get("")
def list_topics() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for spec_id in S.existing_ids(_root()):
        entry: dict[str, Any] = {"id": spec_id, "module": MODULE, "pipeline": MODULE, "path": f"content/topics/{spec_id}.json"}
        try:
            spec = S.load(spec_id, project_root=_root())
            angles = _angle_rows(spec, scoring.load())
        except Exception as exc:  # noqa: BLE001 - 一个坏文件不能让列表挂掉
            entry.update({"status": "error", "error": str(exc)})
            rows.append(entry)
            continue
        entry.update({"status": "ok", "title": spec["title"], "archived": spec["archived"], "language": spec["language"],
                      "trends": len(spec["trends"]), "angles": len(angles), "best": _best(angles)})
        rows.append(entry)
    return rows


@router.get("/next-id")
def next_id() -> dict[str, str]:
    return {"id": S.next_id(_taken_ids())}


@router.get("/options")
def list_options() -> dict[str, Any]:
    examples = sorted(p.stem for p in EXAMPLES_DIR.glob("*.json")) if EXAMPLES_DIR.is_dir() else []
    return {
        "scoring": scoring.payload(_table()),
        "formats": [{"id": f, "label": S.FORMAT_LABELS[f]} for f in S.FORMATS],
        "languages": list(S.LANGUAGES),
        "limits": {"count": [S.COUNT_MIN, S.COUNT_MAX], "default_count": S.DEFAULT_COUNT, "trends": S.MAX_TRENDS,
                   "angles": S.MAX_ANGLES, "points": S.MAX_POINTS},
        "cost_note": _draft_cost_note(),
        "cost_free": _draft_cost_free(),
        "examples": examples,
    }


def _picked_trends(picks: Any) -> list[dict[str, Any]]:
    """``picks: [{source, id}]`` → 从本机缓存里把这几条热点拷成快照（带来源名与抓取时间）。"""

    if picks in (None, []):
        return []
    if not isinstance(picks, list):
        raise HTTPException(400, "picks 要是数组（[{source, id}]）")
    if len(picks) > S.MAX_TRENDS:
        raise HTTPException(400, f"一张选题卡最多带 {S.MAX_TRENDS} 条热点，现在勾了 {len(picks)} 条")
    groups = {g["source"]: g for g in F.trends_view(SRC.load_sources())}
    out: list[dict[str, Any]] = []
    lost = 0
    for pick in picks:
        group = groups.get(str(pick.get("source") or "")) if isinstance(pick, dict) else None
        item = next((i for i in (group or {}).get("items") or () if i["id"] == str(pick.get("id") or "")), None) if group else None
        if item is None:
            lost += 1
            continue
        out.append({"title": item["title"], "url": item["url"], "source": group["source"], "source_name": group["name"],
                    "heat": item["heat"], "heat_text": item["heat_text"], "published_at": item["published_at"],
                    "fetched_at": group["fetched_at"]})
    if lost:
        raise HTTPException(400, f"勾选的热点里有 {lost} 条在本机缓存里找不到了（可能刚刷新过）——回热点列表重新勾")
    return out


@router.post("")
def create(body: dict[str, Any]) -> dict[str, Any]:
    """新建一张选题卡：只是把勾选的热点和想法存下来，**不调用模型**。出角度是另一步（``/generate``）。"""

    if not isinstance(body, dict):
        raise HTTPException(400, "请求体要是项目文件对象")
    raw = {k: v for k, v in body.items() if k != "picks"}
    picked = _picked_trends(body.get("picks"))
    if picked:
        raw["trends"] = [*(raw.get("trends") or []), *picked] if isinstance(raw.get("trends"), list) else picked
    spec_id = _fresh_id(body.get("id"))
    return _detail(_write(raw, spec_id=spec_id))


@router.post("/examples/create")
def create_from_example(req: ExampleCreateRequest | None = None) -> dict[str, Any]:
    req = req or ExampleCreateRequest()
    name = Path(req.name or EXAMPLE_DEFAULT).name
    source = EXAMPLES_DIR / f"{name}.json"
    if not source.is_file():
        raise HTTPException(404, f"没有这个示例：{name}")
    spec_id = _fresh_id(req.id)
    data = json.loads(source.read_text(encoding="utf-8-sig"))
    _table()
    try:
        spec = S.normalize(data, project_root=_root(), spec_id=spec_id)
    except S.TopicSpecError as exc:
        raise HTTPException(400, f"示例没通过结构校验（这是示例文件本身的问题）：{exc}") from exc
    S.save(spec)
    return {"example": name, "path": f"content/topics/{spec_id}.json", **_detail(spec)}


# ---------------------------------------------------------------------------- 读 / 写 / 删


@router.get("/{spec_id}")
def get_topic(spec_id: str) -> dict[str, Any]:
    return _detail(_load(spec_id))


@router.put("/{spec_id}")
def put_topic(spec_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """整体保存：手改文字 / 分数、手写角度、删角度、归档标记都走这里。正在出选题卡时 409（任务结束会往卡上追加角度）。"""

    _load(spec_id)
    if str(body.get("id") or spec_id) != spec_id:
        raise HTTPException(400, f"项目文件里的 id「{body.get('id')}」跟地址里的 {spec_id} 对不上")
    if _busy(spec_id)["draft"]:
        raise HTTPException(409, BUSY_EDIT)
    return _detail(_write(body, spec_id=spec_id))


@router.delete("/{spec_id}")
def delete_topic(spec_id: str) -> dict[str, Any]:
    """删除 = 收进回收站（能恢复）。正在出选题卡、或有文件被占用时 409，什么都不动。"""

    if is_valid_id(spec_id) and any(_busy(spec_id).values()):
        raise HTTPException(409, trash.TASKS_RUNNING)
    try:
        result = S.archive(spec_id, project_root=_root())
    except S.TopicSpecError as exc:
        raise HTTPException(404, str(exc)) from exc
    except trash.FilesBusy as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"archived_to": _relative(Path(result["archived_to"])), "output_moved": result["output_moved"],
            "assets_moved": result["assets_moved"]}


# ---------------------------------------------------------------------------- 出选题卡 / 交接


def _run_generate(spec_id: str, count: int, note: str) -> dict[str, Any]:
    spec = S.load(spec_id, project_root=_root())
    fresh, outcome = C.run_generate(spec, count=count, note=note, dispatch=DISPATCH)
    return {"added": outcome["added"], "dropped": outcome["dropped"], "angles": len(fresh["angles"])}


@router.post("/{spec_id}/generate")
def generate(spec_id: str, req: GenerateRequest | None = None) -> dict[str, Any]:
    """出几个切入角度，追加到卡上（已有的一个不动）。发 **1 次**文本模型请求，校验没过也不重试；
    没配文本模型 400，没有素材 / 条数不对 400，在跑 409。"""

    req = req or GenerateRequest()
    spec = _load(spec_id)
    count = int(req.count if req.count is not None else S.DEFAULT_COUNT)
    note = (req.note or "").strip()
    deps.require_text_model(DISPATCH)
    try:
        C.check_ready(spec, count)   # 拦下来就一次模型请求都不发，也不留一条失败的任务记录
    except C.TopicCraftError as exc:
        raise HTTPException(400, str(exc)) from exc
    try:
        task_id = tasks.start(KINDS["draft"], spec_id, lambda: _run_generate(spec_id, count, note),
                              params={"count": count, "note": note}, module=MODULE)
    except tasks.TaskBusy as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"task_id": task_id, "count": count, "cost_note": _draft_cost_note(), "cost_free": _draft_cost_free()}


@router.get("/{spec_id}/handoff")
def handoff(spec_id: str, angle: str = "") -> dict[str, Any]:
    """「用这个选题起草」：给短剧 / 单条视频新建页预填用的标题与大致方向。只读，不发起起草。"""

    spec = _load(spec_id)
    try:
        return S.handoff(spec, angle)
    except S.TopicSpecError as exc:
        raise HTTPException(404, str(exc)) from exc


__all__ = ["router", "DISPATCH", "KINDS", "EXAMPLE_DEFAULT"]
