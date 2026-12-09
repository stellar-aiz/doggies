"""``shepherd correct`` CLI エントリ（議事録メンテチャットの 1 ターン実行、#1277）。

継続対話モデル・confined 再実行・wire は ``commands/edit_turn.py`` の共有ランナー（#1872 / #1947）に
載せる。``doberman reframe``（文脈メンテ）との違いは 3 点:

- 編集対象が ``0_KeyContext/`` ではなく、**ユーザーが開いている議事録 1 本**（``--minutes-path``
  で受ける ``1_Communication/Minutes/YYYYMMDD_*.md``）。**対象は毎ターン user turn 先頭で名乗り**、
  本文の前置は対話開始ターンだけ（system_prompt は stage .md body のみ、の契約を保つ）。
  さらに ``write_gate``（``StageContext`` の optional ポート、#1955）で **Edit / Write を
  その 1 本へ機構で閉じる**（#1998）。stage .md の「対象以外を書かない」という自然言語の
  行動規則だけでは、別の会議の議事録が黙って書き換わるのを止められなかった
- ファイル名の変更は Edit / Write で表現できず Bash も持たないため、``minutes_tools`` の
  in-process MCP tool として穴開けする（#1463）。対象パスはターン中に変わりうるので、
  ``MinutesTarget``（可変ハンドル）を tool handler と共有し、after スナップショット・
  ``turn_completed`` の ``minutes_path`` は常に最新パスを指す
- 更新有無は対象 1 本の内容指紋で測り ``turn_completed`` の ``minutes_changed`` に載せる
  （#1382）。リネームは内容が変わらなくても更新（``minutes_changed=true``）として扱う
- **対象外の議事録が変わったターンは黙らせない**（#1998）。gate が入った以上起きないはずの
  状態だが、起きたら ``minutes_offtarget_write``（level=error）を RunLog へ残し
  ``turn_completed`` にも載せる。対象 1 本の指紋しか撮っていなかった頃は、他の議事録を
  壊したターンが「ファイルの変更はありません（未反映）」＝実行不能だったターンと同じ
  表示になっていた

会話 journal は持たない。desktop 側は本文を React state で扱い、再起動に必要な session ID と
現在の議事録パスだけを保存する。過去ターン本文は復元しない（YAGNI）。
ただし**実行中ターンの in-flight マーカー（#1302 / #1999）は残す** — アプリ終了・クラッシュ・
PC スリープで SIGKILL されたターンは RunLog に終了イベントを書けず、ディスクに残るマーカー
だけが「中断された」の証拠になる。
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import sys
import tempfile
from pathlib import Path

from rich.console import Console

from doggies.commands import edit_turn
from doggies.commands.edit_turn import EditStageContext, confined_turn_argv, run_edit_turn
from doggies.commands.shepherd import event_handlers, stages
from doggies.commands.shepherd.minutes_rename import MINUTES_RELDIR
from doggies.commands.shepherd import minutes_mcp
from doggies.commands.shepherd.minutes_tools import (
    MinutesTarget,
    build_minutes_tools,
)
from doggies.domain.common.ports import WriteDenial
from doggies.domain.common.object_types import Rejection
from doggies.domain.common.tags import replace_id
from doggies.domain.shepherd.minutes import MINUTES_TYPE, iter_minutes, object_types, read_minutes_id
from doggies.paths import CORRECTION_INFLIGHT_DIR
from doggies.services import confinement
from doggies.services.project_memory import discovery
from doggies.services.project_registry import canonical_path
from doggies.services.runlog import RunLog

_console = Console()


def _resolve_target_minutes(abs_dir: Path, minutes_path: str) -> Path:
    """``--minutes-path`` を project 内の実在ファイルとして解決する。

    ``1_Communication/Minutes/`` 配下・実在ファイルであることを検証する。project 外を指す、
    または存在しないパスは reject する（desktop 由来の値でも構造的に閉じ込める）。
    """
    candidate = (abs_dir / minutes_path).resolve()
    minutes_root = (abs_dir / MINUTES_RELDIR).resolve()
    if (
        ".." in Path(minutes_path).parts
        or not minutes_root.is_relative_to(abs_dir.resolve())
        or not candidate.is_relative_to(minutes_root)
    ):
        _console.print(f"[red]minutes-path は {MINUTES_RELDIR}/ 配下である必要があります: {minutes_path}[/]")
        sys.exit(1)
    if not candidate.is_file():
        _console.print(f"[red]議事録ファイルが見つかりません: {minutes_path}[/]")
        sys.exit(1)
    return candidate


def _build_turn_prompt(prompt: str, target: Path, project_dir: Path, resume_session_id: str | None) -> str:
    """対象議事録を毎ターン名乗り、本文は対話開始ターンだけ前置する（#1998）。

    **パスの 1 行は resume ターンにも必ず載せる。** 以前は resume なら「Claude session が
    文脈を保持する」として何も前置していなかったが、対象パスが現れるのは初回 user turn の
    1 行だけで、その直後に長い議事録本文が続く。以降のターンで依頼文に別の会議名・日付が
    出てくると、モデルが Glob で別の議事録を選ぶのを止めるものが無かった（#1998 の現象）。
    1 行ぶんのトークンは、対象の取り違えを防ぐ効果に対して十分に安い。

    本文の再前置はしない（session が保持しているものを毎ターン積み直さない）。

    対話開始ターンで本文が読めない場合（削除・権限等）は ``OSError`` をそのまま送出する。
    以前は黙って生 prompt へ degrade しており、stage 側の「前置が無い場合は Read で
    確かめてから作業する」と噛み合って**モデルが自分で議事録を探す**経路になっていた。
    """
    rel = target.relative_to(project_dir).as_posix()
    if resume_session_id is not None:
        return f"# 対象の議事録（{rel}）\n\n# 依頼\n{prompt}"
    body = target.read_text(encoding="utf-8")
    return f"# 対象の議事録（{rel}）\n{body}\n\n# 依頼\n{prompt}"


# このターンが書きうる tool と、そのパス引数のフィールド名。stage の ``tools:`` 宣言
# （``core/dogs/shepherd/correct.md`` = Read / Glob / Grep / Edit / Write）より広く取るのは、
# 宣言が増えたときに gate が静かに素通りしないため（宣言外 tool は ``tool_not_in_stage_scope``
# で別に弾かれるので、ここに余分な名前が在っても害は無い）。
#
# 表を犬側に持つのは、どの tool が書くかを自犬の ``tools:`` 宣言と対応させる必要があるため。同種の表は
# ``backend/claude.py`` の ``_FILE_TOOL_PATH_FIELDS`` にもある（同源化は別 Issue）。
_WRITE_TOOL_PATH_FIELDS = {
    "Write": "file_path",
    "Edit": "file_path",
    "MultiEdit": "file_path",
    "NotebookEdit": "notebook_path",
}

# deny の機械ラベル（RunLog / doctor の語彙）。散文は ``_offtarget_denial`` が作る。
OFFTARGET_WRITE_DENY_REASON = "path_outside_minutes_target"


def _offtarget_denial(attempted: str, target_rel: str) -> str:
    """対象外への書き込みを断るときにモデルへ返す言葉。

    「別のファイルを作って回避しない」を明示するのが要点である。これが無いと、書けないと分かったモデルが
    「では新しい議事録を作ります」と別ファイルを生やして、ユーザーが開いている議事録には
    何も入らないまま「対応しました」と報告する。
    """
    return (
        f"`{attempted}` はこの対話の編集対象ではないため書き込めない。"
        f"このターンで書き換えてよいのは `{target_rel}` の 1 本だけである（ユーザーが desktop で"
        "開いている議事録）。別の議事録・charter・成果物を新たに作ったり書き換えたりして"
        "回避してはならない。対象が違うと思う場合は、書かずにその旨をユーザーへ返して確認すること。"
    )


class _MinutesWriteGate:
    """Edit / Write を対話の対象議事録 1 本へ閉じる ``write_gate``（#1998）。

    ``StageContext`` の optional ポート実装で、PreToolUse hook からツール呼び出しごとに
    呼ばれる（宣言は ``domain/common/ports.py``）。``rename_minutes``（in-process MCP tool）は
    そもそも対象を引数に取らず handler が ``MinutesTarget`` を閉包で持つため、この gate を
    通す必要が無い（``minutes_tools.py`` の不変則）。**同じ強度を Edit / Write にも与える**のが
    本クラスの役目である。

    対象は ``MinutesTarget``（可変ハンドル）越しに読む。リネームが起きたターンでは対象パスが
    差し替わるので、**gate の的も同じターン内で新パスへ追随する**（旧パスへの書き込みは以降
    deny される）。読み取り（Read / Glob / Grep）は縛らない — 他の議事録を参考に読むのは
    正当な作業だからで、閉じるのは書き込みだけである。
    """

    def __init__(self, holder: MinutesTarget, *, project_dir: Path) -> None:
        self._holder = holder
        self._project_dir = project_dir

    def write_gate(self, tool_name: str, tool_input: dict) -> WriteDenial | None:
        field = _WRITE_TOOL_PATH_FIELDS.get(tool_name)
        if field is None:
            return None
        raw = tool_input.get(field)
        if not raw:
            # パスの無い書き込み呼び出しは的を判定できない。判定不能を許可に倒さない
            # （gate は fail-closed。claude backend の path gate と同じ方針）。
            return WriteDenial(
                OFFTARGET_WRITE_DENY_REASON,
                _offtarget_denial("(パス不明)", self._target_rel()),
            )
        try:
            attempted = Path(str(raw))
            if not attempted.is_absolute():
                attempted = self._project_dir / attempted
            resolved = attempted.resolve()
        except OSError:
            resolved = None
        # NFC / NFD の表記差で同じ議事録を拒否しない（#3491）。
        if resolved is not None and canonical_path(resolved) == canonical_path(self._holder.path):
            return None
        return WriteDenial(
            OFFTARGET_WRITE_DENY_REASON,
            _offtarget_denial(self._display(raw, resolved), self._target_rel()),
        )

    def _target_rel(self) -> str:
        with contextlib.suppress(ValueError):
            return self._holder.path.relative_to(self._project_dir).as_posix()
        return self._holder.path.as_posix()

    def _display(self, raw: object, resolved: Path | None) -> str:
        """モデルへ見せる「試みた先」。project 内なら相対、外なら解決結果をそのまま。"""
        if resolved is not None:
            with contextlib.suppress(ValueError):
                return resolved.relative_to(self._project_dir).as_posix()
        return str(raw)


class _CorrectStageContext(EditStageContext):
    """correct 用の ``StageContext``。

    議事録リネームの中立な tool 定義を backend へ渡し、接続部が allow-list 名を作る。
    対象の可変ハンドル ``target`` は tool handler・after スナップショット・
    ``write_gate``（#1998）が共有する。
    """

    def __init__(self, *, cwd: Path, backend_name: str, resume_session_id: str | None, target: MinutesTarget) -> None:
        super().__init__(
            cwd=cwd,
            spec=stages.SHEPHERD_CORRECT,
            backend_name=backend_name,
            resume_session_id=resume_session_id,
            memory_access="write",
        )
        self._target = target
        self._gate = _MinutesWriteGate(target, project_dir=cwd)
        self._state_path: Path | None = None

    def custom_tools(self):
        return build_minutes_tools(self._cwd, self._target)

    def write_gate(self, tool_name: str, tool_input: dict) -> WriteDenial | None:
        """``StageContext`` の optional ポート（#1955）。Edit / Write を対象 1 本へ閉じる。"""
        return self._gate.write_gate(tool_name, tool_input)

    def external_tool(self):
        """Offer the confined minutes operations to a backend that needs stdio tools."""
        if self._state_path is None:
            fd, name = tempfile.mkstemp(prefix="shepherd-correct-target-")
            os.close(fd)
            self._state_path = Path(name)
        return minutes_mcp.launch_tool(self._cwd, self._target.path, self._state_path)

    def sync_target(self) -> None:
        if self._state_path is None:
            return
        try:
            value = self._state_path.read_text(encoding="utf-8")
            if not value:
                return
            relative = Path(value)
            if (
                relative.is_absolute()
                or ".." in relative.parts
                or relative.parts[:2] != MINUTES_RELDIR.parts
                or len(relative.parts) < 3
            ):
                raise ValueError("invalid renamed target")
            target = (self._cwd / relative).resolve()
            if not target.is_relative_to((self._cwd / MINUTES_RELDIR).resolve()) or not target.is_file():
                raise ValueError("renamed target unavailable")
            self._target.path = target
        finally:
            self._state_path.unlink(missing_ok=True)

    def cleanup(self) -> None:
        if self._state_path is not None:
            self._state_path.unlink(missing_ok=True)


