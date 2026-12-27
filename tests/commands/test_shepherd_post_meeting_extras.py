"""議事録のあとに追加の成果物だけを作る ``shepherd post-meeting-extras``（#2544）。"""

import io
import json
from pathlib import Path

import pytest

from doggies.services.runlog_paths import project_logs
from doggies.commands.shepherd import post_meeting, recordings
from doggies.domain.shepherd import events as ev
from doggies.services import confinement

SESSION_TS = "20261019-160000"
STEM = "20261019_1600_定例"
MINUTES_REL = f"1_Communication/Minutes/{STEM}.md"
PDF_STEP = "doggies.domain.shepherd.session.run_pdf_step"
DOC = '<!doctype html>\n<html><head></head><body><figure class="fig" id="f1"></figure></body></html>'


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "1_Communication" / "Minutes").mkdir(parents=True)
    (tmp_path / MINUTES_REL).write_text("# 定例\n", encoding="utf-8")
    (tmp_path / ".doggies" / "sessions" / SESSION_TS).mkdir(parents=True)
    return tmp_path


@pytest.fixture(autouse=True)
def _no_skill_install(monkeypatch):
    monkeypatch.setattr(post_meeting, "install_user_skills", lambda *a, **k: None)
    monkeypatch.setattr(post_meeting, "resolve_project_type", lambda _d: "default")


def _diagram_child(monkeypatch, project: Path, payload: dict) -> list:
    calls: list = []

    def _run_confined(argv, **kwargs):
        calls.append(argv)
        sidecar = project / ".doggies" / "sessions" / SESSION_TS / ".meeting-diagram-result.json"
        sidecar.write_text(json.dumps(payload), encoding="utf-8")
        return 0

    monkeypatch.setattr(confinement, "run_confined", _run_confined)
    return calls


def _run(project: Path, steps: tuple[str, ...], *, session_ts: str = SESSION_TS, minutes_rel: str = MINUTES_REL):
    wire = io.StringIO()
    rc = recordings.run_post_meeting_extras(
        str(project), session_ts=session_ts, minutes_rel=minutes_rel, steps=steps, wire_out=wire
    )
    return rc, [json.loads(line) for line in wire.getvalue().splitlines() if line]


def _runlog_events(project: Path) -> list[dict]:
    runlog_dir = next((project_logs(project) / "shepherd").glob("*-post-meeting-extras"))
    lines = (runlog_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line]


class TestCatalog:
    def test_lists_extra_steps_with_cli_defaults(self):
        """AC-10: 項目と desktop の初期値はステップ宣言から出る（desktop に直書きしない）。
        #2572: 初期値は CLI の既定（default_on）と同じで、図解も PDF も OFF。"""
        assert post_meeting.extra_steps_catalog() == [
            {"name": "pdf", "label": "PDF 版も作成", "default": False},
            {"name": "meeting_diagram", "label": "会議の図解を作成", "default": False},
        ]
        assert post_meeting.EXTRA_STEPS == ("pdf", "meeting_diagram")

    def test_cli_defaults_are_unchanged(self):
        """AC-11: CLI の既定（非 TTY で自動選択されるもの）に図解は入らないまま。"""
        assert post_meeting._default_steps(post_meeting._available_steps(slack_enabled=True)) == frozenset(
            {"minutes", "slack"}
        )


