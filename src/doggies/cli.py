# pylint: disable=too-many-lines
"""CLI entry point using click."""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from typing import Any, cast

import click

from doggies import __version__, build_info
from doggies.commands.approval import yes_option
from doggies.commands.console_encoding import harden_console_streams
from doggies.commands.shepherd.active import active_cmd
from doggies.commands.shepherd.recordings import (
    ingest_cmd,
    list_recordings_cmd,
    post_meeting_diagram_cmd,
    post_meeting_extras_cmd,
    post_meeting_minutes_cmd,
    regenerate_minutes_cmd,
)
from doggies.commands.improvement_review import review as review_improvements
from doggies.commands.usage_report import usage_report_cmd
from doggies.commands.wire_errors import WireErrorCommand
from doggies.domain.common.ports import EffortLevel, set_effort_hint
from doggies.domain.shepherd.types import DEFAULT_LANGUAGE, SUPPORTED_LANGUAGES
from doggies.models.settings import ProjectType as _ProjectType
from doggies.models.whisper import MODEL_KEYS as _MODEL_KEYS


def _print_version(ctx: click.Context, _param: click.Parameter, value: bool) -> None:
    """``--version``: semantic version に加えて frozen ビルドの git sha / commit 日時を出す。

    dev ビルドは ``__version__`` が全て同一で判別できないため、どのビルドかを sha で名乗る
    （設定画面はこの ``--version`` 出力をそのまま表示する。desktop 側は無改修）。``build_info()``
    は git subprocess を伴いうるので、``--version`` が渡されたときだけ eager callback で引く。
    """
    if not value or ctx.resilient_parsing:
        return
    sha, commit_date = build_info()
    detail = sha if sha != "unknown" else "unknown build"
    if commit_date:
        detail = f"{detail}, {commit_date}"
    click.echo(f"doggies {__version__} ({detail})")
    ctx.exit()


class _RootGroup(click.Group):
    """旧 secret 受け渡し口を eager option や子の起動より前に取り除く入口。

    v1 の plugin の犬の secrets を desktop から渡していた env（#2313。設定するコードは撤去済み）。
    git や doctor の外部コマンドは allowlist を通らず親の env を継承するので、残っていても渡さない（#2944）。
    """

    def main(self, *args: Any, **kwargs: Any) -> Any:
        os.environ.pop("DOGGIES_PLUGIN_SECRETS", None)
        return super().main(*args, **kwargs)


@click.group(cls=_RootGroup)
@click.option(
    "--version",
    is_flag=True,
    is_eager=True,
    expose_value=False,
    callback=_print_version,
    help="Show the version (with build sha) and exit.",
)
@click.pass_context
def cli(ctx: click.Context) -> None:
    """Doggies - AI multi-agent consulting framework by Stellar AIZ."""
    # 全サブコマンドが必ず通る唯一の入口。ja-JP Windows（cp932）で装飾グリフ 1 文字が
    # プロセスを殺すのを構造的に消す（#1996）。encoding は変えない = 日本語は化けない。
    harden_console_streams()
    from doggies.services import store_migration
    from doggies.services.confinement import is_confined

    # 旧配置の置き場を移す（#2502 / #3519）。檻の中は書けず、doctor は読むだけなので移さない。
    if ctx.invoked_subcommand != "doctor" and not is_confined():
        records = store_migration.migrate()
        for record in records:
            click.echo(store_migration.describe(record), err=True)
        # 設定と台帳を移せなければ止める（続けると空の台帳ができ、旧の台帳が置き去りになる。#3519）
        if stopping := store_migration.stopping(records):
            raise click.ClickException(store_migration.stop_message(stopping))


cli.add_command(usage_report_cmd)
cli.add_command(review_improvements)


class BackendUnavailable(click.ClickException):
    """解決された backend では回せない stage を verb が含んでいた（#2037）。

    ``exit_code = 2`` は factory の failure semantics（capability mismatch は LLM セッションを
    開く前に exit 2）に合わせる。``ClickException`` の派生にしてあるので、
    ``cls=WireErrorCommand`` の verb では stdout の ``error`` イベントにも流れる（#1763）——
    desktop から見て「何も emit せず閉じた」にならない。
    """

    exit_code = 2


#: 全 verb 共通の ``--backend``（#2037）。``default=None`` が要点で、「フラグ未指定」と
#: 「明示的に claude」を判別できないと設定カスケードが実装できない。
_BACKEND_OPTION = click.option(
    "--backend",
    "backend_name",
    type=click.Choice(["claude", "codex"]),
    default=None,
    help="LLM backend。省略時は設定カスケード（project > org > user > claude）で決める。",
)


def _set_effort(_ctx: click.Context, _param: click.Parameter, value: str | None) -> None:
    set_effort_hint(cast(EffortLevel | None, value))


_EFFORT_OPTION = click.option(
    "--effort",
    type=click.Choice(["low", "medium", "high"]),
    default=None,
    expose_value=False,
    callback=_set_effort,
    help="この実行のLLM推論量。省略時はstage宣言、さらに未指定ならprovider既定へ委譲。",
)


def _resolve_backend(
    backend_name: str | None,
    start_dir: str | Path = ".",
    *,
    stages: tuple[str, ...] = (),
) -> str:
    """``--backend`` 未指定なら設定カスケードから解決し、由来層を記録して名前を返す（#2037）。

    **解決は必ずここ（CLI 境界）で行う。** confined 子は ``~/.doggies/config/`` を読めない
    （#1598/#1646）ため、子の中で解決すると親と食い違う。子には解決済みの名前を
    ``--backend`` で明示的に渡す。詳細は ``services/llm/factory.resolve_backend_name``。

    ``stages`` を渡すと、その verb が**確実に回す** stage が解決後の backend で動くかを
    ここで検査し、動かないなら 1 工程も走らせずに落とす（決定 D-3）。既定値由来で backend が
    決まる世界では「打っていないのに途中で落ちる」が起きうるので、入口で断つ。

    **回す stage が実行時に決まる verb（listen / join 等、会議の進行で pre/in/post が
    分岐する）には渡さない。** 確実でない stage を宣言すると、実際には走らない stage の
    非対応を理由に動く verb を止めてしまう。それらは従来どおり ``factory.resolve`` 時点の
    検証に委ねる（どのみち codex 対応済みの stage しか持たない）。
    """
    from doggies.services.llm import factory

    if backend_name is not None:
        source = "flag"
    else:
        backend_name, source = factory.resolve_backend_name(Path(start_dir))
    factory.set_backend_source(source)
    if stages:
        from doggies.services.llm.manifest import load_stage_manifest

        try:
            factory.ensure_backend_supports(
                [load_stage_manifest(name) for name in stages],
                backend_name=backend_name,
                source=source,
            )
        except factory.IncompatibleBackendError as exc:
            raise BackendUnavailable(str(exc)) from exc
    return backend_name


@cli.group("project")
def project_group() -> None:
    """管理対象プロジェクトのレジストリ操作（~/.doggies/config/projects.json・#1214/#1215）。

    手で使う porcelain は init（対話セットアップ）/ import（既存フォルダを登録）。create / list / remove /
    favorite / relink は desktop（Tauri）が subprocess から叩く plumbing で、各コマンドの説明にも
    [plumbing] と明記してある。
    """


@project_group.command("log-dir")
@click.argument("path")
def project_log_dir(path: str) -> None:
    """デスクトップで開く、案件別の端末内ログの場所を返す。"""
    import json

    from doggies.services.jsonl_envelope import envelope
    from doggies.services.runlog_paths import project_logs

    try:
        directory = project_logs(Path(path))
    except OSError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps(envelope("project_log_dir", {"path": str(directory)})))


@project_group.command("opened", hidden=True)
@click.argument("path", type=click.Path(exists=True, file_okay=False, path_type=Path))
def project_opened_cmd(path: Path) -> None:
    """デスクトップで実際に選択した登録案件だけに利用を記録する。"""
    from doggies.commands import usage
    from doggies.services.project_registry import is_registered
    from doggies.services.runlog import RunLog

    if not is_registered(path):
        raise click.ClickException("登録されていない案件です。")
    with RunLog(cwd=path, dog="desktop", run_kind="project-open"):
        usage.record(path, "desktop", "project_open", outcome="completed")


@project_group.command("list")
@click.option("--json", "json_output", is_flag=True, default=False, help="Emit a single JSON envelope line.")
def project_list_cmd(json_output: bool) -> None:
    """[plumbing/desktop] 登録済みプロジェクトを列挙する（レジストリを読むだけ・os.walk しない）。"""
    import sys as _sys

    from doggies.commands.project import run_list

    _sys.exit(run_list(json_output=json_output))


def _coerce_project_type(ctx: click.Context, param: click.Parameter, value: str | None) -> str:
    """click の型変換後（省略時は ``None``）に ``""``（＝書かない）へ正規化する。

    ``click.Choice`` は default 値も検証対象にするため ``default=""`` は素通りできない
    （#1303）。``default=None`` にして検証を回避し、後段のこの callback で
    ``run_import``/``run_create`` が期待する「空文字＝書かない」sentinel に畳む。
    import/create 双方が ``_PROJECT_TYPE_OPTION`` を共有するため、ここに 1 箇所だけ書けば
    両コマンドの呼び出し側は常に ``str`` を受け取れる。
    """
    return value or ""


# プロジェクト種別（project.type）。settings.json が正本のため、レジストリ登録と同時に
# 設定できるオプションとして add / create の双方に提供する。省略時は書かない
# （既存プロジェクトの import で設定済みの type を黙って上書きしないため既定値を持たない）。
_PROJECT_TYPE_OPTION = click.option(
    "--project-type",
    "project_type",
    type=click.Choice([t.value for t in _ProjectType]),
    default=None,
    callback=_coerce_project_type,
    help="プロジェクト種別を .doggies/settings.json の project.type に書く（省略時は書かない）。",
)


@project_group.command("import")
@click.argument("path")
@click.option(
    "--org-id",
    "org_id",
    default=None,
    help="所属（org）の id（#1216）。省略時は新規なら既定の所属、登録済みなら今の所属を保つ。"
    "既定の所属へ戻すなら _default（#3147）。",
)
@_PROJECT_TYPE_OPTION
@click.option(
    "--ensure",
    "ensure",
    is_flag=True,
    default=False,
    help="登録前に不足している標準フォルダ（0_KeyContext 等）を作る（既存ファイルには触れない・#1905）。",
)
@click.option(
    "--restructure",
    "restructure",
    is_flag=True,
    default=False,
    help="標準フォルダ外の既存コンテンツを標準フォルダへ整理するプランを立てる（--ensure を含意・#1906）。",
)
@click.option(
    "--dry-run",
    "dry_run",
    is_flag=True,
    default=False,
    help="--restructure 専用: プランを立てるだけで何も動かさない（--restructure 単独時の既定挙動の明示指定）。",
)
@click.option(
    "--only",
    "only",
    multiple=True,
    metavar="NAME",
    help="--restructure 専用: 保存済みプランのうち、この名前のエントリだけを移動する（繰り返し可）。",
)
@_BACKEND_OPTION
@_EFFORT_OPTION
@click.option("--json", "json_output", is_flag=True, default=False, help="Emit a single JSON envelope line.")
def project_import_cmd(
    path: str,
    org_id: str | None,
    project_type: str,
    ensure: bool,
    restructure: bool,
    dry_run: bool,
    only: tuple[str, ...],
    backend_name: str,
    json_output: bool,
) -> None:
    """PATH（既存プロジェクトフォルダ）を管理対象として登録する（#1317）。

    既定では標準フォルダを既に持つフォルダのみ受け付ける。doggies と無関係に作られた
    フォルダを取り込むには ``--ensure`` を付ける（#1905）。

    ``--restructure`` は標準フォルダの外に取り残された既存コンテンツを LLM に分類させ、
    標準フォルダへ整理する（#1906。``--ensure`` を含意）。**プランを立てるだけで何も
    動かさない**ので、適用したい項目を ``--only`` に並べて再実行する（全件適用の
    ショートカットは無い。全件動かしたい場合も ``--only`` に全件を列挙する）。
    """
    import sys as _sys

    from doggies.commands.project import run_import

    if not restructure and (dry_run or only):
        raise click.UsageError("--dry-run / --only は --restructure と併せて指定してください。")
    if dry_run and only:
        raise click.UsageError("--dry-run は何も動かさないモードなので --only とは同時に指定できません。")

    _sys.exit(
        run_import(
            path,
            org_id=org_id,
            project_type=project_type,
            ensure=ensure,
            restructure=restructure,
            only=only,
            backend_name=_resolve_backend(backend_name, path),
            json_output=json_output,
        )
    )


@project_group.command("restructure-plan")
@click.argument("dir", default=".")
@_BACKEND_OPTION
@_EFFORT_OPTION
def project_restructure_plan_cmd(dir: str, backend_name: str) -> None:
    """[内部] confined 子の ENTRYPOINT: 整理プランを作って sidecar に書く（#1906）。

    ``project import --restructure`` が ``reexec_confined`` 経由で自分自身をこの形で
    再実行する。LLM を回すのはここだけで、レジストリ操作を含む ``import`` 本体は
    confined 化できない（confined 子は ``~/.doggies/config/`` へ書けない）ため、
    プラン生成だけを切り出してある。直接叩く用途は無い。
    """
    import sys as _sys
    from pathlib import Path as _Path

    from doggies.commands.project_restructure import run_plan

    _sys.exit(run_plan(_Path(dir).expanduser().resolve(), backend_name=_resolve_backend(backend_name, dir)))


@project_group.command("remove")
@click.argument("path")
@click.option("--json", "json_output", is_flag=True, default=False, help="Emit a single JSON envelope line.")
def project_remove_cmd(path: str, json_output: bool) -> None:
    """[plumbing/desktop] PATH を管理対象から外す（フォルダ自体は削除しない）。"""
    import sys as _sys

    from doggies.commands.project import run_remove

    _sys.exit(run_remove(path, json_output=json_output))


