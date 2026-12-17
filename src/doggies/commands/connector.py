"""``doggies connector add / list / test / setup / fetch / mentions``（#2495 / #151 / #177）。

- **置き場**は ``~/.doggies/connectors/<name>/``（``services/connector_store``）。git clone して、解決した
  commit に detached で置いた作業ツリー。初期版は update / remove を持たず、導入した commit に固定する。
- **置き換えない**。同じ名前・同じ取得元の別の entry があれば何も変えずに理由を返す。版を変えるときは
  利用者が置き場の dir を消してから add し直す。
- **connector のコードを実行しない**。判定は discover / manifest / dependency の静的判定だけ。認証・投稿・
  設定の変更もしない（AC-3）。

``connector test`` だけは connector を 1 回起動する（``services/connector_runtime``）。通知と同じ設定の解決を使い、
指定した 1 つにだけ ``test`` 操作を送る（他の宛先・内蔵 Slack には送らない）。檻の中からは動かさない。
記録は ``.doggies/logs/connector/<時刻>-test-<name>/`` の RunLog に残る。

``connector fetch`` は、指定した 1 つから前回の続きの会話を取り込む（窓口は ``services/connector_conversations``）。
記録は ``.doggies/logs/connector/<時刻>-fetch-<name>/``。

``connector mentions`` は、指定した 1 つから前回の続きの、本人のメンションを受け取る（窓口は
``services/connector_mentions``）。記録は ``.doggies/logs/connector/<時刻>-mentions-<name>/``。

出力は ``plugin`` と同じ形: ``--json`` なら stdout に 1 envelope、``connector_lifecycle`` の記録は 1 record = 1 行の
JSON として stderr に出す（人間向けの実行では failed / skipped だけ）。desktop 経由なら applog に残る。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from rich.console import Console
from rich.markup import escape
from rich.table import Table

from doggies.commands.jsonl_wire import write_utf8_line
from doggies.commands.plugin import emit_lifecycle, parse_repo_spec, report_error
from doggies.paths import is_link
from doggies.services import plugin_git
from doggies.services.connector_store import (
    MANIFEST_NAME,
    TRUST_MODEL,
    ConnectorEntry,
    ConnectorError,
    connectors_root,
    redact_credentials,
    discover,
    entry_lifecycle,
    inspect_entry,
    lifecycle_record,
    listing,
)
from doggies.services.jsonl_envelope import envelope
from doggies.services.plugin_store import (
    NAME_RE,
    STAGING_PREFIX,
    PluginError,
    declared_name,
    iter_entry_paths,
    read_origin_url,
)

if TYPE_CHECKING:
    from doggies.services.connector_conversations import Fetched
    from doggies.services.connector_settings import SettingSpec

console = Console(highlight=False)


def _emit(event: str, payload: dict[str, Any], *, json_output: bool, human: str) -> None:
    if json_output:
        write_utf8_line(sys.stdout, json.dumps(envelope(event, payload), ensure_ascii=False))
    else:
        console.print(human)


def _fail(exc: PluginError, *, json_output: bool, requested: Any, entry: ConnectorEntry | None = None) -> int:
    """失敗を discover の 1 record に残して表示する。``entry`` は判定の対象（導入済みの entry など）。"""
    record = lifecycle_record(
        "discover",
        "failed",
        detail_code=exc.detail_code,
        entry=entry,
        requested=requested,
        exception=exc,
        errors=exc.errors,
        stderr=exc.stderr,
    )
    emit_lifecycle([record], json_output=json_output)
    return report_error(exc, json_output=json_output)


def _redo_hint(path: Path) -> str:
    return f"版や取得元を変えるときは {path} を消してから add し直してください"


def _already(entry: ConnectorEntry, *, json_output: bool, requested: Any) -> int:
    """導入済みで使える entry と同じ物の再 add。何も変えない（AC-1 の冪等）。"""
    record = lifecycle_record(
        "discover",
        "skipped",
        detail_code="already_installed",
        entry=entry,
        requested=requested,
        selected=entry.revision,
    )
    emit_lifecycle([record], json_output=json_output)
    _emit(
        "connector_added",
        {"outcome": "already_installed", "connector": entry.to_dict(), "trust_model": TRUST_MODEL},
        json_output=json_output,
        human=(
            f"[yellow]{escape(entry.name)} はすでに導入されています（{entry.path} @ {(entry.revision or '-')[:12]}）。"
            f"何も変更していません。{_redo_hint(entry.path)}[/]"
        ),
    )
    return 0


def _judge_existing(path: Path, *, url: str, sha: str | None, json_output: bool, requested: Any) -> int:
    """導入済みの ``path`` と今回の取得元・commit を比べる。同じ物で使えるなら already、それ以外は理由で失敗。"""
    existing = inspect_entry(path)
    verdict = _existing_verdict(existing, url=url, sha=sha)
    if verdict is not None:
        return _fail(verdict, json_output=json_output, requested=requested, entry=existing)
    return _already(existing, json_output=json_output, requested=requested)


def _existing_verdict(existing: ConnectorEntry, *, url: str, sha: str | None) -> ConnectorError | None:
    """導入済みの ``existing`` と、今回の取得元・commit（``None`` は比べない）の関係。同じで使えるなら ``None``。"""
    hint = _redo_hint(existing.path)
    if not plugin_git.same_source(existing.source, url):
        return ConnectorError(
            "name_conflict",
            f"{existing.name} は別の取得元（{redact_credentials(existing.source) or '-'}）から導入済みです。"
            f"置き換えません。{hint}",
        )
    if sha is not None and existing.revision != sha:
        return ConnectorError(
            "revision_conflict",
            f"{existing.name} は別の版（{(existing.revision or '-')[:12]}）で導入済みです。"
            f"{sha[:12]} に置き換えません。{hint}",
        )
    if existing.status != "installed":
        return ConnectorError(
            "installed_invalid",
            f"{existing.name} は導入済みですが使えない状態です（{existing.detail_code}）。{hint}",
            errors=existing.errors,
        )
    return None


def _same_source_entry(root: Path, url: str) -> Path | None:
    for path in iter_entry_paths(root):
        if not is_link(path) and plugin_git.same_source(read_origin_url(path), url):
            return path
    return None


def _add(url: str, ref: str | None, *, json_output: bool, requested: dict[str, Any]) -> int:
    root = connectors_root()
    # clone の前に: 同じ取得元が既にあり ref の指定が無ければ、回線を使わずに判定する。
    known = _same_source_entry(root, url)
    if known is not None and ref is None:
        return _judge_existing(known, url=url, sha=None, json_output=json_output, requested=requested)
    root.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=STAGING_PREFIX, dir=root))
    try:
        if (fetch := plugin_git.clone(url, staging)) is not None:
            requested["fetch"] = fetch
        sha = plugin_git.resolve_commit(staging, ref)
        plugin_git.checkout_detached(staging, sha)
        entry = inspect_entry(staging, name=declared_name(staging, MANIFEST_NAME, NAME_RE))
        if entry.status != "installed":
            # 止まった phase の failed は entry_lifecycle が残す（同じ失敗を 2 行にしない）。
            emit_lifecycle(entry_lifecycle(entry, requested=requested, selected=sha), json_output=json_output)
            invalid = ConnectorError(
                entry.detail_code or "manifest_invalid",
                f"{redact_credentials(url)} @ {sha[:12]} の {MANIFEST_NAME} に不備があるため導入しません",
                errors=entry.errors,
            )
            return report_error(invalid, json_output=json_output)
        dest = root / entry.name
        if known is not None and known != dest:
            raise ConnectorError(
                "source_conflict",
                f"{redact_credentials(url)} は {known.name} として導入済みです（{sha[:12]} の名前は {entry.name}）。"
                f"置き換えません。{_redo_hint(known)}",
            )
        if is_link(dest) or dest.exists():
            return _judge_existing(dest, url=url, sha=sha, json_output=json_output, requested=requested)
        try:
            os.rename(staging, dest)
        except OSError as exc:
            raise ConnectorError("place_failed", f"{dest} に置けません: {exc}") from exc
        entry.path = dest
    finally:
        if staging.exists():
            plugin_git.remove_checkout(staging)
    emit_lifecycle(entry_lifecycle(entry, requested=requested, selected=entry.revision), json_output=json_output)
    _emit(
        "connector_added",
        {"outcome": "installed", "connector": entry.to_dict(), "trust_model": TRUST_MODEL},
        json_output=json_output,
        human=(
            f"[green]{escape(entry.name)} {escape(entry.version or '')} を導入しました[/]"
            f"（{entry.path} @ {(entry.revision or '-')[:12]}）"
        ),
    )
    return 0


def run_add(repo: str, ref: str | None, *, json_output: bool) -> int:
    """REPO（URL・owner/repo・パス。``@ref`` か ``--ref`` で版を指定）を導入する。"""
    if not json_output:
        console.print(f"[yellow]{TRUST_MODEL}[/]")
    requested: dict[str, Any] = {"repo": redact_credentials(repo), "ref": ref}
    try:
        url, inline_ref = parse_repo_spec(repo)
        if ref is not None and inline_ref is not None and ref != inline_ref:
            raise ConnectorError("invalid_arguments", f"版の指定が 2 つあります（@{inline_ref} と --ref {ref}）")
        ref = ref or inline_ref
        requested = {"repo": redact_credentials(url), "ref": ref}
        return _add(url, ref, json_output=json_output, requested=requested)
    except PluginError as exc:
        exc.message, exc.stderr = redact_credentials(exc.message) or "", redact_credentials(exc.stderr) or ""
        return _fail(exc, json_output=json_output, requested=requested)


def run_list(*, json_output: bool) -> int:
    """導入済み connector の状態・取得元・commit・理由を出す（設定の状態は出さない）。"""
    root = connectors_root()
    entries = discover(root)
    emit_lifecycle([r for entry in entries for r in entry_lifecycle(entry)], json_output=json_output)
    payload = listing(root, entries)
    if json_output:
        write_utf8_line(sys.stdout, json.dumps(envelope("connectors_listed", payload), ensure_ascii=False))
        return 0
    if not entries:
        console.print(f"[dim]connector は導入されていません（{root}）[/]")
        return 0
    table = Table(box=None, pad_edge=False)
    for column in ("name", "状態", "version", "revision", "取得元", "理由"):
        table.add_column(column, overflow="fold")
    for item in payload["connectors"]:
        if item["status"] == "installed":
            state, reason = "[green]installed[/]", ""
        else:
            state = f"[red]{escape(item['detail_code'] or '')}[/]（{item['phase']}）"
            reason = "\n".join(f"{e['key']}: {e['message']}" for e in item["errors"])
        table.add_row(
            escape(item["name"]),
            state,
            escape(item["version"] or "-"),
            (item["revision"] or "-")[:12],
            escape(item["source"] or "-"),
            escape(reason),
        )
    console.print(table)
    return 0


def _installed_entry(name: str) -> ConnectorEntry:
    """host で動かせる導入済みの ``name``（中身の判定は問わない）。檻の中・未導入は :class:`ConnectorError`。"""
    from doggies.services import confinement

    if confinement.is_confined():
        raise ConnectorError("confined", "connector の確認と設定は檻の中からは動かしません（host で実行してください）")
    path = connectors_root() / name
    if not NAME_RE.fullmatch(name) or not (path.is_dir() or is_link(path)):
        raise ConnectorError("not_installed", f"{name} は導入されていません（`doggies connector list` で確認）")
    return inspect_entry(path)


def _probe(entry: ConnectorEntry, project: Path, *, post: bool, runlog: Any) -> tuple[dict[str, Any], str]:
    """通知と同じ設定を解決して ``connector_test`` を残し、そろっていれば ``test`` 操作を 1 回送る。

    ``connector_call`` も ``runlog`` に残る。戻り値は記録した payload と connector の短文。失敗は
    :class:`ConnectorError`（``detail_code`` は解決の status か ``connector_call`` の code）。
    """
    from doggies.services.connector_runtime import ConnectorCallError, invoke
    from doggies.services.connector_settings import STATUS_MISSING, resolve

    resolution = resolve(project, entry)
    payload: dict[str, Any] = {
        "connector": entry.name,
        "project": str(project),
        "post": post,
        **resolution.log_fields(),
    }
    runlog.event_sync("connector_test", stage="notification", **payload)
    if not resolution.ready:
        reason = resolution.detail or ", ".join(resolution.missing + resolution.invalid) or entry.detail_code or "-"
        hint = f"。`doggies connector setup {entry.name}` で入れられます" if resolution.status == STATUS_MISSING else ""
        raise ConnectorError(resolution.status, f"{entry.name} はこの project では有効ではありません（{reason}）{hint}")
    try:
        result = invoke(entry, resolution, "test", {"post": post}, dog="connector")
    except ConnectorCallError as exc:
        raise ConnectorError(exc.code, f"{entry.name} の疎通確認に失敗しました: {exc}") from exc
    return payload, result["message"]


def run_test(name: str, project: Path, *, post: bool, json_output: bool) -> int:
    """``name`` の connector に ``test`` 操作を 1 回送る。設定がそろっていなければ起動せず理由を出す。"""
    from doggies.services.runlog import RunLog

    try:
        entry = _installed_entry(name)
    except ConnectorError as exc:
        return report_error(exc, json_output=json_output)
    with RunLog(cwd=project, dog="connector", run_kind=f"test-{name}") as runlog:
        try:
            payload, message = _probe(entry, project, post=post, runlog=runlog)
        except ConnectorError as exc:
            runlog.mark_failed(exc.detail_code)
            return report_error(exc, json_output=json_output)
    _emit(
        "connector_tested",
        {**payload, "ok": True, "message": message},
        json_output=json_output,
        human=f"[green]{escape(name)} の疎通確認に成功しました[/]" + (f"（{escape(message)}）" if message else ""),
    )
    return 0


#: 前に取り込んだことがあるのに、続きからではなく初回として取った理由。
RESTARTED = {
    "connection_changed": "connector の設定か org が前回と違うので、初回として取りました",
    "unreadable": "前回どこまで取ったかの記録を読めないので、初回として取りました",
}


def fetch_with_log(entry: ConnectorEntry, project: Path) -> Fetched:
    """``entry`` から会話を取り込み、1 回分の RunLog に残す（#151）。失敗は :class:`ConnectorError`。"""
    from doggies.services.connector_conversations import fetch_conversations
    from doggies.services.runlog import RunLog

    with RunLog(cwd=project, dog="connector", run_kind=f"fetch-{entry.name}") as runlog:
        try:
            return fetch_conversations(project, entry, dog="connector")
        except ConnectorError as exc:
            runlog.mark_failed(exc.detail_code)
            raise