class TestRun:
    def test_diagram_is_written_and_reported(self, project, monkeypatch):
        """AC-2: 図解は confined 子で作り、議事録と同じ名前で保存して、結果を返す。"""
        calls = _diagram_child(monkeypatch, project, {"response": DOC})

        rc, envelopes = _run(project, ("meeting_diagram",))

        assert rc == 0
        assert (project / "1_Communication" / "Materials" / STEM / f"{STEM}.html").is_file()
        assert calls[0][:2] == ["shepherd", "post-meeting-diagram"]
        names = [e["event"] for e in envelopes]
        assert names == ["post_meeting_step_started", "post_meeting_extras_finished"]
        assert envelopes[-1]["payload"]["results"] == {"meeting_diagram": "written"}
        assert not (project / "1_Communication" / "Minutes" / f"{STEM}.pdf").exists()
        runlog = [e["event"] for e in _runlog_events(project)]
        assert runlog[0] == "post_meeting_extras_requested"
        assert "meeting_diagram_written" in runlog
        assert "post_meeting_extras_finished" in runlog

    def test_started_is_sent_before_each_step_runs(self, project, monkeypatch):
        """desktop が「作成中」を出せるよう、開始は処理の前に届く。"""
        order: list[str] = []
        wire = io.StringIO()

        def _pdf(steps, minutes_path):
            order.append(f"pdf ran after: {wire.getvalue().count('post_meeting_step_started')} started")
            return [ev.PostMeetingStepStarted("pdf")]

        monkeypatch.setattr(PDF_STEP, _pdf)

        recordings.run_post_meeting_extras(
            str(project), session_ts=SESSION_TS, minutes_rel=MINUTES_REL, steps=("pdf",), wire_out=wire
        )

        assert order == ["pdf ran after: 1 started"]
        assert wire.getvalue().count("post_meeting_step_started") == 1  # 処理が返す開始は二重に出さない

    def test_failed_step_is_reported_and_others_still_run(self, project, monkeypatch):
        """AC-7: 図解が検査を通らなくても PDF は作られ、図解の失敗だけが返る。"""
        _diagram_child(monkeypatch, project, {"response": "図解です\n" + DOC})
        monkeypatch.setattr(PDF_STEP, lambda steps, path: [ev.PostMeetingStepStarted("pdf")])

        rc, envelopes = _run(project, ("meeting_diagram", "pdf"))

        assert rc == 1
        failed = [e for e in envelopes if e["event"] == "post_meeting_step_failed"]
        assert [e["payload"]["step"] for e in failed] == ["meeting_diagram"]
        assert envelopes[-1]["payload"]["results"] == {"pdf": "written", "meeting_diagram": "failed"}
        assert not (project / "1_Communication" / "Materials").exists()

    @pytest.mark.parametrize(
        ("session_ts", "minutes_rel", "reason"),
        [
            ("20990101-000000", MINUTES_REL, "session_not_found"),
            (SESSION_TS, "1_Communication/Minutes/missing.md", "minutes_not_found"),
            (SESSION_TS, "elsewhere.md", "minutes_not_found"),
        ],
    )
    def test_nothing_is_written_without_minutes(self, project, monkeypatch, session_ts, minutes_rel, reason):
        """AC-9: 議事録や録音が無ければ何も書かず、理由を event と RunLog に出す。"""
        (project / "elsewhere.md").write_text("# x\n", encoding="utf-8")

        def _no_spawn(*a, **k):
            raise AssertionError("議事録が無いのに図解の子を起動してはいけない")

        monkeypatch.setattr(confinement, "run_confined", _no_spawn)

        rc, envelopes = _run(project, ("meeting_diagram",), session_ts=session_ts, minutes_rel=minutes_rel)

        assert rc == 1
        assert [e["event"] for e in envelopes] == ["post_meeting_extras_skipped"]
        assert envelopes[0]["payload"]["reason"] == reason
        assert not (project / "1_Communication" / "Materials").exists()
        skipped = [e for e in _runlog_events(project) if e["event"] == "post_meeting_extras_skipped"]
        assert skipped[0]["payload"]["reason"] == reason


class TestPostMeetingStarted:
    async def test_carries_session_ts(self, project):
        """AC-16: post_meeting_started に session_ts が載る（desktop が extras を起動する鍵）。"""

        class _Transcript:
            def read_all(self):
                return "[onsite] こんにちは"

        wire = io.StringIO()
        steps = await post_meeting._begin_post_meeting(
            _Transcript(),
            interactive=False,
            slack_enabled=False,
            wire_out=wire,
            session_dir=project / ".doggies" / "sessions" / SESSION_TS,
        )

        assert steps == frozenset({"minutes"})
        started = [json.loads(line) for line in wire.getvalue().splitlines() if "post_meeting_started" in line]
        assert started[0]["payload"] == {"steps": ["minutes"], "session_ts": SESSION_TS}
