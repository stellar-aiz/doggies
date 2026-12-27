"""connector の設定を ``doggies project settings`` で扱い、``doggies connector test`` で確かめる（#2495 PR2）。

AC-4（宣言した型・層・必須の検証）と、``connector test`` の範囲（指定した 1 つにだけ送る・設定がそろわなければ
起動しない・檻の中では動かない）。

fake connector は ``tests/services/fake_connector.py``。``HOME`` は tmp に向ける。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from doggies.services.runlog_paths import project_logs
from doggies.cli import cli
from doggies.services.project_registry import DEFAULT_ORG_ID, add_project, org_storage_dir
from tests.services import fake_connector
from tests.services.fake_connector import setting
from doggies.paths import user_config_dir


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    isolated = tmp_path / "home"
    isolated.mkdir()
    monkeypatch.setenv("HOME", str(isolated))
    monkeypatch.setenv("USERPROFILE", str(isolated))
    monkeypatch.setattr("doggies.services.confinement.is_confined", lambda: False)
    return isolated


@pytest.fixture
def project(tmp_path: Path, home: Path) -> Path:
    root = home / ".doggies" / "connectors"
    fake_connector.install(
        root,
        "beta",
        {
            "token": setting("org", secret=True),
            "channel": setting("project"),
            "broadcast": setting("project", required=False, type_="boolean"),
            "record": setting("project", required=False),
        },
    )
    fake_connector.install(root, "other", {"room": setting("project"), "record": setting("project", required=False)})
    path = tmp_path / "proj"
    (path / "0_KeyContext").mkdir(parents=True)
    add_project(path, org_id="acme")
    return path


def _run(*args: str) -> Any:
    return CliRunner().invoke(cli, list(args), catch_exceptions=False)


def _read(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _org_file() -> Path:
    return org_storage_dir("acme") / "settings.json"


def test_set_routes_to_declared_layer_and_masks_secret(project):
    result = _run("project", "settings", "set", str(project), "connectors.beta.token", "xoxb-very-secret", "--json")
    assert result.exit_code == 0, result.output
    assert "xoxb-very-secret" not in result.output
    assert _read(_org_file())["connectors"]["beta"]["token"] == "xoxb-very-secret"
    assert _run("project", "settings", "set", str(project), "project.connectors.beta.channel", "C1").exit_code == 0
    assert _run("project", "settings", "set", str(project), "project.connectors.beta.broadcast", "yes").exit_code == 0
    stored = _read(project / ".doggies" / "settings.json")["project"]["connectors"]["beta"]
    assert stored == {"channel": "C1", "broadcast": True}


@pytest.mark.parametrize(
    "args,message",
    [
        (("connectors.beta.token", "x", "--layer", "project", "--force"), "org 層に宣言"),
        (("project.connectors.beta.channel", "x", "--layer", "user"), "層にだけ置けます"),
        (("project.connectors.beta.broadcast", "maybe"), "boolean"),
        (("connectors.nobody.token", "x"), "未知の key"),
    ],
)
def test_set_rejects_other_layers_types_and_undeclared_keys(project, args, message):
    result = _run("project", "settings", "set", str(project), *args)
    assert result.exit_code == 1
    assert message in result.output


def test_org_setting_without_org_goes_to_default_org(tmp_path, project):
    """org を指定していない案件の org 層の項目は既定の所属に保存し、user 層は変えない（#3147 AC-5）。"""
    solo = tmp_path / "solo"
    (solo / "0_KeyContext").mkdir(parents=True)
    add_project(solo)
    result = _run("project", "settings", "set", str(solo), "connectors.beta.token", "default-token-2468")
    assert result.exit_code == 0, result.output
    assert (
        _read(org_storage_dir(DEFAULT_ORG_ID) / "settings.json")["connectors"]["beta"]["token"] == "default-token-2468"
    )
    assert not _user_file().exists()
    got = json.loads(_run("project", "settings", "get", str(solo), "connectors.beta.token", "--json").output)
    assert got["payload"]["source"] == f"org:{DEFAULT_ORG_ID}"
    from doggies.services.connector_settings import org_group

    assert org_group(solo, "beta").home == "org"  # 一式の置き場が既定の所属に切り替わる


