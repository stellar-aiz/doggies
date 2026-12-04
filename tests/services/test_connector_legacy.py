"""本体から外した Slack の旧設定を、connector の宣言（``legacy``）から読む互換と、未導入の案内（#2495 PR3。AC-5）。

fake connector に Slack と同じ形の宣言（token は org・secret、channel は project、それぞれ旧キーを legacy に）を置き、
旧設定のまま新版を使ったときの解決・表示・記録を確かめる。実サービスへは接続しない。``HOME`` は tmp に向ける。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from doggies.commands import project_settings as ps
from doggies.services.connector_settings import resolve
from doggies.services.connector_store import inspect_entry
from doggies.services.notifications.resolve import resolve_notification_plan
from doggies.services.project_registry import add_project, org_storage_dir
from doggies.services.runlog import RunLog

from . import fake_connector
from doggies.paths import user_config_dir

TOKEN_KEY = ("env", "SLACK_BOT_USER_OAUTH_TOKEN")
CHANNEL_KEY = ("project", "slack", "channel", "id")


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    isolated = tmp_path / "home"
    isolated.mkdir()
    monkeypatch.setenv("HOME", str(isolated))
    monkeypatch.setenv("USERPROFILE", str(isolated))
    monkeypatch.setattr("doggies.services.notifications.resolve.confinement.is_confined", lambda: False)
    return isolated


def _install(home: Path) -> Path:
    return fake_connector.install(
        home / ".doggies" / "connectors",
        "chat",
        {
            "bot_token": {
                "type": "string",
                "layer": "org",
                "required": True,
                "secret": True,
                "legacy": [".".join(TOKEN_KEY)],
            },
            "channel": {
                "type": "string",
                "layer": "project",
                "required": True,
                "secret": False,
                "legacy": [".".join(CHANNEL_KEY)],
            },
        },
    )


def _nest(path: tuple[str, ...], value: Any) -> dict[str, Any]:
    for key in reversed(path):
        value = {key: value}
    return value


def _write(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def _project(tmp_path: Path, org: str = "") -> Path:
    path = tmp_path / "proj"
    (path / "0_KeyContext").mkdir(parents=True)
    add_project(path, org_id=org)
    return path


def _project_file(project: Path) -> Path:
    return project / ".doggies" / "settings.json"


def _user_file(home: Path) -> Path:
    return user_config_dir(home) / "settings.json"


def test_old_settings_are_inherited_per_item_like_before(tmp_path, home):
    """旧 resolver と同じく project > org > user の順に項目ごとに探し、由来を残す。"""
    entry = inspect_entry(_install(home))
    project = _project(tmp_path, org="acme")
    _write(_project_file(project), _nest(CHANNEL_KEY, "C-OLD"))
    _write(_user_file(home), _nest(TOKEN_KEY, "user-token"))
    result = resolve(project, entry)
    assert result.ready and result.values == {"bot_token": "user-token", "channel": "C-OLD"}
    assert result.sources == {
        "connectors.chat.bot_token": "legacy:env.SLACK_BOT_USER_OAUTH_TOKEN@user",
        "project.connectors.chat.channel": "legacy:project.slack.channel.id@project",
    }
    assert result.secrets == ["user-token"]  # 旧キーから読んだ secret も伏せる対象
    # org 層の旧キーは user より近い。
    _write(org_storage_dir("acme") / "settings.json", _nest(TOKEN_KEY, "org-token"))
    assert resolve(project, entry).values["bot_token"] == "org-token"
    assert resolve(project, entry).sources["connectors.chat.bot_token"].endswith("@org:acme")


def test_declared_key_wins_and_empty_declared_key_disables(tmp_path, home):
    entry = inspect_entry(_install(home))
    project = _project(tmp_path, org="acme")
    _write(_user_file(home), _nest(TOKEN_KEY, "user-token"))
    _write(_project_file(project), _nest(CHANNEL_KEY, "C-OLD"))
    org_file = org_storage_dir("acme") / "settings.json"
    _write(org_file, {"connectors": {"chat": {"bot_token": "new-token"}}})
    assert resolve(project, entry).values["bot_token"] == "new-token"
    assert resolve(project, entry).sources["connectors.chat.bot_token"] == "org:acme"
    # 空文字は「止めた」。旧値を復活させない。
    _write(org_file, {"connectors": {"chat": {"bot_token": ""}}})
    result = resolve(project, entry)
    assert result.status == "missing_settings" and result.missing == ["connectors.chat.bot_token"]
    # null も「止めた」と同じ。旧値を復活させない。
    _write(org_file, {"connectors": {"chat": {"bot_token": None}}})
    assert resolve(project, entry).missing == ["connectors.chat.bot_token"]
    # 型違いも旧値で埋めずに記録する。
    _write(org_file, {"connectors": {"chat": {"bot_token": True}}})
    result = resolve(project, entry)
    assert result.status == "missing_settings" and result.invalid == ["connectors.chat.bot_token"]


def test_user_new_key_ranks_below_nearer_old_keys(tmp_path, home):
    """org 新キー → 旧キー@project → 旧キー@org → user 新キー → 旧キー@user（近い層が勝つ。#2617 D1）。"""
    entry = inspect_entry(_install(home))
    project = _project(tmp_path, org="acme")
    org_file = org_storage_dir("acme") / "settings.json"
    _write(_project_file(project), _nest(CHANNEL_KEY, "C"))
    _write(_user_file(home), {**_nest(TOKEN_KEY, "old-user"), "connectors": {"chat": {"bot_token": "new-user"}}})

    def token() -> tuple[Any, str | None]:
        result = resolve(project, entry)
        return result.values.get("bot_token"), result.sources.get("connectors.chat.bot_token")

    assert token() == ("new-user", "user")  # user 層では新キーが旧キーに勝つ
    _write(org_file, _nest(TOKEN_KEY, "old-org"))
    assert token() == ("old-org", "legacy:env.SLACK_BOT_USER_OAUTH_TOKEN@org:acme")
    _write(_project_file(project), {"env": _nest(TOKEN_KEY, "old-project")["env"], **_nest(CHANNEL_KEY, "C")})
    assert token() == ("old-project", "legacy:env.SLACK_BOT_USER_OAUTH_TOKEN@project")
    _write(org_file, {**_nest(TOKEN_KEY, "old-org"), "connectors": {"chat": {"bot_token": "new-org"}}})
    assert token() == ("new-org", "org:acme")


