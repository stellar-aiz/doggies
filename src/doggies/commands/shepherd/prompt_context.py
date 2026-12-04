"""post-meeting prompt へ host が決定論的に注入する project 文脈の収集（shepherd）。

agent に「プロジェクト配下を読んで来い」と指示する方式は当てにならない（#1383 の実測:
minutes turn の tool 呼び出しは skill 読み込みの 1 回のみで、`1_Communication/Minutes/` を
一度も列挙しなかった）。読ませたい文脈は host がファイルシステムから集めて prompt に
埋め込む、という分担をここに閉じる。読み込み範囲は常に ``project_dir`` 配下に限定する（#869）。
"""

from __future__ import annotations

import re
from pathlib import Path

from doggies.services.project_memory import discovery
from doggies.domain.shepherd.minutes import iter_minutes

# 実プロジェクトは ``Charter.md`` / ``Stakeholders.md`` と大文字始まりなので大小両対応する
# （husky と同型。犬スコープを尊重し shepherd に閉じて複製）。team.md は名簿から取り込んだ、こちら側の人物（#3621）。
_CHARTER_GLOBS = ("[Cc]harter.md", "[Ss]takeholder*", "[Tt]eam.md")

_RECENT_MINUTES_LIMIT = 10
# 議事録名の日付（＋時刻）prefix。``YYYYMMDD_HHMM_``（#1873）と、移行前の ``YYYYMMDD_``
# が混在しうるので両方を落として slug だけを残す。
_MINUTES_DATE_PREFIX_RE = re.compile(r"^\d{8}(_\d{4})?_")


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
