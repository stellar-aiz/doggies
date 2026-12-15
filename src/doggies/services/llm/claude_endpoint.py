"""Claude の base URL とプロキシの個人設定を解決し、Claude を起動する env へ載せる（#242）。

社内の LLM ゲートウェイ経由でしか Claude を使えない利用者のための入口。設定は個人設定
（``llm.claude_base_url`` / ``llm.claude_proxy``）からだけ読む。project 設定は LLM が書き換え
られるので、そこから読むとプロンプトと API キーの送り先を LLM が変えられる（憲章 1）。

**不変則: 指定された送り先と、そこへ送ってよい認証が揃ったときだけ Claude を起動する。**

- base URL があるあいだ、送る認証は ``ANTHROPIC_API_KEY`` だけ。長命トークンは載せず、
  キーが無ければ起動前に止める（キー無しで起動すると、通常ログインの資格情報が base URL へ送られる）。
- 値が検査に通らないときも止める。既定の Anthropic へは送り直さない（保存済みのキーが
  Anthropic 宛てとは限らない）。

host で解決し、隔離した子は渡された env だけを使う（``model_settings.overrides`` と同じ形）。
「接続先」は backend（claude / codex）を指す既存の語なので、ここでは base URL と呼ぶ。
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from urllib.parse import urlsplit

import click

from doggies.models.settings import Settings
from doggies.services.llm.auth import CLAUDE_OAUTH_TOKEN_ENV, claude_oauth_token_env
from doggies.services.runlog import current_runlog

BASE_URL_KEY = "llm.claude_base_url"
PROXY_KEY = "llm.claude_proxy"

BASE_URL_ENV = "ANTHROPIC_BASE_URL"
API_KEY_ENV = "ANTHROPIC_API_KEY"
#: base URL へ送らない認証の名前。長命トークンと、CLI が Bearer として送る ``ANTHROPIC_AUTH_TOKEN``。
#: host の経路は ``os.environ`` を丸ごと引き継ぐ（Windows の transport は起動直前にも引き継ぎ直す）ので、
#: 取り除くのではなく**空の値で上書き**して渡す。同梱 CLI は空の値を未設定として扱う。
#: allowlist で組む ``child_env`` は、空の値の名前を子へ渡す前に落とす。
FOREIGN_AUTH_ENV: tuple[str, ...] = (CLAUDE_OAUTH_TOKEN_ENV, "ANTHROPIC_AUTH_TOKEN")
#: プロキシの値を載せる名前。``ALL_PROXY`` / ``NO_PROXY`` は host env のまま（利用者の例外指定を保つ）。
PROXY_ENV: tuple[str, ...] = ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy")

#: base URL を設定しているあいだの、認証エラーの案内。長命トークンは使わないので勧めない。
AUTH_REMEDY = (
    "Claude の接続先が認証を受け付けませんでした。設定 → シークレット設定 の Anthropic API Key が"
    "その接続先のキーであること、設定 → AIプロバイダー → 高度な設定 の Claude の接続先 URL が"
    "正しいことを確認してください。"
)

_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})

#: ``claude_endpoint_resolved`` を既に書いた run（run 単位で 1 行。``claude_auth_resolved`` と同じ）。
_recorded_runs: set[str] = set()


def _checked_url(value: str, label: str, start: str, *, loopback_http_only: bool) -> str:
    """URL の検査。通らなければ利用者向けの文面で ``ValueError``。"""
    try:
        parts = urlsplit(value)
        parts.port  # noqa: B018 - 不正な port はここで ValueError
    except ValueError:
        raise ValueError(f"{label} を URL として読めません") from None
    plain_ok = parts.scheme == "http" and (not loopback_http_only or parts.hostname in _LOOPBACK_HOSTS)
    if "://" not in value or not (parts.scheme == "https" or plain_ok):
        raise ValueError(f"{label} は {start} で始まるアドレスを指定してください")
    if not parts.hostname:
        raise ValueError(f"{label} にはホスト名が要ります（例: https://llm-gateway.example.com）")
    if parts.username is not None or parts.password is not None:
        # 個人設定のファイルと settings コマンドの出力に資格情報を載せない。
        raise ValueError(f"{label} に資格情報（user:pass@）を含む URL は使えません")
    return value


def validate_base_url(value: str) -> str:
    """``llm.claude_base_url`` の検査。``http`` は自分の PC 宛て（検証用）だけ。API キーを平文で送らない。"""
    return _checked_url(value, "Claude の接続先 URL", "https://", loopback_http_only=True)


def validate_proxy(value: str) -> str:
    """``llm.claude_proxy`` の検査。資格情報入りのプロキシは OS の環境変数で指定する。"""
    return _checked_url(value, "Claude のプロキシ", "http:// か https://", loopback_http_only=False)


def configured_base_url() -> str:
    """個人設定の base URL（未設定なら空文字）。隔離した子では host が渡した env の値。検査はしない。"""
    from doggies.services import confinement

    if confinement.is_confined():
        return os.environ.get(BASE_URL_ENV, "")
    return Settings.load_user().llm.claude_base_url


def auth_remedy(default: str) -> str:
    """認証エラーの案内。base URL を設定した利用者は API キーで動くので、長命トークンの案内を出さない。"""
    return AUTH_REMEDY if configured_base_url() else default


def _checked(key: str, value: str, validate) -> str:  # noqa: ANN001
    try:
        return validate(value)
    except ValueError as exc:
        raise click.ClickException(
            f"{exc}（個人設定の {key}）。設定 → AIプロバイダー → 高度な設定 → 接続設定 で直すか、"
            "削除してください。Claude は起動していません。"
        ) from None


def resolve(env: Mapping[str, str]) -> dict[str, str]:
    """``env`` で Claude を起動するときに足す値（base URL とプロキシ）を返す。未設定なら空。

    隔離した子の中では空を返す（host の ``child_env`` が既に載せている。子は個人設定を読めない）。
    止めるときは ``click.ClickException``。呼び手は Claude を起動しない。
    """
    from doggies.services import confinement

    if confinement.is_confined():
        return {}
    llm = Settings.load_user().llm
    base_url = _checked(BASE_URL_KEY, llm.claude_base_url, validate_base_url) if llm.claude_base_url else ""
    proxy = _checked(PROXY_KEY, llm.claude_proxy, validate_proxy) if llm.claude_proxy else ""
    if base_url and not env.get(API_KEY_ENV):
        raise click.ClickException(
            "Claude の接続先 URL を設定しているあいだは、Anthropic API Key が要ります。"
            "設定 → シークレット設定 → Anthropic API Key に、その接続先のキーを保存してください。"
            "Claude は起動していません。"
        )
    env_proxy = next((env[name] for name in PROXY_ENV if env.get(name)), "")
    dropped = [name for name in FOREIGN_AUTH_ENV if base_url and env.get(name)]
    _record(base_url, proxy, env_proxy, dropped)
    added: dict[str, str] = {}
    if base_url:
        added = {BASE_URL_ENV: base_url, **dict.fromkeys(FOREIGN_AUTH_ENV, "")}
    if proxy:
        added.update(dict.fromkeys(PROXY_ENV, proxy))
    return added


def claude_launch_env(env: Mapping[str, str]) -> dict[str, str]:
    """``env`` で Claude を起動するときに足す値。**Claude を起動する所は、認証と送り先をこの 1 つから受け取る。**

    長命トークン（doggies の保存先。#2006）と、個人設定の base URL・プロキシをまとめて決める。base URL が
    あるあいだは長命トークンを足さず、``FOREIGN_AUTH_ENV`` を空の値で返す。``env`` に既にある長命トークン
    （呼び手の明示の指定）は上書きしない。止めるときは ``click.ClickException``。
    """
    added = resolve(env)
    if configured_base_url():
        return added
    token = {name: value for name, value in claude_oauth_token_env().items() if not env.get(name)}
    return {**token, **added}


def _record(base_url: str, proxy: str, env_proxy: str, dropped: list[str]) -> None:
    """この run の送り先を RunLog へ 1 行残す（``claude_endpoint_resolved``）。ホスト名だけで、値は載せない。

    残すのは「設定を渡した」ことまで。実際にプロキシを通ったかは CLI の側の事実で、ここでは分からない。
    RunLog が無い経路では何もしない（``claude_auth_resolved`` と同じ）。
    """
    runlog = current_runlog()
    if runlog is None or runlog.run_id in _recorded_runs:
        return
    _recorded_runs.add(runlog.run_id)
    effective_proxy = proxy or env_proxy
    runlog.event_sync(
        "claude_endpoint_resolved",
        base_url_host=host(base_url) if base_url else None,
        base_url_source="user" if base_url else "default",
        proxy_host=host(effective_proxy) if effective_proxy else None,
        proxy_source="user" if proxy else "env" if env_proxy else "none",
        dropped=dropped,
    )


def host(url: str) -> str | None:
    """ログと診断に載せるホスト名（読めない URL は ``None``）。URL そのものは載せない。"""
    try:
        return urlsplit(url).hostname
    except ValueError:
        return None
