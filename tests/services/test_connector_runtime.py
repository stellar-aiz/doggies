"""connector の設定の解決・プロセス契約・通知への組み込み（#2495 PR2。AC-4・AC-8・AC-9・AC-11）。

fake connector（``tests/services/fake_connector.py``）を ``~/.doggies/connectors`` に置き、本物と同じ
``doggies tool exec --python`` で起動する（実サービスへは接続しない）。``HOME`` は tmp に向ける。
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

import pytest

from doggies.services import connector_runtime, connector_settings
from doggies.services.connector_runtime import ConnectorCallError, ConnectorUnsupported, invoke
from doggies.services.connector_settings import Resolution, resolve
from doggies.services.connector_store import inspect_entry
from doggies.services.notifications import Block, Card
from doggies.services.notifications.delivery import DeliveryError
from doggies.services.notifications.resolve import resolve_notifications
from doggies.services.project_registry import add_project, org_storage_dir
from doggies.services.runlog import RunLog

from . import fake_connector
from .fake_connector import setting
from doggies.paths import user_config_dir


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    isolated = tmp_path / "home"
    isolated.mkdir()
    monkeypatch.setenv("HOME", str(isolated))
    monkeypatch.setenv("USERPROFILE", str(isolated))
    monkeypatch.setattr("doggies.services.notifications.resolve.confinement.is_confined", lambda: False)
    return isolated


def _root(home: Path) -> Path:
    return home / ".doggies" / "connectors"


def _project(tmp_path: Path, name: str, org: str = "") -> Path:
    path = tmp_path / "projects" / name
    (path / "0_KeyContext").mkdir(parents=True)
    add_project(path, org_id=org)
    return path


def _write(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def _org(org: str, connectors: dict[str, Any]) -> None:
    _write(org_storage_dir(org) / "settings.json", {"connectors": connectors})


def _project_settings(project: Path, project_connectors: dict[str, Any], **extra: Any) -> None:
    _write(project / ".doggies" / "settings.json", {"project": {"connectors": project_connectors}, **extra})


def _events(runlog: RunLog) -> list[dict[str, Any]]:
    return [json.loads(line) for line in runlog.events_path.read_text(encoding="utf-8").splitlines()]


def _ready(entry_path: Path, values: dict[str, Any], secrets: list[str] | None = None) -> tuple[Any, Resolution]:
    entry = inspect_entry(entry_path)
    assert entry.status == "installed", entry.errors
    return entry, Resolution(entry.name, "ready", values=values, secrets=secrets or [])


# ---------------------------------------------------------------------------
# AC-4: 宣言した型・層・必須の検証と、org / project をまたいだ解決
# ---------------------------------------------------------------------------


@pytest.fixture
def two_orgs(tmp_path: Path, home: Path) -> dict[str, Path]:
    """org A/B・project A1/A2/B1。alpha は project の宛先 1 つ、beta は org の token・project の宛先・任意の真偽値。"""
    root = _root(home)
    fake_connector.install(root, "alpha", {"room": setting("project")})
    fake_connector.install(
        root,
        "beta",
        {
            "token": setting("org", secret=True),
            "channel": setting("project"),
            "broadcast": setting("project", required=False, type_="boolean"),
        },
    )
    projects = {"A1": _project(tmp_path, "A1", "org-a"), "A2": _project(tmp_path, "A2", "org-a")}
    projects["B1"] = _project(tmp_path, "B1", "org-b")
    _org("org-a", {"beta": {"token": "token-of-a"}})
    _org("org-b", {"beta": {"token": "token-of-b"}})
    _project_settings(projects["A1"], {"alpha": {"room": "room-a1"}, "beta": {"channel": "ch-a1", "broadcast": False}})
    _project_settings(projects["A2"], {"beta": {"channel": "ch-a2"}})
    _project_settings(projects["B1"], {"beta": {"channel": "ch-b1"}})
    return projects


def test_each_project_resolves_only_its_own_org_and_declared_layers(two_orgs, home):
    entries = {name: inspect_entry(_root(home) / name) for name in ("alpha", "beta")}
    a1 = {name: resolve(two_orgs["A1"], entry) for name, entry in entries.items()}
    assert a1["alpha"].values == {"room": "room-a1"}
    # 必須の boolean でなくても false は「値がある」。
    assert a1["beta"].values == {"token": "token-of-a", "channel": "ch-a1", "broadcast": False}
    a2 = {name: resolve(two_orgs["A2"], entry) for name, entry in entries.items()}
    assert (a2["alpha"].status, a2["alpha"].missing) == ("missing_settings", ["project.connectors.alpha.room"])
    assert a2["beta"].values == {"token": "token-of-a", "channel": "ch-a2"}
    b1 = resolve(two_orgs["B1"], entries["beta"])
    assert b1.values["token"] == "token-of-b"
    assert "token-of-a" not in repr(b1) and "token-of-b" not in json.dumps(b1.log_fields())


def test_values_in_other_layers_are_not_used(two_orgs, home, tmp_path):
    """project 層に org のキーを書いても使わない。user 層の token は org に無いときだけ使う（#2617）。"""
    _write(user_config_dir(home) / "settings.json", {"connectors": {"beta": {"token": "user-token"}}})
    _project_settings(two_orgs["B1"], {"beta": {"channel": "ch-b1"}}, connectors={"beta": {"token": "project-token"}})
    resolution = resolve(two_orgs["B1"], inspect_entry(_root(home) / "beta"))
    assert (resolution.values["token"], resolution.sources["connectors.beta.token"]) == ("token-of-b", "org:org-b")
    unlinked = _project(tmp_path, "solo")
    _project_settings(unlinked, {"beta": {"channel": "c"}}, connectors={"beta": {"token": "project-token"}})
    solo = resolve(unlinked, inspect_entry(_root(home) / "beta"))
    assert (solo.status, solo.values["token"], solo.sources["connectors.beta.token"]) == ("ready", "user-token", "user")


