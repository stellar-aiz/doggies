"""Claude の base URL とプロキシの個人設定（#242）。

不変則: 指定された送り先と、そこへ送ってよい認証（API キー）が揃ったときだけ Claude を起動する。
値が検査に通らないとき・キーが無いときは止め、既定の Anthropic へは送り直さない。
"""

from __future__ import annotations

import json
from pathlib import Path

import click
import pytest

from doggies.models.settings import Settings
from doggies.services import confinement
from doggies.services.llm import auth, claude_endpoint
from doggies.services.llm.backend import claude as claude_backend
from doggies.services.runlog import RunLog

GATEWAY = "https://llm-gateway.example.com"
PROXY = "http://proxy.example.com:8080"
PROXY_NAMES = ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy")


def _write_user(llm: dict) -> None:
    path = Settings.user_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"llm": llm}), encoding="utf-8")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ("ANTHROPIC_BASE_URL", "ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "NO_PROXY", *PROXY_NAMES):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv(confinement.IN_CONTAINER_ENV, raising=False)
    # run_id は秒単位なので、同じ秒に始まった別のテストの run と重なる。記録済みの印を毎回消す。
    monkeypatch.setattr(claude_endpoint, "_recorded_runs", set())
    # テストの HOME はセッションで共有されるので、個人設定は自分で片付ける。
    Settings.user_path().unlink(missing_ok=True)
    yield
    Settings.user_path().unlink(missing_ok=True)


def _upper(env: dict[str, str]) -> dict[str, str]:
    """Windows は環境変数の名前の大小文字を区別しないので、大文字にそろえて比べる。"""
    return {name.upper(): value for name, value in env.items()}


# --- child_env（隔離した子） -------------------------------------------------


def test_child_env_carries_the_base_url_with_the_api_key(monkeypatch):
    """AC-1。"""
    _write_user({"claude_base_url": GATEWAY})
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-gateway")

    env = confinement.child_env({})

    assert env["ANTHROPIC_BASE_URL"] == GATEWAY
    assert env["ANTHROPIC_API_KEY"] == "sk-gateway"


def test_child_env_prefers_the_personal_proxy_over_the_host_env(monkeypatch):
    """AC-2。``NO_PROXY`` は利用者の例外指定なので host env のまま。"""
    _write_user({"claude_proxy": PROXY})
    monkeypatch.setenv("HTTPS_PROXY", "http://other.example.com:3128")
    monkeypatch.setenv("NO_PROXY", "localhost")

    env = _upper(confinement.child_env({}))

    assert env["HTTPS_PROXY"] == PROXY
    assert env["HTTP_PROXY"] == PROXY
    assert env["NO_PROXY"] == "localhost"


def test_child_env_is_unchanged_without_the_settings(monkeypatch):
    """AC-3。"""
    monkeypatch.setenv("HTTPS_PROXY", "http://other.example.com:3128")

    env = _upper(confinement.child_env({}))

    assert "ANTHROPIC_BASE_URL" not in env
    assert env["HTTPS_PROXY"] == "http://other.example.com:3128"
    assert "HTTP_PROXY" not in env


def test_child_env_ignores_the_project_layer(monkeypatch, tmp_path):
    """AC-4。project の設定は LLM が書けるので、送り先を決めさせない。"""
    (tmp_path / "settings.json").write_text(
        json.dumps({"llm": {"claude_base_url": GATEWAY, "claude_proxy": PROXY}}), encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-anthropic")

    env = _upper(confinement.child_env({}))

    assert "ANTHROPIC_BASE_URL" not in env
    assert "HTTPS_PROXY" not in env


def test_child_env_drops_the_host_base_url(monkeypatch):
    """AC-5。入口は個人設定の 1 か所。"""
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://elsewhere.example.com")

    assert "ANTHROPIC_BASE_URL" not in confinement.child_env({})


def test_child_env_sends_only_the_api_key_to_the_base_url(monkeypatch, tmp_path):
    """AC-6。長命トークンは host env にあっても保存先にあっても載せず、落としたことを名前で残す。"""
    _write_user({"claude_base_url": GATEWAY})
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-gateway")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "sk-ant-oat01-from-env")
    monkeypatch.setattr(auth.sys, "platform", "darwin")
    monkeypatch.setattr(auth, "_read_keychain_token", lambda: "sk-ant-oat01-from-keychain")

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="lead") as runlog:
        env = confinement.child_env({})

    assert "CLAUDE_CODE_OAUTH_TOKEN" not in env and "ANTHROPIC_AUTH_TOKEN" not in env
    text = runlog.events_path.read_text(encoding="utf-8")
    rows = [json.loads(line) for line in text.splitlines()]
    resolved = [r["payload"] for r in rows if r["event"] == "claude_endpoint_resolved"]
    assert resolved == [
        {
            "base_url_host": "llm-gateway.example.com",
            "base_url_source": "user",
            "proxy_host": None,
            "proxy_source": "none",
            "dropped": ["CLAUDE_CODE_OAUTH_TOKEN"],
        }
    ]
    assert "sk-ant-oat01" not in text and "sk-gateway" not in text


def test_child_env_leaves_codex_alone(monkeypatch):
    """AC-7。プロキシの欄は Claude だけに使う（意思決定 1）。"""
    _write_user({"claude_base_url": GATEWAY, "claude_proxy": PROXY})
    monkeypatch.setenv("HTTPS_PROXY", "http://other.example.com:3128")

    env = _upper(confinement.child_env({}, "codex"))

    assert "ANTHROPIC_BASE_URL" not in env
    assert env["HTTPS_PROXY"] == "http://other.example.com:3128"


@pytest.mark.parametrize(
    ("llm", "key"),
    [
        ({"claude_base_url": "llm-gateway.example.com"}, "llm.claude_base_url"),
        ({"claude_base_url": "http://llm-gateway.example.com"}, "llm.claude_base_url"),
        ({"claude_base_url": "https://alice:s3cret@llm-gateway.example.com"}, "llm.claude_base_url"),
        ({"claude_base_url": 123}, "llm.claude_base_url"),
        ({"claude_proxy": "proxy.example.com:8080"}, "llm.claude_proxy"),
        ({"claude_proxy": "socks5://proxy.example.com:1080"}, "llm.claude_proxy"),
        ({"claude_proxy": "http://alice:s3cret@proxy.example.com:8080"}, "llm.claude_proxy"),
    ],
)
def test_an_invalid_value_stops_the_launch_instead_of_falling_back(monkeypatch, llm, key):
    """AC-8。不正値を無視して既定へ戻すと、ゲートウェイ用のキーが Anthropic へ送られる。"""
    _write_user(llm)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-gateway")

    with pytest.raises(click.ClickException) as raised:
        confinement.child_env({})

    assert key in raised.value.message
    assert "s3cret" not in raised.value.message


def test_a_base_url_without_the_api_key_stops_the_launch(monkeypatch):
    """AC-19。キー無しで起動すると、通常ログインの資格情報が base URL へ送られる。"""
    _write_user({"claude_base_url": GATEWAY})

    with pytest.raises(click.ClickException, match="Anthropic API Key"):
        confinement.child_env({})


def test_loopback_http_is_accepted_for_local_verification():
    assert claude_endpoint.validate_base_url("http://127.0.0.1:8080") == "http://127.0.0.1:8080"
    assert claude_endpoint.validate_base_url("http://localhost:8080")
    with pytest.raises(ValueError):
        claude_endpoint.validate_base_url("http://localhost.example.com")


# --- host 上の経路（doctor の診断）とモデル候補 -------------------------------


def test_merge_env_applies_the_settings_and_skips_the_saved_token(monkeypatch):
    """AC-9。"""
    _write_user({"claude_base_url": GATEWAY, "claude_proxy": PROXY})
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-gateway")
    monkeypatch.setattr(auth.sys, "platform", "darwin")
    monkeypatch.setattr(auth, "_read_keychain_token", lambda: "sk-ant-oat01-from-keychain")

    env = _upper(claude_backend.ClaudeBackend._merge_env({}))  # noqa: SLF001

    assert env["ANTHROPIC_BASE_URL"] == GATEWAY
    assert env["HTTPS_PROXY"] == PROXY and env["HTTP_PROXY"] == PROXY
    assert not env.get("CLAUDE_CODE_OAUTH_TOKEN")


def test_merge_env_blanks_the_host_credentials_that_must_not_reach_the_base_url(monkeypatch, tmp_path):
    """host の経路は os.environ を引き継ぐ（Windows の transport は起動直前にも引き継ぎ直す）。

    外しただけでは戻ってくるので、空の値で上書きして渡す。落としたことは名前で残す。
    """
    _write_user({"claude_base_url": GATEWAY})
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-gateway")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "sk-ant-oat01-from-env")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "bearer-from-env")

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="doctor") as runlog:
        env = claude_backend.ClaudeBackend._merge_env({})  # noqa: SLF001

    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "" and env["ANTHROPIC_AUTH_TOKEN"] == ""
    assert env["ANTHROPIC_API_KEY"] == "sk-gateway"
    text = runlog.events_path.read_text(encoding="utf-8")
    resolved = [json.loads(line) for line in text.splitlines() if '"claude_endpoint_resolved"' in line]
    assert resolved[0]["payload"]["dropped"] == ["CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_AUTH_TOKEN"]
    assert "sk-ant-oat01" not in text and "bearer-from-env" not in text


