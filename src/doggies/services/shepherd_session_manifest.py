"""session の manifest — 録音ごとの記録を 1 つのファイルに持つ（#3098）。

``.doggies/sessions/{session_ts}/manifest.json`` は「この録音は何か」を残す置き場で、目的ごとに
ファイルを足す代わりに節を足す。節は会議の言語（``language``）、音源ごとの収音の状態（``sources``）、
会議の種別（``source_type``。#3202）、議事録の ID（``minutes_id``。Issue #92）。議事録の先頭のタグには
言語・種別・セッション番号を書かないので、議事録からこれらを引くときは ``minutes_id`` で session を探す。

manifest ができる前の録音は、節ごとの旧ファイルを持つ（``LEGACY_FILES``）。:func:`read_section` は
manifest に節が無ければ旧ファイルを読む。旧ファイルは書き換えない（#3100）。

持ち主は聴取を始める host。読み書きの口はこのモジュールだけで、:func:`update` は読んでから書き戻すので
ほかの節を消さない。書き込みは session ごとのロック（#2893）の内側で行う前提で、同時書き込みは扱わない。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from doggies.domain.shepherd.types import DEFAULT_LANGUAGE, IMPORT_SOURCE_TYPES
from doggies.services.json_store import read_json_dict, write_json_atomic

MANIFEST_NAME = "manifest.json"
#: manifest より前の録音が、節ごとに持っていたファイル（節の名前 → ファイル名）。読むだけで、書かない。
LEGACY_FILES = {"sources": "audio-capture.json"}
_SCHEMA = 1


def _load(session_dir: Path) -> tuple[dict[str, Any], str | None]:
    """manifest の中身と、読めなかった理由（読めたら ``None``）。"""
    path = session_dir / MANIFEST_NAME
    if not path.is_file():
        return {}, "no_manifest"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}, "unreadable"
    return (data, None) if isinstance(data, dict) else ({}, "unreadable")


def read(session_dir: Path) -> dict[str, Any]:
    """manifest の中身。無い・読めない・形が違うときは空。"""
    return _load(session_dir)[0]


def update(session_dir: Path, **sections: Any) -> None:
    """``sections`` を書き足す。ほかの節は残す。途中で落ちても壊れたファイルを残さない。"""
    write_json_atomic(session_dir / MANIFEST_NAME, {**read(session_dir), "schema": _SCHEMA, **sections})


def record_language(session_dir: Path, language: str) -> None:
    """録音を始めるときに会議の言語を残す。

    書けなければ ``OSError`` のまま呼び出し元を止める。残せないまま録音すると、会議後の処理が
    既定の言語で認識し、崩れた文字起こしから議事録を作る（#3095）。
    """
    update(session_dir, language=language)


def record_source_type(session_dir: Path, source_type: str) -> None:
    """会議の種別（``types.SOURCE_*``）を残す（#3202）。議事録には書かない（Issue #92）。"""
    update(session_dir, source_type=source_type)


def record_minutes_id(session_dir: Path, minutes_id: str) -> str | None:
    """この会議の議事録の ID を残す（Issue #92）。残せなかった理由を返す（残せたら ``None``）。

    議事録と session の対応はここだけに持つ。manifest が読めない形で壊れていたら上書きしない（``unreadable``）。
    ほかの節（言語・音源の記録）を消さないため。書き込みの ``OSError`` はそのまま上げる。
    """
    data, reason = _load(session_dir)
    if reason == "unreadable":
        return "unreadable"
    if data.get("minutes_id") != minutes_id:
        write_json_atomic(session_dir / MANIFEST_NAME, {**data, "schema": _SCHEMA, "minutes_id": minutes_id})
    return None


def session_language(session_dir: Path) -> tuple[str, str | None]:
    """session の会議の言語と、記録を使えなかった理由（使えたら ``None``）。

    記録が無い session（古い録音・#3202 より前に取り込んだ音声）は既定の言語。理由は ``no_manifest`` /
    ``unreadable`` / ``no_language`` / ``imported``（取り込みで、言語を選ぶ口が無い）。
    """
    data, reason = _load(session_dir)
    recorded = data.get("language")
    if isinstance(recorded, str) and recorded:
        return recorded, None
    if reason is None and data.get("source_type") in IMPORT_SOURCE_TYPES:
        return DEFAULT_LANGUAGE, "imported"
    return DEFAULT_LANGUAGE, reason or "no_language"


def read_section(session_dir: Path, name: str) -> tuple[dict[str, Any], str | None]:
    """manifest の節 ``name`` と、旧ファイルから読んだときはそのファイル名（manifest から読めたら ``None``）。

    manifest に節が無く、``LEGACY_FILES`` に対応する旧ファイルがあればそれを読む。どちらにも無ければ空。
    """
    section = read(session_dir).get(name)
    if isinstance(section, dict):
        return section, None
    legacy = LEGACY_FILES.get(name)
    if legacy is None or not (session_dir / legacy).is_file():
        return {}, None
    return read_json_dict(session_dir / legacy), legacy
