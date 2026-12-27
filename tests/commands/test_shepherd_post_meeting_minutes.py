"""会議後の議事録生成（confined 子 ``shepherd post-meeting-minutes``）とその周辺のテスト（#913 S1d / #1700 / #2078）。

- ``_create_session_dir``: session ディレクトリの作成と流用
- ``_container_post_meeting_argv``: 子の argv が実 CLI と整合する
- ``run_post_meeting_minutes``: 議事録の生成・sidecar・失敗の伝え方
- ``confined_failure_message`` / ``generate_minutes_confined`` / ``_read_minutes_sidecar``
"""

from __future__ import annotations

import pytest

from doggies.services.runlog_paths import project_logs
from doggies.commands.shepherd import post_meeting


def test_create_session_dir_reuses_provided_ts(tmp_path):
    """session_ts を渡すと、新規生成せずそれを流用する。"""
    from doggies.commands.shepherd import listen

    transcript_path, ts = listen._create_session_dir(tmp_path, "20260101-120000")
    assert ts == "20260101-120000"
    assert transcript_path == tmp_path / ".doggies/sessions/20260101-120000/transcript.txt"
    assert transcript_path.parent.is_dir()


def test_create_session_dir_generates_when_absent(tmp_path):
    """session_ts 未指定なら従来どおりタイムスタンプを生成する。"""
    from doggies.commands.shepherd import listen

    _transcript_path, ts = listen._create_session_dir(tmp_path)
    assert len(ts) == 15 and ts[8] == "-"  # YYYYMMDD-HHMMSS


def _seed_session(tmp_path, *, transcript: str) -> str:
    ts = "20260101-120000"
    session_dir = tmp_path / ".doggies/sessions" / ts
    session_dir.mkdir(parents=True)
    (session_dir / "transcript.txt").write_text(transcript, encoding="utf-8")
    return ts


class TestPostMeetingMinutesArgvParse:
    """#913 S1d: confined 子 ``shepherd post-meeting-minutes`` の argv が実 CLI と整合すること（S1a/S1c 同流儀）。

    起動部を mock すると子の CLI のオプション整合（``DIR`` は ``--dir`` でなく位置引数）を検証できないため、
    生成 argv を実 click CLI に通して当該バグ class を回帰固定する。
    """

    def test_argv_uses_positional_dir_not_option(self):

        argv = post_meeting._container_post_meeting_argv(session_ts="20260101-120000", backend_name="claude")
        assert argv[:3] == ["shepherd", "post-meeting-minutes", "/work"]  # DIR は位置引数
        assert "--dir" not in argv
        assert "--session-ts" in argv and "20260101-120000" in argv
        assert "claude" in argv

    def test_argv_backend_is_threaded(self):

        argv = post_meeting._container_post_meeting_argv(session_ts="20260101-120000", backend_name="codex")
        assert "codex" in argv

    def test_generated_argv_parses_against_real_cli(self, monkeypatch):
        from click.testing import CliRunner

        from doggies.cli import cli
        from doggies.commands.shepherd import listen

        # run_post_meeting_minutes 本体は走らせず、click の parse 整合だけを検証する。
        monkeypatch.setattr(listen, "run_post_meeting_minutes", lambda *a, **k: 0)
        argv = post_meeting._container_post_meeting_argv(session_ts="20260101-120000", backend_name="claude")
        ok = CliRunner().invoke(cli, argv)
        assert ok.exit_code == 0, ok.output
        # 旧バグ形（--dir）は実 CLI で parse error になること（回帰ガード）。
        bad = CliRunner().invoke(
            cli, ["shepherd", "post-meeting-minutes", "--dir", "/work", "--session-ts", "20260101-120000"]
        )
        assert bad.exit_code != 0