@project_group.command("relink")
@click.argument("old_path")
@click.argument("new_path")
@click.option("--json", "json_output", is_flag=True, default=False, help="Emit a single JSON envelope line.")
def project_relink_cmd(old_path: str, new_path: str, json_output: bool) -> None:
    """[plumbing/desktop] リネーム / 移動したプロジェクトの登録を OLD_PATH から NEW_PATH へ付け替える（#1315）。"""
    import sys as _sys

    from doggies.commands.project import run_relink

    _sys.exit(run_relink(old_path, new_path, json_output=json_output))


@project_group.command("create")
@click.argument("path")
@click.option("--name", default=None, help="登録名（省略時は PATH のフォルダ名をそのまま使う）。")
@click.option(
    "--org-id",
    "org_id",
    default=None,
    help="所属（org）の id（#1216）。省略時は新規なら既定の所属、登録済みなら今の所属を保つ。"
    "既定の所属へ戻すなら _default（#3147）。",
)
@_PROJECT_TYPE_OPTION
@click.option("--json", "json_output", is_flag=True, default=False, help="Emit a single JSON envelope line.")
def project_create_cmd(path: str, name: str | None, org_id: str | None, project_type: str, json_output: bool) -> None:
    """[plumbing/desktop] PATH に標準フォルダ構造の新規プロジェクトを作成し、登録する（#1215）。"""
    import sys as _sys

    from doggies.commands.project import run_create

    _sys.exit(run_create(path, name=name, org_id=org_id, project_type=project_type, json_output=json_output))


@project_group.command("favorite")
@click.argument("path")
@click.option("--on/--off", "favorite", default=True, help="お気に入りを付ける (--on) / 外す (--off)。")
@click.option("--json", "json_output", is_flag=True, default=False, help="Emit a single JSON envelope line.")
def project_favorite_cmd(path: str, favorite: bool, json_output: bool) -> None:
    """[plumbing/desktop] PATH（登録済みプロジェクト）のお気に入りを設定する（#1239）。"""
    import sys as _sys

    from doggies.commands.project import run_set_favorite

    _sys.exit(run_set_favorite(path, favorite=favorite, json_output=json_output))


@project_group.command("init")
@click.argument("dir", default=".")
def project_init_cmd(dir: str) -> None:
    """DIR（既定: cwd）の既存フォルダに doggies をインジェクトし、プロジェクトとして登録する（対話式）。"""
    import sys as _sys

    from doggies.commands.project import run_init

    _sys.exit(run_init(dir))


@project_group.group("bind")
def project_bind_group() -> None:
    """project 設定の plugins.*.bind（plugin の道具が置いた作業ツリー）の承認（#2442）。

    承認は turn の外で取る。``list`` が「開いている / 未承認 / 拒否」を出し、``approve`` が台帳
    （``~/.doggies/config/binds.json``）に書く。desktop と対話 TUI はこの口を使う。
    """


@project_bind_group.command("list")
@click.argument("dir")
@click.option("--json", "json_output", is_flag=True, default=False, help="Emit a single JSON envelope line.")
def project_bind_list_cmd(dir: str, json_output: bool) -> None:
    """DIR の bind の判定（opened / pending / refused / warnings）を出す。"""
    import sys as _sys

    from doggies.commands.project_bind import run_list

    _sys.exit(run_list(dir, json_output=json_output))


@project_bind_group.command("approve")
@click.argument("dir")
@click.argument("path")
@yes_option
def project_bind_approve_cmd(dir: str, path: str, yes: bool) -> None:
    """DIR の bind PATH を承認する（--yes か TTY の y/N。どちらも無ければ書かない）。結果は stdout に envelope 1 行。"""
    import sys as _sys

    from doggies.commands.project_bind import run_approve

    _sys.exit(run_approve(dir, path, yes=yes))


@project_bind_group.command("revoke")
@click.argument("dir")
@click.argument("path")
def project_bind_revoke_cmd(dir: str, path: str) -> None:
    """DIR の bind PATH の承認を取り消す。結果は stdout に envelope 1 行。"""
    import sys as _sys

    from doggies.commands.project_bind import run_revoke

    _sys.exit(run_revoke(dir, path))


@project_group.group("tool")
def project_tool_group() -> None:
    """turn の途中で犬が host の道具を動かしてよい、事前の許可（#2451）。

    turn の途中では承認を聞けないので、犬の依頼は ``allow`` で出した許可（道具と引数の先頭の組。
    ``~/.doggies/config/tool_grants.json``）だけで判定する。
    """


@project_tool_group.command("list")
@click.argument("dir")
@click.option("--json", "json_output", is_flag=True, default=False, help="Emit a single JSON envelope line.")
def project_tool_list_cmd(dir: str, json_output: bool) -> None:
    """DIR の許可の一覧。"""
    import sys as _sys

    from doggies.commands.project_tool import run_list

    _sys.exit(run_list(dir, json_output=json_output))


#: 道具の引数をそのまま通す command の設定（最初の引数より後ろは click が解釈しない）。
_PASSTHROUGH_ARGS = {"ignore_unknown_options": True, "allow_interspersed_args": False}


@project_tool_group.command("allow", context_settings=_PASSTHROUGH_ARGS)
@yes_option
@click.argument("dir")
@click.argument("spec")
@click.argument("args", nargs=-1, type=click.UNPROCESSED)
def project_tool_allow_cmd(yes: bool, dir: str, spec: str, args: tuple[str, ...]) -> None:
    """DIR の犬が turn の途中で SPEC（<plugin>:<name>）を ARGS で始まる引数で動かすことを許可する。

    承認は --yes か TTY の y/N（どちらも無ければ書かない）。--yes は DIR より前に置く（SPEC より後ろは
    道具の引数として扱う）。ARGS を省くときは、引数を問わない許可であることを ARGS の位置に
    ``--any-args`` と書いて明示する。
    """
    import sys as _sys

    from doggies.commands.project_tool import run_allow

    _sys.exit(run_allow(dir, spec, args, yes=yes))


@project_tool_group.command("revoke", context_settings=_PASSTHROUGH_ARGS)
@click.argument("dir")
@click.argument("spec")
@click.option("--all", "all_prefixes", is_flag=True, default=False, help="SPEC の許可を全部消す。")
@click.argument("args", nargs=-1, type=click.UNPROCESSED)
def project_tool_revoke_cmd(dir: str, spec: str, all_prefixes: bool, args: tuple[str, ...]) -> None:
    """DIR の SPEC の許可（ARGS で始まるもの、--all なら全部）を取り消す。"""
    import sys as _sys

    from doggies.commands.project_tool import run_revoke

    _sys.exit(run_revoke(dir, spec, args, all_prefixes=all_prefixes))


@project_group.group("settings")
def project_settings_group() -> None:
    """プロジェクト設定（.doggies/settings.json 等）の dotted-key 読み書き（#1233）。"""


_SETTINGS_LAYER_OPTION = click.option(
    "--layer",
    "layer",
    type=click.Choice(["project", "org", "user"]),
    default=None,
    help="対象の設定層（省略時: get/list は実効値、set は project）。",
)


@project_settings_group.command("set")
@click.argument("dir")
@click.argument("key")
@click.argument("value", required=False)
@click.option(
    "--value-stdin",
    is_flag=True,
    default=False,
    help="VALUE を引数でなく標準入力の 1 行から読む（secret をプロセスの引数に載せない。desktop が使う）。",
)
@click.option(
    "--layer",
    "layer",
    type=click.Choice(["project", "org", "user"]),
    default=None,
    help="書き込み先の設定層。省略時は key の自然な層へ自動ルーティングする（secret は user / org）。",
)
@click.option(
    "--force",
    is_flag=True,
    default=False,
    help="secret を project 層（OneDrive 同期層）へ書くことを許可する（`--layer project` と併用）。",
)
@click.option("--json", "json_output", is_flag=True, default=False, help="Emit a single JSON envelope line.")
def project_settings_set_cmd(
    dir: str, key: str, value: str | None, value_stdin: bool, layer: str | None, force: bool, json_output: bool
) -> None:
    """DIR の設定 KEY に VALUE を書き込む（--layer 省略時は key の自然な層へ自動ルーティング）。"""
    import sys as _sys

    from doggies.commands.console_encoding import pin_utf8_streams
    from doggies.commands.project_settings import run_set

    if value_stdin == (value is not None):
        raise click.UsageError("VALUE か --value-stdin のどちらか一方を指定してください")
    if value_stdin:
        pin_utf8_streams(_sys.stdin)
        value = _sys.stdin.readline().removesuffix("\n").removesuffix("\r")
    assert value is not None
    _sys.exit(run_set(Path(dir), key, value, layer=layer, force=force, json_output=json_output))


@project_settings_group.command("get")
@click.argument("dir")
@click.argument("key")
@_SETTINGS_LAYER_OPTION
@click.option("--json", "json_output", is_flag=True, default=False, help="Emit a single JSON envelope line.")
def project_settings_get_cmd(dir: str, key: str, layer: str | None, json_output: bool) -> None:
    """DIR の実効設定（--layer 省略時は 3 層（project / org / user）マージ後の値）から KEY を取得する。

    connector の設定（``connectors.<name>.<key>`` / ``project.connectors.<name>.<key>``）は、--layer 省略時も
    connector が宣言した層だけを読む（通知が使う値と同じ）。
    """
    import sys as _sys

    from doggies.commands.project_settings import run_get

    _sys.exit(run_get(Path(dir), key, layer=layer, json_output=json_output))


@project_settings_group.command("list")
@click.argument("dir")
@_SETTINGS_LAYER_OPTION
@click.option("--json", "json_output", is_flag=True, default=False, help="Emit a single JSON envelope line.")
def project_settings_list_cmd(dir: str, layer: str | None, json_output: bool) -> None:
    """DIR の設定一覧を表示する（--layer 省略時は 3 層（project / org / user）マージ後の実効値）。

    導入済み connector が宣言した設定も並べる（値は宣言した層から読む。secret は伏せる）。
    """
    import sys as _sys

    from doggies.commands.project_settings import run_list

    _sys.exit(run_list(Path(dir), layer=layer, json_output=json_output))


@cli.group("settings")
def settings_group() -> None:
    """ユーザ既定の設定（``~/.doggies/config/settings.json``）の dotted-key 読み書き（#2037）。

    **user 層だけを対象にする**。「プロジェクトに依らない自分の既定」を宣言するための入口で、
    ``doggies project settings``（``DIR`` 必須・project / org / user の 3 層）とは対象が違う。
    user 層専用なので ``--global`` のようなフラグは持たない。

    key の登録簿・バリデーション・secret マスクは ``doggies project settings`` と**同一**
    （``commands/project_settings.FIELDS``）。実装もそちらを呼ぶだけで二重化しない。
    """


@settings_group.command("set")
@click.argument("key")
@click.argument("value")
@click.option("--json", "json_output", is_flag=True, default=False, help="Emit a single JSON envelope line.")
def settings_set_cmd(key: str, value: str, json_output: bool) -> None:
    """ユーザ既定の KEY に VALUE を書き込む（~/.doggies/config/settings.json）。"""
    import sys as _sys

    from doggies.commands.project_settings import run_set

    # user 層の書き込み先は dir_path に依存しない（``_layer_path`` が ``Settings.user_path()``
    # を返す）ので、cwd をそのまま渡してよい。
    _sys.exit(run_set(Path.cwd(), key, value, layer="user", json_output=json_output))


@settings_group.command("get")
@click.argument("key")
@click.option("--json", "json_output", is_flag=True, default=False, help="Emit a single JSON envelope line.")
def settings_get_cmd(key: str, json_output: bool) -> None:
    """ユーザ既定から KEY を取得する（他層とマージしない）。"""
    import sys as _sys

    from doggies.commands.project_settings import run_get

    _sys.exit(run_get(Path.cwd(), key, layer="user", json_output=json_output))


@settings_group.command("speech-models")
@click.argument("action", type=click.Choice(["list", "inspect", "install", "cancel", "choose", "remove"]))
@click.option("--json", "json_output", is_flag=True, required=True, help="結果を JSON で返す。")
def speech_models_cmd(action: str, json_output: bool) -> None:
    """高度な設定から端末の音声モデルを管理する。引数は標準入力の JSON 1 行。"""
    from doggies.commands.speech_models import run

    raise SystemExit(run(action))


@settings_group.command("list")
@click.option("--json", "json_output", is_flag=True, default=False, help="Emit a single JSON envelope line.")
def settings_list_cmd(json_output: bool) -> None:
    """ユーザ既定の一覧を表示する（他層とマージしない）。"""
    import sys as _sys

    from doggies.commands.project_settings import run_list

    _sys.exit(run_list(Path.cwd(), layer="user", json_output=json_output))


@cli.group("plugin")
def plugin_group() -> None:
    """plugin の導入・更新・一覧・削除と、宣言の仕様・検査（``~/.doggies/plugins/``。#2311、#2502、#3282）。

    plugin は既存の犬（当面 husky）のおすすめ操作（skill）を足す。plugin の指示とスクリプトは husky の
    turn の中（LLM の隔離の中）でだけ動き、本体は plugin のコードを読み込まない（#2310 v2・#2383）。
    """


@plugin_group.command("add")
@click.argument("repo", required=False)
@click.option(
    "--link",
    "link",
    default=None,
    help="手元の checkout をリンクで登録する（Windows はジャンクション、他は symlink。plugin 開発者向け）。",
)
@click.option("--json", "json_output", is_flag=True, default=False, help="Emit a single JSON envelope line.")
def plugin_add_cmd(repo: str | None, link: str | None, json_output: bool) -> None:
    """REPO（owner/repo・URL・パス。@ref で版を指定）を git clone して導入する。すでにあれば何もしない。"""
    import sys as _sys

    from doggies.commands.plugin import run_add

    _sys.exit(run_add(repo, link=link, json_output=json_output))


