"""会議後処理の「会議の図解を作成」ステップ（#2540）: confined 子の起動・host の保存・降格経路。"""

import io
import json
from pathlib import Path

import pytest

from doggies.commands.shepherd import post_meeting, post_meeting_diagram
from doggies.commands.shepherd.post_meeting import PostMeetingResult
from doggies.domain.common.ports import TurnResult
from doggies.domain.shepherd.events import PostMeetingStepFailed
from doggies.domain.shepherd.types import ListenSessionConfig
from doggies.services import confinement

SESSION_TS = "20261013-150000"
STEM = "20261013_1500_社内打合せ"
DOC = '<!doctype html>\n<html><head></head><body><figure class="fig" id="f1"></figure></body></html>'


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "1_Communication" / "Minutes").mkdir(parents=True)
    (tmp_path / "1_Communication" / "Minutes" / f"{STEM}.md").write_text("# 社内打合せ\n", encoding="utf-8")
    (tmp_path / ".doggies" / "sessions" / SESSION_TS).mkdir(parents=True)
    return tmp_path


@pytest.fixture(autouse=True)
def _no_skill_install(monkeypatch):
    for module in (post_meeting, post_meeting_diagram):
        monkeypatch.setattr(module, "install_user_skills", lambda *a, **k: None)
        monkeypatch.setattr(module, "resolve_project_type", lambda _d: "default")


def _minutes(project: Path) -> Path:
    return project / "1_Communication" / "Minutes" / f"{STEM}.md"


def _sidecar(project: Path) -> Path:
    return project / ".doggies" / "sessions" / SESSION_TS / ".meeting-diagram-result.json"


def _target(project: Path) -> Path:
    return project.resolve() / "1_Communication" / "Materials" / STEM / f"{STEM}.html"


def _fake_child(monkeypatch, project: Path, payload: dict | None, rc: int = 0, calls: list | None = None):
    def _run_confined(argv, **kwargs):
        if calls is not None:
            calls.append((argv, kwargs))
        if payload is not None:
            _sidecar(project).write_text(json.dumps(payload), encoding="utf-8")
        return rc

    monkeypatch.setattr(confinement, "run_confined", _run_confined)


def _failure(events) -> PostMeetingStepFailed:
    failed = events[-1]
    assert isinstance(failed, PostMeetingStepFailed)
    return failed


async def _generate(project: Path):
    return await post_meeting_diagram.generate_meeting_diagram_confined(
        project, session_ts=SESSION_TS, minutes_path=_minutes(project), agent="shepherd", backend_name="claude"
    )


class TestGenerateConfined:
    async def test_spawns_child_and_saves(self, project, monkeypatch):
        """AC-2 / AC-8: 図解の LLM は confined 子（post-meeting-diagram）で回り、host が保存する。"""
        calls: list = []
        _fake_child(monkeypatch, project, {"response": DOC}, calls=calls)

        events = await _generate(project)

        assert [type(e).__name__ for e in events] == ["PostMeetingStepStarted"]
        assert _target(project).is_file()
        argv, kwargs = calls[0]
        assert argv[:3] == ["shepherd", "post-meeting-diagram", confinement.PROJECT_PLACEHOLDER]
        assert argv[argv.index("--minutes-rel") + 1] == f"1_Communication/Minutes/{STEM}.md"
        assert kwargs["project_dir"] == project

    async def test_stale_sidecar_is_not_trusted(self, project, monkeypatch):
        """意思決定 D3: 前回の子が残した応答を今回の結果として読まない。"""
        _sidecar(project).write_text(json.dumps({"response": DOC}), encoding="utf-8")
        _fake_child(monkeypatch, project, None, rc=1)
        monkeypatch.setattr(confinement, "confined_stderr_tail", lambda: "boom")

        events = await _generate(project)

        assert _failure(events).step == "meeting_diagram"
        assert "exit 1" in _failure(events).error
        assert "boom" in _failure(events).error
        assert not _target(project).exists()

    async def test_child_error_is_reported(self, project, monkeypatch):
        _fake_child(monkeypatch, project, {"error": "TurnTransportError: closed"}, rc=1)

        events = await _generate(project)

        assert "TurnTransportError: closed" in _failure(events).error
        assert not _target(project).exists()

    async def test_rejected_response_is_not_written(self, project, monkeypatch):
        """AC-5: 検査に通らなければ書かない。"""
        _fake_child(monkeypatch, project, {"response": "図解です\n" + DOC})

        events = await _generate(project)

        assert "not_html_document" in _failure(events).error
        assert not (project / "1_Communication" / "Materials").exists()

    async def test_spawn_exception_does_not_escape(self, project, monkeypatch):
        """意思決定 D2: spawn の例外を外へ漏らさない（漏れると Windows 降格が議事録をやり直す）。"""
        import click

        def _raise(*args, **kwargs):
            raise click.ClickException("worker を起動できません")

        monkeypatch.setattr(confinement, "run_confined", _raise)

        events = await _generate(project)

        assert _failure(events).step == "meeting_diagram"
        assert "worker" in _failure(events).error


