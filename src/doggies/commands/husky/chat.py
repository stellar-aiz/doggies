"""``husky chat`` — 会話ごとに 1 本の confined セッションプロセス（#2684、epic #2682）。

host（``run_chat``）は起動準備を済ませて自分を檻の中へ再実行する。子は
会話の鍵（``acquire_session_lock``）を寿命で持ち、起動と同時に backend を開いて ``ready`` を流し、
stdin の JSONL を読みながら同じ接続で複数ターン回す。会話の記録は Claude の session と
project 内の ``turns/`` ＋ 会話 1 件の記録（``journal.SESSIONS_RELDIR``）だけ。状態機械・
in-flight マーカー・停止ファイル・窓口は使わない。

stdin（driver → 子。1 行 1 JSON）:

- ``{"type": "prompt", "text": "..."}`` — 1 ターン。順に ``turn()`` へ渡す
- ``{"type": "stop"}`` — まだ送っていない prompt を全部捨て（``turn_stopped stop_result=not_sent``）、
  送信中のターンがあれば ``backend.interrupt()``。何も無ければ無視（RunLog には残す）
- ``{"type": "close"}`` — stop のうえで終了
- stdin の EOF — 「これ以上の入力は無い」。残っている prompt を順にこなしてから終わる
  （``printf '{"type":"prompt",…}\\n' | doggies husky chat …`` の one-shot 利用がそのまま動く）

stdout は既存の wire（``event_handlers``）に ``turn_key`` を足し、``ready``（backend open 完了）／
``prompt_sent``（prompt が CLI に渡った）／``turn_stopped``（送信前の停止）を加えたもの。
``chat_ended`` は会話の終わりに 1 回だけ流れる。ターン中の例外はセッションを終える
（``error`` → ``chat_ended reason=error``、exit 1）。例外なく閉じたら、stdin が開いたままでも exit 0
で終える（``chat_shutdown.exit_after_close``、#3298）。driver は同じ ``--chat-key`` で起動し直せば
記録の ``session_id`` で resume される。Claude の新しい会話は ID を先に決めて ``--session-id`` で渡し、
最初の依頼を送る直前に記録へ書く。書けなければ送らずに止める（#2709）。
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import os
import sys
import threading
import time
import uuid
from collections.abc import AsyncIterator, Callable
from datetime import datetime
from pathlib import Path
from typing import BinaryIO

import click
from doggies.paths import own_binary
from rich.console import Console

from doggies.assets import install_user_skills, resolve_project_type, sweep_project_skills
from doggies.commands import chat_shutdown as shutdown
from doggies.commands import chat_title
from doggies.commands import conversation_history
from doggies.commands.conversation_host import ConversationHost, Turn
from doggies.commands.console_encoding import MARK_WARN
from doggies.commands.tool.plugin_tool import host_relay
from doggies.commands.husky import journal as state
from doggies.commands.husky import resume_journal
from doggies.commands.husky import chat_delete
from doggies.commands.husky import stages

from doggies.commands.husky.event_handlers import codex_auth_method, envelope, stream_started_envelope, write_jsonl_line
from doggies.commands.husky.journal import (
    read_chat_record,
    write_chat_record,
    write_turn_best_effort,
)
from doggies.commands.husky.preflight import (
    auth_preflight,
    bind_preflight,
    deck_preflight,
    plugin_skills_preflight,
    validate_entry,
    INJECTION_DOG,
    PreflightWarning,
)
from doggies.commands.husky.chat_lock import (
    SessionBusy,
    SessionLockError,
    acquire_chat_lock,
    validate_chat_key,
)
from doggies.domain.common.ports import (
    EVENT_TURN_RETRYING,
    EffortLevel,
    PermissionPolicy,
    current_effort_hint,
)
from doggies.domain.common.stamp import folder_stamp
from doggies.services import bind_consent, confinement, plugin_skills
from doggies.services.llm.effort import effort_cli_args
from doggies.services.llm.factory import (
    INJECTED_SKILL_ROOTS,
    preallocates_session_id,
    resolve as resolve_backend,
    supports_injected_skill_roots,
)
from doggies.services.llm.ports import ExternalTool, StageSpec
from doggies.services.project_memory import MemoryOperationError, discovery, require_current_layout
from doggies.services.runlog import RunLog
from doggies.services.husky_office import (
    WithdrawnShims,
    ensure_office_shims,
    office_tool_roots,
    withdraw_legacy_office_shims,
)

_console = Console()

# RunLog の stage。backend 由来のイベント（``session_id`` / ``tool_use`` / ``prompt_sent``）は
# stage ``chat``（``husky-chat`` stage の名前）で来るので、observer はそれだけを拾う。
# 会話の本体（host）の stage は ``chat-host``（#3461）。backend の ``chat`` とは完全一致で区別する。
STAGE = "chat-host"
_BACKEND_STAGE = "chat"

#: 会話を始める前に止める理由の名前（#3296）。RunLog の ``error`` の ``reason``。
PATH_TOO_LONG = "path_too_long"
#: Windows の通常の綴りで作れるフォルダのフルパスの上限（MAX_PATH の 260 から 8.3 のファイル名の 12 と終端の 1）。
_WINDOWS_MAX_DIRECTORY = 247
#: 会話が通常の綴りで固定・作成する記録のフォルダ。
_RECORD_RELDIRS = (state.SESSIONS_RELDIR, state.TURNS_RELDIR, resume_journal.RELDIR)
#: desktop はこの文をそのまま辞書のキーとして英語へ引く（``desktop/src/locales``）。変えるなら辞書も揃える。
_PATH_TOO_LONG_MESSAGE = (
    "会話を始められません。プロジェクトのパスが長すぎます（Windows の 260 文字の上限）。"
    "プロジェクトを浅い場所へ移してください。"
)


def _too_long_path(project_dir: Path) -> tuple[str, int, int] | None:
    """会話の記録のフォルダが作れない深さなら ``("chat_record", 文字数, 上限)``、収まれば ``None``（#3296）。

    記録のファイルは拡張長の綴りで開く（``journal``）が、記録のフォルダの固定と作成（共有の ``session_lock``）は
    通常の綴りのまま扱うので、フォルダを作れる上限（247 文字）がいちばん先に当たる。会話の鍵は Windows では
    プロジェクトの外（利用者の端末内の領域）に置くので、鍵のパスの長さでは止めない（#201）。
    Windows 以外では見ない。
    """
    if os.name != "nt":
        return None
    root = os.path.abspath(project_dir)
    length = max(len(os.path.join(root, reldir)) for reldir in _RECORD_RELDIRS)
    return ("chat_record", length, _WINDOWS_MAX_DIRECTORY) if length > _WINDOWS_MAX_DIRECTORY else None


# 1 行の JSONL（prompt 本文）は asyncio の既定上限（64KiB）を超えうる。
_STDIN_LINE_LIMIT = 64 * 1024 * 1024


# team.md は名簿から取り込んだ、こちら側（自社とパートナー）の人物（#3621）。
_CHARTER_GLOBS = ("[Cc]harter.md", "[Ss]takeholder*", "[Tt]eam.md")
_CHAT_BUSY_MESSAGE = "別の処理がこの会話の状態を使用中です。しばらくしてからもう一度お試しください。"
_LEGACY_MEMORY_MESSAGE = (
    "0_KeyContext/ 配下に memory/ フォルダを作成することは doggies の制約で禁止されています。"
    "memory/ フォルダがあると、犬達が中期メモリだと勘違いして観に行ってしまいます。"
    "犬達が混乱しないように、皆様のご協力をお願いします。"
    "中身を安全に移行してから旧フォルダを削除してください。移行前には削除しないでください。"
)


def chat_tool_roots() -> tuple[Path, ...]:
    """confined 子へ grant する tool root（husky の注入物（``--plugin-dir`` と同源）＋ 在れば office の shim）。

    **「在るものだけ申告する」**のが正しく、実在しない path を grant しても SBPL 上は無害だが、宣言が実態から
    離れると ``doctor`` の出力が嘘をつく。
    """
    return (plugin_skills.managed_plugins_dir(INJECTION_DOG), *office_tool_roots())


def _read_charter_context(project_dir: Path) -> str:
    """初回ターンに基本文脈（charter / stakeholder / team）を前置する（#1156 / #3621）。

    存在するファイルだけ見出し付きで連結する。
    """
    key_context_dir = project_dir / "0_KeyContext"
    if not key_context_dir.is_dir():
        return ""
    parts: list[str] = []
    for pattern in _CHARTER_GLOBS:
        for f in sorted(key_context_dir.glob(pattern)):
            if f.is_file():
                try:
                    parts.append(f"### {f.name}\n{f.read_text(encoding='utf-8')}")
                except OSError:
                    continue
    return "\n\n".join(parts)


def _build_turn_prompt(
    prompt: str,
    project_dir: Path,
    resume_session_id: str | None,
    *,
    stamp: str,
    opened_dirs: tuple[str, ...] = (),
) -> str:
    """時刻・メモリの入口は毎ターン、基本文脈は初回のみuser turnへ前置する。

    ``stamp`` は新しい作業名用の ``YYYYMMDD_HHMM``。モデルに時刻を推測させない。
    メモリはファイル名だけを渡し、関連本文の最新性確認はモデルが必要時に行う。
    stage.mdのみをsystem_promptとする契約を保つ。
    """
    sections = [f"# 現在時刻\n{stamp}（新しい作業フォルダ名の刻印に使う。自分で推測しない）"]
    if resume_session_id is None:
        charter_text = _read_charter_context(project_dir)
        if charter_text:
            sections.append(f"# プロジェクト文脈（0_KeyContext/）\n{charter_text}")
    # Codex inherits the process environment rather than StageContext.env(). Give both
    # providers the current runtime explicitly; a login shell may resolve bare doggies elsewhere.
    sections.append(f"# Doggies実行口\n{own_binary()}\nスキルのスクリプトはこの実行口の `tool exec --python` で呼ぶ。")
    memory = discovery(project_dir)
    if memory:
        sections.append(memory)
    if opened_dirs:
        # 利用者が承認して檻に開いたフォルダ（#2442）。実際に開いたものだけを、毎 turn 伝える（承認は
        # turn の間に起きうる）。用途は言わない — core はそのフォルダが何かを知らない。
        listed = "\n".join(f"- {d}" for d in opened_dirs)
        sections.append(f"# 開いているフォルダ\nプロジェクトの外で読み書きできるフォルダ:\n{listed}")
    sections.append(f"# 依頼\n{prompt}")
    return "\n\n".join(sections)


def _with_office_path(env: dict[str, str]) -> dict[str, str]:
    """``env`` の PATH 先頭へ office ツールの置き場を足す（無ければそのまま）。

    ``base`` に PATH が無いときは ``os.environ`` の PATH を尾に使う（空 PATH で上書きすると、merge 後の
    subprocess から他のコマンドが全て消える）。
    """
    dirs = office_tool_roots()
    if not dirs:
        return env
    merged = dict(env)
    tail = merged.get("PATH", os.environ.get("PATH", ""))
    head = os.pathsep.join(str(d) for d in dirs)
    merged["PATH"] = f"{head}{os.pathsep}{tail}" if tail else head
    return merged


def _with_plugin_skills(runlog: RunLog, report: plugin_skills.DeliveryReport | None, *, backend_name: str) -> StageSpec:
    """husky の stage に、host が写した plugin の skill（``<plugin>:<leaf>``）を候補として足す（#2373）。

    足すのは置き場に実在する名前だけで、plugin 以外の skill は増えない。置き場を読ませる口（能力
    ``injected_skill_roots``）を持たない backend では足さない（#2768）。
    判断（足した名前・置き場に見えなかった名前・足さなかった理由）と host の
    配送の報告を RunLog の ``plugin_skills_delivered`` に残す（名前だけ）。
    """
    report = report if report is not None else plugin_skills.decode(None)
    capable = supports_injected_skill_roots(backend_name)
    added, missing = plugin_skills.candidate_names(report) if capable else ((), ())
    if not capable:
        decision = "backend_lacks_capability"
    elif report.get("outcome") == "failed":
        decision = "delivery_failed"
    else:
        decision = "added" if added else "none"
    runlog.event_sync(
        plugin_skills.DELIVERY_EVENT,
        stage="chat",
        level="warning" if missing or report.get("outcome") == "failed" else "info",
        backend=backend_name,
        decision=decision,
        capability=INJECTED_SKILL_ROOTS,
        added=list(added),
        missing=list(missing),
        report=report,
    )
    if not added:
        return stages.HUSKY_CHAT
    return dataclasses.replace(stages.HUSKY_CHAT, skill_names=tuple(sorted({*stages.HUSKY_CHAT.skill_names, *added})))


def _injected_roots(report: plugin_skills.DeliveryReport | None, backend_name: str) -> tuple[Path, ...]:
    """この turn に Adapter へ渡す v2 plugin の置き場。口（能力）を持たない backend には渡さない（#2768）。"""
    if report is None or not supports_injected_skill_roots(backend_name):
        return ()
    return plugin_skills.injected_roots(report)