@plugin_group.command("update")
@click.argument("name")
@click.argument("ref", required=False)
@click.option("--json", "json_output", is_flag=True, default=False, help="Emit a single JSON envelope line.")
def plugin_update_cmd(name: str, ref: str | None, json_output: bool) -> None:
    """NAME を fetch して REF（@ref。省略時は remote の既定 branch）の commit に移す。"""
    import sys as _sys

    from doggies.commands.plugin import run_update

    _sys.exit(run_update(name, ref, json_output=json_output))


@plugin_group.command("list")
@click.option("--json", "json_output", is_flag=True, default=False, help="Emit a single JSON envelope line.")
def plugin_list_cmd(json_output: bool) -> None:
    """導入済み plugin の状態・おすすめ操作・理由を出す。"""
    import sys as _sys

    from doggies.commands.plugin import run_list

    _sys.exit(run_list(json_output=json_output))


@plugin_group.command("remove")
@click.argument("name")
@click.option(
    "--purge",
    is_flag=True,
    default=False,
    help="doggies が NAME のために作った写し（~/.doggies/injections/husky/NAME）も消す。"
    "登録が既に無くても写しだけ消せる。",
)
@click.option("--json", "json_output", is_flag=True, default=False, help="Emit a single JSON envelope line.")
def plugin_remove_cmd(name: str, purge: bool, json_output: bool) -> None:
    """NAME の置き場を削除する（--link で登録したものはリンクだけを消し、link 先は残す）。"""
    import sys as _sys

    from doggies.commands.plugin import run_remove

    _sys.exit(run_remove(name, json_output=json_output, purge=purge))


@plugin_group.command("schema")
@click.option("--json", "json_output", is_flag=True, default=False, help="Emit a single JSON envelope line.")
def plugin_schema_cmd(json_output: bool) -> None:
    """この doggies が受け付ける plugin の宣言の置き場・版・各キーの意味を出す（同梱の schema から作る）。"""
    import sys as _sys

    from doggies.commands.plugin import run_schema

    _sys.exit(run_schema(json_output=json_output))


@plugin_group.command("validate")
@click.argument("path")
@click.option("--json", "json_output", is_flag=True, default=False, help="Emit a single JSON envelope line.")
def plugin_validate_cmd(path: str, json_output: bool) -> None:
    """手元の checkout PATH を、導入せずに plugin add と同じ判定で検査する（通れば exit 0）。

    通るときは family ごとのカード・配送する skill・写さない skill と理由を出す。置き場には何も書かない。
    見るのは写し元だけで、写し先の状態で決まる理由（unmanaged_leaf_exists）は分からない。
    """
    import sys as _sys

    from doggies.commands.plugin import run_validate

    _sys.exit(run_validate(path, json_output=json_output))


@plugin_group.command("scaffold")
@click.argument("path")
@click.option("--json", "json_output", is_flag=True, default=False, help="Emit a single JSON envelope line.")
def plugin_scaffold_cmd(path: str, json_output: bool) -> None:
    """PATH に、この doggies で plugin validate を通る最小の plugin（宣言と skill 1 つ）を作る。

    plugin 名は PATH の末尾のディレクトリ名（``.`` なら今いるディレクトリの名前）。PATH が無ければ作る。
    宣言（.doggies-plugin/manifest.json）か skills/hello/ が既にあれば何も書かずに断る。ほかのファイル
    （.git や README）には触らない。git の操作はしない。
    """
    import sys as _sys

    from doggies.commands.plugin import run_scaffold

    _sys.exit(run_scaffold(path, json_output=json_output))


@cli.group("connector")
def connector_group() -> None:
    """connector の導入・一覧・設定・疎通確認（``~/.doggies/connectors/``。#2495）。

    connector は通知の送信などを担う外部の部品で、利用者が URL を指定して導入する。host で利用者の権限で
    動き、LLM の隔離の中では動かない。add と list は connector のコードを実行しない。
    """


@connector_group.command("add")
@click.argument("repo")
@click.option("--ref", "ref", default=None, help="導入する版（branch・tag・commit）。省略時は remote の既定 branch。")
@click.option("--json", "json_output", is_flag=True, default=False, help="Emit a single JSON envelope line.")
def connector_add_cmd(repo: str, ref: str | None, json_output: bool) -> None:
    """REPO（URL・owner/repo・パス。@ref でも版を指定できる）を git clone して導入する。すでにあれば何もしない。"""
    import sys as _sys

    from doggies.commands.connector import run_add

    _sys.exit(run_add(repo, ref, json_output=json_output))


@connector_group.command("list")
@click.option("--json", "json_output", is_flag=True, default=False, help="Emit a single JSON envelope line.")
def connector_list_cmd(json_output: bool) -> None:
    """導入済み connector の状態・取得元・commit・理由を出す。"""
    import sys as _sys

    from doggies.commands.connector import run_list

    _sys.exit(run_list(json_output=json_output))


@connector_group.command("test")
@click.argument("name")
@click.option(
    "--dir", "project_dir", default=".", type=click.Path(file_okay=False), help="対象の project（既定はカレント）。"
)
@click.option("--no-post", "no_post", is_flag=True, default=False, help="テスト投稿をしない（認証と宛先の確認だけ）。")
@click.option("--json", "json_output", is_flag=True, default=False, help="Emit a single JSON envelope line.")
def connector_test_cmd(name: str, project_dir: str, no_post: bool, json_output: bool) -> None:
    """NAME の connector に、通知と同じ設定で疎通を確認させる（中身は connector が実装する）。"""
    import sys as _sys
    from pathlib import Path as _Path

    from doggies.commands.connector import run_test

    _sys.exit(run_test(name, _Path(project_dir).resolve(), post=not no_post, json_output=json_output))


@connector_group.command("setup")
@click.argument("name")
@click.option(
    "--dir", "project_dir", default=".", type=click.Path(file_okay=False), help="対象の project（既定はカレント）。"
)
@click.option(
    "--org", "to_org", is_flag=True, default=False, help="秘密の項目を user 層ではなく project の org 層に保存する。"
)
@click.option(
    "--all", "ask_all", is_flag=True, default=False, help="設定済みの項目も含めて、宣言した全項目を聞き直す。"
)
def connector_setup_cmd(name: str, project_dir: str, to_org: bool, ask_all: bool) -> None:
    """NAME の connector に足りない設定を対話で聞いて保存し、最後に疎通を確認する（投稿はしない）。

    token などの秘密の項目は既定でこの端末の既定（user 層。すべての project に効く）に保存する。org に置いた値が
    あればそちらが優先される。端末から打っていないときは何も保存せずに止まる。
    """
    import sys as _sys
    from pathlib import Path as _Path

    from doggies.commands.connector import run_setup

    _sys.exit(run_setup(name, _Path(project_dir).resolve(), to_org=to_org, ask_all=ask_all))


@cli.command("improvements")
@click.option("--dir", "project", required=True, type=click.Path(exists=True, file_okay=False, path_type=Path))
@click.option("--from", "start", type=click.DateTime(formats=["%Y-%m-%d"]), required=True, help="開始日を含む。")
@click.option("--to", "end", type=click.DateTime(formats=["%Y-%m-%d"]), required=True, help="終了日を含む。")
@click.option(
    "--discover",
    is_flag=True,
    help="対象期間の依頼と応答を指定の言語モデルに渡し、未分類の改善要件を案件内で探索する。",
)
@_BACKEND_OPTION
@_EFFORT_OPTION
def improvements_cmd(project: Path, start: datetime, end: datetime, discover: bool, backend_name: str | None) -> None:
    """通常は固定の4分類で照合する。--discover では会話を言語モデルに渡して未知の要件を探す。"""
    if discover:
        from doggies.commands.improvement_discovery import discover as explore

        backend = _resolve_backend(backend_name, project, stages=("chat-discover",))
        explore(project.resolve(), start.date(), end.date(), backend)
        return
    from doggies.commands.improvements import run

    run(project, start.date(), end.date())


@cli.command("list-tree")
@click.argument("project_dir")
@click.option("--json", "json_output", is_flag=True, default=False, help="Emit a single JSON envelope line.")
def list_tree_cmd(project_dir: str, json_output: bool) -> None:
    """project_dir 配下のフォルダ/ファイル構成を列挙する（desktop 右ペイン用）。"""
    from doggies.commands.list_tree import run_list_tree

    run_list_tree(project_dir, json_output=json_output)


@cli.group("index")
def index_group() -> None:
    """現在の案件の個人索引を更新・検索する。出力は JSON。"""


@index_group.command("list")
def index_list_cmd() -> None:
    """案件の公開版と取得できなかった対象を一覧にする。"""
    from doggies.commands.index import run

    run("list")


@index_group.command("catalog")
@click.option("--owner", help="書き手（利用者名@端末名）。省略時は本人。")
def index_catalog_cmd(owner: str | None) -> None:
    """表とビューの用途・使い方を表示する。"""
    from doggies.commands.index import run

    run("catalog", owner=owner)


@index_group.command("schema")
@click.argument("name", required=False)
@click.option("--owner", help="書き手（利用者名@端末名）。省略時は本人。")
def index_schema_cmd(name: str | None, owner: str | None) -> None:
    """指定した表・ビューの定義を表示する。省略時は全件。"""
    from doggies.commands.index import run

    run("schema", name, owner=owner)


@index_group.command("query")
@click.argument("sql", required=False)
@click.option(
    "--attach", "attachments", multiple=True, help="利用者名@端末名=別名。案件内の公開版を読み取り専用で接続。"
)
@click.option("--join-key", "keys", multiple=True, help="明細側の別名.表.列=参照側の別名.表.列。重複と件数を検証。")
@click.option("--sum", "amount", help="明細の合計対象列（別名.表.列）。SQL との併用不可。")
@click.option("--group-by", "groups", multiple=True, help="集計単位の列（別名.表.列）。複数指定可。")
def index_query_cmd(
    sql: str | None, attachments: tuple[str, ...], keys: tuple[str, ...], amount: str | None, groups: tuple[str, ...]
) -> None:
    """読み取り専用で SQL を実行するか、結合を検査して明細を合計する。"""
    from doggies.commands.index import database, run

    aggregate = database.Aggregate(keys, amount, groups) if keys or amount is not None or groups else None
    run("query", sql, attachments=attachments, aggregate=aggregate)


@index_group.command("cite")
@click.argument("table")
@click.argument("version")
@click.argument("source")
@click.argument("position")
@click.option("--owner", help="検索で使用した書き手（利用者名@端末名）。省略時は本人。")
def index_cite_cmd(table: str, version: str, source: str, position: str, owner: str | None) -> None:
    """検索した表・公開版・案件相対パス・位置（L2 や 試算!B2）を原本で照合する。

    議事録の行と試算表のセルは別々に指定する。value はその位置の原文または保存値。
    """
    from doggies.commands.index import run

    run("cite", owner=owner, table=table, version=version, source=source, position=position)


@index_group.command("claim")
@click.argument("version")
def index_claim_cmd(version: str) -> None:
    """旧端末の更新を止めてから、自分の公開版の書き手をこの端末に引き継ぐ。"""
    from doggies.commands.index import run

    run("claim", version)


@index_group.command("apply")
def index_apply_cmd() -> None:
    """標準入力の JSON（expected、sql、catalog）をまとめて適用する。

    expected は初回だけ missing。以後は list で確認した version を渡す。
    sql は1文ずつの配列。catalog には作成・変更する表とビューごとに
    description（用途）、documentation（使い方）、sources（案件相対の資料パスの配列）を置く。
    """
    from doggies.commands.index import run

    run("apply")


@index_group.command("check")
def index_check_cmd() -> None:
    """公開版を開き直して管理情報と整合性を検査する。"""
    from doggies.commands.index import run

    run("check")


@cli.group("work")
def work_group() -> None:
    """案件の作業を探す。"""


@work_group.command("find")
@click.argument("kind", type=click.Choice(["name", "routine", "text"]))
@click.argument("query")
def work_find_cmd(kind: str, query: str) -> None:
    """現在の案件で作業名・ルーチン名・言葉に合う候補を JSON で返す。

    作業名・ルーチン名では、候補から選んだ前の作業（``previous``）と、選べないか（``needs_confirmation``）、
    前の作業の続きの土台の版（``seed``）も返す。選び方は ``work start`` と同じ（#3679・#81）。
    """
    import json

    from doggies.commands.work.find import find_work_candidates, previous_work, seed_of

    try:
        candidates = find_work_candidates(Path.cwd(), kind, query)
        payload: dict[str, object] = {"candidates": candidates}
        if kind != "text":
            previous, ambiguous = previous_work(kind, candidates)
            seed = seed_of(Path.cwd(), previous, candidates)
            payload |= {"previous": previous, "needs_confirmation": ambiguous, "seed": seed}
    except (ValueError, OSError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps(payload, ensure_ascii=False))


@work_group.command("start")
@click.argument("kind", type=click.Choice(["name", "routine"]))
@click.argument("name")
@click.option(
    "--summary", default=None, help="互換のため受ける（1 行・200 字まで）。TAG.md には書かない（Issue #91）。"
)
@click.option("--report-to", "report_to", default=None, help="誰向けの作業か（1 行・200 字まで）。空なら不明。")
@click.option("--topic", "topics", multiple=True, help="作業の話題（5 つまで繰り返し。1 つ 50 字まで）。")
@click.option("--place", default=None, help="ユーザーが明示した作業フォルダ（3_Work/ からの相対パス）。")
@click.option("--now", default=None, help="刻印 YYYYMMDD_HHMM（既定は今の時刻）。")
def work_start_cmd(
    kind: str,
    name: str,
    summary: str | None,
    report_to: str | None,
    topics: tuple[str, ...],
    place: str | None,
    now: str | None,
) -> None:
    """作業を始める作業フォルダ・版・納品先を決めて作り、JSON で返す（#3679）。

    新しい作業の ``TAG.md`` には、ID・日時と、値のある報告対象・話題・前の作業の ID・使ったルーチンの ID を書く
    （Issue #91）。
    """
    import json

    from doggies.commands.work.start import WorkStartError, run_work_start

    try:
        payload = run_work_start(kind, name, summary, now=now, place=place, report_to=report_to, topics=topics)
    except WorkStartError as exc:
        raise click.ClickException(exc.reason) from exc
    click.echo(json.dumps(payload, ensure_ascii=False))