def run_correct(
    dir: str,
    prompt: str,
    resume_session_id: str | None = None,
    *,
    minutes_path: str,
    conversation_key: str | None = None,
    backend_name: str = "claude",
    json_output: bool = False,
) -> None:
    """``shepherd correct`` のエントリ。1 ターンだけ実行して session_id を返す。

    ``json_output=True``（CLI ``--json``）では進捗を機械可読 JSONL として stdout に
    流す。人間向け rich 出力は stderr へ退避する（doberman reframe と同じ運用）。
    """
    if json_output:
        global _console
        _console = Console(file=sys.stderr, highlight=False)

    dir_path = Path(dir).resolve()
    if not dir_path.is_dir():
        _console.print(f"[red]directory not found: {dir}[/]")
        sys.exit(1)
    if not prompt.strip():
        _console.print("[red]prompt が空です[/]")
        sys.exit(1)
    target = _resolve_target_minutes(dir_path, minutes_path)
    minutes_rel = target.relative_to(dir_path).as_posix()

    # confined 化（#1662）。host 経路ならここで自分を confined 再実行し、その exit code で終える。
    # 既に confined の中なら ``None`` が返って下の in-process 実行へ落ちる（無限再帰しない）。
    #
    # ``conversation_id`` が要る理由: LLM CLI の session state は ``$CLAUDE_CONFIG_DIR`` =
    # ``{session_tmp}/doggies-claude-home`` に住み、session tmp は run ごとに破棄される（#1552）。
    # **2 ターン目の ``--resume`` はその state を読む**ので、会話に紐づけて残さないと resume が
    # 壊れる（2026-08-07 実測）。
    #
    # **``resume_session_id`` を会話 ID にしてはならない**（実装中に踏んだ）: 1 ターン目はそれが
    # ``None`` なので run ごとの session tmp に state が書かれて破棄され、2 ターン目が引く
    # ``conv-{hash(session_id)}`` は空になる（実測: ``No conversation found with session ID``）。
    # **保存する場所と探す場所が一致しない。**
    #
    # 代わりに ``{project}::{会話キー}`` を会話 ID にする。desktop は「開いている議事録ごとに
    # 1 会話」というモデルなので、1 ターン目から全ターンで同じ値になる。
    #
    # **会話キーは議事録の相対パスではない**（#1998）: リネーム（#1463）でパスが変わると
    # session tmp の hash も変わり、desktop が保持している session_id の ``--resume`` が
    # ``No conversation found with session ID`` で落ちる（リネーム以降、その会話の全ターンが
    # 失敗し続ける）。会話の identity は「どのファイルか」ではなく「いつ開いたどの対話か」なので、
    # **その identity を持っている desktop から ``--conversation-key`` で受ける**
    # （``minutes-correct-chat`` の ``chatKey`` = 開いた時点の相対パスで、リネームでは変わらない）。
    # 未指定（CLI 直叩き・旧 desktop）は従来どおり相対パスへ倒す。
    conversation_key = conversation_key or minutes_rel
    flags = ("--minutes-path", minutes_rel, "--conversation-key", conversation_key)
    rc = confinement.reexec_confined(
        confined_turn_argv(
            "shepherd",
            "correct",
            prompt,
            resume_session_id,
            backend_name=backend_name,
            json_output=json_output,
            flags=flags,
        ),
        project_dir=dir_path,
        backend_name=backend_name,
        conversation_id=f"correct::{dir_path}::{conversation_key}",
    )
    if rc is not None:
        sys.exit(rc)

    asyncio.run(
        _correct(dir_path, prompt, resume_session_id, target=target, backend_name=backend_name, json_output=json_output)
    )


