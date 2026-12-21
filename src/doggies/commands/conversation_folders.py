"""プロジェクトの会話と、その会話用フォルダ（#3364）。犬に依らない置き場とロックの事実だけを持つ。

会話のたびに、檻は会話ごとの一時フォルダ（会話用フォルダ、``confinement.conversation_session_tmp``）を使い、
次のターンのために残す。会話の終わりを doggies は知らないので、片付ける側（容量の整理）は「そのプロジェクトに
発言の履歴が残っている会話」から会話用フォルダを引く。フォルダ名からプロジェクトを逆算しない。

犬の名前を持たない ``commands/`` 直下に置くのは、片付ける犬がほかの犬の置き場を名前で知らないため（#3336）。
種別ごとの事実（識別子の接頭辞）はデータで持ち、
犬のコードは import しない。識別子は、両犬の会話を始める側と消す側もここの ``conversation_id`` で組む（Issue #388）。
一致は ``tests/commands/test_conversation_folders.py`` の契約テストで固定する。

- 最後に使った日時: 片付ける側は、会話一覧と同じ 1 行（``saved_conversations.summary``）の最後の発言の日時で
  数える（Issue #412）。ここでは会話を読まない。フォルダ・ファイルの更新日時は使わない（同期後はあてにならない）
- パスの形: 識別子に入るプロジェクトのパスは、会話を始めた経路で形が違う（Windows の desktop は拡張長の形）。
  同じ会話でも形ごとに会話用フォルダが別になるので、片付ける側は ``project_forms`` の全部の形で引く
- 消すと、Provider が覚えている会話の続き（再開データ）も消える。発言履歴は残り、続けるにはその会話から
  新しく始める（分岐。Issue #387）。自動では作り直さない
"""

from __future__ import annotations

import os
from pathlib import Path
from uuid import uuid4

from doggies.services import confinement

# 識別子に入るプロジェクトのパスの形（``project_forms``）。
PLAIN = "plain"
EXTENDED = "extended"
_EXTENDED = "\\\\?\\"
_EXTENDED_UNC = "\\\\?\\UNC\\"


# 会話の種別ごとの、会話用フォルダを引く識別子の接頭辞。変えると既存の会話の再開状態を見失うので、
# `husky-session`・`doberman-session` のまま残す（#3461）。
# 種別の名前は ``session_lock`` の会話の種別と同じ。会話を持つ犬を足したら 1 行足す。
_PREFIXES = {"husky": "husky-session", "doberman": "doberman-session"}

# 案件の反復調査を判定する依頼の記録（会話ごとの履歴）を持つ会話の種別。参照側は犬の名前や配置を持たない。
RESEARCH_DOG = "husky"


def kinds() -> tuple[str, ...]:
    return tuple(_PREFIXES)


def conversation_id(kind: str, project: Path, key: str) -> str:
    """会話用フォルダを引く識別子。``project`` は ``Path.resolve()`` 済みのもの（会話を始める側と同じ）。"""
    return f"{_PREFIXES[kind]}::{project}::{key}"


def project_forms(project: Path) -> dict[str, Path]:
    """会話を始めた側が識別子に入れうる、プロジェクトのパスの形（``PLAIN`` / ``EXTENDED``）。

    会話を始める側は ``Path(dir).resolve()`` をそのまま識別子に入れ、``resolve`` は拡張長の接頭辞（``\\\\?\\``）を
    保つ。Windows の desktop は ``std::fs::canonicalize`` した接頭辞つきのパスを渡し、CLI は普通のパスを渡すので、
    同じ会話でも起動した経路で会話用フォルダが別になる。片付ける側は両方の形で引く（Windows 以外は 1 つ）。
    """
    if os.name != "nt":
        return {PLAIN: project}
    text = str(project)
    if text.startswith(_EXTENDED_UNC):
        text = "\\\\" + text[len(_EXTENDED_UNC) :]
    elif text.startswith(_EXTENDED):
        text = text[len(_EXTENDED) :]
    # 拡張長の形は desktop が渡す綴りを組み立てたもの（識別子の値）。開くための ``paths.long_path`` は使わない。
    extended = _EXTENDED_UNC + text[2:] if text.startswith("\\\\") else _EXTENDED + text
    return {PLAIN: Path(text), EXTENDED: Path(extended)}


def conversation_folder(kind: str, project: Path, key: str, form: str = PLAIN) -> Path | None:
    """その会話の、``form`` の形のパスで始めたときの会話用フォルダ。会話用フォルダを持たない enforcement は ``None``。

    ``confinement.conversation_session_tmp`` は無ければ作る。作られたかどうかは ``folders_parent`` の中身と
    比べて呼び出し側が判断する。
    """
    return confinement.conversation_session_tmp(conversation_id(kind, project_forms(project)[form], key))


def folders_parent() -> Path | None:
    """会話用フォルダが並ぶフォルダ。会話用フォルダを持たない enforcement は ``None``。

    置き場は enforcement ごとに違うので、使い捨ての識別子で 1 つ引いて親を得る。引いたフォルダは
    この呼び出しが作ったもの（識別子が毎回新しい）なので、空のまま消す。
    """
    probe = confinement.conversation_session_tmp(f"conversation-folders-probe::{uuid4().hex}")
    if probe is None:
        return None
    probe.rmdir()
    return probe.parent