@work_group.command("routine-id")
@click.argument("name")
def work_routine_id_cmd(name: str) -> None:
    """ルーチンのタグ ``3_Work/Routine/NAME/TAG.md`` が無ければ ID を発行して書き、JSON で返す（Issue #91）。

    ID があれば変えない。定義 ``SKILL.md`` には触らない。LLM は ID を書かず、このコマンドを呼ぶ。
    """
    import json

    from doggies.commands.work.tag import run_routine_id

    payload = run_routine_id(name)
    if payload["id"] is None:
        raise click.ClickException(payload["result"])
    click.echo(json.dumps(payload, ensure_ascii=False))


# desktop がファイルを見せる前に使う、犬に属さない道具（#3140 / #3337）。
@cli.group("file")
def file_group() -> None:
    """desktop の共通の画面で使うファイルの道具。"""


@file_group.command("sanitize-pdf")
@click.argument("project_dir")
@click.argument("input_path")
@click.option("--output", "output_path", required=True, help="作り直した PDF の書き先（まだ無いパス。上書きしない）。")
def file_sanitize_pdf(project_dir: str, input_path: str, output_path: str) -> None:
    """PDF の中の JavaScript などを取り除き、作り直した PDF を書く（RunLog は project に残す）。"""
    from doggies.commands.pdf_sanitize import run_sanitize_pdf

    raise SystemExit(run_sanitize_pdf(project_dir, input_path, output_path))


def _check_org_id_param(ctx: click.Context, param: click.Parameter, value: str) -> str:
    """org id を指す引数を検査する（予約域・パス区切り・`.`・`..` を弾く。既定の所属 `_default` は通す・#3147）。"""
    from doggies.services.project_registry import ProjectRegistryError, check_org_id

    try:
        return check_org_id(value)
    except ProjectRegistryError as exc:
        raise click.BadParameter(str(exc)) from exc


# project と同じ「設定オブジェクトの管理面」なのでトップレベルに置く（犬非依存の
# ユーティリティを集める `doggies tool` 配下ではない・#1148/#1364）。org_id を第一級に受け
# project dir を取らない。設計の詳細は commands/org.py。
@cli.group("org")
def org_group() -> None:
    """org（org_id）の一覧・点検と表示名（~/.doggies/config/orgs/・#1364 / #3148）。"""


@org_group.command("list")
@click.option("--json", "json_output", is_flag=True, default=False, help="Emit a single JSON envelope line.")
def org_list_cmd(json_output: bool) -> None:
    """org を一覧する（projects.json の org_id と ~/.doggies/config/orgs/ の和集合）。"""
    import sys as _sys

    from doggies.commands.org import run_list

    _sys.exit(run_list(json_output=json_output))


@org_group.command("set-name")
@click.argument("org_id", callback=_check_org_id_param)
@click.argument("name")
def org_set_name_cmd(org_id: str, name: str) -> None:
    """ORG_ID の表示名を NAME にする（空文字で消す）。id・projects.json・フォルダ名は変えない（#3148）。"""
    import sys as _sys

    from doggies.commands.org import run_set_name

    _sys.exit(run_set_name(org_id, name))


@org_group.command("show")
@click.argument("org_id", callback=_check_org_id_param)
def org_show_cmd(org_id: str) -> None:
    """ORG_ID の所属プロジェクト・ストレージ実在・設定 key（secret はマスク）を表示する。"""
    import sys as _sys

    from doggies.commands.org import run_show

    _sys.exit(run_show(org_id))


# 名簿の取り込み（#3621）。名簿のフォルダは案件の外（同期フォルダ）にあり、所属（org）とは結び付かないので
# `org` の配下には置かない。犬が檻の中から呼ぶ道具でもないので `tool` の配下でもない。
@cli.group("roster")
def roster_group() -> None:
    """名簿（自社とパートナーの人物の Markdown）を、案件へ取り込む。"""


@roster_group.command("import")
@click.argument("roster_dir", type=click.Path(file_okay=False, path_type=Path))
@click.option(
    "--only",
    "only",
    multiple=True,
    metavar="UNIT",
    help="取り込む束（members / partners/<名前>）か、束の中の 1 人（<束>:<見出し>）。繰り返し可。"
    "束だけを書けばその時点の全員。付けなければ、team.md があれば前回と同じ人、無ければ全員。",
)
@click.option(
    "--dry-run",
    "dry_run",
    is_flag=True,
    default=False,
    help="書かずに、束と人の一覧と、今の team.md と同じか違うかを返す。",
)
@click.option(
    "--yes",
    "yes",
    is_flag=True,
    default=False,
    help="今の team.md と内容が違うときに置き換える（案件側で直した内容は消える）。",
)
@click.option(
    "--dir",
    "project_dir",
    default=".",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    help="対象の project（既定はカレント）。",
)
@click.option("--json", "json_output", is_flag=True, default=False, help="Emit a single JSON envelope line.")
def roster_import_cmd(
    roster_dir: Path, only: tuple[str, ...], dry_run: bool, yes: bool, project_dir: Path, json_output: bool
) -> None:
    """名簿のフォルダ（ROSTER_DIR。members.md と partners/ を持つ）から、案件の 0_KeyContext/team.md を作る。

    1 人は名簿の `##` 見出し 1 つ。名簿のフォルダへは何も書かない。名簿を直しただけでは案件は変わらない。
    """
    import sys as _sys

    from doggies.commands.roster import run_import

    _sys.exit(run_import(project_dir, roster_dir, list(only), dry_run=dry_run, yes=yes, json_output=json_output))


def _conversation_turn_options(f=None, *, prompt_required: bool = True):
    """継続対話 verb（husky chat / shepherd correct）で使う CLI 表面。

    DIR 引数と --prompt / --resume / --backend / --json を同一の意味論で提供する
    turn_completed で session_id を返し、次ターンは --resume で継続する。

    ``prompt_required=False`` は ``-p`` を click の必須から外すだけ（#2193。``husky chat`` が
    ``-p`` なしで対話 TUI を開けるようにするため）。外した verb は、対話モード以外で ``-p`` が無いときに
    従来と同じ「``-p`` がない」エラーを自分で出す責務を負う。
    """
    if f is None:
        return lambda g: _conversation_turn_options(g, prompt_required=prompt_required)
    decorators = (
        click.argument("dir", default="."),
        click.option("-p", "--prompt", required=prompt_required, help="This turn's instruction to the assistant."),
        click.option(
            "--resume",
            "resume_session_id",
            default=None,
            help="Session id from a previous turn's `turn_completed` event; continues that conversation.",
        ),
        _BACKEND_OPTION,
        _EFFORT_OPTION,
        click.option(
            "--json",
            "json_output",
            is_flag=True,
            default=False,
            help="Emit machine-readable JSON Lines progress on stdout (human-readable output moves to stderr).",
        ),
    )
    for decorator in reversed(decorators):
        f = decorator(f)
    return f


@cli.group()
def shepherd() -> None:
    """Run shepherd operations."""
    pass


@shepherd.command("lead")
@click.argument("dir", default=".")
@click.option(
    "--last-client-meeting-minutes",
    "-l",
    "last_client_meeting",
    default=None,
    type=click.Path(exists=True, dir_okay=False),
    help="Explicit path to the last client meeting minutes (skips skill-side detection)",
)
@click.option("--verbose", is_flag=True, default=False, help="Enable verbose logging for Claude subprocess")
@click.option("--quiet", is_flag=True, default=False, help="Skip Slack post; only write 1_Communication/LEADER.md")
@_BACKEND_OPTION
@_EFFORT_OPTION
def shepherd_lead(dir: str, last_client_meeting: str | None, verbose: bool, quiet: bool, backend_name: str) -> None:
    """Prepare next client meeting: read past minutes, write LEADER.md, and post to Slack.

    対象 client は 0_KeyContext/ から特定するため引数では受け取らない（#769）。
    LEADER は schema 準拠 JSON から .md と Slack 投稿に決定論的に描画される。
    Slack 投稿は channel 設定時のみ・--quiet で抑止（#770）。
    """
    from doggies.commands.shepherd.lead import run_lead

    try:
        run_lead(
            dir,
            verbose,
            last_client_meeting=last_client_meeting,
            backend_name=_resolve_backend(backend_name, dir),
            quiet=quiet,
        )
    except click.ClickException:
        raise
    except Exception as exc:  # noqa: BLE001 — 生 traceback を抑止し意味あるメッセージで失敗させる（#1332）
        # 接続時クラッシュ等の in-process 失敗は backend が実 stderr を含む actionable な
        # メッセージへ再構築済み（ClaudeBackend.__aenter__ / _augment_process_error）。それを
        # click の綺麗な 1 行失敗（traceback なし・非ゼロ exit）に載せ替え、次アクション
        # （doctor）を案内する。container 内 ENTRYPOINT（doggies shepherd lead /work）も同じ
        # 経路を通るため、host 端末にも生 traceback ではなくこのメッセージが流れる。
        raise click.ClickException(f"{exc}\n\n詳しくは `doggies doctor shepherd` で原因を診断できます。") from exc


@shepherd.command("_delayed-transcription", hidden=True)
@click.option("--session-dir", required=True, type=click.Path(exists=True, file_okay=False))
@click.option("--run-id", required=True)
@click.option("--minutes", required=True, type=click.IntRange(1, 60))
@click.option("--parent-run-id", required=True)
def shepherd_delayed_transcription(session_dir: str, run_id: str, minutes: int, parent_run_id: str) -> None:
    """listenに従属する先行処理。通常の利用者向け入口ではない。"""
    from pathlib import Path
    from doggies.commands.shepherd.delayed_transcription import run_child

    run_child(Path(session_dir), run_id, minutes, parent_run_id)


@shepherd.command("correct", cls=WireErrorCommand)
@_conversation_turn_options
@click.option(
    "--minutes-path",
    "minutes_path",
    required=True,
    help="Project-relative path of the minutes to edit (under 1_Communication/Minutes/).",
)
@click.option(
    "--conversation-key",
    "conversation_key",
    default=None,
    help=(
        "Stable identity of this conversation across turns, so --resume survives a rename (#1998). "
        "Defaults to --minutes-path."
    ),
)
def shepherd_correct(
    dir: str,
    prompt: str,
    resume_session_id: str | None,
    backend_name: str,
    json_output: bool,
    minutes_path: str,
    conversation_key: str | None,
) -> None:
    """Run one conversational turn to update an existing meeting minutes file (#1277).

    ``--minutes-path`` で指定した議事録 1 本を対話で最新化する継続対話の 1 ターン。
    対象のパスは毎ターン前置され、本文は対話開始ターンだけ前置される。Edit / Write は
    その 1 本へ機構で閉じられる（#1998）。
    """
    from doggies.commands.shepherd.correct import run_correct

    run_correct(
        dir,
        prompt,
        resume_session_id,
        minutes_path=minutes_path,
        conversation_key=conversation_key,
        backend_name=_resolve_backend(backend_name, dir, stages=("shepherd-correct",)),
        json_output=json_output,
    )


@shepherd.command("setup")
@click.option(
    "--json",
    "json_output",
    is_flag=True,
    default=False,
    help="Emit machine-readable JSON Lines progress on stdout (human-readable output moves to stderr).",
)
def shepherd_setup(json_output: bool) -> None:
    """shepherd の重量依存（文字起こしのモデル/chromium）を進捗観測可能な形でセットアップする。

    未取得アセットのみ取得する冪等コマンド（epic #937 S4, #948）。プロジェクト dir を
    取らない: whisper モデル・chromium はいずれも user/system スコープの保存先に入る。
    """
    import sys as _sys

    from doggies.commands.shepherd.setup import run_setup

    _sys.exit(run_setup(json_output=json_output))


_MICROPHONE_ID = click.option("--microphone-id", help="audio-check --json のマイク ID に固定します。")
_PLAYBACK_ID = click.option("--playback-id", help="Windows の PC 音声を指定の再生機器 ID に固定します。")


def _audio_devices(microphone_id: str | None, playback_id: str | None) -> dict[str, str]:
    import sys
    from doggies.commands.shepherd.audio_control import valid_device_id

    if playback_id is not None and sys.platform != "win32":
        raise click.UsageError("--playback-id は Windows でのみ利用できます。")
    ids = {"onsite": microphone_id, "remote": playback_id}
    devices = {k: v for k, v in ids.items() if v is not None}
    if not all(map(valid_device_id, devices.values())):
        raise click.UsageError("audio-check --json に表示された機器 ID を指定してください。")
    return devices


@shepherd.command("audio-check")
@_MICROPHONE_ID
@_PLAYBACK_ID
@click.option("--test", is_flag=True, help="マイクと PC 音声の実収音を確認します。音声は保存しません。")
@click.option("--tone", is_flag=True, help="--test と併用し、既定の再生先で短い確認音を鳴らします。")
@click.option("--json", "json_output", is_flag=True, help="確認結果を JSON 1 行で出力します。")
def audio_check(test: bool, tone: bool, json_output: bool, microphone_id: str | None, playback_id: str | None) -> None:
    """音源一覧と機器側の音量を表示し、必要に応じて実収音を確認します。"""
    import asyncio
    import sys
    from doggies.commands.shepherd.audio_devices import inspect_audio
    from doggies.commands.shepherd.event_handlers import write_jsonl_line

    devices = _audio_devices(microphone_id, playback_id)
    if tone and not test:
        raise click.UsageError("--tone には --test が必要です。")
    if test and not json_output:
        click.echo("マイクに向かって話してください。")
    result = asyncio.run(inspect_audio(test=test, tone=tone, devices=devices))
    if json_output:
        write_jsonl_line(sys.stdout, result)
    else:
        from doggies.tui.shepherd.audio_check import show_audio_check

        show_audio_check(result, devices)