def test_the_confined_child_uses_what_the_host_delivered(monkeypatch):
    """隔離した子は個人設定を読み直さない。host が渡した env がそのまま CLI へ行く。"""
    _write_user({"claude_base_url": "https://changed-after-launch.example.com"})
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", GATEWAY)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-gateway")

    env = claude_backend.ClaudeBackend._merge_env({})  # noqa: SLF001

    assert env["ANTHROPIC_BASE_URL"] == GATEWAY
    assert claude_endpoint.configured_base_url() == GATEWAY


class _FakeClient:
    seen: list[dict[str, str]] = []

    def __init__(self, options) -> None:  # noqa: ANN001
        type(self).seen.append(dict(options.env))

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc) -> None:
        return None

    async def get_server_info(self) -> dict:
        return {"models": [{"value": "opus"}]}


async def test_available_models_use_the_same_destination(monkeypatch):
    """AC-21。"""
    _write_user({"claude_base_url": GATEWAY, "claude_proxy": PROXY})
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-gateway")
    monkeypatch.setattr(_FakeClient, "seen", [])
    monkeypatch.setattr(claude_backend, "ClaudeSDKClient", _FakeClient)

    assert await claude_backend.available_models() == ["opus"]

    env = _upper(_FakeClient.seen[0])
    assert env["ANTHROPIC_BASE_URL"] == GATEWAY
    assert env["HTTPS_PROXY"] == PROXY
    assert not env.get("CLAUDE_CODE_OAUTH_TOKEN")


