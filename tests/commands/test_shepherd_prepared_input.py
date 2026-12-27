"""hostが認識を完了し、confined子へ選択済みテキストだけを渡す契約。"""

import json
from unittest.mock import AsyncMock

import pytest

from doggies.services.runlog_paths import project_logs
from doggies.commands.shepherd import listen, post_meeting
from doggies.domain.common.ports import TurnResult
from doggies.services import shepherd_session_manifest as session_manifest
from doggies.services import shepherd_transcription
from doggies.services.runlog import RunLog
from doggies.services.shepherd_transcription import TranscriptionResult
from doggies.services.whisper import FileRun


@pytest.mark.parametrize("complete", [True, False])
async def test_host_prepares_audio_before_confined_spawn(tmp_path, monkeypatch, complete):
    session = tmp_path / ".doggies/sessions/test"
    session.mkdir(parents=True)
    (session / "audio.wav").write_bytes(b"PCM")
    (session / "transcript.txt").write_text("旧稿", encoding="utf-8")
    recognize = AsyncMock(return_value=TranscriptionResult("認識済みの発言", complete))
    monkeypatch.setattr("doggies.services.shepherd_transcription.transcribe_session_audio", recognize)
    monkeypatch.setattr(post_meeting, "install_user_skills", lambda *a, **k: None)

    def spawn(argv, **kwargs):
        assert recognize.await_count == 1
        assert "--prepared-input" in argv
        text = (session / ".post-meeting-input.txt").read_text(encoding="utf-8")
        assert "認識済みの発言" in text
        assert ("入力の制約" in text) is not complete
        assert (session / "transcript.txt").read_text(encoding="utf-8") == "旧稿"
        return 0

    monkeypatch.setattr(post_meeting.confinement, "run_confined", spawn)
    await post_meeting.generate_minutes_confined(tmp_path, session_ts="test", agent="shepherd", backend_name="claude")


def _session_with_audio(tmp_path, language=None):
    session = tmp_path / ".doggies/sessions/20261110-090011"
    session.mkdir(parents=True)
    (session / "audio.wav").write_bytes(b"PCM")
    if language is not None:
        session_manifest.record_language(session, language)
    return session


def _recognized_languages(monkeypatch):
    """録音の認識に渡った言語を記録する（認識そのものは差し替える）。"""
    seen = []

    async def recognize(audio, plan, **_):
        seen.append(plan.language)
        return FileRun("recognized", "whisper-cli")

    monkeypatch.setattr(shepherd_transcription, "_recognize", recognize)
    return seen


def _language_events(run_dir):
    lines = (run_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()
    return [e["payload"] for e in map(json.loads, lines) if e["event"] == "session_language"]


async def test_confined_post_meeting_recognizes_in_the_recorded_language(tmp_path, monkeypatch):
    """#3098-AC-2: confined の入口（会議直後・コンテナ参加後）は、manifest の会議の言語で認識する。 # [LOGIC]"""
    _session_with_audio(tmp_path, "en")
    seen = _recognized_languages(monkeypatch)
    monkeypatch.setattr(post_meeting, "install_user_skills", lambda *a, **k: None)
    monkeypatch.setattr(post_meeting.confinement, "run_confined", lambda argv, **kwargs: 0)
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="post-meeting") as runlog:
        await post_meeting.generate_minutes_confined(
            tmp_path, session_ts="20261110-090011", agent="shepherd", backend_name="claude"
        )
    assert seen == ["en"]
    assert _language_events(runlog.dir) == [{"language": "en", "source": "manifest"}]


@pytest.mark.parametrize(
    ("recorded", "expected", "event"),
    [
        ("en", "en", {"language": "en", "source": "manifest"}),
        # manifest が無い session（古い録音・取り込んだ音声）は既定の言語で認識し、そのことを残す（AC-4）
        (None, "ja", {"language": "ja", "source": "default", "reason": "no_manifest"}),
    ],
)
def test_regenerate_recognizes_in_the_recorded_language(tmp_path, monkeypatch, recorded, expected, event):
    """#3098-AC-2 / AC-4: 録音から議事録を作り直す操作も、manifest の会議の言語で認識する。 # [LOGIC]"""
    from doggies.commands.shepherd import recordings

    _session_with_audio(tmp_path, recorded)
    seen = _recognized_languages(monkeypatch)

    async def begin(*args, **kwargs):
        return frozenset({"minutes"})

    async def no_minutes(self, build_backend, prompt, repair_prompt_for=None):
        raise RuntimeError("議事録の生成はこのテストの対象外")

    monkeypatch.setattr(post_meeting, "_begin_post_meeting", begin)
    monkeypatch.setattr("doggies.commands.shepherd.adapters._CliAgentGateway._run_oneshot_stage", no_minutes)
    monkeypatch.setattr("doggies.assets.install_user_skills", lambda *a, **k: None)
    monkeypatch.setattr("doggies.assets.sweep_project_skills", lambda *a, **k: None)
    recordings.run_regenerate_minutes(str(tmp_path), session_ts="20261110-090011", backend_name="claude")
    assert seen == [expected]
    run = next((project_logs(tmp_path) / "shepherd").glob("*-regenerate-minutes"))
    assert _language_events(run) == [event]