@shepherd.command()
@click.argument("dir", default=".", required=False)
@click.option("--agent", default="shepherd", help="Agent to use (default: shepherd)")
@click.option("--verbose", is_flag=True, default=False, help="Enable verbose logging for Claude subprocess")
@click.option(
    "--system-audio/--no-system-audio",
    default=None,
    help="listen はマイクとPC音声を保存します。旧設定でPC音声を無効にしている場合は --system-audio で許可します。",
)
@_BACKEND_OPTION
@_EFFORT_OPTION
@click.option(
    "--lang",
    "language",
    type=click.Choice(SUPPORTED_LANGUAGES),
    default=DEFAULT_LANGUAGE,
    show_default=True,
    help="Transcription language (ISO 639-1).",
)
@click.option(
    "--json",
    "json_output",
    is_flag=True,
    default=False,
    help="Emit machine-readable JSON Lines events on stdout instead of the TUI "
    "(human-readable output moves to stderr).",
)
@click.option("--backyard-chat", is_flag=True, help="Enable private chat control for Desktop")
@click.option(
    "--audio-check",
    "check_audio",
    is_flag=True,
    help="録音前に音源一覧を表示し、発声と PC のテスト音を確認します（対話用）。",
)
@_MICROPHONE_ID
@_PLAYBACK_ID
@click.option("--audio-control", is_flag=True, help="Windows の --json で標準入力から音源の変更を受け付けます。")
def listen(
    dir: str,
    agent: str,
    verbose: bool,
    system_audio: bool | None,
    backend_name: str,
    language: str,
    json_output: bool,
    backyard_chat: bool,
    check_audio: bool,
    microphone_id: str | None,
    playback_id: str | None,
    audio_control: bool,
) -> None:
    """Listen to local audio (mic / system) and invoke shepherd periodically.

    To join a meeting as a bot, use 'shepherd join' instead.
    """
    from doggies.commands.shepherd.event_handlers import claim_jsonl_stdout
    from doggies.commands.shepherd.listen import run_listen

    import sys

    devices = _audio_devices(microphone_id, playback_id)
    if audio_control and (sys.platform != "win32" or not json_output):
        raise click.UsageError("--audio-control は Windows の --json でのみ利用できます。")
    if check_audio:
        if json_output:
            raise click.UsageError("--json では shepherd audio-check --json を先に実行してください。")
        from doggies.commands.shepherd.audio_devices import inspect_audio
        from doggies.tui.shepherd.audio_check import confirm_audio

        if not confirm_audio(inspect_audio, devices):
            return

    # --json: 何かを print する前に stdout を wire 専用に確保する（rich / print は stderr へ）。
    wire_out = claim_jsonl_stdout() if json_output else None

    run_listen(
        dir,
        agent,
        verbose,
        system_audio=system_audio,
        backend_name=_resolve_backend(backend_name, dir),
        language=language,
        wire_out=wire_out,
        backyard_chat=backyard_chat,
        devices=devices,
        audio_control=audio_control,
    )


@shepherd.command("stop")
@click.argument("dir", default=".", required=False)
@click.option(
    "--session-ts",
    "session_ts",
    required=True,
    help="停止する listen セッション ID（listen_started wire の session_ts）",
)
def shepherd_stop(dir: str, session_ts: str) -> None:
    """Request a graceful stop of a running `shepherd listen` session (#1699).

    Windows では SIGTERM 相当が listen プロセスに届かないため、desktop の「終了」は
    このコマンドで host 停止センチネルを書く。listen 側は検知して会議を畳み、
    post-meeting（議事録生成）まで走ってから自然終了する。
    """
    from doggies.commands.shepherd.listen_ipc import request_listen_stop

    sentinel = request_listen_stop(dir, session_ts)
    click.echo(f"停止を要求しました: {sentinel}", err=True)


@shepherd.command("abort")
@click.argument("dir", default=".", required=False)
@click.option("--session-ts", "session_ts", required=True, help="中断する会議後処理のセッション ID")
def shepherd_abort(dir: str, session_ts: str) -> None:
    """Abort a running post-meeting (minutes generation) and record where it was stuck (#2892).

    会議を畳む ``shepherd stop`` とは別の操作。会議後処理中の host と議事録・図解の子は、止まっていた
    箇所（スタック）を RunLog に残し、理由つきの失敗として終わる。議事録の作り直し（regenerate）にも効く。
    """
    from doggies.commands.shepherd.listen_ipc import request_post_meeting_abort

    sentinel = request_post_meeting_abort(dir, session_ts)
    click.echo(f"会議後処理の中断を要求しました: {sentinel}", err=True)


@shepherd.command("chat")
@click.argument("dir", default=".")
@click.option("--session-ts", required=True, help="Active meeting session ID")
@click.option("--question", default=None, help="Private question (Desktop uses JSONL stdin)")
def shepherd_chat(dir: str, session_ts: str, question: str | None) -> None:
    """実行中の会議セッションへ private な質問を送る。"""
    from doggies.commands.shepherd.chat import run_chat

    run_chat(dir, session_ts, question)


@shepherd.command()
@click.argument("url", default="")
@click.option("--dir", "dir", default=".", show_default=True, help="Project directory (default: current dir)")
@_BACKEND_OPTION
@_EFFORT_OPTION
@click.option(
    "--headed",
    is_flag=True,
    default=False,
    help="Show the browser UI (default: headless). Useful for debugging.",
)
@click.option(
    "--lang",
    "language",
    type=click.Choice(SUPPORTED_LANGUAGES),
    default=DEFAULT_LANGUAGE,
    show_default=True,
    help="Transcription language (ISO 639-1).",
)
@click.option(
    "--json",
    "json_output",
    is_flag=True,
    default=False,
    help="Emit machine-readable JSON Lines events on stdout instead of the TUI "
    "(human-readable output moves to stderr).",
)
@click.option("--backyard-chat", is_flag=True, help="Enable private chat control for Desktop")
def join(
    url: str,
    dir: str,
    backend_name: str,
    headed: bool,
    language: str,
    json_output: bool,
    backyard_chat: bool,
) -> None:
    """Join a Teams / Google Meet meeting as a bot and run shepherd.

    URL を省略すると対話プロンプトで入力できます（クォート不要）。
    対応していない URL は、セッションを作る前に断ります。

    Examples:

        shepherd join

        shepherd join 'https://teams.microsoft.com/meet/...'

        shepherd join 'https://meet.google.com/...'
    """
    import click as _click
    from doggies.commands.shepherd.event_handlers import claim_jsonl_stdout, envelope, write_jsonl_line

    # --json: 何かを print する前に stdout を wire 専用に確保する（rich / print は stderr へ）。
    wire_out = claim_jsonl_stdout() if json_output else None

    if not url:
        if wire_out is not None:
            # 非対話（desktop spawn）では prompt がハングするため URL 必須。
            write_jsonl_line(wire_out, envelope("error", {"message": "--json では URL 引数が必須です"}, level="error"))
            raise SystemExit(2)
        url = _click.prompt("Meeting URL")

    # 貼り付け時に末尾へ紛れ込む改行・端末エスケープシーケンス（Shift+Enter 等）で passcode が
    # 壊れて join に失敗するのを防ぐ（#871）。
    from doggies.commands.shepherd.join import sanitize_meeting_url

    url = sanitize_meeting_url(url)

    from doggies.commands.shepherd.listen import run_listen

    run_listen(
        dir,
        join_url=url,
        headless=not headed,
        backend_name=_resolve_backend(backend_name, dir),
        language=language,
        wire_out=wire_out,
        backyard_chat=backyard_chat,
    )


# transcript→議事録 系の shepherd サブコマンドは recordings.py に集約（cli.py 行数肥大回避 / #913, #1105）。
shepherd.add_command(post_meeting_minutes_cmd)
shepherd.add_command(post_meeting_diagram_cmd)
shepherd.add_command(post_meeting_extras_cmd)
shepherd.add_command(active_cmd)
shepherd.add_command(list_recordings_cmd)
shepherd.add_command(regenerate_minutes_cmd)
shepherd.add_command(ingest_cmd)


@shepherd.command("listen-worker")
@click.argument("dir", default=".")
@click.option(
    "--session-ts", required=True, help="セッション ID（/work/.doggies/sessions/{ts}/transcript.txt を tail）"
)
@_BACKEND_OPTION
@_EFFORT_OPTION
@click.option("--agent", default="shepherd", show_default=True, help="Agent to use (host の --agent を伝播)")
@click.option(
    "--lang",
    "language",
    type=click.Choice(SUPPORTED_LANGUAGES),
    default=DEFAULT_LANGUAGE,
    show_default=True,
    help="会議の言語 (ISO 639-1)。host の --lang を伝播する。",
)
@click.option(
    "--chat-only",
    "chat_only",
    is_flag=True,
    default=False,
    help="[内部] 必須。pre-meeting 1 回 + backyard chat だけを処理する（#1357/#1441。会議中の助言は #3185 で撤去）。",
)
def listen_worker(
    dir: str,
    session_ts: str,
    backend_name: str,
    agent: str,
    language: str,
    chat_only: bool,
) -> None:
    """[内部] confined な ENTRYPOINT: バックヤードチャットに答える persistent worker（#913 S1e / #1357）。

    ``shepherd listen`` / ``shepherd join`` を host audio broker + confined LLM worker に分割した worker 側。host broker
    が confinement 越しに spawn する compute 入口で、agent は project だけ見える中で走り（sibling フォルダは
    見えない = #869 不可能）、pre-meeting を 1 回回してから質問に答える。観測 event は
    ``{DIR}/.doggies/sessions/{ts}/worker-events.jsonl`` に 1 行 JSON で追記し、host が tail する（worker は Slack を
    持たない）。SIGTERM / 停止センチネルで graceful 停止する。直接叩く用途は無い。

    ``--chat-only`` は必須。会議中の助言（#3185 で撤去）を回していた頃の呼び方（``--chat-only`` 無し）は断る。
    """
    import sys as _sys

    from doggies.commands.shepherd.listen import run_listen_worker

    if not chat_only:
        raise click.UsageError("listen-worker は --chat-only が必須です（会議中の助言は #3185 で無くなりました）。")

    _sys.exit(
        run_listen_worker(
            dir,
            session_ts=session_ts,
            backend_name=_resolve_backend(backend_name, dir),
            agent=agent,
            language=language,
        )
    )


@cli.group()
def doberman() -> None:
    """Run doberman (plan & progress management) operations."""
    pass


def _doberman_chat_options(command):
    """``chat`` が受ける引数。"""
    for option in reversed(
        (
            _EFFORT_OPTION,
            click.option("--owner-pid", type=int, default=None, hidden=True),
            click.option("--client-id", default=None, hidden=True),
            click.option("--usage-alias", default=None, hidden=True),
            click.option("--close-on-eof", is_flag=True, help="Close when the Desktop driver disconnects."),
            click.argument("dir", default="."),
            click.option(
                "--chat-key", "chat_key", default=None, help="Stable conversation key (sk1- plus 32 hex digits)."
            ),
            click.option(
                "--require-existing", is_flag=True, help="Refuse a missing conversation instead of creating one."
            ),
            click.option("--backend", "backend_name", default=None),
            click.option("--json", "json_output", is_flag=True, help="Emit JSONL conversation events."),
        )
    ):
        command = option(command)
    return command


def _doberman_chat(
    dir: str,
    chat_key: str | None,
    require_existing: bool,
    backend_name: str | None,
    json_output: bool,
    owner_pid: int | None,
    close_on_eof: bool,
    client_id: str | None = None,
    usage_alias: str | None = None,
) -> None:
    from doggies.commands.doberman.chat import run_interactive, run_chat

    resolved_backend = _resolve_backend(backend_name, dir, stages=("doberman-reframe", "doberman-digest"))
    if not json_output and owner_pid is None and _stdio_is_tty():
        run_interactive(dir, backend_name=resolved_backend, chat_key=chat_key, require_existing=require_existing)
        return
    run_chat(
        dir,
        chat_key=chat_key,
        require_existing=require_existing,
        backend_name=resolved_backend,
        json_output=json_output,
        owner_pid=owner_pid,
        close_on_eof=close_on_eof,
        client_id=client_id,
        usage_alias=usage_alias,
    )


@doberman.command("chat", cls=WireErrorCommand)
@_doberman_chat_options
def doberman_chat(
    dir: str,
    chat_key: str | None,
    require_existing: bool,
    backend_name: str | None,
    json_output: bool,
    owner_pid: int | None,
    client_id: str | None,
    usage_alias: str | None,
    close_on_eof: bool,
) -> None:
    """Dobermanと会話する。端末では会話の画面を開き、--jsonではJSON Linesでやり取りする。

    画面を閉じると、同じ会話を続けるコマンド（--chat-key 付き）を表示する。

    \f
    標準入力と標準出力がどちらも端末で ``--json`` が無いときは、Husky と同じ会話の画面を開き、
    自分自身を ``--json`` で子として起動する（#3424）。それ以外は、confined な会話のプロセスとして
    stdin の prompt/stop/close の JSON の行を読む（desktop が起動する口）。host が confined 子へ渡す
    ``--owner-pid`` が付いた呼び出しは画面を開かない。
    """
    _doberman_chat(
        dir,
        chat_key,
        require_existing,
        backend_name,
        json_output,
        owner_pid,
        close_on_eof,
        client_id,
        usage_alias,
    )


