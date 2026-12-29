"""資料化の画像化に使う同梱 office ツール（``rhodopsin``）の shim と、旧版の shim の取り下げ（#2051 / #2900 / #2946）。

**ホストの実環境から切り離して検証する。** 置き場（``OFFICE_DIR``）と同梱物の置き場を tmp へ向けてから判定する
（``isolated_office_tools``）。
"""

from __future__ import annotations

import errno
import os
import subprocess
import sys
from pathlib import Path

import pytest

from doggies.services import husky_office as office_tools
from doggies.services import husky_rhodopsin as rhodopsin_tools

from tests.conftest import install_office_tool

#: ``isolated_office_tools`` が置き場を tmp へ向ける前に解決した、開発機の同梱 rhodopsin（``make rhodopsin`` の
#: 成果物。無ければ ``None``）。実描画のテストだけが使う（#2900）。
_BUILT_RHODOPSIN = rhodopsin_tools.rhodopsin_binary_path()

#: 旧版の ``_SHIM_TEMPLATE`` が書いた script（2026-09-12 の導入から綴りは変わっていない）。
_LEGACY_SH = (
    '#!/bin/sh\n# doggies が生成した {name} shim（#2092）。手で編集しない — 内容が違えば再生成される。\nexec x "$@"\n'
)


class TestDeniedShim:
    """サンドボックスに deny された shim は「無い」に畳む（#2109）。探索は例外を投げない。"""

    def test_denied_shim_is_none_not_an_exception(self, isolated_office_tools, monkeypatch):
        """読めない shim は ``None``。 # [LOGIC]"""
        shim = install_office_tool(office_tools.shim_dir(), office_tools.RHODOPSIN)
        real_stat = Path.stat

        def fake_stat(self, *args, **kwargs):
            if self == shim:
                raise PermissionError(errno.EPERM, "Operation not permitted", str(shim))
            return real_stat(self, *args, **kwargs)

        monkeypatch.setattr(Path, "stat", fake_stat)

        assert office_tools.find_office_tool(office_tools.RHODOPSIN) is None


@pytest.fixture
def launcher(isolated_office_tools, monkeypatch):
    """Windows の shim 起動口の偽物。開発機に起動口の exe（``rust/doggies-shim`` のビルド）が在るかに依らせない。"""
    launcher = isolated_office_tools / "vendor" / "doggies-shim" / "doggies-shim.exe"
    launcher.parent.mkdir(parents=True)
    launcher.write_bytes(b"MZ fake launcher")
    launcher.chmod(0o755)
    monkeypatch.setattr(office_tools, "shim_launcher_path", lambda: launcher)
    return launcher


class TestWindowsRhodopsinShim:
    """Windows の shim は起動口の exe ＋ 隣の起動内容ファイル（#2119 / #2900）。"""

    @pytest.fixture
    def windows(self, launcher, monkeypatch):
        monkeypatch.setattr(sys, "platform", "win32")
        return launcher

    def test_launcher_is_copied_under_the_tool_name_with_its_target(self, windows):
        """``rhodopsin.exe``（起動口の複写）と ``rhodopsin.target``（1 行 1 引数）を置く。 # [LOGIC]"""
        binary = install_office_tool(office_tools.paths.rhodopsin_vendor_dir(), office_tools.RHODOPSIN)

        (shim,) = office_tools.ensure_office_shims()

        assert shim == office_tools.shim_dir() / "rhodopsin.exe"
        assert shim.read_bytes() == windows.read_bytes()
        target = (office_tools.shim_dir() / "rhodopsin.target").read_text(encoding="utf-8")
        assert target.splitlines() == [str(binary)]

    def test_no_shim_without_the_launcher(self, isolated_office_tools, monkeypatch):
        """起動口の exe が同梱されていなければ置かない（``.cmd`` には落とさない）。 # [LOGIC]"""
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setattr(office_tools, "shim_launcher_path", lambda: None)
        install_office_tool(office_tools.paths.rhodopsin_vendor_dir(), office_tools.RHODOPSIN)

        assert office_tools.ensure_office_shims() == ()