def run_fetch(name: str, project: Path, *, json_output: bool) -> int:
    """``name`` の connector から、前回の続きから今までに増えた会話を ``project`` に取り込む（#151）。"""
    try:
        fetched = fetch_with_log(_installed_entry(name), project)
    except ConnectorError as exc:
        return report_error(exc, json_output=json_output)
    span = f"{fetched.range['from']}〜{fetched.range['to']}"
    if fetched.path is None:
        human = f"[green]{escape(name)} に増えた会話はありませんでした[/]（{span}）"
    else:
        human = (
            f"[green]{escape(name)} から {fetched.threads} スレッド（{fetched.messages} 件）を取り込みました[/]"
            f"（{span}）\n{escape(str(fetched.path))}"
        )
    if fetched.start in RESTARTED:
        human += f"\n[yellow]{RESTARTED[fetched.start]}。これより前の会話は抜けていることがあります[/]"
    payload = {
        "connector": name,
        "project": str(project),
        "start": fetched.start,
        "threads": fetched.threads,
        "messages": fetched.messages,
        "range": fetched.range,
        "path": str(fetched.path) if fetched.path is not None else None,
    }
    _emit("connector_fetched", payload, json_output=json_output, human=human)
    return 0


def run_mentions(name: str, project: Path, *, json_output: bool) -> int:
    """``name`` の connector から、前回から今までに増えた本人のメンションを ``project`` に受け取る（#177）。"""
    from doggies.services.connector_mentions import receive_mentions
    from doggies.services.runlog import RunLog

    try:
        entry = _installed_entry(name)
        with RunLog(cwd=project, dog="connector", run_kind=f"mentions-{name}") as runlog:
            try:
                received = receive_mentions(project, entry, dog="connector")
            except ConnectorError as exc:
                runlog.mark_failed(exc.detail_code)
                raise
    except ConnectorError as exc:
        return report_error(exc, json_output=json_output)
    count = len(received.paths)
    payload = {
        "connector": name,
        "project": str(project),
        "start": received.start,
        "received": count,
        "others": received.others,
        "expired": received.expired,
        "duplicates": received.duplicates,
        "paths": [str(path) for path in received.paths],
    }
    human = f"[green]{escape(name)} から新しいメンションを {count} 件受け取りました[/]" + "".join(
        f"\n{escape(str(path))}" for path in received.paths
    )
    if received.start in RESTARTED:
        human += f"\n[yellow]{RESTARTED[received.start]}[/]"
    _emit("connector_mentions_received", payload, json_output=json_output, human=human)
    return 0


