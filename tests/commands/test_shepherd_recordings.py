"""shepherd list-recordings / regenerate-minutes（#1105）/ import-recording（#1294）のテスト。

- run_list_recordings: `.doggies/sessions/*/` を走査し、`.post-meeting-result.json` sidecar の
  成功の記録（`minutes_rel`）で議事録済み / 未議事録を判定する（.md の実在は見ない。#568。LLM 非依存）。音声のみの
  セッション（`audio.*` あり・transcript なし）も録音として列挙する（#1294）
- regenerate-minutes: transcript / 音声のどちらも無い場合に `post_meeting_failed` wire + exit 1
- ingest: 外部ファイルの検証（拡張子 / 空）とセッション取り込み
  （mtime 由来 ts・衝突送り・配置先・プロジェクト外パスの受理）。LLM 依存部は monkeypatch で遮断
- ingest --scan（#1553）: プロジェクトに置かれた録音の一括取り込み。再帰走査・音声のみ・ドット
  除外・ファイル名由来 ts（mtime フォールバック）・同期途中の除外・セッションへの移動と冪等性
"""

from __future__ import annotations

import io
import json
import os
import wave
from datetime import datetime
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.services.runlog_paths import project_logs
from doggies.cli import cli
from doggies.commands.shepherd.recordings import run_ingest, run_regenerate_minutes
from doggies.paths import user_config_dir


def _session(project: Path, ts: str, transcript: str) -> Path:
    session_dir = project / ".doggies" / "sessions" / ts
    session_dir.mkdir(parents=True, exist_ok=True)
    (session_dir / "transcript.txt").write_text(transcript, encoding="utf-8")
    return session_dir


def _sidecar(session_dir: Path, minutes_rel: str) -> None:
    (session_dir / ".post-meeting-result.json").write_text(
        json.dumps({"minutes_rel": minutes_rel, "summary_text": "要約"}, ensure_ascii=False),
        encoding="utf-8",
    )


def _run_recordings_json(project: Path) -> list[dict]:
    result = CliRunner().invoke(cli, ["shepherd", "list-recordings", "--json", "--", str(project)])
    assert result.exit_code == 0, result.output
    envelope = json.loads(result.output.strip().splitlines()[-1])
    assert envelope["event"] == "recordings_listed"
    return envelope["payload"]["recordings"]


def test_list_recordings_classifies_minuted_and_unminuted(tmp_path: Path) -> None:
    (tmp_path / "1_Communication" / "Minutes").mkdir(parents=True)
    (tmp_path / "1_Communication" / "Minutes" / "20260709_定例会議.md").write_text(
        "# 定例会議\n本文\n", encoding="utf-8"
    )

    minuted = _session(tmp_path, "20260709-101500", "[onsite] 議論しました。\n")
    _sidecar(minuted, "1_Communication/Minutes/20260709_定例会議.md")
    _session(tmp_path, "20260708-140000", "[onsite] STT が落ちた会議。\n")  # sidecar なし → 未議事録

    recordings = _run_recordings_json(tmp_path)

    by_ts = {r["session_ts"]: r for r in recordings}
    assert by_ts["20260709-101500"]["minutes_rel"] == "1_Communication/Minutes/20260709_定例会議.md"
    assert by_ts["20260708-140000"]["minutes_rel"] is None
    # 新しい順（session_ts 名前降順）で返る
    assert [r["session_ts"] for r in recordings] == ["20260709-101500", "20260708-140000"]


def _minuted(project: Path, ts: str = "20260706-160000") -> tuple[Path, str]:
    """成功の記録と、記録どおりの場所の議事録を持つ会議を作る（#568 AC-1）。"""
    rel = "1_Communication/Minutes/20260706_1600_定例.md"
    (project / rel).parent.mkdir(parents=True, exist_ok=True)
    (project / rel).write_text("# 定例\n", encoding="utf-8")
    _sidecar(_session(project, ts, "[onsite] 議論しました。\n"), rel)
    return project / rel, rel


def test_list_recordings_keeps_minuted_after_minutes_renamed(tmp_path: Path) -> None:
    """#568 AC-1 / AC-2: 成功の記録がある会議は、議事録を手で別名に変えても未議事録に戻らない。"""
    path, rel = _minuted(tmp_path)
    assert _run_recordings_json(tmp_path)[0]["minutes_rel"] == rel

    path.rename(path.with_name("20260706_1600_定例_改.md"))

    assert _run_recordings_json(tmp_path)[0]["minutes_rel"] == rel  # 記録の値のまま返す


def test_list_recordings_keeps_minuted_after_minutes_deleted(tmp_path: Path) -> None:
    """#568 AC-3: 成功の記録がある会議は、議事録を消しても未議事録に戻らない。"""
    path, rel = _minuted(tmp_path)
    path.unlink()

    assert _run_recordings_json(tmp_path)[0]["minutes_rel"] == rel


