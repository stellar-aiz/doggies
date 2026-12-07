"""Tests for ``doggies doctor shepherd`` — 直近 RunLog の LLM 診断コマンド。

LLM 呼び出し自体（``_run``）はモックする。検証対象は配線:
prompt 構築 / ログ不在の短絡 / ログ有りなら agent を起動し結果を表示する / stage の能力境界。
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from doggies.assets import DOCTOR_DIR
from doggies.commands.shepherd.doctor import (
    LOGS_REL,
    TOOL_LOGS_REL,
    _build_prompt,
    _DoctorStageContext,
    _extract_issue_title,
    _maybe_offer_issue,
    _parse_issue,
    _resolve_repo,
    _GUIDE_LINK,
    doctor_spec,
    run_doctor,
)
from doggies.commands.shepherd.stages import SHEPHERD_DOCTOR, SHEPHERD_DOCTOR_GITHUB_ISSUE
from doggies.domain.common.ports import TurnMetrics, TurnResult

_MOD = "doggies.commands.shepherd.doctor"


def _doctor_knowledge() -> str:
    """語彙の照合対象は初期指示と、必要に応じて参照する全節。"""
    prompt = doctor_spec().system_prompt
    bodies = ((DOCTOR_DIR / guide).read_text(encoding="utf-8") for guide in _GUIDE_LINK.findall(prompt))
    return "\n".join([prompt, *bodies])


@pytest.fixture(autouse=True)
def _no_stale_swift_binaries_by_default(monkeypatch):
    """#1265: run_doctor() は実環境の swift バイナリ鮮度を毎回チェックする。

    このテストを実行するマシンのローカルビルド状態（実際に stale かどうか）に
    他のテストの期待値が引きずられないよう、既定で「stale 無し」に固定する。
    stale 検知そのものを検証する ``TestStaleSwiftBinaryWarning`` は各テスト内で
    明示的に上書きする。
    """
    monkeypatch.setattr(f"{_MOD}.find_stale_swift_binaries", lambda: [])


@pytest.fixture(autouse=True)
def _own_home(tmp_path, monkeypatch):
    """依存パックの run（``~/.doggies/logs/shepherd/``。#59）を、ほかのテストが残した物と混ぜない。"""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    return home


