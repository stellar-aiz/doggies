"""``husky chat`` の unit test。

実 LLM を呼ぶ経路は fake backend（``resolve_backend`` 差し替え）で決定論化して
wire 契約（tool_activity の転送・resume ターンの完走、#1036）を検証する。
実 CLI ＋実 LLM の end-to-end は手動 UAT で担保。ほかに ``_SessionStageContext`` の
resume forward・LLM 駆動前に弾かれる入力検査パスをテストする。
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
from io import BytesIO, StringIO, TextIOWrapper
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.husky import chat as chat_module
from doggies.commands.husky import stages
from doggies.commands.husky.event_handlers import (
    PROTOCOL_VERSION,
    envelope,
    stream_started_envelope,
    write_jsonl_line,
)
from doggies.commands.husky.chat import _read_charter_context, _ChatStageContext, run_chat
from doggies.services import confinement, plugin_skills
from doggies.services.runlog import current_runlog
from doggies.domain.common.ports import TurnResult
from doggies.services.confinement import seatbelt


def _stub_host_side(monkeypatch: pytest.MonkeyPatch) -> None:
    """``run_chat`` の host 側前処理（skills の install / sweep・project_type 解決）を潰す。"""
    monkeypatch.setattr(chat_module, "install_user_skills", lambda *a, **k: None)
    monkeypatch.setattr(chat_module, "sweep_project_skills", lambda *a, **k: None)
    monkeypatch.setattr(chat_module, "resolve_project_type", lambda *a, **k: "default")


@pytest.fixture(autouse=True)
def isolated_office_derivation(monkeypatch):
    """office ツールの導出をホストから切り離す（#2092）。**autouse**。

    ``chat_tool_roots()`` と ``env()`` の PATH は、この端末の ``~/.doggies/office/shims`` に何が在るかで
    答えが変わる。隔離しないと grant と PATH の**完全集合**を見るアサートが走らせる機械で結果を変える。

    既定は「1 つも無い」。在る側は ``TestOfficeGrantDeclaration`` が明示的に立てる。
    """
    monkeypatch.setattr(chat_module, "ensure_office_shims", lambda: ())
    monkeypatch.setattr(chat_module, "office_tool_roots", lambda: ())
    monkeypatch.setattr(
        chat_module, "withdraw_legacy_office_shims", lambda: {"withdrawn": [], "kept": [], "failed": []}
    )

    async def commands():
        yield {"type": "prompt", "text": "/duediligence:prep 読んで"}

    monkeypatch.setattr(chat_module, "_stdin_commands", commands)

    async def title(*args, **kwargs):
        return None

    monkeypatch.setattr(chat_module.chat_title, "announce", title)


class TestEnvelope:
    def test_shape_matches_wire_contract(self):
        record = envelope("turn_completed", {"session_id": "s-1", "text": "done"})
        assert set(record) == {"ts", "level", "stage", "event", "payload"}
        assert record["event"] == "turn_completed"
        assert record["level"] == "info"
        assert record["stage"] is None
        assert record["payload"] == {"session_id": "s-1", "text": "done"}

    def test_level_override(self):
        record = envelope("error", {"message": "boom"}, level="error")
        assert record["level"] == "error"

    def test_stream_started_carries_protocol_and_runlog(self):
        record = stream_started_envelope(runlog_dir="/tmp/runlog")
        assert record["event"] == "stream_started"
        assert record["payload"]["protocol_version"] == PROTOCOL_VERSION
        assert record["payload"]["runlog_dir"] == "/tmp/runlog"
        assert record["payload"]["doggies_version"]

    def test_write_jsonl_line_is_one_json_per_line(self):
        buf = StringIO()
        write_jsonl_line(buf, envelope("chat_ended", {"reason": "completed"}))
        lines = buf.getvalue().splitlines()
        assert len(lines) == 1
        parsed = json.loads(lines[0])
        assert parsed["event"] == "chat_ended"


class TestWireEncodingUnderCp932:
    """#1934/#1985: 書き先が cp932 しか持たなくても wire は UTF-8 バイトで出る。

    ja-JP Windows（ACP=932）の素の ``sys.stdout`` を、``encoding="cp932"`` の
    ``TextIOWrapper`` で模す（``tests/commands/test_jsonl_wire.py`` / doberman の
    ``TestWireEncodingUnderCp932`` と同じ手口）。実機でしか踏めない欠陥を、ubuntu CI でも
    回帰として捕まえられる形にするため。
    """

    # 実機のクラッシュは ``·``（U+00B7）1 文字で起きた。絵文字も CP932 の外側。
    NON_CP932 = "· 🐕"
    JAPANESE = "山田"

    @staticmethod
    def _cp932_stream() -> tuple[BytesIO, TextIOWrapper]:
        raw = BytesIO()
        return raw, TextIOWrapper(raw, encoding="cp932", newline="")

    def test_non_cp932_characters_do_not_raise(self):
        """CP932 外の文字を含む envelope が ``UnicodeEncodeError`` を出さず書ける。 # [LOGIC]

        修正前は ``out.write(json.dumps(...))`` が素のテキスト層を通るため、cp932 の
        書き先ではここで ``UnicodeEncodeError: 'cp932' codec can't encode character
        '\\xb7'`` が送出され、プロセスごと死んだ。
        """
        raw, stream = self._cp932_stream()
        record = envelope("turn_completed", {"text": f"{self.JAPANESE} {self.NON_CP932}"})
        write_jsonl_line(stream, record)
        (parsed,) = [json.loads(line) for line in raw.getvalue().decode("utf-8").splitlines()]
        assert parsed["payload"]["text"] == f"{self.JAPANESE} {self.NON_CP932}"

    def test_japanese_is_written_as_utf8_not_cp932(self):
        """日本語は cp932 でも encode **できてしまう**ので、バイト列で UTF-8 を固定する。 # [LOGIC]"""
        raw, stream = self._cp932_stream()
        record = envelope("turn_completed", {"text": self.JAPANESE})
        write_jsonl_line(stream, record)
        expected = json.dumps(record, ensure_ascii=False).encode("utf-8") + b"\n"
        assert raw.getvalue() == expected
        assert raw.getvalue() != json.dumps(record, ensure_ascii=False).encode("cp932") + b"\n"