def test_list_recordings_unminuted_without_a_success_record(tmp_path: Path) -> None:
    """#568 AC-5 / AC-6: 成功の記録が無い会議だけが未議事録。失敗が後から足された成功は議事録あり。"""
    _session(tmp_path, "20260706-100000", "[onsite] 記録が無い会議。\n")
    failed = _session(tmp_path, "20260706-110000", "[onsite] 失敗した会議。\n")
    (failed / ".post-meeting-result.json").write_text(
        json.dumps({"error_kind": "post_meeting_minutes_failed", "error_message": "boom"}), encoding="utf-8"
    )
    broken = _session(tmp_path, "20260706-120000", "[onsite] 記録が壊れた会議。\n")
    (broken / ".post-meeting-result.json").write_text("{not json", encoding="utf-8")
    both = _session(tmp_path, "20260706-130000", "[onsite] 成功のあと失敗した会議。\n")
    (both / ".post-meeting-result.json").write_text(
        json.dumps(
            {
                "minutes_rel": "1_Communication/Minutes/20260706_1300_定例.md",
                "summary_text": "要約",
                "error_kind": "post_meeting_minutes_failed",
                "error_message": "boom",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    by_ts = {r["session_ts"]: r["minutes_rel"] for r in _run_recordings_json(tmp_path)}

    assert by_ts == {
        "20260706-100000": None,
        "20260706-110000": None,
        "20260706-120000": None,
        "20260706-130000": "1_Communication/Minutes/20260706_1300_定例.md",
    }


def test_list_recordings_skips_empty_transcript(tmp_path: Path) -> None:
    _session(tmp_path, "20260705-090000", "   \n")  # 空 transcript = 録音として扱わない

    assert _run_recordings_json(tmp_path) == []


def test_list_recordings_empty_project(tmp_path: Path) -> None:
    """`.doggies/sessions/` が無くてもクラッシュせず空リストを返す。"""
    assert _run_recordings_json(tmp_path) == []


def test_list_recordings_cp932_console_still_emits_utf8_bytes(tmp_path: Path) -> None:
    """AC-3: cp932 端末でも一覧は UTF-8 バイトで出る（cp932 バイトでは**ない**）。 # [LOGIC]

    preview には会議の日本語がそのまま乗る。日本語は cp932 でも encode **できてしまう**ので、
    生 print のままだと例外は出ず、desktop 側だけが ``invalid utf-8`` で読めなくなる
    （#1996 mode b。「未議事録の記録」の上にエラーが出る症状）。
    """
    from doggies.commands.shepherd.recordings import run_list_recordings

    from tests.commands.conftest import cp932_console

    _session(tmp_path, "20260709-101500", "[onsite] 議論しました。\n")

    with cp932_console() as (out_raw, _):
        run_list_recordings(str(tmp_path), json_output=True)

    raw = out_raw.getvalue()
    envelope = json.loads(raw.decode("utf-8"))
    assert envelope["event"] == "recordings_listed"
    assert "議論しました" in envelope["payload"]["recordings"][0]["preview"]
    assert "議論しました".encode("cp932") not in raw


def test_regenerate_minutes_missing_transcript_emits_failure(tmp_path: Path) -> None:
    # `--json` の wire は claim_jsonl_stdout が生 fd を掴むため CliRunner では捕捉できない。
    # 失敗経路は run_regenerate_minutes に StringIO を渡して直接検証する（LLM 非依存）。
    wire = io.StringIO()
    code = run_regenerate_minutes(str(tmp_path), session_ts="20990101-000000", wire_out=wire)
    assert code == 1
    envelope = json.loads(wire.getvalue().strip().splitlines()[-1])
    assert envelope["event"] == "post_meeting_failed"
    assert envelope["level"] == "error"
    assert "transcript" in envelope["payload"]["error"]


# ---- 音声のみセッション（#1294）--------------------------------------------


# 既定を audio.m4a にしてあるのは意図的: #1557 で ingest の受理形式は .wav に絞ったが、
# それ以前に取り込まれた旧形式のセッションも ``audio.*`` の glob で列挙され続ける必要がある。
def _audio_session(project: Path, ts: str, audio_name: str = "audio.m4a") -> Path:
    session_dir = project / ".doggies" / "sessions" / ts
    session_dir.mkdir(parents=True, exist_ok=True)
    (session_dir / audio_name).write_bytes(b"\x00fake-audio")
    return session_dir


def test_list_recordings_includes_audio_only_session(tmp_path: Path) -> None:
    """transcript が無くても audio.* があれば録音として列挙する（音声からの転写で議事録化できるため）。

    #1557 以前に取り込まれた旧形式（.m4a）のセッションも列挙対象から外れないことを含む。
    """
    _audio_session(tmp_path, "20260702-100000")

    recordings = _run_recordings_json(tmp_path)

    assert len(recordings) == 1
    rec = recordings[0]
    assert rec["session_ts"] == "20260702-100000"
    assert rec["audio_file"] == "audio.m4a"
    assert rec["transcript_bytes"] == 0
    assert rec["preview"] == ""
    assert rec["minutes_rel"] is None


def test_list_recordings_transcript_session_reports_audio_file(tmp_path: Path) -> None:
    """live 録音（transcript + audio.wav）は audio_file も併せて返す。"""
    session_dir = _session(tmp_path, "20260703-090000", "[onsite] 発言。\n")
    (session_dir / "audio.wav").write_bytes(b"\x00")

    recordings = _run_recordings_json(tmp_path)

    assert recordings[0]["audio_file"] == "audio.wav"
    assert recordings[0]["preview"].startswith("[onsite]")


def test_regenerate_minutes_audio_only_passes_gate(tmp_path: Path, monkeypatch) -> None:
    """音声のみのセッションは入口ゲートを通り、confined の post-meeting へ到達する（#1294 / #3352）。"""
    _audio_session(tmp_path, "20260702-100000")
    called: dict = {}

    async def fake_confined(config, **kwargs):
        called["session_ts"] = config.session_ts

    monkeypatch.setattr("doggies.commands.shepherd.post_meeting._run_post_meeting_confined", fake_confined)

    code = run_regenerate_minutes(str(tmp_path), session_ts="20260702-100000", wire_out=io.StringIO())

    assert code == 0
    assert called["session_ts"] == "20260702-100000"


def _regenerate_with_child(tmp_path: Path, monkeypatch, *, rc: int) -> dict:
    """confined 子を偽装して作り直しを回し、親の RunLog と子に渡した argv を返す（#2552 / #3352）。

    議事録 turn の費用は子の RunLog に残る（会議直後と同じ形）。親には子の run_id が残り、そこから辿れる。
    """
    from doggies.commands.shepherd.post_meeting_child import write_minutes_run_id
    from doggies.paths import SESSIONS_DIR

    session_dir = _session(tmp_path, "20260702-100000", "[onsite] 発言。\n")
    minutes = tmp_path / "1_Communication" / "Minutes" / "20260702_議事録.md"
    seen: dict = {}

    def fake_run_confined(argv, *, project_dir, backend_name, hydrate_globs):
        seen["argv"] = argv
        seen["backend"] = backend_name
        assert project_dir == tmp_path.resolve()
        child_dir = project_dir / SESSIONS_DIR / "20260702-100000"
        write_minutes_run_id(child_dir, "child-run")
        if rc == 0:
            minutes.parent.mkdir(parents=True, exist_ok=True)
            minutes.write_text("# 議事録", encoding="utf-8")
            (child_dir / ".post-meeting-result.json").write_text(
                json.dumps({"minutes_rel": "1_Communication/Minutes/20260702_議事録.md", "summary_text": "要約"}),
                encoding="utf-8",
            )
        else:
            (child_dir / ".post-meeting-result.json").write_text(
                json.dumps({"error_kind": "post_meeting_minutes_failed", "error_message": "boom"}), encoding="utf-8"
            )
        return rc

    monkeypatch.setattr("doggies.services.confinement.run_confined", fake_run_confined)
    monkeypatch.setattr("doggies.commands.shepherd.post_meeting.install_user_skills", lambda *a, **k: None)

    wire = io.StringIO()
    code = run_regenerate_minutes(str(tmp_path), session_ts="20260702-100000", backend_name="codex", wire_out=wire)
    runlog_dir = next((project_logs(tmp_path) / "shepherd").iterdir())
    events = [json.loads(ln) for ln in (runlog_dir / "events.jsonl").read_text(encoding="utf-8").splitlines() if ln]
    return {
        "code": code,
        "seen": seen,
        "wire": _envelopes(wire),
        "session_dir": session_dir,
        "summary": json.loads((runlog_dir / "summary.json").read_text(encoding="utf-8")),
        "events": events,
    }


def test_regenerate_minutes_runs_in_confined_child(tmp_path: Path, monkeypatch) -> None:
    """AC-1: 作り直しは議事録生成を confined 子（``shepherd post-meeting-minutes``）で回す（#3352）。"""
    run = _regenerate_with_child(tmp_path, monkeypatch, rc=0)

    assert run["code"] == 0
    assert run["seen"]["argv"][:2] == ["shepherd", "post-meeting-minutes"]
    assert [e["event"] for e in run["wire"] if e["event"] in ("post_meeting_started", "minutes_written")] == [
        "post_meeting_started",
        "minutes_written",
    ]
    assert run["summary"]["status"] == "completed"
    # 議事録済みの印は子が書く sidecar（list-recordings の「未議事録」から外れる）
    assert _run_recordings_json(tmp_path)[0]["minutes_rel"] == "1_Communication/Minutes/20260702_議事録.md"


def test_regenerate_minutes_takes_an_unrecorded_session_off_the_list(tmp_path: Path, monkeypatch) -> None:
    """#568 AC-8: 記録の無い会議は未議事録で、作り直しが成功すると議事録ありになる。"""
    _session(tmp_path, "20260702-100000", "[onsite] 発言。\n")
    assert _run_recordings_json(tmp_path)[0]["minutes_rel"] is None

    run = _regenerate_with_child(tmp_path, monkeypatch, rc=0)

    assert run["code"] == 0
    assert _run_recordings_json(tmp_path)[0]["minutes_rel"] == "1_Communication/Minutes/20260702_議事録.md"


def test_regenerate_minutes_links_child_run(tmp_path: Path, monkeypatch) -> None:
    """費用は子の RunLog に残り、親の RunLog から子の run を辿れる（#2552 / #2985 / #3352）。"""
    run = _regenerate_with_child(tmp_path, monkeypatch, rc=0)

    links = [e for e in run["events"] if e["event"] == "post_meeting_minutes_child"]
    assert [(e["payload"]["child_run_id"], e["payload"]["exit_code"]) for e in links] == [("child-run", 0)]


def test_failed_regenerate_links_child_run(tmp_path: Path, monkeypatch) -> None:
    """議事録生成が失敗した作り直しも failed で閉じ、子の run を辿れる（#2552 / #3352）。"""
    run = _regenerate_with_child(tmp_path, monkeypatch, rc=1)

    assert run["summary"]["status"] == "failed"
    assert any(e["event"] == "post_meeting_failed" and "boom" in e["payload"]["error"] for e in run["wire"])
    links = [e for e in run["events"] if e["event"] == "post_meeting_minutes_child"]
    assert [(e["payload"]["child_run_id"], e["payload"]["exit_code"]) for e in links] == [("child-run", 1)]


# ---- backend の解決（#2563）---------------------------------------


@pytest.fixture
def home(tmp_path: Path, monkeypatch) -> Path:
    h = tmp_path / "home"
    (user_config_dir(h)).mkdir(parents=True)
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: h))
    return h


def _project_backend(project: Path, backend: str) -> None:
    path = project / ".doggies" / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"llm": {"backend": backend}}), encoding="utf-8")


