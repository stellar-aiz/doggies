"""同梱 claude CLI が env の OAuth トークンを Keychain より優先する前提の回帰検査（#1903）。

desktop / CLI は `CLAUDE_CODE_OAUTH_TOKEN`（`claude setup-token` 由来の回転しない長命
トークン）を子プロセスへ渡すことで、対話セッションと Keychain の資格情報を奪い合う
リフレッシュトークン回転レースを避けている。この前提は claude-agent-sdk 同梱 CLI の
実装詳細であり公開契約ではないため、SDK を上げた際に静かに崩れうる。

同梱バイナリに以下の marker が残っていることを確認して、崩壊に気付けるようにする:

- `CLAUDE_CODE_OAUTH_TOKEN` — env 名そのもの
- 401 時に stored credential へ乗り換えない旨のガード文言

落ちた場合は「env トークンを渡せば Keychain を触らない」が成立するかを実機で再確認し、
成立しないなら #1903 の設計（desktop 設定 → spawn env の橋渡し）ごと見直す。
"""

from __future__ import annotations

from pathlib import Path

import pytest

import claude_agent_sdk

_BUNDLED_CLI = Path(claude_agent_sdk.__file__).parent / "_bundled" / "claude"

# 同梱 CLI 内に必ず残っているべき marker。バイナリなので bytes で走査する。
_MARKERS = (
    b"CLAUDE_CODE_OAUTH_TOKEN",
    b"keeping the user-supplied CLAUDE_CODE_OAUTH_TOKEN",
)


def _contains(path: Path, needles: tuple[bytes, ...]) -> dict[bytes, bool]:
    """数百 MB のバイナリを chunk 走査する（境界跨ぎを overlap で拾う）。"""
    found = dict.fromkeys(needles, False)
    overlap = max(len(n) for n in needles) - 1
    tail = b""
    with path.open("rb") as fp:
        while chunk := fp.read(8 * 1024 * 1024):
            window = tail + chunk
            for needle in needles:
                if not found[needle] and needle in window:
                    found[needle] = True
            if all(found.values()):
                break
            tail = window[-overlap:]
    return found


@pytest.mark.skipif(not _BUNDLED_CLI.is_file(), reason="claude-agent-sdk 同梱 CLI が無い環境")
def test_bundled_cli_prefers_env_oauth_token_over_keychain() -> None:
    found = _contains(_BUNDLED_CLI, _MARKERS)
    missing = [needle.decode() for needle, ok in found.items() if not ok]
    assert not missing, (
        f"同梱 claude CLI から marker が消えた: {missing}. "
        "env の CLAUDE_CODE_OAUTH_TOKEN が Keychain より優先される前提（#1903）が"
        "崩れていないか実機で再確認すること。"
    )
