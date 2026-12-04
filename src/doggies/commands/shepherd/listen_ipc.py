"""listen / join の host broker ↔ persistent worker 間 mount IPC（#913 S1e、#981 S5b で拡張）。

``shepherd listen`` / ``shepherd join`` を **host audio broker + persistent LLM worker** に分割する際の、
mount したファイルを介した一方向シグナルの契約をここに凝集する。両世界は同じ session
ディレクトリを指すので、IPC は **追記専用ファイル + byte offset tail**（ストリーム）または
**単純なファイル存在チェック**（stop センチネル）で組む（socket も RPC も持たない。host が
socket を開く唯一者である不変則も侵さない）。

    host broker ──append──▶ chat.jsonl ──tail(offset)──▶ persistent worker
    persistent worker ──append──▶ worker-events.jsonl ──tail(offset)──▶ host broker
    host broker ──touch──▶ stop センチネル ──exists?──▶ persistent worker（``watch_stop_sentinel``）

## line-atomicity（部分行レース防止）

両ストリームとも「writer は 1 単位を ``"...\n"`` の 1 回の append で書き、reader は byte offset を
進めながら **改行で終端した完全な行だけ** を yield し、末尾の改行未満（部分行）は次回まで持ち越す」
規約で組む。これにより writer が途中まで flush した行を reader が途中で食う race が構造的に起きない。
offset を呼び出し側が持ち回ることで、同じ行を二度消費しない（二重表示の防止に直結する）。

## バックヤードチャットの serialize（#1356）

チャットは観測 event の seam（worker-events.jsonl）に**混ぜず**、専用ファイル 2 本で運ぶ:

    host broker ──append──▶ chat.jsonl（質問） ──tail(offset)──▶ persistent worker
    persistent worker ──append──▶ chat-reply.jsonl（応答） ──tail(offset)──▶ host broker

専用ファイルに分離する理由（#1356 意思決定 #1）: セッション終了時に**丸ごと unlink** する
削除を決定論的にするため（worker-events.jsonl の書き換えは tail offset との整合リスクがある）。
``ChatMessage``（質問 echo）は IPC に載せない — host が submit 時に即時表示する（意思決定 #2）。

## TUI 観測 event の serialize（#1352 seam 拡張）

TUI / wire 用の観測 event（``Thinking`` / ``PreMeetingLoaded`` / ``ModelResolved`` /
spine の event）を worker-events.jsonl に **kind 付き 1 行 JSON**（top-level ``"event"`` キー）で追記する。
#3185 より前はこのファイルを ``advice.jsonl`` と呼び、会議中の助言の行（``"event"`` キーの無い行）も
運んでいた。古い session にはその名前で残る（読み戻すことはない）。``"event"`` キーの無い行は壊れた行として扱う。

観測 event は TUI と wire（``--json``）へ合流させるだけで、Slack / meeting chat へは出さない
（``listen._tail_worker_events``）。host が LLM を持たなくなっても desktop の live status
（``status_changed`` / ``pre_meeting_loaded``）と失敗通知が死なないようにするための seam である
（#1352 / #1438）。
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

import click

from doggies.domain.shepherd.events import (
    ModelResolved,
    PreMeetingLoaded,
    ShepherdEvent,
    SpineFailed,
    SpineStarted,
    Thinking,
)
from doggies.domain.shepherd.parsers import _build_pre_meeting_context
from doggies.paths import SESSIONS_DIR, is_link
from doggies.domain.shepherd.types import PreMeetingResult

# host `_listen` 停止用のセンチネル名（#1699）。`doggies shepherd stop` が書き、host が
# ``watch_stop_sentinel`` で検知する（Windows は SIGTERM/SIGINT を asyncio で受けられないため）。
# worker 用 ``confinement.STOP_SENTINEL_FILENAME``（"listen-worker.stop"）と同じ session_dir に
# 置かれるため**別名が必須** — 共用すると host が worker を止める操作（``WindowsWorker.astop()``
# の touch）で host 自身が止まる。
HOST_STOP_SENTINEL_FILENAME = "listen-host.stop"


# 会議後処理の中断要求（#2892）。``doggies shepherd abort`` が書き、会議後処理中の host と
# 議事録・図解の子が別 thread で見る。会議を畳む ``listen-host.stop`` とは別のファイルにし、1 つの目印に
# 1 つの意味だけを持たせる。
POST_MEETING_ABORT_FILENAME = "post-meeting.abort"


def _touch_sentinel(project_dir: Path, session_ts: str, name: str) -> Path:
    """session に目印ファイルを作る（既にあれば更新）。

    session は檻の子が書ける場所なので、ディレクトリの鎖を pin し、最後の名前も symlink / reparse point を
    辿らず・FIFO で待たずに開き、通常のファイルでなければ拒む（host の別ファイルを作らない・書き換えない。#2892）。
    """
    from doggies.commands.session_lock import SessionLockError, _windows_open, pinned_directory

    path = project_dir / SESSIONS_DIR / session_ts / name
    try:
        with pinned_directory(project_dir, SESSIONS_DIR / session_ts) as (directory, pinned_fd):
            if os.name == "nt":
                fd = _windows_open(directory / name, directory=False)  # 作成も含め reparse point を辿らない
            else:
                fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=pinned_fd)
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise SessionLockError("not_a_regular_file")
                os.utime(fd) if os.utime in os.supports_fd else os.utime(directory / name)
            finally:
                os.close(fd)
    except (OSError, SessionLockError) as exc:
        raise click.ClickException(f"停止の目印を書けません: {path}（{exc}）") from exc
    return path


def request_post_meeting_abort(dir: str, session_ts: str) -> Path:
    """``doggies shepherd abort`` の本体（#2892）: 会議後処理の中断ファイルを書く。

    会議後処理中の host と子は、これを見てスタックを RunLog に残し、理由つきの失敗として終わる。
    会議後処理に入る前（録音中）なら何も起きない（host は会議後処理の開始時にこのファイルを消す）。
    """
    project = Path(dir).resolve()
    if not (project / SESSIONS_DIR / session_ts).is_dir() or Path(session_ts).name != session_ts:
        raise click.ClickException(f"listen セッションが見つかりません: {session_ts!r}")
    return _touch_sentinel(project, session_ts, POST_MEETING_ABORT_FILENAME)


def request_listen_stop(dir: str, session_ts: str) -> Path:
    """``doggies shepherd stop`` の本体（#1699）: host 停止センチネルを touch する。

    Windows では SIGTERM 相当が listen プロセスへ届かない（asyncio の signal handler も
    使えない）ため、desktop の「終了」はこの経路で graceful 停止を要求する。listen 側は
    ``_listen`` の polling（``watch_stop_sentinel``）が検知して会議を畳み、post-meeting
    （議事録生成）まで走ってから自然終了する。書いたセンチネルのパスを返す。
    重量級の listen 本体（TUI / Slack / systap）を import せずに済むよう、ここ
    （IPC 契約モジュール）に置く（``shepherd stop`` は停止レイテンシに直結するため）。
    """
    sessions_root = (Path(dir).resolve() / SESSIONS_DIR).resolve()
    session_dir = (sessions_root / session_ts).resolve()
    if session_dir == sessions_root or not session_dir.is_relative_to(sessions_root):
        raise click.ClickException(f"session-ts が不正です: {session_ts!r}")
    if not session_dir.is_dir():
        raise click.ClickException(f"listen セッションが見つかりません: {session_dir}")
    sentinel = session_dir / HOST_STOP_SENTINEL_FILENAME
    sentinel.touch()
    return sentinel


CHAT_READY_FILENAME = "chat.ready"


def request_listen_chat(dir: str, session_ts: str, question: str) -> None:
    """実行中の private chat channel にだけ質問を追記する（#2005）。

    停止後にファイルを再生成しないよう、既存ファイルを r+b で開いて末尾へ書く。
    本文は RunLog / argv（Desktop）へ保存せず、専用 IPC の寿命に閉じる。
    """
    project = Path(dir).resolve()
    root = (project / SESSIONS_DIR).resolve()
    if not root.is_relative_to(project):
        raise click.ClickException("セッションのパスがプロジェクト外です")
    session = (root / session_ts).resolve()
    if not session_ts or Path(session_ts).name != session_ts or session == root or not session.is_relative_to(root):
        raise click.ClickException("session-ts が不正です")
    question = question.strip()
    if not question or len(question) > 10000:
        raise click.ClickException("質問は1〜10000文字で入力してください")
    if not (session / CHAT_READY_FILENAME).is_file() or (session / HOST_STOP_SENTINEL_FILENAME).exists():
        raise click.ClickException("会議チャットは開始前、停止済み、または利用できない状態です")
    from doggies.services.scope_lock import process_alive

    try:
        alive = process_alive(int((session / CHAT_READY_FILENAME).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        alive = False
    if not alive:
        raise click.ClickException("会議チャットのプロセスは終了しています")
    path = session / "chat.jsonl"
    if is_link(path):
        raise click.ClickException("チャットIPCのパスが不正です")
    try:
        with path.open("r+b") as out:
            out.seek(0, 2)
            out.write((chat_question_to_json_line(question) + "\n").encode("utf-8"))
    except OSError as exc:
        raise click.ClickException("会議チャットへ送信できませんでした") from exc


@dataclass
class OffsetTailReader:
    """追記専用 UTF-8 テキストファイルを byte offset で tail し、完全な ``\\n`` 終端行だけを返す。

    ``read_new_lines`` は前回 offset 以降の bytes を読み、最後の改行までを完全行へ分解して返し、
    改行未満の末尾（部分行）は offset を進めずに次回へ持ち越す。これにより writer の途中 flush を
    reader が途中で食う race が起きない。ファイル未作成は空リストを返す（writer がまだ書いていない）。

    UTF-8 マルチバイト文字が改行直前で途切れることは無い（writer は ``"...\\n"`` 単位で append し、
    行内に改行は無いため、完全行の境界＝改行＝バイト境界が常に文字境界に一致する）。
    """

    path: Path
    offset: int = 0

    def read_new_lines(self) -> list[str]:
        if not self.path.exists():
            return []
        with open(self.path, "rb") as f:
            f.seek(self.offset)
            chunk = f.read()
        if not chunk:
            return []
        last_nl = chunk.rfind(b"\n")
        if last_nl == -1:
            # 改行がまだ来ていない（部分行のみ）。offset を進めず次回へ持ち越す。
            return []
        complete = chunk[: last_nl + 1]
        self.offset += len(complete)
        # ``complete`` は必ず ``\n`` で終わるので splitlines() は各行（行末改行なし）を過不足なく返す。
        # 空行（``""`` だけの行）は writer が書かない前提だが、来ても下流が無害に弾くのでそのまま通す。
        return complete.decode("utf-8").splitlines()


async def watch_stop_sentinel(
    session_dir: Path,
    stop: asyncio.Event,
    *,
    sentinel_name: str,
    poll_s: float = 0.5,
) -> None:
    """停止センチネルファイルの出現を検知して ``stop`` を立てる worker 側の polling task（#981 S5b）。

    OffsetTailReader/LineAppender と同じ「mount 越しのファイルで一方向シグナルを送る」IPC 契約の
    3 つ目のプリミティブ（ブール値の到達を検知するだけなので line-atomicity は不要、単純な
    存在チェックで十分）。broker（呼び出し側の停止 API 実装）がこのファイルを書き、worker はここで
    出現を検知して自己終了する。Windows は ``asyncio`` の signal handler が使えず
    （``NotImplementedError``）、かつ confined プロセスが別ユーザーセッションで走るため OS シグナルが
    素通りしない事情で導入したが、worker 側は enforcement を問わず一律でこの polling を走らせる
    （bwrap/seatbelt は SIGTERM で直接止まるためセンチネルは書かれず、この polling は実質不発火）。
    """
    sentinel_path = session_dir / sentinel_name
    while not stop.is_set():
        if sentinel_path.exists():
            stop.set()
            break
        try:
            await asyncio.wait_for(stop.wait(), timeout=poll_s)
        except asyncio.TimeoutError:
            pass


# capture 専用コンテナ（Zoom join 前段）が入室確定を host へ知らせるファイル名（#2201）。
# host はコンテナ内の event を受け取れず、stdout は bridge 実行時に PCM 専用なので行を混ぜられない。
# 停止センチネルと同じ「mount 越しのファイル存在」でブール値だけを運ぶ（向きはコンテナ → host）。
JOIN_CONFIRMED_FILENAME = "join-confirmed"


def mark_join_confirmed(session_dir: Path) -> None:
    """capture 専用コンテナが入室確定（``AudioSourceReady``）で入室確定ファイルを置く（#2201）。"""
    (session_dir / JOIN_CONFIRMED_FILENAME).touch()


