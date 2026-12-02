"""选题打分：维度 / 权重 / 分档都在一份随包数据里（``skills/ai-topic/scripts/scoring_dimensions.json``），
这里只做两件事——把那份数据读成可用的表，和**按权重把分项分合成总分**（契约 docs/topics-spec.md §3）。

总分从不采信模型：模型只给每个维度一个 1–5 的整数分，合成在这里做，所以同一组分项分永远得到同一个总分，
改了权重已有的卡也跟着重算（总分与结论不落盘）。那份权重是本项目自定的经验值，不是测量结果——文件里也这么写着。

合成口径：每个维度的分先线性映到 0–1（``(分 - 最低) / (最高 - 最低)``），按权重加权平均再乘 100，四舍五入到整数。
分档按 ``verdicts`` 里从高到低第一个够得着的；``gates`` 是一票否决：某个维度打到很低时，结论最多只能到指定那一档
（合规风险最低分 → 不建议，可制作性最低分 → 换角度），总分照常显示。有维度没打分就不给总分。

**想改权重**：把随包那份复制成 ``<设置目录>/topic_scoring.json`` 再改——有这份就用这份（:func:`data_path`）。
随包的文件在安装目录里，升级会被换掉；设置目录里的这份是用户自己的，升级不动它。删掉它就用回随包的。
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping

from genkit import settings as settings_mod
from genkit.paths import resource as _resource

DATA_FILE = ("skills", "ai-topic", "scripts", "scoring_dimensions.json")
OVERRIDE_NAME = "topic_scoring.json"
UNKNOWN_STAGE = "unknown"


class ScoringDataError(ValueError):
    """打分数据读不出来或形状不对（随包的那份坏了，或者用户自己那份改坏了）。"""


def bundled_path() -> Path:
    return _resource(*DATA_FILE)


def override_path() -> Path:
    return settings_mod.home_dir() / OVERRIDE_NAME


def data_path() -> Path:
    """现在生效的是哪一份：设置目录里有用户自己的就用它，否则用随包的。"""

    override = override_path()
    return override if override.is_file() else bundled_path()


def _positive_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0


def _named(item: Any) -> bool:
    return isinstance(item, Mapping) and bool(str(item.get("id") or "").strip()) and bool(str(item.get("name") or "").strip())


def _bad(field: str) -> ScoringDataError:
    # 一句话指出是哪一处：维度要有 id / name / 正数权重且 id 不重复，分档要有 id / name / 数字门槛，
    # 否决规则要指向已有的维度与分档——细则写在数据文件的 note 和 docs/topics-spec.md §3 里
    return ScoringDataError(f"打分数据的 {field} 形状不对——对照 docs/topics-spec.md 改回来；"
                            f"改的是设置目录下的 {OVERRIDE_NAME} 的话，删掉它就用回随包的那份")


def parse(raw: Any) -> dict[str, Any]:
    """校验 + 取出用得到的部分。形状不对抛 :class:`ScoringDataError`（消息指出是哪一处）。"""

    if not isinstance(raw, Mapping):
        raise _bad("(root)")
    scale = raw.get("scale") if isinstance(raw.get("scale"), Mapping) else {}
    low, high = scale.get("min", 1), scale.get("max", 5)
    if not (isinstance(low, int) and isinstance(high, int) and not isinstance(low, bool) and not isinstance(high, bool) and low < high):
        raise _bad("scale")
    dimensions: list[dict[str, Any]] = []
    for index, item in enumerate(raw.get("dimensions") or ()):
        if not _named(item):
            raise _bad(f"dimensions[{index}]")
        if not _positive_number(item.get("weight")):
            raise _bad(f"dimensions[{index}].weight")
        dimensions.append({
            "id": str(item["id"]).strip(), "name": str(item["name"]).strip(), "english": str(item.get("english") or "").strip(),
            "weight": float(item["weight"]), "judged_by": str(item.get("judged_by") or "model"),
            "question": str(item.get("question") or ""), "question_en": str(item.get("question_en") or ""),
            "anchors": {str(k): str(v) for k, v in (item.get("anchors") or {}).items()},
            "anchors_en": {str(k): str(v) for k, v in (item.get("anchors_en") or {}).items()},
        })
    ids = [d["id"] for d in dimensions]
    if not dimensions or len(set(ids)) != len(ids):
        raise _bad("dimensions")
    verdicts: list[dict[str, Any]] = []
    for index, item in enumerate(raw.get("verdicts") or ()):
        if not _named(item):
            raise _bad(f"verdicts[{index}]")
        threshold = item.get("min_total")
        if not isinstance(threshold, (int, float)) or isinstance(threshold, bool):
            raise _bad(f"verdicts[{index}].min_total")
        verdicts.append({"id": str(item["id"]).strip(), "name": str(item["name"]).strip(),
                         "english": str(item.get("english") or "").strip(), "min_total": float(threshold)})
    if not verdicts or len({v["id"] for v in verdicts}) != len(verdicts):
        raise _bad("verdicts")
    verdicts.sort(key=lambda v: v["min_total"], reverse=True)   # 从好到差
    verdicts[-1]["min_total"] = 0.0                              # 最差的一档兜底：再低的总分也有结论
    verdict_ids = [v["id"] for v in verdicts]
    gates: list[dict[str, Any]] = []
    for index, item in enumerate(raw.get("gates") or ()):
        if not isinstance(item, Mapping) or item.get("dimension") not in ids or item.get("verdict") not in verdict_ids:
            raise _bad(f"gates[{index}]")
        limit = item.get("at_or_below")
        if not isinstance(limit, int) or isinstance(limit, bool):
            raise _bad(f"gates[{index}].at_or_below")
        gates.append({"dimension": str(item["dimension"]), "at_or_below": limit, "verdict": str(item["verdict"]),
                      "reason": str(item.get("reason") or ""), "reason_en": str(item.get("reason_en") or "")})
    stages = [{"id": str(s["id"]).strip(), "name": str(s.get("name") or s["id"]).strip(), "english": str(s.get("english") or "").strip(),
               "note": str(s.get("note") or "")}
              for s in (raw.get("stages") or ()) if isinstance(s, Mapping) and str(s.get("id") or "").strip()]
    if UNKNOWN_STAGE not in {s["id"] for s in stages}:
        stages.append({"id": UNKNOWN_STAGE, "name": "看不出", "english": "Unclear", "note": ""})
    return {
        "version": raw.get("version"), "note": str(raw.get("note") or ""), "basis": str(raw.get("basis") or ""),
        "confidence": str(raw.get("confidence") or ""), "scale": {"min": low, "max": high},
        "dimensions": dimensions, "verdicts": verdicts, "gates": gates, "stages": stages,
    }


@lru_cache(maxsize=2)
def _cached(path: str, mtime_ns: int, size: int) -> dict[str, Any]:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ScoringDataError(f"打分数据读不出来：{exc}") from exc
    return parse(raw)


def load() -> dict[str, Any]:
    """随包的打分数据（按文件修改时间 + 大小缓存：用户改了权重不用重启就生效）。返回的表是共享的，调用方只读不改。"""

    path = data_path()
    try:
        stat = path.stat()
    except OSError as exc:
        raise ScoringDataError(f"打分数据读不出来：{exc}") from exc
    return _cached(str(path), stat.st_mtime_ns, stat.st_size)


def dimension_ids(table: Mapping[str, Any] | None = None) -> list[str]:
    return [d["id"] for d in (table or load())["dimensions"]]


def stage_ids(table: Mapping[str, Any] | None = None) -> list[str]:
    return [s["id"] for s in (table or load())["stages"]]


def valid_score(value: Any, table: Mapping[str, Any] | None = None) -> bool:
    """分项分只认刻度内的整数（``3.0`` 这种整数值的小数也认，``True``、``"3"``、``3.5`` 都不认）。"""

    scale = (table or load())["scale"]
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != int(value):
        return False
    return scale["min"] <= int(value) <= scale["max"]


def summarize(scores: Mapping[str, Any] | None, table: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """分项分 → ``{total, verdict, verdict_name, verdict_name_en, gate, gate_reason, gate_reason_en, missing}``。

    有维度没打分（或分数不在刻度内）就不合成：``total`` / ``verdict`` 为 ``None``，``missing`` 列出是哪几个。"""

    table = table or load()
    scores = scores if isinstance(scores, Mapping) else {}
    low, high = table["scale"]["min"], table["scale"]["max"]
    missing = [d["id"] for d in table["dimensions"] if not valid_score(scores.get(d["id"]), table)]
    if missing:
        return {"total": None, "verdict": None, "verdict_name": "", "verdict_name_en": "", "gate": None,
                "gate_reason": "", "gate_reason_en": "", "missing": missing}
    weight_sum = sum(d["weight"] for d in table["dimensions"])
    weighted = sum(d["weight"] * (int(scores[d["id"]]) - low) / (high - low) for d in table["dimensions"])
    total = int(100 * weighted / weight_sum + 0.5)   # 四舍五入（不用 round：它对 .5 取偶，72.5 会变成 72）
    verdicts = table["verdicts"]
    index = next(i for i, v in enumerate(verdicts) if total >= v["min_total"])
    gate = None
    order = {v["id"]: i for i, v in enumerate(verdicts)}
    for rule in table["gates"]:
        if int(scores[rule["dimension"]]) <= rule["at_or_below"] and order[rule["verdict"]] > index:
            index, gate = order[rule["verdict"]], rule
    verdict = verdicts[index]
    return {"total": total, "verdict": verdict["id"], "verdict_name": verdict["name"], "verdict_name_en": verdict["english"],
            "gate": gate["dimension"] if gate else None, "gate_reason": gate["reason"] if gate else "",
            "gate_reason_en": gate["reason_en"] if gate else "", "missing": []}


def payload(table: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """给界面的那一份：维度（名字 / 权重 / 问题 / 锚点）、分档、否决规则、生命周期阶段，以及「这是经验权重」那句说明。"""

    table = table or load()
    out = {key: table[key] for key in ("note", "basis", "confidence", "scale", "dimensions", "verdicts", "gates", "stages")}
    out["override"] = override_path().is_file()     # 现在生效的是不是用户自己那份
    out["override_name"] = OVERRIDE_NAME
    return out


__all__ = ["DATA_FILE", "OVERRIDE_NAME", "UNKNOWN_STAGE", "ScoringDataError", "bundled_path", "override_path", "data_path", "parse",
           "load", "dimension_ids", "stage_ids", "valid_score", "summarize", "payload"]