@doberman.command("index")
@click.argument("purpose", required=False)
@click.option("--source", "paths", multiple=True, help="原本の案件相対パス。複数回指定できます。")
@click.option("--scope", multiple=True, help="自動更新する案件相対フォルダ。配下の指定原本と同じ拡張子を対象にします。")
@click.option("--refresh", is_flag=True, help="保存済みの巡回結果で自動更新を再試行します。")
@click.option("--rebuild", is_flag=True, help="手順書と同じ版の原本から再構築します。")
@click.option("--worker", is_flag=True, hidden=True)
@_BACKEND_OPTION
@_EFFORT_OPTION
def doberman_index(
    purpose: str | None,
    paths: tuple[str, ...],
    scope: tuple[str, ...],
    refresh: bool,
    rebuild: bool,
    worker: bool,
    backend_name: str | None,
) -> None:
    """現在の案件で目的と対象を指定し、提案を確認して個人索引を作ります。"""
    from doggies.commands.doberman import index_proposal, personal_index

    if refresh and (rebuild or purpose or paths or scope or worker):
        raise click.UsageError("--refresh は単独で指定してください。")
    if rebuild and (purpose or paths or scope):
        raise click.UsageError("--rebuild と目的・原本の再指定は併用できません。")
    if worker:
        from doggies.services import confinement

        if not confinement.is_confined() or not backend_name:
            raise click.UsageError("内部処理は隔離した子でのみ実行できます。")
        index_proposal.child(Path.cwd(), backend_name)
        return
    personal_index.run(purpose, paths, rebuild, _resolve_backend(backend_name), scope, refresh)


@doberman.command("context-proposal", cls=WireErrorCommand, hidden=True)
@click.argument("dir", default=".")
@click.option("--status", is_flag=True, help="基本文脈の字数と、返事待ちの整理の提案を JSON で確認する。")
def doberman_context_proposal(dir: str, status: bool) -> None:
    """Read the key-context size and the tidy conversation waiting for a reply (Desktop の整備欄が読む、#237).

    読むだけで、何も始めない。キーコンテクストの更新は、自動巡回（``patrol --auto``）が議事録で確定した事実だけを
    反映し、判断が要ることは通常の会話で相談する（Issue #312。更新案の作成・見送りの指定は無くした）。
    """
    if not status:
        raise click.UsageError(
            "--status を指定してください。更新案の作成・見送りは無くなりました"
            "（確定した事実は自動巡回が反映し、ほかは会話で相談します）。"
        )
    from doggies.commands.doberman.context_proposals import run_status

    run_status(dir)


@doberman.command("list-chats", cls=WireErrorCommand)
@click.argument("dir", default=".")
@click.option("--json", "json_output", is_flag=True, default=False, help="Emit a single JSON envelope line.")
def doberman_list_chats(dir: str, json_output: bool) -> None:
    """List Doberman chats that have saved turns, newest update first, without running an LLM (Issue #412)."""
    from doggies.commands.saved_conversations import run_list_chats

    run_list_chats(dir, "doberman", json_output=json_output)


@doberman.command("chat-turns", cls=WireErrorCommand)
@click.argument("dir", default=".")
@click.option("--chat-key", "chat_key", required=True)
@click.option("--json", "json_output", is_flag=True, default=False, help="Emit a single JSON envelope line.")
def doberman_chat_turns(dir: str, chat_key: str, json_output: bool) -> None:
    """Show the saved turns of one Doberman conversation (#183).

    desktop は一覧（``list-chats``）を先に出し、会話を選んだときだけこの経路で本文を読む。
    """
    from doggies.commands.saved_conversations import run_chat_turns

    run_chat_turns(dir, "doberman", chat_key=chat_key, json_output=json_output)


@doberman.command("delete-chat", cls=WireErrorCommand)
@click.argument("dir", type=click.Path(exists=True, file_okay=False))
@click.option("--chat-key", "chat_key", required=True)
@click.option("--json", "json_output", is_flag=True)
def doberman_delete_chat(dir: str, chat_key: str, json_output: bool) -> None:
    """Delete one closed Doberman chat and its conversation folder, preserving business files and logs (Issue #412)."""
    from doggies.commands.doberman.conversations import run_delete

    run_delete(dir, chat_key, json_output=json_output)


@doberman.command("fork-chat", cls=WireErrorCommand)
@click.argument("dir", type=click.Path(exists=True, file_okay=False))
@click.option("--from", "source", required=True, help="分岐元の会話の鍵。")
@click.option("--chat-key", "chat_key", default=None, help="新しい会話の鍵（省略時は払い出す）。")
@click.option("--backend", "backend_name", default=None)
@click.option("--json", "json_output", is_flag=True)
def doberman_fork_chat(
    dir: str, source: str, chat_key: str | None, backend_name: str | None, json_output: bool
) -> None:
    """会話を分岐する。元の会話を変えずに、確定した発言をコピーした新しい会話を作る。

    開くのは doberman chat --chat-key <新しい鍵>。最初の依頼にだけ、コピーした発言を添える。
    """
    from doggies.commands.doberman.conversations import run_fork

    resolved_backend = _resolve_backend(backend_name, dir, stages=("doberman-reframe", "doberman-digest"))
    run_fork(dir, source, chat_key, backend_name=resolved_backend, json_output=json_output)


#: ``patrol`` の実行内容を決める指定（1 つだけ）→ 併せて使える指定（Issue #334）。ここに無い組み合わせは何も
#: 書く前に拒否する（``_patrol_mode``）。``--check-id`` は ``--auto`` だけ。
_PATROL_MODES: dict[str, tuple[str, ...]] = {
    "--all": (),
    "--sniff": ("--target", "--progress"),
    "--bury": ("--target", "--limit"),
    "--tag": ("--target", "--limit"),
    "--index": (),
    "--auto": (),
    "--due": (),
    "--stopped": (),
}


def _patrol_mode(flags: dict[str, bool], given: dict[str, bool], *, json_output: bool) -> str | None:
    """``patrol`` の実行内容を決める指定を 1 つに決める（無ければ ``None`` = 旧来の 1 対象の整備）。

    ``flags`` は実行内容を決める指定、``given`` は併せて付けられた指定。矛盾は、何も書く前に使い方の誤りにする。
    """
    modes = [name for name, on in flags.items() if on]
    if len(modes) > 1:
        raise click.UsageError(f"{' と '.join(modes)} は同時に使えません。")
    mode = modes[0] if modes else None
    if given["--check-id"] and mode != "--auto":
        raise click.UsageError("--check-id は --auto と併せて使います。")
    if mode is None:
        if given["--progress"]:
            raise click.UsageError("--progress は --sniff --json と併せて使います。")
        return None
    allowed = (*_PATROL_MODES[mode], "--check-id")
    refused = [name for name, on in given.items() if on and name not in allowed]
    if refused:
        raise click.UsageError(f"{mode} と {'・'.join(refused)} は併せて使えません。")
    if mode in ("--bury", "--tag") and not given["--target"]:
        raise click.UsageError(f"{mode} には --target を指定してください。")
    if given["--progress"] and not json_output:
        raise click.UsageError("--progress は --json と併せて使います。")
    return mode


@doberman.command("patrol", cls=WireErrorCommand)
@click.argument("dir", default=".")
@click.option(
    "--target",
    type=click.Choice(["minutes", "work", "data"]),
    default=None,
    help="対象。--bury・--tag には必須、--sniff は付けなければ全対象。ほかの指定のときは付けない。",
)
@click.option(
    "--limit",
    type=click.IntRange(min=0),
    default=20,
    show_default=True,
    help=(
        "1 回の実行で LLM に読ませる議事録・作業・データの上限。0 なら LLM を使わず、"
        "移動（議事録と作業）と目次の作り直しだけをする。--tag ではタグを補う件数の上限、--bury では "
        "MAINTENANCE.md でしまう先を選ぶ件数の上限（日付の整理には効かない）。"
    ),
)
@click.option(
    "--judge-limit",
    "judge_limit",
    type=click.IntRange(min=0),
    default=None,
    help=(
        "MAINTENANCE.md でしまう先を LLM に判断させる上限。省略すると --limit と同じ。日付の整理には効かない（#3433）。"
    ),
)
@_BACKEND_OPTION
@_EFFORT_OPTION
@click.option("--json", "json_output", is_flag=True, default=False, help="Emit a single JSON envelope line.")
@click.option(
    "--all",
    "all_targets",
    is_flag=True,
    default=False,
    help="議事録・作業・データの未整備を、無くなるまで 200 件ずつ整備し、台帳に残す（自動整備、#3489）。",
)
@click.option(
    "--sniff",
    is_flag=True,
    default=False,
    help="調べるだけ。未整備の件数・しまう予定・整備では直らない問題を出す（何も書き換えず、LLM も呼ばない）。",
)
@click.option(
    "--bury", "bury_step", is_flag=True, default=False, help="しまう工程だけを行い、目次を作り直す（タグは書かない）。"
)
@click.option(
    "--tag", "tag_step", is_flag=True, default=False, help="タグを補う工程だけを行い、目次を作り直す（移動しない）。"
)
@click.option(
    "--index",
    "index_only",
    is_flag=True,
    default=False,
    help="全対象の目次だけを作り直す（移動もタグの補完もせず、LLM も呼ばない）。",
)
@click.option(
    "--progress",
    is_flag=True,
    default=False,
    help="--sniff --json と併せて、確定した分から途中経過の行を出す（最後の sniff_completed は同じ）。",
)
@click.option("--auto", is_flag=True, help="プロジェクトで変更のある対象だけを自動整備する。")
@click.option("--due", is_flag=True, default=False, help="資料の差分から整備の要否を確認する。")
@click.option("--stopped", is_flag=True, default=False, help="実行中の自動整備を、利用者が止めたと台帳に残す。")
# Issue #336 で無くした指定。受け取るのは、何も始める前に移行先を案内して断るためだけ（残さないと click が、
# 似た名前の内部用の --bury-run を候補に出す）。
@click.option("--dry-run", "dry_run", is_flag=True, default=False, hidden=True)
# host が移動を済ませてから confined の子を起こすときに付ける（利用者は使わない、#3205）。
@click.option("--bury-run", "bury_run", default=None, hidden=True)
# --all の host が対象ごとに confined の子を起こすときに付ける（利用者は使わない、#3489）。
# context はフォルダの対象ではなく、--auto の host が起こすキーコンテクストの自動反映（Issue #312）。
@click.option(
    "--all-target", "all_target", type=click.Choice(["minutes", "work", "data", "context"]), default=None, hidden=True
)
# Desktop が --due の返した変更ありの確認の識別子を --auto に渡す（利用者は使わない、#238）。
@click.option("--check-id", "check_id", default=None, hidden=True)
@click.pass_context
def doberman_patrol(
    ctx: click.Context,
    dir: str,
    target: str | None,
    limit: int,
    judge_limit: int | None,
    backend_name: str | None,
    json_output: bool,
    dry_run: bool,
    all_targets: bool,
    sniff: bool,
    bury_step: bool,
    tag_step: bool,
    index_only: bool,
    progress: bool,
    auto: bool,
    due: bool,
    stopped: bool,
    bury_run: str | None,
    all_target: str | None,
    check_id: str | None,
) -> None:
    """議事録を月別・年別のフォルダへ移し、タグを補い、本人の全件目録 を作り直す
    （#3204、#3205、#3206、#3493）。

    移動は LLM を使わない。先月までの議事録を Minutes/YYYYMM/ へ、去年までの分を Minutes/YYYY/YYYYMM/ へ移す。
    タグの補完は既定で LLM を使う。タグ（議事録の先頭）の欠けた議事録を古い順に --limit 件まで 1 件ずつ
    LLM に読ませ、参加者と議題を frontmatter に書き足す（本文は変えない）。残りは同じコマンドをもう一度実行すると
    続きから進む。--limit 0 なら LLM を使わず、移動と目次の作り直しだけをする。

    --target work は、先月以前の作業フォルダを同じ名前のまま 3_Work/YYYYMM/（今年）・3_Work/YYYY/YYYYMM/
    （去年以前）へ移し（LLM なし、#3308）、作業フォルダごとにタグ（直下の TAG.md。概要・前の作業）の欠けた項目を
    埋め、本人の全件目録 を作り直す（#3210、#3569）。タグが無い・欠けている・
    読めない作業だけを新しい順に --limit 件まで LLM に読ませる。値のある項目は書き換えない。

    --target data は、2_Data/ 直下のファイルをフォルダへ移し、ファイルを直接持つフォルダごとにタグ（TAG.md。概要・
    話題・受領元と、中のファイルの 1 件 1 行）を作り、本人の全件目録 を作り直す（#3501）。
    まだ調べていないデータを 1 件ずつ調べ（中身を読む）、行の無いファイルとフォルダを、合わせて --limit 回まで LLM に
    聞く。--limit 0 は中身を読まない。

    --all は議事録・作業・データの未整備を、無くなるまで 200 件ずつ整備し、前回の結果を .doggies/doberman/patrol.json
    に残す（#3489）。手動の --all は自動整備の当日停止と確認の記録を変えない（#226）。
    --due は資料の差分から整備の要否を返す（変更なしを確認してから 60 分未満なら
    資料を調べ直さず recently_checked と答える。#223。確認日時は RunLog にだけ残す、#248）。資料を調べ直したときは
    キーコンテクストの自動反映の要否も判定して context に載せる（#249、Issue #312）。変更ありの確認には
    check_id を返し、それを受け取った --auto が全対象を正常に終えたら、その確認から 60 分未満も同じく省く（#238）。
    --auto は必要な対象だけを処理し、その後に、議事録で確定した事実・決定だけをキーコンテクスト（0_KeyContext/ の
    charter.md・stakeholders.md）へ反映する（Issue #312。利用者の返事を待たない。曖昧・矛盾・根拠不足は見送り、
    置き換わった記述は history.md に残す）。反映した後も文字数上限を超えていれば、整理の会話を割り当てて --json の
    知らせに載せる（Issue #506）。手動の --all はどちらもしない。
    --stopped は実行中の自動整備を利用者が止めたと残す。
    プロジェクト設定 doberman.auto_patrol を false にすると、--due は時期ではないと答える。

    整備の一部だけを頼むときは、次のどれか 1 つを付ける（Issue #334）。
    --sniff は調べるだけ（何も書き換えず、LLM も呼ばない。--target を付けなければ全対象）。
    --bury --target <対象> はしまう工程だけ、--tag --target <対象> はタグを補う工程だけを行い、目次を作り直す。
    --index は全対象（議事録・作業・ルーチン・データ）の目次だけを作り直す。移動もタグの補完もせず、LLM も
    呼ばない（写しに残った同じ ID の付け直しだけは行う）。各対象の検査結果を返し、検査・公開の失敗時は前版を保つ。

    --all・--sniff・--bury・--tag・--index・--auto・--due・--stopped は 1 つだけ使う。--target は --sniff・--bury・
    --tag、--limit は --bury・--tag、--progress は --sniff とだけ併せられ、--judge-limit とは併せられない。

    \b
    整備の入口はこの patrol だけ（Issue #336）。以前の書き方は次のように直す。
    doberman sniff [--target <対象>] → patrol --sniff [--target <対象>]
    doberman tag --target <対象> → patrol --tag --target <対象>
    doberman bury --target <対象> → patrol --bury --target <対象>
    目次だけを作り直す tag --target <対象> --limit 0 → patrol --index（全対象を 1 回で作り直す）
    --dry-run（patrol・tag・bury）→ patrol --sniff --target <対象>（結果は sniff の形で、しまう予定は bury に入る）
    """
    if dry_run:
        raise click.UsageError(
            "--dry-run は無くなりました。何も変えずに調べるときは "
            "doggies doberman patrol --sniff [--target <対象>] を使います。"
        )
    from doggies.commands.doberman import patrol_all
    from doggies.commands.doberman.patrol import run_index, run_patrol

    flags = {
        "--all": all_targets,
        "--sniff": sniff,
        "--bury": bury_step,
        "--tag": tag_step,
        "--index": index_only,
        "--auto": auto,
        "--due": due,
        "--stopped": stopped,
    }
    given = {
        "--target": target is not None,
        "--limit": ctx.get_parameter_source("limit") is not click.core.ParameterSource.DEFAULT,
        "--judge-limit": judge_limit is not None,
        "--progress": progress,
        "--all-target": all_target is not None,
        "--bury-run": bury_run is not None,
        "--check-id": check_id is not None,
    }
    mode = _patrol_mode(flags, given, json_output=json_output)
    if mode == "--sniff":
        from doggies.commands.doberman.sniff import run_sniff

        run_sniff(dir, target=target, json_output=json_output, progress=progress)
        return
    if mode == "--index":
        raise SystemExit(run_index(dir, json_output=json_output))
    if mode in ("--bury", "--tag"):
        assert target is not None  # _patrol_mode が確かめた
        raise SystemExit(
            run_patrol(
                dir,
                target=target,
                limit=limit,
                backend_name=_resolve_backend(backend_name, dir),
                json_output=json_output,
                verb=mode.removeprefix("--"),
            )
        )
    if due:
        raise SystemExit(
            patrol_all.run_due(dir, json_output=json_output, backend_name=_resolve_backend(backend_name, dir))
        )
    if stopped:
        raise SystemExit(patrol_all.run_stopped(dir, json_output=json_output))
    if all_target is not None:
        resolved = _resolve_backend(backend_name, dir)
        raise SystemExit(patrol_all.run_child(dir, target=all_target, backend_name=resolved, bury_run=bury_run))
    if mode in ("--all", "--auto"):
        raise SystemExit(
            patrol_all.run_all(
                dir,
                backend_name=_resolve_backend(backend_name, dir),
                json_output=json_output,
                auto=auto,
                check_id=check_id,
            )
        )
    if target is None:
        raise click.UsageError(
            "--target を指定してください（全対象を整備するときは --all、調べるだけなら --sniff、"
            "目次だけを作り直すなら --index）。"
        )
    raise SystemExit(
        run_patrol(
            dir,
            target=target,
            limit=limit,
            judge_limit=judge_limit,
            backend_name=_resolve_backend(backend_name, dir),
            json_output=json_output,
            bury_run=bury_run,
        )
    )


