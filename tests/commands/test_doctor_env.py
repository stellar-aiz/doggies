"""``doggies doctor env``（事前診断）の契約。

本コマンドは **壊れた環境で動くことが存在意義**なので、テストも「欠けている / 壊れている」
側を主に固定する。とくに次の 2 つは実機（Windows ja-JP、2026-08-31）で実際に踏んだ挙動で、
回帰すると診断そのものが失われる:

- cp932 の console でも診断が最後まで出ること（表の記号で ``UnicodeEncodeError`` を出さない）
- ``--json`` が console の encoding に関わらず厳密な UTF-8 バイトで出ること
"""

from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands import doctor_env
from doggies.models.settings import SCHEMA_VERSION

from .conftest import squash
from doggies.paths import user_config_dir
from doggies.services.runlog_paths import project_logs


class TestCollect:
    def test_all_sections_present(self):
        """どの platform でも同じセクション集合を返す（消費側が形を仮定できる）。 # [LOGIC]"""
        report = doctor_env.collect()
        assert set(report) == {
            "platform",
            "wire_encoding",
            "console_encoding",
            "confinement",
            "stt",
            "systap",
            "speech",
            "audio",
            "office",
            "llm",
            "settings",
            "desktop_secret_access",
            "desktop_lifecycle",
            "desktop_chat_attachments",
            "desktop_project_files",
            "recent_degrade",
            "recent_pack",
            "plugins",
            "connectors",
            "store_migration",
            "spines",
        }

    def test_a_failing_section_does_not_take_down_the_rest(self):
        """1 セクションの例外は ``error`` へ畳み、他のセクションは出す。 # [LOGIC]

        環境が壊れているときほどこの出力が要る。全部落とすと観測手段ごと失う。
        """
        with patch.object(doctor_env, "_probe_systap", side_effect=RuntimeError("boom")):
            report = doctor_env.collect()
        assert report["systap"] == {"error": "RuntimeError: boom"}
        assert "platform" in report["platform"] or "error" in report["platform"]
        assert report["confinement"].get("active")


def test_project_file_diagnostics_allowlist(tmp_path: Path) -> None:
    from doggies.services.desktop_applog import probe_project_files, project_file_rows

    (tmp_path / "doggies-desktop.log").write_text(
        "doggies-desktop started\n"
        "project_file action=read outcome=failed kind=encoding target=charter entry=desktop_editor\n"
        "project_file action=save outcome=failed kind=conflict target=charter entry=desktop_editor\n"
        "project_file action=save outcome=saved target=charter entry=desktop_editor\n"
        "project_file action=read outcome=failed kind=command_unavailable target=charter entry=desktop_editor\n"
        "project_file action=save outcome=saved target=secret-body entry=desktop_editor\n",
        encoding="utf-8",
    )
    report = probe_project_files(tmp_path)
    assert [item["outcome"] for item in report["operations"]] == ["failed", "failed", "saved", "failed"]
    assert report["operations"][-1]["kind"] == "command_unavailable"
    assert report["rejected_lines"] == 1
    assert "secret-body" not in str(project_file_rows(report))


def test_project_file_diagnostics_reads_desktop_image_outcomes(tmp_path: Path) -> None:
    """画像プレビュー（#2962）の読み取りも同じ語彙で拾い、rejected に落とさない。"""
    from doggies.services.desktop_applog import probe_project_files

    (tmp_path / "doggies-desktop.log").write_text(
        "doggies-desktop started\n"
        "project_file action=read outcome=ready target=other entry=desktop_image bytes=2048\n"
        "project_file action=read outcome=missing target=other entry=desktop_image\n"
        "project_file action=read outcome=failed kind=too_large target=other entry=desktop_image\n"
        "project_file action=read outcome=failed kind=extension target=other entry=desktop_image\n",
        encoding="utf-8",
    )
    report = probe_project_files(tmp_path)
    assert report["rejected_lines"] == 0
    assert [item["outcome"] for item in report["operations"]] == ["ready", "missing", "failed", "failed"]
    assert {item["entry"] for item in report["operations"]} == {"desktop_image"}
    assert report["operations"][0]["bytes"] == "2048"
    assert [item.get("kind") for item in report["operations"][2:]] == ["too_large", "extension"]


class TestSttProbe:
    def test_reports_post_meeting_models_without_whisper_cpp(self):
        """会議後の文字起こしのモデルだけを出し、whisper.cpp の実行ファイルと ggml モデルは見ない。 # [LOGIC]"""
        result = doctor_env._probe_stt("ja")
        assert result["language"] == "ja"
        from doggies.commands.shepherd.setup import resolve_model_keys

        assert "whisper-cli" not in json.dumps(result) and "kotoba" not in json.dumps(result)
        assert sorted(result["models"]) == resolve_model_keys()
        assert result["models"]["haas-ja-v1.5-int8"]["name"].endswith("encoder.onnx")