def _setup_pack_run(home: Path, run_id: str, events: list[tuple[str, dict]], summary: dict) -> None:
    run = home / ".doggies" / "logs" / "shepherd" / run_id
    run.mkdir(parents=True)
    lines = [json.dumps({"event": name, "payload": payload}, ensure_ascii=False) for name, payload in events]
    (run / "events.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (run / "summary.json").write_text(json.dumps(summary), encoding="utf-8")


class TestSetupPackFacts:
    """#59: 依存パックから入れた run は project の外にあるので、host が集計して診断に渡す。"""

    def _refused(self, home: Path) -> None:
        _setup_pack_run(
            home,
            "20261207-101010-setup-pack",
            [
                ("setup_pack_started", {"pack": "/media/pack", "pack_exists": True, "files": [], "plugins": []}),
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
                "succeeded_assets": ["gguf:qwen3-asr-0.6b", "plugin:alpha@0.3.0"],
                "failed_assets": ["plugin:beta@1.0.0"],
            },
        )

    def test_render_lists_pack_outcomes(self, _own_home):
        from doggies.commands.shepherd import doctor_facts

        self._refused(_own_home)
        (_own_home / ".doggies" / "logs" / "shepherd" / "20261207-101011-listen").mkdir()  # 対象外
        text = doctor_facts.render_setup_pack(_own_home, limit=5)
        assert "### 20261207-101010-setup-pack" in text
        assert "listen" not in text
        assert "フォルダ: /media/pack（あった）" in text
        assert "plugin alpha 0.3.0: replaced（前の版 0.2.0）" in text
        assert "plugin beta を入れなかった: `not_pack_plugin`" in text
        assert "失敗の理由: plugin:beta@1.0.0: 上書きしません" in text

    def test_render_is_empty_without_runs(self, _own_home):
        from doggies.commands.shepherd import doctor_facts

        assert doctor_facts.render_setup_pack(_own_home, limit=5) == ""

    def test_doctor_runs_on_pack_runs_alone_and_passes_them(self, tmp_path, _own_home):
        """project に shepherd の run が無くても、依存パックの run があれば短絡せず、集計を LLM に渡す。"""
        self._refused(_own_home)
        project = tmp_path / "project"
        project.mkdir()
        fake = TurnResult(text="ok", session_id="", metrics=TurnMetrics())
        console = _CapturingConsole()
        with patch(f"{_MOD}.console", console), patch(f"{_MOD}._run", new=AsyncMock(return_value=fake)) as run:
            rc = run_doctor(str(project))
        assert rc == 0
        assert "実行ログがありません" not in console.text
        assert run.await_args is not None
        facts = run.await_args.kwargs["facts"]
        assert "ファイルから入れた依存パック" in facts and "not_pack_plugin" in facts


class _CapturingConsole:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def print(self, msg="", *a, **kw) -> None:
        # 診断本文は Markdown オブジェクトで渡る。元の markdown ソース(.markup)を拾う。
        from rich.markdown import Markdown

        self.messages.append(msg.markup if isinstance(msg, Markdown) else str(msg))

    def status(self, *a, **kw):  # console.status(...) は context manager
        from contextlib import nullcontext

        return nullcontext()

    @property
    def text(self) -> str:
        return "\n".join(self.messages)


class TestBuildPrompt:
    def test_mentions_logs_path_and_limit(self):
        p = _build_prompt(7)
        assert str(LOGS_REL) in p
        assert str(TOOL_LOGS_REL) in p  # plugin の host 道具の RunLog も対象（#2453）
        assert "7" in p
        # 手順・summary.json/events.jsonl 等の詳細は persona(doctor.md) が正典。
        # runtime prompt は path + 件数 + playbook への参照のみを持つ。
        assert "system prompt" in p


class TestStageSpec:
    """doctor stage は read-only（ログを読むだけ）の能力境界を持つ。"""

    def test_name_and_readonly_policy(self):
        assert SHEPHERD_DOCTOR.name == "shepherd-doctor"
        assert type(SHEPHERD_DOCTOR.permission_policy).__name__ == "ReadOnlyBashPolicy"

    def test_tools_are_read_only(self):
        tools = set(SHEPHERD_DOCTOR.allowed_tools)
        assert {"Read", "Grep", "Glob", "Bash"} <= tools
        assert not ({"Write", "Edit", "MultiEdit"} & tools)
        assert SHEPHERD_DOCTOR.requires_file_write is False

    def test_issue_stage_is_also_read_only(self):
        """#878: 起票 stage も agent は read-only（gh は host が叩く）。write/file-write を持たない。"""
        tools = set(SHEPHERD_DOCTOR_GITHUB_ISSUE.allowed_tools)
        assert not ({"Write", "Edit", "MultiEdit"} & tools)
        assert SHEPHERD_DOCTOR_GITHUB_ISSUE.requires_file_write is False


class TestModelHint:
    def test_defers_model_to_the_backend(self, tmp_path):
        """#2379: hint を返すと codex に ``models.claude``（opus）が渡り 400 になる。"""
        ctx = _DoctorStageContext(cwd=tmp_path, spec=SHEPHERD_DOCTOR)
        assert ctx.model_hint() is None


class TestRunDoctor:
    def test_missing_directory_returns_1(self, tmp_path):
        console = _CapturingConsole()
        with patch(f"{_MOD}.console", console):
            rc = run_doctor(str(tmp_path / "nope"))
        assert rc == 1

    def test_short_circuits_without_launching_when_no_logs(self, tmp_path):
        """ログが無ければ LLM を起動せず安価に短絡する。"""
        console = _CapturingConsole()
        with patch(f"{_MOD}.console", console), patch(f"{_MOD}._run", new=AsyncMock()) as run:
            rc = run_doctor(str(tmp_path))
        assert rc == 0
        run.assert_not_called()
        assert "実行ログがありません" in console.text

    def test_launches_when_only_tool_logs_exist(self, tmp_path):
        """[LOGIC] AC-1 / AC-2（#2453）: ``logs/tool/`` だけがあっても短絡せず、対象として LLM を起動する。"""
        (tmp_path / TOOL_LOGS_REL / "20260601-012021-fx-echo").mkdir(parents=True)
        fake = TurnResult(text="## doctor\n許可が無い", session_id="t", metrics=TurnMetrics())
        console = _CapturingConsole()
        with (
            patch(f"{_MOD}.console", console),
            patch(f"{_MOD}._run", new=AsyncMock(return_value=fake)) as run,
        ):
            rc = run_doctor(str(tmp_path), limit=3)
        assert rc == 0
        run.assert_awaited_once()
        assert "実行ログがありません" not in console.text
        assert "直近 1 件" in console.text

    def test_run_count_spans_shepherd_and_tool_logs(self, tmp_path):
        """[LOGIC] AC-1（#2453）: 件数の表示は両方の置き場の合計。"""
        (tmp_path / LOGS_REL / "20260601-012021-listen").mkdir(parents=True)
        (tmp_path / TOOL_LOGS_REL / "20260601-012022-fx-echo").mkdir(parents=True)
        (tmp_path / TOOL_LOGS_REL / "stray.txt").write_text("", encoding="utf-8")
        fake = TurnResult(text="ok", session_id="", metrics=TurnMetrics())
        console = _CapturingConsole()
        with (
            patch(f"{_MOD}.console", console),
            patch(f"{_MOD}._run", new=AsyncMock(return_value=fake)),
        ):
            run_doctor(str(tmp_path), limit=5)
        assert "直近 2 件" in console.text

    def test_launches_agent_and_prints_diagnosis_when_logs_exist(self, tmp_path):
        (tmp_path / LOGS_REL / "20260601-012021-listen").mkdir(parents=True)
        fake = TurnResult(text="## shepherd doctor\n❌ 黙った失敗", session_id="t", metrics=TurnMetrics())
        console = _CapturingConsole()
        with (
            patch(f"{_MOD}.console", console),
            patch(f"{_MOD}._run", new=AsyncMock(return_value=fake)) as run,
        ):
            rc = run_doctor(str(tmp_path), limit=3)
        assert rc == 0
        run.assert_awaited_once()
        assert "黙った失敗" in console.text

    def test_prints_session_id_and_resume_command_when_present(self, tmp_path):
        (tmp_path / LOGS_REL / "20260601-012021-listen").mkdir(parents=True)
        fake = TurnResult(
            text="診断完了", session_id="sess-abc", resume_command="claude --resume sess-abc", metrics=TurnMetrics()
        )
        console = _CapturingConsole()
        with (
            patch(f"{_MOD}.console", console),
            patch(f"{_MOD}._run", new=AsyncMock(return_value=fake)),
        ):
            run_doctor(str(tmp_path))
        assert "session-id: sess-abc" in console.text
        assert "claude --resume sess-abc" in console.text

    def test_prints_session_id_without_resume_command_when_resume_empty(self, tmp_path):
        (tmp_path / LOGS_REL / "20260601-012021-listen").mkdir(parents=True)
        fake = TurnResult(text="診断完了", session_id="sess-xyz", resume_command="", metrics=TurnMetrics())
        console = _CapturingConsole()
        with (
            patch(f"{_MOD}.console", console),
            patch(f"{_MOD}._run", new=AsyncMock(return_value=fake)),
        ):
            run_doctor(str(tmp_path))
        assert "session-id: sess-xyz" in console.text
        assert "→" not in console.text

    def test_omits_session_block_when_session_id_empty(self, tmp_path):
        (tmp_path / LOGS_REL / "20260601-012021-listen").mkdir(parents=True)
        fake = TurnResult(text="診断完了", session_id="", resume_command="", metrics=TurnMetrics())
        console = _CapturingConsole()
        with (
            patch(f"{_MOD}.console", console),
            patch(f"{_MOD}._run", new=AsyncMock(return_value=fake)),
        ):
            run_doctor(str(tmp_path))
        assert "session-id" not in console.text

    def test_records_runlog_summary(self, tmp_path):
        """RunLog(run_kind='doctor') が summary.json を残す。"""
        (tmp_path / LOGS_REL / "20260601-012021-listen").mkdir(parents=True)
        fake = TurnResult(text="ok", session_id="t", metrics=TurnMetrics())
        with (
            patch(f"{_MOD}.console", _CapturingConsole()),
            patch(f"{_MOD}._run", new=AsyncMock(return_value=fake)),
        ):
            run_doctor(str(tmp_path))
        doctor_runs = list((tmp_path / LOGS_REL).glob("*-doctor"))
        assert doctor_runs, "doctor の RunLog ディレクトリが作られていない"
        assert (doctor_runs[0] / "summary.json").exists()

    def test_stops_before_llm_when_shared_guide_is_missing(self, tmp_path, monkeypatch):
        """[LOGIC] #3355: 共有の手引きを読めなければ LLM を起動せず 1 で止め、理由を RunLog に名前で残す。"""
        (tmp_path / LOGS_REL / "20260601-012021-listen").mkdir(parents=True)
        missing = tmp_path / "no-such-guide.md"
        monkeypatch.setattr(f"{_MOD}.SHARED_INDEX", missing)
        console = _CapturingConsole()
        with patch(f"{_MOD}.console", console), patch(f"{_MOD}._run", new=AsyncMock()) as run:
            rc = run_doctor(str(tmp_path))
        assert rc == 1
        run.assert_not_called()
        assert "診断の手引きを使えない" in console.text
        summary = json.loads(next((tmp_path / LOGS_REL).glob("*-doctor")).joinpath("summary.json").read_text("utf-8"))
        assert summary["status"] == "failed"
        assert summary["failed_reasons"] == [
            {"reason": "doctor_guide_unavailable", "path": str(missing), "error_type": "FileNotFoundError"}
        ]

    def test_stops_before_llm_when_an_indexed_section_is_missing(self, tmp_path, monkeypatch):
        (tmp_path / LOGS_REL / "20260601-012021-listen").mkdir(parents=True)
        monkeypatch.setattr(f"{_MOD}.DOCTOR_DIR", tmp_path)
        with patch(f"{_MOD}.console", _CapturingConsole()), patch(f"{_MOD}._run", new=AsyncMock()) as run:
            assert run_doctor(str(tmp_path)) == 1

        run.assert_not_called()
        summary_file = next((tmp_path / LOGS_REL).glob("*-doctor")) / "summary.json"
        summary = json.loads(summary_file.read_text(encoding="utf-8"))
        failures = summary["failed_reasons"]
        assert len(failures) == 1
        assert failures[0]["reason"] == "doctor_guide_unavailable"
        assert failures[0]["error_type"] == "FileNotFoundError"
        assert Path(failures[0]["path"]).is_relative_to(tmp_path)

    def test_empty_shared_guide_is_unavailable(self, tmp_path, monkeypatch):
        empty = tmp_path / "common.md"
        empty.write_text("\n", encoding="utf-8")
        monkeypatch.setattr(f"{_MOD}.SHARED_INDEX", empty)
        with pytest.raises(ValueError):
            doctor_spec()


# 分ける前（main 62dd7c0d）の core/dogs/shepherd/doctor.md の節の見出し（## / ###。コードブロックの中は除く）。
# 「Huskyのエラー後の送信・再開判断（#2476）」は出す側が無いので消した（#3355）。
_REMOVED_HEADING = "Huskyのエラー後の送信・再開判断（#2476）"
_HEADINGS_BEFORE_SPLIT = (
    "役割",
    "Desktop 表示言語（#2419）",
    "Desktop ウィンドウ消失（#2414）",
    "診断対象",
    "手順",
    "失敗シグネチャ表（症状 → 原因 → 対処）",
    "🔇 黙った失敗（最頻・最重要）",
    "会議中の助言（#3185 で撤去。それより前の run の読み方）",
    "音声が取れない（listen）",
    "backend が意図と違う（全 verb）",
    "設定が効かない（版のずれ・全 verb）",
    "実行コードの版がずれていないか（`build`、#2232）",
    "会議に入れない（join）",
    "Claude Code の全セッションが一斉にログアウトする（1 日 1〜2 回）",
    "Codex の保存済み API キーを使えない",
    "Slack（通知先）に投稿されない（致命ではない・集音は動く）",
    "connector（外部の通知部品）から届かない（#2495）",
    "Slack の初投稿が「⛔️ …」に書き換わった（途中中断 / 会議に入れなかった）",
    "議事録メンテ（correct）が中断された",
    "議事録メンテ（correct）が対象を取り違える / 反映されない",
    "議事録の PDF ができない（致命ではない・議事録と Slack 投稿は成立する）",
    "会議の図解ができない（致命ではない・議事録と Slack 投稿は成立する）",
    "desktop の会議後に作るものが作られない（致命ではない・議事録は成立する）",
    "議事録が檻の中で落ちる（confined post-meeting）",
    "檻の子が親と別の版の doggies で動く（Windows、#3244）",
    "同じセッションの会議後処理が既に走っていて断った（#2893）",
    "議事録済みの会議が「未議事録」に見える・移動した議事録の探し直し（#3223）",
    "会議後処理を利用者が中断した（強制終了・`shepherd abort`、#2892）",
    "LLM が何を書いたか・なぜそうしたか（全 verb、#2479）",
    "スキルが見つからない",
    "議事録が `meeting-minutes` skill に従わず旧形式（`## アクションアイテム` 入り）で出た（#2770）",
    "報告フォーマット",
    "会議中の private chat（#2005）",
    "原音の保存不完全（#2484）",
    "会議後の全文認識（#2484）",
    "会議後の処理の観測（遅い・重い・作られない・落ちる、#2954）",
    "2原音・速報設定・助言の鮮度（#2484）",
    "Windows の PC 音声（Rust の systap、#2493）",
    "音声のみの会議後処理（#2484 実機修正）",
    "共有メモリの診断（#2527 / #2530）",
    "遅延文字起こし（#3092）",
)


def _section_headings(text: str) -> set[str]:
    """``##`` / ``###`` の見出し。報告フォーマットの例（コードブロック）の中の行は見出しではない。"""
    found: set[str] = set()
    fenced = False
    for line in text.splitlines():
        if line.startswith("```"):
            fenced = not fenced
        elif not fenced and (m := re.match(r"^#{2,3} (.+)$", line)):
            found.add(m.group(1))
    return found


class TestSplitGuides:
    """Shepherd と共有の手引きは、索引を通じて全節を参照できる。"""

    def test_every_section_before_the_split_is_available(self):
        headings = _section_headings(_doctor_knowledge())
        missing = [h for h in _HEADINGS_BEFORE_SPLIT if h not in headings]
        assert missing == [], f"分ける前の節が指示文から消えた: {missing}"

    def test_removed_section_is_gone(self):
        assert _REMOVED_HEADING not in _section_headings(_doctor_knowledge())

    def test_index_has_one_entry_per_guide_and_no_guide_body(self):
        prompt = doctor_spec().system_prompt
        links = _GUIDE_LINK.findall(prompt)
        guides = {
            path.relative_to(DOCTOR_DIR).as_posix(): path
            for owner in ("shepherd", "shared")
            for path in (DOCTOR_DIR / owner).glob("*.md")
        }
        assert sorted(links) == sorted(guides)
        for path in guides.values():
            body = path.read_text(encoding="utf-8")
            assert body.startswith("##") and body not in prompt
        assert "共有の診断の手引き" not in SHEPHERD_DOCTOR_GITHUB_ISSUE.system_prompt

    def test_successful_guide_read_is_reported_and_logged(self, tmp_path):
        (tmp_path / LOGS_REL / "20260601-012021-listen").mkdir(parents=True)

        async def run(cwd, *, backend_name, limit, spec, guides, facts):
            handler = guides.in_process_tool().handler
            invalid = await handler({"guide_id": "../private.md"})
            assert invalid["isError"] is True
            audio = await handler({"guide_id": "shepherd/audio.md"})
            expected = (DOCTOR_DIR / "shepherd/audio.md").read_text(encoding="utf-8")
            assert audio["content"][0]["text"] == expected
            # Repeated reads appear only once in the report.
            await handler({"guide_id": "shepherd/audio.md"})
            return TurnResult(text="診断結果", session_id="")

        console = _CapturingConsole()
        with patch(f"{_MOD}.console", console), patch(f"{_MOD}._run", new=run):
            assert run_doctor(str(tmp_path)) == 0

        events_file = next((tmp_path / LOGS_REL).glob("*-doctor")) / "events.jsonl"
        events = [json.loads(line) for line in events_file.read_text(encoding="utf-8").splitlines()]
        event = next(event for event in events if event["event"] == "doctor_guides_read")
        assert event["payload"] == {"guides": ["shepherd/audio.md"]}
        assert "参照した手引き: `shepherd/audio.md`" in console.text
        assert "shepherd/slack.md" not in console.text


class TestStaleSwiftBinaryWarning:
    """#1265: swift バイナリの陳腐化検知が doctor の入口で必ず走ることの配線テスト。

    比較ロジック自体（newer/older/no-git 等）は
    ``tests/services/test_swift_binaries.py`` が検証する。ここでは doctor への配線のみ。
    """

    def _stale_binary(self):
        from doggies.services.swift_binaries import StaleBinary

        return StaleBinary(
            name="doggies-speech",
            rebuild_cmd="make speech",
            binary_mtime=1751500000.0,
            source_commit_ts=1752000000.0,
        )

    def test_warns_when_stale_binaries_found(self, tmp_path):
        console = _CapturingConsole()
        with (
            patch(f"{_MOD}.console", console),
            patch(f"{_MOD}.find_stale_swift_binaries", return_value=[self._stale_binary()]),
        ):
            rc = run_doctor(str(tmp_path))
        assert rc == 0
        assert "再ビルドが必要" in console.text
        assert "doggies-speech" in console.text
        assert "make speech" in console.text

    def test_warns_even_when_runlogs_are_empty(self, tmp_path):
        """ログ不在の短絡（安価な early return）より前に stale チェックが走る。"""
        console = _CapturingConsole()
        with (
            patch(f"{_MOD}.console", console),
            patch(f"{_MOD}.find_stale_swift_binaries", return_value=[self._stale_binary()]),
        ):
            rc = run_doctor(str(tmp_path))
        assert rc == 0
        assert "再ビルドが必要" in console.text
        assert "実行ログがありません" in console.text

    def test_silent_when_no_stale_binaries(self, tmp_path):
        console = _CapturingConsole()
        with (
            patch(f"{_MOD}.console", console),
            patch(f"{_MOD}.find_stale_swift_binaries", return_value=[]),
        ):
            rc = run_doctor(str(tmp_path))
        assert rc == 0
        assert "再ビルドが必要" not in console.text


class TestIssueSignal:
    def test_extract_title_present(self):
        assert _extract_issue_title("...\n起票候補: 無言で completed になる\n") == "無言で completed になる"

    def test_extract_title_absent(self):
        assert _extract_issue_title("健全です。問題は見つかりませんでした。") is None

    def test_parse_issue_with_h1(self):
        title, body = _parse_issue("# タイトル\n\n## 概要\n本文", fallback_title="fb")
        assert title == "タイトル"
        assert "## 概要" in body

    def test_parse_issue_without_h1_uses_fallback(self):
        title, body = _parse_issue("見出しなし本文", fallback_title="fb")
        assert title == "fb"
        assert body == "見出しなし本文"


class TestResolveRepo:
    def test_none_when_gh_missing(self):
        with patch(f"{_MOD}.shutil.which", return_value=None):
            assert _resolve_repo(Path(".")) is None

    def test_returns_repo_on_success(self):
        ok = subprocess.CompletedProcess(args=[], returncode=0, stdout="stellar-aiz/doggies\n", stderr="")
        with (
            patch(f"{_MOD}.shutil.which", return_value="/usr/bin/gh"),
            patch(f"{_MOD}.subprocess.run", return_value=ok),
        ):
            assert _resolve_repo(Path(".")) == "stellar-aiz/doggies"

    def test_none_on_gh_failure(self):
        bad = subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="no remote")
        with (
            patch(f"{_MOD}.shutil.which", return_value="/usr/bin/gh"),
            patch(f"{_MOD}.subprocess.run", return_value=bad),
        ):
            assert _resolve_repo(Path(".")) is None