@doberman.command("groom", cls=WireErrorCommand)
@click.argument("dir", type=click.Path(exists=True, file_okay=False))
@click.option(
    "--only",
    "only",
    multiple=True,
    metavar="ID",
    help="指定した ID の候補だけを、条件を調べ直してから削除する（繰り返し可。先に調べた一覧は要らない）。",
)
@click.option(
    "--confirm-migrated",
    is_flag=True,
    help="全員が同期・移行済みで旧版を使っていないと確認した場合のみ指定。旧目次の調査時と選択削除時に必要。",
)
@click.option("--only-stdin", is_flag=True, help="削除する ID の配列を UTF-8 の JSON 1 行で標準入力から読む。")
@click.option("--json", "json_output", is_flag=True, default=False, help="Emit a single JSON envelope line.")
@click.option(
    "--progress",
    is_flag=True,
    default=False,
    help="--json と併せて、調べ終えた種類から途中経過の行を出す（最後の groom_planned は同じ）。",
)
def doberman_groom(
    dir: str, confirm_migrated: bool, only: tuple[str, ...], only_stdin: bool, json_output: bool, progress: bool
) -> None:
    """候補を一覧にし、--only または --only-stdin で選んだものだけを削除する（LLM 不使用）。

    削除は元に戻せません。OneDrive などの同期フォルダでは、共有している全員から消えます。
    サイズは論理サイズで、手元に実体が無いファイルは消しても手元の空きは増えません。
    選んだものが 1 件でも消えなかったら、終了コードは 1（消せた分は消したまま）。
    調べられなかった種類があれば、ほかの種類の候補は出したうえで終了コードは 1。
    """
    if progress and not json_output:
        raise click.UsageError("--progress は --json と併せて使います。")
    if progress and (only or only_stdin):
        raise click.UsageError("--progress は削除する ID を指定せず候補を調べるときだけ使います。")
    from doggies.commands.doberman.groom import run_groom

    raise SystemExit(
        run_groom(
            dir,
            confirmed=confirm_migrated,
            only=only,
            only_stdin=only_stdin,
            json_output=json_output,
            progress=progress,
        )
    )


@doberman.command("objects", cls=WireErrorCommand, hidden=True)
@click.argument("dir", type=click.Path(exists=True, file_okay=False))
@click.option("--target", type=click.Choice(["minutes", "work", "routine", "data"]))
@click.option("--page", type=click.IntRange(min=0, max=2147483647), default=0)
@click.option("--json", "json_output", is_flag=True, required=True)
def doberman_objects(dir: str, target: str | None, page: int, json_output: bool) -> None:
    """整備パネル用に全件目録の件数または一部を返す。"""
    from doggies.commands.doberman.minutes_ledger import _emit, _project
    from doggies.commands.doberman.object_catalog import browse

    _emit("object_listed", browse(_project(dir, json_output), target, page), json_output=json_output)


@doberman.command("maintenance-init", cls=WireErrorCommand)
@click.argument("dir", type=click.Path(exists=True, file_okay=False))
@click.option(
    "--target",
    "targets",
    multiple=True,
    type=click.Choice(["minutes", "work", "data"]),
    help="置く対象（繰り返し可）。付けなければ全対象。",
)
@click.option("--dry-run", is_flag=True, default=False, help="何も書かず、置く予定の対象と標準の内容を出す。")
@click.option("--json", "json_output", is_flag=True, default=False, help="Emit a single JSON envelope line.")
def doberman_maintenance_init(dir: str, targets: tuple[str, ...], dry_run: bool, json_output: bool) -> None:
    """整理ルール（MAINTENANCE.md）の無い対象にだけ、標準のルールを置く（LLM 不使用、#9）。

    既にある・拒否されている対象には触らず、上書きしない。対象のフォルダが無ければ置かない。
    置いても資料は動かさず、次の巡回から使われる。
    """
    from doggies.commands.doberman.maintenance_init import run_maintenance_init

    raise SystemExit(run_maintenance_init(dir, targets=targets, dry_run=dry_run, json_output=json_output))


@cli.group()
def doctor() -> None:
    """実行環境と犬の挙動を診断する（``env`` は事前検査、``shepherd`` / ``husky`` / ``doberman`` は事後診断）。"""
    pass


@doctor.command("report")
@click.argument("project", type=click.Path(path_type=Path))
@click.option("--confirm", help="確認した内容の照合値。内容が一致した場合のみ ZIP を作成する。")
def doctor_report(project: Path, confirm: str | None) -> None:
    """指定した案件の不具合報告に添える診断情報を確認する。送信はしない。"""
    from doggies.commands.doctor_report import report

    report(project, confirm)


@doctor.command("env")
@click.option(
    "--json",
    "json_output",
    is_flag=True,
    default=False,
    help="機械可読な JSON を stdout へ出す（人間向けの表の代わり）。",
)
@click.option("--lang", "language", default=DEFAULT_LANGUAGE, show_default=True, help="STT 資産を確認する言語。")
def doctor_env(json_output: bool, language: str) -> None:
    """この端末で犬がどこまで動くかを、何も起こす前に検査する（LLM 不使用・read-only）。

    confinement が persistent worker（listen の pre-meeting / chat）を持つか、wire が
    UTF-8 で書けるか、whisper / systap / 認証が揃っているかを 1 度に出す。到達不能な
    spine があれば exit code 1（検証スクリプトの前段ゲートに使える）。
    """
    import sys as _sys

    from doggies.commands.doctor_env import run_doctor_env

    _sys.exit(run_doctor_env(json_output=json_output, language=language))


@doctor.command("shepherd")
@click.argument("dir", default=".")
@click.option("-n", "--limit", default=5, show_default=True, type=int, help="診断する直近 run の最大件数")
@_BACKEND_OPTION
@_EFFORT_OPTION
def doctor_shepherd(dir: str, limit: int, backend_name: str) -> None:
    """直近の RunLog を LLM に読ませ、shepherd listen / join の挙動を診断する。

    `~/.doggies/logs/projects/<案件キー>/shepherd/` の直近 run（summary.json / events.jsonl）を読み、
    黙った失敗・音声が取れない・会議に入れない等の問題と原因・対処を報告する。
    `~/.doggies/logs/projects/<案件キー>/tool/`（plugin の host 道具の呼び出し）の直近 run も同じ診断に含める。
    read-only（何も変更・実行しない）。
    """
    import sys as _sys

    from doggies.commands.shepherd.doctor import run_doctor

    _sys.exit(run_doctor(dir, backend_name=_resolve_backend(backend_name, dir), limit=limit))


@doctor.command("husky")
@click.argument("dir", default=".")
@click.option("-n", "--limit", default=5, show_default=True, type=click.IntRange(min=1))
@click.option("--json", "json_output", is_flag=True, help="認識合わせと実行の遷移をJSONで出す。")
def doctor_husky(dir: str, limit: int, json_output: bool) -> None:
    """直近のHuskyの認識合わせ・実行を既存ログから診断する（LLM不使用）。"""
    from doggies.commands.husky.doctor import run_doctor

    raise SystemExit(run_doctor(dir, limit=limit, json_output=json_output))


@doctor.command("doberman")
@click.argument("dir", default=".")
@click.option("-n", "--limit", default=5, show_default=True, type=click.IntRange(min=1))
@click.option("--json", "json_output", is_flag=True, help="実行ごとの結果と失敗理由をJSONで出す。")
def doctor_doberman(dir: str, limit: int, json_output: bool) -> None:
    """直近のドーベルマンの文脈メンテ・確認台帳・容量の整理を既存ログから診断する（LLM不使用、#2590）。"""
    from doggies.commands.doberman.doctor import run_doctor

    raise SystemExit(run_doctor(dir, limit=limit, json_output=json_output))


@cli.group()
def husky() -> None:
    """Run husky operations."""
    pass


def _stdio_is_tty() -> bool:
    import sys as _sys

    return _sys.stdin.isatty() and _sys.stdout.isatty()


@husky.command("chat", cls=WireErrorCommand)
@click.argument("dir", default=".")
@click.option(
    "--chat-key",
    "chat_key",
    default=None,
    help="続ける会話の鍵（省略時は新しい会話を払い出し、chat_started に載せる）。",
)
@click.option("--require-existing", is_flag=True, help="既存の会話記録が無ければ起動しない。")
@_BACKEND_OPTION
@_EFFORT_OPTION
@click.option(
    "--json",
    "json_output",
    is_flag=True,
    default=False,
    help="Emit machine-readable JSON Lines progress on stdout (human-readable output moves to stderr).",
)
# host が confined 子へ渡す口（#2373 / #2442）。利用者が渡すものではない。
@click.option("--plugin-delivery", default=None, hidden=True)
@click.option("--bind-resolution", default=None, hidden=True)
@click.option("--owner-pid", type=int, default=None, hidden=True)
@click.option("--client-id", default=None, hidden=True)
@click.option("--usage-alias", default=None, hidden=True)
def husky_chat(
    dir: str,
    chat_key: str | None,
    require_existing: bool,
    backend_name: str,
    json_output: bool,
    plugin_delivery: str | None,
    bind_resolution: str | None,
    owner_pid: int | None,
    client_id: str | None,
    usage_alias: str | None,
) -> None:
    """Huskyと会話する。端末では会話の画面を開き、--jsonではJSON Linesでやり取りする。

    画面を閉じると、同じ会話を続けるコマンド（--chat-key 付き）を表示する。

    \f
    標準入力と標準出力がどちらも端末で ``--json`` が無いときは、Husky と同じ会話の画面を開き、
    自分自身を ``--json`` で子として起動する（#3420。名前は #3461 で chat に改めた）。それ以外は、
    会話ごとに 1 本の confined プロセスとして会話を回す（#2684）。stdin の
    ``{"type": "prompt" | "stop" | "close"}`` の JSON の行を読み、LLM backend をターンを
    またいで開いたままにする。stdout の wire は ``turn_key`` / ``ready`` / ``prompt_sent`` /
    ``turn_stopped`` を含む。同じ会話の依頼は一度に 1 件で、前の依頼の終わり（``turn_completed`` /
    ``turn_stopped`` / ``turn_failed``）より前に届いた依頼は ``turn_in_progress`` で断る（Issue #386）。
    host が confined 子へ渡す隠しの指定が付いた呼び出しは画面を開かない。
    """
    resolved_backend = _resolve_backend(backend_name, dir, stages=("husky-chat",))
    host_handoff = plugin_delivery is not None or bind_resolution is not None or owner_pid is not None
    if not json_output and not host_handoff and _stdio_is_tty():
        from doggies.commands.husky.interactive import run_interactive

        run_interactive(dir, backend_name=resolved_backend, chat_key=chat_key, require_existing=require_existing)
        return
    from doggies.commands.husky.chat import run_chat

    run_chat(
        dir,
        chat_key=chat_key,
        require_existing=require_existing,
        backend_name=resolved_backend,
        json_output=json_output,
        plugin_delivery=plugin_delivery,
        bind_resolution=bind_resolution,
        owner_pid=owner_pid,
        client_id=client_id,
        usage_alias=usage_alias,
    )