class TestOfficeProbe:
    """資料化の画像化に使う同梱 ``rhodopsin``（#2051 / #2900）。公式 PPTX スキルの道具は見ない（#2946）。

    判定は husky の ``services/husky_office`` に委ねてある（探索をここに再実装しない）ので、テストも
    その module の探索点を tmp へ寄せてから見る。
    """

    def test_only_rhodopsin_is_reported(self, isolated_office_tools):
        """LibreOffice と pdftoppm は出さない。不在を警告しない（#2946 AC-8）。 # [LOGIC]"""
        office = doctor_env._probe_office()

        assert set(office["tools"]) == {"rhodopsin"}
        assert "conversion" not in office
        assert office["legacy_shims"] == []

    def test_rhodopsin_reports_its_reason_and_render_failure(self, isolated_office_tools, monkeypatch):
        """rhodopsin は理由と描画プローブの失敗を人間向けの行にも出す（#2900 AC-6 / AC-7）。 # [LOGIC]"""
        from tests.conftest import install_office_tool

        from doggies.services import husky_office, husky_rhodopsin

        monkeypatch.setattr(husky_office.sys, "platform", "darwin")
        info = doctor_env._probe_office()["tools"]["rhodopsin"]
        assert (info["ready"], info["reason"]) == (False, husky_rhodopsin.RHODOPSIN_NOT_BUILT)
        rows = dict(doctor_env._office_rows(doctor_env._probe_office()))
        assert "not_built" in rows["rhodopsin"] and "make rhodopsin" in rows["rhodopsin"]

        install_office_tool(husky_office.paths.rhodopsin_vendor_dir(), husky_office.RHODOPSIN)
        husky_office.ensure_office_shims()
        failed = {"state": husky_office.PROBE_CONVERT_FAILED, "fonts": [], "detail": "rc=1 stderr=FONT_NOT_FOUND"}
        monkeypatch.setattr(husky_rhodopsin, "probe_rhodopsin_render", lambda *, use_cache=True: failed)
        monkeypatch.setattr(husky_rhodopsin, "rhodopsin_version_text", lambda: "rhodopsin 0.2.0")
        rows = dict(doctor_env._office_rows(doctor_env._probe_office()))
        assert "convert_failed" in rows["rhodopsin"] and "FONT_NOT_FOUND" in rows["rhodopsin"]

    def test_rhodopsin_render_names_an_app_control_block(self, isolated_office_tools, monkeypatch):
        """アプリ制御が起動を止めたら、render の状態と止められたパスを人間向けの行に出す（#3072）。 # [LOGIC] AC-4"""
        from tests.conftest import install_office_tool

        from doggies.services import husky_office, husky_rhodopsin

        install_office_tool(husky_office.paths.rhodopsin_vendor_dir(), husky_office.RHODOPSIN)
        shim = install_office_tool(husky_office.shim_dir(), husky_office.RHODOPSIN)
        blocked = OSError(22, "An Application Control policy has blocked this file")
        blocked.winerror = 4551  # pyright: ignore[reportAttributeAccessIssue] — 型定義では win32 だけの属性

        def fake_run(argv, **kwargs):
            raise blocked

        monkeypatch.setattr(husky_rhodopsin.subprocess, "run", fake_run)
        monkeypatch.setattr(husky_rhodopsin, "rhodopsin_version_text", lambda: "rhodopsin 0.3.0")

        office = doctor_env._probe_office()
        assert office["tools"]["rhodopsin"]["render"]["state"] == husky_office.PROBE_LAUNCH_FAILED
        row = dict(doctor_env._office_rows(office))["rhodopsin"]
        assert "launch_failed" in row and "アプリ制御" in row and str(shim) in row

    def test_lowercase_origin_survives_rich_markup(self):
        """人間向けの行で出所（``[doggies-shim]``）が消えない。 # [LOGIC] AC-12

        rich は小文字始まりの ``[...]`` を装飾タグとして解釈して描画から落とす。
        """
        from rich.console import Console

        office = {"tools": {"rhodopsin": {"found": True, "path": None, "origin": "doggies-shim"}}}
        console = Console(record=True, width=200)
        console.print(dict(doctor_env._office_rows(office))["rhodopsin"])

        assert "[doggies-shim]" in console.export_text()

    def test_leftover_legacy_shims_are_named(self, isolated_office_tools):
        """旧版の shim が取り下げられずに残っていれば、名前で出す（#2946 AC-7）。 # [LOGIC]"""
        from doggies.services import husky_office

        husky_office.shim_dir().mkdir(parents=True)
        (husky_office.shim_dir() / "soffice").write_text("#!/bin/sh\n", encoding="utf-8")

        office = doctor_env._probe_office()

        assert office["legacy_shims"] == ["soffice"]
        assert "soffice" in dict(doctor_env._office_rows(office))["旧い shim"]

    def test_output_declares_that_it_measured_the_host(self, isolated_office_tools):
        """**観測地点を出力に書く**（#2051）。これが無いと貼られた側が誤診する。 # [LOGIC] AC-6"""
        office = doctor_env._probe_office()

        assert office["observed_from"] == "host"
        assert "host の視界" in office["note"]

    def test_confined_run_declares_itself_as_confined(self, isolated_office_tools, monkeypatch):
        """confined の中から走ったら、そう名乗る（host と偽らない）。 # [LOGIC] AC-6"""
        from doggies.services.confinement import IN_CONTAINER_ENV

        monkeypatch.setenv(IN_CONTAINER_ENV, "1")

        office = doctor_env._probe_office()

        assert office["observed_from"] == "confined"
        # note も観測地点に合わせる。静的な 1 本だと「観測地点: confined」の隣で
        # 「host の視界である」と書く自己矛盾になる。
        assert "confined 子の視界" in office["note"]
        assert "host の視界" not in office["note"]

    def test_office_does_not_affect_the_exit_code(self, isolated_office_tools):
        """欠落は非致命。``spines`` に混ぜない（終了コードを動かさない）。 # [LOGIC] AC-7"""
        report = doctor_env.collect()

        assert report["office"]["tools"]["rhodopsin"]["found"] is False
        assert "office" not in report["spines"]
        assert all("office" not in name for name in report["spines"])

    def test_human_output_lists_rhodopsin_only(self, isolated_office_tools):
        """人間向け出力にも載る（``--json`` だけに載せても読まれない）。LibreOffice は出ない。 # [LOGIC]"""
        result = CliRunner().invoke(cli, ["doctor", "env"])

        # 到達不能な spine があれば exit 1 になるので、コードではなく出力を見る。
        assert "rhodopsin" in result.output
        assert "soffice" not in result.output
        assert "LibreOffice" not in result.output

    def test_human_output_declares_the_observation_scope(self, isolated_office_tools):
        """人間向け出力にも観測地点と注意書きが出る（JSON だけでは読まれない）。 # [LOGIC] AC-6"""
        result = CliRunner().invoke(cli, ["doctor", "env"])

        assert "観測地点" in result.output
        # rich の 80 桁折り返しで空白が消えるため、畳んでから部分一致を見る。
        assert "の視界である" in squash(result.output)


