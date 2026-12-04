"""Claude の通常ログインを配送の骨格（``auth_relay``）へ差し込む provider（#2851 / #2876）。

- 正本: macOS は CLI と同じ Keychain、無ければ ``~/.claude/.credentials.json``。
- 写し: CLI が要る OAuth 属性だけを残し、refresh token と未知の項目を落とす。
- 更新器: 同梱 CLI に initialize だけを送り、CLI 自身の正本・ロックで更新させる。LLM への依頼は
  送らない。CLI の非公開 OAuth endpoint は使わない。
- 写しの判定: ``claudeAiOauth`` に refresh token が無いこと。
"""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import sys
from pathlib import Path

from doggies.services.llm.auth_relay import CredentialError, Provider, Updater

FILENAME = ".credentials.json"


def read_credentials() -> str | None:
    """CLI と同じ macOS 正本を読む。Keychain 不在時だけ file に fallback。

    file 優先では CLI が更新した Keychain と別世代を読む。ロック・拒否・timeout を
    未ログインに丸めない。カスタム config home は本経路の対象外（既定の login）。
    """
    if sys.platform != "darwin":
        return _read_file_credentials()
    try:
        result = subprocess.run(
            ["/usr/bin/security", "find-generic-password", "-s", "Claude Code-credentials", "-w"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except UnicodeError as exc:
        raise CredentialError("invalid_credentials") from exc
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CredentialError("store_unavailable") from exc
    if result.returncode == 0:
        return result.stdout.strip() or None
    if result.returncode != 44:
        raise CredentialError("store_unavailable")
    return _read_file_credentials()


def _read_file_credentials() -> str | None:
    try:
        return (Path.home() / ".claude" / FILENAME).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except UnicodeError as exc:
        raise CredentialError("invalid_credentials") from exc
    except OSError as exc:
        raise CredentialError("store_unavailable") from exc


def access_projection(raw: str) -> tuple[str, float]:
    """未知の資格情報を複製せず、CLI が必要とする OAuth 属性だけ許可する。"""
    try:
        oauth = json.loads(raw)["claudeAiOauth"]
        access, expiry = oauth["accessToken"], oauth["expiresAt"]
        if not isinstance(access, str) or not access or isinstance(expiry, bool):
            raise ValueError
        expires = float(expiry) / 1000
        if not math.isfinite(expires):
            raise ValueError
        fields = ("accessToken", "expiresAt", "scopes", "subscriptionType", "rateLimitTier")
        projected = {key: oauth[key] for key in fields if key in oauth}
        return json.dumps({"claudeAiOauth": projected}, separators=(",", ":")), expires
    except (ValueError, KeyError, TypeError) as exc:
        raise CredentialError("invalid_credentials") from exc


def updater_env(work: Path) -> dict[str, str]:
    """host のネットワーク設定のみ引継ぎ、project 注入の CLI 設定を継承しない。"""
    allowed = (
        "HTTPS_PROXY",
        "HTTP_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "https_proxy",
        "http_proxy",
        "all_proxy",
        "no_proxy",
        "NODE_EXTRA_CA_CERTS",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "LANG",
    )
    env = {key: os.environ[key] for key in allowed if key in os.environ}
    env.update(
        {
            "HOME": str(Path.home()),
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
            "TMPDIR": str(work),
            "CLAUDE_CODE_TMPDIR": str(work),
            "CLAUDE_CODE_ENTRYPOINT": "sdk-py",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "DISABLE_AUTOUPDATER": "1",
        }
    )
    return env


def claude_cli() -> str | None:
    """通常 CLI の ``claude`` バイナリ。SDK 同梱 → PATH の順（SDK の ``_find_cli`` と同じ優先順）。

    同梱を先にするのは、doggies の LLM ターンが使う CLI と同じ版で動かすため。
    """
    try:
        import claude_agent_sdk
    except ImportError:  # pragma: no cover - SDK は常に同梱される
        return shutil.which("claude")
    name = "claude.exe" if os.name == "nt" else "claude"
    bundled = Path(claude_agent_sdk.__file__).resolve().parent / "_bundled" / name
    if bundled.is_file():
        return str(bundled)
    return shutil.which("claude")


_INITIALIZE = (
    b'{"type":"control_request","request_id":"auth-refresh","request":{"subtype":"initialize","hooks":null}}\n'
)


def updater(work: Path) -> Updater | None:
    """通常 CLI を空 cwd で起動する。project の設定・hook・MCP・tool を読ませない。"""
    cli = claude_cli()
    if cli is None:
        return None
    argv = [
        cli,
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--verbose",
        "--safe-mode",
        "--tools",
        "",
        "--setting-sources",
        "",
        "--settings",
        '{"disableAllHooks":true}',
        "--strict-mcp-config",
        "--mcp-config",
        '{"mcpServers":{}}',
        "--no-session-persistence",
    ]
    return Updater(argv, updater_env(work), _INITIALIZE)


def is_copy(data: dict) -> bool:
    oauth = data.get("claudeAiOauth")
    return isinstance(oauth, dict) and "refreshToken" not in oauth and bool(oauth.get("accessToken"))


# 正本は呼ぶたびに名前で引く（テストが ``read_credentials`` を差し替えられるように）。
PROVIDER = Provider(
    name="claude",
    filename=FILENAME,
    home_env="CLAUDE_CONFIG_DIR",
    key_envs=("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"),
    label="Claude",
    read=lambda: read_credentials(),
    project=access_projection,
    updater=updater,
    is_copy=is_copy,
)