class TestLegacyShimWithdrawal:
    """旧版が置いた soffice / pdftoppm の shim を、doggies の目印がある物だけ取り下げる（#2946 AC-7）。"""

    def _write(self, name: str, body: str | bytes) -> Path:
        path = office_tools.shim_dir() / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(body, str):
            path.write_text(body, encoding="utf-8")
        else:
            path.write_bytes(body)
        return path

    def test_marked_posix_shims_are_withdrawn_and_rhodopsin_is_kept(self, isolated_office_tools):
        """目印のある ``soffice`` / ``pdftoppm`` は消え、``rhodopsin`` の shim は残る。 # [LOGIC]"""
        soffice = self._write("soffice", _LEGACY_SH.format(name="soffice"))
        pdftoppm = self._write("pdftoppm", _LEGACY_SH.format(name="pdftoppm"))
        rhodopsin = self._write("rhodopsin", _LEGACY_SH.format(name="rhodopsin"))

        result = office_tools.withdraw_legacy_office_shims()

        assert result == {"withdrawn": ["soffice", "pdftoppm"], "kept": [], "failed": []}
        assert not soffice.exists() and not pdftoppm.exists()
        assert rhodopsin.exists()
        assert office_tools.legacy_office_shims() == []

    def test_unmarked_files_with_the_same_name_are_left_alone(self, isolated_office_tools):
        """目印の無い同名のファイルは消さない（利用者の物かもしれない）。 # [LOGIC]"""
        mine = self._write("soffice", '#!/bin/sh\nexec /opt/libreoffice/soffice "$@"\n')

        result = office_tools.withdraw_legacy_office_shims()

        assert result == {"withdrawn": [], "kept": ["soffice"], "failed": []}
        assert mine.exists()
        assert office_tools.legacy_office_shims() == ["soffice"]

    def test_windows_pair_is_withdrawn_together_when_the_target_is_ours(self, isolated_office_tools):
        """Windows は ``pdftoppm.target`` が旧い描画部品を指していれば、exe と組で消す。 # [LOGIC]"""
        target = self._write("pdftoppm.target", "C:\\py.exe\n-m\ndoggies.services.yorkie_pdftoppm\n")
        exe = self._write("pdftoppm.exe", b"MZ fake launcher")

        result = office_tools.withdraw_legacy_office_shims()

        assert sorted(result["withdrawn"]) == ["pdftoppm.exe", "pdftoppm.target"]
        assert not target.exists() and not exe.exists()

    def test_windows_pair_is_kept_when_the_target_is_not_ours(self, isolated_office_tools):
        """``.target`` が別物を指していれば、exe も ``.target`` も残す。 # [LOGIC]"""
        self._write("pdftoppm.target", "C:\\poppler\\pdftoppm.exe\n")
        self._write("pdftoppm.exe", b"MZ fake launcher")

        result = office_tools.withdraw_legacy_office_shims()

        assert result["withdrawn"] == []
        assert sorted(result["kept"]) == ["pdftoppm.exe", "pdftoppm.target"]

    def test_unremovable_shim_is_reported_as_failed(self, isolated_office_tools, monkeypatch):
        """消せなかった物は ``failed`` に名前で残す（例外を投げない）。 # [LOGIC]"""
        self._write("soffice", _LEGACY_SH.format(name="soffice"))

        def deny(self, *args, **kwargs):
            raise PermissionError(errno.EPERM, "Operation not permitted", str(self))

        monkeypatch.setattr(Path, "unlink", deny)

        assert office_tools.withdraw_legacy_office_shims() == {"withdrawn": [], "kept": [], "failed": ["soffice"]}

    def test_nothing_to_withdraw_is_silent(self, isolated_office_tools):
        assert office_tools.withdraw_legacy_office_shims() == {"withdrawn": [], "kept": [], "failed": []}


