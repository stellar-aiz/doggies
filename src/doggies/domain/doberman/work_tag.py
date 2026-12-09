"""作業フォルダの、ファイルの一覧から機械で決まる構成（``shape``）と、作業の規則の定数（#3210、Issue #106）。

作業のタグ ``3_Work/<作業>/TAG.md`` の読み書きは共有の ``domain/common/tags.py`` が、整備から見た状態は
``tag.py`` が持つ（Issue #90）。ここに残るのは、タグに書かない機械の値（作成日時・版・最新版・成果物）を、
作業フォルダのファイルの一覧から数える ``shape`` と、ほかの規則が使う定数だけ。版のフォルダ名の形は
``paths.WORK_VERSION``（``work start`` と同じ）。

ファイルを読み書きしない純関数だけを持つ。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

from doggies.paths import WORK_VERSION

#: ルーチンの名前の決まり（半角英数字と ``_``・``-`` の 64 字まで）。プラグインのスキル名
#: （``assets.SKILL_LEAF_RE``）と同じ形。domain は assets を import しないので、同じ正規表現を持つ。
ROUTINE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
#: 振り分けの資料のために作業フォルダを走査するときの、ファイルの件数の上限。
MAX_LISTED_FILES = 200

_DATED = re.compile(r"(\d{8})_(?:(\d{4})_)?")


@dataclass(frozen=True)
class Shape:
    """機械が決める項目。"""

    created_at: str | None
    versions: tuple[str, ...]
    latest: str | None
    outputs: tuple[str, ...]  # ファイル名
    files: int


def shape(name: str, entries: list[tuple[str, int]]) -> Shape:
    paths = sorted(path for path, _ in entries)
    tops = {path.split("/", 1)[0] for path in paths if "/" in path}
    versions = sorted((top for top in tops if WORK_VERSION.fullmatch(top)), key=lambda v: (int(v[1:]), v))
    latest = versions[-1] if versions else None
    outputs: list[str] = []
    if latest:
        inside = [path.removeprefix(f"{latest}/") for path in paths if path.startswith(f"{latest}/")]
        under = [path.removeprefix("outputs/") for path in inside if path.startswith("outputs/")]
        outputs = [path for path in (under if under else inside) if "/" not in path]
    return Shape(
        created_at=started_at(name),
        versions=tuple(versions),
        latest=latest,
        outputs=tuple(outputs),
        files=len(paths),
    )


def started_at(name: str) -> str | None:
    """名前の ``YYYYMMDD_HHMM_`` から作成日時。時刻が無い・読めなければ日付だけ、日付も無ければ ``None``。"""
    if not (match := _DATED.match(name)):
        return None
    try:
        date = datetime.strptime(match[1], "%Y%m%d")
    except ValueError:
        return None
    if match[2]:
        try:
            return datetime.strptime(match[1] + match[2], "%Y%m%d%H%M").isoformat()
        except ValueError:
            pass
    return date.date().isoformat()
