"""``doggies tool <plugin>:<name>``（#2441、#2421 子 ③a）の unit test。

fixture の plugin（``tests/plugin_fixtures.ECHO_TOOL``）を置き場に置き、project の cwd から CLI を叩く。
道具は本物の ``doggies tool exec --python`` の子プロセス（venv の console script）で動く。
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies import __version__
from doggies.services.runlog_paths import project_logs
from doggies.cli import cli
from doggies.commands import approval
from doggies.commands.tool import plugin_tool
from doggies.services.project_registry import PROJECT_MARKERS
from tests.link_fixtures import make_dir_link, make_symlink
from tests.plugin_fixtures import plugins_root, write_plugin_v2


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    isolated = tmp_path / "home"
    isolated.mkdir()
    monkeypatch.setenv("HOME", str(isolated))
    monkeypatch.setenv("USERPROFILE", str(isolated))
    monkeypatch.delenv("DOGGIES_IN_CONTAINER", raising=False)
    return isolated


def test_home_is_isolated_in_parent_and_child(home: Path) -> None:
    assert os.environ["HOME"] == os.environ["USERPROFILE"] == str(home)
    assert Path.home() == home
    child_home = subprocess.check_output(
        [
            sys.executable,
            "-c",
            "import sys; from pathlib import Path; sys.stdout.buffer.write(str(Path.home()).encode('utf-8'))",
        ],
        text=True,
        encoding="utf-8",
    ).strip()
    assert Path(child_home) == home


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "project"
    (path / PROJECT_MARKERS[0]).mkdir(parents=True)
    monkeypatch.chdir(path)
    return path


@pytest.fixture
def fx(home: Path) -> Path:
    """道具 ``echo`` と ``boom`` を宣言した plugin ``fx``。``boom`` は result.json を書かずに exit 3。"""
    path = write_plugin_v2(plugins_root(home), "fx", tools=("echo", "boom"))
    (path / "tools" / "boom.py").write_text("import sys\nprint('boom')\nsys.exit(3)\n", encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def tty(monkeypatch: pytest.MonkeyPatch) -> None:
    """既定は「端末がある」。non-TTY の test だけ ``_tty(monkeypatch, False)`` で上書きする。"""
    _tty(monkeypatch, True)


def _tty(monkeypatch: pytest.MonkeyPatch, value: bool) -> None:
    monkeypatch.setattr(approval, "stdin_is_tty", lambda: value)


def _events(run: Path) -> list[dict]:
    return [json.loads(line) for line in (run / "events.jsonl").read_text(encoding="utf-8").splitlines()]


def _status(run: Path) -> str:
    return json.loads((run / "summary.json").read_text(encoding="utf-8"))["status"]


def _invoke(*args: str, input: str | None = None) -> tuple[int, list[dict], str]:
    result = CliRunner().invoke(cli, ["tool", *args], input=input)
    lines = [json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]
    return result.exit_code, lines, result.stderr


def _runs(project: Path) -> list[Path]:
    root = project_logs(project) / "tool"
    return sorted(root.iterdir()) if root.is_dir() else []


class TestSpec:
    def test_spec_with_path_separators_is_refused(self, fx: Path, project: Path) -> None:
        """RunLog の dir 名に入る名前なので、``..`` や ``/`` を含む spec は RunLog を開く前に拒む。"""
        code, lines, _ = _invoke("../x:echo")
        assert code == 2 and lines[0]["payload"]["reason"] == "spec_invalid"
        assert _runs(project) == []


class TestRun:
    def test_approved_tool_runs_and_returns_one_envelope_line(
        self, fx: Path, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """[LOGIC] AC-1 / AC-2 / AC-7 / AC-12: y で動き、stdout は tool_result の 1 行、封筒が届き、RunLog に残る。"""
        monkeypatch.setenv("DOGGIES_TOOL_TEST_ENV", "probe-ok")
        monkeypatch.delenv("SSL_CERT_FILE", raising=False)
        code, lines, err = _invoke("fx:echo", "a", "b", input="y\n")
        assert code == 0, err
        (line,) = lines
        assert line["event"] == "tool_result"
        payload = line["payload"]
        assert (payload["plugin"], payload["tool"], payload["ok"], payload["message"]) == ("fx", "echo", True, "echo")
        # 承認の表示は stderr（AC-1）。
        assert "fx" in err and "echo" in err and "['a', 'b']" in err and str(project) in err
        # 封筒（AC-2）。
        request = payload["outputs"]["request"]
        assert request["version"] == 1 and request["plugin"] == "fx" and request["tool"] == "echo"
        assert request["args"] == ["a", "b"] and request["called_from"] == "host"
        assert request["project_dir"] == str(project) and request["bound"] == []
        assert request["doggies"] == {"version": __version__, "os": sys.platform}
        assert request["session_tmp"] == payload["outputs"]["cwd"]  # cwd は呼び出しごとの一時 dir
        # 端末と env を渡す（AC-12）。pytest の stdin は TTY でないが、継承されていることは env で見る。
        assert payload["outputs"]["env_probe"] == "probe-ok"
        # RunLog（AC-7）。
        (run,) = _runs(project)
        assert run.name.endswith("-fx-echo") and request["id"] == run.name == payload["id"]
        assert json.loads((run / "request.json").read_text(encoding="utf-8")) == request
        assert json.loads((run / "result.json").read_text(encoding="utf-8"))["ok"] is True
        assert (run / "tool_stdout.log").read_text(encoding="utf-8").strip() == "hello from tool stdout"
        invoked, finished = _events(run)
        assert (invoked["event"], finished["event"], _status(run)) == ("tool_invoked", "tool_finished", "completed")
        assert (
            invoked["payload"]["session_tmp"] == request["session_tmp"] and invoked["payload"]["run"] == "tools/echo.py"
        )
        # 道具の子が使う証明書の束の名前（#2602 AC-4）。dev なので runtime。
        assert invoked["payload"]["ca_bundle"] == "runtime"

    def test_core_has_no_options_everything_after_the_name_is_args(
        self, fx: Path, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """[LOGIC] AC-3 後半 / AC-12: 最初の道具の引数より後ろは `--yes` も `--repo x` も道具の args に入る。"""
        code, lines, _ = _invoke("fx:echo", "--repo", "x", "--yes", input="y\n")
        assert code == 0
        assert lines[0]["payload"]["outputs"]["request"]["args"] == ["--repo", "x", "--yes"]

    def test_tool_without_result_is_a_failure(self, fx: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """[LOGIC] AC-5: result.json を書かず exit 3 → ok: false、exit 1、summary は failed。"""
        code, lines, _ = _invoke("fx:boom", input="y\n")
        assert code == 1
        payload = lines[0]["payload"]
        assert payload["ok"] is False and "exit 3" in payload["message"] and payload["outputs"] == {}
        (run,) = _runs(project)
        assert _status(run) == "failed"
        assert (run / "tool_stdout.log").read_text(encoding="utf-8").strip() == "boom"
        finished = _events(run)[-1]
        assert (finished["event"], finished["payload"]["exit_code"], finished["payload"]["synthesized"]) == (
            "tool_finished",
            3,
            "result_missing",
        )


class TestRefusals:
    def test_declined(self, fx: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """[LOGIC] AC-3: n → declined、exit 2、道具は起動されない。"""
        code, lines, _ = _invoke("fx:echo", "a", input="n\n")
        assert code == 2 and lines[0]["event"] == "tool_refused" and lines[0]["payload"]["reason"] == "declined"
        (run,) = _runs(project)
        assert not (run / "request.json").exists()
        assert [e["event"] for e in _events(run)] == ["tool_refused"] and _status(run) == "failed"
        assert lines[0]["level"] == "warning"

    def test_abort_at_the_prompt_is_declined(self, fx: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """[LOGIC] AC-3: prompt での Ctrl-C / EOF（click.Abort）も declined で、RunLog は例外でなく tool_refused。"""

        def abort(*_args: object, **_kwargs: object) -> bool:
            raise approval.click.Abort()

        monkeypatch.setattr(approval.click, "confirm", abort)
        code, lines, _ = _invoke("fx:echo")
        assert code == 2 and lines[0]["payload"]["reason"] == "declined"
        (run,) = _runs(project)
        assert [e["event"] for e in _events(run)] == ["tool_refused"]

    def test_non_tty_cannot_approve(self, fx: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """[LOGIC] AC-3 / #2659 AC-4 後半: TTY も `--yes` も無ければ approval_unavailable（既定は閉じたまま）。"""
        _tty(monkeypatch, False)
        code, lines, err = _invoke("fx:echo", "a", input="y\n")
        assert code == 2 and lines[0]["payload"]["reason"] == "approval_unavailable" and "--yes" in err
        (run,) = _runs(project)
        assert not (run / "request.json").exists()

    def test_yes_runs_without_a_terminal(self, fx: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """[LOGIC] #2659 AC-4: 道具名の直後の `--yes` で非対話でも動き、approved_by: yes が残る。"""
        _tty(monkeypatch, False)
        code, lines, _ = _invoke("fx:echo", "--yes", "a", "b")
        assert code == 0 and lines[0]["event"] == "tool_result" and lines[0]["payload"]["ok"] is True
        assert lines[0]["payload"]["outputs"]["request"]["args"] == ["a", "b"]  # --yes は道具に渡らない
        (run,) = _runs(project)
        invoked = _events(run)[0]
        assert invoked["event"] == "tool_invoked" and invoked["payload"]["approved_by"] == "yes"

    def test_tty_approval_is_recorded_as_tty(self, fx: Path, project: Path) -> None:
        """[LOGIC] #2659: 端末の y は approved_by: tty。"""
        code, lines, _ = _invoke("fx:echo", "a", input="y\n")
        assert code == 0
        (run,) = _runs(project)
        assert _events(run)[0]["payload"]["approved_by"] == "tty"

    def test_yes_after_the_first_argument_is_a_tool_argument(
        self, fx: Path, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """[LOGIC] 最初の道具の引数より後ろの `--yes` は道具の引数で、承認にはならない。"""
        _tty(monkeypatch, False)
        code, lines, _ = _invoke("fx:echo", "a", "--yes")
        assert code == 2 and lines[0]["payload"]["reason"] == "approval_unavailable"

    def test_confined_caller_is_refused(self, fx: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """[LOGIC] AC-4: 檻の中（DOGGIES_IN_CONTAINER）では relay_not_available。"""
        monkeypatch.setenv("DOGGIES_IN_CONTAINER", "1")
        code, lines, _ = _invoke("fx:echo", input="y\n")
        assert code == 2 and lines[0]["payload"]["reason"] == "relay_not_available"
        assert not (_runs(project)[0] / "request.json").exists()

    @pytest.mark.parametrize(
        ("spec", "reason"), [("nope:echo", "plugin_not_installed"), ("fx:absent", "tool_not_declared")]
    )
    def test_unknown_plugin_or_tool(
        self, fx: Path, project: Path, monkeypatch: pytest.MonkeyPatch, spec: str, reason: str
    ) -> None:
        """[LOGIC] AC-6。"""
        code, lines, _ = _invoke(spec, input="y\n")
        assert code == 2 and lines[0]["payload"]["reason"] == reason

    def test_outside_a_project(self, fx: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """[LOGIC] AC-11: project でない cwd → project_required、RunLog は作られない。"""
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        monkeypatch.chdir(elsewhere)
        code, lines, err = _invoke("fx:echo", input="y\n")
        assert code == 2 and lines[0]["payload"]["reason"] == "project_required" and lines[0]["payload"]["id"] is None
        assert "project" in err
        assert not (elsewhere / ".doggies").exists()


class TestGroup:
    def test_exec_is_still_a_fixed_command(self) -> None:
        result = CliRunner().invoke(cli, ["tool", "--help"])
        assert result.exit_code == 0 and "exec" in result.output

    def test_name_without_colon_is_unknown(self) -> None:
        result = CliRunner().invoke(cli, ["tool", "softwaredev"])
        assert result.exit_code == 2 and "No such command" in result.output


class TestCageRelay:
    """檻の中からの依頼（#2451、③b）: host の待ち受けと事前の許可で動く。"""

    @pytest.fixture
    def session_tmp(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        s = tmp_path / "session"
        s.mkdir()
        monkeypatch.setenv("TMPDIR", str(s))
        monkeypatch.setenv("DOGGIES_IN_CONTAINER", "1")
        monkeypatch.setenv("DOGGIES_TOOL_RELAY_TIMEOUT", "10")
        return s

    def _serve(self, session_tmp: Path, project: Path, bound: tuple[str, ...] = ()):
        from doggies.services import tool_relay

        return tool_relay.RelayServer(session_tmp, runner=plugin_tool.relay_runner(project, bound))

    def test_granted_request_runs_on_the_host(self, fx: Path, project: Path, session_tmp: Path, home: Path) -> None:
        """[LOGIC] AC-1 / AC-5 / AC-6: 許可があれば host が動かし、犬は tool_result を受け取る。bound は host 側。"""
        from doggies.services import tool_grants

        tool_grants.allow(project, "fx:echo", ["a"])
        with self._serve(session_tmp, project, bound=("/repos/a",)):
            code, lines, _ = _invoke("fx:echo", "a", "b")
        assert code == 0, lines
        payload = lines[0]["payload"]
        assert payload["ok"] is True and payload["tool"] == "echo"
        request = payload["outputs"]["request"]
        assert request["called_from"] == "cage" and request["bound"] == ["/repos/a"] and request["args"] == ["a", "b"]
        assert request["project_dir"] == str(project)
        # host 側の RunLog（approved_by は grant）と、犬側の RunLog（tool_relayed）。
        runs = _runs(project)
        events = [e for run in runs for e in _events(run)]
        invoked = next(e for e in events if e["event"] == "tool_invoked")
        assert invoked["payload"]["called_from"] == "cage" and invoked["payload"]["approved_by"].startswith("grant:")
        assert any(e["event"] == "tool_relayed" for e in events)
        assert any(e["event"] == "tool_finished" and e["payload"].get("relayed") for e in events)
        # 道具は host 自身の一時 dir で動く（犬が書ける session tmp を入出力にしない。TOCTOU の穴を塞ぐ）。
        assert not Path(request["session_tmp"]).is_relative_to(session_tmp)
        assert not Path(payload["outputs"]["cwd"]).is_relative_to(session_tmp)
        # 答え済みの request の dir は待ち受けの停止時に片付く（host の RunLog に request / result が写っている）。
        assert not (session_tmp / "tools" / payload["id"]).exists()
        host_run = next(run for run in runs if any(e["event"] == "tool_invoked" for e in _events(run)))
        assert (host_run / "request.json").is_file() and (host_run / "result.json").is_file()

    def test_ungranted_request_is_refused_with_remedy(
        self, fx: Path, project: Path, session_tmp: Path, home: Path
    ) -> None:
        """[LOGIC] AC-2: 許可が無ければ approval_required。remedy に allow のコマンド。"""
        with self._serve(session_tmp, project):
            code, lines, err = _invoke("fx:echo", "a", "b")
        assert code == 2 and lines[0]["payload"]["reason"] == "approval_required"
        # 製品と同じく shlex.join で組む（Windows のパスは \ を含むので引用符で囲まれる）。
        assert shlex.join(["doggies", "project", "tool", "allow", str(project), "fx:echo", "a", "b"]) in err

    def test_prefix_must_match(self, fx: Path, project: Path, session_tmp: Path, home: Path) -> None:
        """[LOGIC] AC-3: 先頭が違えば approval_required、--any-args なら動く。"""
        from doggies.services import tool_grants

        tool_grants.allow(project, "fx:echo", ["a"])
        with self._serve(session_tmp, project):
            code, lines, _ = _invoke("fx:echo", "c")
            assert code == 2 and lines[0]["payload"]["reason"] == "approval_required"
            tool_grants.allow(project, "fx:echo", [])
            code, lines, _ = _invoke("fx:echo", "c")
            assert code == 0

    def test_without_relay_marker(self, fx: Path, project: Path, session_tmp: Path, home: Path) -> None:
        """[LOGIC] AC-4: host が待ち受けていなければ relay_not_available（request は書かれない）。"""
        code, lines, _ = _invoke("fx:echo", "a")
        assert code == 2 and lines[0]["payload"]["reason"] == "relay_not_available"
        assert not (session_tmp / "tools").exists()

    def test_request_without_project_or_for_another_project_is_refused(
        self, fx: Path, project: Path, session_tmp: Path, home: Path, tmp_path: Path
    ) -> None:
        """host は project_dir の無い request を request_invalid、別 project の request を project_mismatch にする。"""
        from doggies.services import tool_grants, tool_relay

        tool_grants.allow(project, "fx:echo", [])
        with self._serve(session_tmp, project):
            rid = tool_relay.new_request_id()
            _result, refused = tool_relay.request_via_relay(session_tmp, {"id": rid, "plugin": "fx", "tool": "echo"})
            assert refused is not None and refused["reason"] == "request_invalid"
            rid = tool_relay.new_request_id()
            other = {"id": rid, "plugin": "fx", "tool": "echo", "args": [], "project_dir": str(tmp_path / "other")}
            _result, refused = tool_relay.request_via_relay(session_tmp, other)
            assert refused is not None and refused["reason"] == "project_mismatch"

    def test_traversal_in_plugin_or_tool_name_is_refused_before_any_dir_is_named(
        self, fx: Path, project: Path, session_tmp: Path, home: Path
    ) -> None:
        """犬が書く plugin / tool 名は RunLog の dir 名に入るので、path の区切りや ``..`` は request_invalid。"""
        from doggies.services import tool_relay

        with self._serve(session_tmp, project):
            for plugin, tool in (("../../evil", "echo"), ("fx", "a/b"), ("fx", "..")):
                rid = tool_relay.new_request_id()
                req = {"id": rid, "plugin": plugin, "tool": tool, "args": [], "project_dir": str(project)}
                _result, refused = tool_relay.request_via_relay(session_tmp, req)
                assert refused is not None and refused["reason"] == "request_invalid", (plugin, tool)
        assert not (project_logs(project) / "evil").exists() and not (project.parent / "evil").exists()
        assert all("invalid-request" in run.name for run in _runs(project))

    def test_tool_whose_source_lives_in_the_cage_is_not_run_on_a_grant(
        self, project: Path, session_tmp: Path, home: Path
    ) -> None:
        """project（犬が書ける）から --link した plugin の道具は、事前の許可だけでは動かさない。"""
        from doggies.services import tool_grants, tool_relay

        local = write_plugin_v2(project / "dev", "lp", tools=("echo",))
        (plugins_root(home) / "lp").parent.mkdir(parents=True, exist_ok=True)
        make_dir_link(plugins_root(home) / "lp", local)
        tool_grants.allow(project, "lp:echo", [])
        with self._serve(session_tmp, project):
            rid = tool_relay.new_request_id()
            req = {"id": rid, "plugin": "lp", "tool": "echo", "args": [], "project_dir": str(project)}
            _result, refused = tool_relay.request_via_relay(session_tmp, req)
        assert refused is not None and refused["reason"] == "tool_source_in_cage"
        # host 経路（TTY で y）は同じ道具を動かせる。
        code, lines, _ = _invoke("lp:echo", input="y\n")
        assert code == 0 and lines[0]["payload"]["ok"] is True

    def test_runlog_copies_do_not_follow_a_planted_symlink(self, project: Path, tmp_path: Path) -> None:
        """RunLog の dir は project の中（犬が書ける）。先に置かれた symlink を辿って host の file を上書きしない。"""
        secret = tmp_path / "secret.txt"
        secret.write_text("keep", encoding="utf-8")
        invocation = tmp_path / "inv"
        invocation.mkdir()
        (invocation / "request.json").write_text("{}", encoding="utf-8")
        (invocation / "result.json").write_text("[]", encoding="utf-8")
        run_dir = project / "run"
        run_dir.mkdir()
        make_symlink(run_dir / "request.json", secret)
        with pytest.warns(UserWarning, match="request.json"):
            plugin_tool._copy_into_runlog(run_dir, invocation, ("request.json", "result.json"))
        assert secret.read_text(encoding="utf-8") == "keep"
        assert (run_dir / "result.json").read_text(encoding="utf-8") == "[]"
        # RunLog の dir そのものが symlink なら何も写さない。
        linked = project / "linked"
        make_dir_link(linked, tmp_path)
        with pytest.warns(UserWarning, match="写せません"):
            plugin_tool._copy_into_runlog(linked, invocation, ("result.json",))
        assert not (tmp_path / "result.json").exists()

    def test_remedy_command_quotes_llm_chosen_args(
        self, fx: Path, project: Path, session_tmp: Path, home: Path
    ) -> None:
        """approval_required の remedy は shell に貼れる形（犬が選んだ引数は quote される）。"""
        with self._serve(session_tmp, project):
            code, _lines, err = _invoke("fx:echo", "a b", "; rm -rf x")
        assert code == 2 and "'a b' '; rm -rf x'" in err

    def test_unknown_plugin_or_tool_refused_by_host(
        self, fx: Path, project: Path, session_tmp: Path, home: Path
    ) -> None:
        """[LOGIC] AC-7。"""
        with self._serve(session_tmp, project):
            code, lines, _ = _invoke("nope:echo")
            assert code == 2 and lines[0]["payload"]["reason"] == "plugin_not_installed"
            code, lines, _ = _invoke("fx:absent")
            assert code == 2 and lines[0]["payload"]["reason"] == "tool_not_declared"
