"""小さな JSON 台帳の読み書き（#2454）。

``~/.doggies/config/`` の ``projects.json`` / ``binds.json`` / ``tool_grants.json`` と skills の manifest が使う。

- **読む**: 無い・壊れている・読めない（confined 子からは ``~/.doggies/config/`` が見えない。#1646）は空 dict。
  「見えない」を「壊れている」と区別したい呼び手（``project_registry.load_projects`` の warning）は自分で読む
- **書く**: 隣の一時名に書いて ``os.replace`` で置く（途中で落ちても半端な file が台帳の名前で残らない）。
  親 dir が無ければ作る

台帳の形（キーの意味・検証）は呼び手が持つ。ここは読み書きの流儀だけ。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


def read_json_dict(path: Path) -> dict[str, Any]:
    """``path`` の JSON object。無い・壊れている・読めない・object でないときは ``{}``。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_json_atomic(path: Path, data: Any, *, sort_keys: bool = False) -> None:
    """``data`` を JSON（indent 2、非 ASCII はそのまま）で ``path`` に原子的に書く。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=sort_keys), encoding="utf-8")
    os.replace(tmp, path)