def _capture(monkeypatch, name: str) -> dict:
    """``recordings.{name}`` を差し替え、CLI が渡した backend と由来層を拾う。"""
    from doggies.services.llm import factory

    seen: dict = {}

    def fake(*args, backend_name: str, **kwargs) -> int:
        seen.update(backend=backend_name, source=factory.backend_source())
        return 0

    monkeypatch.setattr(f"doggies.commands.shepherd.recordings.{name}", fake)
    return seen


@pytest.mark.parametrize(
    ("setting", "flag", "expected"),
    [
        ("codex", [], ("codex", "project")),
        ("codex", ["--backend", "claude"], ("claude", "flag")),
        (None, [], ("claude", "default")),
    ],
)
def test_regenerate_minutes_resolves_backend_from_settings(
    home, tmp_path: Path, monkeypatch, setting, flag, expected
) -> None:
    """AC-2 / AC-3: desktop と同じく ``--backend`` なしで呼ぶと設定カスケードで決まる。"""
    if setting is not None:
        _project_backend(tmp_path, setting)
    seen = _capture(monkeypatch, "run_regenerate_minutes")

    result = CliRunner().invoke(
        cli, ["shepherd", "regenerate-minutes", "--json", "--session-ts", "20260702-100000", *flag, "--", str(tmp_path)]
    )

    assert result.exit_code == 0, result.output
    assert (seen["backend"], seen["source"]) == expected