@pytest.mark.parametrize("audio_only", [False, True])
def test_run_post_meeting_minutes_generates_md_and_writes_sidecar(tmp_path, monkeypatch, audio_only):
    """[LOGIC] confined 子の入口は transcript を読み議事録 turn を回し、.md を project 配下へ書き、生成結果
    （議事録パス + 要約）を sidecar に書く（host が読んで egress する、#913 S1d）。LLM は stub。"""
    import json

    from doggies.commands.shepherd import listen
    from doggies.domain.common.ports import TurnResult

    ts = _seed_session(tmp_path, transcript="[remote] 議題は予算\n")
    session_dir = tmp_path / ".doggies/sessions" / ts
    if audio_only:
        from doggies.services.shepherd_transcription import TranscriptionResult

        (session_dir / "transcript.txt").unlink()
        (session_dir / "audio.wav").write_bytes(b"recorded PCM")

        async def recognize(audio, language="ja", progress=None):
            assert audio == session_dir / "audio.wav"
            return TranscriptionResult("予算を承認", True)

        monkeypatch.setattr("doggies.services.shepherd_transcription.transcribe_session_audio", recognize)

    async def _fake_run(self, build_backend, prompt, repair_prompt_for=None):
        # agent 応答 = 議事録本文 + 区切り + Slack 要約（domain が split → _write_minutes_md する）。
        body = "# 予算会議\n\n## 決定事項\n- 予算を承認\n"
        return TurnResult(text=body + "<!-- MINUTES:SUMMARY -->\n・予算を承認", session_id="s")

    monkeypatch.setattr(
        "doggies.commands.shepherd.adapters._CliAgentGateway._run_oneshot_stage", _fake_run, raising=True
    )
    monkeypatch.setattr(listen, "install_user_skills", lambda *a, **k: None)
    monkeypatch.setattr(listen, "sweep_project_skills", lambda *a, **k: None)

    rc = listen.run_post_meeting_minutes(str(tmp_path), session_ts=ts, backend_name="claude")
    assert rc == 0

    # 議事録 .md が project 配下に決定論的に書かれる（YYYYMMDD_{slug}.md）。
    written = list((tmp_path / "1_Communication" / "Minutes").glob("20260101_*.md"))
    assert len(written) == 1
    assert "予算を承認" in written[0].read_text(encoding="utf-8")
    # sidecar に project 相対パス + 要約が刻まれる（host が読み戻す）。
    payload = json.loads((session_dir / ".post-meeting-result.json").read_text(encoding="utf-8"))
    assert payload["minutes_rel"] == written[0].resolve().relative_to(tmp_path.resolve()).as_posix()
    assert payload["summary_text"] == "・予算を承認"
    # 親が子の RunLog を辿れるよう、子の run_id が返る（#2985 AC-1）。
    run_id = json.loads((session_dir / ".post-meeting-minutes-run.json").read_text(encoding="utf-8"))["run_id"]
    assert (project_logs(tmp_path) / "shepherd" / run_id / "events.jsonl").is_file()
    assert run_id.endswith("-post-meeting-minutes")


def test_run_post_meeting_minutes_recovers_invalid_response_via_repair(tmp_path, monkeypatch):
    """[LOGIC] 空応答（thinking のみで text ゼロ、#1218）でも、同一 session の repair turn で有効な議事録が
    返れば .md が project 配下へ書かれる（transcript 読み込み → 1st turn 無効 → repair → write の一気通貫）。"""
    from doggies.commands.shepherd import listen

    from .conftest import ScriptedBackend

    ts = _seed_session(tmp_path, transcript="[remote] 議題は予算\n")

    # 1st turn: 空応答（#1218 の実事例）→ 同一 session の repair turn で回収する
    backend = ScriptedBackend(["", "# 予算会議\n\n- 予算を承認\n"])
    monkeypatch.setattr("doggies.commands.shepherd.backends.resolve_backend", lambda *a, **k: backend)
    monkeypatch.setattr(listen, "install_user_skills", lambda *a, **k: None)
    monkeypatch.setattr(listen, "sweep_project_skills", lambda *a, **k: None)

    rc = listen.run_post_meeting_minutes(str(tmp_path), session_ts=ts, backend_name="claude")
    assert rc == 0
    assert len(backend.turn_prompts) == 2  # 本番 prompt → 同一 session への repair prompt
    written = list((tmp_path / "1_Communication" / "Minutes").glob("20260101_*.md"))
    assert len(written) == 1
    assert "予算を承認" in written[0].read_text(encoding="utf-8")


def test_run_post_meeting_minutes_noop_on_empty_transcript(tmp_path, monkeypatch):
    """[LOGIC] transcript が空なら turn を回さず sidecar も書かず exit 0（host は「議事録なし」を broadcast）。"""
    from doggies.commands.shepherd import listen

    ts = _seed_session(tmp_path, transcript="   \n")
    session_dir = tmp_path / ".doggies/sessions" / ts

    rc = listen.run_post_meeting_minutes(str(tmp_path), session_ts=ts, backend_name="claude")
    assert rc == 0
    assert not (session_dir / ".post-meeting-result.json").exists()


