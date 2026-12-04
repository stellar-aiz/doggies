"""通知に使う表示語彙と送信契約。

消費側は Block / Card と EgressChannel を使い、Slack SDK や Block Kit を扱わない。
Ref は投稿済みメッセージを指す不透明トークン。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol, runtime_checkable

Ref = str


class DeliveryError(RuntimeError):
    """connector が秘密を除いた失敗理由。SDK の例外を consumer へ渡さない。"""


class UnsupportedOperation(DeliveryError):
    """宛先がその操作を扱わない（例: 削除できないサービス）。失敗に数えず warn で記録する（#2495）。"""


@dataclass(frozen=True, slots=True)
class Block:
    """一方向リッチ表示の 1 ブロック。

    - kind="header" : 大見出し（``text``）
    - kind="section": 段落。``label`` があれば太字見出し行、``text`` が本文
    - kind="bullets": 箇条書き（``items`` の各行）
    - kind="table"  : 表。``columns`` が見出し行、``rows`` が各データ行（セル文字列の並び）。
                      ``wrapped_columns`` に列インデックスを渡すと、その列は幅超過時に折り返す
    - kind="context": 補助情報（provider 側で小さめ・控えめに描画）。``text`` が本文
    - kind="container": ``blocks`` をひとまとまりに束ねる入れ子ブロック。``label`` が見出し、
                      ``text`` が副題、``collapsed`` で初期状態を畳む。**入れ子は 1 段まで**
                      （``blocks`` に container を含められない）
    """

    kind: Literal["header", "section", "bullets", "table", "context", "container"]
    text: str = ""
    label: str = ""
    items: tuple[str, ...] = ()
    columns: tuple[str, ...] = ()
    rows: tuple[tuple[str, ...], ...] = ()
    wrapped_columns: tuple[int, ...] = ()
    blocks: tuple["Block", ...] = ()
    collapsed: bool = False


@dataclass(frozen=True, slots=True)
class Card:
    """1 投稿分の一方向リッチ表示（複数 ``Block``）。

    ``fallback`` は provider の通知バナー / モバイルプレビュー用のプレーンテキスト。
    文字列の約束は :class:`EgressChannel` と同じ（通知先向けに加工せずに渡す。#2560）。
    """

    blocks: tuple[Block, ...]
    fallback: str = ""


@runtime_checkable
class EgressChannel(Protocol):
    """通知の投稿・更新・添付に用いる送信契約。

    connector は失敗時に秘密を除いた DeliveryError を送出する。
    soft-fail と複数宛先の継続は host が担い、成功を装って握り潰さない。
    Ref の中身は provider または host の配信実装だけが解釈する。

    文字列（``Card`` の各欄・``fallback``・``post`` / ``announce`` の ``text``・``upload`` の ``comment``）は
    通知先向けに加工せずに渡す。connector は、文字列の中の書式記号から宛先（全員通知・個人へのメンション）や
    表示名を偽ったリンクを作らない（#2560。どう無害化するかは各 connector の README）。太字などの軽い書式が
    効くかは通知先による。意図したメンションが要るときは、本文とは別の欄として約束に足す。
    """

    def post(self, text: str) -> Ref:
        """親メッセージを投稿し ref を返す。"""
        ...

    def announce(self, parent: Ref, text: str) -> Ref:
        """親スレッドに補助メッセージ（小さめ表示）を投稿し、その ref を返す（後で ``delete`` 可能）。"""
        ...

    def delete(self, ref: Ref) -> None:
        """自分が投稿したメッセージを削除する（``post`` / ``say`` / ``announce`` が返した ref）。"""
        ...

    def say(self, parent: Ref, card: Card, *, broadcast: bool = False) -> Ref:
        """親スレッドに Card を投稿する。broadcast=True ならチャンネルにも返信を表示する。"""
        ...

    def post_card(self, card: Card) -> Ref:
        """スレッド外に Card を投稿し、更新や返信に使う Ref を返す。"""
        ...

    def update_card(self, ref: Ref, card: Card) -> str | None:
        """投稿済み Card を差し替える。実行中に判明した情報や終了状態の更新に使う。

        複数宛先を束ねる実装は配信の集計 status を返してよい（単一 connector は ``None``）。
        """
        ...

    def upload(self, file_path: Path, comment: str = "", thread_ts: str = "") -> None:
        """ファイルを添付投稿する。``thread_ts`` 指定時はそのスレッドへ、空なら channel の main へ。"""
        ...