class TestProbeCache:
    """点検の共通の枠（``_cached_probe``）。"""

    def test_no_response_is_not_cached(self, tmp_path):
        """応答なし（timeout）は焼かない。次の会話で測り直す。 # [LOGIC]"""
        cache = tmp_path / "probe.json"
        results = iter(
            [
                {"state": office_tools.PROBE_CONVERT_FAILED, "fonts": [], "detail": office_tools._NO_RESPONSE_DETAIL},
                {"state": office_tools.PROBE_OK, "fonts": ["Noto Sans JP"], "detail": "rc=0"},
            ]
        )

        first = office_tools._cached_probe(cache, "k", lambda: next(results), use_cache=True)
        assert first["state"] == office_tools.PROBE_CONVERT_FAILED
        assert not cache.exists()  # 焼いていない

        second = office_tools._cached_probe(cache, "k", lambda: next(results), use_cache=True)
        assert second["state"] == office_tools.PROBE_OK
        assert cache.exists()  # 確定した結果は焼く
        assert office_tools._cached_probe(cache, "k", lambda: 1 / 0, use_cache=True) == second

    def test_measurement_error_is_convert_failed_with_its_reason(self, tmp_path):
        """測定中の例外は ``convert_failed`` に倒し、理由を detail に残す（例外を投げない）。 # [LOGIC]"""
        result = office_tools._cached_probe(tmp_path / "p.json", "k", lambda: 1 / 0, use_cache=False)

        assert result["state"] == office_tools.PROBE_CONVERT_FAILED
        assert "ZeroDivisionError" in str(result["detail"])


class TestRhodopsinShim:
    """``rhodopsin`` は同梱の実体を office の shim で檻へ注入する（#2900）。"""

    @pytest.fixture
    def supplied(self, isolated_office_tools):
        return install_office_tool(office_tools.paths.rhodopsin_vendor_dir(), office_tools.RHODOPSIN)

    @pytest.mark.skipif(
        sys.platform == "win32",
        reason="Windows の shim は exe と起動内容ファイル。TestWindowsRhodopsinShim で確かめる",
    )
    def test_shim_is_placed_when_the_bundled_binary_exists(self, isolated_office_tools, supplied):
        """実体が在れば shim が置かれ、探索は shim だけを見る。 # [LOGIC] AC-4"""
        shims = office_tools.ensure_office_shims()

        shim = office_tools.shim_dir() / office_tools.RHODOPSIN
        assert shim in shims
        assert office_tools.find_office_tool(office_tools.RHODOPSIN) == shim
        assert os.access(shim, os.X_OK)

    @pytest.mark.skipif(
        sys.platform == "win32",
        reason="Windows の shim は exe と起動内容ファイル。TestWindowsRhodopsinShim で確かめる",
    )
    def test_shim_execs_the_bundled_binary(self, isolated_office_tools, supplied):
        """shim は vendor/ の実体をそのまま exec する（写さない。環境変数も焼かない）。 # [LOGIC]"""
        office_tools.ensure_office_shims()
        body = (office_tools.shim_dir() / office_tools.RHODOPSIN).read_text(encoding="utf-8")

        assert f"'{supplied}' \"$@\"" in body
        assert "RHODOPSIN" not in body

    def test_no_shim_without_the_bundled_binary(self, isolated_office_tools):
        """実体が無ければ置かない（「shim が在る ＝ 実体が在った」）。 # [LOGIC]"""
        assert office_tools.RHODOPSIN not in {p.name for p in office_tools.ensure_office_shims()}
        assert office_tools.find_office_tool(office_tools.RHODOPSIN) is None

    def test_path_never_stands_in_for_the_bundled_binary(self, isolated_office_tools, monkeypatch):
        """PATH に別の rhodopsin が在っても探索は shim だけ（grant に PATH の置き場を載せない）。 # [LOGIC]"""
        other = install_office_tool(isolated_office_tools / "bin", office_tools.RHODOPSIN)
        monkeypatch.setenv("PATH", str(other.parent))

        assert office_tools.find_office_tool(office_tools.RHODOPSIN) is None
        assert office_tools.office_tool_roots() == ()

    def test_grant_and_path_carry_only_the_shim_dir(self, isolated_office_tools, supplied, launcher):
        """grant と PATH は shim の置き場だけ（vendor/ は runtime root か own_asset_roots が担う）。 # [LOGIC] AC-4"""
        office_tools.ensure_office_shims()

        assert office_tools.office_tool_roots() == (office_tools.shim_dir(),)