def test_ingest_resolves_backend_from_settings(home, tmp_path: Path, monkeypatch) -> None:
    """AC-4: ingest も設定カスケードで決める。"""
    _project_backend(tmp_path, "codex")
    seen = _capture(monkeypatch, "run_ingest")

    result = CliRunner().invoke(cli, ["shepherd", "ingest", "--dir", str(tmp_path), "--", "会議録.txt"])

    assert result.exit_code == 0, result.output
    assert (seen["backend"], seen["source"]) == ("codex", "project")


def test_ingest_scan_resolves_backend_from_settings(home, tmp_path: Path, monkeypatch) -> None:
    _project_backend(tmp_path, "codex")
    seen = _capture(monkeypatch, "run_ingest_scan")

    result = CliRunner().invoke(cli, ["shepherd", "ingest", "--scan", "--dir", str(tmp_path)])

    assert result.exit_code == 0, result.output
    assert (seen["backend"], seen["source"]) == ("codex", "project")


def test_regenerate_minutes_runs_minutes_with_resolved_backend(tmp_path: Path, monkeypatch) -> None:
    """AC-1 / AC-5: 決めた backend が議事録の処理と親の RunLog まで届く。"""
    _audio_session(tmp_path, "20260702-100000")
    called: dict = {}

    async def fake_confined(config, **kwargs):
        called["backend"] = kwargs.get("backend_name")

    monkeypatch.setattr("doggies.commands.shepherd.post_meeting._run_post_meeting_confined", fake_confined)

    code = run_regenerate_minutes(
        str(tmp_path), session_ts="20260702-100000", backend_name="codex", wire_out=io.StringIO()
    )

    assert code == 0
    assert called["backend"] == "codex"
    runlog_dir = next((project_logs(tmp_path) / "shepherd").iterdir())
    assert json.loads((runlog_dir / "summary.json").read_text(encoding="utf-8"))["backend"] == "codex"


# ---- ingest（#1294）-----------------------------------------------


def _envelopes(wire: io.StringIO) -> list[dict]:
    return [json.loads(ln) for ln in wire.getvalue().strip().splitlines() if ln]


def _import(project: Path, file: Path) -> tuple[int, list[dict]]:
    wire = io.StringIO()
    code = run_ingest(str(project), file=str(file), wire_out=wire)
    return code, _envelopes(wire)


def _sessions(project: Path) -> list[Path]:
    root = project / ".doggies" / "sessions"
    return sorted(root.iterdir()) if root.is_dir() else []


def test_ingest_accepts_file_outside_project(tmp_path: Path, monkeypatch) -> None:
    """ファイルはセッションへコピーされるため、プロジェクト外（例: ~/Downloads）のパスも取り込める。"""
    project = tmp_path / "proj"
    project.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("外の文字起こし\n", encoding="utf-8")

    monkeypatch.setattr("doggies.commands.shepherd.recordings.run_regenerate_minutes", lambda *a, **k: 0)

    code, _ = _import(project, outside)

    assert code == 0
    sessions = _sessions(project)
    assert len(sessions) == 1
    assert (sessions[0] / "transcript.txt").read_text(encoding="utf-8") == "外の文字起こし\n"


def test_ingest_rejects_missing_empty_and_unsupported(tmp_path: Path) -> None:
    empty = tmp_path / "empty.txt"
    empty.write_text("   \n", encoding="utf-8")
    unsupported = tmp_path / "notes.docx"
    unsupported.write_bytes(b"PK")

    for target, needle in [
        (tmp_path / "missing.txt", "見つかりません"),
        (empty, "空です"),
        (unsupported, "対応していない拡張子"),
    ]:
        code, envelopes = _import(tmp_path, target)
        assert code == 1, target
        assert needle in envelopes[-1]["payload"]["error"], target
    assert _sessions(tmp_path) == []


def test_ingest_text_creates_session_and_delegates(tmp_path: Path, monkeypatch) -> None:
    """テキストは transcript.txt として mtime 由来の session_ts に取り込み、regenerate へ委譲する。"""
    src = tmp_path / "1_Communication" / "他社文字起こし.txt"
    src.parent.mkdir(parents=True)
    src.write_text("田中: 来期の予算について話しましょう。\n", encoding="utf-8")
    mtime = datetime(2026, 7, 1, 9, 30, 0).timestamp()
    os.utime(src, (mtime, mtime))

    delegated: dict = {}

    def fake_regenerate(project_dir, *, session_ts, backend_name="claude", wire_out=None, **kwargs):
        delegated["session_ts"] = session_ts
        return 0

    monkeypatch.setattr("doggies.commands.shepherd.recordings.run_regenerate_minutes", fake_regenerate)

    code, _ = _import(tmp_path, src)

    assert code == 0
    assert delegated["session_ts"] == "20260701-093000"
    dest = tmp_path / ".doggies" / "sessions" / "20260701-093000" / "transcript.txt"
    assert dest.read_text(encoding="utf-8") == src.read_text(encoding="utf-8")


def test_ingest_audio_keeps_extension(tmp_path: Path, monkeypatch) -> None:
    """音声は転写器のフォーマット判定を壊さないよう元拡張子のまま audio.{ext} で取り込む。"""
    # 転写の実行環境ありを固定する（実バイナリの有無にテストを依存させない）。
    monkeypatch.setattr("doggies.services.file_transcription.unavailable_reason", lambda: None)
    src = tmp_path / "recording.wav"
    with wave.open(str(src), "wb") as out:
        out.setparams((1, 2, 16_000, 0, "NONE", "not compressed"))
        out.writeframes(bytes(8))
    mtime = datetime(2026, 7, 2, 14, 0, 0).timestamp()
    os.utime(src, (mtime, mtime))

    monkeypatch.setattr("doggies.commands.shepherd.recordings.run_regenerate_minutes", lambda *a, **k: 0)

    code, _ = _import(tmp_path, src)

    assert code == 0
    dest = tmp_path / ".doggies" / "sessions" / "20260702-140000" / "audio.wav"
    assert dest.read_bytes() == src.read_bytes()


