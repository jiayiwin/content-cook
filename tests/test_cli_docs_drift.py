"""文档里写的 ``storyvideo …`` 命令必须是命令行真的认得的：子命令、参数名、取值都过一遍解析器。

改了命令行忘了改文档（或反过来）以前只能靠人读出来；这里把文档里的每一条命令喂给 ``build_parser()``，
解析不过就点名是哪个文件哪一行。只解析、不执行。"""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest

from storyvideo.cli import build_parser

ROOT = Path(__file__).resolve().parents[1]
DOCS = [ROOT / "README.md", ROOT / "README.zh-CN.md", ROOT / "STORYVIDEO_RUNTIME.md",
        *sorted((ROOT / "docs").rglob("*.md")), *sorted((ROOT / "skills").rglob("*.md")), *sorted((ROOT / "desktop").rglob("*.md"))]

_FENCE = re.compile(r"^\s*(```|~~~)")
_INLINE = re.compile(r"`(storyvideo [^`]+)`")
# 文档里的占位写法：<数据目录>、<ID>、… ——换成一个普通的词再解析；[--only S4] 这种可选段去掉方括号、里面照常解析
_PLACEHOLDER = re.compile(r"<[^<>]*>|…|\.\.\.")
_OPTIONAL = re.compile(r"\[([^\[\]]*)\]")


def _commands() -> list[tuple[str, int, str]]:
    found: list[tuple[str, int, str]] = []
    for path in DOCS:
        if not path.is_file():
            continue
        fenced = False
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if _FENCE.match(line):
                fenced = not fenced
                continue
            candidates: list[str] = []
            stripped = line.strip()
            if fenced and stripped.startswith("storyvideo "):
                candidates.append(stripped)
            elif not fenced:
                candidates.extend(_INLINE.findall(line))
            for text in candidates:
                found.append((path.relative_to(ROOT).as_posix(), number, text))
    return found


def _argv(text: str) -> list[str] | None:
    """一条文档命令 → argv；不是完整命令（只提到子命令名、带管道、写了「或」的两选一）返回 None。"""

    text = text.split(" #", 1)[0].strip()
    if any(mark in text for mark in ("|", "&&", ";", " / ", "｜")):
        return None
    text = _PLACEHOLDER.sub("X", _OPTIONAL.sub(r"\1", text))
    try:
        argv = shlex.split(text)[1:]
    except ValueError:
        return None
    return argv or None


COMMANDS = _commands()


def test_docs_actually_mention_cli_commands():
    # 提取规则坏了（比如代码块围栏换了写法）会让下面的参数化测试悄悄变成 0 条
    assert len(COMMANDS) >= 20


@pytest.mark.parametrize("source,line,text", COMMANDS, ids=[f"{s}:{n}" for s, n, _ in COMMANDS])
def test_documented_command_parses(source, line, text, capsys):
    argv = _argv(text)
    if argv is None:
        pytest.skip("不是一条完整命令")
    known = {action_name for action in build_parser()._subparsers._group_actions for action_name in action.choices}  # type: ignore[union-attr]
    if argv[0].startswith("-"):
        pytest.skip("只写了全局参数")
    assert argv[0] in known, f"{source}:{line} 写了命令行没有的子命令：{text}"
    try:
        build_parser().parse_args(argv)
    except SystemExit as exc:
        detail = capsys.readouterr().err.strip().splitlines()[-1:] or [""]
        if len(argv) == 1:
            pytest.skip("正文里只提到子命令名，没写参数")
        pytest.fail(f"{source}:{line} 的命令解析不过（退出码 {exc.code}）：{text}\n{detail[0]}")