def test_unlinked_project_reads_the_whole_org_set_from_user(two_orgs, home, tmp_path):
    """org 未紐付けなら一式の置き場は user。足りなければ missing（org_unlinked は出さない。#2624 D6）。"""
    unlinked = _project(tmp_path, "solo")
    _project_settings(unlinked, {"beta": {"channel": "c"}})
    entry = inspect_entry(_root(home) / "beta")
    resolution = resolve(unlinked, entry)
    assert (resolution.status, resolution.missing, resolution.org_group) == (
        "missing_settings",
        ["connectors.beta.token"],
        "user",
    )
    fake_connector.install(_root(home), "gamma", {"workspace": setting("org"), "room": setting("project")})
    _project_settings(unlinked, {"gamma": {"room": "r"}})
    assert resolve(unlinked, inspect_entry(_root(home) / "gamma")).status == "missing_settings"
    _write(user_config_dir(home) / "settings.json", {"connectors": {"gamma": {"workspace": "w"}}})
    gamma = resolve(unlinked, inspect_entry(_root(home) / "gamma"))
    assert (gamma.status, gamma.sources["connectors.gamma.workspace"]) == ("ready", "user")


LINEWORKS_LIKE = {
    "client_id": setting("org"),
    "client_secret": setting("org", secret=True),
    "bot_id": setting("org"),
    "channel_id": setting("project"),
}


def test_org_set_is_read_from_one_layer_only(two_orgs, home):
    """org 層に一式のキーが 1 つでもあれば一式すべてを org から読み、user 層の新キーは読まない（#2624 AC-1/AC-2）。"""
    fake_connector.install(_root(home), "works", LINEWORKS_LIKE)
    entry = inspect_entry(_root(home) / "works")
    user_set = {"client_id": "user-app", "client_secret": "user-secret", "bot_id": "user-bot"}
    _write(user_config_dir(home) / "settings.json", {"connectors": {"works": user_set}})
    _project_settings(two_orgs["A1"], {"works": {"channel_id": "room"}})
    whole_user = resolve(two_orgs["A1"], entry)
    assert whole_user.ready and whole_user.org_group == "user"
    assert {k: whole_user.sources[f"connectors.works.{k}"] for k in user_set} == dict.fromkeys(user_set, "user")
    # org に一部だけ置くと、一式は org。足りない項目を user で埋めない（混ぜない）。
    _org("org-a", {"beta": {"token": "token-of-a"}, "works": {"client_id": "org-app"}})
    mixed = resolve(two_orgs["A1"], entry)
    assert (mixed.status, mixed.org_group) == ("missing_settings", "org:org-a")
    assert mixed.missing == ["connectors.works.bot_id", "connectors.works.client_secret"]
    assert "user-secret" not in repr(mixed.values)
    assert mixed.log_fields()["org_group"] == "org:org-a"
    # ほかの connector の org の設定（beta の token）では、この connector の置き場は org にならない
    assert resolve(two_orgs["B1"], entry).org_group == "user"