def test_ingest_rejects_non_wav_audio(tmp_path: Path) -> None:
    """[LOGIC] AC-5: 音声は .wav のみ受理し、それ以外は対応形式を示して取り込み前に拒否する（#1557）。"""
    src = tmp_path / "meeting.m4a"
    src.write_bytes(b"\x00fake-audio")

    code, envelopes = _import(tmp_path, src)

    assert code == 1
    error = envelopes[-1]["payload"]["error"]
    assert "対応: .wav" in error
    assert ".m4a" not in error.split("対応:")[1]  # 対応形式の列挙に m4a が残っていない
    assert _sessions(tmp_path) == []  # 中途半端なセッションを作らない


def test_ingest_audio_requires_a_transcriber(tmp_path: Path, monkeypatch) -> None:
    """[LOGIC] doggies-speech も whisper-cli も無い環境は、導線を示して取り込み前に拒否する（#1557）。

    転写できないまま取り込むと未議事録セッションが黙って積まれるだけなので前段で弾く。
    """
    monkeypatch.setattr(
        "doggies.services.file_transcription.unavailable_reason",
        lambda: "音声認識バイナリ whisper-cli が見つかりません。\n→ brew install whisper-cpp",
    )
    src = tmp_path / "recording.wav"
    src.write_bytes(b"\x00fake-audio")

    code, envelopes = _import(tmp_path, src)

    assert code == 1
    assert "brew install whisper-cpp" in envelopes[-1]["payload"]["error"]
    assert _sessions(tmp_path) == []


def test_ingest_session_ts_collision_bumps_seconds(tmp_path: Path, monkeypatch) -> None:
    src = tmp_path / "transcript.txt"
    src.write_text("発言\n", encoding="utf-8")
    mtime = datetime(2026, 7, 1, 9, 0, 0).timestamp()
    os.utime(src, (mtime, mtime))
    (tmp_path / ".doggies" / "sessions" / "20260701-090000").mkdir(parents=True)

    delegated: dict = {}

    def fake_regenerate(project_dir, *, session_ts, **kwargs):
        delegated["session_ts"] = session_ts
        return 0

    monkeypatch.setattr("doggies.commands.shepherd.recordings.run_regenerate_minutes", fake_regenerate)

    code, _ = _import(tmp_path, src)

    assert code == 0
    assert delegated["session_ts"] == "20260701-090001"
    assert (tmp_path / ".doggies" / "sessions" / "20260701-090001" / "transcript.txt").is_file()


def test_ingest_cli_surface_missing_file_fails(tmp_path: Path) -> None:
    """`doggies shepherd ingest FILE --dir DIR` の表面（位置引数 + --dir）が繋がっていること。"""
    result = CliRunner().invoke(cli, ["shepherd", "ingest", "--dir", str(tmp_path), "--", "missing.txt"])
    assert result.exit_code == 1


# --- ingest --scan: プロジェクトに置かれた録音の一括取り込み（#1553） ----------


@pytest.fixture
def stub_minutes(monkeypatch):
    """議事録生成（LLM 依存）を成功扱いで遮断する。

    音声の前段検証（`_validate_ingest_source`）は転写の実行環境を要求する（#1557）ので、
    転写手段が揃っている体にする。CI に whisper-cli / doggies-speech が無くても走らせるため。
    """
    monkeypatch.setattr("doggies.services.file_transcription.unavailable_reason", lambda: None)
    monkeypatch.setattr("doggies.commands.shepherd.recordings.run_regenerate_minutes", lambda *a, **k: 0)


def _drop(project: Path, rel: str) -> Path:
    """ユーザがダイアログでプロジェクト内へ置いた録音を模す（モバイル録音は wav。#1539）。"""
    target = project / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.suffix.lower() == ".wav":
        with wave.open(str(target), "wb") as out:
            out.setparams((1, 2, 16_000, 0, "NONE", "not compressed"))
            out.writeframes(bytes(8))
    elif target.suffix.lower() in {".m4a", ".mp3"}:
        target.write_bytes(b"RIFF\x00\x00\x00\x00WAVEfake")
    else:
        target.write_text("発言\n", encoding="utf-8")
    return target


def _scan(project: Path, *, sleep=None, dry_run=False, only=None) -> tuple[int, list[dict]]:
    """settle 判定の待ちを潰して --scan の実体を回し、wire envelope を返す。"""
    from doggies.commands.shepherd.recordings import run_ingest_scan

    wire = io.StringIO()
    code = run_ingest_scan(
        str(project),
        dry_run=dry_run,
        only=only,
        sleep=sleep or (lambda _s: None),
        wire_out=wire,
    )
    return code, _envelopes(wire)


def _summary(envelopes: list[dict]) -> str:
    return envelopes[-1]["payload"]["message"]


def test_scan_finds_recording_anywhere_in_project(tmp_path: Path, stub_minutes) -> None:
    """着地点は固定名フォルダではないので、プロジェクト配下を再帰的に探す。"""
    _drop(tmp_path, "1_Communication/20260803-101500.wav")

    code, envelopes = _scan(tmp_path)

    assert code == 0
    assert _summary(envelopes) == "取り込み 1 件 / 失敗 0 件 / 同期待ち 0 件"
    assert [p.name for p in _sessions(tmp_path)] == ["20260803-101500"]


def test_scan_moves_recording_into_session(tmp_path: Path, stub_minutes) -> None:
    """取り込めた録音は元の場所から消え、セッションの audio.wav になる（コピーではなく移動）。"""
    dropped = _drop(tmp_path, "20260803-101500.wav")

    code, _ = _scan(tmp_path)

    assert code == 0
    assert not dropped.exists()
    assert (tmp_path / ".doggies" / "sessions" / "20260803-101500" / "audio.wav").is_file()


