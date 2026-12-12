"""Shepherd が LLM backend に投げるプロンプト文字列。

`services/claude.py` の `listen` / `pre_meeting` / `post_meeting` から
プロンプト文字列部分だけをここに切り出した。backend 呼び出しの副作用は
`AgentGateway` の具体実装側に残す。

instruction 本体は ``_prompts/`` 配下の ``.md`` テンプレートに外出ししており、
本モジュールは ``importlib.resources`` でテンプレートを読み込み、
``str.format`` で値を埋め込んで返す loader として動作する。テンプレート内の
``{`` リテラルは ``{{`` / ``}}`` で escape すること（``str.format`` の規則）。
"""

from __future__ import annotations

from collections.abc import Sequence
from importlib import resources

from doggies.domain.shepherd.minutes import minutes_type


def _load(name: str) -> str:
    """``_prompts/{name}`` を読み、末尾改行を剥がして返す。"""
    text = resources.files("doggies.domain.shepherd").joinpath(f"_prompts/{name}").read_text(encoding="utf-8")
    return text.rstrip("\n")


def chat_prompt(question: str) -> str:
    """利用者の質問を専用チャットへ渡す。準備結果と録音は入力に含めない。"""
    return _load("backyard-chat/chat.md").format(question=question)


def pre_meeting_prompt() -> str:
    """会議開始時にプロジェクトコンテキストを読み込ませるプロンプト。"""
    return _load("pre-meeting/base.md")


def pre_meeting_repair_prompt(invalid_response: str) -> str:
    """pre-meeting の応答が schema 非準拠だったとき、同一 backend に JSON のみで出力し直させる (#906)。

    重い pre_meeting turn が読み込んだ文脈は persistent backend のセッション内に残っているため、
    資料を読み直させず「いま手元の理解だけで JSON のみ」を強制する。直前の無効応答を差し戻し、
    placeholder（"資料取得中です" 等）/ malformed JSON 双方を 1 回の repair turn で回収する。
    """
    return _load("pre-meeting/repair.md").format(invalid_response=invalid_response)


_CHARTER_ABSENT_MARKER = "(背景資料なし — トランスクリプトのみで作成)"
_MINUTES_ABSENT_MARKER = "(既存議事録なし — スキルのデフォルト規則で命名する)"
_TOPICS_ABSENT_MARKER = "(既存の話題なし — 新しい名前を付ける)"


def _topic_limits() -> dict[str, int | None]:
    """話題の件数と字数の上限（型の定義の値。Issue #92）。"""
    topics = minutes_type().property("topics")
    if topics is None:
        raise ValueError("型の定義の議事録の型に topics がありません")
    return {"topics_max": topics.max_items, "topics_max_chars": topics.max_chars}


def post_meeting_minutes_prompt(
    full_transcript: str,
    charter_context: str = "",
    existing_minutes_filenames: Sequence[str] = (),
    existing_topics: Sequence[str] = (),
) -> str:
    """会議終了後に議事録 Markdown を生成させるプロンプト（minutes ステージ）。

    本プロンプトは議事録 Markdown の生成だけを指示する。

    ``charter_context`` は host が ``0_KeyContext/`` から読んで渡す背景資料（#1279）。空なら欠損
    marker に差し替える。使い方の不変則は stage 行動原則が正典（user prompt に重複させない）。

    ``existing_minutes_filenames`` は host が ``1_Communication/Minutes/`` から読んで渡す既存議事録の
    ファイル名（日付降順）。agent が自発的にディレクトリを列挙しないため（#1383 の実測: minutes
    turn の tool 呼び出しは skill 読み込みのみ）、命名規則の手本を host が決定論的に注入する。

    ``existing_topics`` は host が議事録・作業・データの目次から集めた、案件ですでに使われている話題（Issue #92）。
    当たる話題は同じ名前で返させ、目次の話題の名前をそろえる。件数と字数の上限は型の定義から埋める。

    agent は議事録 Markdown 全文を**応答本文として返す**（ファイルには書かない）。保存先の
    解決と書き込みは呼び出し側（``session._write_minutes_md``）が決定論的に行うため、応答は
    Slack 装飾を含まないクリーンな Markdown でなければならない（#805）。
    """
    listed = "\n".join(f"- {name}" for name in existing_minutes_filenames)
    return _load("post-meeting/base.md").format(
        full_transcript=full_transcript,
        charter_context=charter_context or _CHARTER_ABSENT_MARKER,
        existing_minutes=listed or _MINUTES_ABSENT_MARKER,
        existing_topics="\n".join(f"- {topic}" for topic in existing_topics) or _TOPICS_ABSENT_MARKER,
        **_topic_limits(),
    )


def chat_minutes_prompt(
    date: str, conversation: str, charter_context: str = "", existing_topics: Sequence[str] = ()
) -> str:
    """チャットの 1 日分の会話から議事録の本文を書かせるプロンプト（#161）。書き方は stage の宣言が正本。"""
    return _load("chat-minutes/base.md").format(
        date=date,
        conversation=conversation,
        charter_context=charter_context or _CHARTER_ABSENT_MARKER,
        existing_topics="\n".join(f"- {topic}" for topic in existing_topics) or _TOPICS_ABSENT_MARKER,
        **_topic_limits(),
    )


def chat_minutes_repair_prompt(reason: str, nothing: str) -> str:
    """議事録にできない応答だったとき、同一 session 内で 1 回だけ出力し直させる（#161）。"""
    return _load("chat-minutes/repair.md").format(reason=reason, nothing=nothing)


def meeting_diagram_prompt(minutes: str, minutes_name: str) -> str:
    """書き終えた議事録から会議の図解 HTML を作らせるプロンプト（#2540）。

    入力は議事録だけで、transcript は渡さない（議事録の「事実のみ」をそのまま引き継ぐ）。
    ``minutes_name`` は図解のフッタに出典として書かせるファイル名。agent は HTML 全文を応答本文で
    返し、検査と保存は呼び出し側（``meeting_diagram.save_meeting_diagram``）が決定論で行う。
    """
    return _load("meeting-diagram/base.md").format(minutes=minutes, minutes_name=minutes_name)


def post_meeting_minutes_repair_prompt() -> str:
    """minutes の応答本文が空だったとき、同一 session 内で出力し直させる（#1218）。

    pre-meeting の repair（#906）と同型。adapter が one-shot session を閉じる前に投入するため、
    transcript も meeting-minutes skill の文脈も session に残っている（再送しない）。#1218 の
    実障害（thinking のみで応答本文ゼロ）を「応答本文として出力し切る」ことだけ強制して回収する。
    """
    return _load("post-meeting/repair.md").format(**_topic_limits())