async def _correct(
    abs_dir: Path,
    prompt: str,
    resume_session_id: str | None,
    *,
    target: Path,
    backend_name: str,
    json_output: bool,
) -> None:
    # tool handler（リネーム）・after スナップショット・write_gate が同じ最新パスを見るための共有ハンドル。
    holder = MinutesTarget(target)
    ctx = _CorrectStageContext(
        cwd=abs_dir, backend_name=backend_name, resume_session_id=resume_session_id, target=holder
    )
    before = edit_turn.fingerprint(target)
    before_id = _minutes_id_of(target)
    others_before = _snapshot_other_minutes(abs_dir, target)

    def settle(runlog: RunLog) -> dict[str, object]:
        ctx.sync_target()
        if before_id is not None:
            _keep_minutes_id(runlog, abs_dir=abs_dir, path=holder.path, minutes_id=before_id)
        minutes_rel, changed = _settle_target(runlog, abs_dir=abs_dir, original=target, holder=holder, before=before)
        # RunLog にも同じ事実を残す。「モデルは更新したと言ったがファイルは変わっていない」を
        # 後から events.jsonl だけで追えるようにする（#1382 の調査で欠けていた足跡）。
        runlog.event_sync("minutes_changed", stage="correct", minutes_path=minutes_rel, changed=changed)
        offtarget = _settle_offtarget(runlog, abs_dir=abs_dir, holder=holder, before=others_before)
        # true=書き換わった / false=変わらなかった / null=判定不能（読み取り失敗）。
        return {
            "minutes_path": minutes_rel,
            "minutes_changed": changed,
            # 対象外が書き換わった議事録の project 相対パス（通常は空リスト）。
            "minutes_offtarget": offtarget,
        }

    try:
        await run_edit_turn(
            abs_dir=abs_dir,
            spec=stages.SHEPHERD_CORRECT,
            ctx=ctx,
            dog="shepherd",
            wire=event_handlers,
            run_kind="correct",
            prompt=prompt,
            turn_prompt=lambda: "\n\n".join(
                filter(None, (discovery(abs_dir), _build_turn_prompt(prompt, target, abs_dir, resume_session_id)))
            ),
            # 対象議事録は引数で確定しているので、タイトルは LLM を呼ばず決定論で付ける（#1963）。
            title=f"議事録メンテ: {target.name}",
            resume_session_id=resume_session_id,
            backend_name=backend_name,
            json_output=json_output,
            console=_console,
            settle=settle,
            inflight_reldir=CORRECTION_INFLIGHT_DIR,
            # 修正中の議事録を印に残す。Doberman は議事録をしまうとき（`patrol`・`bury`）これを見て、
            # その議事録を動かさない（#3205）。
            inflight_target=target.relative_to(abs_dir).as_posix(),
            summarize=lambda extra: _changed_note(extra.get("minutes_changed"), str(extra.get("minutes_path"))),  # type: ignore[arg-type]
        )
    finally:
        ctx.cleanup()