class TestMaybeOfferIssue:
    """起票エスカレーションのゲート: marker + TTY + repo + y/N。LLM は read-only、起票は host。"""

    MARKER = "## 診断\n💡 doggies 側の不具合の可能性\n起票候補: 無言で completed になる"

    def _offer(self, *, report, isatty, repo, confirm):
        drafted = TurnResult(text="# X\n本文", session_id="t", metrics=TurnMetrics())
        with (
            patch(f"{_MOD}.console", _CapturingConsole()),
            patch(f"{_MOD}.sys.stdin") as stdin,
            patch(f"{_MOD}._resolve_repo", return_value=repo),
            patch(f"{_MOD}.click.confirm", return_value=confirm) as confirm_mock,
            patch(f"{_MOD}._run_issue_stage", new=AsyncMock(return_value=drafted)) as stage,
            patch(f"{_MOD}._create_issue", return_value="https://x/issues/1") as create,
        ):
            stdin.isatty.return_value = isatty
            _maybe_offer_issue(report, Path("/tmp"), backend_name="claude", runlog=MagicMock())
        return confirm_mock, stage, create

    def test_no_marker_no_prompt(self):
        confirm, stage, create = self._offer(report="健全。問題なし。", isatty=True, repo="o/r", confirm=True)
        confirm.assert_not_called()
        stage.assert_not_called()
        create.assert_not_called()

    def test_non_tty_no_prompt(self):
        confirm, stage, create = self._offer(report=self.MARKER, isatty=False, repo="o/r", confirm=True)
        confirm.assert_not_called()
        create.assert_not_called()

    def test_no_repo_no_prompt(self):
        confirm, stage, create = self._offer(report=self.MARKER, isatty=True, repo=None, confirm=True)
        confirm.assert_not_called()
        create.assert_not_called()

    def test_decline_skips_create(self):
        confirm, stage, create = self._offer(report=self.MARKER, isatty=True, repo="o/r", confirm=False)
        confirm.assert_called_once()
        stage.assert_not_called()
        create.assert_not_called()

    def test_accept_drafts_then_host_creates(self):
        confirm, stage, create = self._offer(report=self.MARKER, isatty=True, repo="o/r", confirm=True)
        confirm.assert_called_once()
        stage.assert_awaited_once()  # 診断 context を引き継ぐ stage2 を起動
        create.assert_called_once()  # host が gh issue create
        repo_arg, title_arg, _body = create.call_args.args
        assert repo_arg == "o/r"
        assert title_arg == "X"  # stage2 の `# X` H1 をタイトルに採用