def test_empty_user_token_stops_and_is_reported_with_its_layer(home, tmp_path):
    fake_connector.install(_root(home), "beta", {"token": setting("org", secret=True)})
    _write(user_config_dir(home) / "settings.json", {"connectors": {"beta": {"token": ""}}})
    resolution = resolve(_project(tmp_path, "solo"), inspect_entry(_root(home) / "beta"))
    assert (resolution.status, resolution.sources) == ("missing_settings", {"connectors.beta.token": "user"})


def test_broken_user_layer_is_unreadable_only_when_needed(two_orgs, home, tmp_path):
    (user_config_dir(home)).mkdir(parents=True, exist_ok=True)
    (user_config_dir(home) / "settings.json").write_text("{broken", encoding="utf-8")
    entry = inspect_entry(_root(home) / "beta")
    assert resolve(two_orgs["A1"], entry).ready  # org で決まるので user 層は読まない
    unlinked = _project(tmp_path, "solo")
    _project_settings(unlinked, {"beta": {"channel": "c"}})
    resolution = resolve(unlinked, entry)
    assert resolution.status == "settings_unreadable" and "user 層" in (resolution.detail or "")


def test_hand_edited_wrong_type_is_reported_separately(two_orgs, home):
    _project_settings(two_orgs["A1"], {"beta": {"channel": 42}, "alpha": {"room": "r"}})
    resolution = resolve(two_orgs["A1"], inspect_entry(_root(home) / "beta"))
    assert (resolution.status, resolution.invalid, resolution.missing) == (
        "missing_settings",
        ["project.connectors.beta.channel"],
        [],
    )
    assert resolution.sources["project.connectors.beta.channel"] == "project"  # 型違いも由来を残す（#2624）


def test_broken_layer_is_reported_not_raised(two_orgs, home):
    (org_storage_dir("org-a") / "settings.json").write_text("{broken", encoding="utf-8")
    resolution = resolve(two_orgs["A1"], inspect_entry(_root(home) / "beta"))
    assert resolution.status == "settings_unreadable"


def test_both_connectors_receive_and_only_ready_ones_are_destinations(two_orgs, home, tmp_path):
    record = tmp_path / "record.jsonl"
    _project_settings(
        two_orgs["A1"],
        {"alpha": {"room": "room-a1", "record": str(record)}, "beta": {"channel": "ch-a1", "record": str(record)}},
    )
    # 宣言していないキーは渡らないので、record を宣言に足す。
    for name in ("alpha", "beta"):
        manifest = json.loads((_root(home) / name / "connector.json").read_text())
        manifest["settings"]["record"] = setting("project", required=False)
        (_root(home) / name / "connector.json").write_text(json.dumps(manifest))
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        sender = resolve_notifications(two_orgs["A1"], dog="husky")
        assert sender is not None
        assert [d.id for d in sender.destinations] == ["connector:alpha", "connector:beta"]
        ref = sender.post_card(Card((Block("header", text="hello"),)))
        sender.say(ref, Card(()), broadcast=True)
    calls = [json.loads(line) for line in record.read_text().splitlines()]
    assert [(c["request"]["operation"], c["request"]["args"].get("parent")) for c in calls] == [
        ("post_card", None),
        ("post_card", None),
        ("say", "post_card-ref"),
        ("say", "post_card-ref"),
    ]
    beta = [c for c in calls if "token" in c["request"]["settings"]]
    assert {c["request"]["settings"]["token"] for c in beta} == {"token-of-a"}
    assert all(c["request"]["context"] == {"dog": "husky"} for c in calls)
    assert calls[0]["request"]["args"]["card"]["blocks"][0]["text"] == "hello"
    resolved = [e["payload"] for e in _events(runlog) if e["event"] == "notification_resolved"]
    assert [(r["destination"], r["status"]) for r in resolved] == [
        ("connector:alpha", "ready"),
        ("connector:beta", "ready"),
    ]
    assert "token-of-a" not in runlog.events_path.read_text(encoding="utf-8")


def test_unconfigured_project_gets_no_destinations(two_orgs, tmp_path):
    lonely = _project(tmp_path, "lonely", "org-b")
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        assert resolve_notifications(lonely) is None
    statuses = {
        e["payload"]["destination"]: e["payload"] for e in _events(runlog) if e["event"] == "notification_resolved"
    }
    assert statuses["connector:beta"]["missing"] == ["project.connectors.beta.channel"]