def test_org_setting_on_unregistered_folder_needs_registration(tmp_path, project):
    """どの登録案件の配下でもないフォルダには org 層の項目を置けない（#3147）。"""
    loose = tmp_path / "loose"
    (loose / "0_KeyContext").mkdir(parents=True)
    result = _run("project", "settings", "set", str(loose), "connectors.beta.token", "x")
    assert result.exit_code == 1 and "--layer user" in result.output and "connector setup beta" in result.output
    assert not (org_storage_dir(DEFAULT_ORG_ID) / "settings.json").exists()


def test_secret_org_setting_can_go_to_user_layer(tmp_path, project):
    """秘密の org 層の項目だけ --layer user に置ける。org 未紐付けの project でも使える（#2617 AC-3）。"""
    solo = tmp_path / "solo"
    (solo / "0_KeyContext").mkdir(parents=True)
    add_project(solo)
    result = _run(
        "project", "settings", "set", str(solo), "connectors.beta.token", "user-token-9876", "--layer", "user"
    )
    assert result.exit_code == 0, result.output
    assert _read(user_config_dir() / "settings.json")["connectors"]["beta"]["token"] == "user-token-9876"
    got = json.loads(_run("project", "settings", "get", str(solo), "connectors.beta.token", "--json").output)
    assert (got["payload"]["value"], got["payload"]["source"]) == ("user-token-9876", "user")
    by_layer = json.loads(_run("project", "settings", "list", str(solo), "--layer", "user", "--json").output)
    assert by_layer["payload"]["settings"]["connectors.beta.token"] == "***9876"
    # org に置いた値があれば org が勝つ
    _run("project", "settings", "set", str(project), "connectors.beta.token", "org-token-1111")
    org = json.loads(_run("project", "settings", "get", str(project), "connectors.beta.token", "--json").output)
    assert org["payload"]["value"] == "org-token-1111" and org["payload"]["source"].startswith("org:")


def test_get_and_list_read_the_declared_layer(project):
    _run("project", "settings", "set", str(project), "connectors.beta.token", "org-token-1234")
    # project 層に手で書かれた同名キーは表示にも使わない（通知も使わない）。
    (project / ".doggies").mkdir(exist_ok=True)
    (project / ".doggies" / "settings.json").write_text(
        json.dumps({"connectors": {"beta": {"token": "project-token"}}}), encoding="utf-8"
    )
    got = _run("project", "settings", "get", str(project), "connectors.beta.token")
    assert got.output.strip() == "org-token-1234"
    listed = json.loads(_run("project", "settings", "list", str(project), "--json").output)["payload"]["settings"]
    assert listed["connectors.beta.token"] == "***1234"
    assert listed["project.connectors.beta.channel"] is None


def _configure(project: Path, record: Path) -> None:
    for key, value in (
        ("connectors.beta.token", "s3cret-token"),
        ("project.connectors.beta.channel", "C1"),
        ("project.connectors.beta.record", str(record)),
        ("project.connectors.other.room", "R1"),
        ("project.connectors.other.record", str(record)),
    ):
        assert _run("project", "settings", "set", str(project), key, value).exit_code == 0


@pytest.mark.parametrize("flag,post", [((), True), (("--no-post",), False)])
def test_connector_test_sends_only_to_the_named_connector(project, tmp_path, flag, post):
    record = tmp_path / "record.jsonl"
    _configure(project, record)
    result = _run("connector", "test", "beta", "--dir", str(project), *flag)
    assert result.exit_code == 0, result.output
    assert "疎通確認に成功" in result.output
    (call,) = [json.loads(line) for line in record.read_text().splitlines()]
    assert call["request"]["operation"] == "test"
    assert call["request"]["args"] == {"post": post}
    assert call["request"]["settings"]["token"] == "s3cret-token"
    logs = list((project_logs(project) / "connector").glob("*-test-beta/events.jsonl"))
    assert len(logs) == 1
    text = logs[0].read_text()
    assert "connector_test" in text and "connector_call" in text and "s3cret-token" not in text


def test_connector_test_explains_missing_settings_without_launching(project, tmp_path):
    result = _run("connector", "test", "beta", "--dir", str(project), "--json")
    assert result.exit_code == 1
    payload = json.loads(result.output)["payload"]
    assert payload["detail_code"] == "missing_settings"
    assert "project.connectors.beta.channel" in payload["message"]


def test_connector_test_reports_failure_code(project, tmp_path):
    _configure(project, tmp_path / "record.jsonl")
    entry = project.parent / "home" / ".doggies" / "connectors" / "beta" / "connector.py"
    entry.write_text("import sys\nsys.exit(4)\n", encoding="utf-8")
    result = _run("connector", "test", "beta", "--dir", str(project), "--json")
    assert result.exit_code == 1
    assert json.loads(result.output)["payload"]["detail_code"] == "crashed"