def _minutes_id_of(path: Path) -> str | None:
    """ターンの前の議事録の先頭のタグの ID。議事録の ID の形でなければ守る対象にしない（``None``）。"""
    try:
        found = read_minutes_id(path.read_bytes())
    except OSError:
        return None
    owner = object_types().type_for_id(found) if found is not None else None
    return found if owner is not None and owner.name == MINUTES_TYPE else None


def _keep_minutes_id(runlog: RunLog, *, abs_dir: Path, path: Path, minutes_id: str) -> None:
    """ターンの前にあったタグの ID が消えた・変わったら、機械が元の ID に戻す（Issue #92）。

    ID は機械が発行し、機械のほかは書き換えない。段の指示でも変えないと伝えているが、LLM の編集は指示だけでは
    縛れないので、ターンの後に確かめる。戻すのは共有の ``replace_id``（ほかの値と本文のバイト列は変えず、タグを
    型の定義の順に書き直す）。戻したか・戻せなかったかを ``minutes_id_restored`` に残す（ID の値は残さない）。
    ``change`` は何が起きたか（``removed`` / ``changed``）、戻せなかったときの ``reason`` は理由の名前
    （先頭の塊が無い ``no_tag``、ID のほかが型の定義に合わない理由、読めなかった例外名）。
    stellar:debt(scope) ターンが例外で終わったとき（settle が呼ばれない）は戻さない。
    upgrade: 例外の経路でも対象を確かめる
    """
    rel = path.relative_to(abs_dir).as_posix()
    try:
        data = path.read_bytes()  # 改行・BOM を変えずに読み書きする
    except OSError as exc:
        # 対象がしまわれた等で読めない。新しいファイルを作らない。
        runlog.event_sync(
            "minutes_id_restored",
            stage="correct",
            level="warn",
            restored=False,
            reason=type(exc).__name__,
            minutes_path=rel,
        )
        return
    found = read_minutes_id(data)
    if found == minutes_id:
        return
    change = "removed" if found is None else "changed"
    restored = replace_id(data, object_types(), MINUTES_TYPE, minutes_id)
    if isinstance(restored, Rejection):
        runlog.event_sync(
            "minutes_id_restored",
            stage="correct",
            level="warn",
            restored=False,
            change=change,
            reason=restored.reason,
            location=restored.location,
            minutes_path=rel,
        )
        return
    path.write_bytes(restored)
    runlog.event_sync(
        "minutes_id_restored", stage="correct", level="warn", restored=True, change=change, minutes_path=rel
    )


