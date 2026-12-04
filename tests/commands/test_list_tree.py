"""``doggies list-tree`` の並び順（#1876）と wire の encoding（#1996）。

desktop 右ペインのプロジェクトツリーはこの出力順をそのまま描く。作業フォルダ名に
時刻を入れる目的は「同じ日に作った複数作業が**作成順**に並ぶこと」なので、
そこを ``3_Work/`` の実データで固定する。

同じ出力を desktop は UTF-8 として厳密デコードするので、cp932 端末で cp932 バイトを
出さないことも併せて固定する（#1996 の「フォルダを読み込めませんでした: invalid utf-8」）。
"""

import json
from io import StringIO
from pathlib import Path
import contextlib

from doggies.commands.list_tree import run_list_tree
from tests.commands.conftest import cp932_console
from tests.link_fixtures import make_dir_link


def _tree(project_dir: Path) -> list[dict]:
    out = StringIO()
    with contextlib.redirect_stdout(out):
        run_list_tree(str(project_dir), json_output=True)
    lines = [json.loads(line) for line in out.getvalue().splitlines()]
    return next(e["payload"]["tree"] for e in lines if e["event"] == "tree_listed")


def _names(nodes: list[dict], folder: str) -> list[str]:
    children = next(n for n in nodes if n["name"] == folder)["children"]
    return [c["name"] for c in children]


def _make_works(project_dir: Path, *names: str) -> None:
    for name in names:
        (project_dir / "3_Work" / name).mkdir(parents=True, exist_ok=True)


class TestSameDayWorkOrdering:
    def test_same_day_works_sort_by_creation_time(self, tmp_path: Path):
        """AC-4: 同日 2 作業は時刻の昇順（＝作成順）に並ぶ。

        作業名の文字コード順に引きずられない（`原価` は `売上` より後ろの文字だが、
        先に作った 0930 が先に来る）。
        """
        _make_works(tmp_path, "20260826_1400_売上分析", "20260826_0930_原価分析")
        assert _names(_tree(tmp_path), "3_Work") == ["20260826_0930_原価分析", "20260826_1400_売上分析"]

    def test_cross_day_ordering_is_unchanged(self, tmp_path: Path):
        """時刻は先頭 8 桁の後ろに入るので、日を跨いだ並びは従来どおり日付順。"""
        _make_works(tmp_path, "20260827_0900_翌日作業", "20260826_1400_売上分析")
        assert _names(_tree(tmp_path), "3_Work") == ["20260826_1400_売上分析", "20260827_0900_翌日作業"]

    def test_legacy_and_new_names_coexist(self, tmp_path: Path):
        """AC-7: 旧形式（日付のみ）と新形式が混在しても落ちず、両方が列挙される。

        既存フォルダは移行しない方針（#1876）なので、混在は恒久的にありうる。
        """
        _make_works(tmp_path, "20260826_売上分析", "20260826_0930_原価分析", "20260701_旧作業")
        got = _names(_tree(tmp_path), "3_Work")
        assert set(got) == {"20260826_売上分析", "20260826_0930_原価分析", "20260701_旧作業"}
        assert got.index("20260701_旧作業") == 0


class TestWireEncoding:
    """desktop が読む ``tree_listed`` は console の locale に依らず UTF-8（#1996 G-B）。"""

    def test_cp932_console_still_emits_utf8_bytes(self, tmp_path: Path):
        """AC-2: cp932 端末でもツリーは UTF-8 バイトで出る（cp932 バイトでは**ない**）。 # [LOGIC]

        日本語のフォルダ名は cp932 でも encode **できてしまう**ので、生 print のままだと
        例外を出さずに desktop 側だけが ``invalid utf-8`` で読めなくなる（#1996 mode b の
        「フォルダを読み込めませんでした」）。
        """
        _make_works(tmp_path, "20260826_0930_原価分析")

        with cp932_console() as (out_raw, _):
            run_list_tree(str(tmp_path), json_output=True)

        raw = out_raw.getvalue()
        envelope = json.loads(raw.decode("utf-8"))
        assert envelope["event"] == "tree_listed"
        assert _names(envelope["payload"]["tree"], "3_Work") == ["20260826_0930_原価分析"]
        assert "原価分析".encode("cp932") not in raw


class TestProjectBoundary:
    """検索・すべて展開・他の利用者が読む全体の列挙も、project の外へ出るリンクを辿らない（#1656 AC-10）。"""

    def test_links_outside_project_are_not_listed_and_inside_links_are(self, tmp_path: Path):
        project = tmp_path / "project"
        outside = tmp_path / "outside"
        (project / "3_Work" / "real").mkdir(parents=True)
        (project / "3_Work" / "real" / "inside.md").write_text("", encoding="utf-8")
        outside.mkdir()
        (outside / "secret.md").write_text("", encoding="utf-8")
        make_dir_link(project / "escape", outside)
        make_dir_link(project / "alias", project / "3_Work" / "real")
        try:
            tree = _tree(project)
            assert [n["name"] for n in tree] == ["3_Work", "alias"]
            assert _names(tree, "alias") == ["inside.md"]
            assert "secret.md" not in json.dumps(tree, ensure_ascii=False)
        finally:
            for name in ("escape", "alias"):
                link = project / name
                link.unlink() if link.is_symlink() else link.rmdir()

    def test_hidden_entries_and_folder_first_order_are_kept(self, tmp_path: Path):
        (tmp_path / "b").mkdir()
        (tmp_path / ".doggies").mkdir()
        (tmp_path / "A.md").write_text("", encoding="utf-8")
        (tmp_path / ".DS_Store").write_text("", encoding="utf-8")
        assert [(n["name"], n["type"]) for n in _tree(tmp_path)] == [("b", "folder"), ("A.md", "file")]