def test_connector_test_unknown_name(project):
    result = _run("connector", "test", "nope", "--dir", str(project))
    assert result.exit_code == 1 and "導入されていません" in result.output


def test_connector_test_refuses_inside_the_cage(project, monkeypatch):
    monkeypatch.setattr("doggies.services.confinement.is_confined", lambda: True)
    result = _run("connector", "test", "beta", "--dir", str(project), "--json")
    assert result.exit_code == 1
    assert json.loads(result.output)["payload"]["detail_code"] == "confined"


# --- desktop の入力欄の材料（#2611）---


def test_connector_list_declares_settings_without_values_or_legacy(project):
    """[LOGIC] AC-1: 宣言（key・型・層・必須・secret・説明）だけを出し、既存の ``settings`` は名前の配列のまま。"""
    _run("project", "settings", "set", str(project), "connectors.beta.token", "xoxb-very-secret")
    result = _run("connector", "list", "--json")
    assert "xoxb-very-secret" not in result.output
    listed = json.loads(result.stdout.splitlines()[-1])["payload"]["connectors"]
    beta = next(c for c in listed if c["name"] == "beta")
    assert beta["settings"] == ["broadcast", "channel", "record", "token"]
    by_name = {d["name"]: d for d in beta["declared_settings"]}
    assert by_name["token"] == {
        "key": "connectors.beta.token",
        "name": "token",
        "type": "string",
        "layer": "org",
        "required": True,
        "secret": True,
        "description": "",
    }
    assert by_name["broadcast"]["key"] == "project.connectors.beta.broadcast"
    assert (by_name["broadcast"]["type"], by_name["broadcast"]["required"]) == ("boolean", False)
    assert all("legacy" not in d and "value" not in d for d in beta["declared_settings"])


def _write_legacy_channel(project: Path) -> None:
    (project / ".doggies").mkdir(exist_ok=True)
    (project / ".doggies" / "settings.json").write_text(
        json.dumps({"project": {"slack": {"channel": {"id": "C-OLD"}}}}), encoding="utf-8"
    )


def test_list_names_the_install_command_for_left_over_settings(project):
    """[LOGIC] AC-2: 旧設定を引き継ぐ connector が無ければ、本体の移行表の導入コマンドを返す。"""
    _write_legacy_channel(project)
    payload = json.loads(_run("project", "settings", "list", str(project), "--json").output)["payload"]
    [missing] = payload["missing_connectors"]
    assert missing["provider"] == "slack"
    assert missing["keys"] == ["project.slack.channel.id"]
    assert missing["install"].startswith("doggies connector add ")
    # 層を指定した一覧は「その層の中身」なので案内を混ぜない。
    layered = json.loads(_run("project", "settings", "list", str(project), "--layer", "project", "--json").output)
    assert "missing_connectors" not in layered["payload"]


def test_list_omits_install_command_once_a_connector_covers_the_legacy_key(project, home):
    fake_connector.install(
        home / ".doggies" / "connectors",
        "chat",
        {"channel": {**setting("project"), "legacy": ["project.slack.channel.id"]}},
    )
    _write_legacy_channel(project)
    payload = json.loads(_run("project", "settings", "list", str(project), "--json").output)["payload"]
    assert "missing_connectors" not in payload
    assert payload["legacy_sources"]["project.connectors.chat.channel"].startswith("legacy:")


def test_set_reads_the_value_from_stdin(project):
    """[LOGIC] AC-10: secret を引数に載せずに保存でき、出力は伏せ字。"""
    result = CliRunner().invoke(
        cli,
        ["project", "settings", "set", str(project), "connectors.beta.token", "--value-stdin", "--json"],
        input="xoxb-from-stdin\n",
    )
    assert result.exit_code == 0, result.output
    assert "xoxb-from-stdin" not in result.output
    assert _read(_org_file())["connectors"]["beta"]["token"] == "xoxb-from-stdin"


@pytest.mark.parametrize("extra", [("x", "--value-stdin"), ()])
def test_set_needs_exactly_one_value_source(project, extra):
    result = CliRunner().invoke(cli, ["project", "settings", "set", str(project), "connectors.beta.token", *extra])
    assert result.exit_code == 2
    assert "--value-stdin" in result.output


# ---------------------------------------------------------------------------
# connector setup（#2617 AC-4・AC-5・AC-7）
# ---------------------------------------------------------------------------