class LineAppender:
    """追記専用テキストファイルへ「1 単位 = ``"...\\n"`` の 1 回 append」で書く writer。

    各 append を改行終端の 1 単位で確定させることで、reader 側の完全行 tail と対になる。
    writer 内部に改行を含めないこと（含めると reader が複数行に割る）を呼び出し側が保証する。
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._path.parent.mkdir(parents=True, exist_ok=True)

    def append_line(self, text: str) -> None:
        # text 中の改行は単位境界を壊すので 1 行へ畳む（compact JSON には元から改行は無い）。
        line = text.replace("\n", " ")
        with open(self._path, "a", encoding="utf-8") as f:
            f.write(line + "\n")


def chat_question_to_json_line(question: str) -> str:
    """バックヤードチャットの質問を 1 行 compact JSON にする（chat.jsonl、host→worker。#1356）。"""
    return json.dumps({"question": question}, ensure_ascii=False, separators=(",", ":"))


def chat_question_from_json_line(line: str) -> str:
    """``chat_question_to_json_line`` の逆。壊れた行は ``ValueError``（呼び出し側が skip）。"""
    try:
        data = json.loads(line)
        return str(data["question"])
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise ValueError(f"invalid chat question line: {exc}") from exc


def chat_reply_to_json_line(text: str) -> str:
    """バックヤードチャットの応答を 1 行 compact JSON にする（chat-reply.jsonl、worker→host。#1356）。"""
    return json.dumps({"reply": text}, ensure_ascii=False, separators=(",", ":"))