def test_doctor_persona_declares_the_confined_stderr_vocabulary():
    """[LOGIC] 語彙を足したら doctor も同じ PR で更新する（AGENTS.md 観測性の原則。#2078）。

    ファイル名とイベント名を**製品側の定数から**引くので、リネームすれば persona の更新が
    強制される（doctor が読まないログを増やしても気づけない、という穴を塞ぐ）。
    """
    from doggies.services.confinement import child_stderr
    from doggies.services.runlog import RunLog

    prompt = _doctor_knowledge()
    log_name = RunLog(cwd=Path("/tmp"), dog="shepherd", run_kind="x").confined_stderr_path.name

    assert log_name in prompt, f"診断対象に {log_name} が宣言されていない"
    assert child_stderr.CONFINED_STDERR_EVENT in prompt, "失敗シグネチャ表に新しいイベント名が無い"


def test_doctor_persona_declares_the_entrypoint_stdio_mark():
    """[LOGIC] entrypoint が stderr に残す ``stdio_missing`` の行を doctor が読める（#2348）。

    マークは entrypoint 側の定数から引く。entrypoint は package ではないので ``runpy`` で読む
    （``sys.frozen`` を立てないので UTF-8 化の分岐は走らない）。
    """
    import runpy

    entrypoint = Path(__file__).resolve().parents[2] / "scripts" / "_doggies_entrypoint.py"
    mark = runpy.run_path(str(entrypoint), run_name="doctor_vocab_test")["STDIO_MISSING_MARK"]

    assert mark in _doctor_knowledge()


