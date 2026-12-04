"""v2 plugin の静的 dependency 検査。コードの import・犬や stage の登録は行わない。"""

from __future__ import annotations

import re
import time
from typing import Any

from doggies import __version__
from doggies.services.plugin_store import PluginEntry

STATIC_PHASES: tuple[str, ...] = ("discover", "manifest", "dependency")

_CLAUSE_RE = re.compile(r"\s*(~=|==|!=|>=|<=|>|<)\s*(\d+(?:\.\d+)*)(\.\*)?\s*")
_RELEASE_RE = re.compile(r"\d+(?:\.\d+)*")


def _release(version: str) -> tuple[int, ...] | None:
    match = _RELEASE_RE.fullmatch(version.strip())
    return tuple(int(p) for p in version.strip().split(".")) if match else None


def _cmp(a: tuple[int, ...], b: tuple[int, ...]) -> int:
    width = max(len(a), len(b))
    pa, pb = a + (0,) * (width - len(a)), b + (0,) * (width - len(b))
    return (pa > pb) - (pa < pb)


def _clause_ok(have: tuple[int, ...], op: str, want: tuple[int, ...], wildcard: bool) -> bool | None:
    if wildcard:
        if op not in ("==", "!="):
            return None
        equal = have[: len(want)] == want
        return equal if op == "==" else not equal
    if op == "~=":
        if len(want) < 2:
            return None
        return _cmp(have, want) >= 0 and have[: len(want) - 1] == want[:-1]
    c = _cmp(have, want)
    return {"==": c == 0, "!=": c != 0, ">=": c >= 0, "<=": c <= 0, ">": c > 0, "<": c < 0}[op]


def version_satisfies(version: str, specifier: str) -> bool | None:
    """``version`` が specifier を満たすか。読めなければ ``None``（``doggies_requirement_unparseable``）。

    **PEP 440 の全体ではなく、release 番号だけの部分集合**を扱う（``packaging`` を依存に足さないため）:
    ``>=`` ``>`` ``<=`` ``<`` ``==`` ``!=`` ``~=`` と ``==X.*`` / ``!=X.*``、``,`` で AND。
    ``0.15.0rc1``・``1.0.post1``・``0.15.0garbage`` のような suffix と ``===`` は、指定の側でも本体の版の
    側でも「読めない」として拒否する（黙って ``0.15.0`` と扱わない）。
    """
    have = _release(version)
    if have is None or not specifier.strip():
        return None
    for clause in specifier.split(","):
        match = _CLAUSE_RE.fullmatch(clause)
        if match is None:
            return None
        op, raw, wildcard = match.groups()
        ok = _clause_ok(have, op, tuple(int(p) for p in raw.split(".")), bool(wildcard))
        if ok is None:
            return None
        if not ok:
            return False
    return True


def requires_errors(manifest: dict[str, Any], doggies_version: str) -> list[tuple[str, dict[str, str]]]:
    """``requires.doggies`` を本体の版で照合した不備（plugin と connector が共有。#2495）。"""
    requires = manifest.get("requires") or {}
    found: list[tuple[str, dict[str, str]]] = []
    wanted = str(requires.get("doggies", ""))
    satisfied = version_satisfies(doggies_version, wanted)
    if satisfied is None:
        found.append(
            (
                "doggies_requirement_unparseable",
                {"key": "requires.doggies", "message": f"版の指定を読めません: {wanted!r}"},
            )
        )
    elif not satisfied:
        found.append(
            (
                "doggies_version_mismatch",
                {
                    "key": "requires.doggies",
                    "message": f"doggies {doggies_version} は {wanted} を満たしません",
                },
            )
        )
    return found


def assess(entries: list[PluginEntry], *, doggies_version: str = __version__) -> list[PluginEntry]:
    """manifest を通った plugin の要求版を判定し、拒否理由を全量残す。"""
    for entry in entries:
        if entry.status != "installed":
            continue
        started = time.monotonic()
        found = requires_errors(entry.manifest or {}, doggies_version)
        entry.phase = "dependency"
        if found:
            entry.status = "invalid"
            entry.detail_code = found[0][0]
            entry.errors = [error for _, error in found]
        entry.duration_ms["dependency"] = int((time.monotonic() - started) * 1000)
    return entries