def chat_reply_from_json_line(line: str) -> str:
    """``chat_reply_to_json_line`` の逆。壊れた行は ``ValueError``（呼び出し側が skip）。"""
    try:
        data = json.loads(line)
        return str(data["reply"])
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise ValueError(f"invalid chat reply line: {exc}") from exc


# ---------------------------------------------------------------------------
# TUI 観測 event ⇄ JSON line（#1352 seam 拡張。worker が書き、host が読み戻す）
# ---------------------------------------------------------------------------


def _pre_meeting_to_payload(result: PreMeetingResult) -> dict:
    # dict の形は domain の ``_build_pre_meeting_context`` が食う形（= schema と同形）に揃える。
    # フィールド列挙は asdict に任せ、手書きの二重管理を持たない。
    if result.context is None:
        return {"context": None, "invalid_response": result.invalid_response}
    return {"context": asdict(result.context), "invalid_response": None}


def _pre_meeting_from_payload(data: dict) -> PreMeetingResult:
    ctx = data.get("context")
    if ctx is None:
        return PreMeetingResult(context=None, invalid_response=data.get("invalid_response"))
    return PreMeetingResult(context=_build_pre_meeting_context(ctx))


def event_to_json_line(event: ShepherdEvent) -> str | None:
    """worker→host seam へ流す event を 1 行 compact JSON にする（対象外の型は ``None``）。

    観測 event は ``{"event": <kind>, ...}`` の kind 付き行にする。
    """
    if isinstance(event, Thinking):
        return json.dumps({"event": "thinking"}, ensure_ascii=False, separators=(",", ":"))
    if isinstance(event, PreMeetingLoaded):
        return json.dumps(
            {"event": "pre_meeting", **_pre_meeting_to_payload(event.result)},
            ensure_ascii=False,
            separators=(",", ":"),
        )
    if isinstance(event, ModelResolved):
        # confined 経路では実モデル名の解決が container 内で起きる。ここで wire しないと
        # host 側の broadcast に届かず、初投稿カードが「既定」表示のまま残る（#409）。
        return json.dumps(
            {"event": "model_resolved", "phase": event.phase, "model": event.model},
            ensure_ascii=False,
            separators=(",", ":"),
        )
    if isinstance(event, SpineStarted):
        # spine 境界（#1909 ②）: broker 経路では pre-meeting / chat の spine は worker 内で走る。
        # ここで運ばないと、host の wire は「worker の中で何が始まったか」を一切知れない。
        return json.dumps({"event": "spine_started", "spine": event.spine}, ensure_ascii=False, separators=(",", ":"))
    if isinstance(event, SpineFailed):
        return json.dumps(
            {"event": "spine_failed", "spine": event.spine, "error": event.error},
            ensure_ascii=False,
            separators=(",", ":"),
        )
    return None