class TestWireEncoding:
    """wire が「報告」ではなく「実際に書けたか」で判定されること。"""

    def test_cp932_stdout_is_reported_as_broken(self):
        """cp932 では日本語が UTF-8 として読めず、CP932 外の文字は encode できない。 # [LOGIC]

        実機で観測した 2 つの壊れ方（消費側のデコード失敗 / 子プロセスの例外）を両方立てる。
        """
        with patch.object(doctor_env.sys, "stdout", SimpleNamespace(encoding="cp932")):
            result = doctor_env._probe_wire_encoding()
        assert result["encoding"] == "cp932"
        assert result["japanese"]["encodable"] is True
        assert result["japanese"]["utf8_decodable"] is False
        assert result["non_cp932"]["encodable"] is False
        assert result["ok"] is False

    def test_utf8_stdout_is_reported_as_ok(self):
        """UTF-8 なら両方通る（判定が広すぎない）。 # [LOGIC]"""
        with patch.object(doctor_env.sys, "stdout", SimpleNamespace(encoding="utf-8")):
            result = doctor_env._probe_wire_encoding()
        assert result["ok"] is True


class TestConsoleEncoding:
    """人間向け console（Rich / print）の退避状態が観測できること（#1996 G-D）。"""

    @staticmethod
    def _probe(*, out: str, out_errors: str, err: str = "utf-8", err_errors: str = "strict"):
        streams = (
            io.TextIOWrapper(io.BytesIO(), encoding=out, errors=out_errors),
            io.TextIOWrapper(io.BytesIO(), encoding=err, errors=err_errors),
        )
        with patch.object(doctor_env.sys, "stdout", streams[0]), patch.object(doctor_env.sys, "stderr", streams[1]):
            return doctor_env._probe_console_encoding()

    def test_raw_cp932_console_is_reported_as_crash_risk(self):
        """AC-6: seam が効いていない cp932 端末 = CP932 外グリフでプロセスが落ちる。 # [LOGIC]"""
        result = self._probe(out="cp932", out_errors="strict")
        assert result["stdout"]["verdict"] == "crash_risk"
        assert result["verdict"] == "crash_risk"
        assert result["ok"] is False

    def test_hardened_cp932_console_is_degraded_not_fatal(self):
        """AC-6: cp932 + ``errors=replace`` は「落ちない（degraded）が desktop へは渡せない」。 # [LOGIC]

        #1996 の初版判定はここを ``ok: True`` としていた。crash 安全性しか見ていなかったので、
        **desktop が読めない cp932 バイトを出す状態**（#2026 の実機症状）を doctor が「問題なし」と
        報告してしまっていた。2 軸に分けて、片方だけ緑になることを防ぐ。
        """
        result = self._probe(out="cp932", out_errors="replace")
        assert result["verdict"] == "degraded"  # crash はしない
        assert result["desktop_transport"] == "incompatible"  # が、desktop は decode できない
        assert result["ok"] is False

    def test_utf8_console_is_transport_compatible(self):
        """AC-6: UTF-8 に統一された stream は 2 軸とも緑。 # [LOGIC]"""
        result = self._probe(out="utf-8", out_errors="replace")
        assert (result["verdict"], result["desktop_transport"]) == ("ok", "compatible")
        assert result["ok"] is True

    def test_stderr_alone_can_condemn_the_transport(self):
        """AC-6: stdout が UTF-8 でも stderr が cp932 なら転送は不成立（#2026 の実機配線）。 # [LOGIC]"""
        result = self._probe(out="utf-8", out_errors="replace", err="cp932", err_errors="replace")
        assert result["desktop_transport"] == "incompatible"

    def test_stderr_alone_can_condemn_the_verdict(self):
        """``--json`` の子は人間向け出力が stderr へ流れる（そこが落ちれば犬が落ちる）。 # [LOGIC]"""
        result = self._probe(out="utf-8", out_errors="strict", err="cp932", err_errors="strict")
        assert result["stdout"]["verdict"] == "ok"
        assert result["verdict"] == "crash_risk"

    def test_utf8_console_is_ok(self):
        """判定が広すぎない（UTF-8 端末は退避すら起きない）。 # [LOGIC]"""
        assert self._probe(out="utf-8", out_errors="strict")["verdict"] == "ok"

    def test_snapshot_records_console_and_frozen(self):
        """AC-7: RunLog ``env_snapshot`` から run 当時の console 状態を復元できる。 # [LOGIC]"""
        snap = doctor_env.snapshot()
        console = snap["console_encoding"]
        assert console["verdict"] in {"ok", "degraded", "crash_risk"}
        assert set(console["stdout"]) >= {"encoding", "errors", "verdict"}
        assert console["desktop_transport"] in {"compatible", "incompatible"}
        assert "frozen" in console
        assert "frozen" in snap and "stdout_encoding" in snap


class TestSpinePrediction:
    """3 spine の到達可能性が、測った値だけから導かれること。"""

    @staticmethod
    def _sections(*, launch: bool, auth: bool = True, mic: bool = True, one_shot: bool = True):
        return {
            "confinement": {
                "active": "windows-tool-gate",
                "persistent_launch": launch,
                "one_shot_run": one_shot,
            },
            "stt": {"models": {"haas-ja-v1.5-int8": {"state": "ready" if mic else "missing"}}},
            "audio": {"local_recording": True},
            "llm": {"auth_ok": auth},
        }

    def test_no_launch_kills_both_llm_spines(self):
        """``launch`` が無いと pre-meeting とバックヤードチャットが**同時に**落ちる。 # [LOGIC]

        listen は pre-meeting を advice worker の内側で回すため、worker が起きなければ
        両方失われる。片方だけ生き残る予測を出すとユーザーの期待を誤らせる。
        """
        spines = doctor_env._predict_spines(self._sections(launch=False))
        assert spines["pre_meeting"]["reachable"] is False
        assert spines["chat"]["reachable"] is False
        assert "launch" in spines["pre_meeting"]["reason"]

    def test_transcription_and_post_meeting_survive_without_launch(self):
        """worker が無くても文字起こしと post-meeting は別経路なので落とさない。 # [LOGIC]"""
        spines = doctor_env._predict_spines(self._sections(launch=False))
        assert spines["transcription"]["reachable"] is True
        assert spines["post_meeting"]["reachable"] is True

    def test_missing_auth_blocks_every_llm_spine(self):
        """認証 env が無ければ LLM を回す spine は全滅する（音声系は無関係に生きる）。 # [LOGIC]"""
        spines = doctor_env._predict_spines(self._sections(launch=True, auth=False))
        assert spines["pre_meeting"]["reachable"] is False
        assert spines["post_meeting"]["reachable"] is False
        assert spines["transcription"]["reachable"] is True

    def test_all_green(self):
        """揃っていれば全部 True（判定が悲観に偏っていない）。 # [LOGIC]"""
        spines = doctor_env._predict_spines(self._sections(launch=True))
        assert all(info["reachable"] is True for info in spines.values())