def test_scan_rescan_is_idempotent(tmp_path: Path, stub_minutes) -> None:
    """移動済みなので 2 度目の走査では拾うものが無く、セッションが増えない。"""
    _drop(tmp_path, "20260803-101500.wav")

    _scan(tmp_path)
    code, envelopes = _scan(tmp_path)

    assert code == 0
    assert _summary(envelopes) == "取り込み 0 件 / 失敗 0 件 / 同期待ち 0 件"
    assert len(_sessions(tmp_path)) == 1


def test_scan_ignores_dot_directories(tmp_path: Path, stub_minutes) -> None:
    """`.doggies/sessions/*/audio.wav` は取り込み結果そのもの。拾うと自分の出力を食べ続ける。"""
    session = tmp_path / ".doggies" / "sessions" / "20260801-090000"
    session.mkdir(parents=True)
    (session / "audio.wav").write_bytes(b"RIFF\x00\x00\x00\x00WAVEfake")

    code, envelopes = _scan(tmp_path)

    assert code == 0
    assert _summary(envelopes) == "取り込み 0 件 / 失敗 0 件 / 同期待ち 0 件"
    assert (session / "audio.wav").is_file()  # 触らない


def test_scan_ignores_text_files(tmp_path: Path, stub_minutes) -> None:
    """プロジェクトは charter・議事録・ナレッジの .md で埋まっているので、音声だけを見る。"""
    _drop(tmp_path, "0_KeyContext/charter.md")
    _drop(tmp_path, "1_Communication/Minutes/20260801_定例.md")
    _drop(tmp_path, "20260803-101500.wav")

    code, envelopes = _scan(tmp_path)

    assert code == 0
    assert _summary(envelopes) == "取り込み 1 件 / 失敗 0 件 / 同期待ち 0 件"
    assert (tmp_path / "0_KeyContext" / "charter.md").is_file()
    assert (tmp_path / "1_Communication" / "Minutes" / "20260801_定例.md").is_file()


def test_scan_derives_session_ts_from_filename(tmp_path: Path, stub_minutes) -> None:
    """録音開始時刻を名乗るファイル名を session_ts に使う（同期後の mtime は録音時刻ではない）。"""
    dropped = _drop(tmp_path, "2_Data/20260803-101500.wav")
    synced = datetime(2026, 8, 3, 23, 59, 59).timestamp()
    os.utime(dropped, (synced, synced))

    code, _ = _scan(tmp_path)

    assert code == 0
    assert [p.name for p in _sessions(tmp_path)] == ["20260803-101500"]


def test_scan_falls_back_to_mtime_for_unparsable_name(tmp_path: Path, stub_minutes) -> None:
    """`YYYYMMDD-HHMMSS` として読めない名前は従来どおり mtime 由来にする。"""
    dropped = _drop(tmp_path, "ボイスメモ.wav")
    mtime = datetime(2026, 8, 3, 10, 15, 0).timestamp()
    os.utime(dropped, (mtime, mtime))

    code, _ = _scan(tmp_path)

    assert code == 0
    assert [p.name for p in _sessions(tmp_path)] == ["20260803-101500"]


def test_scan_skips_file_still_syncing(tmp_path: Path, monkeypatch) -> None:
    """サイズが増え続けているファイル（同期途中）は取り込まず、その場に残して次回に回す。"""
    dropped = _drop(tmp_path, "20260803-101500.wav")

    def grow(_seconds: float) -> None:  # 2 回のサイズ測定の間に同期が進む状況
        with dropped.open("ab") as fh:
            fh.write(b"more-audio")

    monkeypatch.setattr(
        "doggies.commands.shepherd.recordings.run_ingest",
        lambda *a, **k: pytest.fail("同期途中のファイルを取り込んではならない"),
    )

    code, envelopes = _scan(tmp_path, sleep=grow)

    assert code == 0
    assert _summary(envelopes) == "取り込み 0 件 / 失敗 0 件 / 同期待ち 1 件"
    assert dropped.is_file()


def test_scan_failed_ingest_leaves_file_in_place(tmp_path: Path, monkeypatch) -> None:
    """検証で弾かれた録音は移動前なのでその場に残り、原因を直せば次回そのまま再試行になる。"""
    monkeypatch.setattr(
        "doggies.services.file_transcription.unavailable_reason",
        lambda: "whisper-cli が見つかりません",
    )
    dropped = _drop(tmp_path, "20260803-101500.wav")

    code, envelopes = _scan(tmp_path)

    assert code == 1
    assert _summary(envelopes) == "取り込み 0 件 / 失敗 1 件 / 同期待ち 0 件"
    assert dropped.is_file()
    assert _sessions(tmp_path) == []


def test_scan_ingests_recordings_in_recording_order(tmp_path: Path, monkeypatch) -> None:
    """複数の録音は名前昇順（＝録音時刻順）に取り込む。置かれた階層が違っても揃える。"""
    monkeypatch.setattr("doggies.services.file_transcription.unavailable_reason", lambda: None)
    _drop(tmp_path, "1_Communication/20260803-140000.wav")
    _drop(tmp_path, "20260803-101500.wav")

    order: list[str] = []

    def fake_regenerate(project_dir, *, session_ts, **kwargs):
        order.append(session_ts)
        return 0

    monkeypatch.setattr("doggies.commands.shepherd.recordings.run_regenerate_minutes", fake_regenerate)

    code, _ = _scan(tmp_path)

    assert code == 0
    assert order == ["20260803-101500", "20260803-140000"]


def test_scan_missing_project_dir_fails(tmp_path: Path) -> None:
    """プロジェクトが無ければ、議事録失敗ではなく汎用 error として返す。"""
    code, envelopes = _scan(tmp_path / "no-such-project")

    assert code == 1
    assert envelopes[-1]["event"] == "error"
    assert "見つかりません" in envelopes[-1]["payload"]["message"]


def test_scan_cli_surface(tmp_path: Path) -> None:
    """`doggies shepherd ingest --scan --dir DIR` の表面が繋がっていること。"""
    result = CliRunner().invoke(cli, ["shepherd", "ingest", "--scan", "--dir", str(tmp_path / "no-such-project")])
    assert result.exit_code == 1


