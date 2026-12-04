"""desktop の画面を操作する step 定義（#3454。scenario は ``behavior/macos/features/desktop.feature``）。

desktop は試験の実行（pytest の session）につき 1 回だけ起動し、scenario ごとに WebDriver のセッションを開く。
scenario の終わりに画面を撮り、作業フォルダ（``work/<scenario>/screen.png``）に残す。起動できない前提
（macOS でない、npm・cargo・同梱物が無い、fixture HOME が確かめられない）は ``pytest.skip`` に理由を書き、
scenario は ``not_run`` になる。
"""

from __future__ import annotations

import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from pytest_bdd import given, parsers, then, when

from behavior.macos.support import desktop_app
from behavior.plugin import hooks
from behavior.support import webdriver

_REPO = Path(__file__).resolve().parents[3]
#: サイドバーのプロジェクトの行（shadcn の SidebarMenuButton が付ける属性）
_PROJECT_BUTTONS = "//button[@data-sidebar='menu-button']"
_SIDEBAR_NAMES_JS = (
    "return [...document.querySelectorAll(\"button[data-sidebar='menu-button']\")].map(b => b.innerText.trim())"
)
_HEADER_JS = "const h = document.querySelector('header h1'); return h ? h.innerText.trim() : ''"
_LATER_BUTTON = "//button[normalize-space(.)='あとで']"


def _xpath_literal(text: str) -> str:
    return f"'{text}'" if "'" not in text else f'"{text}"'


def _project_row(screen: webdriver.Session, name: str) -> str:
    rows = screen.find_all(f"{_PROJECT_BUTTONS}[.//span[normalize-space(.)={_xpath_literal(name)}]]")
    assert rows, f"一覧に「{name}」の行が無い"
    return rows[0]


@pytest.fixture(scope="session")
def desktop(request: pytest.FixtureRequest) -> Iterator[desktop_app.DesktopApp]:
    """窓口つきで起動した desktop。session の終わりにプロセスグループごと止める。"""
    reason = desktop_app.precondition_problem(_REPO)
    if reason:
        pytest.skip(reason)
    provisioned = desktop_app.provision(_REPO)
    fixtures = provisioned.get("fixtures") or {}
    reason = desktop_app.fixture_home_problem((fixtures.get("desktop_home") or {}).get("path"))
    if reason:
        pytest.skip(reason)
    launch = desktop_app.plan(_REPO, provisioned, desktop_app.free_port())
    log_dir = hooks.result_dir(request.config) or Path(tempfile.gettempdir())
    app = desktop_app.DesktopApp(launch, log_dir / "desktop.log")
    app.start()
    try:
        yield app
    finally:
        app.stop()


@pytest.fixture
def screen(desktop: desktop_app.DesktopApp, work_dir: Path, detail: dict[str, Any]) -> Iterator[webdriver.Session]:
    """scenario ごとの WebDriver のセッション。終わりに画面を撮って閉じる。"""
    detail["desktop"] = {**desktop.plan.describe(), "ready_s": desktop.ready_s, "log": str(desktop.log_path)}
    session = webdriver.Session.start(desktop.transport)
    try:
        yield session
    finally:
        try:
            detail["screenshot"] = str(session.screenshot(work_dir / "screen.png"))
        except (OSError, webdriver.WebDriverError) as exc:  # 撮れなかったことも残す（合否は変えない）
            detail["screenshot_error"] = f"{type(exc).__name__}: {exc}"
        session.close()


@given("試験用の HOME で desktop を起動している")
def _desktop_started(screen: webdriver.Session) -> None:
    screen.wait_for(
        lambda: screen.execute(_SIDEBAR_NAMES_JS), what="サイドバーにプロジェクトの行が出ること", timeout=60
    )


@given("セットアップの案内が出ていれば「あとで」で閉じる")
def _dismiss_setup(screen: webdriver.Session, detail: dict[str, Any]) -> None:
    buttons = screen.find_all(_LATER_BUTTON)
    detail["setup_dialog"] = bool(buttons)
    if not buttons:
        return
    screen.click(buttons[0])
    screen.wait_for(lambda: not screen.find_all(_LATER_BUTTON), what="セットアップの案内が閉じること")


@then("プロジェクトの一覧に次の名前が出る")
def _projects_listed(screen: webdriver.Session, datatable: list[list[str]], detail: dict[str, Any]) -> None:
    expected = [cell for row in datatable for cell in row]
    names = screen.execute(_SIDEBAR_NAMES_JS) or []
    detail["sidebar_names"] = names
    missing = [name for name in expected if name not in names]
    assert not missing, f"一覧に出ない: {missing}（出ていたもの: {names[:20]}）"


@when(parsers.parse("プロジェクトの一覧で「{name}」を選ぶ"))
def _select_project(screen: webdriver.Session, name: str) -> None:
    screen.click(_project_row(screen, name))


@then(parsers.parse("画面上部の見出しに「{name}」が出る"))
def _header_shows(screen: webdriver.Session, name: str, detail: dict[str, Any]) -> None:
    def header() -> str:
        return str(screen.execute(_HEADER_JS) or "")

    try:
        found = screen.wait_for(lambda: name in header(), what="見出しが変わること")
    except TimeoutError:
        found = False
    detail["header"] = header()
    assert found, f"見出しが「{detail['header']}」のまま（期待: 「{name}」を含む）"


@then(parsers.parse("一覧の「{name}」が選択中になる"))
def _row_active(screen: webdriver.Session, name: str) -> None:
    active = screen.attribute(_project_row(screen, name), "data-active")
    assert active == "true", f"「{name}」の行の data-active が {active!r}（期待: 'true'）"