# kind → payload dict から event を組む builder。欠損キー・型不一致は ``KeyError`` /
# ``TypeError`` として素通しし、``event_from_json_line`` が「壊れた行」の ``ValueError`` へ
# 一括で翻訳する（kind ごとに try を書かない）。
_EVENT_BUILDERS: dict[str, Callable[[dict], ShepherdEvent]] = {
    "thinking": lambda _data: Thinking(),
    "pre_meeting": lambda data: PreMeetingLoaded(result=_pre_meeting_from_payload(data)),
    "model_resolved": lambda data: ModelResolved(phase=str(data["phase"]), model=str(data["model"])),
    "spine_started": lambda data: SpineStarted(spine=str(data["spine"])),
    "spine_failed": lambda data: SpineFailed(spine=str(data["spine"]), error=str(data["error"])),
}


def event_from_json_line(line: str) -> ShepherdEvent:
    """``event_to_json_line`` の逆。壊れた行・未知の kind・``"event"`` キーの無い行は ``ValueError``。"""
    try:
        data = json.loads(line)
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid event json line: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"invalid event json line: not an object: {line[:80]!r}")
    kind = data.get("event")
    builder = _EVENT_BUILDERS.get(kind) if isinstance(kind, str) else None
    if builder is None:
        raise ValueError(f"unknown event kind: {kind!r}")
    try:
        return builder(data)
    except (KeyError, TypeError) as exc:
        raise ValueError(f"invalid {kind} event line: {exc}") from exc