class TestRhodopsinStatus:
    """``doctor env`` と preflight が同じ理由を出す（#2900 AC-6）。

    理由は not_built / not_executable / unsupported_platform の 3 つ。
    """

    def test_missing_binary_on_a_shipped_platform_is_not_built(self, isolated_office_tools, monkeypatch):
        monkeypatch.setattr(office_tools.sys, "platform", "darwin")

        status = rhodopsin_tools.rhodopsin_status(office_tools.find_office_tool(office_tools.RHODOPSIN))

        assert status["ready"] is False
        assert status["reason"] == rhodopsin_tools.RHODOPSIN_NOT_BUILT
        assert status["found"] is False and status["shim_placed"] is False
        assert "make rhodopsin" in str(status["hint"])

    def test_hint_for_bundled_build_asks_for_update_not_make(self, isolated_office_tools, monkeypatch):
        """配布物（frozen）には make を勧めない。開発環境には入れ直しではなく make を勧める（2026-11-03）。"""
        monkeypatch.setattr(office_tools.sys, "frozen", True, raising=False)
        bundled = office_tools.rhodopsin_setup_hint()
        monkeypatch.delattr(office_tools.sys, "frozen")
        dev = office_tools.rhodopsin_setup_hint()

        assert "make" not in bundled and "更新" in bundled
        assert "make rhodopsin" in dev and "worktree" in dev and "入れ直" not in dev

    def test_missing_binary_elsewhere_is_unsupported_platform(self, isolated_office_tools, monkeypatch):
        monkeypatch.setattr(office_tools.sys, "platform", "linux")

        assert rhodopsin_tools.rhodopsin_missing_reason() == rhodopsin_tools.RHODOPSIN_UNSUPPORTED_PLATFORM

    @pytest.mark.skipif(sys.platform == "win32", reason="Windows に実行ビットは無い")
    def test_non_executable_binary_is_not_executable(self, isolated_office_tools, monkeypatch):
        monkeypatch.setattr(office_tools.sys, "platform", "darwin")
        broken = install_office_tool(office_tools.paths.rhodopsin_vendor_dir(), office_tools.RHODOPSIN)
        broken.chmod(0o644)

        assert rhodopsin_tools.rhodopsin_supplied() is False
        assert rhodopsin_tools.rhodopsin_missing_reason() == rhodopsin_tools.RHODOPSIN_NOT_EXECUTABLE

    def test_supplied_binary_reports_ready_with_the_render_probe(self, isolated_office_tools, monkeypatch, launcher):
        binary = install_office_tool(office_tools.paths.rhodopsin_vendor_dir(), office_tools.RHODOPSIN)
        monkeypatch.setattr(rhodopsin_tools, "rhodopsin_version_text", lambda: "rhodopsin 0.2.0")
        probe = {"state": office_tools.PROBE_OK, "fonts": ["Noto Sans JP"], "detail": "rc=0"}
        monkeypatch.setattr(rhodopsin_tools, "probe_rhodopsin_render", lambda *, use_cache=True: probe)
        office_tools.ensure_office_shims()

        status = rhodopsin_tools.rhodopsin_status(office_tools.find_office_tool(office_tools.RHODOPSIN))

        assert status["ready"] is True and status["reason"] is None
        assert status["origin"] == "doggies-shim" and status["shim_placed"] is True
        assert status["binary"] == str(binary) and status["renderer"] == "rhodopsin 0.2.0"
        assert status["render"] == probe

    def test_render_probe_names_an_unplaced_shim(self, isolated_office_tools):
        """実体は在るのに shim が無いときは ``shim_not_placed``（Windows の起動口欠落と同じ形）。 # [LOGIC]"""
        install_office_tool(office_tools.paths.rhodopsin_vendor_dir(), office_tools.RHODOPSIN)

        probe = rhodopsin_tools.probe_rhodopsin_render(use_cache=False)

        assert probe["state"] == office_tools.PROBE_MISSING
        assert probe["detail"] == rhodopsin_tools.RHODOPSIN_SHIM_NOT_PLACED

    def test_render_probe_is_missing_without_a_shim(self, isolated_office_tools, monkeypatch):
        """shim が無いときの ``missing`` は理由を detail に持つ（preflight がそれを impact に残す）。 # [LOGIC]"""
        monkeypatch.setattr(office_tools.sys, "platform", "darwin")

        probe = rhodopsin_tools.probe_rhodopsin_render(use_cache=False)

        assert probe["state"] == office_tools.PROBE_MISSING
        assert probe["detail"] == rhodopsin_tools.RHODOPSIN_NOT_BUILT