def _snapshot_other_minutes(abs_dir: Path, target: Path) -> dict[str, str] | None:
    """対象**以外**の議事録の指紋を撮る（#1998）。1 つでも読めなければ ``None``（判定不能）。

    ``write_gate`` が入った以上ここが変わることは無いはずだが、「無いはず」を根拠に観測を
    省くと、破れたときに何も残らない（#1382 の教訓そのもの）。
    """
    minutes_root = (abs_dir / MINUTES_RELDIR).resolve()
    if not minutes_root.is_dir():
        return {}
    resolved_target = target.resolve()
    others = sorted(p for p in iter_minutes(abs_dir) if p.resolve() != resolved_target)
    return edit_turn.snapshot_files(others, relative_to=abs_dir)


def _settle_offtarget(
    runlog: RunLog,
    *,
    abs_dir: Path,
    holder: MinutesTarget,
    before: dict[str, str] | None,
) -> list[str]:
    """対象外の議事録が変わっていたら ``minutes_offtarget_write`` を error で残す（#1998）。

    リネームが起きたターンでは対象が動くので、after の除外先は ``holder.path``（新パス）に
    する。旧パスは「消えた」として after 側に現れないため、before との差分にも出てこない。

    返すのは ``turn_completed`` に載せる相対パスの一覧。判定不能（before / after のどちらかが
    撮れなかった）のときは空リストを返し、代わりに ``level="warn"`` で「測れなかった」ことを
    残す — 「変わらなかった」と同じ表示にはしない。
    """
    after = _snapshot_other_minutes(abs_dir, holder.path)
    if before is None or after is None:
        runlog.event_sync(
            "minutes_offtarget_write",
            stage="correct",
            level="warn",
            measured=False,
            detail="対象外の議事録の指紋を撮れなかったため、対象外書き込みの有無を判定できない",
        )
        return []
    changed = sorted(rel for rel, fp in after.items() if before.get(rel) != fp)
    if not changed:
        return []
    # 起きてはならない状態なので error。write_gate（#1998）が入っていて到達したなら gate の穴である。
    runlog.event_sync(
        "minutes_offtarget_write",
        stage="correct",
        level="error",
        measured=True,
        target=holder.path.relative_to(abs_dir).as_posix(),
        paths=changed,
    )
    runlog.mark_failed("minutes_offtarget_write", paths=",".join(changed))
    return changed