def _record_binds(runlog: RunLog, binds: bind_consent.Resolution, *, backend_name: str) -> None:
    """host の bind の判定を RunLog に残す（#2442）。pending / refused / warnings があれば level warning。"""
    noisy = bool(binds.pending or binds.refused or binds.warnings)
    runlog.event_sync(
        bind_consent.RESOLVED_EVENT,
        stage="chat",
        level="warning" if noisy else "info",
        backend=backend_name,
        **binds.to_dict(),
    )


def _run_preflight(
    check: str,
    compute: Callable[[], list[PreflightWarning]],
    emit: Callable[..., None],
    runlog: RunLog,
    *,
    json_output: bool,
) -> None:
    """静かな欠損の予告を 1 項目ぶん走らせ、1 回ずつ流す（#1528）。

    **ターンは止めない** — 欠けていても大半の依頼は通るため。``--json`` では desktop が
    会話バブルに残し、非 ``--json`` では警告色で print する。

    preflight は依頼を積む前に同期で走るので、遅くなればそのまま会話の出だしの待ちになる（#2915）。
    ``preflight_warning`` は wire にしか流れないため、項目ごとの所要と出した警告の ``key`` を RunLog にも刻み、
    ``doctor`` がログだけで辿れるようにする。
    """
    started = time.monotonic()
    warnings = compute()
    runlog.event_sync(
        "preflight_checked",
        stage=STAGE,
        check=check,
        seconds=round(time.monotonic() - started, 3),
        warnings=[warning.key for warning in warnings],
    )
    for warning in warnings:
        emit("preflight_warning", warning.payload(), level="warning")
        if not json_output:
            _console.print(f"[yellow]{MARK_WARN} {warning.impact}{warning.remedy}[/]")