class TestRhodopsinLaunchFailed:
    """起動できない失敗は ``convert_failed``（描けない）に丸めず ``launch_failed`` にする（#3072）。"""

    @pytest.fixture()
    def shim(self, isolated_office_tools, monkeypatch, tmp_path):
        install_office_tool(office_tools.paths.rhodopsin_vendor_dir(), office_tools.RHODOPSIN)
        placed = install_office_tool(office_tools.shim_dir(), office_tools.RHODOPSIN)
        # キャッシュは実機の一時領域に書かれるので、tmp へ寄せる（起動の失敗は焼かないことも確かめる）。
        monkeypatch.setattr(rhodopsin_tools.tempfile, "gettempdir", lambda: str(tmp_path))
        return placed

    def _run_as(self, monkeypatch, outcome):
        def fake_run(argv, **kwargs):
            if isinstance(outcome, BaseException):
                raise outcome
            return subprocess.CompletedProcess(argv, outcome[0], stdout="", stderr=outcome[1])

        monkeypatch.setattr(rhodopsin_tools.subprocess, "run", fake_run)

    def _blocked_oserror(self) -> OSError:
        exc = OSError(22, "An Application Control policy has blocked this file")
        exc.winerror = 4551  # pyright: ignore[reportAttributeAccessIssue] — 型定義では win32 だけの属性
        return exc

    def test_blocked_shim_is_named_with_its_path(self, shim, monkeypatch):
        """shim 自身の起動が 4551 で止められた → ``launch_failed``、detail にパス・4551・アプリ制御。 # [LOGIC] AC-1"""
        self._run_as(monkeypatch, self._blocked_oserror())

        probe = rhodopsin_tools.probe_rhodopsin_render(use_cache=False)

        assert probe["state"] == office_tools.PROBE_LAUNCH_FAILED
        detail = probe["detail"] or ""
        assert str(shim) in detail and "4551" in detail
        assert "アプリ制御" in detail and "未署名" in detail

    def test_blocked_target_behind_the_shim_is_named_and_not_cached(self, shim, monkeypatch, tmp_path):
        """shim が実体を起動できず stderr に ``(os error 4551)`` → 同じ状態で、キャッシュに焼かない。 # [LOGIC] AC-7"""
        stderr = (
            "doggies-shim: cannot start C:\\vendor\\rhodopsin.exe: "
            "An Application Control policy has blocked this file. (os error 4551)\n"
        )
        self._run_as(monkeypatch, (99, stderr))

        probe = rhodopsin_tools.probe_rhodopsin_render()

        assert probe["state"] == office_tools.PROBE_LAUNCH_FAILED
        detail = probe["detail"] or ""
        assert "rc=99" in detail and "os error 4551" in detail and "アプリ制御" in detail
        assert not (tmp_path / rhodopsin_tools._RHODOPSIN_PROBE_CACHE_NAME).exists()

    @pytest.mark.parametrize(
        "outcome",
        [
            pytest.param(OSError(13, "Permission denied"), id="other-oserror"),
            pytest.param(
                (99, "doggies-shim: cannot read C:\\shims\\rhodopsin.target: not found\n"), id="shim-no-target"
            ),
        ],
    )
    def test_other_launch_failures_are_launch_failed_without_app_control(self, shim, monkeypatch, outcome):
        """4551 でない起動の失敗も ``launch_failed``。アプリ制御とは名指さない。 # [LOGIC] AC-3"""
        self._run_as(monkeypatch, outcome)

        probe = rhodopsin_tools.probe_rhodopsin_render()

        assert probe["state"] == office_tools.PROBE_LAUNCH_FAILED
        assert "アプリ制御" not in (probe["detail"] or "")

    @pytest.mark.parametrize(
        "outcome",
        [
            pytest.param((1, "FONT_NOT_FOUND"), id="rc1-rendered-nothing"),
            pytest.param((0, ""), id="rc0-without-manifest"),
            pytest.param((99, "usage error"), id="rc99-from-the-target-itself"),
        ],
    )
    def test_started_but_not_rendered_stays_convert_failed(self, shim, monkeypatch, outcome):
        """起動して描けなかった失敗は今までどおり ``convert_failed``（回帰しない）。 # [LOGIC] AC-3"""
        self._run_as(monkeypatch, outcome)

        probe = rhodopsin_tools.probe_rhodopsin_render(use_cache=False)

        assert probe["state"] == office_tools.PROBE_CONVERT_FAILED


