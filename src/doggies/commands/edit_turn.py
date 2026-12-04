"""「対話でプロジェクト内ファイルを最小編集する 1 ターン」の犬非依存な共有ランナー（#1872 / #1947）。

``shepherd correct``（議事録メンテ、#1277）と ``doberman reframe``（文脈メンテ、#1947）は
同じ継続対話モデルで動く: プロジェクト dir を cwd に backend を 1 回開き、``be.turn(prompt)``
を 1 回だけ呼び、``TurnResult.session_id`` を ``turn_completed`` で返す（stateless。会話状態は
Claude 側の session が持つ）。犬 / verb ごとに違うのは次の 4 点だけなので、それ以外
（StageContext・confined 再実行の argv・内容指紋・wire ループ・セッションタイトルの発行）をここに置く。

- **編集対象と更新有無の測り方**: ``settle(runlog)`` で verb が確定し、``turn_completed`` に
  足す payload を返す。RunLog へ verb 固有のイベント（``minutes_changed`` / ``key_context_changed``）
  を残すのもここ
- **前置する文脈**: ``turn_prompt`` は前置済みの user turn（system_prompt は stage .md body のみ、
  の契約を保つ）。前置に LLM 呼び出しが要る verb は async 関数を渡せる（reframe の議事録要点、#2669）
- **wire**: ``dog``（RunLog の犬名）と ``wire``（その犬の ``event_handlers`` モジュール。envelope
  形状と ``PROTOCOL_VERSION`` はそこが持つ）
- **セッションタイトルの源**（#1963）: ``title`` が文字列なら決定論（correct: 対象議事録名）、
  ``None`` なら ``prompt`` から小モデルで生成（reframe）。発行の手順自体は ``chat_title.announce``

犬名を持たない ``commands/`` 直下に置くのは、犬同士が ``commands/{dog}`` を import し合わない
（project ディレクトリのファイルだけで結合する）ため。旧 reframe verb（#1172）が別の犬の chat verb
の private シンボルを借りていた構造（#1870 の評価観点）を、ランナーを共有側へ出すことで断つ。
``tests/commands/test_dog_isolation.py`` が犬間 import 0 件を固定する。
"""

from __future__ import annotations

import hashlib
import inspect
import sys
from collections.abc import Awaitable, Callable, Iterable
from pathlib import Path
from typing import Protocol, TextIO

from rich.console import Console

from doggies.commands import chat_title
from doggies.commands.console_encoding import MARK_WARN
from doggies.domain.common.ports import EffortLevel, PermissionPolicy, TurnResult, current_effort_hint
from doggies.domain.common.telemetry import record_turn_metrics
from doggies.services import confinement
from doggies.services.inflight import (
    clear_marker_best_effort,
    clear_markers_for_session_best_effort,
    write_marker_best_effort,
)
from doggies.services.llm.auth import LONG_LIVED_TOKEN_KEY, LONG_LIVED_TOKEN_SKILL, long_lived_token_warning
from doggies.services.llm.factory import IncompatibleBackendError, resolve as resolve_backend
from doggies.services.llm.ports import StageSpec
from doggies.services.runlog import RunLog, current_runlog


class EditTurnWire(Protocol):
    """犬ごとの JSONL wire seam（``commands/{dog}/event_handlers.py``）が満たす形。

    モジュールをそのまま渡せるよう、関数 3 つだけを要求する。envelope 形状は全犬で同一
    （``{ts, level, stage, event, payload}``）だが、``PROTOCOL_VERSION`` は犬ごとに独立に進む。
    """

    def envelope(self, event: str, payload: dict, *, level: str = "info") -> dict: ...

    def write_jsonl_line(self, out: TextIO, record: dict) -> None: ...

    def stream_started_envelope(self, *, runlog_dir: str) -> dict: ...


class EditStageContext:
    """対話編集 verb の per-call ``StageContext``。

    stage 定義（``StageSpec``）と再開する会話 ID・メモリ利用意図を backend へ渡す。
    verb 固有の道具はサブクラスの ``custom_tools`` が中立な定義として渡す。
    """

    def __init__(
        self,
        *,
        cwd: Path,
        spec: StageSpec,
        backend_name: str,
        resume_session_id: str | None,
        memory_access: str = "none",
    ) -> None:
        self._cwd = cwd
        self._spec = spec
        self._backend_name = backend_name
        self._resume_session_id = resume_session_id
        self._memory_access = memory_access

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

    def permission_policy(self) -> PermissionPolicy:
        return self._spec.permission_policy

    def memory_access(self) -> str:
        return self._memory_access

    def extra_args(self) -> dict[str, str | None]:
        return {}

    def resume_session_id(self) -> str | None:
        return self._resume_session_id

    def output_schema(self) -> dict | None:
        # 対話応答は自由文。構造化出力は要求しない。
        return None

    def env(self) -> dict[str, str]:
        return {}