def _entry_failure_message(exc: SessionBusy | MemoryOperationError) -> str:
    if isinstance(exc, SessionBusy):
        return _CHAT_BUSY_MESSAGE
    if exc.reason == "migration_required":
        return _LEGACY_MEMORY_MESSAGE
    raise exc


class ChatRecordError(RuntimeError):
    """会話 ID の記録を守れないので会話を止める（#2709）。``reason`` は RunLog と doctor に出る。"""

    def __init__(self, message: str, *, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


def _new_session_id() -> str:
    """Claude の CLI（``--session-id``）は UUID だけを受け付ける。"""
    return str(uuid.uuid4())


def _warn(message: str) -> None:
    _console.print(f"[yellow]{message}[/]")


@dataclasses.dataclass
class _Turn:
    key: str
    text: str
    stop_requested: bool = False


class _ChatStageContext:
    """``husky chat`` の ``StageContext``。``chat`` と同じ port を、会話の寿命で 1 つだけ持つ。

    ``resume`` は backend を開くとき（``extra_args``）に決まる。
    """

    def __init__(
        self,
        *,
        cwd: Path,
        spec: StageSpec,
        backend_name: str,
        resume_session_id: str | None,
        opened_dirs: tuple[str, ...],
        chat_key: str,
        new_session_id: str | None = None,
        id_preallocated: bool = False,
        injected_skill_roots: tuple[Path, ...] = (),
    ) -> None:
        self._cwd = cwd
        self._spec = spec
        self.backend_name = backend_name
        self._resume_session_id = resume_session_id
        self.new_session_id = new_session_id  # Claude の新しい会話に先に決めた ID（最初の依頼の直前に記録する）
        self._id_preallocated = id_preallocated
        self._opened_dirs = opened_dirs
        self._injected_skill_roots = injected_skill_roots
        self._chat_key = chat_key

    def extra_dirs(self) -> tuple[str, ...]:
        return self._opened_dirs

    def injected_skill_roots(self) -> tuple[Path, ...]:
        """この turn に見せる v2 plugin の置き場（``<plugin>`` dir）。Adapter が自分の口で読ませる（#2768）。"""
        return self._injected_skill_roots

    def cwd(self) -> str:
        return str(self._cwd)

    def model_hint(self) -> str | None:
        return None

    def effort_hint(self) -> EffortLevel | None:
        return current_effort_hint()

    def system_prompt(self) -> str:
        return self._spec.system_prompt

    def allowed_tools(self) -> tuple[str, ...]:
        return self._spec.allowed_tools

    def memory_access(self) -> str:
        return "write"

    def external_tool(self) -> ExternalTool | None:
        if "desk-research" not in self._spec.skill_names or "WebFetch" not in self.allowed_tools():
            return None
        args = (
            ("tool", "husky-research-mcp")
            if getattr(sys, "frozen", False)
            else ("-I", "-m", "doggies.commands.husky.research_fetch")
        )
        return ExternalTool(
            "doggies_research",
            sys.executable,
            args,
            self.cwd(),
            ("fetch_page",),
            read_only=True,
            env_vars=(
                "HTTPS_PROXY",
                "https_proxy",
                "ALL_PROXY",
                "all_proxy",
                "NO_PROXY",
                "no_proxy",
                "SSL_CERT_FILE",
                "SSL_CERT_DIR",
            ),
        )

    def permission_policy(self) -> PermissionPolicy:
        return self._spec.permission_policy

    def extra_args(self) -> dict[str, str | None]:
        return {}

    def resume_session_id(self) -> str | None:
        return self._resume_session_id

    def requested_session_id(self) -> str | None:
        return self.new_session_id

    @property
    def id_given_by_caller(self) -> bool:
        """会話 ID を呼ぶ側が渡している（Claude の ``--session-id`` / ``--resume``）。違う ID の答えは不一致。"""
        return self._id_preallocated and bool(self.new_session_id or self._resume_session_id)

    def output_schema(self) -> dict | None:
        return None

    def env(self) -> dict[str, str]:
        # 許可した実行口・ツールの置き場と会話の鍵を子へ渡す。
        return _with_office_path({"DOGGIES_BIN": own_binary(), "DOGGIES_CHAT_KEY": self._chat_key})


def _read_stdin_lines(
    stream: BinaryIO, loop: asyncio.AbstractEventLoop, queue: asyncio.Queue[bytes | Exception | None]
) -> None:
    """Blocking pipe reader. Keep it daemonized so close cannot hold the process open."""
    try:
        while line := stream.readline(_STDIN_LINE_LIMIT + 1):
            loop.call_soon_threadsafe(queue.put_nowait, line)
            if len(line) > _STDIN_LINE_LIMIT and not line.endswith(b"\n"):
                while tail := stream.readline(_STDIN_LINE_LIMIT + 1):
                    if tail.endswith(b"\n"):
                        break
    except Exception as exc:
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(queue.put_nowait, exc)
    finally:
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(queue.put_nowait, None)


async def _stdin_commands() -> AsyncIterator[dict]:
    """stdin を daemon thread で読み、Windows の継承 pipe でも event loop を塞がない。

    解釈できない行は ``{"type": "invalid", "reason": ...}`` として渡し、読み手が RunLog に残す。
    """
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[bytes | Exception | None] = asyncio.Queue()
    stream = sys.stdin.buffer
    threading.Thread(target=_read_stdin_lines, args=(stream, loop, queue), daemon=True, name="husky-stdin").start()
    while True:
        line = await queue.get()
        if line is None:
            return
        if isinstance(line, Exception):
            raise line
        if len(line) > _STDIN_LINE_LIMIT:
            yield {"type": "invalid", "reason": "line_too_large"}
            continue
        text = line.decode("utf-8", errors="replace").strip()
        if not text:
            continue
        try:
            command = json.loads(text)
        except json.JSONDecodeError:
            yield {"type": "invalid", "reason": "invalid_json"}
            continue
        yield command if isinstance(command, dict) else {"type": "invalid", "reason": "not_an_object"}


class _Chat(ConversationHost):
    """Husky business turn: project context, history and title."""

    def __init__(
        self,
        abs_dir: Path,
        key: str,
        *,
        json_output: bool,
        runlog: RunLog,
        spec: StageSpec,
        ctx: _ChatStageContext,
        session_id: str | None,
        title: str | None,
        force: Callable = shutdown.unmanaged_force,
    ) -> None:
        super().__init__(
            dog="husky",
            key=key,
            log=runlog,
            json_output=json_output,
            session_id=session_id,
            backend_stage=_BACKEND_STAGE,
            envelope=envelope,
            write_wire=write_jsonl_line,
            force=force,
            max_duration_seconds=spec.execution_limits.max_duration_seconds if spec.execution_limits else None,
        )
        self.abs_dir, self.runlog, self.spec, self.ctx, self.title = abs_dir, runlog, spec, ctx, title
        self.announced_session_id = ctx.new_session_id
        self.resume_head: str | None = None
        # 題名を付けるのは開いた時点で再開 ID も題名も無い新規会話だけ。既存の無題会話は無題のまま（#174）。
        self.titles_on_first_prompt = title is None and session_id is None
        self.title_task: asyncio.Task | None = None
        self.codex_auth = "unknown"
        self.codex_quota_stopped = False

    def observe(self, record: dict) -> None:
        stage, event, payload = record.get("stage"), record.get("event"), record.get("payload", {})
        if stage == self.spec.name and event == "codex_auth_preflight":
            self.codex_auth = codex_auth_method(payload.get("reason"))
        elif stage == self.backend_stage and event == "turn_execution_stopped":
            self.codex_quota_stopped = (
                payload.get("provider") == "codex" and payload.get("reason") == "provider_spend_limit"
            )
        super().observe(record)

    def user_error_message(self, error: Exception) -> str:
        if not self.codex_quota_stopped or getattr(error, "reason", None) != "provider_spend_limit":
            return str(error)
        guidance = {
            "api_key": (
                "OpenAI API キーで実行しました。"
                "キーが属する組織・プロジェクトの課金設定と API 利用枠を確認してください。"
            ),
            "cli_login": (
                "Codex CLI のログインで実行しました。"
                "ChatGPT でログインしている場合は、Codex のサブスクリプション利用枠を確認してください。"
            ),
            "unknown": (
                "Desktop の「シークレット設定」で OpenAI API Key の設定を確認してください。"
                "キーを使わない場合は Codex CLI のログインを確認してください。"
            ),
        }
        return f"{error}\n{guidance[self.codex_auth]}"

    def has_turn(self, key: str) -> bool:
        return (self.abs_dir / state.TURNS_RELDIR / f"{key}.json").exists()

    def observe_business(self, event: str, payload: dict, turn: Turn) -> None:
        # provider の再試行の知らせ（#3103）。処理中の表示に出すのは Husky だけなので wire へはここで流す。
        if event == EVENT_TURN_RETRYING:
            self.emit(event, {**payload, "chat_key": self.key, "turn_key": turn.key}, level="warning")
        else:
            super().observe_business(event, payload, turn)

    def mismatch_error(self, response_id: str) -> BaseException:
        return ChatRecordError(
            f"会話 ID が記録と違います（記録: {self.session_id}、応答: {response_id}）",
            reason="session_id_mismatch",
        )

    def write_record(self, session_id: str | None = None) -> OSError | None:
        try:
            write_chat_record(
                self.abs_dir,
                chat_key=self.key,
                session_id=session_id or self.session_id,
                title=self.title,
                backend=self.ctx.backend_name,
            )
        except OSError as exc:
            _warn(f"chat record write failed: {exc}")
            self.event(
                "metadata_write_failed",
                reason="chat_record_write_failed",
                kind=type(exc).__name__,
                can_send=False,
                level="error",
            )
            return exc
        return None

    async def prepare_turn(self, turn: Turn, resume: str | None) -> str:
        if resume:
            try:
                current, _ = resume_journal.head(self.abs_dir, self.key, self.ctx.backend_name, resume)
                if current != self.resume_head:
                    raise ValueError("resume_snapshot_conflict")
            except (OSError, ValueError, KeyError, TypeError) as exc:
                state.diagnostic(
                    "resume_snapshot_restore_failed",
                    chat_key=self.key,
                    error_type=type(exc).__name__,
                    failure_reason=resume_journal.failure_reason(exc),
                )
                raise ChatRecordError(
                    "別の環境で会話が更新されたか、引き継ぎ用記録を確認できません。会話を開き直してください。",
                    reason="resume_snapshot_conflict",
                ) from exc
        return _build_turn_prompt(
            turn.text,
            self.abs_dir,
            resume,
            stamp=folder_stamp(datetime.now()),
            opened_dirs=self.ctx.extra_dirs(),
        )

    def persist_send_intent(self, turn: Turn, session_id: str) -> bool:
        if self.session_id is None:
            if (exc := self.write_record(session_id)) is not None:
                raise ChatRecordError(
                    f"会話の記録を書けません（sessions/{self.key}.json: {exc}）",
                    reason="chat_record_write_failed",
                ) from exc
        return True

    def settle_turn(
        self, turn: Turn, resume: str | None, outcome: str, text: str, reason: str | None
    ) -> tuple[bool, dict]:
        if outcome == "not_sent":
            return False, {"stopped": True}
        # journal の書き込みは返答の後に待たせる区間なので、所要を終了イベントへ載せる（#2915）。
        started = time.monotonic()
        persisted = write_turn_best_effort(
            self.abs_dir,
            warn=_warn,
            run_id=turn.key,
            prompt=turn.text,
            reply="" if outcome == "failed" else text,
            session_id=self.session_id,
            resume_session_id=resume,
            chat_key=self.key,
            stopped=outcome == "stopped",
            stop_reason=turn.limit_name if outcome == "stopped" else None,
        )
        if self.session_id and outcome in ("completed", "stopped"):
            try:
                previous = self.resume_head
                self.resume_head = resume_journal.capture(
                    self.abs_dir, self.key, turn.key, self.ctx.backend_name, self.session_id, previous
                )
                reason = "resume_snapshot_saved" if self.resume_head != previous else "resume_snapshot_unavailable"
                state.diagnostic(reason, chat_key=self.key, turn_key=turn.key)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                state.diagnostic(
                    "resume_snapshot_write_failed",
                    chat_key=self.key,
                    turn_key=turn.key,
                    error_type=type(exc).__name__,
                    failure_reason=resume_journal.failure_reason(exc),
                )
                _warn("会話の引き継ぎ用記録を保存できませんでした。")
        if persisted and self.session_id:
            self.remember_session(turn, self.ctx.backend_name)
        self._title_from_first_prompt(turn, persisted)
        journal_seconds = round(time.monotonic() - started, 3)
        if not self.json_output and outcome != "failed":
            _console.print(text)
        return persisted, {"stopped": outcome == "stopped", "journal_seconds": journal_seconds}

    def _title_from_first_prompt(self, turn: Turn, persisted: bool) -> None:
        """新規会話の最初の依頼が履歴に残ったら、題名を一度だけ決める処理を裏で始める（#182）。

        回答の表示も次の入力も待たせない。答えが返って（停止を含む）履歴に残った依頼だけが対象で、
        会話を異常で終える失敗のターンでは決めない（#174 と同じ）。追加の依頼・再開・既存の無題の会話でも決めない。
        """
        if not self.titles_on_first_prompt:
            return
        self.titles_on_first_prompt = False
        if not persisted or self.closing not in (None, "stdin_closed"):
            return
        self.title_task = chat_title.generate_in_background(
            turn.text,
            cwd=self.abs_dir,
            backend_name=self.ctx.backend_name,
            on_decided=lambda title, source: self._save_title(turn.key, title, source),
        )
        self.background.add(self.title_task)

    def _save_title(self, turn_key: str, title: str, source: str) -> None:
        """決まった題名を保存してから ``chat_titled`` を出す（#182）。保存できなければ無題のまま残す。

        画面と記録を食い違わせない。RunLog には決め方（``source``）だけを残し、依頼文・題名は複製しない。
        """
        self.title = title
        if self.write_record() is None:
            self.runlog.event_sync("chat_titled", stage=STAGE, turn_key=turn_key, source=source)
            self.emit("chat_titled", {"run_id": turn_key, "turn_key": turn_key, "title": title, "source": source})
        else:
            self.title = None


def _confined_chat_argv(
    key: str,
    *,
    backend_name: str,
    json_output: bool,
    plugin_delivery: str,
    bind_resolution: str,
    require_existing: bool = False,
    owner_pid: int,
    conversation_folder: Path | None = None,
) -> list[str]:
    """confined 子として起動する ``husky chat`` の argv。"""
    argv = [
        "husky",
        "chat",
        confinement.PROJECT_PLACEHOLDER,
        "--chat-key",
        key,
        "--backend",
        backend_name,
        *effort_cli_args(),
        "--plugin-delivery",
        plugin_delivery,
        "--bind-resolution",
        bind_resolution,
        "--owner-pid",
        str(owner_pid),
    ]
    if require_existing:
        argv.append("--require-existing")
    if json_output:
        argv.append("--json")
    if conversation_folder is not None:
        argv += ["--conversation-folder", str(conversation_folder)]
    return argv


def _report_withdrawn_shims(result: WithdrawnShims) -> None:
    """旧版の soffice / pdftoppm の shim を取り下げた結果を名前で残す（#2946）。

    出力先は console（desktop は stderr 経由で applog）。会話の RunLog は檻の子が開くので、host が置き場に
    書いた結果はここで残す。何も無ければ黙る（取り下げは端末ごとに 1 回）。目印が無いので残した物（``kept``）は
    毎回同じなので出さず、``doctor env`` の ``legacy_shims`` が名指しする。
    """
    if result["withdrawn"]:
        _warn(f"{MARK_WARN} 使わなくなった資料化ツールの shim を取り下げました: {', '.join(result['withdrawn'])}")
    if result["failed"]:
        _warn(f"{MARK_WARN} 使わなくなった資料化ツールの shim を消せませんでした: {', '.join(result['failed'])}")


def run_chat(
    dir: str,
    *,
    chat_key: str | None,
    backend_name: str,
    json_output: bool,
    require_existing: bool = False,
    plugin_delivery: str | None = None,
    bind_resolution: str | None = None,
    owner_pid: int | None = None,
    conversation_folder: str | None = None,
) -> None:
    """``husky chat`` のエントリ。host は preflight → 檻へ再実行、子は会話を 1 本回して終わる。"""
    if json_output:
        global _console
        _console = Console(file=sys.stderr, highlight=False)
    dir_path = validate_entry(dir, None)
    try:
        key = validate_chat_key(chat_key) if chat_key else state.new_chat_key()
    except SessionLockError as exc:
        raise click.ClickException(f"--chat-key の形が不正です（{exc}）") from exc
    owner_pid = shutdown.isolate_process(owner_pid if confinement.is_confined() else None)

    agent_id = stages.HUSKY_CHAT.agent_id
    project_type = resolve_project_type(dir_path)
    # skills / plugin の配送 / bind の判定は host の責務（#1565 / #2373 / #2442）。子は結果を argv で受ける。
    install_user_skills(agent_id, project_type, backend_name=backend_name)
    sweep_project_skills(dir_path, agent_id, project_type, backend_name=backend_name)
    if confinement.is_confined():
        plugin_report = plugin_skills.decode(plugin_delivery)
        binds = bind_consent.decode(bind_resolution, project_dir=dir_path)
    else:
        plugin_report = plugin_skills.deliver()
        binds = bind_consent.resolve(dir_path)
        _report_withdrawn_shims(withdraw_legacy_office_shims())

    ensure_office_shims()
    # 檻の一時領域は会話ごと（D3）。Claude の記録はこの会話のものだけが同居する。
    conversation_id = chat_delete.conversation_id(dir_path, key)
    # 檻が会話に使うフォルダ（Issue #371）。子はここに続きに使えるセッションの目印を置く。
    folder = None if confinement.is_confined() else confinement.conversation_session_tmp(conversation_id)
    with host_relay(dir_path, conversation_id, bound=tuple(binds.opened), warn=lambda m: _warn(f"{MARK_WARN} {m}")):
        rc = confinement.reexec_confined(
            _confined_chat_argv(
                key,
                require_existing=require_existing,
                backend_name=backend_name,
                json_output=json_output,
                plugin_delivery=plugin_skills.encode(plugin_report),
                bind_resolution=bind_consent.encode(binds),
                owner_pid=owner_pid,
                conversation_folder=folder,
            ),
            project_dir=dir_path,
            backend_name=backend_name,
            tool_roots=chat_tool_roots(),
            conversation_id=conversation_id,
            bind_roots=binds.roots(),
        )
    if rc is not None:
        # 会話用フォルダは保存済みなら消す。次に開くとプロジェクト側の記録から書き戻す（#3364）。
        chat_delete.release_conversation_tmp(dir_path, key, backend_name)
        sys.exit(rc)

    try:
        asyncio.run(
            _chat(
                dir_path,
                key,
                backend_name=backend_name,
                json_output=json_output,
                plugin_report=plugin_report,
                binds=binds,
                commands=_stdin_commands(),
                require_existing=require_existing,
                force=lambda: shutdown.kill_tree(owner_pid),
                conversation_folder=Path(conversation_folder) if conversation_folder else None,
            )
        )
    except (SessionBusy, MemoryOperationError) as exc:
        # 起動前の例外は wire に出ていない。``WireErrorCommand`` 経由で理由を届ける（#2436, #2545）。
        raise click.ClickException(_entry_failure_message(exc)) from exc
    # 会話は例外なく閉じ、後始末も済んだ。標準入力が開いたままでも 0 で終える（#3298）。
    shutdown.exit_after_close()


def _open_history(
    abs_dir: Path, key: str, record: dict, backend: str, folder: Path | None, runlog: RunLog
) -> tuple[tuple[conversation_history.SourceTurn, ...] | None, str | None, int]:
    """この端末のセッションで続けるか、履歴から再構築するか（Issue #371）。返すのは（添える履歴, 再開, ターン数）。

    判定は鍵を取った後の最新の記録で行う。再構築するなら記録のセッションは使わず、新しいセッションを始める。
    """
    session_id = record.get("session_id")
    if not record:
        return None, None, 0  # 新しい会話。履歴を読みに行かない（#174 AC-1）
    turn_keys = state.turn_keys(abs_dir, key)
    reason = conversation_history.rebuild_reason(folder, backend=backend, session_id=session_id, turn_keys=turn_keys)
    if session_id and reason in (conversation_history.LOCAL_SESSION_MISSING, conversation_history.LOCAL_SESSION_STALE):
        # stellar:debt(scope) 旧方式の全量保存が残っていれば、従来どおり書き戻して続ける。
        # upgrade: AC-6 の比較の後、全量保存と一緒にこの分岐を撤去する。
        with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
            if resume_journal.head(abs_dir, key, backend, session_id)[0] is not None:
                reason = None
    if reason is None:
        return None, session_id, len(turn_keys)
    try:
        history = state.history_turns(abs_dir, key)
    except conversation_history.HistoryError as exc:
        runlog.event_sync("history_rebuild_refused", stage=STAGE, chat_key=key, reason=exc.reason, rebuild=reason)
        raise click.ClickException(str(exc)) from exc
    runlog.event_sync("history_rebuild", stage=STAGE, chat_key=key, reason=reason, turn_count=len(history))
    return history, None, len(turn_keys)


async def _chat(  # noqa: C901 — 起動（鍵・記録・preflight）→ 会話 → 終了理由を 1 本の流れで読めるようにしている
    abs_dir: Path,
    key: str,
    *,
    backend_name: str,
    json_output: bool,
    plugin_report: plugin_skills.DeliveryReport | None,
    binds: bind_consent.Resolution | None,
    commands: AsyncIterator[dict],
    require_existing: bool = False,
    force: Callable = shutdown.unmanaged_force,
    conversation_folder: Path | None = None,
) -> None:
    """檻の子の本体。1 RunLog = 1 会話。鍵を取れなければ ``SessionBusy`` のまま呼び手へ返す。"""
    with RunLog(cwd=abs_dir, dog="husky", run_kind="chat") as runlog:
        try:
            require_current_layout(abs_dir)
            # 記録のフォルダが上限に収まらない深さなら、鍵を取る前（LLM の前）に理由を出して止める（#3296）。
            too_long = _too_long_path(abs_dir)
            if too_long is not None:
                target, length, limit = too_long
                runlog.event_sync(
                    "error",
                    stage=STAGE,
                    kind=PATH_TOO_LONG,
                    reason=PATH_TOO_LONG,
                    target=target,
                    path_chars=length,
                    path_limit=limit,
                )
                raise click.ClickException(_PATH_TOO_LONG_MESSAGE)
            with acquire_chat_lock(abs_dir, key):
                try:
                    record = read_chat_record(abs_dir, key) or {}
                    if require_existing and not record:
                        raise ValueError("chat_record_missing")
                    if record.get("deleting"):
                        raise ValueError("chat_deleting")
                    if record.get("backend") is not None and record["backend"] != backend_name:
                        raise ValueError("chat_backend_mismatch")
                except (ValueError, OSError, state.JournalError) as exc:
                    runlog.event_sync(
                        "error",
                        stage=STAGE,
                        kind=type(exc).__name__,
                        reason=str(exc)
                        if str(exc) in {"chat_record_missing", "chat_deleting"}
                        else "chat_record_unreadable",
                    )
                    raise click.ClickException(f"会話の記録を読めません（sessions/{key}.json: {exc}）") from exc
                if not record:
                    try:
                        write_chat_record(abs_dir, chat_key=key, session_id=None, title=None, backend=backend_name)
                    except OSError as exc:
                        runlog.event_sync(
                            "error", stage=STAGE, kind=type(exc).__name__, reason="chat_record_write_failed"
                        )
                        raise click.ClickException(f"会話の記録を書けません（sessions/{key}.json: {exc}）") from exc
                history, session_id, turn_count = _open_history(
                    abs_dir, key, record, backend_name, conversation_folder, runlog
                )
                # Claude の新しい会話は ID を先に決め、最初の依頼の直前に記録してから送る（#2709）
                id_preallocated = preallocates_session_id(backend_name)
                new_session_id = _new_session_id() if id_preallocated and not session_id else None
                spec = _with_plugin_skills(runlog, plugin_report, backend_name=backend_name)
                binds = binds if binds is not None else bind_consent.decode(None, project_dir=abs_dir)
                ctx = _ChatStageContext(
                    cwd=abs_dir,
                    spec=spec,
                    backend_name=backend_name,
                    resume_session_id=session_id,
                    opened_dirs=tuple(binds.opened),
                    chat_key=key,
                    new_session_id=new_session_id,
                    id_preallocated=id_preallocated,
                    injected_skill_roots=_injected_roots(plugin_report, backend_name),
                )
                chat = _Chat(
                    abs_dir,
                    key,
                    json_output=json_output,
                    runlog=runlog,
                    spec=spec,
                    ctx=ctx,
                    session_id=session_id,
                    title=record.get("title"),
                    force=force,
                )
                chat.history, chat.folder, chat.turn_count = history, conversation_folder, turn_count
                # 再構築した既存の会話は新規ではない。無題のまま続ける（#174）
                chat.titles_on_first_prompt = chat.titles_on_first_prompt and history is None
                if json_output:
                    write_jsonl_line(sys.stdout, stream_started_envelope(runlog_dir=str(runlog.dir)))
                else:
                    _console.print(f"[dim]runlog: {runlog.dir}[/]")
                chat.emit(
                    "chat_started",
                    {"project_dir": str(abs_dir), "chat_key": key, "resume_session_id": chat.session_id},
                )
                runlog.event_sync(
                    "chat_opened",
                    stage=STAGE,
                    chat_key=key,
                    resumed=chat.session_id is not None,
                    titled=chat.title is not None,
                    rebuilt=history is not None,
                )
                _record_binds(runlog, binds, backend_name=backend_name)
                preflight_started = time.monotonic()
                checks: tuple[tuple[str, Callable[[], list[PreflightWarning]]], ...] = (
                    ("auth", lambda: auth_preflight(backend_name=backend_name)),
                    ("deck", lambda: deck_preflight(backend_name=backend_name)),
                    ("plugin_skills", lambda: plugin_skills_preflight(plugin_report, backend_name=backend_name)),
                    ("bind", lambda: bind_preflight(binds, abs_dir, backend_name=backend_name)),
                )
                for check, compute in checks:
                    _run_preflight(check, compute, chat.emit, runlog, json_output=json_output)
                runlog.event_sync(
                    "preflight_completed", stage=STAGE, seconds=round(time.monotonic() - preflight_started, 3)
                )
                runlog.observer = chat.observe

                # stdin は backend を開いている間も読む（``ready`` 前の prompt + stop は送らずに止める。AC-2）。
                reader = asyncio.create_task(chat.read(commands), name="stdin")
                reader.add_done_callback(chat.reader_done)
                await asyncio.sleep(0)
                opened_at = time.monotonic()
                try:
                    if chat.session_id:
                        try:
                            chat.resume_head = resume_journal.restore(abs_dir, key, backend_name, chat.session_id)
                            snapshot_reason = (
                                "resume_snapshot_restored" if chat.resume_head else "resume_snapshot_unavailable"
                            )
                            state.diagnostic(snapshot_reason, chat_key=key)
                        except (OSError, ValueError, KeyError, TypeError) as exc:
                            if str(exc) == "provider_home_unavailable":
                                chat.resume_head, _ = resume_journal.head(abs_dir, key, backend_name, chat.session_id)
                                state.diagnostic("resume_snapshot_unavailable", chat_key=key)
                            else:
                                state.diagnostic(
                                    "resume_snapshot_restore_failed",
                                    chat_key=key,
                                    error_type=type(exc).__name__,
                                    failure_reason=resume_journal.failure_reason(exc),
                                )
                                raise click.ClickException(
                                    "引き継ぎ用記録が競合または破損しているため、会話を続けられません。"
                                ) from exc
                    async with resolve_backend(spec, ctx=ctx, backend_name=backend_name) as backend:
                        runlog.event_sync(
                            "backend_opened",
                            stage=STAGE,
                            seconds=round(time.monotonic() - opened_at, 3),
                            resumed=chat.session_id is not None,
                        )
                        await asyncio.sleep(0)
                        if not chat.closing:
                            chat.emit("ready", {"session_id": chat.session_id, "resumed": chat.session_id is not None})
                        await chat.serve(backend)
                        if chat.closing == "turn_failed":
                            raise chat.last_error or RuntimeError("turn_failed")
                        closing_at = time.monotonic()
                    # SDK の ``close()`` は 5 秒待ちが起きうる（AC-6 で回数を測る）。
                    runlog.event_sync("backend_closed", stage=STAGE, seconds=round(time.monotonic() - closing_at, 3))
                    if chat.session_id and chat.resume_head:
                        try:
                            chat.resume_head = resume_journal.capture(
                                abs_dir,
                                key,
                                state.new_turn_key(),
                                backend_name,
                                chat.session_id,
                                chat.resume_head,
                            )
                            state.diagnostic("resume_snapshot_saved", chat_key=key)
                        except (OSError, ValueError, KeyError, TypeError) as exc:
                            state.diagnostic(
                                "resume_snapshot_write_failed",
                                chat_key=key,
                                error_type=type(exc).__name__,
                                failure_reason=resume_journal.failure_reason(exc),
                            )
                            _warn("会話の引き継ぎ用記録を保存できませんでした。")
                except Exception as exc:  # noqa: BLE001 — 失敗種別を問わず wire に error を流して終える
                    message = chat.user_error_message(exc)
                    chat.finish("error", error=exc, error_message=message)
                    _console.print(f"[red]error: {message}[/]")
                    raise SystemExit(1) from exc
                finally:
                    reader.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await reader
                    # 会話の終了を題名の要約で待たせない。打ち切っても代替の題名は保存される（#182 AC-4）。
                    if chat.title_task is not None and not chat.title_task.done():
                        chat.title_task.cancel()
                    await chat.finish_background()
                assert chat.closing is not None
                chat.finish(chat.closing)
        except BaseException as exc:
            runlog.event_sync("error", stage=STAGE, kind=type(exc).__name__, reason="chat_failed", chat_key=key)
            raise
