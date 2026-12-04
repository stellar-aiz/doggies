import json

from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.doberman.context_mcp import DobermanTools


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
    (index / "ALL_INDEX_2.md").write_text(
        f"- {places[0]}/ | 昨日 | 分析 | 概要: 定例報告\n- 3_Work/消失/ | 昨日 | 分析\n", encoding="utf-8"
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
    (index / "ALL_INDEX_2.md").unlink()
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
