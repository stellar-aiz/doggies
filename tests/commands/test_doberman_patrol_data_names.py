"""``doberman patrol --target data``: ``TAG.md`` の行・例の名前でファイルを開ける（#3534）。

実 LLM は呼ばない。``data_tags.resolve`` を偽の backend に差し替え、confined の子の中（``IN_CONTAINER_ENV``）として
走らせる。今の形（名前を詰めた行）の ``TAG.md`` は、``data_tag.name_cell`` を ``cell`` に差し替えた整備で作る。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from doggies.commands.doberman import data_scan
from doggies.domain.doberman import data_tag
from doggies.services import confinement
from tests.commands.test_doberman_patrol_bundle import _events, _Fake, _patrol

_DATA = Path("2_Data")
_LINES = "20261105_資料/"
_GROUPED = "20261106_報告/"
_SPACED = ("見積　最終  版.md", "a b.md", "x  y.md", "a b.md", "a  b.md")
_PLAIN = ("plain.md", "note.txt")


@pytest.fixture(autouse=True)
def _confined(monkeypatch):
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")


def _write(project: Path, folder: str, names: list[str]) -> None:
    (project / _DATA / folder).mkdir(parents=True, exist_ok=True)
    for name in names:
        (project / _DATA / folder / name).write_text(f"# {name}\n", encoding="utf-8")  # 名前ごとに中身が違う


def _grouped_names() -> list[str]:
    bundled = [f"報告　{n:02}  版.md" for n in range(12)]  # 数字の並びが同じ型（束）
    rest = [f"メモ　{chr(0x3042 + n)}  控え.txt" for n in range(40)]  # 数字の無い名前（拡張子ごとのまとめ）
    # 空白の数だけが違う 2 件は片方だけが例に入り、「、」を含む名前は、その断片と同じ名前のファイルと並んで例に入る
    return [*bundled, *rest, "a b.txt", "a  b.txt", "x、y.csv", "y.csv"]


def _project(tmp_path: Path) -> Path:
    _write(tmp_path, _LINES, list(_SPACED))
    _write(tmp_path, _GROUPED, _grouped_names())
    _write(tmp_path, "20261107_空白なし/", list(_PLAIN))
    return tmp_path


def _tag(project: Path, folder: str) -> bytes:
    return (project / _DATA / folder / "TAG.md").read_bytes()


def _row_names(project: Path, folder: str) -> list[str]:
    lines = _tag(project, folder).decode().splitlines()
    return [match[1] for line in lines if (match := re.fullmatch(r"- (.+?) \| .* \| [0-9a-f]{16}", line))]


def _examples_open(project: Path, folder: str) -> list[str]:
    """例の名前（「、」で分けた断片は、「、」を含む実際の名前でつなぎ直す）。どれもファイルが存在すること。"""
    lines = _tag(project, folder).decode().splitlines()
    pieces = [name for line in lines if (match := re.search(r"例: (.*?) \| ", line)) for name in match[1].split("、")]
    joined = [name for name in _grouped_names() if "、" in name]
    names = [*joined, *(piece for piece in pieces if not any(piece in name.split("、") for name in joined))]
    assert all((project / _DATA / folder / name).is_file() for name in names)
    return names


def _settled(project: Path, monkeypatch) -> None:
    """2 回目: LLM を呼ばず、TAG.md は変わらず、フォルダは complete で子も起きない（繰り返し直さない）。"""
    before = {folder: _tag(project, folder) for folder in (_LINES, _GROUPED, "20261107_空白なし/")}
    fake = _Fake()
    code, _ = _patrol(project, fake, monkeypatch)
    assert code == 0 and fake.prompts == []
    assert {folder: _tag(project, folder) for folder in before} == before
    assert _events(project, "data_folder_tagged") == []
    assert {folder.state for folder in data_scan.scan(project).folders} == {"complete"}
    assert not data_scan.needs_llm(project, 100)


def test_row_and_example_names_open_the_files(tmp_path, monkeypatch):
    """AC-1・AC-2・AC-4・AC-5: 行と例の名前で、そのフォルダのファイルが存在する。2 回目は聞かず変わらない。"""
    project = _project(tmp_path)
    code, _ = _patrol(project, _Fake(), monkeypatch)
    assert code == 0
    names = _row_names(project, _LINES)
    assert sorted(names) == sorted(_SPACED)  # 空白の数だけが違う 2 件も別の 2 行（AC-4）
    assert all((project / _DATA / _LINES / name).is_file() for name in names)
    examples = _examples_open(project, _GROUPED)
    assert any(line.startswith("- 束〔") for line in _tag(project, _GROUPED).decode().splitlines())
    assert any(name.startswith("報告　") for name in examples) and any(name.startswith("メモ　") for name in examples)
    assert (
        "a  b.txt" in examples
        and "a b.txt" not in examples
        and "例: x、y.csv、y.csv | " in _tag(project, _GROUPED).decode()
    )
    _settled(project, monkeypatch)


def test_squeezed_tags_are_fixed_without_asking_and_keep_the_users_values(tmp_path, monkeypatch):
    """AC-6〜AC-8: 今の形の TAG.md を LLM なしで直す。利用者が直した概要・説明は残る。空白の無い名前は変えない。"""
    project = _project(tmp_path)
    with monkeypatch.context() as old:
        old.setattr(data_tag, "name_cell", data_tag.cell)
        assert _patrol(project, _Fake(), old)[0] == 0
    squeezed = _tag(project, _LINES).decode()
    assert "- x y.md | " in squeezed and squeezed.count("- a b.md | ") == 3  # 今の形（詰めた名前。改行しない空白も）
    edited = re.sub(r"(- x y\.md \| [^|]+ \| )[^|]+( \|)", r"\1利用者が直した概要\2", squeezed, count=1)
    (project / _DATA / _LINES / "TAG.md").write_text(edited, encoding="utf-8")
    grouped = _tag(project, _GROUPED).decode()
    grouped = re.sub(r"(- 束〔[^|]+ \| [^|]+ \| )[^|]+( \|)", r"\1利用者が直した説明\2", grouped, count=1)
    (project / _DATA / _GROUPED / "TAG.md").write_text(grouped, encoding="utf-8")
    plain = _tag(project, "20261107_空白なし/")
    states = {folder.path: folder.state for folder in data_scan.scan(project).folders}
    assert states == {_LINES: "incomplete", _GROUPED: "incomplete", "20261107_空白なし/": "complete"}

    fake = _Fake()
    assert _patrol(project, fake, monkeypatch)[0] == 0
    assert fake.prompts == []  # AC-6: LLM を呼ばない
    fixed = _tag(project, _LINES).decode()
    assert sorted(_row_names(project, _LINES)) == sorted(_SPACED)
    assert "- x  y.md | その他 | 利用者が直した概要 | " in fixed  # AC-7
    kept = [line.split(" | ", 1)[1] for line in squeezed.splitlines() if line.startswith("- a b.md | ")]
    assert sorted(line.split(" | ", 1)[1] for line in fixed.splitlines() if line.startswith("- a")) == sorted(kept)
    assert "利用者が直した説明" in _tag(project, _GROUPED).decode()
    _examples_open(project, _GROUPED)
    assert _tag(project, "20261107_空白なし/") == plain  # AC-8
    rows = {event["folder"]: event["rows_kept"] for event in _events(project, "data_folder_tagged")}
    assert rows == {_LINES: len(_SPACED), _GROUPED: 0}
    _settled(project, monkeypatch)


def test_rows_the_user_added_or_removed_stay_as_they_are(tmp_path, monkeypatch):
    """利用者が行を足した・消した 1 件 1 行のフォルダは、今と同じく直す対象にしない（繰り返しも起きない）。"""
    project = _project(tmp_path)
    assert _patrol(project, _Fake(), monkeypatch)[0] == 0
    path = project / _DATA / _LINES / "TAG.md"
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    dropped = [line for line in lines if not line.startswith("- x  y.md | ")]
    path.write_text("".join([*dropped, "- メモ | 利用者が足した行\n"]), encoding="utf-8")
    assert {folder.path: folder.state for folder in data_scan.scan(project).folders}[_LINES] == "complete"
    _settled(project, monkeypatch)
