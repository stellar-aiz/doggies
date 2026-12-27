"""``doggies tool <plugin>:<name> [args...]`` — plugin の host 道具を封筒で動かす（#2441、#2421 子 ③a）。

core は「開発」を知らない（#2421 意思決定 9・13）。道具の実体は plugin の ``tools/<name>.py`` で、core が
持つのは **口**（この module）・**承認**（呼び出しごと・引数つき。意思決定 15）・**封筒**
（``request.json`` / ``result.json``。意思決定 18）・**RunLog** だけ。道具は檻の外で、利用者の端末と
環境をそのまま受け取って動く（stdin / stderr を継承、env は host のまま。利用者の ``gh`` ログインや
ssh agent を使うために host に置いている）。stdout だけは RunLog に写し、core の stdout は結果の 1 行
（``tool_result`` の envelope）に保つ。

経路は 2 つ（意思決定 13）: 利用者が project のフォルダで手で叩く（host 経路。承認は道具名の直後の ``--yes`` か
TTY の y/N。#2659）と、檻の中の犬が turn の途中で頼む中継（③b、#2451。``is_confined()`` が真なら
``services/tool_relay`` で host に封筒を置き、host の ``RelayServer`` が利用者の事前の許可
（``services/tool_grants``）だけで判定して動かす）。
どちらの経路でも道具は **host 自身の一時 dir** で動く（犬が書ける session tmp を道具の入出力にしない）。
"""

from __future__ import annotations

import contextlib
import functools
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import warnings
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import click

from doggies import __version__
from doggies.commands.approval import ApprovalRefused, obtain_approval, yes_option
from doggies.commands.jsonl_wire import write_utf8_line
from doggies.paths import own_binary
from doggies.services import confinement, tool_grants, tool_relay
from doggies.services.bind_consent import project_key
from doggies.services.ca_bundle import exec_python_ca_bundle
from doggies.services.jsonl_envelope import envelope
from doggies.services.plugin_store import PluginEntry, assessed_entries
from doggies.services.project_registry import is_project_dir
from doggies.services.runlog import RunLog

#: 封筒の版（``request.json`` / ``result.json`` の ``version``）。
ENVELOPE_VERSION = 1

#: RunLog の ``dog``（``~/.doggies/logs/projects/<案件キー>/tool/``）と events の ``stage``。
TOOL = "tool"

#: plugin 名・道具名として受け付ける形。RunLog の dir 名（``{plugin}-{tool}``）に入るので、path の区切りや ``..`` を
#: 含む名前（檻の中の犬が request に書ける）をここで落とす。
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def _valid_name(name: str) -> bool:
    return bool(_NAME_RE.match(name)) and ".." not in name


#: RunLog の dir に写すファイル。``tool_stdout.log`` は道具の stdout（stderr は端末に流れるので無い）。
REQUEST_FILE = "request.json"
RESULT_FILE = "result.json"
STDOUT_LOG = "tool_stdout.log"


def plugin_tool_command(spec: str) -> click.Command:
    """``<plugin>:<name>`` に対応する click command。core のオプションは道具名の直後の ``--yes`` だけで、最初の
    道具の引数より後ろは全部 ``args``（``allow_interspersed_args=False``。末尾の ``--yes`` は道具の引数になる）。"""

    @click.command(
        spec,
        context_settings={"ignore_unknown_options": True, "allow_interspersed_args": False},
        help=f"plugin の host 道具 {spec} を、承認のうえ檻の外で動かす（#2441）。--yes は道具名の直後にだけ置ける。",
    )
    @yes_option
    @click.argument("args", nargs=-1, type=click.UNPROCESSED)
    def command(yes: bool, args: tuple[str, ...]) -> None:
        sys.exit(run_plugin_tool(spec, args, yes=yes))

    return command


def _emit(event: str, payload: dict[str, Any], *, level: str = "info") -> None:
    write_utf8_line(sys.stdout, json.dumps(envelope(event, payload, level=level, stage=TOOL), ensure_ascii=False))


class _Refused(Exception):
    """起動しない理由（``reason`` は RunLog / envelope の語彙、``message`` は人向け）。"""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message


