"""プロジェクトのパスが長くても Husky の会話の記録が書け、隔離とリンクの検査は変わらない（#3296）。

記録のファイルは、doggies 自身が開く・置き換える・消すその場でだけ拡張長の綴り（``paths.long_path``）を使う。
ここでは、(1) 拡張長の綴りが通常の綴りと同じファイルを指すこと、(2) 深い場所でも記録が書けること、
(3) 外を指す綴り・ジャンクション・ハードリンクでは書かないこと、(4) 子に見える値（隔離の許可の一覧）と
tool-gate の判定が変わらないこと、(5) 拡張長の綴りを使う場所が増えていないこと、を固定する。

Windows の 260 文字の上限と拡張長の綴りに関わるものは Windows だけで動く（他の OS では skip）。
"""

from __future__ import annotations

import os
import re
import uuid
from pathlib import Path

import pytest

from doggies.commands import conversation_history, pinned_files, saved_conversations
from doggies import paths
from doggies.commands.husky import journal
from doggies.commands.husky import chat as chat_module
from doggies.commands.session_lock import SessionLockError
from doggies.paths import long_path
from doggies.services.confinement import tool_gate, windows_tool_gate
from doggies.services.runlog import RunLog

from tests.commands.conversation_folder_fixtures import save_turn
from tests.link_fixtures import make_dir_link

windows = pytest.mark.skipif(os.name != "nt", reason="Windows の 260 文字の上限と拡張長の綴り")


def _listed(project: Path) -> list[dict]:
    with RunLog(cwd=project, dog="husky", run_kind="list-chats") as log:
        return saved_conversations.list_chats(log, project, "husky")


def deep_project(base: Path, length: int) -> Path:
    """絶対パスがちょうど ``length`` 文字のフォルダを作って返す。"""
    path = os.path.abspath(base)
    remaining = length - len(path)
    if remaining < 2:
        pytest.skip(f"一時フォルダが長すぎて {length} 文字の project を作れない")
    while remaining > 0:
        take = min(remaining - 1, 100)
        if remaining - 1 - take == 1:
            take -= 1  # 残りを 1 文字にしない（区切りだけになる）
        path += os.sep + "p" * take
        remaining -= take + 1
    assert len(path) == length
    os.makedirs(long_path(path), exist_ok=True)
    return Path(path)


# --- (1) 拡張長の綴りは、通常の綴りと同じファイルを指す ------------------------------------------------


@windows
def test_long_path_names_the_same_object_as_the_normal_spelling(tmp_path):
    """末尾のドット・空白、``..``、``/`` の綴りでも、``abspath`` してから付けるので同じファイルを指す。"""
    project = tmp_path / "project"
    project.mkdir()
    spellings = [str(project), str(project) + ".", str(project) + " ", str(project) + r"\x\..", project.as_posix()]
    for spelling in spellings:
        normal, extended = os.stat(spelling), os.stat(long_path(spelling))
        assert long_path(spelling).startswith("\\\\?\\"), spelling
        assert (normal.st_ino, normal.st_dev) == (extended.st_ino, extended.st_dev), spelling


@windows
def test_long_path_forms():
    assert long_path(r"\\server\share\dir\a.json") == r"\\?\UNC\server\share\dir\a.json"
    assert long_path(r"\\?\C:\already\a.json") == r"\\?\C:\already\a.json"
    assert long_path(r"C:\x\..\y\a.json") == r"\\?\C:\y\a.json"


@pytest.mark.skipif(os.name == "nt", reason="Windows 以外では何もしない")
def test_long_path_is_the_plain_string_off_windows():
    assert long_path(Path("a") / ".." / "b") == str(Path("a") / ".." / "b")


# --- (2) 深い場所でも、会話の記録と再開の記録が書ける ------------------------------------------------


@pytest.mark.parametrize("length", [152, 182])
def test_records_are_written_and_read_back_in_a_deep_project(tmp_path, length):
    project = deep_project(tmp_path, length)
    key = journal.new_chat_key()

    conversation_history.write_record(
        project, "husky", key, {"title": None, "backend": "claude", "session_id": None, "client_id": None}
    )
    conversation_history.write_record(
        project, "husky", key, {"title": "題", "backend": "claude", "session_id": "sess-1", "client_id": None}
    )
    save_turn(project, "husky", key, prompt="q", reply="a")
    assert (conversation_history.read_record(project, "husky", key) or {}).get("session_id") == "sess-1"
    (row,) = _listed(project)
    assert row["chat_key"] == key and row["title"] == "題" and row["error"] is None
    assert len(conversation_history.read_turns(project, "husky", key)[0]) == 1
    if os.name == "nt":
        # 置き換えの一時ファイルは、通常の綴りでは開けない長さになっている（直す前は失敗した）。
        chats = project / journal.SESSIONS_RELDIR
        assert len(str(chats / f"{key}.json.{'0' * 32}.tmp")) > 259


