"""成片自动验收：成片（装配版 / 后期合成版）出来之后的一组本机检查，判据全在 ``storyvideo.final_checks``。

* ``GET  /api/episodes/storyvideo/{id}/final-checks``  这条成片的验收结果（逐项）、是否过时、有没有在跑的验收任务
* ``POST /api/episodes/storyvideo/{id}/final-checks``  跑一遍（本机 ffmpeg / ffprobe，不花钱、不联网），后台任务

它不替人裁决：不自动通过、也不拦「成片通过」。装配 / 后期合成成功之后界面这一层会顺手跑一次（``auto_check``）——
全片解码加全部检测只占合成耗时的零头（耗时实测见 DESIGN 的「成片自动验收」一节）。
"""

from __future__ import annotations

import logging
import shutil
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from storyvideo import final_checks
from storyvideo.assembly import AssemblyError
from storyvideo.spec import SpecError
from storyvideo.spec import load_spec as load_storyvideo_spec

from .. import tasks
from ..deps import PROJECT_ROOT, spec_not_found_detail

router = APIRouter(tags=["final-checks"])
log = logging.getLogger(__name__)

TASK_KIND = "final-check"
COST_NOTE = "本机 ffmpeg 检查，不花钱、不联网"


def _load(episode_id: str) -> dict[str, Any]:
    try:
        return load_storyvideo_spec(episode_id, project_root=PROJECT_ROOT)
    except SpecError as exc:
        raise HTTPException(404, spec_not_found_detail(exc, episode_id)) from exc


def _ffmpeg_ok() -> bool:
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def status_payload(episode_id: str, spec: dict[str, Any]) -> dict[str, Any]:
    try:
        status = final_checks.check_status(spec)
    except AssemblyError as exc:
        raise HTTPException(400, f"读不出这个项目的交付设置，没法验收：{exc}") from exc
    return {
        "id": episode_id,
        "kind": status["kind"],
        "file": status["file"],
        "exists": status["exists"],
        "ffmpeg_ok": _ffmpeg_ok(),
        "result": status["result"],
        "stale": status["stale"],
        "note": status["stale_reason"],          # 过时的原因（空串 = 没过时）
        "running_task": tasks.active_task_id(TASK_KIND, episode_id),
        "checks": [{"id": check.id, "label": check.label} for check in final_checks.CHECKS],
        "cost_note": COST_NOTE,
    }


@router.get("/api/episodes/storyvideo/{episode_id}/final-checks")
def get_final_checks(episode_id: str) -> dict[str, Any]:
    return status_payload(episode_id, _load(episode_id))


class FinalCheckRequest(BaseModel):
    which: str = "auto"          # auto 交付版 / post 后期合成版 / final 装配版


def _work(spec: dict[str, Any], which: str):
    def work() -> dict[str, Any]:
        entry = final_checks.run_final_checks(spec, which=which)
        return {"kind": entry["kind"], "file": entry["file"], "verdict": entry["verdict"], "summary": entry["summary"],
                "elapsed_seconds": entry["elapsed_seconds"],
                "failed": [row["label"] for row in final_checks.failed_checks(entry)]}

    return work


@router.post("/api/episodes/storyvideo/{episode_id}/final-checks")
def start_final_checks(episode_id: str, req: FinalCheckRequest | None = None) -> dict[str, Any]:
    spec = _load(episode_id)
    which = (req.which if req is not None else "auto") or "auto"
    if which not in ("auto", *final_checks.KINDS):
        raise HTTPException(400, f"成片种类只能是 auto / post / final，收到「{which}」")
    if not _ffmpeg_ok():
        raise HTTPException(425, "成片自动验收需要 ffmpeg / ffprobe 在 PATH 里（界面顶部有下载提示）。")
    film, kind = final_checks.deliverable(spec, which)
    if not film.is_file():
        if which == "auto":
            raise HTTPException(425, "还没有成片——先合成装配版或后期合成版，再做自动验收")
        raise HTTPException(425, f"还没有{final_checks.KIND_LABELS[kind]}——先合成它，再做自动验收")
    # 后期合成最后一步要把新成片换上去，这时候有别的进程开着旧成片读，Windows 上会换不上去
    if tasks.active_task_id("post", episode_id):
        raise HTTPException(409, "后期合成正在跑——等它出片之后再验收（出片后会自动验收一次）")
    try:
        task_id = tasks.start(TASK_KIND, episode_id, _work(spec, which), params={"which": which})
    except tasks.TaskBusy as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"task_id": task_id}


def auto_check(episode_id: str, which: str = "auto") -> dict[str, Any] | None:
    """装配 / 后期合成成功之后顺手验收一次（就在合成的那个线程里跑完），返回 ``{kind, verdict, summary, elapsed_seconds}``；
    没跑就返回 None——绝不抛，不拖累合成。``which`` 是刚合成出来的那一版（装配后传 final，后期合成后传 post）。

    没有 ffmpeg、没有成片、或者已经有一份没过时的结果，都不跑。不另起后台任务：合成本来就要等几分钟，验收只多几秒，
    跟着合成一起结束，界面刷新时结果已经在了。"""

    try:
        if not _ffmpeg_ok():
            return None
        spec = load_storyvideo_spec(episode_id, project_root=PROJECT_ROOT)
        status = final_checks.check_status(spec, which=which)
        if not status["exists"] or (status["result"] is not None and not status["stale"]):
            return None
        entry = final_checks.run_final_checks(spec, which=which)
        return {"kind": entry["kind"], "verdict": entry["verdict"], "summary": entry["summary"],
                "elapsed_seconds": entry["elapsed_seconds"]}
    except Exception:  # noqa: BLE001 - 自动验收是顺手做的，任何意外都不能让合成的结果看起来失败
        log.exception("automatic final check failed for %s", episode_id)
        return None