def _refuse(runlog: RunLog | None, plugin: str, tool: str, reason: str, message: str) -> int:
    """起動しなかった理由を stdout の envelope と stderr に出し、RunLog があれば ``tool_refused`` も残す。exit 2。"""
    if runlog is not None:
        runlog.event_sync("tool_refused", stage=TOOL, id=runlog.run_id, plugin=plugin, tool=tool, reason=reason)
        runlog.mark_failed(reason)
    click.echo(f"doggies tool {plugin}:{tool}: {message}", err=True)
    payload = {"id": runlog.run_id if runlog else None, "plugin": plugin, "tool": tool, "reason": reason}
    _emit("tool_refused", payload, level="warning")
    return 2


@dataclass(frozen=True)
class _Resolved:
    entry: PluginEntry
    run: str
    run_abs: Path


def _resolve(plugin: str, tool: str) -> _Resolved:
    """installed な plugin の宣言から道具の実体を引く。無ければ ``_Refused``。"""
    entry = next((e for e in assessed_entries() if e.name == plugin and e.status == "installed"), None)
    if entry is None:
        raise _Refused("plugin_not_installed", f"plugin {plugin} は installed ではありません")
    declared = entry.tools().get(tool)
    if declared is None:
        raise _Refused("tool_not_declared", f"plugin {plugin} は道具 {tool} を宣言していません")
    run = declared["run"]
    return _Resolved(entry, run, (entry.path / run).resolve())


def _envelope(
    plugin: str, tool: str, args: list[str], project: Path, *, request_id: str, called_from: str, bound: list[str]
) -> dict[str, Any]:
    """``request.json`` の封筒（意思決定 18）。``session_tmp`` は ``_invoke`` が一時 dir を作ってから埋める。"""
    return {
        "version": ENVELOPE_VERSION,
        "id": request_id,
        "plugin": plugin,
        "tool": tool,
        "args": args,
        "called_from": called_from,
        "project_dir": str(project),
        "session_tmp": None,
        "bound": bound,
        "doggies": {"version": __version__, "os": sys.platform},
    }


def _emit_result(plugin: str, tool: str, result: dict[str, Any]) -> int:
    """結果の 1 行（``tool_result``）を stdout に出す。exit: ok=0 / 失敗=1。"""
    ok = bool(result.get("ok"))
    _emit(
        "tool_result",
        {
            "id": result.get("id"),
            "plugin": plugin,
            "tool": tool,
            "ok": ok,
            "message": str(result.get("message", "")),
            "outputs": result.get("outputs") if isinstance(result.get("outputs"), dict) else {},
        },
    )
    return 0 if ok else 1


def run_plugin_tool(spec: str, args: tuple[str, ...], *, yes: bool = False) -> int:
    """``<plugin>:<name>`` を解決し、承認を取り、封筒で動かして結果を 1 行返す。exit: ok=0 / 失敗=1 / 拒否=2。"""
    plugin, _, tool = spec.partition(":")
    project = Path.cwd()
    if not is_project_dir(project):
        message = f"{project} は project ではありません（project のフォルダで叩いてください）"
        return _refuse(None, plugin, tool, "project_required", message)
    if not (_valid_name(plugin) and _valid_name(tool)):
        return _refuse(None, plugin, tool, "spec_invalid", f"道具は <plugin>:<name> の形で指定してください: {spec!r}")
    with RunLog(cwd=project, dog=TOOL, run_kind=f"{plugin}-{tool}") as runlog:
        refuse = functools.partial(_refuse, runlog, plugin, tool)
        if confinement.is_confined():
            return _run_via_relay(runlog, plugin, tool, list(args), project)
        try:
            resolved = _resolve(plugin, tool)
        except _Refused as exc:
            return refuse(exc.reason, exc.message)
        entry = resolved.entry
        # 承認の表示（stderr）。core は道具が何をするか知らないので文言は汎用。
        link = f" → {entry.link_target}" if entry.link_target else ""
        click.echo(
            f"plugin {entry.name} {entry.version or ''} の道具 {tool} を、あなたの権限で host（檻の外）で動かします。\n"
            f"  plugin: {entry.path}（{entry.kind}{link}, revision {(entry.revision or '-')[:12]}）\n"
            f"  run:    {resolved.run}（{resolved.run_abs}）\n"
            f"  args:   {list(args)}\n"
            f"  project: {project}\n"
            "  道具は利用者の gh / git / 環境変数をそのまま使います。中身を信頼できるときだけ y を押してください。",
            err=True,
        )
        try:
            approved_by = obtain_approval("この道具を動かしますか?", yes=yes)
        except ApprovalRefused as exc:
            return refuse(exc.reason, exc.message)
        request = _envelope(
            entry.name, tool, list(args), project, request_id=runlog.run_id, called_from="host", bound=[]
        )
        result = _invoke(runlog, resolved, request, approved_by=approved_by)
    return _emit_result(entry.name, tool, result)


