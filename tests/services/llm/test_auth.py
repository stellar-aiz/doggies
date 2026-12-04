"""``services/llm/auth`` — Claude 認証の語彙と対処が 1 箇所からしか来ないことの固定（#1976）。

同じ知識が ``backend/claude.py``（``Not logged in`` の 1 語）と別の犬の再試行の層
（4 語の正規表現）に分裂しており、片方だけが育った結果、実機で起きた OAuth 回転レースの文言に
対処が 1 行も付かなかった。ここでは「文言が正しいこと」だけでなく **同源であること自体** を
機械で押さえる — 文言の一致を assert するだけでは、また 2 本目が生えたときに検知できない。
"""

from __future__ import annotations

import ast
import ctypes
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from doggies.services import confinement
from doggies.services.llm import auth
from doggies.services.llm.backend import claude as claude_backend

SRC_ROOT = Path(auth.__file__).resolve().parents[3]


class TestAuthVocabularySingleSource:
    """#1976 AC-3: 認証語彙の判定が 1 箇所からしか来ない。"""

    def test_backend_uses_the_shared_predicate_object(self):
        """backend が持つのは import した**同一オブジェクト**（自前のコピーではない）。"""
        assert claude_backend.looks_like_auth_error is auth.looks_like_auth_error

    def test_no_other_module_defines_the_predicate(self):
        """``looks_like_auth_error`` を ``def`` する module は ``services/llm/auth`` だけ。

        以前は別の犬の再試行の層が同名の関数と正規表現を独立に持っていた。
        再発すればここが落ちる。
        """
        definers = [
            path.relative_to(SRC_ROOT).as_posix()
            for path in sorted(SRC_ROOT.rglob("*.py"))
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
            if isinstance(node, ast.FunctionDef) and node.name == "looks_like_auth_error"
        ]
        assert definers == ["doggies/services/llm/auth.py"], definers

    @pytest.mark.parametrize(
        "text",
        [
            "Not logged in · Please run /login",
            "Failed to authenticate: OAuth session expired and could not be refreshed",
            "Failed to authenticate. API Error: 401 OAuth access token has been revoked.",
            # 対話用 Claude Code 2.1.263 が壊れたトークン値に対して出した文言（#2006 実機）。
            # 同梱 SDK CLI（2.1.233）が同じ検査を持つかは未確認なので、出た場合に総称文言へ
            # 落とさないための保険として語彙に足してある。
            "Invalid Authorization header value from CLAUDE_CODE_OAUTH_TOKEN: it contains a line break",
        ],
    )
    def test_known_auth_phrasings_are_recognised(self, text: str):
        """実測済みの 3 系統（#1883 / mac mini UAT 2026-08-19,21 / #1976 実機）を取りこぼさない。"""
        assert auth.looks_like_auth_error(text)

    def test_unrelated_failures_are_not_claimed_as_auth(self):
        assert not auth.looks_like_auth_error("API Error: 529 Overloaded")
        assert not auth.looks_like_auth_error(None)

    def test_remedy_is_derived_from_the_long_lived_token_guidance(self):
        """エラー文言の対処と起動前警告の対処が**同じ文字列**から出ている。"""
        assert auth.LONG_LIVED_TOKEN_REMEDY in auth.AUTH_REMEDY
        # desktop の設定欄ラベル（SettingsPage.tsx の「Claude 長命トークン」）と綴りを合わせる。
        assert "設定 → Claude 長命トークン" in auth.LONG_LIVED_TOKEN_REMEDY
        assert "claude setup-token" in auth.LONG_LIVED_TOKEN_REMEDY