class TestChatStageContext:
    def _ctx(self, *, backend_name: str = "claude", resume: str | None = None) -> _ChatStageContext:
        return _ChatStageContext(
            cwd=Path("/tmp/project"),
            spec=stages.HUSKY_CHAT,
            backend_name=backend_name,
            resume_session_id=resume,
            opened_dirs=(),
            chat_key="sk1-" + "a" * 32,
        )

    def test_extra_args_forwards_resume(self):
        assert self._ctx(resume="sess-abc").resume_session_id() == "sess-abc"

    def test_extra_args_omits_resume_when_unset(self):
        args = self._ctx().extra_args()
        assert "resume" not in args
        assert "debug-file" not in args

    def test_model_hint_follows_backend(self):
        assert self._ctx(backend_name="claude").model_hint() is None
        assert self._ctx(backend_name="codex").model_hint() is None

    def test_system_prompt_comes_from_stage_manifest(self):
        assert self._ctx().system_prompt() == stages.HUSKY_CHAT.system_prompt
        assert self._ctx().system_prompt()  # chat.md body が空でないこと

    def test_no_output_schema(self):
        assert self._ctx().output_schema() is None

    def test_env_injects_doggies_bin_from_current_runtime(self, monkeypatch, tmp_path):
        """A different installation on PATH must not escape the current runtime grants."""
        binary = tmp_path / ("doggies.exe" if os.name == "nt" else "doggies")
        binary.touch()
        monkeypatch.setattr(sys, "executable", str(tmp_path / "python"))
        assert self._ctx().env()["DOGGIES_BIN"] == str(binary)

    def test_env_doggies_bin_prefers_frozen_executable(self, monkeypatch):
        """frozen sidecar は PATH に居ないため自身の実行ファイルを絶対パスで渡す。"""
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "executable", "/Applications/dist/doggies")
        assert self._ctx().env()["DOGGIES_BIN"] == "/Applications/dist/doggies"

    def test_env_doggies_bin_falls_back_to_argv0(self, monkeypatch):
        monkeypatch.setattr(sys, "executable", "/unavailable/runtime/python")
        monkeypatch.setattr(sys, "argv", ["/somewhere/doggies"])
        assert self._ctx().env()["DOGGIES_BIN"] == str(Path("/somewhere/doggies").absolute())

    def test_env_passes_the_chat_key_to_the_child(self):
        """#2630: desk-research の check.py が「同じ会話の RunLog」を host の値で引けるよう、鍵を env で渡す。"""
        ctx = _ChatStageContext(
            cwd=Path("/tmp/project"),
            spec=stages.HUSKY_CHAT,
            backend_name="claude",
            resume_session_id=None,
            opened_dirs=(),
            chat_key="sk1-abc",
        )
        assert ctx.env()["DOGGIES_CHAT_KEY"] == "sk1-abc"
        assert self._ctx().env()["DOGGIES_CHAT_KEY"] == "sk1-" + "a" * 32

    def test_env_names_no_node_tools(self):
        """#2946: 公式 PPTX スキルの経路を撤去したので、子へ Node の置き場（``NODE_PATH``）を渡さない。"""
        assert "NODE_PATH" not in self._ctx().env()

    def test_env_leaves_path_untouched_without_office_tools(self):
        """office の shim が無ければ PATH に触らない。"""
        assert "PATH" not in self._ctx().env()


class TestReadCharterContext:
    """``_read_charter_context`` の純関数テスト（#1156 AC-1 / AC-3 / AC-4）。"""

    def test_reads_both_files(self, tmp_path: Path):
        _write_charter(tmp_path, charter="問い: X", stakeholders="意思決定者: Y")
        text = _read_charter_context(tmp_path)
        assert "### charter.md" in text
        assert "問い: X" in text
        assert "### stakeholders.md" in text
        assert "意思決定者: Y" in text

    def test_missing_charter_dir_returns_empty(self, tmp_path: Path):
        assert _read_charter_context(tmp_path) == ""

    def test_empty_charter_dir_returns_empty(self, tmp_path: Path):
        (tmp_path / "0_KeyContext").mkdir()
        assert _read_charter_context(tmp_path) == ""

    def test_only_present_file_is_included(self, tmp_path: Path):
        _write_charter(tmp_path, charter="問い: X")  # stakeholders 無し
        text = _read_charter_context(tmp_path)
        assert "### charter.md" in text
        assert "問い: X" in text
        assert "stakeholders" not in text

    def test_matches_capitalized_filenames(self, tmp_path: Path):
        # 実プロジェクトは Charter.md / Stakeholders.md と大文字始まり
        charter_dir = tmp_path / "0_KeyContext"
        charter_dir.mkdir()
        (charter_dir / "Charter.md").write_text("問い: Z", encoding="utf-8")
        (charter_dir / "Stakeholders.md").write_text("関係者: W", encoding="utf-8")
        text = _read_charter_context(tmp_path)
        assert "問い: Z" in text
        assert "関係者: W" in text


def _husky_injections() -> Path:
    """husky chat が申告する husky の注入物の置き場（#2502。backend の ``plugin_dirs("husky")`` と同じ導出）。"""
    return plugin_skills.managed_plugins_dir("husky")