def _run_via_relay(runlog: RunLog, plugin: str, tool: str, args: list[str], project: Path) -> int:
    """檻の中（③b、#2451）: host に封筒を置いて答えを待つ。承認は host が事前の許可で判定する。"""
    session_tmp = tool_relay.cage_session_tmp()
    if session_tmp is None:
        return _refuse(runlog, plugin, tool, "relay_not_available", "檻の session tmp（TMPDIR）が分かりません")
    request = _envelope(
        plugin, tool, args, project, request_id=tool_relay.new_request_id(), called_from="cage", bound=[]
    )
    # ``relay`` は host が目印に書いた pid 等（無ければ None）。doctor が「待ち受けが居たか」を見分ける材料。
    runlog.event_sync(
        "tool_relayed", stage=TOOL, run_id=runlog.run_id, relay=tool_relay.relay_marker(session_tmp), **request
    )
    result, refused = tool_relay.request_via_relay(session_tmp, request)
    if refused is not None:
        return _refuse(runlog, plugin, tool, str(refused.get("reason", "relay_error")), str(refused.get("message", "")))
    assert result is not None
    ok = bool(result.get("ok"))
    if not ok:
        runlog.mark_failed("tool_failed")
    outputs = result.get("outputs")
    runlog.event_sync(
        "tool_finished",
        stage=TOOL,
        id=request["id"],
        ok=ok,
        outputs_keys=sorted(outputs) if isinstance(outputs, dict) else [],
        relayed=True,
    )
    return _emit_result(plugin, tool, {**result, "id": request["id"]})


@contextlib.contextmanager
def host_relay(
    project: Path, conversation_id: str, *, bound: tuple[str, ...], warn: Callable[[str], None]
) -> Iterator[None]:
    """host 経路の turn の間だけ、檻の中の犬からの道具の依頼の中継を起こす（#2451。``husky chat`` が囲む）。

    ``run_chat`` は confined 子からも再入する（``reexec_confined`` が ``None`` を返す経路）ので、檻の中では起こさない。
    会話ごとの session tmp を持たない enforcementでも起こさない。起こせない・事故があったときは
    ``warn`` で呼び手に伝える（host 側には turn の RunLog が無く、犬側の RunLog には ``tool_refused`` が残る）。
    """
    session_tmp = None if confinement.is_confined() else confinement.conversation_session_tmp(conversation_id)
    if session_tmp is None:
        yield
        return
    server = tool_relay.RelayServer(session_tmp, runner=relay_runner(project, bound))
    try:
        server.start()
    except tool_relay.RelayUnavailable as exc:
        warn(f"道具の中継を起こせません（{exc.reason}）: {exc}")
        yield
        return
    try:
        yield
    finally:
        server.stop()
        for error in server.errors:
            warn(f"道具の中継で拒否にした依頼: {error}")