class TestAuthProbe:
    """``auth_ok`` の platform 契約。

    macOS / Linux では ``claude login`` の資格情報（Keychain / ~/.claude/.credentials.json）が
    confined 子へ grant される（seatbelt.credential_dirs）ため、env が空でも LLM は回る。
    ここを env だけで判定すると macOS の開発者全員に偽の NG を出す — 初版が実際に持っていた
    欠陥で、回帰させない。
    """

    @staticmethod
    def _probe(platform: str, *, env: bool, cred_file: bool, keychain: bool):
        with (
            patch.object(doctor_env.sys, "platform", platform),
            patch.object(doctor_env.os.environ, "get", return_value="x" if env else None),
            patch.object(doctor_env.Path, "home", return_value=doctor_env.Path("/nonexistent-home")),
            patch.object(doctor_env, "_probe_macos_keychain", return_value=keychain),
            patch.object(doctor_env.shutil, "which", return_value=None),
        ):
            if cred_file:
                with patch.object(doctor_env.Path, "is_file", return_value=True):
                    return doctor_env._probe_llm()
            return doctor_env._probe_llm()

    def test_darwin_credentials_file_counts_without_env(self):
        """macOS: env が空でも credentials ファイルがあれば auth_ok。 # [LOGIC]"""
        info = self._probe("darwin", env=False, cred_file=True, keychain=False)
        assert info["auth_ok"] is True

    def test_darwin_keychain_counts_without_env(self):
        """macOS: env が空でも Keychain にあれば auth_ok。 # [LOGIC]"""
        info = self._probe("darwin", env=False, cred_file=False, keychain=True)
        assert info["auth_ok"] is True

    def test_win32_ignores_credentials_file(self):
        """Windows: confined 子は host プロファイル非到達なので env だけを見る。 # [LOGIC]

        credentials ファイルが**あっても** auth_ok にしない — ここを緩めると今度は
        Windows 側で「doctor は OK と言うのに listen は認証エラー」という逆の嘘になる。
        """
        info = self._probe("win32", env=False, cred_file=True, keychain=False)
        assert info["auth_ok"] is False

    def test_env_counts_everywhere(self):
        """env が立っていればどの platform でも auth_ok。 # [LOGIC]"""
        for plat in ("darwin", "linux", "win32"):
            assert self._probe(plat, env=True, cred_file=False, keychain=False)["auth_ok"] is True


class TestBuildProbeIntegration:
    """``build``（#2232）が ``snapshot()`` に正しく統合されていること。

    probe 本体（editable 判定・git commit・playwright/browser）の単体テストは
    ``doctor_env.py`` の行数上限対策で切り出した ``doggies.services.build_identity`` の
    ``tests/services/test_build_identity.py`` にある。ここでは統合点（``snapshot()`` の
    出力に載ること・例外を畳んで他セクションを巻き添えにしないこと）だけを見る。
    """

    def test_snapshot_includes_build_section(self):
        """``snapshot()`` の出力に ``build`` が載る。 # [LOGIC] AC-3"""
        snap = doctor_env.snapshot()
        assert "build" in snap
        assert set(snap["build"]) >= {"doggies", "editable", "git", "playwright", "browser"}

    def test_build_probe_failure_does_not_take_down_snapshot(self):
        """``build`` セクションが例外を投げても ``snapshot()`` 全体は落ちない。 # [LOGIC]"""
        with patch.object(doctor_env, "probe_build", side_effect=RuntimeError("boom")):
            snap = doctor_env.snapshot()
        assert snap["build"] == {"error": "RuntimeError: boom"}
        assert "console_encoding" in snap

    def test_env_snapshot_and_runlog_summary_agree(self, tmp_path):
        """同じ run の ``env_snapshot.build`` と ``summary.json.build`` が一致する。 # [LOGIC] AC-3

        #2238 で ``build`` は全犬の ``summary.json`` にも載るようになったが、shepherd の
        ``env_snapshot`` からは**外さない**（意思決定 2 — 2026-09-20 以降の既存ログと
        診断の手引き（``core/doctor/common.md``）の読み方を分岐させない）。二重に載っても drift しないことの根拠は
        ``probe_build()`` の ``lru_cache`` なので、そこをここで固定する。
        """
        from doggies.services import build_identity
        from doggies.services.runlog import RunLog

        build_identity.probe_build.cache_clear()
        try:
            with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as runlog:
                runlog.event_sync("env_snapshot", snapshot=doctor_env.snapshot())
            events = [json.loads(line) for line in runlog.events_path.read_text(encoding="utf-8").splitlines()]
            summary = json.loads(runlog.summary_path.read_text(encoding="utf-8"))
        finally:
            build_identity.probe_build.cache_clear()

        snapshot_build = events[0]["payload"]["snapshot"]["build"]
        assert snapshot_build == summary["build"]


