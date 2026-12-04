"""behavior/support/webdriver.py: W3C WebDriver の最小の呼び出し（#3454）。窓口は偽物に差し替える。"""

from __future__ import annotations

import base64

import pytest

from behavior.support import webdriver
from behavior.support.webdriver import ELEMENT_KEY, Session, WebDriverError


class FakeDriver:
    """呼ばれた (method, path, body) を記録し、決めておいた応答を返す。"""

    def __init__(self, responses: dict[tuple[str, str], dict]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, str, dict | None]] = []

    def __call__(self, method: str, path: str, body: dict | None) -> dict:
        self.calls.append((method, path, body))
        return self.responses.get((method, path), {"value": None})


def test_session_start_find_click_and_close():
    fake = FakeDriver(
        {
            ("POST", "/session"): {"value": {"sessionId": "s1", "capabilities": {}}},
            ("POST", "/session/s1/elements"): {"value": [{ELEMENT_KEY: "e1"}, {ELEMENT_KEY: "e2"}]},
        }
    )
    session = Session.start(fake)
    assert session.id == "s1"
    assert session.find_all("//button") == ["e1", "e2"]
    session.click("e1")
    session.close()
    assert fake.calls[1] == ("POST", "/session/s1/elements", {"using": "xpath", "value": "//button"})
    assert fake.calls[2] == ("POST", "/session/s1/element/e1/click", {})
    assert fake.calls[3] == ("DELETE", "/session/s1", None)


def test_find_all_returns_empty_when_nothing_matches():
    session = Session(FakeDriver({("POST", "/session/s1/elements"): {"value": []}}), "s1")
    assert session.find_all("//nothing") == []


def test_error_response_raises_with_w3c_error_and_message():
    fake = FakeDriver(
        {
            ("GET", "/session/s1/element/e9/attribute/data-active"): {
                "value": {"error": "no such element", "message": "e9"}
            }
        }
    )
    with pytest.raises(WebDriverError, match="no such element: e9"):
        Session(fake, "s1").attribute("e9", "data-active")


def test_screenshot_writes_png(tmp_path):
    png = b"\x89PNG\r\n\x1a\n"
    fake = FakeDriver({("GET", "/session/s1/screenshot"): {"value": base64.b64encode(png).decode()}})
    path = Session(fake, "s1").screenshot(tmp_path / "screen.png")
    assert path.read_bytes() == png


def test_execute_passes_script_and_args():
    fake = FakeDriver({("POST", "/session/s1/execute/sync"): {"value": ["chat-scroll-0"]}})
    assert Session(fake, "s1").execute("return 1", "a") == ["chat-scroll-0"]
    assert fake.calls[0][2] == {"script": "return 1", "args": ["a"]}


def test_wait_for_returns_first_truthy_value():
    answers = iter([None, [], ["ok"]])
    session = Session(FakeDriver({}), "s1")
    assert session.wait_for(lambda: next(answers), what="一覧が出ること", interval=0) == ["ok"]


def test_wait_for_times_out_with_what():
    session = Session(FakeDriver({}), "s1")
    with pytest.raises(TimeoutError, match="見出しが変わることが 0.01 秒以内に成り立たなかった"):
        session.wait_for(lambda: False, what="見出しが変わること", timeout=0.01, interval=0)


def test_status_reads_ready():
    assert webdriver.status(FakeDriver({("GET", "/status"): {"value": {"ready": True}}})) == {"ready": True}
