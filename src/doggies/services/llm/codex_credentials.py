"""Codex の通常ログインを配送の骨格（``auth_relay``）へ差し込む provider（#2831 / #2876）。

契約は #2827 のコメント（2026-11-06）が正本。要点:

- 正本: host の ``auth.json``（``confinement.codex_home()``）。
- 写し: ``refresh_token`` を空文字にする。子の CLI は空の refresh token でも推論でき、401 を受けると
  ``auth.json`` を読み直して同じ要求をやり直す（同梱 CLI 0.160.0 の実測）。項目そのものを外すと CLI が
  ``missing field refresh_token`` で拒むので、空文字で残す。
- 更新器: 同梱 CLI の ``app-server`` に ``account/read {refreshToken:true}`` を送る。LLM への依頼は
  送らない。応答にはアカウント情報が載るので読まず、正本の読み直しで判定する（骨格の役目）。
  app-server の ``chatgptAuthTokens`` は提供元が内部用と明記しているため使わない。
- 写しの判定: ChatGPT ログインで ``tokens.refresh_token`` が空文字であること。
- 正本の読み: CLI は ``auth.json`` をその場で切り詰めてから書き直す（0.160.0 の実測、#3552）。
  空・途中までの内容は書きかけとして読み直してから判定する。
"""

from __future__ import annotations

import base64
import importlib.util
import json
import logging
import math
import os
import time
from pathlib import Path

from doggies.services import confinement
from doggies.services.llm.auth_relay import CredentialError, Provider, Updater

log = logging.getLogger(__name__)
FILENAME = "auth.json"
# 書きかけの読み直し。CLI の書き込みは数百バイトを 1 回で書くので、窓はミリ秒未満（推定）。
REREAD_INTERVAL = 0.05
REREAD_LIMIT = 10


def bundled_cli() -> Path | None:
    """doggies 同梱の Codex CLI。SDK の turn と同じ版で状態判定・更新を行う。"""
    package = importlib.util.find_spec("codex_cli_bin")
    if package is None or package.origin is None:
        return None
    return Path(package.origin).parent / "bin" / ("codex.exe" if os.name == "nt" else "codex")


def _read_once() -> str | None:
    try:
        return (confinement.codex_home() / FILENAME).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except UnicodeError as exc:
        raise CredentialError("invalid_credentials") from exc
    except OSError as exc:
        raise CredentialError("store_unavailable") from exc


def _complete(raw: str) -> bool:
    try:
        json.loads(raw)
    except ValueError:
        return False
    return True


def read_credentials() -> str | None:
    """host の通常ログイン（``~/.codex/auth.json``）。未ログインは ``None``。

    JSON として読めない内容は CLI の書きかけとみなし、上限まで読み直す。それでも読めなければ
    その内容を返し、形式不正の判定は ``access_projection`` に任せる（#3552）。
    """
    raw = _read_once()
    rereads = 0
    while raw is not None and not _complete(raw) and rereads < REREAD_LIMIT:
        time.sleep(REREAD_INTERVAL)
        rereads += 1
        raw = _read_once()
    if rereads:
        result = "missing" if raw is None else "complete" if _complete(raw) else "incomplete"
        log.info("codex_credentials: reread_incomplete rereads=%d result=%s", rereads, result)
    return raw


def _jwt_expiry(token: str) -> float:
    """署名は検証しない。期限の判断材料として ``exp`` だけを読む。"""
    payload = token.split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    expiry = claims["exp"]
    if isinstance(expiry, bool) or not math.isfinite(float(expiry)):
        raise ValueError
    return float(expiry)


def access_projection(raw: str) -> tuple[str, float]:
    """refresh token を空にした ``auth.json`` と access token の期限を返す。

    項目そのものを外すと CLI が ``missing field refresh_token`` で拒むため、空文字で残す。
    """
    try:
        data = json.loads(raw)
        tokens = data.get("tokens")
        if data.get("auth_mode", "chatgpt") != "chatgpt" or not isinstance(tokens, dict):
            raise CredentialError("not_chatgpt_login")
        access = tokens["access_token"]
        if not isinstance(access, str) or not access:
            raise ValueError
        expiry = _jwt_expiry(access)
        kept = {key: tokens[key] for key in ("id_token", "access_token", "account_id") if key in tokens}
        projected = {
            "auth_mode": "chatgpt",
            "OPENAI_API_KEY": None,
            "tokens": {**kept, "refresh_token": ""},
            "last_refresh": data.get("last_refresh"),
        }
        return json.dumps(projected, separators=(",", ":")), expiry
    except CredentialError:
        raise
    except (ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
        raise CredentialError("invalid_credentials") from exc


def _updater_env(work: Path) -> dict[str, str]:
    """host の通常 Codex と同じ正本を指す。API キーと confinement の印は渡さない。"""
    dropped = {"OPENAI_API_KEY", "CODEX_API_KEY", confinement.IN_CONTAINER_ENV, confinement.TOOL_GATE_ROOTS_ENV}
    env = {key: value for key, value in os.environ.items() if key not in dropped}
    env.update({"CODEX_HOME": str(confinement.codex_home()), "TMPDIR": str(work), "TEMP": str(work), "TMP": str(work)})
    return env


_UPDATE_REQUESTS = b"".join(
    json.dumps(message, separators=(",", ":")).encode() + b"\n"
    for message in (
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"clientInfo": {"name": "doggies-auth-relay", "version": "1"}},
        },
        {"jsonrpc": "2.0", "method": "initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "account/read", "params": {"refreshToken": True}},
    )
)


def updater(work: Path) -> Updater | None:
    cli = bundled_cli()
    if cli is None:
        return None
    return Updater([str(cli), "app-server"], _updater_env(work), _UPDATE_REQUESTS)


def is_copy(data: dict) -> bool:
    tokens = data.get("tokens")
    return (
        data.get("auth_mode", "chatgpt") == "chatgpt" and isinstance(tokens, dict) and tokens.get("refresh_token") == ""
    )


# 正本は呼ぶたびに名前で引く（テストが ``read_credentials`` を差し替えられるように）。
PROVIDER = Provider(
    name="codex",
    filename=FILENAME,
    home_env="CODEX_HOME",
    key_envs=("OPENAI_API_KEY", "CODEX_API_KEY"),
    label="Codex",
    read=lambda: read_credentials(),
    project=access_projection,
    updater=updater,
    is_copy=is_copy,
)
