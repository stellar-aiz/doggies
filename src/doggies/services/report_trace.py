"""報告用の例外位置だけを記録し、提供前に配布コードの位置と再照合する。"""

import re
from functools import lru_cache
from importlib.machinery import PathFinder
from traceback import walk_tb
from types import CodeType, TracebackType
from typing import Any

import doggies

_MODULE = re.compile(r"doggies(?:\.[a-z_][a-z0-9_]*){1,8}")
_LIMIT = 16


def capture_trace(tb: TracebackType | None) -> list[dict[str, Any]]:
    """例外メッセージ・変数・ソース行・ファイル名は記録しない。"""
    frames = []
    for frame, line in walk_tb(tb):
        module = frame.f_globals.get("__name__")
        if isinstance(module, str) and _MODULE.fullmatch(module):
            frames.append({"module": module, "function": frame.f_code.co_name, "line": line})
    return frames[-_LIMIT:]


def _positions(code: CodeType):
    for _, _, line in code.co_lines():
        if line is not None:
            yield code.co_name, line
    for value in code.co_consts:
        if isinstance(value, CodeType):
            yield from _positions(value)


@lru_cache(maxsize=32)
def _known_positions(module: str) -> frozenset[tuple[str, int]]:
    """動的な実行や記録中のパスの参照をせず、同梱モジュールのコードを照合する。"""
    try:
        directories = list(doggies.__path__)
        parent = "doggies"
        get_code = None
        for part in module.split(".")[1:]:
            parent += "." + part
            spec = PathFinder.find_spec(parent, directories)
            if not spec:
                return frozenset()
            directories = list(spec.submodule_search_locations or ())
            if not directories and parent != module:
                return frozenset()
            get_code = getattr(spec.loader, "get_code", None)
        code = get_code(module) if get_code else None
        if isinstance(code, CodeType):
            return frozenset(_positions(code))
    except (ImportError, OSError, ValueError, AttributeError):
        pass
    return frozenset()


def verified_trace(raw: object) -> list[dict[str, Any]]:
    """手で書き換えられたログにも、実在する位置だけを許す。"""
    result = []
    for item in raw[-_LIMIT:] if isinstance(raw, list) else ():
        if not isinstance(item, dict):
            continue
        module, function, line = item.get("module"), item.get("function"), item.get("line")
        if not isinstance(module, str) or not _MODULE.fullmatch(module):
            continue
        if not isinstance(line, int) or isinstance(line, bool):
            continue
        if isinstance(function, str) and (function, line) in _known_positions(module):
            result.append({"module": module, "function": function, "line": line})
    return result


def verified_reason(value: object) -> str | None:
    """本体が定義した失敗理由だけを提供する。"""
    from doggies.services.llm.backend import BACKEND_REASONS

    return value if isinstance(value, str) and value in BACKEND_REASONS else None
