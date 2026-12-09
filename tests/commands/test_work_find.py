import json

from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.doberman.context_mcp import DobermanTools
from doggies.domain.common.index import index_line
from doggies.domain.common.object_types import bundled_object_types
from doggies.utils.object_id import new_id


def _row(place: str, **values) -> str:
    """作業の目次の 1 行（共有の ``index_line`` の JSON の 1 行。Issue #91）。"""
    work = bundled_object_types().get("work")
    assert work is not None
    return index_line(work, place, {"id": new_id("work"), **values})


def test_same_name_in_index_and_unindexed_folder(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    name = "20261001_1200_分析"
    places = [f"3_Work/{name}", f"3_Work/一覧/別分類/{name}"]
    for place in places + [f"3_Work/Routine/{name}", f"3_Work/a/b/c/{name}"]:
        path = tmp_path / place
        path.mkdir(parents=True)
        (path / "TAG.md").write_text("---\nroutine: daily\ncontinues: parent\n---\n", encoding="utf-8")
    index = tmp_path / ".doggies/index/work"
    index.mkdir(parents=True)
    (index / "ALL_INDEX.md").write_text(
        f"{_row(places[0], topics=['定例報告'])}\n{_row('3_Work/消失')}\n", encoding="utf-8"
    )
    for kind, query in [("name", "分析"), ("routine", "daily")]:
        run = CliRunner().invoke(cli, ["work", "find", kind, "--", query])
        assert run.exit_code == 0, run.output
        output = json.loads(run.output)
        candidates = output["candidates"]
        assert [item["path"] for item in candidates] == places
        assert all(item["continues"] == "parent" for item in candidates)
        assert DobermanTools(tmp_path).call("work_find", {"kind": kind, "query": query}) == {
            "ok": True,
            "candidates": candidates,
        }
    result = DobermanTools(tmp_path).call("work_find", {"kind": "text", "query": "定例報告"})
    assert [item["path"] for item in result["candidates"]] == places[:1]
    (index / "ALL_INDEX.md").unlink()
    assert len(DobermanTools(tmp_path).call("work_find", {"kind": "name", "query": "分析"})["candidates"]) == 2


def _work(root, place, continues=None):
    path = root / "3_Work" / place
    path.mkdir(parents=True)
    tag = f"---\nsummary: x\ncontinues: {continues}\n---\n" if continues else "---\nsummary: x\n---\n"
    (path / "TAG.md").write_text(tag, encoding="utf-8")


def _find(kind, query):
    run = CliRunner().invoke(cli, ["work", "find", kind, "--", query])
    assert run.exit_code == 0, run.output
    return json.loads(run.output)


def test_find_chooses_the_previous_work_like_work_start(tmp_path, monkeypatch):
    """#3679: 読むだけのときも、work start と同じ previous_work で前の作業を選ぶ。"""
    monkeypatch.chdir(tmp_path)
    _work(tmp_path, "20261101_0900_分析")
    _work(tmp_path, "20261102_0900_分析", continues="20261101_0900_分析")
    output = _find("name", "分析")
    assert output["previous"] == "3_Work/20261102_0900_分析"
    assert output["needs_confirmation"] is False

    _work(tmp_path, "20261103_0900_分析")  # 道に載らない別の作業
    output = _find("name", "分析")
    assert output["previous"] is None
    assert output["needs_confirmation"] is True
    assert len(output["candidates"]) == 3


def test_text_search_returns_only_candidates(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _work(tmp_path, "20261101_0900_分析")
    output = _find("text", "分析")
    assert set(output) == {"candidates"}


def test_lookup_excludes_hardlinked_tag(tmp_path):
    import os

    project = tmp_path / "project"
    work = project / "3_Work" / "20260101_1000_作業"
    work.mkdir(parents=True)
    private = tmp_path / "private.md"
    private.write_text("---\nroutine: private\n---\n", encoding="utf-8")
    os.link(private, work / "TAG.md")
    assert DobermanTools(project).call("work_find", {"kind": "routine", "query": "private"})["candidates"] == []


def test_ac8_a_work_far_down_one_large_index_is_found_and_old_pages_are_not_read(tmp_path):
    """#11 AC-8: 分けていれば 2 枚目に載る位置の作業も ``ALL_INDEX.md`` から当たる。以前の続きのページは読まない。"""
    index = tmp_path / ".doggies/index/work"
    index.mkdir(parents=True)
    rows = [_row(f"3_Work/作業{n:04d}", report_to="埋め草" * 20) for n in range(400)]
    late = "3_Work/遠い/場所/20261001_1200_後ろの作業"
    rows.append(_row(late, topics=["後ろにある目印"]))
    (index / "ALL_INDEX.md").write_text("\n".join(rows) + "\n", encoding="utf-8")
    assert len((index / "ALL_INDEX.md").read_bytes()) > 32_000
    (tmp_path / late).mkdir(parents=True)
    (tmp_path / late / "TAG.md").write_text("---\nsummary: x\n---\n", encoding="utf-8")
    found = DobermanTools(tmp_path).call("work_find", {"kind": "text", "query": "後ろにある目印"})
    assert [item["path"] for item in found["candidates"]] == [late]
    (index / "ALL_INDEX.md").write_text("", encoding="utf-8")
    (index / "ALL_INDEX_2.md").write_text(_row(late, topics=["後ろにある目印"]) + "\n", encoding="utf-8")
    assert DobermanTools(tmp_path).call("work_find", {"kind": "text", "query": "後ろにある目印"})["candidates"] == []


def test_81_find_returns_the_seed_like_work_start(tmp_path, monkeypatch):
    """#81: 読むだけのときも work start と同じ土台の版を指す。"""
    monkeypatch.chdir(tmp_path)
    _work(tmp_path, "20261001_1200_分析")
    for number, files in ((1, True), (2, True), (3, False)):
        outputs = tmp_path / "3_Work/20261001_1200_分析" / f"v{number}" / "outputs"
        outputs.mkdir(parents=True)
        if files:
            (outputs / "成果物.md").write_text("納品", encoding="utf-8")
    assert _find("name", "分析")["seed"] == "3_Work/20261001_1200_分析/v2"
    assert "seed" not in _find("text", "分析")