def _plan_setup(
    entry: ConnectorEntry, project: Path, *, to_org: bool, ask_all: bool, record: dict[str, Any]
) -> list[tuple[SettingSpec, str]]:
    """聞く項目と保存先の層。聞かない項目は理由を ``record["skipped"]`` に積んで表示する。"""
    from doggies.services.connector_settings import declared_settings, effective_value, org_group, shadows_user_layer

    specs = declared_settings(entry)
    group = org_group(project, entry.name)
    org_layer, moving = group.save_layer(to_org=to_org), group.moving(to_org=to_org)
    if any(s.layer == "org" for s in specs):
        record["org_group"] = org_layer
        if group.home == "org" and not to_org:
            console.print("[dim]この org に設定の一式があるので、org 層の項目は org 層に保存します[/]")
        if moving:
            console.print(
                "[yellow]設定の一式を user 層から org 層に移します。org 層の必須の項目をすべて聞きます"
                "（移した後、この project では user 層の値を読みません）[/]"
            )
    plan: list[tuple[SettingSpec, str]] = []
    for spec in specs:
        found = effective_value(project, spec)
        source = found[1] if found else None
        layer = org_layer if spec.layer == "org" else spec.layer
        must_ask = ask_all or (moving and spec.layer == "org" and spec.required)
        if not must_ask and found is not None and spec.accepts(found[0]):
            record["skipped"].append({"key": spec.dotted, "reason": "resolved", "source": source})
            console.print(f"[dim]{escape(spec.dotted)} は設定済みです（{escape(source or '-')}）[/]")
            continue
        if not must_ask and not spec.required:
            continue
        if layer == "user" and source is not None and shadows_user_layer(source):
            record["skipped"].append({"key": spec.dotted, "reason": "shadowed", "source": source})
            console.print(
                f"[yellow]{escape(spec.dotted)} は {escape(source)} の値で決まっているので、"
                "user 層に入れても効きません。`--org` で入れ直すか、その層の値を消してください[/]"
            )
            continue
        plan.append((spec, layer))
    return plan