def confined_turn_argv(
    dog: str,
    verb: str,
    prompt: str,
    resume_session_id: str | None,
    *,
    backend_name: str,
    json_output: bool,
    flags: tuple[str, ...] = (),
) -> list[str]:
    """confined 子として起動する ``doggies <dog> <verb>`` の argv（#1662）。

    project の位置に ``confinement.PROJECT_PLACEHOLDER`` を焼き、enforcement が実行時に
    実パスへ読み替える。verb 固有のフラグ（correct の ``--minutes-path``）は ``flags`` で
    受け、値は **project 相対**で渡す（host の絶対パスを焼くと、enforcement が project を
    別の綴りで見せる実装で壊れる）。``--json`` は host から引き継ぐ: 子の stdout はそのまま
    host の stdout に流れ、desktop はそれを JSONL として読む。
    """
    argv = [dog, verb, confinement.PROJECT_PLACEHOLDER, "--prompt", prompt, *flags, "--backend", backend_name]
    if resume_session_id:
        argv += ["--resume", resume_session_id]
    if json_output:
        argv.append("--json")
    return argv


def fingerprint(path: Path) -> str | None:
    """ファイルの内容指紋（``"<size>:<sha256>"``）を撮る。読めなければ ``None``。

    mtime ではなく内容を見るのは、OneDrive 同期の touch や「同じ内容での書き戻し」を
    更新と誤検知しないため（対象は数十 KB の Markdown なので毎ターン 2 回読んでも安い）。
    ``None`` は「変わらなかった」ではなく「判定不能」を表し、呼び出し側は成功とも失敗とも
    言わない。
    """
    try:
        data = path.read_bytes()
    except OSError:
        return None
    return f"{len(data)}:{hashlib.sha256(data).hexdigest()}"


def snapshot_files(paths: Iterable[Path], *, relative_to: Path) -> dict[str, str] | None:
    """複数ファイルの指紋を project 相対パス → 指紋で撮る。1 つでも撮れなければ ``None``。

    ファイル集合そのものも比較対象になる（新規作成・削除も「更新」として検出できる）。
    """
    out: dict[str, str] = {}
    for p in paths:
        fp = fingerprint(p)
        if fp is None:
            return None
        out[p.relative_to(relative_to).as_posix()] = fp
    return out


def diff_snapshots(before: object | None, after: object | None) -> bool | None:
    """ターン前後の指紋から書き込みの有無を導く。どちらかが撮れていなければ ``None``。"""
    if before is None or after is None:
        return None
    return before != after


def _emit_auth_preflight(emit: Callable[..., None], console: Console, *, backend_name: str, json_output: bool) -> None:
    """長命トークン未設定を、費用の出るターンより**前**に 1 回だけ予告する（#1976）。

    **ターンは止めない** — 未設定でも大半のターンは成功する。回転レースで落ちるのは走らせた
    後なので、走り出す前に知らせないと全損してから初めて気づくことになる。``preflight_warning``
    の語彙は husky chat と同一で、desktop は同じ経路で描く。
    """
    warning = long_lived_token_warning(backend_name=backend_name)
    if warning is None:
        return
    impact, remedy = warning
    emit(
        "preflight_warning",
        {"key": LONG_LIVED_TOKEN_KEY, "skill": LONG_LIVED_TOKEN_SKILL, "impact": impact, "remedy": remedy},
        level="warning",
    )
    if not json_output:
        console.print(f"[yellow]{MARK_WARN} {impact}{remedy}[/]")


def _make_observer(emit: Callable[..., None], inflight: "_Inflight") -> Callable[[dict], None]:
    """``RunLog.observer`` を組む。tool 活動を wire へ流し、session_id をマーカーへ焼く。

    ``RunLog.observer`` は 1 枠なので 2 つの関心をここで束ねる（husky chat の
    ``_make_chat_observer`` と同型）。
    """

    def observe(record: dict) -> None:
        event = record.get("event")
        payload = record.get("payload") or {}
        if event == "session_id":
            inflight.capture_session(payload.get("session_id"))
            return
        # backend が RunLog に記録する tool_use を tool_activity として wire へ転送する。
        # 対象ファイルへの Edit / Write もここに現れ、desktop が「今何をしているか」を出せる。
        if event != "tool_use":
            return
        emit("tool_activity", {"tool": payload.get("tool"), "input_hint": payload.get("input_hint")})

    return observe


