"""Claude の認証まわりの**語彙と対処**の唯一の定義（#1976）。

同じ知識が 2 箇所にあり片方だけ育っていた: ``backend/claude.py`` は ``Not logged in`` の
1 語だけを部分一致で見て remedy を添え、もう一方（今は無い、別の犬の再試行の層）は 4 語の正規表現と
対処文を独立に持っていた。実機で起きた ``Failed to authenticate: OAuth session expired and
could not be refreshed`` は前者に一致しないため、husky の利用者には **対処が 1 行も書かれていない**
エラーだけが届いた（#1976 ⑤）。judgement と文言をここへ寄せ、消費側は import して使う。

置き場が ``services/llm/`` なのは、``TurnErrorResult`` が生まれる唯一の場所
（``backend/claude.py::_error_result_exception``）と、起動前警告を出す各犬の ``commands/`` の
**両方から依存方向を壊さずに import できる**最上流だから（``commands/`` → ``domain/`` →
``services/``）。犬ごとの提示（``PreflightWarning`` に詰める / wire の ``warning`` に載せる）は
呼び出し側に残す — 集合と使い方の分離（AGENTS.md 軸 C）。
"""

from __future__ import annotations

import os
import importlib.util
import ctypes
from ctypes import wintypes
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from functools import lru_cache

from doggies.services import confinement
from doggies.services.runlog import current_runlog


@dataclass(frozen=True)
class CodexAuthStatus:
    state: str  # authenticated / unauthenticated / unknown
    reason: str