def test_old_temporary_files_do_not_break_the_list(tmp_path):
    """AC-6: 中断で残った置き換えの一時ファイルは、一覧に出ず、一覧を壊さない。"""
    project = deep_project(tmp_path, 160)
    key = journal.new_chat_key()
    conversation_history.write_record(
        project, "husky", key, {"title": None, "backend": "claude", "session_id": None, "client_id": None}
    )
    save_turn(project, "husky", key, prompt="q", reply="a")
    leftover = project / journal.SESSIONS_RELDIR / f"{key}.json.{uuid.uuid4().hex}.tmp"
    with open(long_path(leftover), "w", encoding="utf-8") as stream:
        stream.write("{")

    assert [(row["chat_key"], row["error"]) for row in _listed(project)] == [(key, None)]


# --- (3) 外を指す綴り・リンクでは書かない ---------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    ["..\\sk1-x.json", "../sk1-x.json", "/sk1-x.json", "\\\\?\\C:\\outside.json", "C:outside.json", "a\\b.json"],
)
def test_names_pointing_elsewhere_are_refused_before_opening(tmp_path, name):
    with pytest.raises(pinned_files.JournalError, match="invalid_filename"):
        pinned_files.publish_document(tmp_path, journal.SESSIONS_RELDIR, name, {"x": 1})


@pytest.mark.parametrize("relative", [Path(".."), Path("..") / "outside", Path(".doggies") / ".." / ".."])
def test_relative_folders_pointing_elsewhere_are_refused(tmp_path, relative):
    with pytest.raises(SessionLockError, match="invalid_relative_root"):
        pinned_files.publish_document(tmp_path, relative, "sk1-x.json", {"x": 1})


@windows
@pytest.mark.parametrize("folder", [journal.SESSIONS_RELDIR, journal.HISTORY_RELDIR])
def test_junction_in_a_deep_record_folder_is_refused(tmp_path, folder):
    outside = tmp_path / "outside"
    outside.mkdir()
    project = deep_project(tmp_path, 182)
    (project / folder).parent.mkdir(parents=True)
    make_dir_link(project / folder, outside)

    with pytest.raises(SessionLockError, match="reparse_entry"):
        pinned_files.publish_document(project, folder, f"{journal.new_chat_key()}.json", {"x": 1})
    assert list(outside.iterdir()) == []