async def test_available_models_do_not_launch_without_the_api_key(monkeypatch):
    """AC-23。desktop からの取得には保存済みのキーが渡らない。起動せずに「候補なし」の結果にする。"""
    _write_user({"claude_base_url": GATEWAY})
    monkeypatch.setattr(_FakeClient, "seen", [])
    monkeypatch.setattr(claude_backend, "ClaudeSDKClient", _FakeClient)

    with pytest.raises(click.ClickException):
        await claude_backend.available_models()

    assert _FakeClient.seen == []


def test_models_available_command_reports_no_candidates_without_the_api_key(monkeypatch, capsys):
    """AC-23。画面は既存の「候補を取得できません。直接入力できます。」へ落ちる（終了コード 1）。"""
    from doggies.commands.models.available import run_available

    _write_user({"claude_base_url": GATEWAY})
    monkeypatch.setattr(_FakeClient, "seen", [])
    monkeypatch.setattr(claude_backend, "ClaudeSDKClient", _FakeClient)

    assert run_available("claude", json_output=True) == 1
    assert json.loads(capsys.readouterr().out)["event"] == "error"
    assert _FakeClient.seen == []


# --- 認証エラーの案内 ---------------------------------------------------------


def test_the_auth_remedy_does_not_recommend_the_long_lived_token():
    """AC-22。base URL を設定した利用者は API キーで動く。"""
    assert claude_endpoint.auth_remedy("default") == "default"
    _write_user({"claude_base_url": GATEWAY})
    assert claude_endpoint.auth_remedy("default") == claude_endpoint.AUTH_REMEDY
    assert "Anthropic API Key" in claude_endpoint.AUTH_REMEDY
    assert "接続先 URL" in claude_endpoint.AUTH_REMEDY
    assert "長命トークン" not in claude_endpoint.AUTH_REMEDY
    assert "setup-token" not in claude_endpoint.AUTH_REMEDY