def test_run_post_meeting_minutes_writes_a_failure_sidecar_on_an_unhandled_exception(tmp_path, monkeypatch):
    """[LOGIC] 未捕捉例外でも失敗理由を sidecar に刻む（#2078 AC-1）。

    ``result.failed`` 分岐だけが sidecar を書いていたため、**domain が ``PostMeetingFailed`` へ
    変換できなかった例外**は confined 境界を越える経路を一切持たず、host は
    ``confined_failure_message`` の「exit N」fallback に落ちていた。子の RunLog には ``error``
    event が残るが、親と子で別ディレクトリなので親の run を読むだけでは辿れない。
    """
    import json

    from doggies.commands.shepherd import listen

    ts = _seed_session(tmp_path, transcript="[remote] 議題は予算\n")
    session_dir = tmp_path / ".doggies/sessions" / ts

    monkeypatch.setattr(listen, "install_user_skills", lambda *a, **k: None)
    monkeypatch.setattr(listen, "sweep_project_skills", lambda *a, **k: None)

    def _boom(*a, **k):
        raise FileNotFoundError(2, "No such file or directory", "_prompts/post-meeting/base.md")

    monkeypatch.setattr(listen, "_generate_minutes_in_container", _boom)

    with pytest.raises(FileNotFoundError):
        listen.run_post_meeting_minutes(str(tmp_path), session_ts=ts, backend_name="claude")

    payload = json.loads((session_dir / ".post-meeting-result.json").read_text(encoding="utf-8"))
    # 語彙は既存のまま（doctor の語彙を増やさない）。
    assert payload["error_kind"] == "post_meeting_minutes_failed"
    assert "FileNotFoundError" in payload["error_message"]
    assert "_prompts/post-meeting/base.md" in payload["error_message"]
    # 議事録パスは書かない（list-recordings は「未議事録」= regenerate 対象のまま）。
    assert "minutes_rel" not in payload


def test_confined_failure_message_carries_the_child_stderr_tail(tmp_path):
    """[LOGIC] sidecar が空のまま非 0 終了したら、真因として子の stderr 末尾を添える（#2078 AC-5）。

    これが無いと親の RunLog に残るのは「exit 1」だけで、doctor はログから原因を名指しできない
    （ja-JP Windows の実機報告がまさにこれだった）。
    """
    from doggies.commands.shepherd.post_meeting import PostMeetingResult, confined_failure_message
    from doggies.services.runlog import RunLog

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as runlog:
        runlog.ensure_dir()
        runlog.confined_stderr_path.write_text(
            "Traceback (most recent call last):\n"
            "FileNotFoundError: [Errno 2] No such file or directory: '_prompts/post-meeting/base.md'\n",
            encoding="utf-8",
        )
        message = confined_failure_message(tmp_path, session_ts="20260911-105930", rc=1, result=PostMeetingResult())

    assert "exit 1" in message
    assert "_prompts/post-meeting/base.md" in message, "真因が本文に載っていない"
    # 復旧導線は従来どおり残る（#1700）。
    assert "regenerate-minutes" in message


@pytest.mark.parametrize(
    ("present", "expected"),
    [
        (("transcript.txt", "audio.wav"), "文字起こしは残っています"),
        (("audio.wav",), "録音は残っています"),
        ((), None),
    ],
)
def test_confined_failure_message_points_only_to_files_that_exist(tmp_path, present, expected):
    """[LOGIC] 残っているファイルだけを案内し、再実行の方法はいつも示す（Issue #504 AC-8）。"""
    from doggies.commands.shepherd.post_meeting import PostMeetingResult, confined_failure_message

    ts = "20260911-105930"
    session = tmp_path / ".doggies/sessions" / ts
    session.mkdir(parents=True)
    for name in present:
        (session / name).write_bytes(b"x")
    message = confined_failure_message(
        tmp_path, session_ts=ts, rc=1, result=PostMeetingResult(error_message="文字起こしを取得できませんでした")
    )

    assert "regenerate-minutes" in message and ts in message
    if expected is None:
        assert "残っています" not in message
    else:
        assert f"{expected}: {session / present[0]}" in message
        assert message.count("残っています") == 1


