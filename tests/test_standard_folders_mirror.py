"""``core/schema/standard_folders.json`` の写しがドリフトしないことを固定する（#1953）。

desktop の ``lib/project-paths.ts`` は「返答文中のどのトークンがプロジェクト相対パスか」を
標準フォルダ名で判定する。実行時に JSON を読むと desktop 側へ新しい依存が増えるため、
6 件の名前をソースへ写している。写しはコメントでは守れない（``assets.own_asset_roots()`` の
宣言漏れが #1621 / #1897 で 2 度本番を壊した）ので、ここで機械的に照合する。

正本は JSON。食い違ったら **JSON に合わせて TS を直す**（逆ではない）。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCHEMA = REPO_ROOT / "core" / "schema" / "standard_folders.json"
MIRROR = REPO_ROOT / "desktop" / "src" / "lib" / "project-paths.ts"

_ARRAY = re.compile(r"const STANDARD_DIRS = \[(.*?)\]", re.S)


def _schema_folders() -> list[str]:
    return [f["name"] for f in json.loads(SCHEMA.read_text(encoding="utf-8"))["folders"]]


def _mirrored_folders() -> list[str]:
    match = _ARRAY.search(MIRROR.read_text(encoding="utf-8"))
    assert match, f"{MIRROR} に STANDARD_DIRS の配列が見つからない"
    return re.findall(r"'([^']+)'", match.group(1))


def test_desktop_mirror_matches_the_schema():
    assert _mirrored_folders() == _schema_folders(), (
        "標準フォルダの写しがずれている。core/schema/standard_folders.json が正本なので、"
        "desktop/src/lib/project-paths.ts の STANDARD_DIRS をそちらへ合わせること"
    )


def test_schema_has_the_standard_folders_with_their_descriptions():
    """#3162 AC-13: 6 つの名前と、標準フォルダの説明文。"""
    folders = {f["name"]: f for f in json.loads(SCHEMA.read_text(encoding="utf-8"))["folders"]}
    assert list(folders) == [
        "0_KeyContext",
        "1_Communication",
        "2_Data",
        "3_Work",
        "8_SubProjects",
        "9_FinalOutput",
    ]
    assert folders["1_Communication"]["description"] == (
        "会議や関係者とのやり取りの記録と資料。議事録は Minutes/、会議の資料と図解は Materials/ に置く"
    )
    assert folders["8_SubProjects"]["description"] == "サブプロジェクト（配下のプロジェクト）の格納先"
    # #3210・#3381: Husky の作業フォルダの実際の規約（v{n}/outputs/）。目次は 3_Work の外にある（#3569）。
    assert folders["3_Work"]["description"].startswith("作業ごとのフォルダ。{YYYYMMDD}_{HHMM}_{作業名}/")


def test_only_communication_and_work_have_subfolders_and_the_restructure_targets_stay_top_level():
    """#3162 AC-13・#3381 AC-1: 下位フォルダを持つのは ``1_Communication`` と ``3_Work``（ルーチンの定義の置き場
    ``Routine``）だけで、整理機能の移動先は最上位の名前だけ。"""
    from doggies.commands.project_restructure import standard_folder_names

    folders = json.loads(SCHEMA.read_text(encoding="utf-8"))["folders"]
    assert {f["name"]: f["subfolders"] for f in folders if "subfolders" in f} == {
        "1_Communication": ["Materials", "Minutes"],
        "3_Work": ["Routine"],
    }
    assert standard_folder_names() == frozenset(_schema_folders())


def test_python_work_dir_constant_is_a_standard_folder():
    """#3482: Python 側の ``paths.WORK_DIR`` は標準フォルダの定義にある名前（定義とずれたら落ちる）。"""
    from doggies import paths

    assert paths.WORK_DIR.name in _schema_folders()