class _Inflight:
    """実行中ターンの in-flight マーカーの面倒を 1 か所に閉じる（#1302 / #1999）。

    **アプリ終了・クラッシュ・PC スリープで SIGKILL されたターンは RunLog に終了イベントを
    書けない。** ディスクに残るマーカーだけが「中断された」の証拠になり、``doctor`` はそれを
    読む。マーカーを使わない verb（reframe）は ``reldir=None`` で組み、全メソッドが no-op に
    なる — 呼び出し側に ``if`` を持ち込ませないためで、``run_edit_turn`` の分岐を増やさない。

    読み書きの規則そのものは犬に依存しないので ``services/inflight.py`` が持つ。ここは
    「1 ターンの寿命に合わせて呼ぶ」ぶんだけの薄い層である。
    """

    def __init__(
        self,
        abs_dir: Path,
        reldir: Path | None,
        *,
        prompt: str,
        resume_session_id: str | None,
        warn: Callable[[str], None],
        target: str | None = None,
    ) -> None:
        self._abs_dir = abs_dir
        self._reldir = reldir
        self._prompt = prompt
        self._resume_session_id = resume_session_id
        self._warn = warn
        self._target = target
        self._run_id = ""
        self._session_id: str | None = None

    def begin(self, run_id: str) -> None:
        """ターン開始。resume ターンは、継ぐ会話の古い中断マーカーを先に掃除する。

        再開が始まった時点でそのマーカーは「未再開の中断」ではなくなるため残さない。
        """
        if self._reldir is None:
            return
        self._run_id = run_id
        if self._resume_session_id:
            clear_markers_for_session_best_effort(
                self._abs_dir, self._reldir, warn=self._warn, session_id=self._resume_session_id
            )
        self._write(None)

    def capture_session(self, session_id: object) -> None:
        """backend が init で surface した session_id をマーカーへ焼く（1 度だけ）。

        これが無いと、中断マーカーに再開のとっかかりが残らない。
        """
        if self._reldir is None or not isinstance(session_id, str) or not session_id:
            return
        if self._session_id is not None:
            return
        self._session_id = session_id
        self._write(session_id)

    def settle_ok(self) -> None:
        """正常完了したので消す。残っていれば「中断された」を意味する。"""
        if self._reldir is None:
            return
        clear_marker_best_effort(self._abs_dir, self._reldir, warn=self._warn, run_id=self._run_id)

    def settle_error(self) -> None:
        """失敗時。session_id を掴めていれば残して再開導線に載せる（husky chat と同方針）。

        掴めていない（init 到達前の早期失敗）なら再開のとっかかりが無いので消す。
        """
        if self._reldir is None or self._session_id:
            return
        clear_marker_best_effort(self._abs_dir, self._reldir, warn=self._warn, run_id=self._run_id)

    def _write(self, session_id: str | None) -> None:
        assert self._reldir is not None
        write_marker_best_effort(
            self._abs_dir,
            self._reldir,
            warn=self._warn,
            run_id=self._run_id,
            prompt=self._prompt,
            resume_session_id=self._resume_session_id,
            session_id=session_id,
            target=self._target,
        )


async def _prepare_prompt(turn_prompt: str | Callable[[], str | Awaitable[str]]) -> str:
    """前置済みの user turn を確定する。async 関数なら同じ event loop で待つ。"""
    if not callable(turn_prompt):
        return turn_prompt
    prepared = turn_prompt()
    return await prepared if inspect.isawaitable(prepared) else prepared


