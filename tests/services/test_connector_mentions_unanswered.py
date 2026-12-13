"""置き場から、まだ応えていないメンションを拾う（#177 第 2 段）。

案件のフォルダは同期先からも書けるので、置いた後も検査する。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from doggies.services.connector_mentions import answer_path, answer_state, find_unanswered, read_checked
from doggies.services.connector_store import ConnectorError, providers
from tests.link_fixtures import make_symlink

from .test_connector_mentions import ME, OTHER, Chat, _at, _mention, chat  # noqa: F401


def _find(chat: Chat):  # noqa: F811
    (entry,) = providers("mentions")
    return find_unanswered(chat.project, entry)


def _receive(chat: Chat, *rows: dict) -> list[Path]:  # noqa: F811
    chat.reply(list(rows))
    code, payload = chat.run()
    assert code == 0, payload
    return [Path(path) for path in payload["paths"]]


def _answer(mention: Path, **fields: object) -> None:
    target = answer_path(mention)
    target.parent.mkdir(exist_ok=True)
    target.write_text(json.dumps(fields), encoding="utf-8")


def test_a_received_mention_is_found_with_the_hash_of_what_was_checked(chat):  # noqa: F811
    (path,) = _receive(chat, _mention())
    found = _find(chat)
    assert [m.path for m in found.mentions] == [path]
    assert found.mentions[0].sha256 == hashlib.sha256(path.read_bytes()).hexdigest()
    assert found.skipped == {}


def test_oldest_mention_comes_first(chat):  # noqa: F811
    paths = _receive(chat, _mention("m1", at=_at(minutes=1)), _mention("m2", at=_at(minutes=9)))
    assert [m.path for m in _find(chat).mentions] == paths[::-1]


def test_a_mention_with_a_draft_is_not_found_again(chat):  # noqa: F811
    (path,) = _receive(chat, _mention())
    _answer(path, status="draft", attempts=1)
    found = _find(chat)
    assert found.mentions == [] and found.skipped == {"answered": 1}


def test_a_failed_answer_is_retried_once(chat):  # noqa: F811
    (path,) = _receive(chat, _mention())
    _answer(path, status="failed", attempts=1)
    assert [m.path for m in _find(chat).mentions] == [path]
    assert answer_state(answer_path(path)) == (None, 1)
    _answer(path, status="failed", attempts=2)
    assert _find(chat).skipped == {"gave_up": 1}


@pytest.mark.parametrize("content", ["{", "[]", '{"status": "failed"}', '{"status": "failed", "attempts": true}'])
def test_a_broken_answer_is_never_answered_twice(chat, content):  # noqa: F811
    (path,) = _receive(chat, _mention())
    _answer(path)
    answer_path(path).write_text(content, encoding="utf-8")
    assert _find(chat).skipped == {"answer_unreadable": 1}


def test_planted_files_are_skipped_with_a_reason(chat):  # noqa: F811
    (path,) = _receive(chat, _mention())
    folder = path.parent
    others = hashlib.sha256(b"x").hexdigest()[:32]
    (folder / f"{others}.json").write_text(json.dumps(_mention("x", OTHER)), encoding="utf-8")
    (folder / f"{'b' * 32}.json").write_text(json.dumps(_mention("y", ME)), encoding="utf-8")
    (folder / f"{'c' * 32}.json").write_text("{", encoding="utf-8")
    make_symlink(folder / f"{'d' * 32}.json", path)
    (folder / "memo.txt").write_text("x", encoding="utf-8")
    found = _find(chat)
    assert [m.path for m in found.mentions] == [path]
    assert found.skipped == {"others": 1, "wrong_name": 1, "invalid": 1, "link": 1}


def test_old_mentions_are_not_answered(chat):  # noqa: F811
    (path,) = _receive(chat, _mention())
    path.write_text(json.dumps(_mention(at=_at(hours=25))), encoding="utf-8")
    assert _find(chat).skipped == {"expired": 1}


def test_nothing_received_yet_is_not_an_error(chat):  # noqa: F811
    assert _find(chat).mentions == []


def test_without_my_id_nothing_is_read(chat):  # noqa: F811
    chat.configure(user=None)
    with pytest.raises(ConnectorError) as raised:
        _find(chat)
    assert raised.value.detail_code == "no_user_id"


def test_a_file_changed_after_the_check_is_refused(chat):  # noqa: F811
    (path,) = _receive(chat, _mention())
    (found,) = _find(chat).mentions
    assert read_checked(path, found.sha256)["id"] == "m1"
    path.write_text(json.dumps(_mention("m1", ref="other")), encoding="utf-8")
    with pytest.raises(ValueError):
        read_checked(path, found.sha256)
