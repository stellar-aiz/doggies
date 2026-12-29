"""本人の目録への移行と複製元の判定。全て一時案件の本物のファイルを使う。"""

import json
import shutil

import pytest
from click.testing import CliRunner

from doggies.services.runlog_paths import project_logs
from doggies.cli import cli
from doggies.commands import pinned_files
from doggies.commands.index import database, files
from doggies.domain.common.object_types import bundled_object_types
from doggies.domain.common.tags import read_tag
from doggies.services import confinement
from doggies.utils.object_id import new_id

OWNER = "one@local"


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.delenv(confinement.IN_CONTAINER_ENV, raising=False)
    monkeypatch.setattr(files, "owner_name", lambda: OWNER)
    monkeypatch.setattr(files, "device_id", lambda: "a" * 32)
    return tmp_path


def patrol(project, *args, success=True):
    result = CliRunner().invoke(cli, ["doberman", "patrol", str(project), *(args or ["--index"]), "--json"])
    assert result.exit_code == (0 if success else 1), (result.exception, result.output)
    return json.loads(result.output.splitlines()[-1])["payload"]


def work(project, name, key, previous=None):
    folder = project / "3_Work" / name
    folder.mkdir(parents=True)
    fields = f"previous_work: {previous}\n" if previous else ""
    (folder / "TAG.md").write_text(f"---\nid: {key}\n{fields}---\n", encoding="utf8")
    return folder


def key_at(folder):
    return read_tag((folder / "TAG.md").read_bytes(), bundled_object_types(), "work").id


def query(project):
    return database.read(files.published(project, OWNER), OWNER, "query", "select id,path,properties from _objects")[
        "rows"
    ]


def test_legacy_copy_then_move_with_reference(project):
    from doggies.domain.doberman import index_page

    key = new_id("work")
    old = work(project, "元", key)
    row = index_page.Row("3_Work/元/", {"id": key})
    legacy = project / index_page.page_path("work")
    legacy.parent.mkdir(parents=True)
    spec = index_page.PAGES["work"]
    work_type = index_page.bundled_object_types().get("work")
    assert work_type is not None
    legacy.write_bytes(index_page.render(work_type, [row], spec.title, spec.intro))
    copy = shutil.copytree(old, old.with_name("写し"))
    work(project, "後", new_id("work"), key)
    patrol(project)
    assert key_at(old) == key and key_at(copy) != key
    legacy.unlink(missing_ok=True)
    old.rename(old.with_name("移動"))
    patrol(project)
    assert (key, "3_Work/移動", "{}") in query(project)
    assert any(json.loads(props).get("previous_work") == key for _, _, props in query(project))
    shutil.copytree(copy, old)
    patrol(project)
    assert key_at(old) != key_at(copy)


@pytest.mark.parametrize("conflict", [True, False])
def test_ambiguous_history(project, monkeypatch, conflict):
    key = new_id("work")
    a = work(project, "甲", key)
    if conflict:
        patrol(project)
        with monkeypatch.context() as m:
            m.setattr(files, "owner_name", lambda: "two@local")
            files.refresh_objects(project, "missing", [("work", "3_Work/乙", {"id": key})])
    b = work(project, "乙", key)
    before = files.published(project, OWNER)
    other = files.published(project, "two@local")
    patrol(project)
    assert key_at(a) == key_at(b) == key
    assert files.published(project, OWNER) == before
    assert files.published(project, "two@local") == other
    assert any(
        '"conflict"' in p.read_text(encoding="utf-8") if conflict else '"no_history"' in p.read_text(encoding="utf-8")
        for p in project_logs(project).rglob("events.jsonl")
    )


def test_target_keeps_other_kinds_and_publication_failure(project, monkeypatch):
    note = project / "1_Communication/Minutes/a.md"
    note.parent.mkdir(parents=True)
    note.write_text(f"---\nid: {new_id('minutes')}\n---\n# 件名", encoding="utf-8")
    patrol(project)
    before = query(project)
    assert len(before) == 1
    note.unlink()
    work(project, "対象", new_id("work"))
    patrol(project, "--tag", "--target", "work", "--limit", "0")
    assert before[0] in query(project) and len(query(project)) == 2
    image = files.published(project, OWNER)
    replace = pinned_files.replace_file

    def fail(directory, fd, name, *args, **kwargs):
        if name == files.DB_NAME:
            raise OSError("failure")
        return replace(directory, fd, name, *args, **kwargs)

    monkeypatch.setattr(pinned_files, "replace_file", fail)
    patrol(project, success=False)
    assert files.published(project, OWNER) == image


def test_desktop_pages(project):
    def browse(*args):
        r = CliRunner().invoke(cli, ["doberman", "objects", "--json", *args, "--", str(project)])
        assert r.exit_code == 0, (r.output, r.exception)
        return json.loads(r.output)["payload"]

    assert browse()["reason"] == "absent"
    v = files.refresh_objects(project, "missing", [])
    assert browse() == {"counts": {}, "items": [], "reason": None, "offset": 0}
    files.refresh_objects(project, v, [("work", f"3_Work/{i:02}", {"id": new_id("work")}) for i in range(51)])
    assert browse()["counts"] == {"work": 51}
    assert len(browse("--target", "work")["items"]) == 50
    assert browse("--target", "work", "--page", "1")["items"][0]["path"] == "3_Work/50"
    (project / files.ROOT / OWNER / files.DB_NAME).write_bytes(b"broken")
    assert browse()["reason"]