def test_confined_failure_message_prefers_the_sidecar_reason(tmp_path):
    """[LOGIC] 子が sidecar に理由を書けていれば、それを優先する（#1700 の既存契約を壊さない）。"""
    from doggies.commands.shepherd.post_meeting import PostMeetingResult, confined_failure_message
    from doggies.services.runlog import RunLog

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as runlog:
        runlog.ensure_dir()
        runlog.confined_stderr_path.write_text("noisy warning from the child\n", encoding="utf-8")
        message = confined_failure_message(
            tmp_path,
            session_ts="20260911-105930",
            rc=1,
            result=PostMeetingResult(error_kind="post_meeting_minutes_failed", error_message="transport が切れました"),
        )

    assert "transport が切れました" in message
    assert "noisy warning" not in message, "sidecar に理由があるのに stderr のノイズを混ぜている"


def test_confined_failure_message_omits_stderr_when_the_child_exited_zero(tmp_path):
    """[LOGIC] rc == 0 で議事録が無いだけのとき（transcript 空等）は stderr を添えない。

    クラッシュしていないので、無関係な警告行を真因に見せてしまう。
    """
    from doggies.commands.shepherd.post_meeting import PostMeetingResult, confined_failure_message
    from doggies.services.runlog import RunLog

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as runlog:
        runlog.ensure_dir()
        runlog.confined_stderr_path.write_text("noisy warning from the child\n", encoding="utf-8")
        message = confined_failure_message(tmp_path, session_ts="20260911-105930", rc=0, result=PostMeetingResult())

    assert "exit 0" in message
    assert "noisy warning" not in message


def test_generate_minutes_confined_installs_skills_before_spawn(tmp_path, monkeypatch):
    """[LOGIC] host は confined 子を spawn する前に user scope skills を install する（#1565 意思決定 3）。

    AC-6 は ``shepherd listen`` しか名指ししていないが、confined 子側の install が no-op になる以上、
    post-meeting 経路にも同じ保証が要る（誰も install しない経路を作らない）。
    """
    import asyncio

    order: list[str] = []

    monkeypatch.setattr(post_meeting, "install_user_skills", lambda *a, **k: order.append("install"))
    monkeypatch.setattr(post_meeting, "resolve_project_type", lambda *a, **k: "strategy")
    monkeypatch.setattr(post_meeting.confinement, "run_confined", lambda *a, **k: (order.append("run_confined"), 1)[1])

    rc, result = asyncio.run(
        post_meeting.generate_minutes_confined(
            tmp_path, session_ts="20260101-120000", agent="shepherd", backend_name="claude"
        )
    )

    assert order == ["install", "run_confined"]
    assert (rc, result.minutes_path, result.summary_text) == (1, None, "")


def test_confined_post_meeting_minutes_survives_orphaned_manifest(tmp_path, monkeypatch, confined_home_with_orphan):
    """[AC-1][LOGIC] confined 子として走る post-meeting-minutes が、user scope に orphan を抱えた
    状態でも ``PermissionError`` を出さずに完走する（#1565）。

    ``install_user_skills`` は**あえて monkeypatch しない** — 本テストの対象は「confined では
    user scope へ書かない」guard そのものだから。LLM は stub（0 ターン・$0）。
    """
    from doggies.commands.shepherd import listen
    from doggies.domain.common.ports import TurnResult

    from .conftest import read_runlog_events

    project = tmp_path / "project"
    project.mkdir()
    ts = _seed_session(project, transcript="[remote] 議題は予算\n")

    async def _fake_run(self, build_backend, prompt, repair_prompt_for=None):
        return TurnResult(text="# 予算会議\n<!-- MINUTES:SUMMARY -->\n・予算を承認", session_id="s")

    monkeypatch.setattr(
        "doggies.commands.shepherd.adapters._CliAgentGateway._run_oneshot_stage", _fake_run, raising=True
    )

    rc = listen.run_post_meeting_minutes(str(project), session_ts=ts, backend_name="claude")

    assert rc == 0
    assert (project / ".doggies/sessions" / ts / ".post-meeting-result.json").is_file()
    events = [e["event"] for e in read_runlog_events(next((project_logs(project) / "shepherd").iterdir()))]
    assert "run_failed" not in events  # 起動直後に死んでいない（#1565 の症状の否定）
    assert events[-1] == "post_meeting_minutes_end"


def test_read_minutes_sidecar_rejects_outside_and_missing(tmp_path):
    """[LOGIC] sidecar 欠損 / 議事録パスが project 外・存在しないなら「議事録なし」に倒す（#913 S1d）。"""
    import json

    session_dir = tmp_path / ".doggies/sessions/20260101-120000"
    session_dir.mkdir(parents=True)
    # sidecar 無し
    assert post_meeting._read_minutes_sidecar(session_dir, tmp_path) == post_meeting.PostMeetingResult()
    # 議事録パスが存在しない
    (session_dir / ".post-meeting-result.json").write_text(
        json.dumps({"minutes_rel": "1_Communication/Minutes/missing.md", "summary_text": "S"}), encoding="utf-8"
    )
    result = post_meeting._read_minutes_sidecar(session_dir, tmp_path)
    assert result.minutes_path is None and result.summary_text == "S"