@pytest.mark.skipif(_BUILT_RHODOPSIN is None, reason="vendor/rhodopsin が無い（make rhodopsin 未実行）")
class TestRhodopsinRealRender:
    """実際の同梱 rhodopsin で、shim 経由・同梱フォントだけで日本語 1 行を描く（#2900 AC-5）。"""

    def test_real_shim_renders_a_japanese_slide(self, isolated_office_tools, monkeypatch, tmp_path):
        assert _BUILT_RHODOPSIN is not None
        built_dir = _BUILT_RHODOPSIN.parent
        monkeypatch.setattr(office_tools.paths, "rhodopsin_vendor_dir", lambda: built_dir)
        office_tools.ensure_office_shims()
        shim = office_tools.find_office_tool(office_tools.RHODOPSIN)
        assert shim is not None

        rhodopsin_tools._build_rhodopsin_probe_fixture(tmp_path / "deck.pptx")
        # Windows の subprocess は実行するものを env ではなく親の PATH で探すので、親の PATH に置く。
        monkeypatch.setenv("PATH", f"{office_tools.shim_dir()}{os.pathsep}/usr/bin:/bin")
        result = subprocess.run(
            [
                "rhodopsin",
                str(tmp_path / "deck.pptx"),
                "--out",
                str(tmp_path / "out"),
                "--width",
                "320",
                "--no-system-fonts",
                "--font-file",
                str(rhodopsin_tools._rhodopsin_probe_font()),
            ],
            capture_output=True,
            text=True,
            check=False,
        )

        assert result.returncode == 0, result.stderr
        assert (tmp_path / "out" / "manifest.json").is_file()
        probe = rhodopsin_tools.probe_rhodopsin_render(use_cache=False)
        assert probe["state"] == office_tools.PROBE_OK, probe
        assert (rhodopsin_tools.rhodopsin_version_text() or "").startswith("rhodopsin ")