@pytest.mark.parametrize("capture_only,confined", [(True, False), (False, True)])
def test_workers_never_resolve_or_launch_connectors(two_orgs, monkeypatch, capture_only, confined):
    """AC-9: 集音専用の worker と檻の中では connector の設定を読まず、起動もしない。"""
    monkeypatch.setattr("doggies.services.notifications.resolve.confinement.is_confined", lambda: confined)
    monkeypatch.setattr(connector_settings, "resolve", lambda *_: pytest.fail("設定へ到達"))
    monkeypatch.setattr(connector_runtime, "_launch", lambda *_: pytest.fail("connector を起動"))
    assert resolve_notifications(two_orgs["A1"], capture_only=capture_only) is None


# ---------------------------------------------------------------------------
# AC-8: 失敗の分類（成功を装わない・再送しない）
# ---------------------------------------------------------------------------


@pytest.fixture
def fake(home: Path) -> Path:
    return fake_connector.install(_root(home), "fake", {"token": setting("org", secret=True)})


@pytest.mark.parametrize(
    "mode,code",
    [
        ("crash", "crashed"),
        ("garbage", "invalid_response"),
        ("huge", "response_too_large"),
        ("ok_then_fail", "crashed"),
        ("no_ref", "invalid_response"),
        ("wrong_id", "invalid_response"),
        ("unknown_code", "invalid_response"),
    ],
)
def test_failures_are_classified(fake, tmp_path, mode, code):
    entry, resolution = _ready(fake, {"token": "t0ken"}, ["t0ken"])
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        with pytest.raises(ConnectorCallError) as caught:
            invoke(entry, resolution, "post", {"text": mode})
    assert caught.value.code == code
    (call,) = [e for e in _events(runlog) if e["event"] == "connector_call"]
    assert call["payload"]["code"] == code and call["payload"]["ok"] is False
    assert call["level"] == "warn"


def test_timeout_kills_and_does_not_retry(fake, tmp_path):
    record = tmp_path / "record.jsonl"
    entry, resolution = _ready(fake, {"token": "t", "record": str(record)})
    started = time.monotonic()
    with pytest.raises(ConnectorCallError) as caught:
        invoke(entry, resolution, "post", {"text": "timeout"}, timeout=2)
    assert caught.value.code == "timeout"
    assert time.monotonic() - started < 15
    assert len(record.read_text().splitlines()) == 1  # 1 回だけ起動した


def test_grandchild_holding_stdout_does_not_hang(fake):
    entry, resolution = _ready(fake, {"token": "t"})
    started = time.monotonic()
    with pytest.raises(ConnectorCallError) as caught:
        invoke(entry, resolution, "post", {"text": "grandchild"}, timeout=3)
    assert caught.value.code == "timeout"
    assert time.monotonic() - started < 15


def test_unsupported_is_a_warning_not_a_failure(home, tmp_path, two_orgs):
    fake_connector.install(_root(home), "gamma", {"room": setting("project"), "unsupported": setting("project")})
    _project_settings(two_orgs["B1"], {"beta": {"channel": "ch-b1"}, "gamma": {"room": "r", "unsupported": "delete"}})
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        sender = resolve_notifications(two_orgs["B1"])
        assert sender is not None
        ref = sender.post("hello")
        sender.delete(ref)  # gamma は削除できないが、配信全体は失敗にならない
    events = _events(runlog)
    deliveries = [e for e in events if e["event"] == "notification_delivery"]
    assert {
        (e["payload"]["destination"], e["payload"]["operation"], e["payload"]["status"], e["level"]) for e in deliveries
    } >= {
        ("connector:gamma", "delete", "unsupported", "warn"),
        ("connector:beta", "delete", "success", "info"),
    }
    (summary,) = [
        e for e in events if e["event"] == "notification_delivery_summary" and e["payload"]["operation"] == "delete"
    ]
    assert (summary["payload"]["status"], summary["payload"]["unsupported"], summary["level"]) == ("success", 1, "warn")
    entry, resolution = _ready(_root(home) / "gamma", {"room": "r"})
    with pytest.raises(ConnectorUnsupported):
        invoke(entry, resolution, "post", {"text": "unsupported"})


def test_all_destinations_failing_raises(two_orgs, home):
    sender = resolve_notifications(two_orgs["B1"])
    assert sender is not None
    with pytest.raises(DeliveryError, match="connector:beta: crashed"):
        sender.post("crash")


# ---------------------------------------------------------------------------
# AC-9: 秘密を argv・env・ファイル・ログに出さない
# ---------------------------------------------------------------------------