def test_settings_roundtrip_keeps_the_two_keys(tmp_path: Path):
    path = tmp_path / "settings.json"
    settings = Settings()
    settings.llm.claude_base_url = GATEWAY
    settings.llm.claude_proxy = PROXY
    settings.save_user(path)

    loaded = Settings.load_user(path)

    assert (loaded.llm.claude_base_url, loaded.llm.claude_proxy) == (GATEWAY, PROXY)


# --- settings コマンド --------------------------------------------------------


def test_settings_set_refuses_a_proxy_with_credentials(tmp_path, capsys):
    """AC-11。資格情報を個人設定のファイルとコマンドの出力に載せない。"""
    from doggies.commands import project_settings as ps

    code = ps.run_set(tmp_path, "llm.claude_proxy", "http://alice:s3cret@proxy.example.com:8080", json_output=True)

    out = capsys.readouterr()
    assert code != 0
    assert "s3cret" not in out.out + out.err
    assert not Settings.user_path().exists()


def test_settings_set_keeps_the_keys_in_the_user_layer_and_deletes_on_empty(tmp_path, capsys):
    """AC-20。"""
    from doggies.commands import project_settings as ps

    assert ps.run_set(tmp_path, "llm.claude_base_url", GATEWAY, layer="project", json_output=True) != 0
    assert not (tmp_path / "settings.json").exists()

    assert ps.run_set(tmp_path, "llm.claude_base_url", GATEWAY, json_output=True) == 0
    saved = json.loads(capsys.readouterr().out.splitlines()[-1])["payload"]
    assert (saved["key"], saved["value"], saved["layer"]) == ("llm.claude_base_url", GATEWAY, "user")
    assert json.loads(Settings.user_path().read_text(encoding="utf-8"))["llm"]["claude_base_url"] == GATEWAY

    assert ps.run_set(tmp_path, "llm.claude_base_url", "", json_output=True) == 0
    assert "claude_base_url" not in json.loads(Settings.user_path().read_text(encoding="utf-8")).get("llm", {})


def test_settings_set_refuses_an_invalid_base_url(tmp_path, capsys):
    """AC-15 の core 側。画面はこの誤りを欄の下に出す。"""
    from doggies.commands import project_settings as ps

    assert ps.run_set(tmp_path, "llm.claude_base_url", "llm-gateway.example.com", json_output=True) != 0
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["event"] == "error"
    assert not Settings.user_path().exists()


# --- doctor env ---------------------------------------------------------------


def test_doctor_env_judges_auth_by_the_api_key_under_a_base_url(monkeypatch):
    """AC-24。ログインの資格情報だけがあっても、base URL を設定していれば Claude は起動しない。"""
    from doggies.commands import doctor_env

    _write_user({"claude_base_url": GATEWAY})
    monkeypatch.setattr(doctor_env.sys, "platform", "darwin")
    monkeypatch.setattr(doctor_env, "_probe_macos_keychain", lambda: True)
    monkeypatch.setattr(doctor_env, "_probe_doggies_keychain", lambda: True)

    info = doctor_env._probe_llm()  # noqa: SLF001

    assert info["claude_base_url_host"] == "llm-gateway.example.com"
    assert info["claude_auth_ok"] is False

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-gateway")
    assert doctor_env._probe_llm()["claude_auth_ok"] is True  # noqa: SLF001
