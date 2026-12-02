"""台词实测记录：每个「视频来源 + 模型」念台词到底靠不靠谱，按本机跑过的台词识别结果累计。

哪个视频模型常把台词念错、爱把台词放到镜尾，以前只存在人的经验里。台词识别闸（``storyvideo.asr_qc``）每跑完一次，
把有台词的镜按账本里记的（来源, 模型）存一条样本；能力检查（``capabilities.check_spec``）在样本够多、念错的比例高时
给一条提醒。只是把本来就跑了的识别结果记下来——不为了凑样本发任何生成请求。

存在设置目录的 ``speech_stats.json``（跨项目的本机数据，和音色库、模型目录缓存放一起）：不进项目目录、不进仓库、
不出本机；只存来源、模型、判定和时间数字，不存台词文字，样本键是（项目, 镜, 视频指纹）的摘要、不留项目名。
同一条视频重跑识别只覆盖原来那条，不重复计数。环境变量 ``STORYSTUDIO_SPEECH_STATS=off`` 关掉读写（测试默认关）。
"""

from __future__ import annotations

import hashlib
import json
import os
import statistics
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

from . import settings as settings_mod

SCHEMA_VERSION = 1
# 有台词的镜的四种判定才计数；无台词镜、没视频的镜不算
COUNTED_STATUSES = frozenset({"pass", "review", "fail", "silent"})
_BAD_STATUSES = frozenset({"fail", "silent"})
# 提醒阈值。样本数：一集常见 8–15 个台词镜，8 镜大约是「认真跑过一集」的量；念错率：真实念错率 15% 的模型
# （够用的水平）在 8 镜里碰巧念错 4 镜以上的概率约 2%，所以「≥8 镜且念错 / 没念 ≥40%」基本不会冤枉一个好模型。
MIN_SAMPLES = 8
BAD_RATE_WARN = 0.4
MAX_SAMPLES = 5000            # 文件封顶：超了丢最旧的


def enabled() -> bool:
    return str(os.environ.get("STORYSTUDIO_SPEECH_STATS") or "").strip().lower() not in {"off", "0", "false", "no"}


def stats_path() -> Path:
    return settings_mod.home_dir() / "speech_stats.json"


def _load() -> dict[str, dict[str, Any]]:
    path = stats_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    samples = data.get("samples") if isinstance(data, Mapping) else None
    return {str(k): dict(v) for k, v in samples.items() if isinstance(v, Mapping)} if isinstance(samples, Mapping) else {}


def _save(samples: Mapping[str, Mapping[str, Any]]) -> None:
    path = stats_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(json.dumps({"schema_version": SCHEMA_VERSION, "samples": samples}, ensure_ascii=False, indent=1),
                       encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def sample_key(project: str, shot: str, video_sha256: str) -> str:
    return hashlib.sha256(f"{project}\n{shot}\n{video_sha256}".encode("utf-8")).hexdigest()[:24]


def _seconds(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0 else None


def record(samples: Iterable[Mapping[str, Any]]) -> int:
    """记一批样本：``{project, shot, video_sha256, provider, model, status, speech_start, duration}``。
    同一个（项目, 镜, 视频指纹）只留最新一条。返回这次写进去几条；关着、没有可记的都是 0。"""

    if not enabled():
        return 0
    rows: dict[str, dict[str, Any]] = {}
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for item in samples:
        status = str(item.get("status") or "")
        provider, model = str(item.get("provider") or ""), str(item.get("model") or "")
        sha = str(item.get("video_sha256") or "")
        if status not in COUNTED_STATUSES or not sha or not (provider or model):
            continue
        rows[sample_key(str(item.get("project") or ""), str(item.get("shot") or ""), sha)] = {
            "provider": provider, "model": model, "status": status,
            "speech_start": _seconds(item.get("speech_start")), "duration": _seconds(item.get("duration")), "at": now,
        }
    if not rows:
        return 0
    merged = {**_load(), **rows}
    if len(merged) > MAX_SAMPLES:
        keep = sorted(merged.items(), key=lambda kv: str(kv[1].get("at") or ""))[-MAX_SAMPLES:]
        merged = dict(keep)
    _save(merged)
    return len(rows)


def _aggregate(rows: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    rows = list(rows)
    total = len(rows)
    passed = sum(1 for r in rows if r.get("status") == "pass")
    bad = sum(1 for r in rows if r.get("status") in _BAD_STATUSES)
    starts = [float(r["speech_start"]) for r in rows if _seconds(r.get("speech_start")) is not None]
    timed = [(float(r["speech_start"]), float(r["duration"])) for r in rows
             if _seconds(r.get("speech_start")) is not None and (_seconds(r.get("duration")) or 0) > 0]
    late = sum(1 for start, duration in timed if start > duration / 2)
    return {
        "shots": total,
        "pass": passed,
        "review": sum(1 for r in rows if r.get("status") == "review"),
        "bad": bad,
        "pass_rate": round(passed / total, 3) if total else None,
        "bad_rate": round(bad / total, 3) if total else None,
        # 开口时间中位数（秒）；台词落在镜尾 = 开口晚于片长一半
        "speech_start_median": round(statistics.median(starts), 2) if starts else None,
        "late_rate": round(late / len(timed), 3) if timed else None,
    }


def summary() -> list[dict[str, Any]]:
    """每个（来源, 模型）一行：镜数、通过 / 待复核 / 念错或没念、通过率、开口时间中位数、台词落在镜尾的比例。"""

    if not enabled():
        return []
    groups: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    for row in _load().values():
        groups.setdefault((str(row.get("provider") or ""), str(row.get("model") or "")), []).append(row)
    return [{"provider": provider, "model": model, **_aggregate(rows)}
            for (provider, model), rows in sorted(groups.items())]


def summary_for(provider: str, model: str) -> dict[str, Any] | None:
    """某个来源 + 模型的累计（模型名不分大小写）；没有样本返回 None。"""

    if not enabled():
        return None
    rows = [r for r in _load().values()
            if str(r.get("provider") or "") == provider and str(r.get("model") or "").lower() == (model or "").lower()]
    return {"provider": provider, "model": model, **_aggregate(rows)} if rows else None


def should_warn(stats: Mapping[str, Any] | None) -> bool:
    """样本够（``MIN_SAMPLES``）且念错 / 没念的比例高（``BAD_RATE_WARN``）才提醒；样本太少不说话。"""

    return bool(stats) and int(stats.get("shots") or 0) >= MIN_SAMPLES and float(stats.get("bad_rate") or 0.0) >= BAD_RATE_WARN


__all__ = ["COUNTED_STATUSES", "MIN_SAMPLES", "BAD_RATE_WARN", "enabled", "stats_path", "sample_key", "record", "summary",
           "summary_for", "should_warn"]