class TestApprovalRouteVocabulary:
    """#2659 AC-5: 承認の経路の語彙（``tool_invoked.approved_by`` / ``tool_granted.approved_by`` /
    ``bind_approved.approved_by`` の ``tty`` / ``yes`` / ``grant:``、拒否の ``host_only``）が doctor.md に載っている。
    doctor は RunLog を読む LLM なので、語彙が persona に無ければ経路を答えられない。"""

    def test_routes_are_documented_in_doctor_persona(self):
        prompt = _doctor_knowledge()
        for needle in ("approved_by", "approved_by", "`yes`", "`tty`", "`grant:", "host_only", "approval_unavailable"):
            assert needle in prompt, f"{needle} が診断の手引きに無い"


class TestConfinedEntrypointVocabulary:
    """#3244: 檻の子の実行ファイルの記録 ``confined_entrypoint`` と ``source`` の語彙が doctor.md に載っている。"""

    def test_event_and_sources_are_documented_in_doctor_persona(self):
        prompt = _doctor_knowledge()
        for needle in ("confined_entrypoint", "`frozen`", "`runtime`", "`path`", "`module`", "版が違いうる"):
            assert needle in prompt, f"{needle} が診断の手引きに無い"


class TestLongSystemPromptVocabulary:
    """#3358: 指示文をファイルで渡した記録と、起動の失敗の元の例外の語彙が診断の手引きに載っている。"""

    def test_events_and_cause_fields_are_documented(self):
        prompt = _doctor_knowledge()
        for needle in (
            "system_prompt_file",
            "system_prompt_file_cleanup_failed",
            "limit_chars",
            "cause_type",
            "cause_errno",
            "cause_winerror",
            "`cause_winerror=206`",
            "CLINotFoundError",
        ):
            assert needle in prompt, f"{needle} が診断の手引きに無い"


