"""旧目次を調査した時点と、選択を適用する時点の差を一時案件で検査する。"""

import json

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.doberman import object_catalog, retired_pages
from doggies.commands.index import files
from doggies.domain.doberman import index_page
from doggies.services import confinement
from doggies.utils.object_id import new_id


def run(project, command, *args):
    result = CliRunner().invoke(cli, ["doberman", command, "--json", *args, "--", str(project)])
    assert result.exit_code in (0, 1), (result.exception, result.output)
    payload = json.loads(result.output.splitlines()[-1])["payload"]
    if "candidates" in payload:  # 終了済みの端末内ログ（規則 4）は実行直後でも候補に出る（#571）。旧目次だけを見る
        payload["candidates"] = [item for item in payload["candidates"] if item["rule"] != 4]
    return payload


@pytest.fixture
def pages(tmp_path, monkeypatch):
    monkeypatch.delenv(confinement.IN_CONTAINER_ENV, raising=False)
    monkeypatch.setattr(files, "owner_name", lambda: "one@local")
    monkeypatch.setattr(files, "device_id", lambda: "a" * 32)
    paths = {
        "minutes": "1_Communication/Minutes/20261201_1030_定例.md",
        "data": "2_Data/資料/TAG.md",
        "work": "3_Work/調査/TAG.md",
        "routine": "3_Work/Routine/週次/TAG.md",
    }
    for kind, path in paths.items():
        p = tmp_path / path
        p.parent.mkdir(parents=True)
        field = {"work": "", "minutes": "title: 定例\n", "data": "name: テスト\n", "routine": "name: テスト\n"}[kind]
        p.write_text(f"---\nid: {new_id(kind)}\n{field}---\n内容", encoding="utf8")
    (tmp_path / "2_Data/資料/a.txt").write_text("a")
    result = {}
    for kind, location, values in object_catalog.collect(tmp_path, retired_pages.KINDS):
        page = tmp_path / index_page.page_path(kind)
        page.parent.mkdir(parents=True)
        page.write_bytes(index_page.legacy_bytes(kind, [index_page.Row(location, values)]))
        result[kind] = page
    assert result.keys() == paths.keys()
    return result


def groom(project, *ids):
    return run(project, "groom", "--confirm-migrated", *(arg for key in ids for arg in ("--only", key)))


def test_selection(tmp_path, pages):
    assert not groom(tmp_path)["candidates"]
    run(tmp_path, "patrol", "--index")
    assert not run(tmp_path, "groom")["candidates"]
    for name in ("INDEX.md", "ALL_INDEX.md", "MAINTENANCE.md", "TAG.md"):
        (tmp_path / name).write_bytes(pages["work"].read_bytes())
    items = groom(tmp_path)["candidates"]
    ids = {item["id"].split(":")[1]: item["id"] for item in items}
    assert ids.keys() == pages.keys()
    assert all(item["size_bytes"] == (tmp_path / item["path"]).stat().st_size for item in items)
    assert run(tmp_path, "groom", "--only", ids["data"])["kept"]
    pages["work"].write_bytes(pages["work"].read_bytes() + b"edit")
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file() and p != pages["data"]}
    report = groom(tmp_path, ids["work"], ids["data"])
    assert [entry["id"] for entry in report["deleted"]] == [ids["data"]]
    assert report["kept"][0]["reason"] == "changed"
    assert all(p.read_bytes() == data for p, data in before.items())
    assert not groom(tmp_path, ids["data"])["deleted"]
    run(tmp_path, "patrol", "--index")
    assert not pages["data"].exists()
    assert any(item["reason"] == "edited_or_stale" for item in groom(tmp_path)["excluded"])


def test_peer(tmp_path, pages, monkeypatch):
    run(tmp_path, "patrol", "--index")
    key = groom(tmp_path)["candidates"][0]["id"]
    peer = tmp_path / ".doggies/index/two@local"
    peer.mkdir()
    assert not groom(tmp_path, key)["deleted"]
    with monkeypatch.context() as m:
        m.setattr(files, "owner_name", lambda: "two@local")
        files.refresh_objects(tmp_path, "missing", [])
    assert not groom(tmp_path)["candidates"]
    (peer / "main.sqlite3").write_bytes(b"bad")
    assert not groom(tmp_path, key)["deleted"]
    assert all(p.exists() for p in pages.values())


@pytest.mark.parametrize("link", ["symlink_to", "hardlink_to"])
def test_links(tmp_path, pages, link):
    run(tmp_path, "patrol", "--index")
    key = groom(tmp_path)["candidates"][0]["id"]
    page = pages[key.split(":")[1]]
    other = page.rename(tmp_path / "ALL_INDEX.md")
    try:
        getattr(page, link)(other)
    except OSError:
        pytest.skip("リンクを作成できない環境")
    assert not groom(tmp_path, key)["deleted"]
    assert page.exists() and other.exists()
    assert len(groom(tmp_path)["candidates"]) == 3


def test_one_snapshot_per_owner(tmp_path, pages, monkeypatch):
    from doggies.commands.index import freshness

    run(tmp_path, "patrol", "--index")
    with monkeypatch.context() as m:
        m.setattr(files, "owner_name", lambda: "two@local")
        run(tmp_path, "patrol", "--index")
    published = files.published
    calls = []

    def snapshot(project, owner):
        calls.append(owner)
        return published(project, owner)

    monkeypatch.setattr(files, "published", snapshot)
    assert retired_pages.inspect_page(tmp_path, "work", True)[0] == "candidate"
    assert sorted(calls) == ["one@local", "two@local"]
    monkeypatch.setattr(freshness, "load", lambda _: {"ready": True, "object_digest": "old"})
    assert retired_pages.inspect_page(tmp_path, "work", True)[1]["reason"] == "unconfirmed_source"