def _ask(spec: SettingSpec, layer: str) -> str:
    import getpass

    scope = {"user": "この端末のすべての project", "org": "この project の org", "project": "この project"}[layer]
    console.print(f"\n[bold]{escape(spec.dotted)}[/]（{layer} 層 = {scope}に効きます）")
    if spec.description:
        console.print(f"  {escape(spec.description)}")
    prompt = "  値（空で飛ばす）: "
    return (getpass.getpass(prompt) if spec.secret else input(prompt)).strip()


def _setup(
    entry: ConnectorEntry, project: Path, *, to_org: bool, ask_all: bool, record: dict[str, Any], runlog: Any
) -> int:
    from doggies.commands.project_settings import SettingsKeyError, set_value
    from doggies.services.project_registry import org_id_for

    org_id = org_id_for(project)
    console.print(f"{escape(entry.name)} の設定（project: {project}、org: {org_id or '未登録'}）")
    plan = _plan_setup(entry, project, to_org=to_org, ask_all=ask_all, record=record)
    # org を指定していない登録 project は既定の所属に保存する（#3147）。止めるのは未登録のフォルダだけ。
    if not org_id and (to_org or any(layer == "org" for _, layer in plan)):
        record["outcome"] = "org_unlinked"
        console.print(
            "[red]このフォルダはレジストリに登録されたプロジェクトではないので、org 層には保存できません"
            "（`doggies project import .` で登録してください）。何も保存していません[/]"
        )
        return 1
    for spec, layer in plan:
        record["asked"].append(spec.dotted)
        raw = _ask(spec, layer)
        if not raw:
            record["skipped"].append({"key": spec.dotted, "reason": "empty_input", "source": None})
            continue
        try:
            set_value(project, spec.dotted, raw, layer=layer, force=True)  # 一式をまとめて書くので分割の検査は通さない
        except SettingsKeyError as exc:
            record["outcome"], record["failed_key"] = "save_failed", spec.dotted
            console.print(f"[red]{escape(str(exc))}[/]")
            return 1
        record["saved"].append({"key": spec.dotted, "layer": layer})
        console.print(f"  [green]{layer} 層に保存しました[/]")
    if (entry.manifest or {}).get("login") is True and not _login(entry, project, record=record):
        return 1
    console.print("\n疎通を確認します（投稿はしません）")
    try:
        _, message = _probe(entry, project, post=False, runlog=runlog)
    except ConnectorError as exc:
        record["outcome"], record["test"] = "test_failed", exc.detail_code
        console.print(f"[red]{escape(exc.message)}[/]")
        return 1
    record["outcome"], record["test"] = "completed", "ok"
    console.print(
        f"[green]{escape(entry.name)} の疎通確認に成功しました[/]" + (f"（{escape(message)}）" if message else "")
    )
    return 0