def test_secrets_stay_out_of_argv_env_files_and_logs(fake, tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "llm-secret")
    monkeypatch.setenv("SLACK_BOT_USER_OAUTH_TOKEN", "host-slack")
    record = tmp_path / "record.jsonl"
    entry, resolution = _ready(fake, {"token": "sup3r-secret", "record": str(record)}, ["sup3r-secret"])
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        invoke(entry, resolution, "post", {"text": "hello"})
        with pytest.raises(ConnectorCallError) as caught:
            invoke(entry, resolution, "post", {"text": "leak"})
    (first, _) = [json.loads(line) for line in record.read_text().splitlines()]
    assert "sup3r-secret" not in " ".join(first["argv"])
    assert not {"ANTHROPIC_API_KEY", "SLACK_BOT_USER_OAUTH_TOKEN"} & set(first["env"])
    assert set(first["env"]) <= set(connector_runtime.ENV_ALLOWLIST) | {
        "PYTHONIOENCODING",
        "PYTHONUTF8",
        "MPLBACKEND",
        "__CF_USER_TEXT_ENCODING",
    }
    assert Path(first["cwd"]).name.startswith("doggies-connector-")
    assert not Path(first["cwd"]).exists()  # 一時 dir は消える
    message = str(caught.value)
    assert "sup3r-secret" not in message and "A" * 40 not in message and "\x07" not in message
    logged = "".join(p.read_text(errors="replace") for p in runlog.dir.rglob("*") if p.is_file())
    assert "sup3r-secret" not in logged


def test_env_allowlist_drops_everything_else(monkeypatch):
    monkeypatch.setenv("DOGGIES_PLUGIN_SECRETS", "x")
    monkeypatch.setenv("PATH", os.environ.get("PATH", ""))
    env = connector_runtime.connector_env()
    assert "DOGGIES_PLUGIN_SECRETS" not in env and "PATH" in env


# ---------------------------------------------------------------------------
# #2581: 配布物の同梱 Python でも HTTPS の証明書を確かめられる・失敗の理由を伏せすぎない
# ---------------------------------------------------------------------------


def test_connector_gets_certifi_bundle_unless_host_sets_one(monkeypatch, tmp_path):
    """AC-1: host に SSL_CERT_FILE が無ければ certifi の bundle、あればその値、bundle が無ければ渡さない。"""
    import certifi

    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    env = connector_runtime.connector_env()
    assert env["SSL_CERT_FILE"] == certifi.where() and Path(env["SSL_CERT_FILE"]).is_file()
    custom = tmp_path / "corp-ca.pem"
    custom.write_text("x")
    monkeypatch.setenv("SSL_CERT_FILE", str(custom))
    assert connector_runtime.connector_env()["SSL_CERT_FILE"] == str(custom)
    monkeypatch.delenv("SSL_CERT_FILE")
    monkeypatch.setattr(certifi, "where", lambda: str(tmp_path / "missing.pem"))
    assert "SSL_CERT_FILE" not in connector_runtime.connector_env()


def test_ca_bundle_source_is_recorded(fake, tmp_path, monkeypatch):
    """AC-1: どの root CA を使ったかを connector_call に名前で残す。"""
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    entry, resolution = _ready(fake, {"token": "t"})
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        invoke(entry, resolution, "post", {"text": "hello"})
    (call,) = [e for e in _events(runlog) if e["event"] == "connector_call"]
    assert call["payload"]["ca_bundle"] == "certifi"


@pytest.mark.parametrize(
    ("raw", "kept"),
    [
        ("slack: network_SSLCertVerificationError", True),
        ("slack: network_ConnectionRefusedError_and_more_words", True),
        ("derived " + "A" * 40, False),  # 英字だけでも _ でつないだ語でなければ伏せる
        ("slack: xoxb-" + "1234567890-abcdefghijklmnopqrstuv", False),  # push protection に誤検知されないよう分割
        ("sig: abcdefghijklmnopqrstuvwxyz0123456789ABCD", False),
    ],
)
def test_error_names_survive_but_token_like_values_are_hidden(raw, kept):
    """AC-2: 英字の語を _ でつないだエラー名は残し、それ以外の長いトークン状の値は伏せる。"""
    cleaned = connector_runtime.clean_message(raw, [])
    assert (cleaned == raw) is kept
    if not kept:
        assert "***" in cleaned


def test_configured_secret_is_hidden_even_without_digits():
    """AC-2: 設定の secret の値は、形によらず値の一致で伏せる。"""
    secret = "onlyletters_secret_value_that_is_long"
    assert connector_runtime.clean_message(f"failed with {secret}", [secret]) == "failed with ***"