class TestSlackSkipReasonVocabulary:
    """AC-3 (#2205): broadcast.py が ``slack_thread_skipped`` / ``slack_minutes_skipped`` に
    記録する ``reason`` が、すべて doctor.md（persona）に意味付きで載っていることの機械的な
    突き合わせ。reason は broadcast.py のソースから正規表現で抽出するので、新しい reason を
    足せばこのテストが落ちて doctor.md 更新を強制する（AGENTS.md 観測性の原則: 「語彙を足したら
    doctor も同じ PR で更新する」）。
    """

    _EVENTS = ("slack_thread_skipped", "slack_minutes_skipped")

    def _reasons_by_event(self) -> dict[str, set[str]]:
        import doggies.commands.shepherd.broadcast as broadcast_mod

        src = Path(broadcast_mod.__file__).read_text(encoding="utf-8")
        reasons: dict[str, set[str]] = {}
        for event in self._EVENTS:
            pattern = re.compile(r'_record_runlog\(\s*"' + re.escape(event) + r'"[^)]*?reason="([^"]+)"', re.DOTALL)
            found = set(pattern.findall(src))
            assert found, f"{event} の reason が抽出できない（抽出用の正規表現がコードの書き方と乖離した）"
            reasons[event] = found
        return reasons

    def test_all_reasons_are_documented_in_doctor_persona(self):
        prompt = _doctor_knowledge()
        for event, reasons in self._reasons_by_event().items():
            missing = sorted(r for r in reasons if f'reason="{r}"' not in prompt)
            assert not missing, f"{event} の reason が doctor.md に無い: {missing}"