class TestRecentDegrade:
    """直近 1 件の shepherd セッションの launch degrade（#1453 の実行時イベント）検知（#2023）。

    静的チェックのみだった ``doctor env`` に唯一の実行時イベント読み取りを足す。汎用の
    RunLog read API は使わず、``summary.json`` を直接読むだけの軽量チェックであること自体を
    ここで固定する。
    """

    @staticmethod
    def _write_session(logs_dir, name: str, summary: dict | None) -> None:
        session_dir = logs_dir / name
        session_dir.mkdir(parents=True)
        if summary is not None:
            (session_dir / "summary.json").write_text(json.dumps(summary), encoding="utf-8")

    def test_degraded_latest_session_is_detected(self, tmp_path, monkeypatch):
        """degrade したセッションの ``summary.json`` を検知・表示する。 # [LOGIC] AC-1"""
        monkeypatch.chdir(tmp_path)
        logs_dir = project_logs(tmp_path) / "shepherd"
        self._write_session(logs_dir, "20260101-090000-listen", {"worker_launch_degraded": True})
        result = doctor_env._probe_recent_degrade()
        assert result["checked"] is True
        assert result["degraded"] is True
        assert result["session"] == "20260101-090000-listen"

    def test_only_latest_session_is_consulted(self, tmp_path, monkeypatch):
        """複数セッションがある場合、名前（timestamp prefix）で最新のものだけを見る。 # [LOGIC]"""
        monkeypatch.chdir(tmp_path)
        logs_dir = project_logs(tmp_path) / "shepherd"
        self._write_session(logs_dir, "20260101-090000-listen", {"worker_launch_degraded": True})
        self._write_session(logs_dir, "20260102-090000-listen", {"worker_launch_degraded": False})
        result = doctor_env._probe_recent_degrade()
        assert result["session"] == "20260102-090000-listen"
        assert result["degraded"] is False

    def test_no_degrade_reports_clean_not_unknown(self, tmp_path, monkeypatch):
        """degrade の無いセッションのみの場合、誤検知せず「degrade 無し」を示す。 # [LOGIC] AC-2"""
        monkeypatch.chdir(tmp_path)
        logs_dir = project_logs(tmp_path) / "shepherd"
        self._write_session(logs_dir, "20260101-090000-listen", {"status": "completed"})
        result = doctor_env._probe_recent_degrade()
        assert result["checked"] is True
        assert result["degraded"] is False

    def test_no_sessions_does_not_crash(self, tmp_path, monkeypatch):
        """セッションが1件も無い（初回実行等）場合でもクラッシュしない。 # [LOGIC] AC-3"""
        monkeypatch.chdir(tmp_path)
        result = doctor_env._probe_recent_degrade()
        assert result["checked"] is False
        assert result["degraded"] is None

    def test_missing_summary_json_does_not_crash(self, tmp_path, monkeypatch):
        """セッションディレクトリはあるが ``summary.json`` が無い場合もクラッシュしない。 # [LOGIC]"""
        monkeypatch.chdir(tmp_path)
        logs_dir = project_logs(tmp_path) / "shepherd"
        self._write_session(logs_dir, "20260101-090000-listen", None)
        result = doctor_env._probe_recent_degrade()
        assert result["checked"] is True
        assert result["degraded"] is None

    def test_corrupt_summary_json_does_not_crash(self, tmp_path, monkeypatch):
        """``summary.json`` が壊れている場合も例外を投げず ``error`` へ畳む。 # [LOGIC]"""
        monkeypatch.chdir(tmp_path)
        logs_dir = project_logs(tmp_path) / "shepherd"
        session_dir = logs_dir / "20260101-090000-listen"
        session_dir.mkdir(parents=True)
        (session_dir / "summary.json").write_text("{not json", encoding="utf-8")
        result = doctor_env._probe_recent_degrade()
        assert result["checked"] is True
        assert result["degraded"] is None
        assert "error" in result

    def test_collect_json_field_present_without_breaking_existing_fields(self, tmp_path, monkeypatch):
        """``--json`` 出力に新フィールドが追加され、既存フィールドは壊れない。 # [BUILD] AC-4"""
        monkeypatch.chdir(tmp_path)
        report = doctor_env.collect()
        assert "recent_degrade" in report
        assert report["recent_degrade"]["checked"] is False
        # 既存セクションは無傷
        assert "confinement" in report
        assert "spines" in report