def relay_runner(project: Path, bound: tuple[str, ...]) -> tool_relay.Runner:
    """host 側の中継の中身（``RelayServer`` に渡す）: 犬の request を解決・許可で判定し、道具を動かして答えを書く。

    承認は利用者の事前の許可（``tool_grants``）だけ。turn の途中に聞く相手が無い（#2451 意思決定 1）。
    許可の判定に使った ``args`` と道具に渡す ``args`` は同じ list で、封筒は host の一時 dir に書く
    （犬が request の dir を書き換えても、判定後の入力は変わらない）。
    """
    host_key = project_key(project)
    cage_writable = [project.resolve(), *(Path(b).resolve() for b in bound)]

    def source_in_cage(resolved: _Resolved) -> bool:
        """道具の実体（plugin の dir か script の実体）が project / bind の中にあるか。

        そこは犬が書ける場所なので、事前の許可だけで動く中継では動かさない（犬が道具を書き換えてから頼める。
        host 経路の TTY 承認は利用者が link 先と revision を見て y を押すので、そちらは止めない）。
        """
        plugin_root = Path(resolved.entry.link_target or resolved.entry.path).resolve()
        return any(p.is_relative_to(root) for p in (plugin_root, resolved.run_abs) for root in cage_writable)

    def run(request_dir: tool_relay.RequestDir, request: dict[str, Any]) -> None:
        request_id = str(request.get("id", request_dir.path.name))
        plugin, tool = str(request.get("plugin", "")), str(request.get("tool", ""))
        args = [str(a) for a in request.get("args", []) if isinstance(a, str)]
        spec = f"{plugin}:{tool}"
        names_ok = _valid_name(plugin) and _valid_name(tool)
        with RunLog(cwd=project, dog=TOOL, run_kind=f"{plugin}-{tool}" if names_ok else "invalid-request") as runlog:
            try:
                if not names_ok:
                    raise _Refused("request_invalid", "request の plugin / tool の名前が不正です")
                requested_project = request.get("project_dir")
                if not isinstance(requested_project, str) or not requested_project:
                    raise _Refused("request_invalid", "request に project_dir がありません")
                if project_key(requested_project) != host_key:
                    raise _Refused("project_mismatch", "request の project が host の project と違います")
                resolved = _resolve(plugin, tool)
                if source_in_cage(resolved):
                    raise _Refused(
                        "tool_source_in_cage",
                        f"道具の実体 {resolved.run_abs} は犬が書ける場所（project か bind）にあるので、"
                        "事前の許可では動かしません（host で手で叩いてください）",
                    )
                prefix = tool_grants.granted(project, spec, args)
                if prefix is None:
                    raise _Refused(
                        "approval_required",
                        "この道具と引数は事前に許可されていません。host で "
                        f"`{tool_grants.allow_command(project, spec, args)}` を実行してから、もう一度依頼してください",
                    )
            except _Refused as exc:
                runlog.event_sync(
                    "tool_refused",
                    stage=TOOL,
                    id=request_id,
                    plugin=plugin,
                    tool=tool,
                    reason=exc.reason,
                    called_from="cage",
                )
                runlog.mark_failed(exc.reason)
                tool_relay.write_refused(request_dir, request_id, exc.reason, exc.message)
                return
            envelope_ = _envelope(
                resolved.entry.name,
                tool,
                args,
                project,
                request_id=request_id,
                called_from="cage",
                bound=list(bound),
            )
            result = _invoke(runlog, resolved, envelope_, approved_by=f"grant:{tool_grants.describe(spec, prefix)}")
            tool_relay.write_result(request_dir, result)

    return run