# ---------------------------------------------------------------------------
# #1700: 議事録生成の失敗が confined 境界で成功へ反転しない
# ---------------------------------------------------------------------------


def _run_child_post_meeting(project, ts, monkeypatch, backends: list):
    """confined 子（``shepherd post-meeting-minutes``）を、scripted な backend 列で 1 回走らせる。"""
    from unittest.mock import patch

    from doggies.commands.shepherd import listen

    monkeypatch.setattr(listen, "install_user_skills", lambda *a, **k: None)
    monkeypatch.setattr(listen, "sweep_project_skills", lambda *a, **k: None)
    with patch("doggies.commands.shepherd.backends.resolve_backend", side_effect=backends):
        return listen.run_post_meeting_minutes(str(project), session_ts=ts, backend_name="codex")


def test_child_recovers_when_the_retry_turn_succeeds(tmp_path, monkeypatch):
    """[LOGIC][AC-1] 1 回目 transport 断 → 2 回目成功なら議事録が生まれ、子は成功のまま終わる。"""
    import json

    from doggies.services.llm.backend import TurnTransportError

    from .conftest import ExplodingBackend, ScriptedBackend

    project = tmp_path / "project"
    project.mkdir()
    ts = _seed_session(project, transcript="[remote] 議題は予算\n")
    minutes = "# 予算会議\n本文\n<!-- MINUTES:SUMMARY -->\n・予算を承認"

    rc = _run_child_post_meeting(
        project,
        ts,
        monkeypatch,
        [ExplodingBackend(TurnTransportError("stream disconnected before completion")), ScriptedBackend([minutes])],
    )

    assert rc == 0
    assert list((project / "1_Communication" / "Minutes").glob("*.md"))  # 議事録が実在する
    sidecar = json.loads((project / ".doggies/sessions" / ts / ".post-meeting-result.json").read_text(encoding="utf-8"))
    assert sidecar["minutes_rel"].startswith("1_Communication/Minutes/")


def test_child_fails_loudly_when_both_turns_disconnect(tmp_path, monkeypatch):
    """[LOGIC][AC-2][AC-6] 2 回とも transport 断 → 子は非 0 で終わり、理由が sidecar と RunLog に残る。

    従来はここが ``post_meeting_no_minutes`` warning + exit 0 で、親は rc=0 を成功と解釈していた。
    transcript / audio は触らない（``regenerate-minutes`` の入力として無傷で残る）。
    """
    import json

    from tests.commands.conftest import read_runlog_events
    from doggies.services.llm.backend import TurnTransportError

    from .conftest import ExplodingBackend

    project = tmp_path / "project"
    project.mkdir()
    transcript_text = "[remote] 議題は予算\n"
    ts = _seed_session(project, transcript=transcript_text)
    disconnect = TurnTransportError("stream disconnected before completion")

    rc = _run_child_post_meeting(project, ts, monkeypatch, [ExplodingBackend(disconnect), ExplodingBackend(disconnect)])

    assert rc == 1  # 非 0 で失敗を外形化する
    session_dir = project / ".doggies/sessions" / ts
    # 失敗理由が confined 境界を越える唯一の経路（sidecar）に残る
    sidecar = json.loads((session_dir / ".post-meeting-result.json").read_text(encoding="utf-8"))
    assert sidecar["error_kind"] == "post_meeting_minutes_failed"
    assert "stream disconnected" in sidecar["error_message"]
    assert "minutes_rel" not in sidecar  # 「議事録済み」にはしない（regenerate の対象に残す）
    # RunLog も failed（events を遡らず summary.json だけで真因に届く）
    runlog_dir = next((project_logs(project) / "shepherd").iterdir())
    summary = json.loads((runlog_dir / "summary.json").read_text(encoding="utf-8"))
    assert summary["status"] == "failed"
    assert summary["failed_reasons"][0]["reason"] == "post_meeting_minutes_failed"
    assert "post_meeting_minutes_failed" in [e["event"] for e in read_runlog_events(runlog_dir)]
    # AC-6: 保存済み transcript は変更されない
    assert (session_dir / "transcript.txt").read_text(encoding="utf-8") == transcript_text