#: ログインに要る任意の依存が無いときの案内（#3506）。配布物（desktop の単一実行物）では使えない。
_LOGIN_DEPENDENCY_HINT = (
    "ログインには Playwright が要ります。開発用の環境で `uv sync --extra browser` と "
    "`uv run playwright install chromium` を実行してから、もう一度 setup してください"
    "（配布版の desktop からはログインできません）"
)


def _login(entry: ConnectorEntry, project: Path, *, record: dict[str, Any]) -> bool:
    """connector の ``login`` 操作を起動し、人がログインし終わるのを待つ（#3506）。

    待ち時間の上限は無い。セッションがまだ無くても起動する（設定の解決がそろっていなくても呼ぶ）。中止（Ctrl-C）は
    子孫のプロセスごと止まり、呼び出し元の ``aborted`` になる。結果の分類だけを ``record["login"]`` に残す。
    """
    from doggies.services.connector_runtime import ConnectorCallError, invoke
    from doggies.services.connector_settings import resolve

    console.print(f"\n{escape(entry.name)} のログインの画面を開きます。画面でログインを終えてください（中止は Ctrl-C）")
    try:
        result = invoke(entry, resolve(project, entry), "login", {}, dog="connector")
    except ConnectorCallError as exc:
        record["outcome"], record["login"] = "login_failed", exc.code
        if exc.code == "cancelled":
            console.print("[yellow]ログインを中止しました。何も保存していません[/]")
        elif exc.code == "dependency_missing":
            console.print(f"[red]{escape(_LOGIN_DEPENDENCY_HINT)}[/]")
        else:
            console.print(f"[red]{escape(entry.name)} のログインに失敗しました: {escape(str(exc))}[/]")
        return False
    record["login"] = "ok"
    console.print("[green]ログインしました[/]" + (f"（{escape(result['message'])}）" if result["message"] else ""))
    return True