class TestRecentPack:
    """#59: 依存パックからの導入（``deps ensure --pack``）の直近の run を、LLM も project も使わずに読む。"""

    @pytest.fixture(autouse=True)
    def _own_home(self, tmp_path, monkeypatch):
        """``~/.doggies/logs/deps/`` を、ほかのテストが残した run と混ぜない。"""
        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("USERPROFILE", str(home))

    @staticmethod
    def _write_run(home: Path, run_id: str, events: list[tuple[str, dict]], summary: dict | None) -> None:
        run = home / ".doggies" / "logs" / "deps" / run_id
        run.mkdir(parents=True)
        lines = [json.dumps({"event": name, "payload": payload}, ensure_ascii=False) for name, payload in events]
        (run / "events.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
        if summary is not None:
            (run / "summary.json").write_text(json.dumps(summary), encoding="utf-8")

    def _refused(self, home: Path, run_id: str = "20261207-101010-pack") -> None:
        self._write_run(
            home,
            run_id,
            [
                (
                    "setup_pack_started",
                    {
                        "pack": "/media/pack",
                        "pack_exists": True,
                        "files": [{"key": "test-model", "path": "/media/pack/models/encoder.onnx", "exists": False}],
                        "plugins": [],
                    },
                ),
                (
                    "setup_pack_plugin_installed",
                    {"name": "alpha", "version": "0.3.0", "outcome": "replaced", "previous_version": "0.2.0"},
                ),
                (
                    "setup_pack_plugin_refused",
                    {"name": "beta", "detail_code": "not_pack_plugin", "message": "beta は clone で入っている"},
                ),
                ("setup_pack_asset_download_failed", {"asset": "plugin:beta@1.0.0", "error": "上書きしません"}),
            ],
            {
                "pack": "/media/pack",
                "succeeded_assets": ["plugin:alpha@0.3.0"],
                "failed_assets": ["onnx:haas-ja-v1.5-int8", "plugin:beta@1.0.0"],
                "failed_reasons": [{"reason": "setup_pack_failed"}],
            },
        )

    def test_reads_latest_run_with_plugin_outcomes(self):
        """直近の run の成否・無かったモデル・失敗の理由・plugin ごとの結果を出す。 # [LOGIC]"""
        home = Path.home()
        self._write_run(home, "20261201-000000-pack", [], {"succeeded_assets": [], "failed_assets": []})
        self._refused(home)
        result = doctor_env._probe_recent_pack()
        assert result["checked"] is True and result["run_id"] == "20261207-101010-pack"
        assert result["ok"] is False
        assert result["pack"] == "/media/pack" and result["pack_exists"] is True
        assert result["missing_files"] == ["/media/pack/models/encoder.onnx"]
        assert result["failed_reasons"] == ["setup_pack_failed"]
        assert result["asset_errors"] == [{"asset": "plugin:beta@1.0.0", "error": "上書きしません"}]
        assert [(p["name"], p["outcome"]) for p in result["plugins"]] == [("alpha", "replaced"), ("beta", "refused")]
        assert result["plugins"][1]["detail_code"] == "not_pack_plugin"

        text = squash(str(dict(doctor_env._recent_pack_rows(result))))
        assert "失敗あり" in text and "not_pack_plugin" in text and "（前の版0.2.0）" in text

    def test_shows_skipped_entries_and_unreadable_plugins_folder(self):
        """``plugins/`` 直下で飛ばした物の名前と、``plugins/`` を読めなかった理由を出す。 # [LOGIC]"""
        self._write_run(
            Path.home(),
            "20261208-000000-pack",
            [
                (
                    "setup_pack_started",
                    {
                        "pack": "/media/pack",
                        "pack_exists": True,
                        "files": [],
                        "plugins": [],
                        "plugins_skipped": ["alpha.zip", "desktop.ini"],
                        "plugins_error": "PermissionError: denied",
                    },
                )
            ],
            {"succeeded_assets": [], "failed_assets": ["plugins"]},
        )
        result = doctor_env._probe_recent_pack()
        assert result["plugins_skipped"] == ["alpha.zip", "desktop.ini"]
        assert result["plugins_error"] == "PermissionError: denied"
        rows = dict(doctor_env._recent_pack_rows(result))
        assert "alpha.zip" in rows["plugins/ で飛ばした物"] and "desktop.ini" in rows["plugins/ で飛ばした物"]
        assert "PermissionError: denied" in rows["plugins/ を読めない"]

    def test_old_run_without_skipped_fields(self):
        """``plugins_skipped`` を持たない run でも落ちず、行を増やさない。 # [LOGIC]"""
        self._refused(Path.home())
        result = doctor_env._probe_recent_pack()
        assert result["plugins_skipped"] == [] and result["plugins_error"] is None
        assert not [label for label, _ in doctor_env._recent_pack_rows(result) if label.startswith("plugins/")]

    def test_success_and_unfinished_runs(self):
        """失敗が無ければ成功、``succeeded_assets`` が無ければ途中で終わった（判定しない）。 # [LOGIC]"""
        home = Path.home()
        self._write_run(home, "20261207-000000-pack", [], {"succeeded_assets": ["onnx:x"], "failed_assets": []})
        assert doctor_env._probe_recent_pack()["ok"] is True
        self._write_run(home, "20261207-000001-pack", [], {"pack": "/p"})
        result = doctor_env._probe_recent_pack()
        assert result["run_id"] == "20261207-000001-pack" and result["ok"] is None

    def test_no_runs_is_unchecked_not_success(self):
        """run が無ければ未検査（成功と取り違えない）。ほかの名前の dir は数えない。 # [LOGIC]"""
        (Path.home() / ".doggies" / "logs" / "deps" / "20261207-000000-other").mkdir(parents=True)
        result = doctor_env._probe_recent_pack()
        assert result["checked"] is False and result["ok"] is None
        assert "未検査" in str(doctor_env._recent_pack_rows(result))

    def test_missing_summary_is_folded_into_error(self):
        """``summary.json`` が無くても落ちず ``error`` に畳む。 # [LOGIC]"""
        self._write_run(Path.home(), "20261207-000000-pack", [], None)
        result = doctor_env._probe_recent_pack()
        assert result["checked"] is True and result["ok"] is None and "error" in result

    def test_same_second_runs_are_ordered_by_number(self):
        """同じ秒の run は通し番号の数で並べる（``-pack-10`` が ``-pack-2`` より新しい）。 # [LOGIC]"""
        home = Path.home()
        for run_id in ("20261207-000000-pack", "20261207-000000-pack-2", "20261207-000000-pack-10"):
            self._write_run(home, run_id, [], {"succeeded_assets": [], "failed_assets": []})
        assert doctor_env._probe_recent_pack()["run_id"] == "20261207-000000-pack-10"
        self._write_run(home, "20261207-000001-pack", [], {"succeeded_assets": [], "failed_assets": []})
        assert doctor_env._probe_recent_pack()["run_id"] == "20261207-000001-pack"

    def test_plugin_rows_survive_rich_markup(self):
        """版・結果・コードの ``[...]`` を Rich のタグとして読まない（``1.0[beta]`` で落ちず、消えない）。

        # [LOGIC]
        """
        from rich.console import Console

        self._write_run(
            Path.home(),
            "20261207-000000-pack",
            [
                (
                    "setup_pack_plugin_installed",
                    {"name": "alpha", "version": "1.0[beta]", "outcome": "replaced", "previous_version": "0.9[rc]"},
                ),
                (
                    "setup_pack_plugin_installed",
                    {"name": "gamma", "version": "2.0[/]", "outcome": "[red]unchanged", "previous_version": None},
                ),
                (
                    "setup_pack_plugin_refused",
                    {"name": "beta", "version": "1.0", "detail_code": "[/bold]", "message": "x"},
                ),
            ],
            {"succeeded_assets": [], "failed_assets": []},
        )
        rows = dict(doctor_env._recent_pack_rows(doctor_env._probe_recent_pack()))
        console = Console(record=True, width=200)
        for label in ("plugin alpha", "plugin gamma", "plugin beta"):
            console.print(rows[label])
        text = console.export_text()
        assert "1.0[beta]" in text and "0.9[rc]" in text
        assert "[red]unchanged 2.0[/]" in text and "[/bold]" in text

    def test_collect_has_recent_pack(self):
        """``--json`` に ``recent_pack`` が出る。 # [BUILD]"""
        assert doctor_env.collect()["recent_pack"]["checked"] is False


class TestDesktopSecretAccess:
    def test_summarizes_only_the_latest_desktop_process(self, tmp_path):
        """[LOGIC] AC-7: key/request/source/result/countを出し、値は一切転載しない。"""
        log = tmp_path / "doggies-desktop.log"
        log.write_text(
            "\n".join(
                [
                    "doggies-desktop started (version 0.1)",
                    "secret_access action=read key=slack_bot_token request=old "
                    "capability=claude source=native result=found",
                    "doggies-desktop started (version 0.2)",
                    "secret_access action=read key=anthropic_api_key request=husky chat "
                    "capability=claude source=native result=found",
                    "secret_access action=read key=anthropic_api_key request=shepherd lead "
                    "capability=claude source=cache result=found",
                    "secret_access action=read key=claude_code_oauth_token request=husky chat "
                    "capability=claude source=native result=missing",
                    "secret_access action=read key=openai_api_key request=husky chat "
                    "capability=codex source=native result=found",
                ]
            ),
            encoding="utf-8",
        )

        report = doctor_env.probe_secret_access(tmp_path)

        assert report["checked"] is True
        assert {row["key"] for row in report["reads"]} == {
            "anthropic_api_key",
            "claude_code_oauth_token",
            "openai_api_key",
        }
        assert all(row["count"] == 1 for row in report["reads"])
        rendered = json.dumps(report)
        assert "slack_bot_token" not in rendered
        assert "secret-value" not in rendered

    def test_rejects_unknown_or_unstructured_secret_lines(self, tmp_path):
        (tmp_path / "desktop.log").write_text(
            "\n".join(
                [
                    "doggies-desktop started (version 0.2)",
                    "secret_access action=read key=unknown request=x capability=x source=native result=found",
                    "secret_access secret-value=must-not-copy",
                ]
            ),
            encoding="utf-8",
        )

        report = doctor_env.probe_secret_access(tmp_path)

        assert report["reads"] == []
        assert report["rejected_lines"] == 2
        assert "must-not-copy" not in json.dumps(report)


class TestExitCode:
    """検証スクリプトの前段ゲートとして使えること。"""

    def test_unreachable_spine_exits_nonzero(self):
        """到達不能な spine が 1 つでもあれば非 0。 # [LOGIC]"""
        with patch.object(doctor_env, "collect", return_value={"spines": {"pre_meeting": {"reachable": False}}}):
            assert doctor_env.run_doctor_env(json_output=True) == 1

    def test_all_reachable_exits_zero(self):
        """全部到達可能なら 0。 # [LOGIC]"""
        with patch.object(doctor_env, "collect", return_value={"spines": {"pre_meeting": {"reachable": True}}}):
            assert doctor_env.run_doctor_env(json_output=True) == 0


class TestCliSurface:
    def test_json_output_parses(self):
        """``--json`` は 1 つの JSON オブジェクトとして読める。 # [LOGIC]"""
        runner = CliRunner()
        result = runner.invoke(cli, ["doctor", "env", "--json"])
        # 到達不能な spine があれば exit 1 になるので、コードではなく出力を見る。
        payload = json.loads(result.stdout)
        assert payload["confinement"]["active"]

    @pytest.mark.parametrize("args", [["doctor", "env", "--help"], ["doctor", "--help"]])
    def test_help_lists_the_command(self, args):
        """``doctor`` グループから発見できる。 # [LOGIC]"""
        result = CliRunner().invoke(cli, args)
        assert result.exit_code == 0
        assert "env" in result.output


class TestSettingsProbe:
    """settings 層の版の健康診断（#2097 / 設計は #2064）。

    「設定してあるのに効かない」の原因が版であるケースを、犬を回す前に答えるためのセクション。
    **診断ツールは診断対象の壊れ方で落ちない**ので、壊れた JSON も無い層も行として出す。
    """

    @pytest.fixture
    def _cwd_home(self, monkeypatch, tmp_path):
        home = tmp_path / "home"
        (user_config_dir(home)).mkdir(parents=True)
        proj = tmp_path / "proj"
        (proj / ".doggies").mkdir(parents=True)
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
        monkeypatch.chdir(proj)
        return home, proj

    def _layer(self, report: dict, name: str) -> dict:
        return next(row for row in report["layers"] if row["layer"] == name)

    def test_reports_every_layer_even_when_absent(self, _cwd_home):
        """[LOGIC] AC-9: 無い層も行として出す。「その層にファイルが無い」こと自体が答えになる。"""
        report = doctor_env._probe_settings()
        assert report["current"] == SCHEMA_VERSION
        assert [row["layer"] for row in report["layers"]] == ["project", "user"]
        assert self._layer(report, "project") == {
            "layer": "project",
            "path": str((_cwd_home[1] / ".doggies" / "settings.json").resolve()),
            "exists": False,
            "schema_version": None,
            "too_new": False,
            "anomalies": [],
            "error": None,
        }
        assert report["ok"] is True

    def test_reports_the_version_of_an_existing_layer(self, _cwd_home):
        """[LOGIC] AC-9: stamp の無いファイルは v1 として出る。"""
        home, _ = _cwd_home
        (user_config_dir(home) / "settings.json").write_text("{}", encoding="utf-8")
        row = self._layer(doctor_env._probe_settings(), "user")
        assert (row["exists"], row["schema_version"], row["too_new"]) == (True, 1, False)

    def test_flags_a_too_new_layer(self, _cwd_home):
        """[LOGIC] AC-9: この doggies より新しい層は ``too_new`` で立つ（``ok`` も落ちる）。"""
        home, _ = _cwd_home
        (user_config_dir(home) / "settings.json").write_text(json.dumps({"schema_version": 99}), encoding="utf-8")
        report = doctor_env._probe_settings()
        row = self._layer(report, "user")
        assert (row["schema_version"], row["too_new"]) == (99, True)
        assert report["ok"] is False

    def test_flags_a_legacy_key_left_by_an_older_doggies(self, _cwd_home):
        """[LOGIC] AC-9: stamp は現行版なのに旧 key が残る層を anomaly として出す。"""
        home, _ = _cwd_home
        (user_config_dir(home) / "settings.json").write_text(
            json.dumps({"schema_version": SCHEMA_VERSION, "model": "small"}), encoding="utf-8"
        )
        report = doctor_env._probe_settings()
        assert self._layer(report, "user")["anomalies"] == ["model"]
        assert report["ok"] is False

    def test_a_broken_file_is_reported_not_raised(self, _cwd_home):
        """[LOGIC] 壊れた JSON でも診断は最後まで出る（壊れているときほどこの出力が要る）。"""
        home, _ = _cwd_home
        (user_config_dir(home) / "settings.json").write_text("{ broken", encoding="utf-8")
        row = self._layer(doctor_env._probe_settings(), "user")
        assert row["exists"] is True
        assert "JSON として壊れています" in row["error"]

    def test_an_unreadable_layer_does_not_count_as_broken(self, _cwd_home, monkeypatch):
        """[LOGIC] confined 子から user 層が見えないのは**あるべき姿**なので ``ok`` を落とさない。

        ``services/config._append_layer`` は同じ状況を degradation ではなく「無い層」として
        畳む（#1646）。doctor がそれを警告にすると、檻の中で走るたびに偽の NG が出る。
        """
        from doggies.models.settings import Settings

        def _denied(_path):
            raise PermissionError("Operation not permitted")

        monkeypatch.setattr(Settings, "from_file", classmethod(lambda cls, path: _denied(path)))
        report = doctor_env._probe_settings()
        assert "confined" in self._layer(report, "user")["error"]
        assert report["ok"] is True

    def test_human_output_distinguishes_too_new_from_anomaly(self, _cwd_home):
        """[LOGIC] AC-10: 人間向け出力で「新しすぎる層」と「旧 key が残る層」を書き分ける。"""

        def rows(**overrides) -> list[tuple[str, str]]:
            layer = {
                "layer": "user",
                "path": "/p",
                "exists": True,
                "schema_version": 2,
                "too_new": False,
                "anomalies": [],
                "error": None,
                **overrides,
            }
            return doctor_env._settings_rows({"current": 2, "layers": [layer]})

        too_new = rows(schema_version=99, too_new=True)
        anomaly = rows(anomalies=["model"])
        assert "doggies を更新してください" in too_new[1][1]
        assert "古い doggies が書き戻した可能性があります" in anomaly[1][1]
        assert "model" in anomaly[1][1]

    def test_human_output_renders_in_the_full_report(self, _cwd_home):
        """[LOGIC] AC-10: ``doctor env``（人間向け）に settings セクションが出る。"""
        runner = CliRunner()
        result = runner.invoke(cli, ["doctor", "env"])
        assert "settings（設定ファイルの版）" in squash(result.output)


def test_doctor_chat_attachment_redacts_paths(tmp_path):
    from doggies.services.desktop_applog import probe_chat_attachments

    (tmp_path / "doggies.log").write_text(
        "doggies-desktop started\n"
        "chat_attachment status=saved import_id=11111111-2222-3333-4444-555555555555 "
        "bytes=8 rel_path=2_Data/private.png\n"
        "chat_attachment status=refused import_id=11111111-2222-3333-4444-555555555555 "
        "reason=unsafe_destination source=/private/secret\n"
        "chat_attachment status=attached import_id=11111111-2222-3333-4444-555555555555\n"
        "chat_attachment status=detached import_id=11111111-2222-3333-4444-555555555555\n",
        encoding="utf-8",
    )
    report = probe_chat_attachments(tmp_path)
    assert report["checked"] is True
    assert [item["status"] for item in report["imports"]] == ["saved", "refused", "attached", "detached"]
    assert "2_Data/private.png" not in str(report["imports"])
    assert "/private/secret" not in str(report["imports"])
    assert "unsafe_destination" in str(report)


class TestSwiftBinaryFreshness:
    """``doctor env`` の systap / speech 欄に鮮度を出す（#1751）。"""

    @staticmethod
    def _freshness(state, **kwargs):
        from doggies.services.swift_binaries import BinaryFreshness

        defaults = {"rebuild_cmd": "make systap", "binary_path": None}
        return BinaryFreshness(name="doggies-systap", state=state, **{**defaults, **kwargs})

    def test_stale_systap_is_reported_as_ng_with_rebuild_command(self):
        """AC-8: 要再ビルドなら NG と ``make systap``。 # [LOGIC]"""
        stale = self._freshness("stale", binary_mtime=1751000000.0, source_commit_ts=1752000000.0)
        with (
            patch.object(doctor_env.sys, "platform", "darwin"),
            patch("doggies.services.swift_binaries.swift_binary_freshness", return_value=[stale]),
        ):
            report = doctor_env.collect()
        assert report["systap"]["freshness"]["state"] == "stale"
        (row,) = doctor_env._freshness_rows(report["systap"]["freshness"])
        assert "NG" in row[1] and "make systap" in row[1]

    def test_speech_section_has_path_and_freshness(self):
        """AC-8: speech 欄が新設され、鮮度を持つ。 # [LOGIC]"""
        with (
            patch.object(doctor_env.sys, "platform", "darwin"),
            patch(
                "doggies.services.swift_binaries.swift_binary_freshness",
                return_value=[self._freshness("not_applicable", reason="未ビルド")],
            ),
        ):
            report = doctor_env.collect()
        assert set(report["speech"]) >= {"path", "exists", "freshness"}

    def test_unknown_and_not_applicable_are_not_rendered_as_ok(self):
        """AC-4: 判定不能・対象外を OK と書かない。 # [LOGIC]"""
        for state, word in (("unknown", "判定不能"), ("not_applicable", "対象外")):
            (row,) = doctor_env._freshness_rows({"state": state, "reason": "理由"})
            assert word in row[1] and "OK" not in row[1]

    def test_fresh_is_ok(self):
        """AC-9: 最新なら OK。 # [LOGIC]"""
        assert doctor_env._freshness_rows({"state": "fresh"}) == [("freshness", "[green]OK[/]")]

    def test_snapshot_does_not_run_git_for_freshness(self):
        """RunLog の軽量スナップショットは subprocess を起こさない約束を保つ。 # [LOGIC]"""
        with patch("doggies.services.swift_binaries.swift_binary_freshness") as freshness:
            snap = doctor_env.snapshot()
        freshness.assert_not_called()
        assert "freshness" not in snap.get("systap", {})