def test_ingest_requires_exactly_one_of_file_and_scan(tmp_path: Path) -> None:
    """FILE と --scan は排他。両方でも両方無しでも UsageError で弾く。"""
    both = CliRunner().invoke(cli, ["shepherd", "ingest", "--scan", "--dir", str(tmp_path), "--", "a.wav"])
    neither = CliRunner().invoke(cli, ["shepherd", "ingest", "--dir", str(tmp_path)])

    assert both.exit_code == 2, both.output
    assert neither.exit_code == 2, neither.output
    assert "同時に指定できません" in both.output
    assert "--scan を付けて" in neither.output


def test_scan_dry_run_lists_candidates_without_touching_anything(tmp_path: Path, stub_minutes) -> None:
    """候補提示だけの相。セッションを作らず、録音も元の場所から動かさない。"""
    a = _drop(tmp_path, "1_Communication/20260803-101500.wav")
    b = _drop(tmp_path, "2_Data/20260803-140000.wav")

    code, envelopes = _scan(tmp_path, dry_run=True)

    assert code == 0
    candidates = [e["payload"] for e in envelopes if e["event"] == "ingest_candidate"]
    assert [c["path"] for c in candidates] == ["1_Communication/20260803-101500.wav", "2_Data/20260803-140000.wav"]
    assert all(c["size_bytes"] > 0 for c in candidates)
    assert _summary(envelopes) == "候補 2 件 / 同期待ち 0 件（dry-run）"
    assert a.is_file() and b.is_file()
    assert _sessions(tmp_path) == []


def test_scan_only_restricts_to_selected_candidates(tmp_path: Path, stub_minutes) -> None:
    """UI で選ばれた候補だけを取り込み、選ばれなかったものは元の場所に残す。"""
    chosen = _drop(tmp_path, "1_Communication/20260803-101500.wav")
    untouched = _drop(tmp_path, "2_Data/20260803-140000.wav")

    code, envelopes = _scan(tmp_path, only=("1_Communication/20260803-101500.wav",))

    assert code == 0
    assert _summary(envelopes) == "取り込み 1 件 / 失敗 0 件 / 同期待ち 0 件"
    assert not chosen.exists()
    assert untouched.is_file()
    assert [p.name for p in _sessions(tmp_path)] == ["20260803-101500"]


def test_scan_only_matches_nfd_japanese_path(tmp_path: Path, stub_minutes) -> None:
    """候補提示は NFC で返すので、その文字列をそのまま --only に渡し返せば照合できる。"""
    import unicodedata

    _drop(tmp_path, unicodedata.normalize("NFD", "1_Communication/議事録メモ.wav"))

    _, listed = _scan(tmp_path, dry_run=True)
    offered = [e["payload"]["path"] for e in listed if e["event"] == "ingest_candidate"]
    assert offered == ["1_Communication/議事録メモ.wav"]

    code, envelopes = _scan(tmp_path, only=tuple(offered))

    assert code == 0
    assert _summary(envelopes) == "取り込み 1 件 / 失敗 0 件 / 同期待ち 0 件"


def test_scan_only_with_unknown_path_ingests_nothing(tmp_path: Path, stub_minutes) -> None:
    """存在しない選択が渡っても、他の候補を巻き込んで取り込まない。"""
    kept = _drop(tmp_path, "20260803-101500.wav")

    code, envelopes = _scan(tmp_path, only=("no/such/file.wav",))

    assert code == 0
    assert _summary(envelopes) == "取り込み 0 件 / 失敗 0 件 / 同期待ち 0 件"
    assert kept.is_file()


def test_dry_run_and_only_require_scan(tmp_path: Path) -> None:
    """--dry-run / --only は --scan 専用。単体取り込みに付けたら UsageError で弾く。"""
    for args in (["--dry-run"], ["--only", "a.wav"]):
        result = CliRunner().invoke(cli, ["shepherd", "ingest", "--dir", str(tmp_path), *args, "--", "a.wav"])
        assert result.exit_code == 2, result.output
        assert "--scan と併せて" in result.output


# ---------------------------------------------------------------------------
# list-recordings の処理中（busy）: #2893 のロックを一瞬取って返す（#2931）
# ---------------------------------------------------------------------------

from tests.commands.test_shepherd_session_guard import _held_by_someone, _start_holder  # noqa: E402

from doggies.commands import session_lock  # noqa: E402


def _lock_dir(project: Path, ts: str) -> Path:
    """会議のロックの置き場。製品と同じ決まり（``session_lock._lock_place``）で求める（#576）。

    macOS・Linux はプロジェクト内（``.doggies/shepherd/session-locks``）、Windows は端末内の領域（#201）。
    """
    place = session_lock._lock_place(project, "shepherd", f"{ts}.lock")
    if place.project_fd is not None:
        os.close(place.project_fd)
    return place.root / place.reldir


def test_list_recordings_marks_a_held_session_busy_and_leaves_the_holder_alone(tmp_path: Path) -> None:
    held_ts, free_ts = "20261101-100000", "20261101-090000"
    _session(tmp_path, held_ts, "[onsite] 処理中の会議。\n")
    _session(tmp_path, free_ts, "[onsite] 空いている会議。\n")
    holder = _start_holder(tmp_path, held_ts)
    try:
        by_ts = {r["session_ts"]: r for r in _run_recordings_json(tmp_path)}
        # AC-2: 確かめただけで、持ち主のロックは奪われていない
        assert _held_by_someone(tmp_path, held_ts)
    finally:
        holder.kill()
        holder.wait()

    assert by_ts[held_ts]["busy"] is True and by_ts[held_ts]["busy_error"] is None
    assert by_ts[free_ts]["busy"] is False and by_ts[free_ts]["busy_error"] is None