def _settle_target(
    runlog: RunLog,
    *,
    abs_dir: Path,
    original: Path,
    holder: MinutesTarget,
    before: str | None,
) -> tuple[str, bool | None]:
    """ターン後の対象パス（project 相対）と更新有無を確定する。

    リネーム（#1463）が起きたターンでは対象が ``holder.path``（新パス）に差し替わっている
    ので、after スナップショットはそこで撮る。**リネームは内容が変わらなくても更新扱い**に
    する: hash 比較だけだと「ファイルの変更はありません（未反映）」と表示され、成功した
    リネームが実行不能だったターンと区別できない（#1382 の表示を逆に誤らせる）。
    """
    renamed_from = original.relative_to(abs_dir).as_posix() if holder.path != original else None
    minutes_rel = holder.path.relative_to(abs_dir).as_posix()
    changed = edit_turn.diff_snapshots(before, edit_turn.fingerprint(holder.path))
    if renamed_from is None:
        return minutes_rel, changed
    runlog.event_sync("minutes_renamed", stage="correct", **{"from": renamed_from, "to": minutes_rel})
    return minutes_rel, True


def _changed_note(changed: bool | None, minutes_rel: str) -> str:
    """人間向け出力の 1 行サマリ（``--json`` なしの CLI 実行時）。"""
    if changed is None:
        return f"{minutes_rel}: 更新の有無を確認できませんでした"
    if changed:
        return f"{minutes_rel}: 更新しました"
    return f"{minutes_rel}: ファイルの変更はありません"
