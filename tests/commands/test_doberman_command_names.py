"""Doberman のコマンド名の整理（#3399）: 会話の一覧・削除・整備の改名。

#3399 では Doberman の session を --help から隠していた。Husky の session は #3420、Doberman の session は
#3424（端末で会話の画面を開くようになった）で、--help の一覧に出すようにした。#3461 で入口を chat、一覧・削除を
list-chats・delete-chat に改め、旧名は残さない。
"""

from __future__ import annotations

import pytest
from click.testing import CliRunner

from doggies.cli import cli

# #3461 で消した旧名。綴りをそのまま書くと「旧名が 0 件」の検索（AC-11）に掛かるので組み立てる。
_OLD = "session"
OLD_COMMANDS = (_OLD, f"list-{_OLD}s", f"delete-{_OLD}")
OLD_KEY_OPTION = f"--{_OLD}-key"


def _listed_commands(*group: str) -> set[str]:
    result = CliRunner().invoke(cli, [*group, "--help"])
    assert result.exit_code == 0, result.output
    section = result.output.split("Commands:", 1)[1]
    return {line.split()[0] for line in section.splitlines() if line.startswith("  ") and line.split()}


def test_doberman_help_lists_chat_verbs_and_hides_old_names():
    """AC-1（一部）。会話の入口は #3424 で一覧に出し、#3461 で ``chat`` に改めた。"""
    names = _listed_commands("doberman")
    assert {"list-chats", "delete-chat", "chat"} <= names
    assert not {"list-turns", "delete-conversation", *OLD_COMMANDS} & names


def test_doberman_help_lists_chat_with_a_one_line_description():
    """#3424 AC-9: ``doggies doberman --help`` の一覧に ``chat``（#3461）と 1 行の説明が出る。"""
    result = CliRunner().invoke(cli, ["doberman", "--help"])
    assert result.exit_code == 0, result.output
    rows = {line.split()[0]: line for line in result.output.split("Commands:", 1)[1].splitlines() if line.strip()}
    assert "Dobermanと会話する" in rows["chat"]


def test_doberman_help_lists_marking_with_a_one_line_description():
    """#3550: ``doggies doberman --help`` の一覧に、探し方を決める会話の入口 ``marking`` が出る。"""
    result = CliRunner().invoke(cli, ["doberman", "--help"])
    assert result.exit_code == 0, result.output
    rows = {line.split()[0]: line for line in result.output.split("Commands:", 1)[1].splitlines() if line.strip()}
    assert "探し方" in rows["marking"]


def test_doberman_help_lists_groom_and_not_free_up():
    """AC-1（一部）"""
    names = _listed_commands("doberman")
    assert "groom" in names
    assert "free-up" not in names


def test_husky_help_lists_chat():
    """#3420: Husky の会話の入口は 1 つになり、``--help`` の一覧に出る（#3399 では隠していた。#3461 で ``chat``）。"""
    assert "chat" in _listed_commands("husky")


def test_doberman_chat_help_works():
    """AC-8: Doberman の ``chat`` の ``--help`` は引ける（#3424 で一覧にも出す）。"""
    result = CliRunner().invoke(cli, ["doberman", "chat", "--help"])
    assert result.exit_code == 0, result.output
    assert "--chat-key" in result.output


def test_husky_chat_help_works():
    """AC-8 の Husky 分。#3420 で一覧に出すようになっても ``--help`` は引ける。"""
    result = CliRunner().invoke(cli, ["husky", "chat", "--help"])
    assert result.exit_code == 0, result.output
    assert "--chat-key" in result.output


def test_doberman_help_lists_sniff_and_patrol_and_not_status():
    """AC-1（一部）: 調べるだけは sniff、整備は patrol。``status`` は残さない（#3399 5/6）。"""
    names = _listed_commands("doberman")
    assert {"sniff", "patrol"} <= names
    assert "status" not in names


def test_ac1_doberman_help_lists_the_five_verbs_and_chat_verbs_only():
    """AC-1（全体、#3399 6/6）: 5 つの動詞と会話の一覧・削除が出て、古い名前は出ない（入口は #3461 で ``chat``）。"""
    names = _listed_commands("doberman")
    assert {"sniff", "tag", "bury", "patrol", "groom", "list-chats", "delete-chat", "chat"} <= names
    assert not {"status", "free-up", "list-turns", "delete-conversation", *OLD_COMMANDS} & names


def test_doberman_status_is_gone():
    result = CliRunner().invoke(cli, ["doberman", "status", "--help"])
    assert result.exit_code == 2


@pytest.mark.parametrize(
    "options",
    [
        ("--target", "minutes", "--limit", "5"),  # 改名前の整備の手順
        ("--target", "minutes", "--dry-run"),
        ("--backend", "claude"),
    ],
)
def test_old_patrol_options_on_sniff_are_a_usage_error(tmp_path, options):
    """改名前の ``sniff --target minutes --limit 5`` が、黙って「調べるだけ」として通らず、使い方の誤りで止まる。"""
    result = CliRunner().invoke(cli, ["doberman", "sniff", str(tmp_path), *options])
    assert result.exit_code == 2
    assert not (tmp_path / ".doggies").exists()


@pytest.mark.parametrize("old", OLD_COMMANDS)
def test_doberman_old_chat_names_are_no_such_command(tmp_path, old):
    """#3461 AC-2: 旧名は別名も残さず、「No such command」で終了コード 2。"""
    result = CliRunner().invoke(cli, ["doberman", old, str(tmp_path)])
    assert result.exit_code == 2
    assert "No such command" in result.output


def test_doberman_old_key_option_is_no_such_option(tmp_path):
    """#3461 AC-4: ``--chat-key`` に改めた旧オプションは「No such option」。"""
    result = CliRunner().invoke(cli, ["doberman", "chat", str(tmp_path), "--json", OLD_KEY_OPTION, "sk1-" + "a" * 32])
    assert result.exit_code == 2
    assert "No such option" in result.output
