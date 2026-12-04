"""plugin の host 道具を turn の途中で動かしてよい、利用者の事前の許可（#2451、#2421 意思決定 15）。

turn の途中では聞く相手（端末）が無いので、檻の中の犬からの依頼は **利用者が事前に出した許可**だけで
判定する。許可は ``(project の正準パス, "<plugin>:<tool>", args の先頭)`` の組で、台帳は LLM が書けない
``~/.doggies/config/tool_grants.json``。args の先頭を空にする「引数を問わない許可」は利用者が
``--any-args`` を明示したときだけ（名前だけの許可は、犬が別クライアントの repo を渡しても利用者の
資格情報で走る穴になる。#2421 意思決定 15）。
"""

from __future__ import annotations

import shlex
from pathlib import Path

from doggies.paths import user_config_dir
from doggies.services.bind_consent import project_key
from doggies.services.json_store import read_json_dict, write_json_atomic

LEDGER_NAME = "tool_grants.json"

Ledger = dict[str, dict[str, list[list[str]]]]


def ledger_path(*, home: Path | None = None) -> Path:
    return user_config_dir(home) / LEDGER_NAME


def load(*, home: Path | None = None) -> Ledger:
    """``{project_key: {"plugin:tool": [[prefix...], ...]}}``。無い・壊れている・読めない（檻の中）は空。"""
    out: Ledger = {}
    for key, specs in read_json_dict(ledger_path(home=home)).items():
        if not isinstance(specs, dict):
            continue
        out[str(key)] = {
            str(spec): [[str(a) for a in p] for p in prefixes if isinstance(p, list)]
            for spec, prefixes in specs.items()
            if isinstance(prefixes, list)
        }
    return out


def _save(ledger: Ledger, *, home: Path | None = None) -> None:
    write_json_atomic(ledger_path(home=home), ledger)


def allow(project_dir: str | Path, spec: str, prefix: list[str], *, home: Path | None = None) -> bool:
    """許可を足す。既にあれば ``False``。``prefix`` が空なら「引数を問わない」。"""
    ledger = load(home=home)
    prefixes = ledger.setdefault(project_key(project_dir), {}).setdefault(spec, [])
    if prefix in prefixes:
        return False
    prefixes.append(prefix)
    _save(ledger, home=home)
    return True


def revoke(project_dir: str | Path, spec: str, prefix: list[str] | None = None, *, home: Path | None = None) -> bool:
    """許可を消す。``prefix`` が ``None`` ならその道具の許可を全部消す。消すものが無ければ ``False``。"""
    ledger = load(home=home)
    key = project_key(project_dir)
    specs = ledger.get(key, {})
    if spec not in specs:
        return False
    if prefix is None:
        del specs[spec]
    elif prefix in specs[spec]:
        specs[spec].remove(prefix)
        if not specs[spec]:
            del specs[spec]
    else:
        return False
    if not specs:
        ledger.pop(key, None)
    _save(ledger, home=home)
    return True


def granted(project_dir: str | Path, spec: str, args: list[str], *, home: Path | None = None) -> list[str] | None:
    """``args`` を許す許可があればその先頭（空なら any）、無ければ ``None``。"""
    for prefix in load(home=home).get(project_key(project_dir), {}).get(spec, []):
        if args[: len(prefix)] == prefix:
            return prefix
    return None


def listing(project_dir: str | Path, *, home: Path | None = None) -> dict[str, list[list[str]]]:
    return load(home=home).get(project_key(project_dir), {})


#: ``project tool allow`` の ARGS の位置で「引数を問わない」を明示する印（``commands/project_tool`` が読む）。
ANY_ARGS = "--any-args"


def allow_command(project_dir: str | Path, spec: str, args: list[str]) -> str:
    """未許可のときに犬と利用者に示す、許可を出すコマンド。

    ``args`` は犬（LLM）が選んだ文字列で、利用者がこの行を shell に貼ることを想定しているので、1 語ずつ quote する
    （``;`` や ``$(...)`` を含む引数が shell に解釈されない）。
    """
    tail = args if args else [ANY_ARGS]
    return shlex.join(["doggies", "project", "tool", "allow", str(project_dir), spec, *tail])


def describe(spec: str, prefix: list[str]) -> str:
    return f"{spec} {' '.join(prefix) if prefix else '（引数を問わない）'}"
