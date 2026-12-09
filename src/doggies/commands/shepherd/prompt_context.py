"""post-meeting prompt へ host が決定論的に注入する project 文脈の収集（shepherd）。

agent に「プロジェクト配下を読んで来い」と指示する方式は当てにならない（#1383 の実測:
minutes turn の tool 呼び出しは skill 読み込みの 1 回のみで、`1_Communication/Minutes/` を
一度も列挙しなかった）。読ませたい文脈は host がファイルシステムから集めて prompt に
埋め込む、という分担をここに閉じる。読み込み範囲は常に ``project_dir`` 配下に限定する（#869）。
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from doggies.domain.common.tags import Field, generic_declaration
from doggies.domain.shepherd.minutes import iter_minutes
from doggies.paths import is_link
from doggies.services.project_memory import discovery

# 実プロジェクトは ``Charter.md`` / ``Stakeholders.md`` と大文字始まりなので大小両対応する
# （husky と同型。犬スコープを尊重し shepherd に閉じて複製）。team.md は名簿から取り込んだ、こちら側の人物（#3621）。
_CHARTER_GLOBS = ("[Cc]harter.md", "[Ss]takeholder*", "[Tt]eam.md")

_RECENT_MINUTES_LIMIT = 10
# 議事録名の日付（＋時刻）prefix。``YYYYMMDD_HHMM_``（#1873）と、移行前の ``YYYYMMDD_``
# が混在しうるので両方を落として slug だけを残す。
_MINUTES_DATE_PREFIX_RE = re.compile(r"^\d{8}(_\d{4})?_")

#: 話題を集める目次（``.doggies/index/{型}/ALL_INDEX.md``。作るのは Doberman）。型の名前は共有の宣言の型の名前。
_TOPIC_INDEX_TYPES = ("minutes", "work", "data")
#: LLM に渡す既存の話題の上限。目次の並び（議事録・作業は新しい順）の先頭から取る。
_TOPICS_LIMIT = 100


def read_charter_context(project_dir: Path) -> str:
    """``0_KeyContext/`` の charter / stakeholder / team テキストを連結して返す（無ければ ""）。

    post-meeting minutes へ host が決定論的に注入する背景資料（#1279）。読み込みは
    ``project_dir / "0_KeyContext"`` 配下に限定する（#869）。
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
    memory = discovery(project_dir)
    if memory:
        parts.append(memory)
    return "\n\n".join(parts)


def recent_minutes_titles(project_dir: Path, limit: int = _RECENT_MINUTES_LIMIT) -> list[str]:
    """``1_Communication/Minutes/`` の既存議事録の H1 タイトル相当を日付降順で最大 ``limit`` 件返す（#1383）。

    命名規約 ``YYYYMMDD_HHMM_{slug}.md`` により名前降順 == 日付降順。post-meeting minutes へ
    「既存の命名規則の手本」として host が注入する。全件ではなく直近だけ渡すのは、規則の
    推定に必要なのは最新の運用であり、件数に比例してトークンを消費させないため。

    日付・時刻 prefix と拡張子は落として slug だけ返す。ファイル名のまま渡すと agent が
    日付ごと模倣して H1 に日付を書き、保存時の prefix と衝突して二重日付になる（実測で確認）。
    時刻についても同じことが起きるため、``HHMM_`` も手本に残さない（#1873）。
    """
    minutes_dir = project_dir / "1_Communication" / "Minutes"
    if not minutes_dir.is_dir():
        return []
    names = sorted((f.name for f in iter_minutes(project_dir) if f.is_file()), reverse=True)
    return [_MINUTES_DATE_PREFIX_RE.sub("", Path(name).stem) for name in names[:limit]]


def _read_index(project_dir: Path, type_name: str) -> tuple[str | None, str]:
    """目次の本文と、読めたか（``read`` / ``absent`` / ``linked`` / ``unreadable``）。"""
    path = project_dir / ".doggies" / "index" / type_name / "ALL_INDEX.md"
    if any(is_link(part) for part in (path.parent.parent.parent, path.parent.parent, path.parent, path)):
        return None, "linked"
    if not path.is_file():
        return None, "absent"
    try:
        return path.read_text(encoding="utf-8", errors="replace"), "read"
    except OSError:
        return None, "unreadable"


def _topics_in(text: str, field: Field) -> Iterator[str]:
    """目次の行の、前置きが ``{表示名}: `` の列の値を ``、`` で分けて返す。上限の字数を超える名前は返さない。"""
    prefix = f"{field.label}: "
    for line in text.splitlines():
        if not line.startswith("- "):
            continue
        for cell in line.split(" | ")[1:]:
            if cell.startswith(prefix):
                for name in (part.strip() for part in cell[len(prefix) :].split("、")):
                    if name and (field.max_chars is None or len(name) <= field.max_chars):
                        yield name


def existing_topics(project_dir: Path, limit: int = _TOPICS_LIMIT) -> tuple[list[str], dict[str, Any]]:
    """議事録・作業・データの目次から、案件ですでに使われている話題を集める（Issue #92）。RunLog 用の内訳も返す。

    Doberman のコードは import せず、目次のファイルだけを読む。読む行の形（Issue #90 の目次の前提）:
    ``- <場所> | <列> | <列> | …``。列のうち、前置きが共有の宣言の ``topics`` の表示名と ``: `` のもの
    （``話題: 価格改定、物流``）を拾い、``、`` で分ける。値の無い項目は列ごと書かない。上限の字数を超える名前は
    話題ではないとみなして拾わない。重複は除き、目次の順（議事録・作業・データの順）に ``limit`` 件まで集めたら止める
    （内訳の ``truncated``。残りの目次は ``sources`` に載らない）。
    目次が無い・読めない・リンクなら飛ばす（議事録は作る）。内訳の ``sources`` は型ごとの
    ``read`` / ``absent`` / ``linked`` / ``unreadable``。値（話題の名前）は内訳に入れない。
    """
    declaration = generic_declaration()
    topics: dict[str, None] = {}  # 順序つきの重複なし
    sources: dict[str, str] = {}
    for type_name in _TOPIC_INDEX_TYPES:
        tag_type = declaration.type(type_name)
        field = tag_type.field("topics") if tag_type is not None else None
        if field is None:
            sources[type_name] = "no_topics_field"
            continue
        text, sources[type_name] = _read_index(project_dir, type_name)
        for name in _topics_in(text or "", field):
            if len(topics) >= limit:
                return list(topics), {"count": len(topics), "truncated": True, "sources": sources}
            topics[name] = None
    return list(topics), {"count": len(topics), "truncated": False, "sources": sources}
