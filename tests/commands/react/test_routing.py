"""依頼から渡す先を決める（``commands/react/routing``。#177 の AC-12・AC-13）。"""

from __future__ import annotations

import pytest

from doggies.commands.react.outgoing import rejection
from doggies.commands.react.routing import Guide, Responder, Route, route

SHEPHERD = Responder("shepherd", ("doggies", "shepherd", "answer-mention"))
HELPER = Responder("helper", ("python", "helper.py"))
KNOWN = ("shepherd", "husky", "doberman")


def _route(request: str, responders: dict[str, Responder] | None = None) -> Route | Guide:
    return route(request, {"shepherd": SHEPHERD} if responders is None else responders, default="shepherd", known=KNOWN)


@pytest.mark.parametrize(
    "request_text,body,named",
    [
        ("/shepherd 初稿の期限は？", "初稿の期限は？", True),
        ("  /Shepherd\n初稿の期限は？", "初稿の期限は？", True),
        ("／ＳＨＥＰＨＥＲＤ　初稿の期限は？", "初稿の期限は？", True),  # 全角
        ("/shepherd", "", True),
        ("初稿の期限は？", "初稿の期限は？", False),
        ("", "", False),
        ("/Users/hanako/資料 はどこ？", "/Users/hanako/資料 はどこ？", False),  # パスは名前ではない
        ("期限は /shepherd に聞いて", "期限は /shepherd に聞いて", False),  # 先頭だけ
    ],
)
def test_named_and_unnamed_requests_go_to_shepherd(request_text: str, body: str, named: bool) -> None:
    """AC-12"""
    decided = _route(request_text)
    assert decided == Route(SHEPHERD, body, named=named)


@pytest.mark.parametrize(
    "request_text,reason",
    [("/husky 資料を作って", "not_ready"), ("/Doberman 見直して", "not_ready"), ("/poodle こんにちは", "unknown")],
)
def test_dogs_that_cannot_answer_get_a_guide(request_text: str, reason: str) -> None:
    """AC-13: LLM を呼ばず、使える名前の案内になる"""
    decided = _route(request_text)
    assert isinstance(decided, Guide) and decided.reason == reason
    assert "/shepherd" in decided.text and rejection(decided.text, limit=1000) is None


def test_the_written_name_is_not_copied_into_the_guide() -> None:
    decided = _route("/hanakoprivate 開いて")
    assert isinstance(decided, Guide) and "hanakoprivate" not in decided.text
    # 名前の形でない物は名前とみなさず、依頼のまま既定の犬に渡す（答えは検査を通る）
    assert _route("/evil.example.com 開いて") == Route(SHEPHERD, "/evil.example.com 開いて", named=False)


def test_a_second_responder_is_reached_by_name_without_changing_the_rest() -> None:
    """AC-14 の振り分け: 表に 1 行足すだけ"""
    responders = {"shepherd": SHEPHERD, "helper": HELPER}
    assert _route("/helper 手伝って", responders) == Route(HELPER, "手伝って", named=True)
    assert _route("手伝って", responders) == Route(SHEPHERD, "手伝って", named=False)


def test_without_any_responder_every_request_gets_a_guide() -> None:
    decided = _route("期限は？", {})
    assert isinstance(decided, Guide) and decided.reason == "not_ready"
    assert rejection(decided.text, limit=1000) is None
