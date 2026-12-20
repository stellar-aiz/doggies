"""host 側の失敗を ``--json`` の wire（stdout JSONL）へも流す CLI seam（#1763）。

**なぜ要るか**: confined 化した verb（``husky chat`` / ``shepherd correct``）は、入口で
``confinement.reexec_confined`` により自分自身を confined 再実行する（#1494）。
wire に ``error`` を流す処理は confined 子の中（``_chat`` 等の turn 実行部）にしか無いため、
**再実行より前・再実行そのもの**が失敗すると stdout には 1 行も出ない。click が
``ClickException`` を stderr へ書いて exit 1 するだけなので、desktop の
``spawnDoggies`` から見ると「何も emit せずプロセスが閉じた」ようにしか見えず、
総称エラー（``closed without emitting turn_completed``）に化ける。RunLog は confined 子の
中で初めて開くので、プロジェクト内 ``.doggies/logs/`` にも痕跡が残らない。

実際に Windows（confinement 前提未達）でこれが起き、ユーザーにも開発者にも原因が
一切届かなかった（#1763。当時の enforcement（退役済みの専用ユーザー方式。windows.py。
〜#1767 S5b）の ``_ensure_available`` の fail-closed が
「専用ユーザーが見つかりません。先に ``doggies shepherd windows-setup`` を実行してください。」を
投げていた）。

**なぜ CLI 入口に置くか**: 同じ穴は confined 化済みの全 verb にあるので、犬ごとの
try/except ではなく 1 箇所で塞ぐ。``reexec_confined`` の内側（``services/confinement``）に
置く案は採らない — services 層が JSONL wire 契約と ``--json`` の有無を知ることになり
依存方向（``commands/`` → ``domain/`` → ``services/``）に逆行するうえ、**再実行より前**の
host 処理（``install_user_skills`` / ``sweep_project_skills``）の失敗を拾えない。
click の ``Command`` を差し替える形なら、コマンド本体が投げた ``ClickException`` は
その出所を問わず（再実行の前・中・後のいずれでも）ここを通る。

適用は ``cli.py`` で ``cls=WireErrorCommand`` を明示した verb だけに閉じる。root group に
``command_class`` を仕込んで全 ``--json`` コマンドへ一律に効かせても consumer は壊れない
（``--json`` を持つコマンドはいずれも同じ 1 行 envelope を出しており、単一 JSON ドキュメントを
返す verb は本リポジトリに存在しない。2026-08-14 実測）。それでも一律にしないのは、
**非 confined のコマンドは失敗を自前で ``error`` に変換済み**だからである
（``commands/project.py`` / ``project_settings.py`` の ``_emit_error`` + ``sys.exit``）。
そこへ被せても二重化するだけで、host 側の失敗が誰にも見えないという構造を持つのは
confined 化した verb だけ。効く場所にだけ効かせる。

**取りこぼし（既知）**: 各 verb の入口ガード（dir 不在・prompt 空）は ``ClickException``
ではなく ``_console.print`` + ``sys.exit(1)`` で落ちるため、ここは通らない。#1763 の実障害は
``ClickException`` 経路（enforcement の ``_ensure_available``）なので本 seam で塞がるが、
ガード節を ``ClickException`` へ揃える整理は別途必要。
"""

from __future__ import annotations

import json
import sys
from typing import Any

import click

from doggies.services.jsonl_envelope import envelope
from doggies.commands.jsonl_wire import write_utf8_line


def json_wire_enabled(ctx: click.Context) -> bool:
    """このコマンドが ``--json``（機械可読 wire）で起動されたかを返す。

    フラグの Python 側パラメータ名（現状はどの verb も ``json_output``）に依存しないよう、
    ``--json`` を持つ Option を引いてからその名前で ``ctx.params`` を読む。verb ごとに
    名前が揺れても、``--json`` という CLI 表面さえ同じなら壊れない。
    """
    for param in ctx.command.params:
        if isinstance(param, click.Option) and "--json" in param.opts:
            return bool(ctx.params.get(param.name or ""))
    return False


def emit_wire_error(message: str, extra: dict | None = None) -> None:
    """``error`` envelope を stdout へ 1 行書いて即 flush する。

    envelope 形状 ``{ts, level, stage, event, payload}`` は各犬の ``event_handlers.py``
    （``husky`` / ``shepherd`` / ``doberman``）と同一で、``payload.message``
    も既存の語彙。desktop の判別 union（``DoggiesEnvelope``）に既にある型なので、新しい
    イベントを増やさず ``PROTOCOL_VERSION`` も上げない。

    書き込みは各犬の ``write_jsonl_line`` と同じく ``commands/jsonl_wire`` を通し、書き先の
    encoding に依らず UTF-8 で出す（#1934）。``message`` は click の日本語 ``ClickException``
    なので、ここが locale 依存のままだと **host 側の失敗を desktop へ届けるための seam が
    ja-JP Windows でだけ落ちる**（#1763 が塞いだ穴が同じ環境で開き直る）。
    """
    # ``extra`` は例外が持つ機械向けの項目（``ForkRequired`` の ``fork_reason`` など、Issue #383）。
    record = envelope("error", {"message": message, **(extra or {})}, level="error")
    write_utf8_line(sys.stdout, json.dumps(record, ensure_ascii=False))


class WireErrorCommand(click.Command):
    """``--json`` 実行中の ``ClickException`` を stdout の ``error`` イベントにも流す ``click.Command``。

    例外は**握り潰さず再 raise する**。click 標準の stderr 出力（``Error: ...``）と
    exit code 1 は従来どおりで、増えるのは stdout の 1 行だけ。人間向け経路
    （``--json`` なし）には何の影響も無い。
    """

    def invoke(self, ctx: click.Context) -> Any:
        try:
            return super().invoke(ctx)
        except click.ClickException as exc:
            if json_wire_enabled(ctx):
                emit_wire_error(exc.format_message(), getattr(exc, "wire_payload", None))
            raise