def test_list_recordings_does_not_probe_minuted_sessions(tmp_path: Path) -> None:
    (tmp_path / "1_Communication" / "Minutes").mkdir(parents=True)
    (tmp_path / "1_Communication" / "Minutes" / "20261101_定例.md").write_text("# 定例\n", encoding="utf-8")
    minuted = _session(tmp_path, "20261101-100000", "[onsite] 済み。\n")
    _sidecar(minuted, "1_Communication/Minutes/20261101_定例.md")
    _session(tmp_path, "20261101-090000", "[onsite] 未。\n")

    by_ts = {r["session_ts"]: r for r in _run_recordings_json(tmp_path)}

    assert by_ts["20261101-100000"]["busy"] is False
    # 議事録済みは確かめない＝一覧のたびに過去セッションのロックファイルを増やさない
    assert not (_lock_dir(tmp_path, "20261101-100000") / "20261101-100000.lock").exists()
    assert (_lock_dir(tmp_path, "20261101-090000") / "20261101-090000.lock").exists()


def test_list_recordings_reports_an_unverifiable_lock_with_its_cause(tmp_path: Path) -> None:
    _session(tmp_path, "20261101-100000", "[onsite] 置き場が壊れている。\n")
    # ロックの置き場を作れない状態（置き場の親をファイルにする）
    blocked = _lock_dir(tmp_path, "20261101-100000").parent
    blocked.parent.mkdir(parents=True, exist_ok=True)
    blocked.write_text("not a directory", encoding="utf-8")

    result = CliRunner().invoke(cli, ["shepherd", "list-recordings", "--json", "--", str(tmp_path)])

    assert result.exit_code == 0, result.output
    (rec,) = json.loads(result.stdout.strip().splitlines()[-1])["payload"]["recordings"]
    assert rec["busy"] is None
    assert isinstance(rec["busy_error"], str) and rec["busy_error"]
    # RunLog は開かない（一覧系は一度きりの envelope のまま）。理由は stderr に 1 行（desktop 経由なら applog）
    assert not (project_logs(tmp_path)).exists()
    assert f"セッション 20261101-100000 の処理中を確かめられません（{rec['busy_error']}）" in result.stderr


def test_list_recordings_text_output_shows_busy(tmp_path: Path) -> None:
    ts = "20261101-100000"
    _session(tmp_path, ts, "[onsite] 処理中。\n")
    holder = _start_holder(tmp_path, ts)
    try:
        result = CliRunner().invoke(cli, ["shepherd", "list-recordings", "--", str(tmp_path)])
    finally:
        holder.kill()
        holder.wait()
    assert result.exit_code == 0, result.output
    assert f"{ts}  [処理中]" in result.output


def _moved_minutes(project: Path) -> tuple[Path, bytes]:
    """議事録済みの会議の議事録を、記録を書き換えずに ``202610/`` へ移す（#3223）。"""
    month = project / "1_Communication" / "Minutes" / "202610"
    month.mkdir(parents=True)
    (month / "20261020_1000_定例.md").write_text("# 定例\n", encoding="utf-8")
    session = _session(project, "20261020-100000", "[onsite] 議論しました。\n")
    _sidecar(session, "1_Communication/Minutes/20261020_1000_定例.md")
    sidecar = session / ".post-meeting-result.json"
    return sidecar, sidecar.read_bytes()


def test_list_recordings_keeps_minutes_moved_to_a_subfolder_minuted(tmp_path: Path) -> None:
    """#568 AC-4: 月別フォルダへ移した議事録は、探し直さずに記録の値のまま議事録ありで返し、記録は書き換えない。"""
    sidecar, before = _moved_minutes(tmp_path)

    result = CliRunner().invoke(cli, ["shepherd", "list-recordings", "--json", "--", str(tmp_path)])

    assert result.exit_code == 0, result.output
    recordings = json.loads(result.stdout.strip().splitlines()[-1])["payload"]["recordings"]
    assert recordings[0]["minutes_rel"] == "1_Communication/Minutes/20261020_1000_定例.md"
    assert "選べません" not in result.stderr
    assert sidecar.read_bytes() == before


def test_list_recordings_same_named_minutes_stay_minuted_without_stderr(tmp_path: Path) -> None:
    """#568 AC-4: 同名の議事録が 2 か所にあっても議事録ありのまま。候補を選べない旨の行は出さない。"""
    sidecar, before = _moved_minutes(tmp_path)
    other = tmp_path / "1_Communication" / "Minutes" / "2026" / "202610"
    other.mkdir(parents=True)
    (other / "20261020_1000_定例.md").write_text("# 定例（写し）\n", encoding="utf-8")

    result = CliRunner().invoke(cli, ["shepherd", "list-recordings", "--json", "--", str(tmp_path)])

    assert result.exit_code == 0, result.output
    recordings = json.loads(result.stdout.strip().splitlines()[-1])["payload"]["recordings"]
    assert recordings[0]["minutes_rel"] == "1_Communication/Minutes/20261020_1000_定例.md"
    assert "選べません" not in result.stderr
    assert sidecar.read_bytes() == before


def test_read_minutes_sidecar_reports_lookup_outcome(tmp_path: Path) -> None:
    """AC-6 (#3223): どこにも無ければ missing、1 件なら moved を呼び出し元へ返す。"""
    from doggies.commands.shepherd.post_meeting import _read_minutes_sidecar

    session = _session(tmp_path, "20261020-100000", "x\n")
    _sidecar(session, "1_Communication/Minutes/20261020_1000_定例.md")
    gone = _read_minutes_sidecar(session, tmp_path)
    assert (gone.minutes_path, gone.minutes_lookup, gone.minutes_candidates) == (None, "missing", ())
    month = tmp_path / "1_Communication" / "Minutes" / "202610"
    month.mkdir(parents=True)
    (month / "20261020_1000_定例.md").write_text("# 定例\n", encoding="utf-8")
    moved = _read_minutes_sidecar(session, tmp_path)
    assert moved.minutes_lookup == "moved"
    assert moved.minutes_candidates == ("1_Communication/Minutes/202610/20261020_1000_定例.md",)
