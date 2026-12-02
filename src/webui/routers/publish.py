"""发布稿（人工发布包）：成片做完之后准备发到各平台要用的文字与封面。规则全在 ``storyvideo/publish.py``。

* ``GET  /api/episodes/storyvideo/{id}/publish``          平台约束表 + 各平台的稿子与状态（检查问题卡、审核状态、字数）+ 成片信息
                                                          + 可选的封面 + 上次的 AI 草稿。只读，不花钱
* ``POST /api/episodes/storyvideo/{id}/publish/draft``    AI 起草：后台任务 ``publish-draft``，发 1 次文本模型请求，为选中的平台各起草一份；
                                                          结果只落在 ``manifests/publish_draft.json``，不写项目文件
* ``POST /api/episodes/storyvideo/{id}/publish/review``   把一个平台的稿子标为已审核 / 撤销；记的是当时「稿子 + 封面 + 成片」的哈希

稿子本身的保存走 ``PUT …/post-layers`` 的 ``publish`` 键（草稿直接写，冻结后走 amend）——这里不另开写项目文件的路；
「标为已审核」也是从 ``post.write_post_blocks`` 那一个出口落盘。

**不做任何发布**：没有登录、上传、平台接口、打开平台网页；所有文案只说「准备好给人去提交」。
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from storyvideo import publish as publish_lib
from storyvideo.poster import latest as latest_poster
from storyvideo.spec import SpecError
from storyvideo.spec import load_spec as load_storyvideo_spec

from .. import tasks
from ..deps import (PROJECT_ROOT, _deliverable_path, is_locked, read_json_bom, require_text_model, resolve_storyvideo_path,
                    spec_not_found_detail)
from ..problems import problem_cards
from . import post as post_router

router = APIRouter(tags=["publish"])

_STATE_PUBLIC = ("id", "label", "status", "status_text", "reviewed", "stale", "reviewed_at", "warnings", "limits", "counts", "cover")


def _load(episode_id: str) -> tuple[Path, dict[str, Any]]:
    try:
        path, _root = resolve_storyvideo_path(episode_id)
        spec = load_storyvideo_spec(episode_id, project_root=PROJECT_ROOT)
    except SpecError as exc:
        raise HTTPException(404, spec_not_found_detail(exc, episode_id)) from exc
    return path, spec


def _final(spec: dict[str, Any]) -> dict[str, Any] | None:
    path, kind = _deliverable_path(spec)
    return publish_lib.final_info(path, kind)


def _cost_note() -> str:
    from genkit import local as local_mod

    return local_mod.cost_note_for("text", 1, publish_lib.REMOTE_COST_NOTE)


def _cover_url(episode_id: str, spec: dict[str, Any], cover: dict[str, Any] | None) -> str | None:
    if not cover or not cover.get("exists"):
        return None
    if cover["kind"] == "poster":
        entry = latest_poster(spec)
        return f"/api/episodes/storyvideo/{episode_id}/poster/file/{entry['poster']}" if entry else None
    return f"/api/episodes/storyvideo/{episode_id}/artifact/frame/{cover['shot']}"


def publish_payload(episode_id: str, spec: dict[str, Any]) -> dict[str, Any]:
    """发布稿页要的全部东西。``problems`` 是检查告警拆成的问题卡（分类「发布稿」）。"""

    final = _final(spec)
    entries = publish_lib.block_of(spec)
    states: dict[str, Any] = {}
    for state in publish_lib.states(spec, final):
        row = {key: state[key] for key in _STATE_PUBLIC}
        row["problems"] = problem_cards(state["warnings"])
        row["cover_url"] = _cover_url(episode_id, spec, state["cover"])
        states[state["id"]] = row
    output_root = Path(str(spec["output_root"]))
    frames = [str(s["id"]) for s in spec.get("shots", ()) if isinstance(s, dict) and (output_root / "01_frames" / f"{s['id']}.png").is_file()]
    poster = latest_poster(spec)
    draft = publish_lib.draft_state(spec)
    if draft:
        for row in draft["platforms"].values():
            row["problems"] = problem_cards(row["warnings"])
    table = publish_lib.table_payload()
    return {
        "id": episode_id,
        "locked": is_locked(spec["output_root"]),
        "table": table,
        "table_error": "" if table else publish_lib.MISSING_TABLE_MESSAGE,
        # 稿子原样（不带审核标记：它只由「标为已审核」写，界面用 states 里的状态）
        "platforms": {pid: {k: v for k, v in entry.items() if k != "reviewed"} for pid, entry in entries.items()},
        "states": states,
        "final": {k: final[k] for k in ("kind", "file", "width", "height", "duration")} if final else None,
        "covers": {
            "poster": {"available": bool(poster),
                       "url": f"/api/episodes/storyvideo/{episode_id}/poster/file/{poster['poster']}" if poster else None},
            "frames": frames,
        },
        "draft": draft,
        "cost_note": _cost_note(),
        "task_id": tasks.active_task_id(publish_lib.TASK_KIND, episode_id),
    }


@router.get("/api/episodes/storyvideo/{episode_id}/publish")
def get_publish(episode_id: str) -> dict[str, Any]:
    _path, spec = _load(episode_id)
    return publish_payload(episode_id, spec)


class PublishDraftRequest(BaseModel):
    platforms: list[str] = []


def _run_draft(episode_id: str, pids: list[str]) -> dict[str, Any]:
    record = publish_lib.run_draft(episode_id, pids, project_root=PROJECT_ROOT)
    return {"platforms": list(record["platforms"]), "missing": record["missing"], "created_at": record["created_at"]}


@router.post("/api/episodes/storyvideo/{episode_id}/publish/draft")
def start_publish_draft(episode_id: str, body: PublishDraftRequest) -> dict[str, Any]:
    """AI 起草发布稿：一次文本模型请求为选中的平台各写一份。不自动重试；结果是草稿，不写项目文件，要人点「填入」再改、再审。"""

    _load(episode_id)
    if publish_lib.table_payload() is None:
        raise HTTPException(400, publish_lib.MISSING_TABLE_MESSAGE)
    pids = publish_lib.wanted_platforms(body.platforms)
    if not pids:
        raise HTTPException(400, publish_lib.NO_PLATFORM_MESSAGE)
    require_text_model()
    try:
        task_id = tasks.start(publish_lib.TASK_KIND, episode_id, lambda: _run_draft(episode_id, pids),
                              params={"platforms": pids}, module="drama")
    except tasks.TaskBusy as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"task_id": task_id, "cost_note": _cost_note(), "platforms": pids}


class PublishReviewRequest(BaseModel):
    platform: str
    reviewed: bool = True


@router.post("/api/episodes/storyvideo/{episode_id}/publish/review")
def review_publish(episode_id: str, body: PublishReviewRequest) -> dict[str, Any]:
    """把一个平台的发布稿标为已审核（或撤销）。

    标的是**盘上已保存的那一份**：记下当时「稿子 + 封面文件 + 成片文件」的哈希，之后三样里任何一样变了，状态自己回到待审核。
    空稿子、还没有成片的不让标（审的是一整份要交出去的东西）；有检查问题的可以标——上限是经验值，要不要理会由审的人定，
    但状态仍然显示「有未解决的检查问题」。
    """

    path, spec = _load(episode_id)
    raw = read_json_bom(path)
    original = copy.deepcopy(raw)
    entries = publish_lib.block_of(raw)
    pid = str(body.platform or "").strip()
    if pid not in entries:
        raise HTTPException(404, "这个平台还没有保存过发布稿——先写好并保存，再来审核")
    entry = entries[pid]
    if body.reviewed:
        if publish_lib.is_empty(entry):
            raise HTTPException(400, "这份发布稿还是空的，没有可审的内容——先写好并保存")
        final = _final(spec)
        if final is None:
            raise HTTPException(400, "还没有成片：审核看的是稿子、封面和成片这一整份——先合成成片，再标为已审核")
        state = publish_lib.platform_state(spec, pid, entry, final)
        entry["reviewed"] = publish_lib.review_mark(state["hash"])
    elif "reviewed" in entry:
        entry.pop("reviewed")
    else:
        return publish_payload(episode_id, spec)
    mutated = copy.deepcopy(raw)
    mutated[publish_lib.BLOCK_KEY] = {"platforms": entries}
    post_router.write_post_blocks(episode_id, path, spec, original, mutated, [publish_lib.BLOCK_KEY])
    _path, fresh = _load(episode_id)
    return publish_payload(episode_id, fresh)


__all__ = ["router", "publish_payload"]