def _invoke(runlog: RunLog, resolved: _Resolved, request: dict[str, Any], *, approved_by: str) -> dict[str, Any]:
    """host の一時 dir に封筒を書き、道具を子プロセスで動かし、``result.json`` を読んで RunLog に写す。"""
    invocation = Path(tempfile.mkdtemp(prefix="doggies-tool-")).resolve()
    request["session_tmp"] = str(invocation)
    try:
        (invocation / REQUEST_FILE).write_text(json.dumps(request, ensure_ascii=False, indent=2), encoding="utf-8")
        runlog.event_sync(
            "tool_invoked",
            stage=TOOL,
            approved=True,
            approved_by=approved_by,
            run=resolved.run,
            # 子（tool exec --python）は同じバイナリで、この env をそのまま受け継いで同じ判定をする（#2602）。
            ca_bundle=exec_python_ca_bundle().name,
            **request,
        )
        started = time.monotonic()
        argv = [own_binary(), "tool", "exec", "--python", str(resolved.run_abs), str(invocation)]
        # stdin / stderr は端末をそのまま渡す（意思決定 3）。stdout だけファイルへ
        # （core の stdout は結果の 1 行に保つ）。
        with (invocation / STDOUT_LOG).open("wb") as stdout_log:
            exit_code, interrupted = _wait(subprocess.Popen(argv, cwd=invocation, stdout=stdout_log))
        result, synthesized = _read_result(invocation, request["id"], exit_code=exit_code, interrupted=interrupted)
        (invocation / RESULT_FILE).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        if not result["ok"]:
            runlog.mark_failed(synthesized or "tool_failed", exit_code=exit_code)
        runlog.event_sync(
            "tool_finished",
            stage=TOOL,
            id=request["id"],
            ok=result["ok"],
            outputs_keys=sorted(result["outputs"]),
            exit_code=exit_code,
            interrupted=interrupted,
            synthesized=synthesized,
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        _copy_into_runlog(runlog.dir, invocation, (REQUEST_FILE, RESULT_FILE, STDOUT_LOG))
    finally:
        shutil.rmtree(invocation, ignore_errors=True)
    return result


def _copy_into_runlog(runlog_dir: Path, invocation: Path, names: tuple[str, ...]) -> None:
    """封筒と stdout を RunLog の dir へ写す。書けない置き場でも run は止めない（RunLog の原則）。

    RunLog の dir は project の中＝犬が書ける場所で、host は turn の途中にそこへ書く。犬が先に同名の symlink を
    置いていても host の file を上書きしないよう、``tool_relay.RequestDir``（lstat・``dir_fd``・``O_EXCL`` /
    ``O_NOFOLLOW``）の作法で写す。
    """
    try:
        target = tool_relay.RequestDir.open(runlog_dir)
    except OSError as exc:
        warnings.warn(f"RunLog の dir {runlog_dir} へ写せません: {exc}", stacklevel=2)
        return
    try:
        for name in names:
            try:
                target.copy_in(name, invocation / name)
            except OSError as exc:
                warnings.warn(f"RunLog への {name} の写しに失敗: {exc}", stacklevel=2)
    finally:
        target.close()


def _wait(process: subprocess.Popen[bytes]) -> tuple[int, bool]:
    """道具の終了を待つ。Ctrl-C は端末の SIGINT として道具にも届いているので、終わるのを待ってから中断と記録する。"""
    try:
        return process.wait(), False
    except KeyboardInterrupt:
        return process.wait(), True


def _read_result(
    invocation: Path, run_id: str, *, exit_code: int, interrupted: bool
) -> tuple[dict[str, Any], str | None]:
    """``result.json`` を読む。無い・壊れている・形や id が違う・中断したときは core が ``ok: false`` を補う。

    返り値の 2 つ目は補った理由（``summary.json`` の失敗理由と ``tool_finished.synthesized``）。補わなければ ``None``。
    """

    def synthesized(reason: str, text: str) -> tuple[dict[str, Any], str]:
        message = f"{text}: exit {exit_code}"
        return {"version": ENVELOPE_VERSION, "id": run_id, "ok": False, "message": message, "outputs": {}}, reason

    try:
        data = json.loads((invocation / RESULT_FILE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return synthesized("result_missing", "result.json がありません")
    except (OSError, ValueError) as exc:
        return synthesized("result_unreadable", f"result.json を読めません（{exc}）")
    if (
        not isinstance(data, dict)
        or data.get("version") != ENVELOPE_VERSION
        or data.get("id") != run_id
        or not isinstance(data.get("ok"), bool)
        or not isinstance(data.get("message"), str)
        or not isinstance(data.get("outputs"), dict)
    ):
        return synthesized("result_invalid", "result.json の形が違います（version / id / ok / message / outputs）")
    if interrupted and data["ok"]:
        return synthesized("interrupted", "中断しました")
    return {k: data[k] for k in ("version", "id", "ok", "message", "outputs")}, None