def test_org_unlinked_project_still_works_with_old_settings(tmp_path, home):
    """旧 resolver は org 未紐付けでも user / project の旧設定で送れた（AC-5 の再入力なし）。"""
    entry = inspect_entry(_install(home))
    project = _project(tmp_path)
    _write(_project_file(project), _nest(CHANNEL_KEY, "C-OLD"))
    assert resolve(project, entry).status == "missing_settings"  # token は user 層で直せる（#2617）
    _write(_user_file(home), _nest(TOKEN_KEY, "user-token"))
    assert resolve(project, entry).ready


def test_get_and_list_show_the_value_notifications_use(tmp_path, home, capsys):
    _install(home)
    project = _project(tmp_path, org="acme")
    _write(_project_file(project), _nest(CHANNEL_KEY, "C-OLD"))
    _write(_user_file(home), _nest(TOKEN_KEY, "xoxb-user-token-1234"))
    assert ps.run_get(project, "project.connectors.chat.channel", json_output=True) == 0
    payload = json.loads(capsys.readouterr().out)["payload"]
    assert payload == {
        "key": "project.connectors.chat.channel",
        "value": "C-OLD",
        "source": "legacy:project.slack.channel.id@project",
    }
    assert ps.run_list(project, json_output=True) == 0
    listed = json.loads(capsys.readouterr().out)["payload"]
    assert listed["settings"]["connectors.chat.bot_token"] == "***1234"
    assert listed["legacy_sources"]["connectors.chat.bot_token"] == "legacy:env.SLACK_BOT_USER_OAUTH_TOKEN@user"
    assert ps.run_list(project) == 0
    assert "（legacy:env.SLACK_BOT_USER_OAUTH_TOKEN@user）" in capsys.readouterr().out


def test_old_settings_without_connector_explain_how_to_install(tmp_path, home):
    """AC-5: 未導入の間は送らず、理由と導入コマンドを記録・表示用に出す。自動導入しない。"""
    project = _project(tmp_path, org="acme")
    _write(_project_file(project), _nest(CHANNEL_KEY, "C-OLD"))
    _write(org_storage_dir("acme") / "settings.json", _nest(TOKEN_KEY, "org-token"))
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        plan = resolve_notification_plan(project)
    assert plan.notifications is None
    (notice,) = plan.notices
    assert "doggies connector add github.com/stellar-aiz/doggies-slack-connector@v0.1.1" in notice
    assert "project.slack.channel.id" in notice
    events = [json.loads(line) for line in runlog.events_path.read_text(encoding="utf-8").splitlines()]
    (missing,) = [e for e in events if e["payload"].get("status") == "connector_missing"]
    assert missing["level"] == "warn" and "org-token" not in runlog.events_path.read_text(encoding="utf-8")
    assert not (home / ".doggies" / "connectors").exists()  # 自動導入しない
    # 旧キーを legacy に宣言した connector を入れれば案内は消え、旧設定で宛先になる。
    _install(home)
    plan = resolve_notification_plan(project)
    assert plan.notices == ()
    assert plan.notifications is not None and [d.id for d in plan.notifications.destinations] == ["connector:chat"]


def test_no_notice_without_old_settings(tmp_path):
    assert resolve_notification_plan(_project(tmp_path)).notices == ()