@windows
def test_hard_link_to_an_outside_file_is_neither_read_nor_replaced(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    victim = outside / "victim.json"
    victim.write_text('{"secret": true}', encoding="utf-8")
    project = deep_project(tmp_path, 182)
    key = journal.new_chat_key()
    chats = project / journal.SESSIONS_RELDIR
    chats.mkdir(parents=True)
    os.link(long_path(victim), long_path(chats / f"{key}.json"))

    with pytest.raises(pinned_files.JournalError, match="unsafe_file_entry"):
        conversation_history.read_record(project, "husky", key)
    with pytest.raises(pinned_files.JournalError, match="unsafe_file_entry"):
        conversation_history.write_record(
            project, "husky", key, {"title": None, "backend": "claude", "session_id": None, "client_id": None}
        )
    assert victim.read_text(encoding="utf-8") == '{"secret": true}'


@windows
@pytest.mark.parametrize("spelling", [str, long_path])
def test_linked_deep_project_root_is_refused(tmp_path, spelling):
    project = deep_project(tmp_path, 182)
    link = tmp_path / "linked"
    make_dir_link(link, project)

    with pytest.raises(SessionLockError, match="reparse_entry"):
        conversation_history.write_record(
            Path(spelling(link)),
            "husky",
            journal.new_chat_key(),
            {"title": None, "backend": "claude", "session_id": None, "client_id": None},
        )
    assert not (project / ".doggies").exists()


# --- (4) 子に見える値と tool-gate の判定は変わらない -----------------------------------------------------


def test_confinement_plan_of_a_deep_project_keeps_the_normal_spelling(tmp_path):
    project = deep_project(tmp_path, 182)
    session_tmp = tmp_path / "session-tmp"
    session_tmp.mkdir()

    plan = windows_tool_gate.plan(project=project, session_tmp=session_tmp)

    assert plan.project == project.resolve()
    assert plan.write_roots[:2] == (project.resolve(), session_tmp.resolve())
    assert not any(str(root).startswith("\\\\?\\") for root in (*plan.read_roots, *plan.write_roots))


@windows
def test_tool_gate_judges_a_deep_project_the_same_way(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret", encoding="utf-8")
    project = deep_project(tmp_path, 182)
    (project / "inside.txt").write_text("inside", encoding="utf-8")
    make_dir_link(project / "esc", outside)
    roots = (project.resolve(),)
    allowed = {
        "inside.txt": True,
        str(project / "inside.txt"): True,
        long_path(project / "inside.txt"): True,
        "..\\outside\\secret.txt": False,
        str(outside / "secret.txt"): False,
        long_path(outside / "secret.txt"): False,
        "\\\\?\\" + str(project) + "\\..\\outside\\secret.txt": False,
        "esc\\secret.txt": False,
        long_path(project) + "\\esc\\secret.txt": False,
        "\\??\\" + str(outside / "secret.txt"): False,
        "Z:\\elsewhere\\secret.txt": False,
    }
    for raw, expected in allowed.items():
        assert tool_gate.path_within_roots(raw, project, roots) is expected, raw


def test_extended_spelling_is_used_only_where_files_are_opened():
    """拡張長の綴りを使う場所を固定する。増やすときは、子に渡す値・記録・比べる値に混ざらないことを確かめて足す。"""
    source = Path(paths.__file__).parent
    users = sorted(
        path.relative_to(source).as_posix()
        for path in source.rglob("*.py")
        if re.search(r"\blong_path\b", path.read_text(encoding="utf-8"))
    )
    # 会話用フォルダ（#3364）: conversation_folders は記録を開くときだけ、groom は会話用フォルダを数える・固定して
    # 消すときだけ使う（プラン・RunLog にはフォルダの名前だけを残し、識別子の拡張長の形は綴りを自分で組む）。
    # 自動整備の入力の印と作業の一覧（#3667）: patrol_sources と work_sources はフォルダの列挙・stat にだけ使う。
    # 印のキー・RunLog・一覧には起点からの相対パスを出す（拡張長の接頭辞を出さない）。
    # 作業フォルダの中の一覧と資料（Issue #575）: work_tags は作業の中の列挙と先頭の抜粋にだけ使う。一覧には作業からの
    # 相対パスを出し、タグの読み書きと長さの判定は普通の綴りのまま。
    # 記録の読み書き（Issue #388）: pinned_files はファイルを開く・置き換える・一時ファイルを消すときだけ使う。
    # 会話の削除（Issue #412）: saved_conversations は会話用フォルダを固定して消すときだけ使う。
    assert users == [
        "commands/conversation_folders.py",
        "commands/doberman/groom.py",
        "commands/doberman/patrol_sources.py",
        "commands/doberman/work_sources.py",
        "commands/doberman/work_tags.py",
        "commands/pinned_files.py",
        "commands/saved_conversations.py",
        "paths.py",
    ]


# --- 会話を始める前に止める深さ ---------------------------------------------------------------------------


@windows
def test_too_long_path_boundary_is_the_record_folder(tmp_path):
    """記録のフォルダ（project + 29 文字）が作れる上限 247 文字に収まるかで決まる（#201 AC-10）。"""
    assert chat_module._too_long_path(deep_project(tmp_path / "a", 218)) is None
    assert chat_module._too_long_path(deep_project(tmp_path / "b", 219)) == ("chat_record", 248, 247)


@windows
def test_old_lock_length_alone_does_not_stop_the_chat(tmp_path):
    """旧ロック（project + 76 文字）だけが 259 文字を超える深さでも始められる（#201 AC-10）。鍵は project の外。"""
    project = deep_project(tmp_path, 200)
    key = journal.new_chat_key()
    assert len(os.path.join(project, ".doggies/chat/husky/session-locks", f"{key}.lock")) > 259
    assert chat_module._too_long_path(project) is None


@pytest.mark.skipif(os.name == "nt", reason="Windows 以外では上限を見ない")
def test_too_long_path_is_not_checked_off_windows(tmp_path):
    assert chat_module._too_long_path(deep_project(tmp_path, 300)) is None


def test_length_check_covers_every_record_folder():
    """会話の記録のフォルダを足したら、会話を始める前の長さの検査（``_RECORD_RELDIRS``）にも足す（#201）。"""
    folders = {
        value
        for module in (journal,)
        for name, value in vars(module).items()
        if name.endswith("RELDIR") and isinstance(value, Path) and Path(".doggies/chat/husky") in value.parents
    }
    assert folders == set(chat_module._RECORD_RELDIRS)
