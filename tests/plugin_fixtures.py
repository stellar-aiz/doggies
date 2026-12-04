"""v2 plugin の manifest と skill 配送の fixture。"""

from __future__ import annotations

import copy
import json
from pathlib import Path

#: 宣言の置き場（plugin root からの相対パス。#3274）。
MANIFEST_PATH = ".doggies-plugin/manifest.json"

#: v2 の plugin の宣言（#2310 v2-2、plugin_api 3 = #3274）。dd-plugin の slice 0 と同じ中身（skill 1 つとカード 1 枚）を
#: family 1 つで宣言する。
V2_MANIFEST: dict = {
    "name": "duediligence",
    "version": "0.2.0",
    "requires": {"doggies": ">=0.14", "plugin_api": 3},
    "families": [
        {
            "name": "dd",
            "title": "企業調査",
            "skills": "skills",
            "cards": [
                {
                    "skill": "prep",
                    "title": "企業のデューデリジェンス",
                    "hint": "会社名と目的を伝えると前提の確認から始めます",
                }
            ],
        }
    ],
}


def write_manifest(path: Path, data: dict) -> Path:
    """``path``（plugin root）の ``.doggies-plugin/manifest.json`` に ``data`` を書く。"""
    target = path / MANIFEST_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return target


def write_skill(skills: Path, leaf: str, description: str | None = None) -> Path:
    """``skills/<leaf>/SKILL.md`` を 1 つ書く。"""
    skill = skills / leaf
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        f"---\nname: {leaf}\ndescription: {description or leaf + ' の skill'}\n---\n本文\n", encoding="utf-8"
    )
    return skill


def write_plugin_v2(
    root: Path,
    name: str = "duediligence",
    *,
    leaves: tuple[str, ...] = ("prep",),
    tools: tuple[str, ...] = (),
    actions: dict | None = None,
    manifest: dict | None = None,
) -> Path:
    """``root/<name>/`` に v2 の plugin を 1 つ作る（``.doggies-plugin/manifest.json`` と ``skills/<leaf>/SKILL.md``）。

    ``root`` は置き場（``plugins_root(home)``）か、``plugin add --link`` に渡す手元の dir の親。
    ``tools`` は host で動かす道具の名前（#2440）。``tools/<name>.py`` を書き、manifest の ``tools`` に
    ``{"run": "tools/<name>.py"}`` で宣言する（``-`` は ``_`` に読み替える）。script は ``ECHO_TOOL``
    （封筒の ``request.json`` を読んで ``result.json`` の ``outputs.request`` に写し返す。#2441）。
    ``actions`` は人が desktop から道具を動かす入口の宣言（#2716）で、そのまま manifest の ``actions`` に書く。
    ``manifest`` を渡すとそのまま書く（``name`` とカード・tools の書き換えをしない）。カードは葉の 1 つ目を指し、
    葉が無ければカードを書かない（family の葉は 0 のまま installed になる）。
    """
    path = root / name
    data = copy.deepcopy(manifest) if manifest is not None else copy.deepcopy(V2_MANIFEST)
    if manifest is None:
        data["name"] = name
        family = data["families"][0]
        if leaves:
            family["cards"][0]["skill"] = leaves[0]
        else:
            del family["cards"]
        if tools:
            data["tools"] = {tool: {"run": _tool_run(tool)} for tool in tools}
        if actions is not None:
            data["actions"] = actions
    path.mkdir(parents=True)
    if tools:
        (path / "tools").mkdir()
    for tool in tools:
        (path / _tool_run(tool)).write_text(ECHO_TOOL, encoding="utf-8")
    write_manifest(path, data)
    for leaf in leaves:
        write_skill(path / "skills", leaf)
    return path


#: host 道具の最小の実装（#2441 の封筒の契約そのもの）。argv[1] の dir の ``request.json`` を読み、同じ dir に
#: ``result.json`` を書く。``outputs`` に request・stdin が TTY か・env の 1 つ・cwd を写し返すので、core が
#: 何を渡したかを test が検査できる。stdout への 1 行は ``tool_stdout.log`` に写る。
ECHO_TOOL = """\
import json
import os
import sys
from pathlib import Path

invocation = Path(sys.argv[1])
request = json.loads((invocation / "request.json").read_text(encoding="utf-8"))
print("hello from tool stdout")
result = {
    "version": request["version"],
    "id": request["id"],
    "ok": True,
    "message": "echo",
    "outputs": {
        "request": request,
        "stdin_isatty": sys.stdin.isatty(),
        "env_probe": os.environ.get("DOGGIES_TOOL_TEST_ENV"),
        "cwd": os.getcwd(),
    },
}
(invocation / "result.json").write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
"""


def _tool_run(tool: str) -> str:
    """道具の名前 → ``run``（``tools/<name>.py``。``-`` は ``_``）。"""
    return f"tools/{tool.replace('-', '_')}.py"


def plugins_root(home: Path) -> Path:
    return home / ".doggies" / "plugins"
