"""メンションの依頼から、渡す先を決める（#177）。決めるのはここの :func:`route` だけ。

今の決め方は 1 つ: 依頼（``request``。connector が渡す、doggies へのメンションより後ろの文）の先頭の ``/名前`` を読む。
名前の大文字・小文字と全角・半角は同じに扱い、取り除いた残りを犬に渡す。名前が無ければ既定の犬に渡す。

応えられる犬の表（:class:`Responder`）は呼ぶ側（``cli.py``）が渡す。ここは犬の名前を持たない。まだ応えられない犬か
知らない名前なら、LLM を使わずに、使える名前を書いた決まった文（:class:`Guide`）を返す。書かれた名前は文に写さない
（URL などを名前に書いて、返信に混ぜられないようにする）。

複数の犬への振り分けや、LLM による振り分けは、:func:`route` と同じ形の別の実装として足す。
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

#: 先頭の ``/名前``。``／`` も受ける。名前の後ろは空白か終わり。
_NAMED = re.compile(r"\s*[/／](\S+)(?:\s+|$)")
#: 名前とみなす形（NFKC と小文字にした後）。``/Users/...`` のようなパスは名前ではないので、既定の犬に渡す。
_NAME = re.compile(r"[a-z][a-z0-9_-]{0,31}\Z")


@dataclass(frozen=True)
class Responder:
    """応えられる犬 1 匹。``argv`` は答えを作るコマンドの先頭（react が案件とメンションの指定を後ろに足す）。"""

    name: str
    argv: tuple[str, ...]


@dataclass(frozen=True)
class Route:
    """``responder`` に渡す。``body`` は依頼から ``/名前`` を取り除いた残り。``named`` は名前で指定されたか。"""

    responder: Responder
    body: str
    named: bool


@dataclass(frozen=True)
class Guide:
    """犬に渡さず、``text`` を返信の下書きにする。``reason`` は ``not_ready``（名前は知っているが、まだ応えられない）か
    ``unknown``（知らない名前）。"""

    reason: str
    text: str


def route(request: str, responders: Mapping[str, Responder], *, default: str, known: Iterable[str]) -> Route | Guide:
    """``request`` の渡す先。``known`` は犬の名前の全部（応えられない犬も含む）。"""
    named = _NAMED.match(request)
    name = unicodedata.normalize("NFKC", named.group(1)).casefold() if named else ""
    if named and _NAME.match(name):
        body = request[named.end() :].strip()
        if name in responders:
            return Route(responders[name], body, named=True)
        return Guide("not_ready" if name in set(known) else "unknown", guide_text(responders, named=True))
    if default in responders:
        return Route(responders[default], request.strip(), named=False)
    return Guide("not_ready", guide_text(responders, named=False))


def guide_text(responders: Mapping[str, Responder], *, named: bool) -> str:
    """使える名前の案内。``named`` は、名前を指定されたか。"""
    if not responders:
        return "いまメンションに応えられる犬がいません。"
    names = "、".join(f"/{name}" for name in sorted(responders))
    lead = "その名前では応えられません。" if named else ""
    return f"{lead}いま応えられるのは {names} です。「/名前 依頼」の形で書いてください。"
