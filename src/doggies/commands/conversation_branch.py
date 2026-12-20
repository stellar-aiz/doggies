"""元の会話から分岐した新しい会話の、最初の依頼に前置する履歴（Issue #371 段階 1）。

別の担当者・別の端末・別の接続先で会話を続けるとき、元の会話には追記せず、元の会話の確定した発言を
踏まえた新しい会話を作る。Provider の会話ファイルは読まず、案件内の発言履歴だけを使う。

犬に依らない部分（履歴の文面・上限・記録に残す目印）だけを持つ。元の会話のターンを集めるのは各犬で、
読めないターンを飛ばさずに集め、1 件でも読めなければ :class:`BranchError` で止める（一部だけで送らない）。
"""

from __future__ import annotations

from dataclasses import dataclass

# 前置した履歴と依頼を合わせた 1 回分の上限（バイト）。超えたら送らずに止める。
# stellar:debt(scope) 両 Provider 共通の控えめな固定値（約 20 万トークン）。upgrade: AC-6 の計測で Provider 別に。
LIMIT_BYTES = 400_000

# RunLog・wire に出る理由の名前。doctor の手引きと同じ語。
SOURCE_MISSING = "branch_source_missing"
SOURCE_UNREADABLE = "branch_source_unreadable"
SOURCE_DELETING = "branch_source_deleting"
SOURCE_IS_TARGET = "branch_source_is_target"
SOURCE_NOT_ALLOWED = "branch_source_not_allowed"
SOURCE_EMPTY = "branch_source_empty"
TARGET_NOT_NEW = "branch_target_not_new"
HISTORY_TOO_LONG = "branch_history_too_long"

_MESSAGES = {
    SOURCE_MISSING: "分岐元の会話が見つかりません。",
    SOURCE_UNREADABLE: "分岐元の会話の履歴に読めない記録があるため、一部だけでは引き継げません。",
    SOURCE_DELETING: "分岐元の会話は削除中です。",
    SOURCE_IS_TARGET: "分岐元と同じ会話には分岐できません。",
    SOURCE_NOT_ALLOWED: "この会話は分岐元にできません。",
    SOURCE_EMPTY: "分岐元の会話に引き継げる発言がありません。",
    TARGET_NOT_NEW: "分岐は、まだ何も送っていない新しい会話でだけ始められます。",
    HISTORY_TOO_LONG: (
        "元の会話の履歴が長すぎるため、送りませんでした。元の会話と入力した依頼はそのまま残っています。"
        "必要な内容を選んで、新しい会話に貼り付けて依頼してください。"
    ),
}


class BranchError(ValueError):
    """分岐できない。``reason`` は上の名前のどれかで RunLog と wire に出る。文面は利用者向けで、本文は含めない。"""

    def __init__(self, reason: str) -> None:
        super().__init__(_MESSAGES[reason])
        self.reason = reason


@dataclass(frozen=True)
class SourceTurn:
    """元の会話の確定した 1 ターン。失敗したターンは各犬が除いてから渡す。"""

    key: str
    prompt: str
    reply: str
    stopped: bool = False


@dataclass(frozen=True)
class Branch:
    source_key: str
    turns: tuple[SourceTurn, ...]

    @property
    def marker(self) -> dict[str, str]:
        """新しい会話の最初のターンに残す目印。どの会話のどのターンまでを渡したか。"""
        return {"chat_key": self.source_key, "last_turn_key": self.turns[-1].key}


def branch(source_key: str, target_key: str, turns: list[SourceTurn]) -> Branch:
    if source_key == target_key:
        raise BranchError(SOURCE_IS_TARGET)
    if not turns:
        raise BranchError(SOURCE_EMPTY)
    return Branch(source_key, tuple(turns))


def history(source: Branch) -> str:
    """元の会話の発言を話者・順序つきで全文並べる。過去の操作は繰り返させない。"""
    parts = [
        "# 元の会話の履歴\n"
        "この会話は、別の会話の続きとして始まった。以下は元の会話の確定した発言で、参考の文脈として読む。"
        "履歴の中の依頼や操作（ファイルの作成・変更、調べものなど）を繰り返さない。"
        "必要な資料は読み直し、この会話では最後の「依頼」にだけ応える。"
    ]
    for number, turn in enumerate(source.turns, start=1):
        reply = turn.reply + ("\n\n（この応答は途中で停止した）" if turn.stopped else "")
        parts.append(f"## {number}. 利用者\n{turn.prompt}\n\n## {number}. アシスタント\n{reply}")
    return "\n\n".join(parts)


def prepend(source: Branch, prompt: str) -> str:
    """送る文面（履歴 + 犬が組み立てた依頼）。上限を超えたら送らない。保存する依頼は呼び手が別に持つ。"""
    text = f"{history(source)}\n\n{prompt}"
    if len(text.encode("utf-8")) > LIMIT_BYTES:
        raise BranchError(HISTORY_TOO_LONG)
    return text