class TestConfinedPostMeeting:
    async def _run(self, project: Path, monkeypatch, steps: frozenset[str]):
        async def _fake_begin(*args, **kwargs):
            return steps

        async def _fake_minutes(*args, **kwargs):
            return 0, PostMeetingResult(minutes_path=_minutes(project), summary_text="要約")

        monkeypatch.setattr(post_meeting, "_begin_post_meeting", _fake_begin)
        monkeypatch.setattr(post_meeting, "generate_minutes_confined", _fake_minutes)
        wire = io.StringIO()
        await post_meeting._run_post_meeting_confined(
            ListenSessionConfig(abs_dir=project, session_ts=SESSION_TS),
            broadcast=None,
            transcript=None,
            wire_out=wire,
        )
        return [json.loads(ln) for ln in wire.getvalue().splitlines() if ln]

    async def test_selected_step_writes_diagram_after_minutes(self, project, monkeypatch):
        _fake_child(monkeypatch, project, {"response": DOC})

        envelopes = await self._run(project, monkeypatch, frozenset({"minutes", "meeting_diagram"}))

        names = [e["event"] for e in envelopes]
        assert names.index("minutes_written") < names.index("post_meeting_step_started")
        assert _target(project).is_file()

    async def test_failure_keeps_minutes_outcome(self, project, monkeypatch):
        _fake_child(monkeypatch, project, {"response": "not html"})

        envelopes = await self._run(project, monkeypatch, frozenset({"minutes", "meeting_diagram"}))

        failed = [e for e in envelopes if e["event"] == "post_meeting_step_failed"]
        assert failed[0]["payload"]["step"] == "meeting_diagram"
        assert "post_meeting_failed" not in [e["event"] for e in envelopes]

    async def test_not_selected_never_spawns(self, project, monkeypatch):
        """AC-6: 選ばなければ図解の LLM は呼ばれず、Materials も作られない。"""
        calls: list = []
        _fake_child(monkeypatch, project, {"response": DOC}, calls=calls)

        await self._run(project, monkeypatch, frozenset({"minutes"}))

        assert calls == []
        assert not (project / "1_Communication" / "Materials").exists()


class TestChild:
    def _run_child(self, project: Path, monkeypatch, turn):
        class _Gateway:
            def __init__(self, *args, **kwargs):
                pass

            async def meeting_diagram(self, minutes, minutes_name):
                return await turn(minutes, minutes_name)

        monkeypatch.setattr(confinement, "reexec_confined", lambda *a, **k: None)
        monkeypatch.setattr(post_meeting_diagram, "_CliAgentGateway", _Gateway)
        return post_meeting_diagram.run_post_meeting_diagram(
            str(project), session_ts=SESSION_TS, minutes_rel=f"1_Communication/Minutes/{STEM}.md"
        )

    def test_writes_raw_response_to_sidecar(self, project, monkeypatch):
        seen = {}

        async def _turn(minutes, minutes_name):
            seen.update(minutes=minutes, name=minutes_name)
            return TurnResult(text=DOC, session_id="s")

        assert self._run_child(project, monkeypatch, _turn) == 0
        assert json.loads(_sidecar(project).read_text(encoding="utf-8")) == {"response": DOC}
        assert seen == {"minutes": "# 社内打合せ\n", "name": f"{STEM}.md"}
        # 子は保存しない（検査と保存は host）。
        assert not (project / "1_Communication" / "Materials").exists()

    def test_failure_goes_to_sidecar(self, project, monkeypatch):
        async def _turn(minutes, minutes_name):
            raise RuntimeError("transport closed")

        assert self._run_child(project, monkeypatch, _turn) == 1
        assert json.loads(_sidecar(project).read_text(encoding="utf-8")) == {"error": "RuntimeError: transport closed"}

    def test_direct_host_invocation_reexecs_into_confinement(self, project, monkeypatch):
        """意思決定 D2: host で直接叩かれたら檻の中へ入り直し、host では LLM を回さない。"""
        calls: list = []

        def _reexec(argv, **kwargs):
            calls.append(argv)
            return 0

        def _no_gateway(*args, **kwargs):
            raise AssertionError("host で gateway を作ってはいけない")

        monkeypatch.setattr(confinement, "reexec_confined", _reexec)
        monkeypatch.setattr(post_meeting_diagram, "_CliAgentGateway", _no_gateway)

        rc = post_meeting_diagram.run_post_meeting_diagram(
            str(project), session_ts=SESSION_TS, minutes_rel=f"1_Communication/Minutes/{STEM}.md"
        )

        assert rc == 0
        assert calls[0][:2] == ["shepherd", "post-meeting-diagram"]