class TestToolRootsBoundary:
    """husky chat が申告する tool root と、その境界が husky chat に閉じること（#1733 / #2502）。"""

    def _declared_tool_roots(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, ...]:
        """**実際の呼び出し側**が ``reexec_confined`` へ渡した宣言を捕獲する。

        定数を import して比べるのでは、宣言を渡し忘れた（call site から落ちた）場合に気づけない。
        """
        captured: dict = {}
        _stub_host_side(monkeypatch)
        monkeypatch.delenv(confinement.IN_CONTAINER_ENV, raising=False)
        monkeypatch.setattr(
            chat_module.confinement,
            "reexec_confined",
            lambda argv, **kwargs: (captured.update(kwargs), 0)[1],
        )
        with pytest.raises(SystemExit):
            run_chat(str(tmp_path), json_output=True, backend_name="claude", chat_key=None)
        return captured["tool_roots"]

    def test_declaration_names_only_huskys_injections(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """#2946: office の shim が無ければ、申告するのは husky の注入物の置き場だけ（deck-tools は無い）。"""
        assert self._declared_tool_roots(tmp_path, monkeypatch) == (_husky_injections(),)

    def test_declaration_opens_only_huskys_injections(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """#2502 AC-5: 申告する注入物は backend の ``--plugin-dir`` と同じ導出で、他の犬の分は開かない。"""
        husky = plugin_skills.managed_plugins_dir("husky")
        (husky / "x" / "skills" / "y").mkdir(parents=True)
        shepherd = plugin_skills.managed_plugins_dir("shepherd")
        (shepherd / "x" / "skills" / "y").mkdir(parents=True)
        declared = self._declared_tool_roots(tmp_path, monkeypatch)
        plan = seatbelt.confinement_plan(project=tmp_path, session_tmp=tmp_path / "sess", tool_roots=declared)

        assert plan.can_read(husky / "x" / "skills" / "y" / "SKILL.md") is True
        assert plan.can_read(shepherd / "x" / "skills" / "y" / "SKILL.md") is False

    def test_only_husky_chat_declares_tool_roots(self):
        """境界は husky chat に閉じる（#1719）。``commands/`` 配下で ``tool_roots`` を申告する call site を数える。"""
        commands_root = Path(chat_module.__file__).resolve().parents[1]
        declaring = {
            path.relative_to(commands_root).as_posix()
            for path in commands_root.rglob("*.py")
            if "tool_roots=" in path.read_text(encoding="utf-8")
        }
        # ``husky chat``（#2684）は chat と同じ ``chat_tool_roots()`` を申告する同じ犬の verb。
        assert declaring == {"husky/chat.py"}


class TestOfficeGrantDeclaration:
    """office ツールの grant と PATH が**同じ導出**から出ること（#2092 / #1733）。

    grant（``tool_roots``）と env（``PATH``）が別々に保守されると、confined 子が自分の tool を
    stat した時点で EPERM になる（#1733 の障害）。
    """

    def _captured(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
        captured: dict = {}
        _stub_host_side(monkeypatch)
        monkeypatch.delenv(confinement.IN_CONTAINER_ENV, raising=False)
        monkeypatch.setattr(
            chat_module.confinement,
            "reexec_confined",
            lambda argv, **kwargs: (captured.update(kwargs), 0)[1],
        )
        with pytest.raises(SystemExit):
            run_chat(str(tmp_path), json_output=True, backend_name="claude", chat_key=None)
        return captured

    def test_office_shims_are_declared_as_a_tool_root(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """shim の置き場があれば tool root として申告する（子が exec するため）。 # [LOGIC]"""
        shims = tmp_path / "shims"
        monkeypatch.setattr(chat_module, "office_tool_roots", lambda: (shims,))

        captured = self._captured(tmp_path, monkeypatch)

        assert "host_capabilities" not in captured
        assert captured["tool_roots"] == (_husky_injections(), shims)

    def test_legacy_shims_are_withdrawn_on_the_host_before_reexec(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """旧版の shim の取り下げは host 側で、shim の配置と ``reexec_confined`` より前（#2946 AC-7）。 # [LOGIC]"""
        order: list[str] = []
        monkeypatch.setattr(
            chat_module,
            "withdraw_legacy_office_shims",
            lambda: (order.append("withdraw"), {"withdrawn": ["soffice"], "kept": [], "failed": []})[1],
        )
        monkeypatch.setattr(chat_module, "ensure_office_shims", lambda: (order.append("shim"), ())[1])
        warned: list[str] = []
        monkeypatch.setattr(chat_module, "_warn", warned.append)

        self._captured(tmp_path, monkeypatch)

        assert order == ["withdraw", "shim"]
        assert any("soffice" in line for line in warned)

    def test_confined_child_does_not_withdraw(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """檻の子は置き場に書けないので取り下げない（#2946）。 # [LOGIC]"""
        called: list[str] = []
        monkeypatch.setattr(chat_module, "withdraw_legacy_office_shims", lambda: called.append("withdraw"))
        _stub_host_side(monkeypatch)
        monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
        monkeypatch.setattr(chat_module.confinement, "reexec_confined", lambda argv, **kwargs: 0)

        with pytest.raises(SystemExit):
            run_chat(str(tmp_path), json_output=True, backend_name="claude", chat_key=None)

        assert called == []

    def test_shims_are_created_on_the_host_before_reexec(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """shim は ``reexec_confined`` の**前**（host 側）で置かれる。 # [LOGIC]

        ``shim_dir()`` は confined 子から write できない（read + exec しか grant しない）ので、
        子に入ってからでは置けない。
        """
        order: list[str] = []
        monkeypatch.setattr(chat_module, "ensure_office_shims", lambda: (order.append("shim"), ())[1])
        _stub_host_side(monkeypatch)
        monkeypatch.delenv(confinement.IN_CONTAINER_ENV, raising=False)
        monkeypatch.setattr(
            chat_module.confinement,
            "reexec_confined",
            lambda argv, **kwargs: (order.append("reexec"), 0)[1],
        )

        with pytest.raises(SystemExit):
            run_chat(str(tmp_path), json_output=True, backend_name="claude", chat_key=None)

        assert order == ["shim", "reexec"]

    def test_env_path_is_covered_by_the_declared_grant(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """``env()`` が PATH へ載せる置き場 ⊆ 申告した grant（#1733 の一致）。 # [LOGIC]"""
        bin_dir = tmp_path / "shims"
        monkeypatch.setattr(chat_module, "office_tool_roots", lambda: (bin_dir,))
        plan = seatbelt.confinement_plan(
            project=tmp_path, session_tmp=tmp_path / "sess", tool_roots=chat_module.chat_tool_roots()
        )

        assert plan.can_read(bin_dir) is True

    def test_env_prepends_the_office_bin_dirs(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """スキルは ``rhodopsin`` を **bare なコマンド名**で呼ぶので、置き場を PATH 先頭へ足す。 # [LOGIC]

        PATH の尾は落とさない（空で潰すと agent subprocess から他のコマンドが全部消える）。
        """
        bin_dir = tmp_path / "shims"
        monkeypatch.setattr(chat_module, "office_tool_roots", lambda: (bin_dir,))

        env = chat_module._with_office_path({"DOGGIES_BIN": "x"})

        assert env["PATH"].startswith(f"{bin_dir}{os.pathsep}")
        assert os.environ["PATH"] in env["PATH"]

    def test_env_leaves_path_untouched_without_office_tools(self, monkeypatch: pytest.MonkeyPatch):
        """office ツールが無ければ PATH に触らない。 # [LOGIC]"""
        monkeypatch.setattr(chat_module, "office_tool_roots", lambda: ())

        assert chat_module._with_office_path({"DOGGIES_BIN": "x"}) == {"DOGGIES_BIN": "x"}


class TestPluginSkills:
    """v2 の plugin の skill の配送と、husky の skill の候補（#2373）。LLM は呼ばない。"""

    @pytest.fixture()
    def home(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        isolated = tmp_path / "home"
        isolated.mkdir()
        monkeypatch.setenv("HOME", str(isolated))
        monkeypatch.setenv("USERPROFILE", str(isolated))
        return isolated

    @staticmethod
    def _project(tmp_path: Path) -> Path:
        project = tmp_path / "project"
        project.mkdir()
        return project

    def test_host_delivers_before_reexec_and_hands_the_report_to_the_child(
        self, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """[LOGIC] host は confined 再実行の前に置き場へ写し、名前だけの報告を argv で子へ渡す。"""
        from doggies.services import plugin_skills
        from tests.plugin_fixtures import plugins_root, write_plugin_v2

        write_plugin_v2(plugins_root(home))
        calls = []
        _stub_host_side(monkeypatch)
        monkeypatch.delenv(confinement.IN_CONTAINER_ENV, raising=False)
        monkeypatch.setattr(
            confinement, "reexec_confined", lambda argv, **kw: (calls.append({"argv": argv, **kw}), 0)[1]
        )
        with pytest.raises(SystemExit):
            run_chat(str(self._project(tmp_path)), json_output=True, backend_name="claude", chat_key=None)

        argv = calls[0]["argv"]
        report = plugin_skills.decode(argv[argv.index("--plugin-delivery") + 1])
        assert report["outcome"] == "delivered"
        assert plugin_skills.delivered_names(report) == ("duediligence:prep",)
        assert (home / ".doggies" / "injections" / "husky" / "duediligence" / "skills" / "prep" / "SKILL.md").is_file()

    def _child_turn(
        self, project: Path, monkeypatch: pytest.MonkeyPatch, *, report: dict | None, backend_name: str = "claude"
    ) -> tuple[list[dict], dict]:
        """confined 子として 1 turn を回し、``(wire の event, captured)`` を返す。"""
        from doggies.services import plugin_skills

        captured: dict = {}

        def fake_resolve_backend(spec, *, ctx, backend_name):
            captured["spec"], captured["ctx"] = spec, ctx
            return _FakeToolCallingBackend(ctx)

        monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "sk-ant-oat-dummy")
        _as_confined_child(monkeypatch)
        monkeypatch.setattr(chat_module, "resolve_backend", fake_resolve_backend)
        monkeypatch.setattr(chat_module, "deck_preflight", lambda **kwargs: [])
        out = StringIO()
        with contextlib.redirect_stdout(out):
            run_chat(
                str(project),
                backend_name=backend_name,
                chat_key=None,
                json_output=True,
                plugin_delivery=None if report is None else plugin_skills.encode(report),
            )
        events = [json.loads(line) for line in out.getvalue().splitlines()]
        (events_path,) = project.glob(".doggies/logs/husky/*-chat/events.jsonl")
        captured["runlog"] = [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines()]
        return events, captured

    def test_child_adds_only_plugin_names_to_the_candidates(
        self, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """[LOGIC] AC: husky の skill の候補に増えるのは ``<plugin>:<leaf>`` だけ。Claude の skills と
        ``--plugin-dir`` にも届き、RunLog に判断が残る。"""
        from doggies.services import plugin_skills
        from doggies.services.llm.backend.claude import ClaudeBackend
        from tests.plugin_fixtures import plugins_root, write_plugin_v2

        write_plugin_v2(plugins_root(home))
        report = plugin_skills.deliver()
        if sys.platform == "win32":
            # Windows の既定の隔離（windows-tool-gate）は、親が焼いた読める範囲の内側の置き場だけを渡す（#2507）。
            # 実際の起動と同じく、置き場を読める範囲として子の env に置く。
            injections = home.resolve() / ".doggies" / "injections"
            roots = confinement.serialize_tool_gate_roots((injections,), ())
            monkeypatch.setenv(confinement.TOOL_GATE_ROOTS_ENV, roots)
        events, captured = self._child_turn(self._project(tmp_path), monkeypatch, report=report)

        spec = captured["spec"]
        added = set(spec.skill_names) - set(stages.HUSKY_CHAT.skill_names)
        assert added == {"duediligence:prep"}
        assert set(stages.HUSKY_CHAT.skill_names) <= set(spec.skill_names)
        options = ClaudeBackend(spec=spec, ctx=captured["ctx"])._build_options()
        assert options.skills is not None and "duediligence:prep" in options.skills
        place = home.resolve() / ".doggies" / "injections" / "husky" / "duediligence"
        assert {"type": "local", "path": str(place)} in list(options.plugins)
        (record,) = [r for r in captured["runlog"] if r["event"] == "plugin_skills_delivered"]
        payload = record["payload"]
        assert (payload["decision"], payload["added"], payload["missing"]) == ("added", ["duediligence:prep"], [])
        assert payload["report"]["plugins"][0]["names"] == ["duediligence:prep"]
        assert "preflight_warning" not in [e["event"] for e in events]

    def test_codex_child_adds_the_names_and_hands_the_roots_to_the_adapter(
        self, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """[LOGIC] Codex も能力 ``injected_skill_roots`` を持つので、plugin の名前を候補に足し、置き場を context で
        Adapter に渡す（#2768）。公式 skill（``document-skills``）の置き場は渡さない。"""
        from doggies.services import plugin_skills
        from tests.plugin_fixtures import plugins_root, write_plugin_v2

        write_plugin_v2(plugins_root(home))
        report = plugin_skills.deliver()
        place = plugin_skills.managed_plugins_dir("husky")
        (place / "document-skills" / "skills" / "pptx").mkdir(parents=True)
        (place / "document-skills" / "skills" / "pptx" / "SKILL.md").write_text("x", encoding="utf-8")
        events, captured = self._child_turn(self._project(tmp_path), monkeypatch, report=report, backend_name="codex")

        assert set(captured["spec"].skill_names) - set(stages.HUSKY_CHAT.skill_names) == {"duediligence:prep"}
        assert [r.name for r in captured["ctx"].injected_skill_roots()] == ["duediligence"]
        (record,) = [r for r in captured["runlog"] if r["event"] == "plugin_skills_delivered"]
        assert (record["payload"]["decision"], record["payload"]["added"]) == ("added", ["duediligence:prep"])
        assert record["payload"]["capability"] == "injected_skill_roots"
        assert "plugin_skills_backend_lacks_capability" not in [
            e["payload"].get("key") for e in events if e["event"] == "preflight_warning"
        ]

    def test_backend_without_the_capability_adds_nothing_and_says_why(
        self, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """[LOGIC] 能力 ``injected_skill_roots`` を持たない backend には skill を渡さず、理由が能力名つきで RunLog と
        preflight に残る（#2768）。"""
        from doggies.commands.husky import preflight as preflight_module
        from doggies.services import plugin_skills
        from tests.plugin_fixtures import plugins_root, write_plugin_v2

        write_plugin_v2(plugins_root(home))
        report = plugin_skills.deliver()
        monkeypatch.setattr(chat_module, "supports_injected_skill_roots", lambda name: False)
        monkeypatch.setattr(preflight_module, "supports_injected_skill_roots", lambda name: False)
        events, captured = self._child_turn(self._project(tmp_path), monkeypatch, report=report, backend_name="codex")

        assert captured["spec"].skill_names == stages.HUSKY_CHAT.skill_names
        assert captured["ctx"].injected_skill_roots() == ()
        (record,) = [r for r in captured["runlog"] if r["event"] == "plugin_skills_delivered"]
        assert (record["payload"]["decision"], record["payload"]["added"]) == ("backend_lacks_capability", [])
        assert record["payload"]["capability"] == "injected_skill_roots"
        warnings = [e["payload"] for e in events if e["event"] == "preflight_warning"]
        assert [w["key"] for w in warnings] == ["plugin_skills_backend_lacks_capability"]
        assert "duediligence" in warnings[0]["impact"] and "injected_skill_roots" in warnings[0]["impact"]

    def test_child_without_a_report_adds_nothing(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """host の報告が無い子は候補を増やさず、RunLog に受け渡しの欠けを残す（利用者には出さない）。"""
        events, captured = self._child_turn(self._project(tmp_path), monkeypatch, report=None)
        assert captured["spec"] is stages.HUSKY_CHAT
        (record,) = [r for r in captured["runlog"] if r["event"] == "plugin_skills_delivered"]
        assert (record["level"], record["payload"]["decision"]) == ("warning", "delivery_failed")
        assert record["payload"]["report"]["reason"] == "handoff_missing"
        assert "preflight_warning" not in [e["event"] for e in events]

    def test_cli_passes_the_hidden_handoff_through(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        seen: dict = {}
        monkeypatch.setattr(chat_module, "run_chat", lambda *a, **k: seen.update(k))
        result = CliRunner().invoke(cli, ["husky", "chat", str(tmp_path), "--json", "--plugin-delivery", '{"v":1}'])
        assert result.exit_code == 0, result.output
        assert seen["plugin_delivery"] == '{"v":1}'
        assert "--plugin-delivery" not in CliRunner().invoke(cli, ["husky", "chat", "--help"]).output


class TestBindConsent:
    """承認した bind（#2442）: host が判定して seam と子へ渡し、子は RunLog・警告・user turn に写す。"""

    def _project_with_bind(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, approve: bool) -> Path:
        from doggies.models.settings import PluginSection, Settings
        from doggies.services import bind_consent

        home = tmp_path / "home"
        repo = home / ".doggies" / "repos" / "github.com" / "org" / "a"
        repo.mkdir(parents=True)
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
        project = tmp_path / "proj"
        (project / ".doggies").mkdir(parents=True)
        (project / ".doggies" / "settings.json").write_text(
            Settings(plugins={"softwaredev": PluginSection(bind=["~/.doggies/repos/github.com/org/a"])}).to_json(),
            encoding="utf-8",
        )
        if approve:
            assert bind_consent.approve(project, "~/.doggies/repos/github.com/org/a", home=home)[0] is None
        return project

    def test_host_passes_opened_binds_to_the_seam_and_the_child(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """[LOGIC] AC-2: 承認済みの bind は seam の ``bind_roots`` と argv の ``--bind-resolution`` に届く。"""
        project = self._project_with_bind(tmp_path, monkeypatch, approve=True)
        captured: dict = {}
        _stub_host_side(monkeypatch)
        monkeypatch.delenv(confinement.IN_CONTAINER_ENV, raising=False)
        monkeypatch.setattr(
            chat_module.confinement, "reexec_confined", lambda argv, **kw: (captured.update(argv=argv, **kw), 0)[1]
        )
        with pytest.raises(SystemExit):
            run_chat(str(project), json_output=True, backend_name="claude", chat_key=None)

        repo = (tmp_path / "home" / ".doggies" / "repos" / "github.com" / "org" / "a").resolve()
        assert captured["bind_roots"] == (repo,)
        argv = captured["argv"]
        handoff = json.loads(argv[argv.index("--bind-resolution") + 1])
        assert handoff["opened"] == [str(repo)] and handoff["pending"] == []

    def test_host_keeps_unapproved_binds_pending(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """[LOGIC] AC-1: 未承認なら seam には渡さず、判定は pending として子へ。"""
        project = self._project_with_bind(tmp_path, monkeypatch, approve=False)
        captured: dict = {}
        _stub_host_side(monkeypatch)
        monkeypatch.delenv(confinement.IN_CONTAINER_ENV, raising=False)
        monkeypatch.setattr(
            chat_module.confinement, "reexec_confined", lambda argv, **kw: (captured.update(argv=argv, **kw), 0)[1]
        )
        with pytest.raises(SystemExit):
            run_chat(str(project), json_output=True, backend_name="claude", chat_key=None)

        assert captured["bind_roots"] == ()
        argv = captured["argv"]
        handoff = json.loads(argv[argv.index("--bind-resolution") + 1])
        assert handoff["opened"] == [] and handoff["pending"] == ["~/.doggies/repos/github.com/org/a"]

    def _child(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, handoff: str | None, *, backend_name="claude"):
        from doggies.commands.husky.event_handlers import stream_started_envelope  # noqa: F401

        captured: dict = {}
        _as_confined_child(monkeypatch)
        monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "sk-ant-oat-dummy")

        def fake_resolve_backend(spec, *, ctx, backend_name):
            captured["extra_dirs"] = ctx.extra_dirs()
            backend = _FakeToolCallingBackend(ctx)
            captured["backend"] = backend
            return backend

        monkeypatch.setattr(chat_module, "resolve_backend", fake_resolve_backend)
        monkeypatch.setattr(chat_module, "deck_preflight", lambda **kwargs: [])
        out = StringIO()
        with contextlib.redirect_stdout(out):
            run_chat(str(tmp_path), json_output=True, chat_key=None, backend_name=backend_name, bind_resolution=handoff)
        events = [json.loads(line) for line in out.getvalue().splitlines()]
        (events_path,) = tmp_path.glob(".doggies/logs/husky/*-chat/events.jsonl")
        runlog = [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines()]
        return events, runlog, captured

    def test_child_records_and_announces_opened_binds(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """[LOGIC] AC-7 / AC-14: 子は bind_resolved を残し、opened を「# 開いているフォルダ」と extra_dirs に写す。"""
        from doggies.services import bind_consent

        handoff = bind_consent.encode(bind_consent.Resolution(opened=["/repos/a"]))
        events, runlog, captured = self._child(tmp_path, monkeypatch, handoff)
        resolved = next(r for r in runlog if r["event"] == bind_consent.RESOLVED_EVENT)
        assert resolved["payload"]["opened"] == ["/repos/a"] and resolved["level"] == "info"
        prompt = captured["backend"].received_prompt
        assert "# 開いているフォルダ" in prompt and "- /repos/a" in prompt
        assert captured["extra_dirs"] == ("/repos/a",)
        assert not [e for e in events if e["event"] == "preflight_warning"]

    def test_child_warns_about_pending_and_refused(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """[LOGIC] AC-1 / AC-4: pending は bind_pending、refused は bind_refused の warning。turn は止まらない。"""
        from doggies.services import bind_consent

        handoff = bind_consent.encode(
            bind_consent.Resolution(
                pending=["~/.doggies/repos/x"], refused=[{"path": "/tmp/y", "reason": "outside_managed_repos"}]
            )
        )
        events, runlog, captured = self._child(tmp_path, monkeypatch, handoff)
        keys = [e["payload"]["key"] for e in events if e["event"] == "preflight_warning"]
        assert keys == ["bind_pending", "bind_refused"]
        remedy = next(e["payload"]["remedy"] for e in events if e["payload"].get("key") == "bind_pending")
        assert "doggies project bind approve" in remedy
        assert next(r for r in runlog if r["event"] == bind_consent.RESOLVED_EVENT)["level"] == "warning"
        assert "# 開いているフォルダ" not in captured["backend"].received_prompt
        assert [e["event"] for e in events][-1] == "chat_ended"

    def test_codex_backend_warns_that_binds_are_read_only(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """[LOGIC] AC-11（警告の条件）: backend が codex で opened があれば ``bind_write_unsupported_backend``。"""
        from doggies.services import bind_consent

        handoff = bind_consent.encode(bind_consent.Resolution(opened=["/repos/a"]))
        events, _, _ = self._child(tmp_path, monkeypatch, handoff, backend_name="codex")
        keys = [e["payload"]["key"] for e in events if e["event"] == "preflight_warning"]
        assert "bind_write_unsupported_backend" in keys

    def test_missing_handoff_is_quiet_without_proposals(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """bind を使っていない project では、判定が届かなくても警告しない。"""
        events, runlog, _ = self._child(tmp_path, monkeypatch, None)
        assert not [e for e in events if e["event"] == "preflight_warning"]
        resolved = next(r for r in runlog if r["event"] == "bind_resolved")
        assert resolved["payload"]["refused"] == []


def _write_charter(project_dir: Path, *, charter: str | None = None, stakeholders: str | None = None) -> None:
    charter_dir = project_dir / "0_KeyContext"
    charter_dir.mkdir(parents=True, exist_ok=True)
    if charter is not None:
        (charter_dir / "charter.md").write_text(charter, encoding="utf-8")
    if stakeholders is not None:
        (charter_dir / "stakeholders.md").write_text(stakeholders, encoding="utf-8")


def _as_confined_child(monkeypatch: pytest.MonkeyPatch) -> None:
    """``run_chat`` を「既に confined の中」として駆動できるようにする。

    以下のテスト群が見るのは **confined 子の中の挙動**（in-process のターン実行）で、#1668 で
    ``run_chat`` の入口に ``reexec_confined`` が入ったため、sentinel が無いと host 経路として
    実 sandbox を起動しにいく。confined 化そのものは ``TestConfinedReexec`` が検査する。

    セッションタイトル（#1963）の backend も fake に差し替える。差し替えないと初回ターンの
    前段で実 CLI が起動する。
    """
    _stub_host_side(monkeypatch)
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")


class _FakeToolCallingBackend:
    """ターン中に tool_use / tool_result を RunLog へ記録して完走する fake backend。

    実 backend（``claude.py``）が ``_collect_result`` 内で行う ``event_sync`` 記録と
    同じ呼び出し形を再現する。これで「RunLog observer → tool_activity wire 転送」を
    実 LLM なしで決定論的に検証できる（#1036 AC-5）。
    """

    def __init__(self, ctx: _ChatStageContext) -> None:
        self._ctx = ctx
        self.received_prompt: str | None = None

    async def __aenter__(self) -> "_FakeToolCallingBackend":
        runlog = current_runlog()
        assert runlog is not None
        session_id = self._ctx.requested_session_id() or self._ctx.resume_session_id() or "sess-out"
        runlog.event_sync("session_id", stage="chat", session_id=session_id)
        return self

    async def __aexit__(self, *args: object) -> bool:
        return False

    async def turn(self, prompt: str) -> TurnResult:
        self.received_prompt = prompt
        runlog = current_runlog()
        assert runlog is not None
        # 実 backend（claude.py）が init 到達時に surface する session_id を模す（#1302）。
        # 実 CLI は ``--session-id`` / ``--resume`` で渡された ID を名乗る（#2709）。
        session_id = self._ctx.requested_session_id() or self._ctx.resume_session_id() or "sess-out"
        runlog.event_sync("session_id", stage="chat", session_id=session_id)
        runlog.event_sync("tool_use", stage="chat", tool="Write", input_hint="plan.md")
        runlog.event_sync("tool_result", stage="chat", tool_use_id="toolu_1", is_error=False, content_preview="")
        return TurnResult(text="turn done", session_id=session_id)


class TestConversationTmpRelease:
    """会話のプロセスが終わるたびに、host が会話用フォルダを消す（#3364）。"""

    _LOCATIONS = {"claude": "projects/p/{id}.jsonl", "codex": "sessions/2026/11/20/rollout-x-{id}.jsonl"}
    _HOMES = {"claude": "CLAUDE_CONFIG_DIR", "codex": "CODEX_HOME"}

    def _run(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        backend: str,
        child,
        home_parts: tuple[str, ...] = ("doggies-home",),
    ) -> tuple[Path, Path, str]:
        """``child(project, key, transcript)`` を confined 子の代わりに走らせ、``(project, 会話用フォルダ, key)``。"""
        import uuid

        from doggies.commands.husky import journal
        from doggies.paths import long_path

        project, conversation = tmp_path / "project", tmp_path / "conversation"
        project.mkdir()
        key, sid = journal.new_chat_key(), str(uuid.uuid4())
        home = conversation.joinpath(*home_parts)
        transcript = home / self._LOCATIONS[backend].format(id=sid)

        def conversation_tmp(_conversation_id: str) -> Path:
            conversation.mkdir(exist_ok=True)
            return conversation

        def reexec(argv, **kwargs):
            os.makedirs(long_path(transcript.parent))
            with open(long_path(transcript), "w", encoding="utf-8", newline="") as stream:
                stream.write("turn 1\n")
            # Codex の plugin 取得（#3325）の git の object のような読み取り専用のファイルも消せること。
            readonly = conversation / "cache" / "pack.idx"
            readonly.parent.mkdir()
            readonly.write_bytes(b"pack")
            readonly.chmod(0o444)
            monkeypatch.setenv(self._HOMES[backend], long_path(home))
            journal.write_chat_record(project, chat_key=key, session_id=sid, title=None, backend=backend)
            child(project, key, sid, backend, transcript)
            return 0

        _stub_host_side(monkeypatch)
        monkeypatch.delenv(confinement.IN_CONTAINER_ENV, raising=False)
        monkeypatch.setattr(confinement, "conversation_session_tmp", conversation_tmp)
        monkeypatch.setattr(chat_module, "host_relay", lambda *a, **k: contextlib.nullcontext())
        monkeypatch.setattr(confinement, "reexec_confined", reexec)
        with pytest.raises(SystemExit) as exited:
            run_chat(str(project), json_output=True, backend_name=backend, chat_key=key)
        assert exited.value.code == 0
        return project, conversation, key

    @staticmethod
    def _cleanup_records(project: Path) -> list[dict]:
        (run,) = (project / ".doggies" / "logs" / "husky").glob("*-chat-cleanup")
        lines = (run / "events.jsonl").read_text(encoding="utf-8").splitlines()
        return [r["payload"] for r in map(json.loads, lines) if r["payload"].get("component") == "chat_journal"]

    @staticmethod
    def _save(project: Path, key: str, sid: str, backend: str, _transcript: Path) -> None:
        from doggies.commands.husky import journal, resume_journal

        resume_journal.capture(project, key, journal.new_turn_key(), backend, sid, None)

    @pytest.mark.parametrize("backend", ["claude", "codex"])
    def test_saved_conversation_tmp_is_removed_and_restored_on_next_open(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str
    ):
        """AC-1: 保存済みなら消える。AC-2 の前提: 消した後も、プロジェクト側の記録から同じ中身へ書き戻せる。"""
        from doggies.commands.husky import resume_journal
        from doggies.commands.husky.journal import read_chat_record

        project, conversation, key = self._run(tmp_path, monkeypatch, backend, self._save)

        assert not conversation.exists()
        assert [r["reason"] for r in self._cleanup_records(project)] == ["conversation_tmp_removed"]
        record = read_chat_record(project, key)
        assert record is not None
        sid = record["session_id"]
        resume_journal.restore(project, key, backend, sid)
        restored = conversation / "doggies-home" / self._LOCATIONS[backend].format(id=sid)
        assert restored.read_text(encoding="utf-8") == "turn 1\n"

    @staticmethod
    def _save_then_append(project: Path, key: str, sid: str, backend: str, transcript: Path) -> None:
        TestConversationTmpRelease._save(project, key, sid, backend, transcript)
        transcript.write_text("turn 1\nturn 2\n", encoding="utf-8")  # 2 ターン目を保存できなかった

    @staticmethod
    def _save_then_move(project: Path, key: str, sid: str, backend: str, transcript: Path) -> None:
        TestConversationTmpRelease._save(project, key, sid, backend, transcript)
        transcript.unlink()  # 記録が会話用フォルダの外にある（Linux の bwrap は config home を移さない）

    @pytest.mark.parametrize(
        ("child", "reason"),
        [
            (lambda *args: None, "resume_snapshot_missing"),
            (_save_then_append, "resume_snapshot_stale"),
            (_save_then_move, "provider_transcript_missing"),
        ],
        ids=["never_saved", "latest_turn_not_saved", "transcript_elsewhere"],
    )
    def test_unsaved_conversation_tmp_is_kept_with_the_reason(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, child, reason: str
    ):
        """AC-3: 最新のターンを保存できていなければ消さず、理由の名前を RunLog に残す。"""
        project, conversation, _ = self._run(tmp_path, monkeypatch, "claude", child)

        assert conversation.is_dir()
        assert [(r["reason"], r.get("failure_reason")) for r in self._cleanup_records(project)] == [
            ("conversation_tmp_kept", reason)
        ]

    @pytest.mark.skipif(os.name != "nt", reason="Windows の 260 文字の上限（LongPathsEnabled=0）の挙動")
    @pytest.mark.parametrize("backend", ["claude", "codex"])
    def test_conversation_tmp_with_paths_beyond_max_path_is_removed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str
    ):
        """AC-1: 260 文字を超えるパス（実機の会話用フォルダの多くが持つ）と読み取り専用のファイルを含んでも消える。

        会話の記録そのものも深い場所に置く。記録の探索（``unsaved_reason``）が通常の綴りだと深い記録を黙って
        見落とし（``provider_transcript_missing``）、消さない側に倒れるので、それも同時に確かめる。
        """
        from doggies.paths import long_path

        home = ("doggies-home", "plugins-" + "a" * 70, "cache-" + "b" * 70, "marketplace-" + "c" * 70)
        deep: list[Path] = []

        def save_with_deep_readonly_file(project: Path, key: str, sid: str, backend: str, transcript: Path) -> None:
            self._save(project, key, sid, backend, transcript)
            file = transcript.parent / ("readonly-" + "d" * 40 + ".pack")
            with open(long_path(file), "w", encoding="utf-8") as stream:
                stream.write("x")
            os.chmod(long_path(file), 0o444)
            deep.append(file)

        project, conversation, _ = self._run(
            tmp_path, monkeypatch, backend, save_with_deep_readonly_file, home_parts=home
        )

        assert len(str(deep[0])) > 300
        assert not os.path.exists(long_path(conversation))
        assert [r["reason"] for r in self._cleanup_records(project)] == ["conversation_tmp_removed"]

    def test_conversation_tmp_in_use_by_another_process_is_kept(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """同じ会話の鍵を別の処理が持っていれば、会話用フォルダも使われているので消さない。"""
        from doggies.commands.husky import chat_delete

        def busy(*_args):
            raise chat_delete.SessionBusy("lock_busy_or_access_denied")

        monkeypatch.setattr(chat_delete, "acquire_chat_lock", busy)
        project, conversation, _ = self._run(tmp_path, monkeypatch, "claude", self._save)

        assert conversation.is_dir()
        assert [r.get("failure_reason") for r in self._cleanup_records(project)] == ["chat_busy"]
