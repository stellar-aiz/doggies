"""録音の取り込み・一覧・再議事録化（#1105 / #1294 / #1553）。

エラー等で議事録化できなかった録音を、desktop 左レール / CLI から選び直して post-meeting を
やり直すためのリカバリ経路。ライブ会議ループ（``listen.py``）とは別の関心事なので分離する。

- ``active``: 今この端末で録音中の会議を返す（Issue #306）。画面を失った desktop が録音を見つけ直して止めるための
  読み取り経路。会議後処理・作り直し・取り込み・異常終了の残骸は録音中に数えない
- ``list-recordings``: 各 session の transcript / 音声の有無と ``.post-meeting-result.json`` sidecar
  （+ 指す ``.md`` 実在）から議事録化ステータスを判定し、``recordings_listed`` を 1 度だけ出す
- ``regenerate-minutes``: 保存済み transcript / 音声から post-meeting だけを再実行する。listen の post
  フェーズと同じ ``_run_post_meeting_confined`` を ``interactive=False`` + ``wire_out`` で流用するので、
  議事録生成の LLM は檻の中の子で回り、desktop は listen と同じ wire をそのまま受ける（#3352）
- ``ingest``: 外部サービス由来の文字起こしテキスト / 音声ファイルを録音セッションとして
  取り込み、そのまま ``regenerate-minutes`` 相当を走らせる（#1294）。ファイルはセッションへ
  コピーされるためプロジェクト外にあってもよい。取り込み後の失敗は通常の未議事録録音として
  左レールから再試行できる
- ``post-meeting-extras``: 議事録が済んだ会議に、追加の成果物（PDF 版・会議の図解）だけを後から作る
  （#2544）。desktop が会議の終わりの選択の結果で起動する。``--list`` で項目と desktop の初期値を返す
- ``ingest --scan``: 単体取り込みの一括版。プロジェクトに置かれた録音を再帰的に見つけて順に
  取り込む（#1553）。モバイル録音アプリ（#1539）の wav をユーザがダイアログでプロジェクト内へ
  置く運用を受ける。**ユーザが置いたファイルを移動するのはこのモードだけ**（FILE 指定の単体
  取り込みはコピーで、元ファイルを残す）。2 つ目の inbound source（ADR の V2 Graph API 経路等）が
  来たら ``handoff.py`` として切り出す

doggies 内部の重い依存（adapters→audio 等）はコマンド起動時にだけ要るので、モジュールトップでは
``click`` + stdlib のみ import し、実体は各関数内で遅延 import する（cli.py の lazy-import 方針を保ち、
``doggies`` 全コマンドの起動に audio スタックを載せない）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

import click

from doggies.commands.console_encoding import MARK_WARN
from doggies.domain.common.ports import EffortLevel, set_effort_hint

if TYPE_CHECKING:
    from datetime import datetime
    from pathlib import Path

# 未議事録の record 一覧で desktop に返す transcript プレビューの上限（先頭 N 文字）。
# 中央ペインの「どの会議か」把握に足る程度に留め、envelope 肥大を防ぐ（全文は transcript.txt が正）。
_RECORDING_PREVIEW_CHARS = 800


def _set_effort(_ctx: click.Context, _param: click.Parameter, value: str | None) -> None:
    set_effort_hint(cast(EffortLevel | None, value))


_EFFORT_OPTION = click.option(
    "--effort",
    type=click.Choice(["low", "medium", "high"]),
    default=None,
    expose_value=False,
    callback=_set_effort,
    help="この実行のLLM推論量。省略時はstage宣言またはprovider既定。",
)

#: ``cli._BACKEND_OPTION`` と同じ宣言（#2037）。``default=None`` で「未指定」を残し、設定カスケードで
#: 決める（#2563）。``cli.py`` がこの module を import するので、option は ``_EFFORT_OPTION`` と同じく
#: ここで持つ。
_BACKEND_OPTION = click.option(
    "--backend",
    "backend_name",
    type=click.Choice(["claude", "codex"]),
    default=None,
    help="LLM backend。省略時は設定カスケード（project > org > user > claude）で決める。",
)


def _resolve_backend(backend_name: str | None, project_dir: str, *, stages: tuple[str, ...]) -> str:
    """CLI 境界で backend を決める（``cli._resolve_backend`` に委ねる。#2563）。

    ``stages`` には確実に回る stage だけを渡し、決まった backend で回せなければ 1 工程も走らせずに
    落とす（``--scan --dry-run`` は LLM を回さないので渡さない）。
    """
    from doggies.cli import _resolve_backend as resolve_cli_backend

    return resolve_cli_backend(backend_name, project_dir, stages=stages)


def _minutes_stages() -> tuple[str, ...]:
    from doggies.commands.shepherd.stages import SHEPHERD_POST_MEETING

    return (SHEPHERD_POST_MEETING.name,)


# ingest が受け付ける拡張子（#1294）。テキストは transcript.txt へ、音声は
# audio.{元拡張子} へ配置する。音声の拡張子を偽装しないのは、転写器がフォーマットを
# 拡張子から判定するため。
#
# 音声は .wav のみ（#1557）。doggies-speech も Qwen3-ASR（16 bit の WAV。#3215）も ffmpeg 等の変換手段を
# 持たずに読める（Qwen3-ASR だけの PC では 16 bit でない WAV は文字起こしできない。#3176）。モバイル録音（#1539）も
# WAV に揃えてあり、iOS には MP3 エンコーダが無いので mp3 を残しても誰も生成できない。
_INGEST_TEXT_EXTS = frozenset({".txt", ".md", ".vtt", ".srt"})
_INGEST_AUDIO_EXTS = frozenset({".wav"})
# 「ingest できるファイルか」の単一の答え。--scan の候補選別（_scan_candidates）と
# 単体取り込みの検証（_validate_ingest_source）が別実装で分岐すると、対応拡張子を変えたときに
# 片方だけ置き去りになるため、両者ともここを見る。
_INGEST_EXTS = _INGEST_TEXT_EXTS | _INGEST_AUDIO_EXTS

# --scan が同期完了を見極めるためにサイズを 2 回測る間隔。クラウド同期の進行中なら
# この間にサイズが動く。短すぎると同期中を「安定」と誤判定し、長すぎると空振り時の待ちが伸びる。
_SETTLE_INTERVAL_S = 1.0


def _session_audio_file(session_dir) -> str | None:
    """セッション内の音声ファイル名（``audio.*`` の先頭 1 件）。無ければ None。

    探索規則そのものは ``paths.session_audio_path`` が唯一の正（#1557）。ここは
    envelope 用に名前だけを取り出す薄い変換で、post-meeting の gate と食い違わせない。
    """
    from doggies.paths import session_audio_path

    path = session_audio_path(session_dir)
    return path.name if path is not None else None


def _recording_entry(session_dir, abs_dir) -> dict | None:
    """1 セッションディレクトリを ``list-recordings`` の 1 録音 dict に変換する（#1105）。

    transcript（非空）も音声（``audio.*``）も無ければ None（録音として扱わない。#1294 で
    音声のみのセッションも録音に含めた — 音声からの転写で議事録化できるため）。
    ``.post-meeting-result.json`` sidecar が指す ``.md`` が実在すれば ``minutes_rel`` に
    その project 相対パス、無ければ None（＝未議事録）。未議事録の録音は ``busy``（別の処理が今その
    セッションを持っているか。確かめられなければ None と ``busy_error``）も持つ（#2931）。
    """
    import sys

    from doggies.commands.shepherd.post_meeting import _read_minutes_sidecar
    from doggies.commands.shepherd.session_guard import session_busy

    transcript_path = session_dir / "transcript.txt"
    text = ""
    if transcript_path.is_file():
        try:
            text = transcript_path.read_text(encoding="utf-8")
        except OSError:
            text = ""
    audio_file = _session_audio_file(session_dir)
    if not text.strip() and audio_file is None:
        return None  # 録音内容なし（空 transcript かつ音声なし）は録音として扱わない
    sidecar = _read_minutes_sidecar(session_dir, abs_dir)
    minutes_path = sidecar.minutes_path
    if sidecar.minutes_lookup == "ambiguous":
        # 移動後の議事録が同名で複数あり、どれも選ばなかった（#3223）。``moved`` は月別フォルダへの
        # 移動後は当たり前になるので出さない。一覧系は RunLog を開かないので stderr に残す。
        found = "、".join(sidecar.minutes_candidates)
        ts = session_dir.name
        line = f"doggies: shepherd list-recordings: セッション {ts} の議事録を同名の候補から選べません（{found}）"
        print(line, file=sys.stderr)
    minutes_rel: str | None = None
    if minutes_path is not None:
        try:
            minutes_rel = minutes_path.relative_to(abs_dir).as_posix()
        except ValueError:
            minutes_rel = str(minutes_path)
    # 未議事録だけロックで「今別の処理が持っているか」を確かめる（#2931）。議事録済みまで確かめると
    # 一覧のたびに過去の全セッションのロックファイルが増える。
    busy, busy_error = (False, None) if minutes_rel else session_busy(abs_dir, session_dir.name)
    if busy_error is not None:
        # 一覧系は RunLog を開かないので stderr に残す（desktop 経由なら applog に届く。#2931）。
        ts = session_dir.name
        line = f"doggies: shepherd list-recordings: セッション {ts} の処理中を確かめられません（{busy_error}）"
        print(line, file=sys.stderr)
    return {
        "session_ts": session_dir.name,
        "transcript_bytes": transcript_path.stat().st_size if transcript_path.is_file() else 0,
        "preview": text[:_RECORDING_PREVIEW_CHARS],
        "audio_file": audio_file,
        "minutes_rel": minutes_rel,
        "busy": busy,
        "busy_error": busy_error,
    }


def run_list_recordings(project_dir: str, *, json_output: bool = False) -> None:
    """録音セッション（``.doggies/sessions/*/``）を議事録化ステータス付きで列挙する（#1105）。

    desktop シェパード左レールの「未議事録の記録」セクションのための読み取り経路。``list_tree`` と
    同じ一度きり envelope 契約（``recordings_listed`` の 1 イベント）を出す。transcript が非空の
    セッションだけを対象にし、``.post-meeting-result.json`` sidecar の有無（+ 指す ``.md`` の実在）で
    議事録済みかを判定する（``minutes_rel`` が None = 未議事録）。未議事録の録音は、#2893 のロックを
    一瞬取って返すことで「今別の処理が持っているか」（``busy``）も返す（#2931。desktop はこれで
    「議事録化を実行」を無効にする）。session_ts=``YYYYMMDD-HHMMSS`` の名前降順 = 新しい順で返す。

    envelope は他犬の wire と同じ ``jsonl_wire.write_utf8_line`` で書く（#1996）。transcript の
    preview には会議の日本語がそのまま乗るので、生 ``print`` のままだと ja-JP Windows（cp932）で
    cp932 バイトが出て、UTF-8 前提の desktop 側が ``invalid utf-8`` で受け取れない。
    """
    import json
    import sys
    from datetime import datetime
    from pathlib import Path

    from doggies.commands.jsonl_wire import write_utf8_line
    from doggies.paths import SESSIONS_DIR

    abs_dir = Path(project_dir).resolve()
    sessions_root = abs_dir / SESSIONS_DIR
    recordings: list[dict] = []
    if sessions_root.is_dir():
        for session_dir in sorted(
            (d for d in sessions_root.iterdir() if d.is_dir()),
            key=lambda d: d.name,
            reverse=True,
        ):
            entry = _recording_entry(session_dir, abs_dir)
            if entry is not None:
                recordings.append(entry)

    if json_output:
        envelope = {
            "ts": datetime.now().isoformat(timespec="milliseconds"),
            "level": "info",
            "stage": None,
            "event": "recordings_listed",
            "payload": {"recordings": recordings},
        }
        write_utf8_line(sys.stdout, json.dumps(envelope, ensure_ascii=False))
        return

    if not recordings:
        print("録音（.doggies/sessions/）が見つかりません")
        return
    for rec in recordings:
        status = "処理中" if rec["busy"] else ("議事録あり" if rec["minutes_rel"] else "未議事録")
        print(f"{rec['session_ts']}  [{status}]  {rec['transcript_bytes']} bytes")


def active_recordings(project_dir: "Path") -> list[dict]:
    """``project_dir`` で今録音中の会議を新しい順で返す（Issue #306）。

    録音中 = 録音中の目印（``listen.recording``）があり、かつそのセッションのロック（#2893）を生きた処理が持っている。
    目印は録音中だけ置かれるので会議後処理・作り直し・取り込みを除け、ロックは持ち主が死ねば OS が外すので
    異常終了の残骸を除ける。ロックは目印のあるセッションだけ確かめる（作り直しを一瞬断る範囲を狭める。#2931）。
    ``stop_requested`` は停止の目印が書かれた後、録音を畳み終えるまでの間。
    """
    import sys

    from doggies.commands.shepherd.listen_ipc import HOST_STOP_SENTINEL_FILENAME, LISTEN_RECORDING_FILENAME
    from doggies.commands.shepherd.session_guard import session_busy
    from doggies.paths import SESSIONS_DIR

    sessions_root = project_dir / SESSIONS_DIR
    if not sessions_root.is_dir():
        return []
    active: list[dict] = []
    for session_dir in sorted(sessions_root.iterdir(), key=lambda d: d.name, reverse=True):
        if not (session_dir / LISTEN_RECORDING_FILENAME).is_file():
            continue
        busy, cause = session_busy(project_dir, session_dir.name)
        if busy is None:
            # 確かめられなければ録音中と言わない。理由は stderr（desktop 経由なら applog）に残す。
            print(
                f"doggies: shepherd active: セッション {session_dir.name} の録音中を確かめられません（{cause}）",
                file=sys.stderr,
            )
        if not busy:
            continue
        active.append(
            {
                "session_ts": session_dir.name,
                "stop_requested": (session_dir / HOST_STOP_SENTINEL_FILENAME).exists(),
            }
        )
    return active


def run_active(project_dirs: "tuple[str, ...]", *, json_output: bool = False) -> None:
    """``shepherd active`` の本体（Issue #306）。案件ごとの録音中の会議を 1 度だけ出す。

    desktop は起動時に登録済みの全案件を 1 回で問い合わせる（案件の数だけ Python を起動しない）。
    存在しない案件は空として返す（登録済みの案件が消えていても、他の案件の発見を止めない）。
    """
    import json
    import sys
    from datetime import datetime
    from pathlib import Path

    from doggies.commands.jsonl_wire import write_utf8_line

    projects = []
    for project_dir in project_dirs:
        try:
            abs_dir = Path(project_dir).resolve()
            recordings = active_recordings(abs_dir) if abs_dir.is_dir() else []
        except OSError as exc:
            # 読めない案件が 1 つあっても、他の案件の録音は見つけ直す。理由名だけを stderr（applog）に残す。
            print(f"doggies: shepherd active: 案件を確かめられません（{type(exc).__name__}）", file=sys.stderr)
            recordings = []
        projects.append({"project_dir": project_dir, "recordings": recordings})

    if json_output:
        envelope = {
            "ts": datetime.now().isoformat(timespec="milliseconds"),
            "level": "info",
            "stage": None,
            "event": "active_recordings",
            "payload": {"projects": projects},
        }
        write_utf8_line(sys.stdout, json.dumps(envelope, ensure_ascii=False))
        return
    for project in projects:
        for rec in project["recordings"]:
            state = "停止要求済み" if rec["stop_requested"] else "録音中"
            print(f"{project['project_dir']}  {rec['session_ts']}  [{state}]")


def run_regenerate_minutes(
    project_dir: str,
    *,
    session_ts: str,
    agent: str = "shepherd",
    backend_name: str = "claude",
    wire_out=None,
) -> int:
    """保存済み transcript / 音声から議事録生成をやり直す user-facing エントリ（#1105）。

    ``.doggies/sessions/{session_ts}/`` の ``transcript.txt``（または ``audio.*`` のファイル転写。
    #1294）を入力に post-meeting フェーズだけを再実行する（pre / in-meeting のライブ処理は伴わない）。
    desktop（``--json``）はここが出す ``post_meeting_started`` / ``minutes_written`` /
    ``post_meeting_failed`` を listen と同じ wire として受ける（``_run_post_meeting_confined`` が翻訳）。
    議事録生成の LLM は会議直後と同じく檻の中の子で回す（#3352）。
    成功時は共通 sidecar が刻まれ、``list-recordings`` の「未議事録」から外れる。recovery 操作なので
    Slack へは再投稿しない（``broadcast=None``）。戻り値は exit code（transcript も音声も無ければ 1）。
    """
    import asyncio
    import sys
    from pathlib import Path

    from doggies.commands.shepherd.adapters import _FileTranscriptStore
    from doggies.commands.shepherd.event_handlers import wire_emit
    from doggies.commands.shepherd.post_meeting import _run_post_meeting_confined
    from doggies.commands.shepherd.session_guard import SessionRefused, acquire_session
    from doggies.domain.shepherd.types import ListenSessionConfig
    from doggies.paths import SESSIONS_DIR
    from doggies.services.runlog import RunLog

    abs_dir = Path(project_dir).resolve()
    session_dir = abs_dir / SESSIONS_DIR / session_ts
    transcript_path = session_dir / "transcript.txt"
    has_transcript = transcript_path.is_file() and bool(transcript_path.read_text(encoding="utf-8").strip())
    if not has_transcript and _session_audio_file(session_dir) is None:
        msg = f"議事録化できる transcript / 音声が見つかりません（または空です）: {session_ts}"
        if wire_out is not None:
            wire_emit(wire_out, "post_meeting_failed", {"error": msg}, level="error")
        else:
            print(f"{MARK_WARN} {msg}", file=sys.stderr)
        return 1

    config = ListenSessionConfig(
        abs_dir=abs_dir,
        session_ts=session_ts,
        agent=agent,
        slack_enabled=False,  # recovery 再実行は Slack 再投稿しない
        backend_name=backend_name,
        join_url=None,
    )
    transcript = _FileTranscriptStore(transcript_path)

    with RunLog(cwd=abs_dir, dog="shepherd", run_kind="regenerate-minutes") as runlog:
        runlog.event_sync("regenerate_minutes_start", stage="post-meeting", agent=agent, session_ts=session_ts)
        # 同じセッションの会議後処理（listen 直後の生成・別の作り直し）が走っていたら待たずに断る（#2893）。
        # 断った事実は wire と RunLog の両方に同じ理由で残し、run は失敗として閉じる。
        try:
            held = acquire_session(abs_dir, session_ts)
        except SessionRefused as exc:
            payload = exc.payload()
            runlog.event_sync("post_meeting_refused", stage="post-meeting", level="error", **payload)
            runlog.mark_failed(exc.reason, **exc.detail())
            if wire_out is not None:
                wire_emit(wire_out, "post_meeting_failed", {"error": str(exc), **payload}, level="error")
            else:
                print(f"{MARK_WARN} {exc}", file=sys.stderr)
            return 1
        # 議事録生成の LLM は会議直後と同じく檻の中の子で回す（#3352）。費用と保存先は子の RunLog に
        # 残り、この run には子の run_id と、どの agent / backend で回したかだけを残す（#2985 / #2563）。
        runlog.write_summary(agent=agent, backend=backend_name)
        try:
            asyncio.run(
                _run_post_meeting_confined(
                    config,
                    broadcast=None,
                    transcript=transcript,
                    backend_name=backend_name,
                    interactive=False,
                    wire_out=wire_out,
                )
            )
        finally:
            held.release()
    return 0


def run_post_meeting_extras(
    project_dir: str,
    *,
    session_ts: str,
    minutes_rel: str,
    steps: tuple[str, ...],
    agent: str = "shepherd",
    backend_name: str = "claude",
    wire_out=None,
) -> int:
    """議事録が済んだ会議に、追加の成果物（PDF 版・会議の図解）だけを後から作る（#2544）。

    desktop が会議の終わりの選択の結果で起動する。会議の子プロセスに desktop の回答を待たせない
    ため、議事録の処理とは別のプロセスにした（#2544 対応策）。各ステップは会議直後の経路と同じ
    関数（``run_pdf_step`` / ``generate_meeting_diagram_confined``）を呼ぶ。図解の LLM はここでも
    confined 子でしか回らない。

    ``post_meeting_step_started`` は各ステップを**始める前**に出す。どちらの関数も開始の event を
    処理の後にまとめて返すので、それを待つと desktop が「作成中」を出せない。最後に
    ``post_meeting_extras_finished`` で各ステップの結果を返す。1 つでも失敗したら exit 1。
    """
    import asyncio
    import sys
    from pathlib import Path

    from doggies.commands.shepherd.event_handlers import wire_emit
    from doggies.commands.shepherd.post_meeting import EXTRA_STEPS, _render_and_emit, console
    from doggies.commands.shepherd.post_meeting_diagram import generate_meeting_diagram_confined
    from doggies.domain.shepherd import events as ev
    from doggies.domain.shepherd.meeting_diagram import STEP as MEETING_DIAGRAM_STEP, meeting_diagram_path
    from doggies.domain.shepherd.session import run_pdf_step
    from doggies.paths import SESSIONS_DIR
    from doggies.services.runlog import RunLog

    abs_dir = Path(project_dir).resolve()
    session_dir = abs_dir / SESSIONS_DIR / session_ts
    minutes_path = abs_dir / minutes_rel
    ordered = [name for name in EXTRA_STEPS if name in steps]
    with RunLog(cwd=abs_dir, dog="shepherd", run_kind="post-meeting-extras") as runlog:
        runlog.event_sync(
            "post_meeting_extras_requested",
            stage="post-meeting",
            session_ts=session_ts,
            minutes=minutes_rel,
            steps=ordered,
            backend=backend_name,
        )
        reason = None
        if not session_dir.is_dir():
            reason = "session_not_found"
        elif meeting_diagram_path(minutes_path, abs_dir) is None:
            # 図解の書き先を決める関数が「議事録が 1_Communication/Minutes/ に在る」ことの判定を持つ。
            reason = "minutes_not_found"
        if reason is not None:
            message = {
                "session_not_found": f"録音セッションが見つかりません: {session_ts}",
                "minutes_not_found": f"議事録が 1_Communication/Minutes/ に見つかりません: {minutes_rel}",
            }[reason]
            runlog.event_sync("post_meeting_extras_skipped", stage="post-meeting", level="warn", reason=reason)
            runlog.mark_failed("post_meeting_extras_skipped", skipped_reason=reason)
            wire_emit(wire_out, "post_meeting_extras_skipped", {"reason": reason, "message": message}, level="warn")
            print(f"{MARK_WARN} {message}", file=sys.stderr)
            return 1

        results: dict[str, str] = {}
        for name in ordered:
            started = ev.PostMeetingStepStarted(name)
            _render_and_emit(started, wire_out)
            if name == MEETING_DIAGRAM_STEP:
                with console.status("[yellow]会議の図解を作成中...[/]"):
                    step_events = asyncio.run(
                        generate_meeting_diagram_confined(
                            abs_dir,
                            session_ts=session_ts,
                            minutes_path=minutes_path,
                            agent=agent,
                            backend_name=backend_name,
                        )
                    )
            else:
                step_events = run_pdf_step(frozenset({name}), minutes_path)
            failed = False
            for event in step_events:
                if isinstance(event, ev.PostMeetingStepStarted):
                    continue  # 始める前に出し済み
                failed = failed or isinstance(event, ev.PostMeetingStepFailed)
                _render_and_emit(event, wire_out)
            results[name] = "failed" if failed else "written"

        runlog.event_sync("post_meeting_extras_finished", stage="post-meeting", results=results)
        wire_emit(wire_out, "post_meeting_extras_finished", {"results": results})
        failed_steps = sorted(name for name, result in results.items() if result == "failed")
        if failed_steps:
            runlog.mark_failed("post_meeting_extras_step_failed", steps=failed_steps)
            return 1
        return 0


def _parse_ts_from_stem(stem: str) -> datetime | None:
    """``YYYYMMDD-HHMMSS`` 形式のファイル名（stem）を datetime に読む。読めなければ None。

    mobile 録音アプリ（#1539）が録音開始時刻をこの形式で付ける。クラウド同期を経たファイルの
    mtime は録音時刻を保証しない（同期時刻に化ける）ので、名前が読めるときは名前を信じる。
    """
    from datetime import datetime

    try:
        return datetime.strptime(stem, "%Y%m%d-%H%M%S")
    except ValueError:
        return None


def _derive_session_ts(sessions_root, src: Path) -> str:
    """取り込み元ファイルから ``YYYYMMDD-HHMMSS`` の session_ts を決める（#1294 / 名前優先は #1553）。

    ファイル名が ``YYYYMMDD-HHMMSS`` として読めればそれを、読めなければ mtime を起点に使う
    （クラウド同期を経た mtime は
    録音時刻を保証しないので、名乗っている名前のほうが確か）。この起点は会議日時の近似として
    議事録ファイル名の日付になる（``_write_minutes_md`` が session_ts の先頭 8 桁を使う）。
    既存セッションと衝突したら 1 秒ずつ送って空きを取る（同じファイルの再取り込みは別セッションに
    なるが、議事録 .md は同日・同 slug なら冪等に上書きされる）。
    """
    from datetime import datetime, timedelta

    base = _parse_ts_from_stem(src.stem) or datetime.fromtimestamp(src.stat().st_mtime)
    while True:
        ts = base.strftime("%Y%m%d-%H%M%S")
        if not (sessions_root / ts).exists():
            return ts
        base += timedelta(seconds=1)


def _validate_ingest_source(src) -> str | None:
    """ingest の入力検証。取り込めるなら None、弾くならエラーメッセージを返す（#1294）。

    ファイルはセッションへコピーされる（参照を持たない）ため、プロジェクト外のパスも受け付ける。
    """
    if not src.is_file():
        return f"ファイルが見つかりません: {src}"
    ext = src.suffix.lower()
    if ext not in _INGEST_EXTS:
        audio = " ".join(sorted(_INGEST_AUDIO_EXTS))
        text = " ".join(sorted(_INGEST_TEXT_EXTS))
        return f"対応していない拡張子です（{ext or '拡張子なし'}）。対応: {audio}（音声） / {text}（テキスト）"
    if ext in _INGEST_TEXT_EXTS:
        try:
            if not src.read_text(encoding="utf-8").strip():
                return f"文字起こしテキストが空です: {src}"
        except UnicodeDecodeError:
            return f"UTF-8 のテキストとして読めません: {src}"
        return None
    if src.stat().st_size == 0:
        return f"音声ファイルが空です: {src}"
    from doggies.services.file_transcription import unavailable_reason

    reason = unavailable_reason()
    if reason is not None:
        # 転写手段が無いまま取り込むと未議事録セッションが黙って積まれるだけなので前段で拒否する。
        return f"音声ファイルの議事録化には文字起こしの実行環境が必要です。\n{reason}"
    from doggies.services import speech_analyzer

    # 内蔵認識の読める形式はここで推測しない。Qwen だけの PC では取得・移動前に断る（#3291）。
    return None if speech_analyzer.is_available() else _validate_qwen_ingest_wav(src)


def _validate_qwen_ingest_wav(src: Path) -> str | None:
    """Qwen の入力制約を WAV ヘッダで確認する。音声本体の読込・変換はしない（#3291）。"""
    import wave

    from doggies.services.transcribe_cpp import MAX_SOURCE_RATE

    supported = f"対応: 16 bit PCM の WAV（1〜{MAX_SOURCE_RATE} Hz、1 チャンネル以上）。"
    try:
        with wave.open(str(src), "rb") as source:
            rate, channels, width = source.getframerate(), source.getnchannels(), source.getsampwidth()
    except (wave.Error, EOFError, OSError, RuntimeError) as exc:
        # wave が fmt チャンクから識別した IEEE_FLOAT（通常形式・拡張形式）だけ平易に案内する。
        detail = str(exc)
        if detail in ("unknown format: 3", "unknown extended format: 00000003-0000-0010-8000-00aa00389b71"):
            detail = "浮動小数の WAV は扱えません"
        return f"Qwen3-ASR では WAV として読めません（{detail or type(exc).__name__}）。{supported}"
    if width != 2 or not 0 < rate <= MAX_SOURCE_RATE or channels <= 0:
        return f"Qwen3-ASR で扱えない WAV です（{rate} Hz・{channels} ch・{width * 8} bit）。{supported}"
    return None


def run_ingest(
    project_dir: str,
    *,
    file: str,
    backend_name: str = "claude",
    move_source: bool = False,
    wire_out=None,
) -> int:
    """外部の文字起こしテキスト / 音声ファイルを録音セッションとして取り込み、議事録を生成する（#1294）。

    shepherd が稼働しなかった会議のフォールバック導線。テキストは ``transcript.txt``、音声は
    ``audio.{元拡張子}`` として ``.doggies/sessions/{ts}/`` へ置き、そのまま
    ``run_regenerate_minutes`` に委譲する（並行パイプラインは持たない）。取り込み後に生成が
    失敗しても、セッションは通常の未議事録録音として ``list-recordings`` / 左レール（#1105）に
    現れ、再試行できる。検証エラーは ``post_meeting_failed`` wire + exit 1 で返し、
    中途半端なセッションは残さない。

    ``move_source`` は元ファイルを残さず**移動**する（既定はコピー）。ユーザが指すファイルを
    勝手に消さないのが単体 ingest の既定だが、``--scan``（#1553）はプロジェクト内に置かれた録音を
    セッションへ引き取るので移動を選ぶ — 元の場所に残すと次回の走査でまた拾ってしまい、
    セッションが際限なく増える。
    """
    import shutil
    import sys
    from pathlib import Path

    from doggies.commands.shepherd.event_handlers import wire_emit
    from doggies.domain.shepherd.types import SOURCE_AUDIO_IMPORT, SOURCE_TRANSCRIPT_IMPORT
    from doggies.paths import SESSIONS_DIR
    from doggies.services import shepherd_session_manifest

    def fail(msg: str) -> int:
        if wire_out is not None:
            wire_emit(wire_out, "post_meeting_failed", {"error": msg}, level="error")
        else:
            print(f"{MARK_WARN} {msg}", file=sys.stderr)
        return 1

    abs_dir = Path(project_dir).resolve()
    src = Path(file).resolve()
    error = _validate_ingest_source(src)
    if error is not None:
        return fail(error)

    ext = src.suffix.lower()
    sessions_root = abs_dir / SESSIONS_DIR
    session_ts = _derive_session_ts(sessions_root, src)
    session_dir = sessions_root / session_ts
    is_text = ext in _INGEST_TEXT_EXTS
    dest = session_dir / ("transcript.txt" if is_text else f"audio{ext}")
    try:
        session_dir.mkdir(parents=True)
        # 取り込みであることを session に残す（#3202。議事録には書かない、Issue #92）。
        # 移動より先に書く: 移動の後で落ちると、下の rmtree が移した録音ごと消してしまう。
        shepherd_session_manifest.record_source_type(
            session_dir, SOURCE_TRANSCRIPT_IMPORT if is_text else SOURCE_AUDIO_IMPORT
        )
        if move_source:
            shutil.move(str(src), str(dest))
        else:
            shutil.copyfile(src, dest)
    except OSError as e:
        shutil.rmtree(session_dir, ignore_errors=True)
        return fail(f"取り込みに失敗しました: {e}")

    return run_regenerate_minutes(project_dir, session_ts=session_ts, backend_name=backend_name, wire_out=wire_out)


def _settled_files(paths: list[Path], *, sleep=None) -> list[Path]:
    """同期が終わってサイズが落ち着いたファイルだけを、渡された順序のまま返す（#1553）。

    クラウド同期フォルダでは、ファイルが「現れた」瞬間はまだ中身が落ちきっていないことがある
    （Windows の Files On-Demand はプレースホルダを先に作る）。全件のサイズを測り、1 度だけ待って
    測り直し、変わっていない（かつ非空・読み取りオープンできる）ものを採る。

    **待ちは候補数によらず 1 回**。ファイルごとに待つと、同期中の録音が N 本溜まっているときに
    「1 本も取り込めないのに N 秒待つ」空振りになる（--scan は常駐せず呼ばれるたびに走るので、
    この固定費は毎回かかる）。観測窓が全件で揃うため、同じ同期状況なら並び順で結果が変わらない
    という副次的な利点もある。

    OS 依存の属性（``FILE_ATTRIBUTE_RECALL_*`` 等）を見ないのは、判定を Mac / Windows で同じ 1
    実装に保つため。同じ理由で inotify / FSEvents も使わない（mount 越しの通知は信頼できない —
    ``listen.py`` の transcript tail が同じ判断でポーリングを選んでいる）。``sleep`` を差し込めるのは
    テストが実時間を待たないため。
    """
    import time

    if sleep is None:
        sleep = time.sleep

    def size_of(path: Path) -> int | None:
        try:
            size = path.stat().st_size
        except OSError:
            return None
        return size or None  # 空ファイルは「まだ落ちてきていない」とみなす

    first = {p: size for p in paths if (size := size_of(p)) is not None}
    if not first:
        return []
    sleep(_SETTLE_INTERVAL_S)

    def is_readable(path: Path) -> bool:
        try:
            with path.open("rb") as fh:
                fh.read(1)
        except OSError:
            return False
        return True

    return [p for p in paths if p in first and size_of(p) == first[p] and is_readable(p)]


def _scan_candidates(project_dir: Path) -> list[Path]:
    """プロジェクト配下の未取り込み音声を、名前昇順（＝録音時刻順）で返す（#1553）。

    モバイルからの録音はユーザがダイアログでプロジェクト内の好きな場所に置くので、着地点を
    固定名フォルダに決め打ちできない。そのため再帰的に探す。ただし範囲は 2 つに絞る:

    - **音声拡張子だけ**を見る。``_INGEST_EXTS`` にはテキストも含まれるが、プロジェクトは
      charter・議事録・ナレッジの ``.md`` で埋まっているので、テキストまで拾うと軒並み取り込む
    - **ドットで始まる名前を辿らない**。とくに ``.doggies/sessions/*/audio.wav`` は取り込み結果
      そのものなので、拾えば自分の出力を食べ続ける

    整列キーは NFC 正規化した名前にする。macOS が NFD で書いた日本語ファイル名と、他所で NFC と
    して扱われた同じ名前が別物に見える事故が既知のため（``services/project_registry.py`` の
    ``_canon`` が同じ畳み込みを持つ）。
    """
    import unicodedata

    files: list[Path] = []
    stack = [project_dir]
    while stack:
        for entry in stack.pop().iterdir():
            if entry.name.startswith("."):
                continue
            if entry.is_dir():
                stack.append(entry)
            elif entry.suffix.lower() in _INGEST_AUDIO_EXTS:
                files.append(entry)
    return sorted(files, key=lambda p: unicodedata.normalize("NFC", p.name))


def _rel_key(path: Path, project_dir: Path) -> str:
    """候補を指す安定キー（project 相対・NFC 正規化・POSIX 区切り）を返す（#1553）。

    候補提示（``--dry-run``）と実行（``--only``）を別プロセスが跨ぐので、両相が同じ文字列で
    同じファイルを指せる必要がある。macOS が NFD で書いた日本語名を NFC へ畳むのは
    ``_scan_candidates`` の整列キーと同じ理由（畳まないと選択が照合できず取りこぼす）。
    """
    import unicodedata

    return unicodedata.normalize("NFC", path.relative_to(project_dir).as_posix())


def run_ingest_scan(
    project_dir: str,
    *,
    backend_name: str = "claude",
    dry_run: bool = False,
    only: tuple[str, ...] | None = None,
    sleep=None,
    wire_out=None,
) -> int:
    """プロジェクトに置かれた録音をまとめて取り込み、セッションへ引き取る（#1553）。

    モバイル録音アプリ（#1539）で録った wav を、ユーザがダイアログ操作でプロジェクト内の好きな
    場所へ置く運用を受ける経路。着地点が固定名フォルダではないので、プロジェクトを再帰的に
    走査する（範囲の絞り方は ``_scan_candidates`` を参照）。

    走査は**必ずしも取り込みを意味しない**。``dry_run`` は候補を ``ingest_candidate`` として
    列挙するだけで何も書かず、``only`` はその中から選ばれたものだけに絞る。UI は
    「``--dry-run`` で候補 → チェックボックスで選択 → ``--only`` で実行」の 2 相で使う。
    プロジェクト配下には取り込むべきでない音声も
    ありうるので、全件を無条件に引き取らせない逃げ道がこれにあたる。

    取り込めた録音は ``.doggies/sessions/{ts}/`` へ**移動**する（コピーではない）。元の場所に
    残すと次回の走査でまた拾ってしまうため、この移動が冪等性の実装そのものになる。逆に、
    ユーザが選ばなかった録音には印が残らないので、**次回も候補に出続ける**。

    失敗の残り方は 2 通り。検証で弾かれたものは移動前なので元の場所に残り、原因を直せば次回の
    走査でそのまま再試行になる。移動は済んだが議事録生成で落ちたものはセッションに残り、
    通常の未議事録録音として ``list-recordings`` / 左レール（#1105）から再試行できる。

    1 回走って終わる one-shot で、常駐監視はしない（「``watch`` という名の常駐監視 CLI コマンドは
    作らない」）。同期途中のファイルは ``_settled_files`` で除き、次回の呼び出しに回す。
    """
    import sys
    from pathlib import Path

    from doggies.commands.shepherd.event_handlers import wire_emit

    def emit(event: str, payload: dict, *, human: str, level: str = "info") -> None:
        if wire_out is not None:
            wire_emit(wire_out, event, payload, level=level)
        else:
            print(human, file=sys.stderr if level == "error" else sys.stdout)

    def emit_message(event: str, message: str, *, level: str = "info") -> None:
        emit(event, {"message": message}, human=message, level=level)

    abs_dir = Path(project_dir).resolve()
    if not abs_dir.is_dir():
        # post_meeting_failed ではなく汎用 error。desktop はこの語彙を「議事録生成が失敗した」として
        # 消費するので（listen-session-provider.tsx / shepherd-pane.tsx）、引数の誤りを混ぜない。
        emit_message("error", f"⚠️  プロジェクトディレクトリが見つかりません: {abs_dir}", level="error")
        return 1

    candidates = _scan_candidates(abs_dir)
    if only is not None:
        wanted = {_rel_key(Path(o), Path(".")) for o in only}
        candidates = [p for p in candidates if _rel_key(p, abs_dir) in wanted]
    settled = _settled_files(candidates, sleep=sleep)

    if dry_run:
        for src in settled:
            emit(
                "ingest_candidate",
                {"path": _rel_key(src, abs_dir), "size_bytes": src.stat().st_size},
                human=f"候補: {_rel_key(src, abs_dir)}",
            )
        skipped_unsettled = len(candidates) - len(settled)
        emit_message("info", f"候補 {len(settled)} 件 / 同期待ち {skipped_unsettled} 件（dry-run）")
        return 0

    ingested = 0
    failed = 0
    for src in settled:
        code = run_ingest(project_dir, file=str(src), backend_name=backend_name, move_source=True, wire_out=wire_out)
        if code == 0:
            ingested += 1
        else:
            failed += 1

    skipped = len(candidates) - len(settled)
    emit_message("info", f"取り込み {ingested} 件 / 失敗 {failed} 件 / 同期待ち {skipped} 件")
    return 1 if failed else 0


@click.command("post-meeting-minutes")
@click.argument("dir", default=".")
@click.option("--session-ts", required=True, help="セッション ID（/work/.doggies/sessions/{ts}/transcript.txt を読む）")
@click.option(
    "--backend",
    "backend_name",
    type=click.Choice(["claude", "codex"]),
    default="claude",
    show_default=True,
    help="LLM backend.",
)
@_EFFORT_OPTION
@click.option("--agent", default="shepherd", show_default=True, help="Agent to use (host の --agent を伝播)")
@click.option("--prepared-input", is_flag=True, hidden=True)
def post_meeting_minutes_cmd(dir: str, session_ts: str, backend_name: str, agent: str, prepared_input: bool) -> None:
    """[内部] container 内 ENTRYPOINT: transcript から議事録 .md を生成し minutes sidecar を書く（#913 S1d）。

    whole-dog-in-container 経路で host（``shepherd join`` の container exit 後 post-meeting）が docker 越しに
    呼ぶ compute 入口。agent は project だけ mount した container 内で走り（sibling フォルダは物理的に見えない）、
    議事録 ``.md`` を project 配下へ決定論的に書く。生成結果（議事録パス + 要約）は sidecar に残し host が読んで
    Slack へ egress する（container は post しない）。直接叩く用途は無い。
    """
    from doggies.commands.shepherd.listen import run_post_meeting_minutes

    raise SystemExit(
        run_post_meeting_minutes(
            dir,
            session_ts=session_ts,
            backend_name=backend_name,
            agent=agent,
            prepared_input=prepared_input,
        )
    )


@click.command("post-meeting-diagram")
@click.argument("dir", default=".")
@click.option("--session-ts", required=True, help="セッション ID（応答の sidecar を .doggies/sessions/{ts}/ に書く）")
@click.option(
    "--minutes-rel", required=True, help="図解にする議事録の project 相対パス（1_Communication/Minutes/*.md）"
)
@click.option(
    "--backend",
    "backend_name",
    type=click.Choice(["claude", "codex"]),
    default="claude",
    show_default=True,
    help="LLM backend.",
)
@_EFFORT_OPTION
@click.option("--agent", default="shepherd", show_default=True, help="Agent to use (host の --agent を伝播)")
def post_meeting_diagram_cmd(dir: str, session_ts: str, minutes_rel: str, backend_name: str, agent: str) -> None:
    """[内部] confined 子: 議事録から会議の図解の応答を作り sidecar に書く（#2540）。

    host（会議後処理の「会議の図解を作成」）が spawn する compute 入口。検査と保存は host が行う。
    host で直接叩かれても ``run_post_meeting_diagram`` が檻の中へ入り直すので、図解の LLM が host で
    回る入口にはならない（#2540 意思決定 D2）。直接叩く用途は無い。
    """
    from doggies.commands.shepherd.post_meeting_diagram import run_post_meeting_diagram

    raise SystemExit(
        run_post_meeting_diagram(
            dir, session_ts=session_ts, minutes_rel=minutes_rel, agent=agent, backend_name=backend_name
        )
    )


@click.command("post-meeting-extras")
@click.argument("dir", default=".")
@click.option("--session-ts", help="議事録を作った録音セッション ID（post_meeting_started の session_ts）")
@click.option("--minutes", "minutes_rel", help="対象の議事録の project 相対パス（1_Communication/Minutes/*.md）")
@click.option("--step", "steps", multiple=True, help="作る追加の成果物（繰り返し可）。名前は --list で確かめる")
@click.option("--list", "list_only", is_flag=True, default=False, help="追加の成果物の一覧と desktop での初期値を返す")
@_BACKEND_OPTION
@_EFFORT_OPTION
@click.option(
    "--json",
    "json_output",
    is_flag=True,
    default=False,
    help="Emit machine-readable JSON Lines events on stdout (human-readable output moves to stderr).",
)
def post_meeting_extras_cmd(
    dir: str,
    session_ts: str | None,
    minutes_rel: str | None,
    steps: tuple[str, ...],
    list_only: bool,
    backend_name: str | None,
    json_output: bool,
) -> None:
    """議事録が済んだ会議に、追加の成果物（PDF 版・会議の図解）だけを後から作る（#2544）。

    desktop が会議の終わりの「会議後に作るもの」の選択の結果で起動する。例:
    ``doggies shepherd post-meeting-extras --session-ts 20261019-160000
    --minutes 1_Communication/Minutes/20261019_1600_定例.md --step meeting_diagram``。
    ``--list`` は項目の一覧（名前・表示名・desktop での初期チェック）を ``post_meeting_extras_listed``
    1 つで返す。desktop は項目を自分で持たずにこれを読む。
    """
    from doggies.commands.shepherd.event_handlers import claim_jsonl_stdout, wire_emit
    from doggies.commands.shepherd.post_meeting import EXTRA_STEPS, extra_steps_catalog

    if list_only:
        catalog = extra_steps_catalog()
        if json_output:
            wire_emit(claim_jsonl_stdout(), "post_meeting_extras_listed", {"steps": catalog})
        else:
            for item in catalog:
                mark = "x" if item["default"] else " "
                click.echo(f"[{mark}] {item['name']}: {item['label']}")
        return
    if not session_ts or not minutes_rel or not steps:
        raise click.UsageError("--session-ts / --minutes / --step を指定してください（一覧は --list）。")
    unknown = sorted(set(steps) - set(EXTRA_STEPS))
    if unknown:
        raise click.UsageError(f"--step に未知の名前があります: {', '.join(unknown)}（有効: {', '.join(EXTRA_STEPS)}）")
    from doggies.commands.shepherd.stages import SHEPHERD_MEETING_DIAGRAM

    # PDF は LLM を使わないので、図解を頼んだときだけ図解の stage を検査する。
    backend = _resolve_backend(
        backend_name, dir, stages=(SHEPHERD_MEETING_DIAGRAM.name,) if "meeting_diagram" in steps else ()
    )
    wire_out = claim_jsonl_stdout() if json_output else None
    raise SystemExit(
        run_post_meeting_extras(
            dir, session_ts=session_ts, minutes_rel=minutes_rel, steps=steps, backend_name=backend, wire_out=wire_out
        )
    )


@click.command("active")
@click.argument("dirs", nargs=-1, required=True)
@click.option(
    "--json",
    "json_output",
    is_flag=True,
    default=False,
    help="Emit a single active_recordings JSON Lines envelope on stdout instead of a human list.",
)
def active_cmd(dirs: tuple[str, ...], json_output: bool) -> None:
    """今この端末で録音中の会議を案件ごとに返す（Issue #306）。

    画面が読み込み直された desktop が、続いている録音を見つけ直して止めるための読み取り経路。
    会議後処理・作り直し・取り込み中や、異常終了で残ったセッションは含めない。
    """
    run_active(dirs, json_output=json_output)


@click.command("list-recordings")
@click.argument("dir", default=".")
@click.option(
    "--json",
    "json_output",
    is_flag=True,
    default=False,
    help="Emit a single recordings_listed JSON Lines envelope on stdout instead of a human list.",
)
def list_recordings_cmd(dir: str, json_output: bool) -> None:
    """録音セッション（.doggies/sessions/）を議事録化ステータス付きで列挙する（#1105）。

    desktop シェパード左レールの「未議事録の記録」セクションが読む経路。transcript が非空で
    ``.post-meeting-result.json`` sidecar が無い（＝議事録化できていない）録音を含め、全録音を
    ``minutes_rel``（None なら未議事録）付きで返す。
    """
    run_list_recordings(dir, json_output=json_output)


@click.command("regenerate-minutes")
@click.argument("dir", default=".")
@click.option(
    "--session-ts", required=True, help="やり直す録音セッション ID（.doggies/sessions/{ts}/transcript.txt を読む）"
)
@_BACKEND_OPTION
@_EFFORT_OPTION
@click.option(
    "--json",
    "json_output",
    is_flag=True,
    default=False,
    help="Emit machine-readable JSON Lines events on stdout (human-readable output moves to stderr).",
)
def regenerate_minutes_cmd(dir: str, session_ts: str, backend_name: str | None, json_output: bool) -> None:
    """保存済み transcript から議事録生成をやり直す（#1105）。

    エラー等で議事録化できなかった録音を、desktop / CLI から選び直して post-meeting だけ再実行する
    リカバリ導線。``post_meeting_started`` / ``minutes_written`` / ``post_meeting_failed`` を listen と同じ
    wire で出すため、desktop はイベント処理を再利用できる。Slack へは再投稿しない。
    """
    from doggies.commands.shepherd.event_handlers import claim_jsonl_stdout

    backend = _resolve_backend(backend_name, dir, stages=_minutes_stages())
    wire_out = claim_jsonl_stdout() if json_output else None
    raise SystemExit(run_regenerate_minutes(dir, session_ts=session_ts, backend_name=backend, wire_out=wire_out))


@click.command("ingest")
@click.argument("file", required=False)
@click.option("--dir", "dir", default=".", help="対象プロジェクトディレクトリ（省略時はカレント）")
@click.option(
    "--scan",
    "scan",
    is_flag=True,
    default=False,
    help="FILE を指す代わりに、対象プロジェクトに置かれた録音を再帰的に探してまとめて取り込む（#1553）。",
)
@click.option(
    "--dry-run",
    "dry_run",
    is_flag=True,
    default=False,
    help="--scan 専用: 候補を列挙するだけで何も取り込まない（UI の選択画面用）。",
)
@click.option(
    "--only",
    "only",
    multiple=True,
    metavar="REL_PATH",
    help="--scan 専用: この project 相対パスの録音だけを取り込む（繰り返し可）。",
)
@_BACKEND_OPTION
@_EFFORT_OPTION
@click.option(
    "--json",
    "json_output",
    is_flag=True,
    default=False,
    help="Emit machine-readable JSON Lines events on stdout (human-readable output moves to stderr).",
)
def ingest_cmd(
    file: str | None,
    dir: str,
    scan: bool,
    dry_run: bool,
    only: tuple[str, ...],
    backend_name: str | None,
    json_output: bool,
) -> None:
    """外部の文字起こしテキスト / 音声ファイルを取り込み、議事録を生成する（#1294 / #1553）。

    shepherd が稼働しなかった会議のフォールバック。FILE を ``.doggies/sessions/{ts}/`` へ
    録音セッションとしてコピーし（プロジェクト外のパスでもよい）、``regenerate-minutes`` と
    同じ wire（``post_meeting_started`` / ``minutes_written`` / ``post_meeting_failed``）で
    議事録化を走らせる。例: ``doggies shepherd ingest 会議録.txt`` / ``ingest recording.wav``

    ``--scan`` は FILE の代わりに**対象プロジェクトに置かれた録音を再帰的に探し**、まとめて
    取り込む（#1553）。モバイル録音アプリ（#1539）で録った wav を、ユーザがダイアログ操作で
    プロジェクト内へ置く運用を受けるモード。取り込めた録音は元の場所から
    ``.doggies/sessions/{ts}/`` へ移動する。対象は ``--dir``（省略時はカレント）。

    プロジェクト配下には取り込むべきでない音声もありうるので、UI 経由では
    ``--scan --dry-run`` で候補だけ出させ、ユーザに選ばせてから ``--only`` で実行する
    2 相で使う。CLI から直に叩くときは ``doggies shepherd ingest --scan`` で全件取り込む。
    """
    from doggies.commands.shepherd.event_handlers import claim_jsonl_stdout

    if not scan and (dry_run or only):
        raise click.UsageError("--dry-run / --only は --scan と併せて指定してください。")

    if scan:
        if file is not None:
            raise click.UsageError("--scan は走査対象を --dir で受けるので、FILE とは同時に指定できません。")
        backend = _resolve_backend(backend_name, dir, stages=() if dry_run else _minutes_stages())
        wire_out = claim_jsonl_stdout() if json_output else None
        raise SystemExit(
            run_ingest_scan(
                dir,
                backend_name=backend,
                dry_run=dry_run,
                only=only or None,
                wire_out=wire_out,
            )
        )

    if file is None:
        raise click.UsageError("取り込むファイルを FILE に指定するか、一括取り込みなら --scan を付けてください。")
    backend = _resolve_backend(backend_name, dir, stages=_minutes_stages())
    wire_out = claim_jsonl_stdout() if json_output else None
    raise SystemExit(run_ingest(dir, file=file, backend_name=backend, wire_out=wire_out))