def test_no_post_meeting_step_takes_a_language():
    """#3098-AC-3: 会議後の入口から録音の認識まで、言語を受け取る口が無い（経路ごとに運ばない）。 # [LOGIC]"""
    import inspect

    from doggies.domain.shepherd import session as domain_session

    for step in (
        post_meeting.generate_minutes_confined,
        post_meeting._run_post_meeting_confined,
        domain_session._final_transcript,
        shepherd_transcription.transcribe_session_audio,
    ):
        assert "language" not in inspect.signature(step).parameters


def test_prepared_input_skips_recognition_inside_child(tmp_path, monkeypatch):
    session = tmp_path / ".doggies/sessions/20261016-120000"
    session.mkdir(parents=True)
    (session / "audio.wav").write_bytes(b"PCM")
    (session / ".post-meeting-input.txt").write_text("検証予算を承認する", encoding="utf-8")
    recognize = AsyncMock(side_effect=AssertionError("子では音声モデルを呼ばない"))
    monkeypatch.setattr("doggies.services.shepherd_transcription.transcribe_session_audio", recognize)
    monkeypatch.setattr(listen, "install_user_skills", lambda *a, **k: None)
    monkeypatch.setattr(listen, "sweep_project_skills", lambda *a, **k: None)

    async def answer(self, build_backend, prompt, repair_prompt_for=None):
        assert "検証予算を承認する" in prompt
        return TurnResult(text="# 検証議事録\n\n- 検証予算を承認する", session_id="test")

    monkeypatch.setattr("doggies.commands.shepherd.adapters._CliAgentGateway._run_oneshot_stage", answer)
    assert listen.run_post_meeting_minutes(str(tmp_path), session_ts=session.name, prepared_input=True) == 0
    recognize.assert_not_awaited()
    assert (session / ".post-meeting-result.json").exists()


def test_summary_leads_with_missing_remote_audio(tmp_path, monkeypatch):
    """#2570 AC-5: PC音声が 0 フレームなら、要約（sidecar の summary_text）の冒頭に欠落を明記する。"""
    import json

    session = tmp_path / ".doggies/sessions/20261019-143717"
    session.mkdir(parents=True)
    (session / "audio.wav").write_bytes(b"PCM")
    (session / ".post-meeting-input.txt").write_text("自分の発言だけが残った", encoding="utf-8")
    (session / "audio-capture.json").write_text(
        json.dumps(
            {
                "onsite": {
                    "started_at": 1760852237.0,
                    "ended_at": 1760853600.0,
                    "frames": 65496000,
                    "incomplete": False,
                },
                "remote": {"started_at": None, "ended_at": None, "frames": 0, "incomplete": True},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(listen, "install_user_skills", lambda *a, **k: None)
    monkeypatch.setattr(listen, "sweep_project_skills", lambda *a, **k: None)

    async def answer(self, build_backend, prompt, repair_prompt_for=None):
        return TurnResult(
            text="# 議事録\n\n- 自分の発言\n<!-- MINUTES:SUMMARY -->\n決定: 検証を続ける", session_id="test"
        )

    monkeypatch.setattr("doggies.commands.shepherd.adapters._CliAgentGateway._run_oneshot_stage", answer)
    assert listen.run_post_meeting_minutes(str(tmp_path), session_ts=session.name, prepared_input=True) == 0
    summary = json.loads((session / ".post-meeting-result.json").read_text(encoding="utf-8"))["summary_text"]
    assert summary.startswith("【録音の制約】PC音声: 取得できず（0 秒）")
    assert "マイク" not in summary.split("\n")[0]
    assert summary.endswith("決定: 検証を続ける")


def test_summary_has_no_notice_when_both_sources_were_captured(tmp_path):
    import json

    from doggies.domain.shepherd.session import _with_capture_gaps

    (tmp_path / "audio-capture.json").write_text(
        json.dumps(
            {
                "onsite": {"started_at": 1.0, "ended_at": 2.0, "frames": 48000, "incomplete": False},
                "remote": {"started_at": 1.0, "ended_at": 2.0, "frames": 48000, "incomplete": False},
            }
        ),
        encoding="utf-8",
    )
    assert _with_capture_gaps("要約", tmp_path) == "要約"
    assert _with_capture_gaps("要約", tmp_path / "missing") == "要約"


def test_manifest_update_keeps_other_sections(tmp_path):
    """#3098-AC-6: manifest の 1 つの節を書いても、ほかの節は消えない。 # [LOGIC]"""
    session_manifest.update(tmp_path, sources={"remote": {"incomplete": False}})
    session_manifest.record_language(tmp_path, "en")
    assert session_manifest.read(tmp_path) == {
        "schema": 1,
        "sources": {"remote": {"incomplete": False}},
        "language": "en",
    }
    assert [p.name for p in tmp_path.iterdir()] == ["manifest.json"]


@pytest.mark.parametrize(
    ("content", "reason"),
    [("{broken", "unreadable"), ('{"schema": 1}', "no_language")],
)
def test_session_language_names_why_it_fell_back(tmp_path, content, reason):
    """#3098-AC-4: 記録を使えない理由を区別する（無い・読めない・言語の節が無い）。 # [LOGIC]"""
    (tmp_path / "manifest.json").write_text(content, encoding="utf-8")
    assert session_manifest.session_language(tmp_path) == ("ja", reason)