@pytest.fixture
def answers(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    """setup の問いへの答え。秘密は getpass、それ以外は input に、問われた順で渡す。"""
    queues: dict[str, list[str]] = {"secret": [], "plain": []}
    monkeypatch.setattr("doggies.commands.connector._stdin_is_tty", lambda: True)
    monkeypatch.setattr("getpass.getpass", lambda prompt="": queues["secret"].pop(0))
    monkeypatch.setattr("builtins.input", lambda prompt="": queues["plain"].pop(0))
    return queues


def _setup(project: Path, *, to_org: bool = False, ask_all: bool = False) -> int:
    from doggies.commands.connector import run_setup

    return run_setup("beta", project, to_org=to_org, ask_all=ask_all)


def _setup_record(project: Path) -> dict[str, Any]:
    (log,) = (project_logs(project) / "connector").glob("*-setup-beta/events.jsonl")
    events = [json.loads(line) for line in log.read_text().splitlines()]
    return next(e["payload"] for e in events if e["event"] == "connector_setup")


def _user_file() -> Path:
    return user_config_dir() / "settings.json"


def test_setup_asks_only_missing_items_and_saves_token_to_user_layer(project, tmp_path, answers, capsys):
    record = tmp_path / "record.jsonl"
    _run("project", "settings", "set", str(project), "project.connectors.beta.record", str(record))
    answers["secret"].append("xoxb-user-token-4321")
    answers["plain"].append("C9")
    assert _setup(project) == 0
    assert _read(_user_file())["connectors"]["beta"]["token"] == "xoxb-user-token-4321"
    assert not _org_file().exists()
    assert _read(project / ".doggies" / "settings.json")["project"]["connectors"]["beta"]["channel"] == "C9"
    (call,) = [json.loads(line) for line in record.read_text().splitlines()]
    assert (call["request"]["operation"], call["request"]["args"]) == ("test", {"post": False})
    out = capsys.readouterr().out
    assert "疎通確認に成功" in out and "xoxb-user-token-4321" not in out
    got = _setup_record(project)
    assert got["outcome"] == "completed" and got["test"] == "ok"
    assert got["asked"] == ["project.connectors.beta.channel", "connectors.beta.token"]  # 宣言のキーの昇順
    assert got["saved"] == [
        {"key": "project.connectors.beta.channel", "layer": "project"},
        {"key": "connectors.beta.token", "layer": "user"},
    ]
    log_dir = next((project_logs(project) / "connector").glob("*-setup-beta"))
    assert all("xoxb-user-token-4321" not in p.read_text() for p in log_dir.rglob("*") if p.is_file())
    assert "connector_call" in (log_dir / "events.jsonl").read_text()  # 疎通確認も同じ RunLog


def test_setup_skips_resolved_items_and_org_flag_saves_to_org(project, answers):
    _run("project", "settings", "set", str(project), "project.connectors.beta.channel", "C1")
    answers["secret"].append("org-token-0000")
    assert _setup(project, to_org=True) == 0
    assert _read(_org_file())["connectors"]["beta"]["token"] == "org-token-0000"
    got = _setup_record(project)
    assert got["asked"] == ["connectors.beta.token"]
    assert {"key": "project.connectors.beta.channel", "reason": "resolved", "source": "project"} in got["skipped"]
    assert got["saved"] == [{"key": "connectors.beta.token", "layer": "org"}]


def test_setup_does_not_ask_what_a_nearer_layer_decides(project, home, answers, capsys):
    """user 層に入れても、より近い旧キー（org 層）で決まっている token は聞かない（#2617 D4）。"""
    _run("project", "settings", "set", str(project), "project.connectors.beta.channel", "C1")
    manifest_path = home / ".doggies" / "connectors" / "beta" / "connector.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["settings"]["token"]["legacy"] = ["env.OLD_TOKEN"]
    manifest_path.write_text(json.dumps(manifest))
    _org_file().parent.mkdir(parents=True, exist_ok=True)
    _org_file().write_text(json.dumps({"env": {"OLD_TOKEN": "old-org-token"}}), encoding="utf-8")
    answers["plain"].extend(["", "", ""])  # --all は任意の項目も聞く（空で飛ばす）
    assert _setup(project, ask_all=True) == 0
    assert "user 層に入れても効きません" in capsys.readouterr().out.replace("\n", "")
    got = _setup_record(project)
    assert {"key": "connectors.beta.token", "reason": "shadowed", "source": "legacy:env.OLD_TOKEN@org:acme"} in got[
        "skipped"
    ]
    assert "connectors.beta.token" not in got["asked"] and not _user_file().exists()


def test_setup_saves_to_org_when_the_set_lives_there(project, answers):
    """org で空文字にして止めた token も、一式の置き場が org なので聞いて org に保存する（#2624 AC-3/AC-5）。"""
    _run("project", "settings", "set", str(project), "project.connectors.beta.channel", "C1")
    _org_file().parent.mkdir(parents=True, exist_ok=True)
    _org_file().write_text(json.dumps({"connectors": {"beta": {"token": ""}}}), encoding="utf-8")
    answers["secret"].append("org-token-2222")
    assert _setup(project) == 0
    assert _read(_org_file())["connectors"]["beta"]["token"] == "org-token-2222"
    assert not _user_file().exists()
    got = _setup_record(project)
    assert (got["org_group"], got["saved"]) == ("org", [{"key": "connectors.beta.token", "layer": "org"}])


def test_setup_with_org_moves_the_whole_set_from_user(project, answers, monkeypatch):
    """user 層に一式があり --org で移すときは、設定済みでも org 層の必須の項目をすべて聞く（#2624 D5）。"""
    _run("project", "settings", "set", str(project), "project.connectors.beta.channel", "C1")
    _run("project", "settings", "set", str(project), "connectors.beta.token", "user-token", "--layer=user")
    answers["secret"].append("org-token-3333")
    assert _setup(project, to_org=True) == 0
    assert _read(_org_file())["connectors"]["beta"]["token"] == "org-token-3333"
    got = _setup_record(project)
    assert got["asked"] == ["connectors.beta.token"]  # channel（project 層）は設定済みのまま
    assert got["org_group"] == "org"


def test_set_refuses_to_split_the_org_set(project):
    """一式のほかのキーが別の層にあると、--force なしでは書かない（#2624 AC-4）。"""
    fake_connector.install(
        Path.home() / ".doggies" / "connectors",
        "works",
        {"client_id": setting("org"), "client_secret": setting("org", secret=True)},
    )
    assert (
        _run("project", "settings", "set", str(project), "connectors.works.client_id", "app", "--layer=user").exit_code
        == 0
    )
    split = _run("project", "settings", "set", str(project), "connectors.works.client_secret", "s3cret")
    assert split.exit_code == 1 and "一式が分かれます" in split.output.replace("\n", "")
    assert not _org_file().exists()
    assert (
        _run(
            "project", "settings", "set", str(project), "connectors.works.client_secret", "s3cret", "--layer=user"
        ).exit_code
        == 0
    )
    forced = _run("project", "settings", "set", str(project), "connectors.works.client_secret", "x", "--force")
    assert forced.exit_code == 0 and _read(_org_file())["connectors"]["works"] == {"client_secret": "x"}


def test_setup_without_a_terminal_writes_nothing(project, monkeypatch):
    result = _run("connector", "setup", "beta", "--dir", str(project))
    assert result.exit_code == 1 and "何も保存していません" in result.output
    assert not _user_file().exists() and not (project / ".doggies" / "settings.json").exists()
    assert _setup_record(project)["outcome"] == "not_tty"


def test_setup_with_org_flag_on_unregistered_folder_writes_nothing(tmp_path, project, answers):
    solo = tmp_path / "solo"
    (solo / "0_KeyContext").mkdir(parents=True)  # レジストリに登録しない（#3147 以降、未登録だけが止まる）
    assert _setup(solo, to_org=True) == 1
    assert not _user_file().exists()
    got = _setup_record(solo)
    assert (got["outcome"], got["asked"]) == ("org_unlinked", [])


def test_setup_records_an_abort(project, answers, monkeypatch):
    def interrupt(prompt: str = "") -> str:
        raise KeyboardInterrupt

    monkeypatch.setattr("getpass.getpass", interrupt)
    _run("project", "settings", "set", str(project), "project.connectors.beta.channel", "C1")
    assert _setup(project) == 130
    got = _setup_record(project)
    assert (got["outcome"], got["asked"], got["saved"]) == ("aborted", ["connectors.beta.token"], [])


def test_setup_in_one_project_does_not_change_other_projects(tmp_path, project, answers, home):
    """B で user 層に token を置いても、org の新キーや旧キーで token を持つ project の値と由来は変わらない（AC-7）。"""
    from doggies.services.connector_settings import resolve
    from doggies.services.connector_store import inspect_entry

    a1 = project  # org acme（新キー）
    _run("project", "settings", "set", str(a1), "connectors.beta.token", "acme-token")
    _run("project", "settings", "set", str(a1), "project.connectors.beta.channel", "C-A1")
    manifest_path = home / ".doggies" / "connectors" / "beta" / "connector.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["settings"]["token"]["legacy"] = ["env.OLD_TOKEN"]
    manifest_path.write_text(json.dumps(manifest))
    entry = inspect_entry(home / ".doggies" / "connectors" / "beta")
    projects: dict[str, Path] = {}
    for name, org in (("A2", "zeta"), ("B", "")):
        path = tmp_path / name
        (path / "0_KeyContext").mkdir(parents=True)
        add_project(path, org_id=org)
        _run("project", "settings", "set", str(path), "project.connectors.beta.channel", f"C-{name}")
        projects[name] = path
    org_storage_dir("zeta").mkdir(parents=True, exist_ok=True)
    (org_storage_dir("zeta") / "settings.json").write_text(json.dumps({"env": {"OLD_TOKEN": "zeta-old"}}))

    def snapshot() -> dict[str, tuple[Any, Any]]:
        out = {}
        for name, path in (("A1", a1), ("A2", projects["A2"])):
            r = resolve(path, entry)
            out[name] = (r.values.get("token"), r.sources.get("connectors.beta.token"))
        return out

    before = snapshot()
    assert before == {"A1": ("acme-token", "org:acme"), "A2": ("zeta-old", "legacy:env.OLD_TOKEN@org:zeta")}
    answers["secret"].append("shared-user-token")
    _setup(projects["B"])
    assert snapshot() == before
    b = resolve(projects["B"], entry)
    assert (b.values["token"], b.sources["connectors.beta.token"]) == ("shared-user-token", "user")


# ---------------------------------------------------------------------------
# #3506: login を宣言した connector は setup の中でログインの操作を起動する
# ---------------------------------------------------------------------------


def _login_connector(home: Path) -> Path:
    return fake_connector.install(
        home / ".doggies" / "connectors", "meet", {}, provides=["meeting_session"], login=True
    )


def _meet_record(project: Path) -> dict[str, Any]:
    (log,) = (project_logs(project) / "connector").glob("*-setup-meet/events.jsonl")
    events = [json.loads(line) for line in log.read_text().splitlines()]
    return next(e["payload"] for e in events if e["event"] == "connector_setup")


def test_setup_runs_login_without_asking_and_then_tests(project, home, answers, capsys):
    from doggies.commands.connector import run_setup

    _login_connector(home)
    assert run_setup("meet", project, to_org=False, ask_all=False) == 0
    got = _meet_record(project)
    assert (got["outcome"], got["login"], got["test"], got["asked"]) == ("completed", "ok", "ok", [])
    assert (home / ".doggies" / "connector-data" / "meet" / "session.json").is_file()
    out = capsys.readouterr().out
    assert "ログインしました" in out and "secret-cookie-value" not in out


@pytest.mark.parametrize(
    ("mode", "code", "shown"),
    [("nodep", "dependency_missing", "uv sync --extra browser"), ("cancel", "cancelled", "ログインを中止しました")],
)
def test_setup_reports_login_failures_by_class(project, home, answers, capsys, mode, code, shown):
    from doggies.commands.connector import run_setup

    _login_connector(home)
    data_dir = home / ".doggies" / "connector-data" / "meet"
    data_dir.mkdir(parents=True)
    (data_dir / "login_mode").write_text(mode)
    assert run_setup("meet", project, to_org=False, ask_all=False) == 1
    got = _meet_record(project)
    assert (got["outcome"], got["login"], got["test"]) == ("login_failed", code, None)
    assert shown in capsys.readouterr().out
    assert not (data_dir / "session.json").exists()


def test_set_reads_a_japanese_value_from_a_cp932_stdin(project):
    """[LOGIC][MUTATING] #22 AC-3: 標準入力の既定が cp932 でも、UTF-8 で渡した日本語の値が化けずに保存される。"""
    value = "日本語の値"
    result = CliRunner(charset="cp932").invoke(
        cli,
        ["project", "settings", "set", str(project), "connectors.beta.token", "--value-stdin", "--json"],
        input=(value + "\n").encode("utf-8"),
    )
    assert result.exit_code == 0, result.output
    assert _read(_org_file())["connectors"]["beta"]["token"] == value
