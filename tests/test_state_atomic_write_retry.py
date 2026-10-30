"""atomic_write_json：Windows 上目标文件被别的进程打开着读时 os.replace 抛 PermissionError，要重试而不是让轮询循环挂掉。"""
import json

import pytest

from storyvideo import state


def test_atomic_write_retries_transient_permission_error(tmp_path, monkeypatch):
    target = tmp_path / "run_state.json"
    real_replace = state.os.replace
    calls = {"n": 0}

    def flaky_replace(src, dst):
        calls["n"] += 1
        if calls["n"] < 3:
            raise PermissionError(5, "拒绝访问")
        return real_replace(src, dst)

    monkeypatch.setattr(state.os, "replace", flaky_replace)
    monkeypatch.setattr(state.time, "sleep", lambda _s: None)
    state.atomic_write_json(target, {"ok": 1})
    assert calls["n"] == 3
    assert json.loads(target.read_text(encoding="utf-8")) == {"ok": 1}
    assert not list(tmp_path.glob(".run_state.json.*.tmp"))


def test_atomic_write_gives_up_after_retries(tmp_path, monkeypatch):
    target = tmp_path / "run_state.json"

    def always_fail(src, dst):
        raise PermissionError(5, "拒绝访问")

    monkeypatch.setattr(state.os, "replace", always_fail)
    monkeypatch.setattr(state.time, "sleep", lambda _s: None)
    with pytest.raises(PermissionError):
        state.atomic_write_json(target, {"ok": 1})
    assert not target.exists()
    assert not list(tmp_path.glob(".run_state.json.*.tmp"))