class TestMinutesFrontmatterVocabulary:
    """#3202: 議事録の共通 frontmatter の記録 ``post_meeting_minutes_frontmatter`` の項目と結末の語彙、
    言語の理由 ``imported`` が doctor.md に載っている（語彙を足したら doctor も更新する）。"""

    def test_event_and_outcomes_are_documented(self):
        from doggies.commands.shepherd.doctor_facts import _LANGUAGE_REASONS

        prompt = _doctor_knowledge()
        needles = (
            "post_meeting_minutes_frontmatter",
            "fields_block",
            "field_errors",
            "dropped_items",
            "ignored_keys",
            "agent_frontmatter_stripped",
            "duration_reason",
            "language_source",
            "`invalid_json`",
            "`not_object`",
            "`missing_key`",
            "`not_list`",
            "`no_sources`",
            "`no_end`",
            *(f"`{reason}`" for reason in _LANGUAGE_REASONS),
        )
        for needle in needles:
            assert needle in prompt, f"{needle} が doctor.md に無い"


class TestAudioSignalVocabulary:
    """#3104: join の ``audio_input_status.peak`` / ``silent``、トラックの接続・切断（``audio_track_attached`` /
    ``audio_track_ended``、``tracks`` / ``hook`` / ``at``）が doctor.md に載っている。"""

    def test_signal_and_track_vocabulary_is_documented(self):
        prompt = _doctor_knowledge()
        for needle in ("audio_track_attached", "audio_track_ended", "`tracks`", "`hook`", "`peak`", "source=meeting"):
            assert needle in prompt, f"{needle} が doctor.md に無い"


class TestRemovedLiveTranscriptionVocabulary:
    """#3185: 撤去した設定を無視した記録と、古い run の欄の読み方が doctor.md に載っている。"""

    def test_ignored_setting_and_old_field_are_documented(self):
        prompt = _doctor_knowledge()
        for needle in (
            "settings_ignored{keys}",
            "whisper.realtime_transcription",
            "listen_started.payload.realtime_transcription",
            "#3185 より前の run",
        ):
            assert needle in prompt, f"{needle} が doctor.md に無い"


class TestRemovedInMeetingAdviceVocabulary:
    """#3185: 会議中の助言を外した後も、それより前の run の語彙を doctor が読める（憲章 5）。"""

    def test_old_run_vocabulary_is_documented(self):
        prompt = _doctor_knowledge()
        for needle in (
            "会議中の助言（#3185 で撤去",
            "`listen_start` の payload `advice`",
            "#3185 より前の run にだけある",
            "`advice_produced`",
            "`advice_suppressed`",
            '`status_changed(state="standby")`',
            "`listen_worker_launched`",
            '`spine_started(spine="in_meeting")`',
            '`spine_failed(spine="advice")`',
            '`spine_skipped(spine="advice", reason="quiet")`',
            "`pre_meeting_degraded`",
            "`payload.snapshot.build.doggies`",
            "stage `shepherd-in-meeting`",
            '`worker_stop_phase(phase="backend_exited")`',
            '`model_resolved(stage="in-meeting")`',
            "古い run の `interval`",
        ):
            assert needle in prompt, f"{needle} が doctor.md に無い"

    def test_new_run_vocabulary_is_documented(self):
        prompt = _doctor_knowledge()
        for needle in (
            "`listen-worker --chat-only`",
            "`chat_worker_launched`",
            '`spine_started(spine="chat")`',
            '`spine_failed(spine="chat", stage="worker_launch")`',
            '`spine_skipped(spine="pre_meeting", reason="quiet")`',
            "`listen_worker_launch_failed`",
            "`worker_launch_degraded`",
            "`which` = pre_meeting / chat",
            "`worker-events.jsonl`",
            "`advice.jsonl`",
        ):
            assert needle in prompt, f"{needle} が doctor.md に無い"


class TestWebRTCAudioHookVocabulary:
    """#2693 AC-8: join の音声フックが残す語彙（``audio_hook_error`` の ``where``、WebRTC 経路の
    ``audio_chunk_dropped``、``audio_hook_recovered``、``audio_recording_incomplete`` の新しい payload、
    ``listen_start.realtime_transcription``）が doctor.md に載っている。"""

    def test_hook_vocabulary_is_documented_in_doctor_persona(self):
        prompt = _doctor_knowledge()
        for needle in (
            "audio_hook_error",
            "`send`",
            "`track`",
            "`context`",
            "audio_hook_recovered",
            "dropped_seconds",
            "unsent_seconds",
            "chunks_dropped",
            "__shepherdAudioStatus",
            "listen_start.payload.realtime_transcription",  # #3185 より前の run の欄
        ):
            assert needle in prompt, f"{needle} が doctor.md に無い"