async def run_edit_turn(
    *,
    abs_dir: Path,
    spec: StageSpec,
    ctx: EditStageContext,
    dog: str,
    wire: EditTurnWire,
    run_kind: str,
    prompt: str,
    turn_prompt: str | Callable[[], str | Awaitable[str]],
    title: str | None,
    resume_session_id: str | None,
    backend_name: str,
    json_output: bool,
    console: Console,
    settle: Callable[[RunLog], dict[str, object]],
    summarize: Callable[[dict[str, object]], str],
    inflight_reldir: Path | None = None,
    record: Callable[[RunLog, TurnResult, dict[str, object]], None] | None = None,
    inflight_target: str | None = None,
) -> None:
    """backend を 1 回開いて 1 ターン実行し、結果イベントを emit する。

    wire（envelope 形状と event 語彙）は husky chat と同一で、desktop の共有 parser
    （``lib/doggies.ts``）と対話系ラッパー（``lib/chat.ts``）がそのまま読む。失敗は種別を
    問わず ``error`` イベントに載せて終える（backend 解決の capability mismatch は exit 2、
    ターン中の失敗は exit 1）。

    セッションタイトル（#1963）は会話の初回ターンだけ ``session_titled`` で流す。``title`` が
    文字列なら決定論のタイトルとしてそのまま使い（correct: 対象議事録が引数で確定している）、
    ``None`` なら ``prompt``（前置なしの生依頼）から小モデルで生成する（reframe）。生成失敗は
    流さないだけで本体ターンは進む。

    ``inflight_reldir`` を渡した verb は、実行中ターンのマーカー（#1302 / #1999）をその
    ディレクトリへ残す。**アプリ終了・クラッシュ・PC スリープで SIGKILL されたターンは
    RunLog に終了イベントを書けない**ので、ディスクに残るマーカーだけが「中断された」の
    証拠になる（``doctor`` が読む）。渡さない verb（reframe）の挙動は変わらない。
    ``inflight_target`` はターンが編集するファイルの project 相対パスで、マーカーの ``target``
    になる（#3205。Doberman が議事録をしまうとき（``patrol``・``bury``）、修正中の議事録は動かさない）。

    ``record`` を渡した verb は、成功したターンを ``settle`` の結果と合わせて記録する（reframe の
    会話記録、#2591）。記録の失敗でターンを失敗させないのは ``record`` 側の責務。
    """

    def emit(event: str, payload: dict, *, level: str = "info") -> None:
        if json_output:
            wire.write_jsonl_line(sys.stdout, wire.envelope(event, payload, level=level))

    inflight = _Inflight(
        abs_dir,
        inflight_reldir,
        prompt=prompt,
        resume_session_id=resume_session_id,
        warn=lambda m: console.print(f"[yellow]{m}[/]"),
        target=inflight_target,
    )

    observe = _make_observer(emit, inflight)

    with RunLog(cwd=abs_dir, dog=dog, run_kind=run_kind) as runlog:
        if json_output:
            wire.write_jsonl_line(sys.stdout, wire.stream_started_envelope(runlog_dir=str(runlog.dir)))
        else:
            console.print(f"[dim]runlog: {runlog.dir}[/]")
        emit("session_started", {"project_dir": str(abs_dir), "resume_session_id": resume_session_id})

        # Resolve project context under this command's RunLog, before any LLM.
        try:
            prepared_prompt = await _prepare_prompt(turn_prompt)
        except ValueError as exc:
            emit("error", {"message": str(exc)}, level="error")
            emit("session_ended", {"reason": "error"})
            raise SystemExit(1) from exc

        inflight.begin(runlog.run_id)

        _emit_auth_preflight(emit, console, backend_name=backend_name, json_output=json_output)

        # タイトルは observer 設定より前に確定させる（``chat_title.generate`` の docstring）。
        await chat_title.announce(
            emit,
            run_id=runlog.run_id,
            prompt=prompt,
            title=title,
            resume_session_id=resume_session_id,
            cwd=abs_dir,
            backend_name=backend_name,
            warn=lambda m: console.print(f"[yellow]{m}[/]"),
        )
        runlog.observer = observe

        try:
            backend = resolve_backend(spec, ctx=ctx, backend_name=backend_name)
        except IncompatibleBackendError as e:
            # capability mismatch は LLM セッションを開く前に exit 2 で拒否する（factory の failure semantics）。
            emit("error", {"message": str(e)}, level="error")
            emit("session_ended", {"reason": "error"})
            console.print(f"[red]{e}[/]")
            raise SystemExit(2) from e
        try:
            async with backend as be:
                result = await be.turn(prepared_prompt)
        except Exception as e:  # noqa: BLE001 — 失敗種別を問わず wire に error を流して終える
            emit("error", {"message": str(e)}, level="error")
            emit("session_ended", {"reason": "error"})
            inflight.settle_error()
            console.print(f"[red]error: {e}[/]")
            raise SystemExit(1) from e

        inflight.settle_ok()
        extra = settle(runlog)
        if record is not None:
            record(runlog, result, extra)
        record_turn_metrics(current_runlog(), stage=run_kind, metrics=result.metrics)
        emit("turn_completed", {"session_id": result.session_id, "text": result.text, **extra})
        emit("session_ended", {"reason": "completed"})

        if not json_output:
            console.print(result.text)
            console.print(f"[dim]{summarize(extra)}[/]")
            if result.session_id:
                console.print(
                    f"[dim]session: {result.session_id}（続きは --resume {result.session_id} で再開できます）[/]"
                )