def _stdin_is_tty() -> bool:
    """対話で聞ける端末があるか（test はここを差し替える。CliRunner は ``sys.stdin`` を入れ替えるため）。"""
    return sys.stdin.isatty()


def run_setup(name: str, project: Path, *, to_org: bool, ask_all: bool) -> int:
    """``name`` の宣言を読み、足りない設定を対話で聞いて保存し、最後に疎通を確かめる（#2617）。

    端末でないとき・保存先の org が無いときは何も書かずに止まる。1 回の実行で RunLog を 1 つ作り、途中で止まっても
    ``connector_setup`` を 1 行残す（値は残さない）。
    """
    from doggies.services.runlog import RunLog

    try:
        entry = _installed_entry(name)
    except ConnectorError as exc:
        return report_error(exc, json_output=False)
    record: dict[str, Any] = {
        "connector": name,
        "project": str(project),
        "to_org": to_org,
        "all": ask_all,
        "outcome": None,
        "org_group": None,
        "asked": [],
        "saved": [],
        "skipped": [],
        "failed_key": None,
        "login": None,
        "test": None,
    }
    with RunLog(cwd=project, dog="connector", run_kind=f"setup-{name}") as runlog:
        code = 1
        try:
            if not _stdin_is_tty():
                record["outcome"] = "not_tty"
                console.print(
                    "[red]connector setup は端末から対話で使います。スクリプトからは "
                    "`doggies project settings set <dir> <key> --value-stdin` を使ってください。何も保存していません[/]"
                )
            else:
                code = _setup(entry, project, to_org=to_org, ask_all=ask_all, record=record, runlog=runlog)
        except (KeyboardInterrupt, EOFError):
            record["outcome"], code = "aborted", 130
            console.print("\n[yellow]中断しました（それまでに保存したものは残っています）[/]")
        except ValueError as exc:  # 設定の層が壊れている（effective_value）
            record["outcome"] = "settings_unreadable"
            console.print(f"[red]{escape(str(exc))}[/]")
        finally:
            runlog.event_sync("connector_setup", stage="notification", **record)
            if record["outcome"] != "completed":
                runlog.mark_failed(record["outcome"] or "crashed")
    return code