@husky.command("delete-chat", cls=WireErrorCommand)
@click.argument("dir", default=".")
@click.option("--chat-key", "chat_key", required=True)
@click.option("--json", "json_output", is_flag=True)
def husky_delete_chat(dir: str, chat_key: str, json_output: bool) -> None:
    """Delete one Husky chat and its conversation folder. A running chat is refused (Issue #412)."""
    from doggies.commands.saved_conversations import run_delete_chat

    run_delete_chat(dir, "husky", chat_key=chat_key, json_output=json_output)


@husky.command("fork-chat", cls=WireErrorCommand)
@click.argument("dir", default=".")
@click.option("--from", "source", required=True, help="分岐元の会話の鍵。")
@click.option("--chat-key", "chat_key", default=None, help="新しい会話の鍵（省略時は払い出す）。")
@_BACKEND_OPTION
@click.option("--json", "json_output", is_flag=True)
def husky_fork_chat(dir: str, source: str, chat_key: str | None, backend_name: str | None, json_output: bool) -> None:
    """会話を分岐する。元の会話を変えずに、確定した発言をコピーした新しい会話を作る。

    開くのは husky chat --chat-key <新しい鍵>。最初の依頼にだけ、コピーした発言を添える。
    """
    from doggies.commands.husky.chat_fork import run_fork_chat

    resolved_backend = _resolve_backend(backend_name, dir, stages=("husky-chat",))
    run_fork_chat(dir, source=source, chat_key=chat_key, backend_name=resolved_backend, json_output=json_output)


@husky.command("list-chats", cls=WireErrorCommand)
@click.argument("dir", default=".")
@click.option(
    "--json",
    "json_output",
    is_flag=True,
    default=False,
    help="Emit a single chats_listed JSON Lines envelope on stdout instead of a human list.",
)
def husky_list_chats(dir: str, json_output: bool) -> None:
    """List chats that have saved turns, newest update first (Issue #412).

    desktop がプロジェクトを開いた時に読み、過去のチャットをスレッド一覧へ復元する経路。
    """
    from doggies.commands.saved_conversations import run_list_chats

    run_list_chats(dir, "husky", json_output=json_output)


@husky.command("chat-turns", cls=WireErrorCommand)
@click.argument("dir", default=".")
@click.option("--chat-key", "chat_key", required=True)
@click.option(
    "--json",
    "json_output",
    is_flag=True,
    default=False,
    help="Emit a single chat_turns_listed JSON Lines envelope on stdout instead of a human list.",
)
def husky_chat_turns(dir: str, chat_key: str, json_output: bool) -> None:
    """Show the saved turns of one chat (#173).

    desktop は一覧（``list-chats``）を先に出し、会話を選んだときだけこの経路で本文を読む。
    """
    from doggies.commands.husky.journal import run_chat_turns

    run_chat_turns(dir, chat_key=chat_key, json_output=json_output)


class _ToolGroup(click.Group):
    """``<plugin>:<name>`` を plugin の host 道具として解決する（#2441）。固定の道具（``exec``）はそのまま。"""

    def get_command(self, ctx: click.Context, cmd_name: str) -> click.Command | None:
        command = super().get_command(ctx, cmd_name)
        if command is None and ":" in cmd_name:
            from doggies.commands.tool.plugin_tool import plugin_tool_command

            return plugin_tool_command(cmd_name)
        return command


@cli.group(cls=_ToolGroup)
def tool() -> None:
    """Tools a dog calls from inside confinement, and plugin tools that run on the host.

    core 自身の道具（``exec --python``）は、犬が confinement の中から呼ぶ専用の口（#2432）。
    人や desktop が叩くコマンドは置かない（CI の smoke test が ``exec --python`` を叩くのは、
    檻の中と同じ実行経路を検証するため）。

    plugin の host 道具（``doggies tool <plugin>:<name> [args...]``。#2421 意思決定 13、#2441）は
    檻の外で利用者の権限で動くもので、利用者が host で直接叩く経路（TTY で呼び出しごとに承認）と、
    犬が檻の中から turn の途中で頼む中継（#2451。利用者が ``doggies project tool allow`` で事前に
    出した許可だけで判定）の 2 つを持つ。どちらも封筒（request.json / result.json）で受け渡し、
    RunLog に残す。
    """
    pass


@tool.command("exec", context_settings=_PASSTHROUGH_ARGS)
@click.option("--python", "python_", is_flag=True, required=True, help="Python モードで実行する")
@click.option("-m", "module", default=None, help="スクリプトの代わりにモジュールを実行する（python -m 相当）")
@click.argument("args", nargs=-1, type=click.UNPROCESSED)
def tool_exec(python_: bool, module: str | None, args: tuple[str, ...]) -> None:
    """Run a Python script with doggies' own interpreter.

    desktop 配布版（frozen sidecar）は python を外部に露出しないため、husky スキルの
    分析・描画スクリプトは本コマンドを唯一の実行経路にする（#1148）。dev（venv）でも
    同じコマンドが venv の python で動き、両 world の経路が分岐しない。
    """
    import sys as _sys

    from doggies.commands.tool.exec_python import run_exec_python

    _sys.exit(run_exec_python(module, args))


@tool.command("migrate-memory")
@click.option("--dir", "project", type=click.Path(exists=True, file_okay=False, path_type=Path), required=True)
def tool_migrate_memory(project: Path) -> None:
    """Move legacy memory once. Stop all dogs and editors for this project first."""
    from doggies.commands.tool.memory import run_migrate_memory

    raise SystemExit(run_migrate_memory(project))


@tool.command("memory")
@click.option(
    "--origin",
    type=click.Choice(["desktop"]),
    default=None,
    help="Host-only caller that is not a dog (desktop's memory view, #3079). Rejected inside the sandbox.",
)
def tool_memory(origin: str | None) -> None:
    """Operate on shared project memory using a JSON request on stdin."""
    from doggies.commands.tool.memory import run_memory

    raise SystemExit(run_memory(origin))


@tool.command("husky-research-mcp", hidden=True)
def tool_husky_research_mcp() -> None:
    """Serve Husky's public source retrieval tool inside the Codex confinement."""
    from doggies.commands.husky.research_fetch import main

    main()


@tool.command("memory-mcp", hidden=True)
@click.option("--write", "writable", is_flag=True, help="Allow write/delete (host-bound, #3682).")
def tool_memory_mcp(writable: bool) -> None:
    """Shared project memory MCP transport for a confined Codex thread."""
    from doggies.commands.tool.memory_mcp import main

    main(writable=writable)


@tool.command("doberman-context-mcp", hidden=True)
@click.argument("chat_key", required=False)
def tool_doberman_context_mcp(chat_key: str | None) -> None:
    """Serve Doberman's project-bound context operations to Codex."""
    from doggies.commands.doberman.context_mcp import main

    main(chat_key)


@tool.command("shepherd-doctor-guides-mcp", hidden=True)
@click.argument("guide_ids", nargs=-1)
def tool_shepherd_doctor_guides_mcp(guide_ids: tuple[str, ...]) -> None:
    """Serve the indexed diagnostic guides to Shepherd's read-only stage."""
    from doggies.commands.shepherd.doctor_guides import main

    main(guide_ids)


@tool.command("shepherd-minutes-mcp", hidden=True)
@click.argument("target_rel")
@click.argument("state_file")
def tool_shepherd_minutes_mcp(target_rel: str, state_file: str) -> None:
    """Serve Shepherd's one-minutes writer to a confined Codex thread."""
    from doggies.commands.shepherd.minutes_mcp import main

    main(target_rel, state_file)


@cli.group()
def models() -> None:
    """List the LLM models each dog/stage uses."""
    pass


@models.command("available")
@click.option("--backend", type=click.Choice(["claude", "codex"]), required=True)
@click.option("--json", "json_output", is_flag=True)
def models_available(backend: str, json_output: bool) -> None:
    """接続先のモデル候補を取得する。"""
    from doggies.commands.models.available import run_available

    raise SystemExit(run_available(backend, json_output))


@models.command("list")
@click.argument("project_dir", default=".")
@click.option(
    "--backend",
    type=click.Choice(["claude", "codex"]),
    default=None,
    help="列挙に使う LLM backend。省略時は設定カスケードで決める（#2037）。",
)
@click.option("--json", "json_output", is_flag=True, default=False, help="Emit a single JSON envelope line.")
def models_list(project_dir: str, backend: str | None, json_output: bool) -> None:
    """List each dog/stage's effective AI model (desktop 用・read-only)。"""
    import sys as _sys

    from doggies.commands.models.list import run_models

    from doggies.services.llm import factory

    if backend is None:
        backend, source = factory.resolve_backend_name(Path(project_dir))
    else:
        source = "flag"
    _sys.exit(run_models(project_dir, backend=backend, backend_source=source, json_output=json_output))


@cli.group("activation")
def activation_group() -> None:
    """利用の許諾（fat のインストーラだけが求める activation key file）を確かめる。"""


@activation_group.command("status")
@click.option("--json", "json_output", is_flag=True, default=False, help="Emit a single JSON envelope line.")
def activation_status_cmd(json_output: bool) -> None:
    """置き場（~/.doggies/activation/）のファイルを確かめ、この PC のアカウントで使えるかを返す。"""
    import sys as _sys

    from doggies.commands.activation import run

    _sys.exit(run(json_output=json_output))


@activation_group.command("import")
@click.argument("file", type=click.Path(dir_okay=False, path_type=Path))
@click.option("--json", "json_output", is_flag=True, default=False, help="Emit a single JSON envelope line.")
def activation_import_cmd(file: Path, json_output: bool) -> None:
    """activation key file（FILE）を確かめて置き場へ写し、使えるかを返す。既存のファイルは上書きしない。"""
    import sys as _sys

    from doggies.commands.activation import run

    _sys.exit(run(file, json_output=json_output))


@cli.group()
def deps() -> None:
    """Ensure and inspect doggies' dependencies (models, tools, SBOM, third-party notices)."""
    pass


@deps.command("ensure")
@click.option(
    "--stt-models",
    is_flag=True,
    default=False,
    help="STT（文字起こし）モデルだけを揃える。省略時は shepherd の全依存を揃える。",
)
@click.option(
    "--model",
    type=click.Choice(_MODEL_KEYS),
    default=None,
    help="設定に関わらず、この文字起こしモデル 1 本だけを揃える（#2993）。",
)
@click.option(
    "--pack",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help=(
        "依存パックのフォルダから、ダウンロードせずに入れる。models/<ファイル名> の文字起こしのモデルと、"
        "plugins/<name>/ の plugin（経過は ~/.doggies/logs/deps/ の RunLog、結果は doctor env）。"
    ),
)
@click.option(
    "--json",
    "json_output",
    is_flag=True,
    default=False,
    help="Emit machine-readable JSON Lines progress on stdout.",
)
def deps_ensure(stt_models: bool, model: str | None, pack: Path | None, json_output: bool) -> None:
    """依存を揃える（未取得のものだけ取る冪等コマンド・#2434）。

    実体は ``shepherd setup`` のアセット宣言で、ここは呼ぶだけ（husky の取得物は #2946 で無くなった）。
    ``--pack`` は ``commands/deps/pack.py`` が RunLog を開き、モデルに続けて plugin も入れる（#59）。
    """
    import sys as _sys

    from doggies.commands.deps.ensure import run_ensure

    if pack is not None:
        _sys.exit(run_ensure(pack=pack, json_output=json_output))
    if model is not None:
        _sys.exit(run_ensure(model=model, json_output=json_output))
    _sys.exit(run_ensure(stt_models=stt_models, json_output=json_output))


@deps.command("sbom")
@click.option("--json", "json_output", is_flag=True, default=False, help="Emit a single JSON envelope line.")
def deps_sbom(json_output: bool) -> None:
    """同梱 SBOM（CycloneDX）を読み出す（desktop の「構成」タブ用・read-only）。"""
    import sys as _sys

    from doggies.commands.deps.sbom import run_sbom

    _sys.exit(run_sbom(json_output=json_output))


@deps.command("notices")
@click.option("--json", "json_output", is_flag=True, default=False, help="Emit a single JSON envelope line.")
def deps_notices(json_output: bool) -> None:
    """同梱の第三者ライセンス告知を読み出す（desktop の「構成」タブ用・read-only）。"""
    import sys as _sys

    from doggies.commands.deps.notices import run_notices

    _sys.exit(run_notices(json_output=json_output))