class TestLongLivedTokenWarning:
    """#1976 AC-1: 未設定なら予告し、どちらか一方でも設定済みなら黙る。"""

    def test_warns_when_neither_credential_env_is_present(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(auth, "_read_keychain_token", lambda: "")
        for name in confinement.CLAUDE_AUTH_ENV:
            monkeypatch.delenv(name, raising=False)

        warning = auth.long_lived_token_warning(backend_name="claude")

        assert warning is not None
        impact, remedy = warning
        assert impact == auth.LONG_LIVED_TOKEN_IMPACT
        assert remedy == auth.LONG_LIVED_TOKEN_REMEDY

    @pytest.mark.parametrize("present", confinement.CLAUDE_AUTH_ENV)
    def test_silent_when_either_credential_env_is_present(self, present: str, monkeypatch: pytest.MonkeyPatch):
        """どちらか一方でも設定されていれば出ない（API キーは失効も回転もしない）。"""
        for name in confinement.CLAUDE_AUTH_ENV:
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv(present, "dummy")

        assert auth.long_lived_token_warning(backend_name="claude") is None

    def test_empty_value_counts_as_missing(self, monkeypatch: pytest.MonkeyPatch):
        """空文字は「設定済み」ではない（desktop が空欄を保存したときに黙らせない）。"""
        monkeypatch.setattr(auth, "_read_keychain_token", lambda: "")
        for name in confinement.CLAUDE_AUTH_ENV:
            monkeypatch.setenv(name, "")

        assert auth.long_lived_token_warning(backend_name="claude") is not None

    def test_silent_for_non_claude_backends(self, monkeypatch: pytest.MonkeyPatch):
        """codex は別の資格情報（OPENAI_API_KEY）で走るので、この予告は意味を持たない。"""
        for name in confinement.CLAUDE_AUTH_ENV:
            monkeypatch.delenv(name, raising=False)

        assert auth.long_lived_token_warning(backend_name="codex") is None


# ---------------------------------------------------------------------------
# #2006: 長命トークンは doggies が所有し、子の env にだけ注入する
# ---------------------------------------------------------------------------

REPO_ROOT = SRC_ROOT.parent

#: 3 箇所（対処文 / docs/desktop-app.md / doctor.md）が共有すべき警告の核。**これが 1 箇所でも欠けると、
#: 利用者は再び ``~/.zshrc`` へ export して普段の Claude Code を壊す**（#2006 の実機経緯）。
_NO_RC_EXPORT_PHRASE = "シェルの rc に `export` しない"

#: 逆に **どこにも残っていてはならない** 旧対処。#1976 が入れ、#2006 が置き換えた。
_FORBIDDEN_ENV_GUIDANCE = "`CLAUDE_CODE_OAUTH_TOKEN` に設定"


@pytest.fixture(autouse=True)
def _real_keychain_reader(real_claude_keychain_reader):
    """本 module だけ ``isolate_claude_keychain``（conftest）の遮断を外す。

    ここは reader そのもの（``security`` の出力の扱い）を固定する場所なので、stub 済みの
    reader を掴んでいると ``auth.subprocess.run`` を差し替えても何も通らない。実 Keychain へは
    到達しない — 各テストが ``subprocess.run`` を差し替えるか、reader ごと差し替える。
    """


class TestClaudeOauthTokenEnv:
    """#2006 AC-1: env → doggies Keychain の順に解決し、空白を除いた値を返す。"""

    @pytest.fixture
    def _darwin_not_confined(self, monkeypatch: pytest.MonkeyPatch):
        """Keychain 経路が生きる前提（macOS・非 confined）を、実プラットフォームによらず作る。"""
        monkeypatch.setattr(auth.sys, "platform", "darwin")
        monkeypatch.setattr(auth.confinement, "is_confined", lambda: False)
        monkeypatch.delenv(auth.CLAUDE_OAUTH_TOKEN_ENV, raising=False)

    def test_keychain_value_is_stripped_of_line_breaks(self, monkeypatch, _darwin_not_confined):
        """実機で壊れた「途中に改行がある値」を保存済みでも、子へは 1 行の値が渡る。"""
        monkeypatch.setattr(auth, "_read_keychain_token", lambda: "sk-ant-oat01-abc")

        assert auth.claude_oauth_token_env() == {auth.CLAUDE_OAUTH_TOKEN_ENV: "sk-ant-oat01-abc"}

    def test_security_output_is_normalised(self, monkeypatch, _darwin_not_confined):
        """``security -w`` の出力（末尾改行つき）をそのまま env へ載せない。"""
        monkeypatch.setattr(
            auth.subprocess,
            "run",
            lambda *a, **kw: _CompletedProcess(0, "sk-ant-oat01-ab\ncd\n"),
        )

        assert auth.claude_oauth_token_env() == {auth.CLAUDE_OAUTH_TOKEN_ENV: "sk-ant-oat01-abcd"}

    def test_env_wins_over_keychain(self, monkeypatch, _darwin_not_confined):
        """CI / 一回限りの注入（``VAR=… doggies …``）が Keychain より優先される。"""
        monkeypatch.setenv(auth.CLAUDE_OAUTH_TOKEN_ENV, " sk-ant-oat01-from-env\n")
        monkeypatch.setattr(auth, "_read_keychain_token", lambda: "sk-ant-oat01-from-keychain")

        token, source = auth._resolve_claude_oauth_token()

        assert (token, source) == ("sk-ant-oat01-from-env", auth.AUTH_SOURCE_ENV)

    def test_absent_everywhere_is_empty(self, monkeypatch, _darwin_not_confined):
        monkeypatch.setattr(auth, "_read_keychain_token", lambda: "")

        assert auth.claude_oauth_token_env() == {}
        assert auth._resolve_claude_oauth_token()[1] == auth.AUTH_SOURCE_NONE

    @pytest.mark.parametrize("platform", ["darwin", "win32"])
    def test_confined_child_never_reads_the_keychain(self, monkeypatch, _darwin_not_confined, platform):
        """confined 子は Keychain へ到達できない。ターンごとに ``security`` を起動させない。"""
        monkeypatch.setattr(auth.confinement, "is_confined", lambda: True)
        monkeypatch.setattr(auth.sys, "platform", platform)
        monkeypatch.setattr(auth, "_read_keychain_token", _fail_if_called)

        assert auth.claude_oauth_token_env() == {}

    def test_other_platform_uses_env_only(self, monkeypatch, _darwin_not_confined):
        monkeypatch.setattr(auth.sys, "platform", "linux")
        monkeypatch.setattr(auth, "_read_keychain_token", _fail_if_called)

        assert auth.claude_oauth_token_env() == {}

    def test_windows_credential_is_used(self, monkeypatch, _darwin_not_confined):
        monkeypatch.setattr(auth.sys, "platform", "win32")
        monkeypatch.setattr(auth, "_lookup_windows_credential", lambda account: ("sk-ant-oat01-test", 0))
        assert auth.claude_oauth_token_env() == {auth.CLAUDE_OAUTH_TOKEN_ENV: "sk-ant-oat01-test"}
        assert auth._resolve_claude_oauth_token()[1] == auth.AUTH_SOURCE_KEYCHAIN

    def test_windows_missing_credential(self, monkeypatch, _darwin_not_confined):
        monkeypatch.setattr(auth.sys, "platform", "win32")
        monkeypatch.setattr(auth, "_lookup_windows_credential", lambda account: ("", 1168))
        assert auth.claude_oauth_token_env() == {}
        assert auth._resolve_claude_oauth_token()[1] == auth.AUTH_SOURCE_NONE

    def test_hex_output_from_security_is_decoded(self, monkeypatch, _darwin_not_confined):
        """``security -w`` は**改行を含む値を hex で吐く**（2026-09-09 実測）。

        #2006 が塞いだ「82 文字目で改行した値」が既に保存済みの端末で素直に受け取ると、
        ``736b2d616e74…`` を token として子へ渡すことになり、認証失敗が「値が壊れている」ではなく
        「見知らぬ文字列で 401」として現れて追跡不能になる。
        """
        broken = "sk-ant-oat01-" + "a" * 68 + "\n" + "b" * 28
        monkeypatch.setattr(
            auth.subprocess,
            "run",
            lambda *a, **kw: _CompletedProcess(0, broken.encode("utf-8").hex() + "\n"),
        )

        token, source = auth._resolve_claude_oauth_token()

        assert token == broken.replace("\n", "")
        assert source == auth.AUTH_SOURCE_KEYCHAIN

    def test_plain_value_is_not_mistaken_for_hex(self, monkeypatch, _darwin_not_confined):
        """正しいトークンは ``sk-`` で始まるので hex 判定に一致しない（復号して壊さない）。"""
        monkeypatch.setattr(
            auth.subprocess,
            "run",
            lambda *a, **kw: _CompletedProcess(0, "sk-ant-oat01-abcdef\n"),
        )

        assert auth.claude_oauth_token_env() == {auth.CLAUDE_OAUTH_TOKEN_ENV: "sk-ant-oat01-abcdef"}

    def test_keychain_miss_is_not_an_error(self, monkeypatch, _darwin_not_confined):
        """エントリ未登録（``security`` の非 0 終了）は「未設定」であって失敗ではない。"""
        monkeypatch.setattr(auth.subprocess, "run", lambda *a, **kw: _CompletedProcess(44, ""))

        assert auth.claude_oauth_token_env() == {}


@pytest.mark.skipif(not hasattr(ctypes, "WinDLL"), reason="Windows API")
class TestWindowsCredentialApi:
    def test_reads_desktop_utf16_credential_and_frees_it(self, monkeypatch):
        api = MagicMock()
        data = "sk-ant-oat01-test".encode("utf-16-le")
        blob = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
        keepalive = []

        def read(target, kind, flags, output):
            assert (target, kind, flags) == ("claude_code_oauth_token.doggies", 1, 0)
            credential = output._obj._type_()
            credential.blob_size = len(data)
            credential.blob = ctypes.cast(blob, ctypes.POINTER(ctypes.c_ubyte))
            keepalive.append(credential)
            output._obj.contents = credential
            return 1

        api.CredReadW.side_effect = read
        monkeypatch.setattr(ctypes, "WinDLL", lambda *a, **kw: api)
        assert auth._lookup_windows_credential(auth.LONG_LIVED_TOKEN_KEY) == ("sk-ant-oat01-test", 0)
        api.CredFree.assert_called_once()

    def test_missing_entry_does_not_raise(self, monkeypatch):
        api = MagicMock()
        api.CredReadW.return_value = 0
        monkeypatch.setattr(ctypes, "WinDLL", lambda *a, **kw: api)
        monkeypatch.setattr(ctypes, "get_last_error", lambda: 1168)
        assert auth._lookup_windows_credential(auth.LONG_LIVED_TOKEN_KEY) == ("", 1168)
        api.CredFree.assert_not_called()


class TestWarningReadsTheDoggiesKeychain:
    """#2006 AC-2: Keychain に保存済みなら起動前警告は黙る。"""

    def test_silent_when_only_the_keychain_has_the_token(self, monkeypatch: pytest.MonkeyPatch):
        for name in confinement.CLAUDE_AUTH_ENV:
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setattr(auth.sys, "platform", "darwin")
        monkeypatch.setattr(auth.confinement, "is_confined", lambda: False)
        monkeypatch.setattr(auth, "_read_keychain_token", lambda: "sk-ant-oat01-abc")

        assert auth.long_lived_token_warning(backend_name="claude") is None

    def test_still_warns_when_the_keychain_is_empty(self, monkeypatch: pytest.MonkeyPatch):
        for name in confinement.CLAUDE_AUTH_ENV:
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setattr(auth.sys, "platform", "darwin")
        monkeypatch.setattr(auth.confinement, "is_confined", lambda: False)
        monkeypatch.setattr(auth, "_read_keychain_token", lambda: "")

        assert auth.long_lived_token_warning(backend_name="claude") is not None


class TestAuthResolvedIsRecorded:
    """#2006 AC-5: run ごとに 1 行、認証経路を RunLog へ残す（値は載せない）。"""

    def _events(self, runlog) -> list[dict]:
        import json

        return [json.loads(line) for line in runlog.events_path.read_text(encoding="utf-8").splitlines()]

    def test_source_is_recorded_once_per_run(self, tmp_path, monkeypatch: pytest.MonkeyPatch):
        from doggies.services.runlog import RunLog

        monkeypatch.setattr(auth.sys, "platform", "darwin")
        monkeypatch.setattr(auth.confinement, "is_confined", lambda: False)
        monkeypatch.delenv(auth.CLAUDE_OAUTH_TOKEN_ENV, raising=False)
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        monkeypatch.setattr(auth, "_read_keychain_token", lambda: "sk-ant-oat01-secret")

        with RunLog(tmp_path, dog="husky", run_kind="task-1") as runlog:
            auth.claude_oauth_token_env()
            auth.claude_oauth_token_env()  # 2 回目以降は書かない（ターンごとに積まない）
            events = self._events(runlog)

        rows = [e for e in events if e["event"] == "claude_auth_resolved"]
        assert len(rows) == 1
        assert rows[0]["payload"] == {"source": auth.AUTH_SOURCE_KEYCHAIN, "api_key_env": False}
        # 値そのものは絶対に載せない。
        assert "sk-ant-oat01-secret" not in runlog.events_path.read_text(encoding="utf-8")

    def test_each_run_gets_its_own_row(self, tmp_path, monkeypatch: pytest.MonkeyPatch):
        """husky は 1 プロセスで task ごとに RunLog を開く。2 本目にも経路が残る。"""
        from doggies.services.runlog import RunLog

        monkeypatch.setattr(auth.sys, "platform", "darwin")
        monkeypatch.setattr(auth.confinement, "is_confined", lambda: False)
        monkeypatch.delenv(auth.CLAUDE_OAUTH_TOKEN_ENV, raising=False)
        monkeypatch.setattr(auth, "_read_keychain_token", lambda: "")

        for seq in (1, 2):
            with RunLog(tmp_path, dog="husky", run_kind=f"task-{seq}") as runlog:
                auth.claude_oauth_token_env()
                rows = [e for e in self._events(runlog) if e["event"] == "claude_auth_resolved"]
                assert [r["payload"]["source"] for r in rows] == [auth.AUTH_SOURCE_NONE]

    def test_no_runlog_is_not_an_error(self, monkeypatch: pytest.MonkeyPatch):
        """RunLog の外（``shepherd lead`` の host 経路等）でも解決自体は成立する。"""
        monkeypatch.setattr(auth.sys, "platform", "darwin")
        monkeypatch.setattr(auth.confinement, "is_confined", lambda: False)
        monkeypatch.setenv(auth.CLAUDE_OAUTH_TOKEN_ENV, "sk-ant-oat01-abc")

        assert auth._resolve_claude_oauth_token()[1] == auth.AUTH_SOURCE_ENV


class TestRemedyDoesNotSendUsersToTheShellProfile:
    """#2006 AC-4: 3 箇所（対処文 / docs/desktop-app.md / doctor.md）が同じ警告を持ち、旧案内が残っていない。"""

    def _docs(self) -> dict[str, str]:
        return {
            "LONG_LIVED_TOKEN_REMEDY": auth.LONG_LIVED_TOKEN_REMEDY,
            "docs/desktop-app.md": (REPO_ROOT / "docs" / "desktop-app.md").read_text(encoding="utf-8"),
            "core/doctor/shared/claude-login.md": (REPO_ROOT / "core/doctor/shared/claude-login.md").read_text(
                encoding="utf-8"
            ),
        }

    def test_no_source_tells_users_to_set_the_env_var(self):
        offenders = [name for name, text in self._docs().items() if _FORBIDDEN_ENV_GUIDANCE in text]
        assert offenders == [], f"旧対処（環境変数へ設定）が残っている: {offenders}"

    def test_every_source_warns_against_exporting_from_the_shell_profile(self):
        missing = [name for name, text in self._docs().items() if _NO_RC_EXPORT_PHRASE not in text]
        assert missing == [], f"rc への export を戒める 1 文が無い: {missing}"

    def test_every_source_points_at_the_single_storage(self):
        """保管先の名指しも 3 箇所で揃える（利用者が画面上で欄を見つけられること）。"""
        missing = [name for name, text in self._docs().items() if "Claude 長命トークン" not in text]
        assert missing == [], missing


class _CompletedProcess:
    """``subprocess.run`` の戻り値のうち、``_read_keychain_token`` が見る 2 属性だけを持つ stub。"""

    def __init__(self, returncode: int, stdout: str) -> None:
        self.returncode = returncode
        self.stdout = stdout


def _fail_if_called() -> str:
    raise AssertionError("Keychain を引いてはいけない経路で引いた")