class TestWebRTCCaptureMethodVocabulary:
    """#2264 AC-7: 取り出し方の切り替えと、段ごとの量の観測が doctor.md に載っている。"""

    def test_capture_method_vocabulary_is_documented(self):
        prompt = _doctor_knowledge()
        for needle in (
            "audio_hook_switched",
            "`two_live_tracks`",
            "`unsupported`",
            "`sample_rate`",
            "`reader_error`",
            'method="mstp"',
            'method="script_processor"',
            "audio_capture_rate",
            "produced_seconds",
            "wall_seconds",
            "audio_rtp_stats",
            "total_samples_received",
            "concealed_samples",
        ):
            assert needle in prompt, f"{needle} が doctor.md に無い"


def test_doctor_persona_declares_the_in_process_transcription_vocabulary():
    """[LOGIC] 処理の中に読み込む文字起こし（#3170）の語彙を doctor が読める（AGENTS.md 観測性の原則）。"""
    from doggies.commands.shepherd import doctor_facts

    prompt = _doctor_knowledge()
    for event in (
        "file_transcription_runtime_loaded",
        "file_transcription_unfinished",
        "file_transcription_mark_failed",
    ):
        assert event in prompt, f"doctor.md に {event} が無い"
        assert event in doctor_facts._POST_MEETING_EVENTS
    for word in ("in_process_process_time", "not_lowered", "skipped", ".started"):
        assert word in prompt, f"doctor.md に {word} の読み方が無い"


def test_minutes_lookup_vocabulary_is_documented():
    """#3223: 議事録の探し直し ``minutes_lookup`` の ``outcome`` と list-recordings の stderr が doctor.md にある。"""
    prompt = _doctor_knowledge()
    for needle in ("minutes_lookup", "`moved`", "`ambiguous`", "`missing`", "同名の候補から選べません", "INDEX.md"):
        assert needle in prompt, f"{needle} が doctor.md に無い"


@pytest.mark.parametrize("reaped", [True, False])
def test_delayed_transcription_facts_distinguish_rules_actual_threads_and_reuse(reaped):
    """先行処理の親子・実際の認識条件・回収・再利用理由を本文なしで診断できる。"""
    from doggies.commands.shepherd.doctor_facts import RunFacts, delayed_lines

    rows = [
        ("delayed_started", {"minutes": 8, "child_run_id": "child", "parent_run_id": "parent"}),
        ("delayed_plan", {"file_threads_rule": 20, "logical_cpus": 22}),
        ("delayed_interval_done", {"start_frame": 0, "end_frame": 320000, "threads": 4, "lag_s": 480}),
        ("delayed_interval_done", {"start_frame": 640000, "end_frame": 960000, "threads": 4, "lag_s": 481}),
        ("delayed_stopped", {"reaped": reaped, "normal": False, "forced": True}),
        ("delayed_failed", {"phase": "notify", "error_type": "TimeoutError"}),
        ("delayed_cleanup_failed", {"error_type": "PermissionError"}),
        ("delayed_candidate_checked", {"reason": "matched" if reaped else "unconfirmed_reap"}),
    ]
    if reaped:
        rows.append(("delayed_candidate_checked", {"reason": "waveform_changed"}))
    run = RunFacts("run", {}, [{"event": name, "payload": value} for name, value in rows])
    report = "\n".join(delayed_lines(run))
    for text in (
        '"minutes": 8',
        '"child_run_id": "child"',
        '"parent_run_id": "parent"',
        '"file_threads_rule": 20',
        '"threads": 4',
        '"lag_s": 481',
        "先頭から連続 20.0 秒",
        '"normal": false',
        '"forced": true',
        "notify / TimeoutError",
        "削除できませんでした: PermissionError",
        "採用 1区間" if reaped else "回収の確認なし 1区間",
    ):
        assert text in report
    if reaped:
        assert "波形不一致 1区間" in report
        assert "回収の確認なし" not in report
    for name, _ in rows:
        assert name in _doctor_knowledge()
    assert "file_transcription_delayed_reused" in _doctor_knowledge()


def test_doctor_persona_reads_unsupported_meeting_url_on_join():
    """対応していない会議 URL を入口で断った run（unsupported_meeting_url）の読み方を doctor が読める。"""
    prompt = _doctor_knowledge()
    assert '`reason="unsupported_meeting_url"`' in prompt
    assert "session のフォルダは作られず" in prompt
    assert "`listen_start` の `join_url`" in prompt


def test_doctor_persona_declares_the_bot_display_name_vocabulary():
    """[LOGIC] Bot の参加者名の決め方（#3665）の語彙を doctor が読める（AGENTS.md 観測性の原則）。"""
    prompt = _doctor_knowledge()
    for word in ("bot_display_name", "full_name", "google_profile", "no_allowed_chars", "skipped", "sanitized"):
        assert word in prompt, f"{word} が doctor.md に無い"