def codex_auth_status() -> CodexAuthStatus:
    """Ask the bundled CLI for its local login state without reading secret values."""
    # 明示した API key は保存済み ChatGPT ログインより優先する。
    # SDK の ephemeral login に渡し、有効性は推論時に確認する（#2881）。
    if os.environ.get("OPENAI_API_KEY"):
        return CodexAuthStatus("unknown", "api_key_not_verified")
    try:
        package = importlib.util.find_spec("codex_cli_bin")
        if package is None or package.origin is None:
            return CodexAuthStatus("unknown", "bundled_cli_missing")
        binary = Path(package.origin).parent / "bin" / ("codex.exe" if os.name == "nt" else "codex")
        result = subprocess.run(  # noqa: S603  同梱の固定実行ファイルと固定引数のみ
            [str(binary), "login", "status"], capture_output=True, text=True, timeout=8, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return CodexAuthStatus("unknown", type(exc).__name__)
    if result.returncode == 0:
        return CodexAuthStatus("authenticated", "login_status_ok")
    if "not logged in" in (result.stdout + result.stderr).lower():
        return CodexAuthStatus("unauthenticated", "not_logged_in")
    return CodexAuthStatus("unknown", f"login_status_exit_{result.returncode}")


# ``TurnErrorResult`` の本文に現れる認証切れの語（#1883 の ``Not logged in`` に加え、
# mac mini UAT 2026-08-19/21 実測の ``Failed to authenticate: OAuth session expired…`` /
# ``Failed to authenticate. API Error: 401 OAuth access token has been revoked.``、および
# #1976 実機の ``Failed to authenticate: OAuth session expired and could not be refreshed``）。
# **この正規表現がこのリポジトリで唯一の認証語彙である**（tests/services/llm/test_auth.py が固定）。
_AUTH_ERROR_RE = re.compile(
    r"Not logged in|Failed to authenticate|OAuth|\b401\b|Invalid Authorization header",
    re.IGNORECASE,
)

#: 回転レースを踏まないための唯一の対処。desktop の設定欄ラベル（``SettingsPage.tsx`` の
#: ``Claude 長命トークン``）と綴りを合わせる — ここが UI と食い違うと、利用者は案内された欄を
#: 画面上で見つけられない（#1903 の対処は「Claude Code OAuth トークン」と書いており既にズレていた）。
LONG_LIVED_TOKEN_REMEDY = (
    "`claude setup-token` で回転しない長命トークンを発行し、desktop の 設定 → Claude 長命トークン に"
    "貼り付けてください（CLI も同じ保存先を読みます）。"
    "**シェルの rc に `export` しないでください** — `CLAUDE_CODE_OAUTH_TOKEN` は `claude login` の"
    "資格情報より優先されるため、普段の対話用 Claude Code まで推論専用の長命トークンに切り替わり、"
    "Remote Control と claude.ai connectors が使えなくなります（#2006）。"
    "対話ログインごと切れている場合は先に `claude login` を実行してください。"
)

#: 認証切れで turn が落ちたときに利用者へ前置する 1 行。**対処は上と同源**にする。
AUTH_REMEDY = f"Claude の認証が切れています。{LONG_LIVED_TOKEN_REMEDY}"

#: 起動前警告の機械ラベル。desktop の Keychain / 設定 key と同じ綴り（値そのものは絶対に載せない）。
#: **Keychain の account 名でもある**（下の ``_read_keychain_token``）。
LONG_LIVED_TOKEN_KEY = "claude_code_oauth_token"

#: 長命トークンを子へ渡す env 名。Claude CLI 公式の名前で、``confinement.LLM_AUTH_ENV`` と同綴り。
CLAUDE_OAUTH_TOKEN_ENV = "CLAUDE_CODE_OAUTH_TOKEN"

#: doggies が所有する秘密の Keychain service 名。**desktop の ``src-tauri/src/secrets.rs`` の
#: ``SERVICE`` と同じ実体**（``keyring::Entry::new(SERVICE, key)`` は macOS では generic password の
#: service / account になるので、``security find-generic-password -s doggies -a <key>`` で引ける）。
#: 綴りを共有する仕掛けは無い（Rust と Python の間に共有できる層が無い）が、ずれた場合は
#: 「CLI が Keychain を見つけられず source=none になる」= 予告が出る形で fail-loud になる。
KEYCHAIN_SERVICE = "doggies"

#: 予告の ``skill`` 欄（何が劣化するかの名指し）。犬ごとに書くと綴りがずれるのでここに置く。
LONG_LIVED_TOKEN_SKILL = "claude-auth"

#: 予告の見出し（``PreflightWarning.title``。#3097）。下の影響・対処と同じ場所に置いて綴りを揃える。
LONG_LIVED_TOKEN_TITLE = "Claude の長命トークンが未設定です"

#: 未設定のまま走らせたときに何が起きるか。**ランは止めない**（走れば大半のターンは成功する）。
LONG_LIVED_TOKEN_IMPACT = (
    "Claude の長命トークンが未設定のため、この実行は端末の回転する OAuth 資格情報の"
    "スナップショットで走ります。長いターンの途中で資格情報が失効し、その間に別の Claude Code "
    "セッションが先に更新していると、ターンが丸ごと認証エラーで失敗します（#1903 / #1976）。"
)


def looks_like_auth_error(text: str | None) -> bool:
    """Claude CLI の認証切れの文言か（``TurnErrorResult`` の本文向け）。"""
    return bool(text) and bool(_AUTH_ERROR_RE.search(text or ""))


def long_lived_token_warning(*, backend_name: str) -> tuple[str, str] | None:
    """長命トークン未設定の予告 ``(impact, remedy)``。設定済み・claude 以外の backend なら ``None``。

    判定そのものは 2 本の導出に委ねる: ``confinement.grants_claude_auth_env()``（confined 子へ渡る
    env の allowlist からの導出）と ``claude_oauth_token_env()``（doggies 所有の保管先。#2006）。
    **前者を Keychain 込みに拡張しない** — あちらの意味は「host env が子へ認証を渡すか」であって、
    保管先の知識を confinement へ持ち込むと層責務が濁る。ここは「どの backend で意味を持つか」と
    文言だけを足す薄い層で、犬ごとに条件を書き足さないための seam である。
    """
    if backend_name != "claude" or confinement.grants_claude_auth_env() or claude_oauth_token_env():
        return None
    return LONG_LIVED_TOKEN_IMPACT, LONG_LIVED_TOKEN_REMEDY


# ---------------------------------------------------------------------------
# 長命トークンの解決（#2006）
#
# **doggies が資格情報を所有し、自分が起動する Claude 子の env にだけ注入する。**
# 以前は CLI 経路に doggies 所有の保管先が無く、対処文は「環境変数に設定してください」としか
# 書けなかった。利用者（と補助する Claude Code）は自然に ``~/.zshrc`` へ ``export`` し、
# ``CLAUDE_CODE_OAUTH_TOKEN`` が ``claude login`` の Keychain 資格情報より優先されるため、
# **doggies 専用のはずのトークンが端末上の全 claude プロセスの認証を置き換えた**
# （2026-09-08 実機: 対話用 Claude Code が推論専用トークンで走り Remote Control が消えた）。
#
# 型は 1Password ``op run`` / envchain / Anthropic 自身の claude-code-action と同じで、
# 「秘密は spawner が子の env へ、起動時にだけ渡す。shell profile には置かない」。desktop は
# 既にこの形（Keychain → ``resolveSecretEnv`` → ``Command.create({env})``、#1903）なので、
# CLI が同じ Keychain エントリを読めば host 非依存の 1 つの不変則になる。
# ---------------------------------------------------------------------------

#: ``claude_auth_resolved`` の ``source`` の値域（doctor の語彙。``core/doctor/common.md``）。
AUTH_SOURCE_ENV = "env"
AUTH_SOURCE_KEYCHAIN = "doggies_keychain"
AUTH_SOURCE_NONE = "none"

#: ``claude_auth_resolved`` を既に書いた run。**run 単位で 1 行**にするための control。
#: プロセス単位ではない — husky は 1 プロセスで task ごとに RunLog を開くので、プロセス単位に
#: すると 2 本目以降の run から認証経路が消える。
_recorded_runs: set[str] = set()


def _normalize_token(raw: str | None) -> str:
    """トークン値から空白文字を**すべて**除去する。

    両端の ``strip()`` では足りない。2026-09-08 の実機で壊れた値は「110 文字・2 行・82 文字目で
    改行」= ターミナルの折り返しをコピーした形で、**途中**に改行が入っていた（対話用 Claude Code
    2.1.263 は ``Invalid Authorization header value … it contains a line break at character 82`` を
    出した）。トークンに空白が意味を持つことはないので、どの source から来た値も同じ規則で潰す。
    """
    return "".join((raw or "").split())


#: ``security -w`` が hex で吐いたときの形（偶数個の hex 桁だけ）。``claude setup-token`` の
#: トークンは ``sk-ant-oat01-`` で始まるので、この正規表現に一致する正しい値は存在しない。
_SECURITY_HEX_RE = re.compile(r"(?:[0-9a-f]{2})+\Z")


def _decode_security_hex(raw: str) -> str:
    """``security -w`` の hex 出力を元の文字列へ戻す（hex でなければそのまま返す）。"""
    if not _SECURITY_HEX_RE.fullmatch(raw):
        return raw
    try:
        return bytes.fromhex(raw).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return raw


def lookup_doggies_keychain(account: str) -> tuple[str, int | None]:
    """doggies 所有の Keychain エントリ（service ``doggies``、account ``account``）の ``(値, returncode)``。

    macOS の ``/usr/bin/security`` または Windows Credential Manager で desktop と同じエントリを引く。
    新規依存を足さない（#1106 の ``seatbelt._read_claude_credentials`` と同じ手段）。長命トークン（#2006）と
    plugin の secrets（#2313、account は ``plugin.<plugin>.<犬>.<key>``）が使う。呼び出し側が対応 OS か・
    confined でないかを確かめてから呼ぶ。値の整形（空白の除去など）は呼び出し側が決める。

    returncode は ``0`` = 見つかった、それ以外 = OS のエラーコード、
    ``None`` = API を利用できないか値を復号できなかった。値が空なら「無い」。

    ⚠️ **改行を含む値を保存すると ``security -w`` は hex 文字列を返す**（2026-09-09 実測）。復号は
    ``_decode_security_hex`` が担う。
    """
    if sys.platform == "win32":
        return _lookup_windows_credential(account)
    try:
        out = subprocess.run(  # noqa: S603  引数は定数と account（呼び出し側の固定の形）だけ
            ["/usr/bin/security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", account, "-w"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return "", None
    if out.returncode != 0:  # 44 = エントリ未登録。「未設定」であって失敗ではない
        return "", out.returncode
    return _decode_security_hex(out.stdout.strip("\n")), 0


def _lookup_windows_credential(account: str) -> tuple[str, int | None]:
    """Read the desktop keyring's generic credential (UTF-16LE password)."""

    class Credential(ctypes.Structure):
        _fields_ = [
            ("flags", wintypes.DWORD),
            ("type", wintypes.DWORD),
            ("target", wintypes.LPWSTR),
            ("comment", wintypes.LPWSTR),
            ("last_written", wintypes.FILETIME),
            ("blob_size", wintypes.DWORD),
            ("blob", ctypes.POINTER(ctypes.c_ubyte)),
            ("persist", wintypes.DWORD),
            ("attribute_count", wintypes.DWORD),
            ("attributes", ctypes.c_void_p),
            ("target_alias", wintypes.LPWSTR),
            ("username", wintypes.LPWSTR),
        ]

    try:
        api = ctypes.WinDLL("advapi32", use_last_error=True)  # pyright: ignore[reportAttributeAccessIssue]
        api.CredReadW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.POINTER(ctypes.POINTER(Credential)),
        ]
        api.CredReadW.restype = wintypes.BOOL
        api.CredFree.argtypes = [ctypes.c_void_p]
        api.CredFree.restype = None
        credential = ctypes.POINTER(Credential)()
        if not api.CredReadW(f"{account}.{KEYCHAIN_SERVICE}", 1, 0, ctypes.byref(credential)):
            return "", ctypes.get_last_error()  # pyright: ignore[reportAttributeAccessIssue]
        try:
            blob = credential.contents
            return ctypes.string_at(blob.blob, blob.blob_size).decode("utf-16-le"), 0
        finally:
            api.CredFree(credential)
    except (OSError, UnicodeDecodeError):
        return "", None


@lru_cache(maxsize=1)
def _read_keychain_token() -> str:
    """doggies 所有の OS 保存先から長命トークンを読む（無ければ空文字）。

    ``lru_cache`` はプロセス寿命のキャッシュ。``security`` の起動は安くない上、macOS は
    エントリの ACL 次第で**アクセスの都度ダイアログを出しうる**ので、ターンごとに引くわけには
    いかない（長い run は 1 run で 100 ターンを超える）。代償は「run 中に desktop で保存した
    値がその run には効かない」ことだが、次の run で拾うので実害はない。

    #2006 が塞いだ「82 文字目で改行した値」が既に保存済みの端末では hex で返るので、
    ``lookup_doggies_keychain`` が復号し、ここで空白を潰す（``_normalize_token``）。
    """
    return _normalize_token(lookup_doggies_keychain(LONG_LIVED_TOKEN_KEY)[0])


def _record_auth_resolved(source: str) -> None:
    """この run の Claude 認証経路を RunLog へ 1 行残す（``claude_auth_resolved``。#2006）。

    観測性の完成条件（AGENTS.md）: 「認証がなぜその経路になったか」を doctor がログだけで
    言えるようにする。**値そのものは絶対に載せない**（``_record_dropped_env`` と同じ規律）。
    ``ANTHROPIC_API_KEY`` の有無も併記するのは、公式の優先順位で API Key（3 位）が
    ``CLAUDE_CODE_OAUTH_TOKEN``（5 位）に**勝つ**ため — 長命トークンを保存したのに従量課金で
    回っている、という取り違えはこの 1 行だけで切り分けられる。

    RunLog は ``current_runlog()``（ContextVar）で見つける。RunLog が無い経路
    （``shepherd lead`` の host 側など。``_record_dropped_env`` の docstring 参照）では黙って何も
    しない — そこは RunLog の外なので、書ける先が存在しない。
    """
    runlog = current_runlog()
    if runlog is None or runlog.run_id in _recorded_runs:
        return
    _recorded_runs.add(runlog.run_id)
    runlog.event_sync(
        "claude_auth_resolved",
        source=source,
        api_key_env=bool(os.environ.get("ANTHROPIC_API_KEY")),
    )


def _resolve_claude_oauth_token() -> tuple[str, str]:
    """長命トークンと、その出どころ ``(token, source)`` を解決する（無ければ ``("", "none")``）。

    優先順位:

    1. ``os.environ`` の ``CLAUDE_CODE_OAUTH_TOKEN`` — CI（claude-code-action）と
       ``VAR=… doggies …`` の一回限りの注入、および **confined 子**（``child_env`` が既に載せた値）。
    2. doggies 所有の保存先（macOS / Windows）。desktop の設定欄と同じ保存先。

    confined 子で Keychain を引かないのは、``seatbelt`` 配下では ``/usr/bin/security`` が実行できず
    （読めても Keychain へ到達できず）、ターンごとに無駄な spawn とサンドボックス違反ログを
    積むだけだから。子に必要な値は host の broker が ``child_env`` で既に渡している。
    """
    env_token = _normalize_token(os.environ.get(CLAUDE_OAUTH_TOKEN_ENV))
    if env_token:
        token, source = env_token, AUTH_SOURCE_ENV
    elif confinement.is_confined() or sys.platform not in ("darwin", "win32"):
        token, source = "", AUTH_SOURCE_NONE
    else:
        token = _read_keychain_token()
        source = AUTH_SOURCE_KEYCHAIN if token else AUTH_SOURCE_NONE
    _record_auth_resolved(source)
    return token, source


def claude_oauth_token_env() -> dict[str, str]:
    """Claude 子の env へ載せる ``{CLAUDE_CODE_OAUTH_TOKEN: …}``（未解決なら空 dict）。

    ``confinement.child_env`` が allowlist の子環境を組む際に注入する。
    host 上の doctor の診断ターンは ``ClaudeBackend._merge_env`` でも解決する。
    ``os.environ`` 全体へ焼かず、git・docker・ffmpeg 等の子へ既定で秘密を渡さない。
    """
    # 個人設定で base URL を指定しているあいだ、送る認証は API キーだけ（#242）。長命トークンは Anthropic の
    # ためのもので、別の送り先へは載せない。規則をここに置くので、呼び手は増えても同じ扱いになる。
    from doggies.services.llm import claude_endpoint

    if claude_endpoint.configured_base_url():
        return {}
    token, _ = _resolve_claude_oauth_token()
    return {CLAUDE_OAUTH_TOKEN_ENV: token} if token else {}


def codex_api_key_env() -> dict[str, str]:
    """Resolve an explicitly requested saved API key on the host only."""
    explicit = os.environ.get("OPENAI_API_KEY", "")
    if explicit:
        source, value = "env", explicit
    elif os.environ.get("DOGGIES_CODEX_USE_SAVED_API_KEY") != "1":
        source, value = "default", ""
    elif confinement.is_confined() or sys.platform not in ("darwin", "win32"):
        source, value = "unsupported", ""
    else:
        value, result = lookup_doggies_keychain("openai_api_key")
        value = value.strip()
        source = "saved" if result == 0 and value else "missing" if result in (44, 1168) else "error"
        if result == 0 and not value:
            source = "invalid"
    if (runlog := current_runlog()) is not None:
        runlog.event_sync("codex_auth_resolved", source=source)
    if source in ("unsupported", "missing", "error", "invalid"):
        import click

        raise click.ClickException(
            f"保存済み OpenAI API Key を利用できません ({source})。"
            "Desktop の設定と OS の資格情報へのアクセスを確認してください。"
        )
    return {"OPENAI_API_KEY": value} if value else {}
