"""``WireErrorCommand``（host 側失敗を wire へ流す CLI seam）のテスト（#1763）。

- ``--json`` 実行中の ``ClickException`` が stdout の ``error`` イベントになる
- ``--json`` 無しでは stdout を汚さない（人間向け経路は従来どおり stderr のみ）
- 例外は握り潰さず、click 標準の exit code 1 と stderr 出力を保つ
- ``--json`` フラグの解決が Python 側パラメータ名に依存しない
- confined 化済みの verb が seam を通る（``cls=`` の付け忘れ・剥がれを防ぐ契約）
"""

from __future__ import annotations

import json

import click
import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.wire_errors import WireErrorCommand, json_wire_enabled

#: ``reexec_confined`` で自分自身を confined 再実行する verb（#1494 / #1668 / #1669 / #1277 / #1947）。
#: この経路は失敗が confined 子より前に起きうるため、必ず seam を通っていなければならない。
CONFINED_VERBS = [
    ("husky", "chat"),
    ("shepherd", "correct"),
    ("doberman", "chat"),
]


def _lookup(group_name: str, command_name: str) -> click.Command:
    parent = cli.get_command(click.Context(cli), group_name)
    assert isinstance(parent, click.Group), f"{group_name} が group ではない"
    command = parent.get_command(click.Context(parent), command_name)
    assert command is not None, f"{group_name} {command_name} が見つからない"
    return command


#: 実障害（#1763）は Windows enforcement の fail-closed メッセージだったが、この seam 自体は
#: メッセージの中身に依存しない。当時の enforcement は #1767 S5b で退役したため、ここでは
#: enforcement 非依存の任意メッセージで代替する。
_BOOM_MESSAGE = "confinement の前提を満たしていません。セットアップ手順を確認してください。"


@click.command(cls=WireErrorCommand)
@click.option("--json", "json_output", is_flag=True, default=False)
@click.option("--boom", is_flag=True, default=False)
def _sample(json_output: bool, boom: bool) -> None:
    """テスト用の最小コマンド。"""
    if boom:
        raise click.ClickException(_BOOM_MESSAGE)
    click.echo("ok")


class TestWireErrorCommand:
    def test_click_exception_becomes_an_error_event_on_stdout(self):
        result = CliRunner().invoke(_sample, ["--json", "--boom"])

        assert result.exit_code == 1
        lines = [line for line in result.stdout.splitlines() if line.strip()]
        assert len(lines) == 1, f"error イベント 1 行だけのはず: {lines}"
        envelope = json.loads(lines[0])
        assert envelope["event"] == "error"
        assert envelope["level"] == "error"
        # desktop の判別 union（DoggiesEnvelope）が要求するフィールドを満たす。
        assert envelope["stage"] is None
        assert isinstance(envelope["ts"], str)
        assert envelope["payload"]["message"] == _BOOM_MESSAGE

    def test_exception_is_reraised_so_stderr_and_exit_code_are_unchanged(self):
        result = CliRunner().invoke(_sample, ["--json", "--boom"])

        assert result.exit_code == 1
        assert _BOOM_MESSAGE in result.stderr

    def test_human_path_leaves_stdout_untouched(self):
        result = CliRunner().invoke(_sample, ["--boom"])

        assert result.exit_code == 1
        assert result.stdout == ""
        assert _BOOM_MESSAGE in result.stderr

    def test_success_emits_nothing_extra(self):
        result = CliRunner().invoke(_sample, ["--json"])

        assert result.exit_code == 0
        assert result.stdout == "ok\n"


class TestJsonFlagResolution:
    """``--json`` の解決が Python 側パラメータ名に依存しないこと（#1763 の実装上の注意）。"""

    def test_resolves_regardless_of_parameter_name(self):
        @click.command(cls=WireErrorCommand)
        @click.option("--json", "emit_wire", is_flag=True, default=False)
        def renamed(emit_wire: bool) -> None:
            raise click.ClickException("boom")

        result = CliRunner().invoke(renamed, ["--json"])

        assert json.loads(result.stdout.strip())["event"] == "error"

    def test_absent_json_option_is_false(self):
        @click.command(cls=WireErrorCommand)
        def plain() -> None:  # pragma: no cover - 呼ばれない
            pass

        assert json_wire_enabled(click.Context(plain)) is False

    @pytest.mark.parametrize(("group_name", "command_name"), CONFINED_VERBS)
    def test_confined_verbs_expose_a_resolvable_json_flag(self, group_name: str, command_name: str):
        command = _lookup(group_name, command_name)
        options = [p for p in command.params if isinstance(p, click.Option) and "--json" in p.opts]
        assert len(options) == 1, f"{group_name} {command_name} の --json が 1 つでない"

        param_name = options[0].name
        assert param_name is not None
        ctx = click.Context(command)
        ctx.params = {param_name: True}
        assert json_wire_enabled(ctx) is True


@pytest.mark.parametrize(("group_name", "command_name"), CONFINED_VERBS)
def test_confined_verbs_go_through_the_seam(group_name: str, command_name: str):
    """confined 化済み verb は ``cls=WireErrorCommand`` を通る（#1763）。

    ここが落ちたら、その verb は host 側で失敗したとき desktop に総称エラーしか
    届かない状態へ戻っている。
    """
    assert isinstance(_lookup(group_name, command_name), WireErrorCommand)
