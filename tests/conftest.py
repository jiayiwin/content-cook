"""核心测试一律不加载插件：本机 ``~/.storystudio/plugins`` 里装着的插件不能混进来（会改来源表、起子进程、左右结果）。

要测插件机制就用 ``load_plugin`` 夹具，显式加载 ``tests/fixtures/plugins/`` 下的替身插件，测完全部撤回。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ["STORYSTUDIO_PLUGINS"] = "off"
os.environ.pop("STORYSTUDIO_PLUGIN_PATH", None)   # 开发机上设过的额外插件目录也不认：测试里打开开关时只看临时目录
# 台词实测记录（genkit.speech_stats）默认不读不写：它存在本机设置目录里，测试不能往里记假样本，也不能被里面的真样本左右。
# 要测它的用例自己 monkeypatch 成 on，并把 STORYSTUDIO_HOME 指到临时目录。
os.environ["STORYSTUDIO_SPEECH_STATS"] = "off"

PLUGIN_FIXTURES = Path(__file__).resolve().parent / "fixtures" / "plugins"


@pytest.fixture
def load_plugin():
    """``load_plugin("example_async")`` → PluginRecord；结束时撤回所有插件登记（核心表恢复原样）。"""

    from genkit import plugins

    def _load(name: str):
        return plugins.load_from(PLUGIN_FIXTURES / name)

    yield _load
    plugins.unload_all()
