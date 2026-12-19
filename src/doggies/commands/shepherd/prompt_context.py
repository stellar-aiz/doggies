"""post-meeting prompt へ host が決定論的に注入する project 文脈の収集（shepherd）。

agent に「プロジェクト配下を読んで来い」と指示する方式は当てにならない（#1383 の実測:
minutes turn の tool 呼び出しは skill 読み込みの 1 回のみで、`1_Communication/Minutes/` を
一度も列挙しなかった）。読ませたい文脈は host がファイルシステムから集めて prompt に
埋め込む、という分担をここに閉じる。読み込み範囲は常に ``project_dir`` 配下に限定する（#869）。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from doggies.domain.common.index import index_path, index_rows
from doggies.domain.common.object_types import ObjectType
from doggies.domain.shepherd.chat_minutes import chat_minutes_files
from doggies.domain.shepherd.minutes import iter_minutes, object_types
from doggies.paths import is_link
from doggies.services.project_memory import discovery
from doggies.services.runlog import current_runlog

# 実プロジェクトは ``Charter.md`` / ``Stakeholders.md`` と大文字始まりなので大小両対応する
# （husky と同型。犬スコープを尊重し shepherd に閉じて複製）。team.md は名簿から取り込んだ、こちら側の人物（#3621）。
_CHARTER_GLOBS = ("[Cc]harter.md", "[Ss]takeholder*", "[Tt]eam.md")

_RECENT_MINUTES_LIMIT = 10
# 議事録名の日付（＋時刻）prefix。``YYYYMMDD_HHMM_``（#1873）と、移行前の ``YYYYMMDD_``
# が混在しうるので両方を落として slug だけを残す。
_MINUTES_DATE_PREFIX_RE = re.compile(r"^\d{8}(_\d{4})?_")

#: 話題を集める目次（``.doggies/index/{型}/ALL_INDEX.md``。作るのは Doberman）。型の名前は型の定義の型の名前。
_TOPIC_INDEX_TYPES = ("minutes", "work", "data")
#: LLM に渡す既存の話題の上限。目次の並び（議事録・作業は新しい順）の先頭から取る。
_TOPICS_LIMIT = 100


def read_charter_context(project_dir: Path, *, memory: bool = True) -> str:
    """``0_KeyContext/`` の charter / stakeholder / team テキストを連結して返す（無ければ ""）。

    post-meeting minutes へ host が決定論的に注入する背景資料（#1279）。読み込みは
    ``project_dir / "0_KeyContext"`` 配下に限定する（#869）。``memory=False`` は共有メモリの案内を付けない
    （検索の道具を持たない stage 用。#161）。
    """
    key_context_dir = project_dir / "0_KeyContext"
    parts: list[str] = []
    for pattern in _CHARTER_GLOBS:
        for f in sorted(key_context_dir.glob(pattern)):
            if f.is_file():
                try:
                    parts.append(f"### {f.name}\n{f.read_text(encoding='utf-8')}")
                except OSError:
                    continue
    if memory and (guide := discovery(project_dir)):
        parts.append(guide)
    return "\n\n".join(parts)


def chat_minutes_to_exclude(project_dir: Path) -> set[Path]:
    """会議だけを想定した読み手が外す、チャットから作った議事録（#161）。

    状態を開けなければ何も外さずに続け、記録に残す（会議の議事録や lead を、チャットの側の都合で止めない）。
    """
    try:
        return chat_minutes_files(project_dir)
    except OSError as exc:
        if (runlog := current_runlog()) is not None:
            runlog.event_sync("chat_minutes_not_excluded", level="warn", error_type=type(exc).__name__)
        return set()


def recent_minutes_titles(project_dir: Path, limit: int = _RECENT_MINUTES_LIMIT) -> list[str]:
    """``1_Communication/Minutes/`` の既存議事録の H1 タイトル相当を日付降順で最大 ``limit`` 件返す（#1383）。

    命名規約 ``YYYYMMDD_HHMM_{slug}.md`` により名前降順 == 日付降順。post-meeting minutes へ
    「既存の命名規則の手本」として host が注入する。全件ではなく直近だけ渡すのは、規則の
    推定に必要なのは最新の運用であり、件数に比例してトークンを消費させないため。

    日付・時刻 prefix と拡張子は落として slug だけ返す。ファイル名のまま渡すと agent が
    日付ごと模倣して H1 に日付を書き、保存時の prefix と衝突して二重日付になる（実測で確認）。
    時刻についても同じことが起きるため、``HHMM_`` も手本に残さない（#1873）。

    チャットから作った議事録は名前を機械が決めるので、会議の手本にしない（#161）。
    """
    minutes_dir = project_dir / "1_Communication" / "Minutes"
    if not minutes_dir.is_dir():
        return []
    chat = chat_minutes_to_exclude(project_dir)
    names = sorted((f.name for f in iter_minutes(project_dir) if f.is_file() and f not in chat), reverse=True)
    return [_MINUTES_DATE_PREFIX_RE.sub("", Path(name).stem) for name in names[:limit]]


def _read_index(project_dir: Path, object_type: ObjectType) -> tuple[str | None, str]:
    """目次の本文と、読めたか（``read`` / ``absent`` / ``linked`` / ``unreadable``）。"""
    path = project_dir / index_path(object_type)
    if any(is_link(part) for part in (path.parent.parent.parent, path.parent.parent, path.parent, path)):
        return None, "linked"
    if not path.is_file():
        return None, "absent"
    try:
        return path.read_text(encoding="utf-8", errors="replace"), "read"
    except OSError:
        return None, "unreadable"


def existing_topics(project_dir: Path, limit: int = _TOPICS_LIMIT) -> tuple[list[str], dict[str, Any]]:
    """議事録・作業・データの目次から、案件ですでに使われている話題を集める（Issue #92）。RunLog 用の内訳も返す。

    Doberman のコードは import せず、目次のファイルを共有の ``domain/common/index.py``（``index_path``・
    ``index_rows``）で読む。目次の 1 行は Object 1 件の JSON（``- {"id": …, "path": …, "topics": [...]}``）で、
    型の定義に合う行の ``topics`` を拾う（値の無い Property は行に無い）。リンク先の Object は読まない。重複は除き、
    目次の順（議事録・作業・データの順、各目次の中は行の順）に ``limit`` 件まで集めたら止める（内訳の
    ``truncated``。残りの目次は ``sources`` に載らない）。
    目次が無い・読めない・リンクなら飛ばす（議事録は作る）。内訳の ``sources`` は型ごとの
    ``read`` / ``absent`` / ``linked`` / ``unreadable`` / ``no_topics_property``（型の定義に ``topics`` が無い）。
    ``skipped_rows`` は読んだ目次ごとの、形か値が合わず使わなかった行の数（``index_rows`` の 2 つ目）。
    値（話題の名前）は内訳に入れない。
    """
    types = object_types()
    topics: dict[str, None] = {}  # 順序つきの重複なし
    sources: dict[str, str] = {}
    skipped_rows: dict[str, int] = {}

    def report(truncated: bool) -> dict[str, Any]:
        return {"count": len(topics), "truncated": truncated, "sources": sources, "skipped_rows": skipped_rows}

    for type_name in _TOPIC_INDEX_TYPES:
        object_type = types.get(type_name)
        if object_type is None or object_type.property("topics") is None:
            sources[type_name] = "no_topics_property"
            continue
        text, sources[type_name] = _read_index(project_dir, object_type)
        if text is None:
            continue
        rows, skipped_rows[type_name] = index_rows(text, types, type_name)
        for _path, values in rows:
            for name in values.get("topics") or ():
                if name in topics:
                    continue
                if len(topics) >= limit:
                    return list(topics), report(True)
                topics[name] = None
    return list(topics), report(False)
