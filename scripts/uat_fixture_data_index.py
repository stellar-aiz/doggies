# ruff: noqa: E501  -- 旧形式の索引は 1 ファイル 1 行の表なので、行をそのまま書く。
"""Named UAT fixture for Doberman's data tags and index (#3212, #3501).

The data row of Doberman's "整備" section builds the tags (``2_Data/<folder>/TAG.md``) and the index
(``.doggies/index/data/ALL_INDEX.md``) and opens the index. Four isolated projects share the same data files
(numeric .xlsx, document .pdf, interview .md):

- ``new``: no tags and no index yet.
- ``blocks``: a block-format ``2_Data/INDEX.md`` written by the removed data-list skill. Since #20 Doberman treats
  it as an ordinary data file (``patrol --target data`` files it like any loose file and lists its folder).
- ``legacy``: the old six-column table index (an ordinary data file too, #20) and the ``.data-list.log`` the
  removed skill left behind (a dot file, so never listed).
- ``doberman``: tags with fixed values (no LLM) for a newer month of the sales sheet (same topic), a binary, a
  folder of images and a chat attachment besides the shared files, and the index ``patrol --limit 0`` writes.
  ``patrol --target data`` on it reads nothing and calls no LLM. Copying the staged file into a folder of its
  ``2_Data`` makes the next run call the LLM for that file and its folder.

A file to add is staged outside ``2_Data`` at ``uat-staging/``. Files are written with LF
and never overwritten, so a re-provision keeps what a UAT run changed.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
from pathlib import Path

from openpyxl import Workbook
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas

from uat_fixture_paths import fixture_home

from doggies.commands.doberman import data_scan, records
from doggies.commands.doberman.patrol import run_patrol
from doggies.domain.doberman import data_tag
from doggies.paths import user_config_dir

SALES = "20261101_社内資料/売上実績.xlsx"
REPORT = "20261101_社内資料/市場調査レポート.pdf"
INTERVIEW = "20261105_ヒアリング/営業部長インタビュー.md"

INTERVIEW_TEXT = """# 営業部長インタビュー（2026-11-05）

- 対象者: X 社 営業部長 山田太郎
- 聞き手: コンサルチーム

山田: 首都圏の法人向けは伸びているが、地方の個人向けが落ちている。
聞き手: 落ちている理由をどう見ていますか。
山田: 代理店の数が減ったことが大きい。来期は直販を増やしたい。
"""

FRONT = """---
project: data-index-{suffix}
source_dir: 2_Data
generated: 2026-11-10
file_count: 3ファイル
---
# 2_Data インデックス
"""

BLOCKS_INDEX = """
## 20261101_社内資料/売上実績.xlsx
- 種類: 数値データ
- サイズ: 6KB
- 更新日: 2026-11-01
- 概要: 事業部別の月次売上と粗利
- 粒度: 事業部×月
- 指標: 売上高、粗利
- 期間: 2026-04〜2026-09

## 20261101_社内資料/市場調査レポート.pdf
- 種類: 文書・報告書
- サイズ: 2KB
- 更新日: 2026-11-01
- 概要: 国内の法人向け市場の規模と成長率をまとめた調査レポート
- 発行元: X 社 経営企画部
- 発行時期: 2026-10
- 主な論点: 市場規模、成長率、競合のシェア

## 20261105_ヒアリング/営業部長インタビュー.md
- 種類: 会議・インタビュー記録
- サイズ: 1KB
- 更新日: 2026-11-05
- 概要: 営業部長への販売チャネルの聞き取り
- 対象者: X 社 営業部長 山田太郎
- 実施日: 2026-11-05
- 主な論点: 地方の個人向けの減少、直販の強化
"""

LEGACY_INDEX = """
## 20261101_社内資料

| ファイル | 種別 | サイズ | 更新日 | 概要 | データカバレッジ |
|---|---|---|---|---|---|
| 売上実績.xlsx | Excel | 6KB | 2026-11-01 | 事業部別の月次売上と粗利の実績表 | 粒度: 月次 / 軸: 事業部 / 指標: 売上高、粗利 / 期間: 2026-04〜2026-09 |
| 市場調査レポート.pdf | PDF | 2KB | 2026-11-01 | 国内の法人向け市場の規模と成長率の調査 | 市場規模・成長率・競合シェア / 2026 年時点 |

## 20261105_ヒアリング

| ファイル | 種別 | サイズ | 更新日 | 概要 | データカバレッジ |
|---|---|---|---|---|---|
| 営業部長インタビュー.md | Markdown | 1KB | 2026-11-05 | 営業部長から販売チャネルの変化を聞き取った記録 | 対象: 営業部長 / 実施日: 2026-11-05 |
"""

LEGACY_LOG = """=== data-list run: 2026-11-10 09:00 ===
対象: 2_Data
スキャンしたディレクトリ:
  - 20261101_社内資料
  - 20261105_ヒアリング
索引化したファイル: 3 件
  - 20261101_社内資料/売上実績.xlsx
  - 20261101_社内資料/市場調査レポート.pdf
  - 20261105_ヒアリング/営業部長インタビュー.md
"""

STAGED_CSV = "顧客,月,売上高\nA 社,2026-09,1200\nB 社,2026-09,800\nC 社,2026-09,450\n"


def _write_text(target: Path, body: str) -> None:
    if target.exists():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8", newline="\n")


def _write_sales(target: Path) -> None:
    if target.exists():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.title = "月次売上"
    sheet.append(["事業部", "月", "売上高（百万円）", "粗利（百万円）"])
    for month in ("2026-04", "2026-05", "2026-06", "2026-07", "2026-08", "2026-09"):
        sheet.append(["法人事業部", month, 120, 36])
        sheet.append(["個人事業部", month, 80, 20])
    book.save(target)


def _write_report(target: Path) -> None:
    if target.exists():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    pdfmetrics.registerFont(UnicodeCIDFont("HeiseiKakuGo-W5"))
    pdf = canvas.Canvas(str(target), pagesize=A4)
    pdf.setFont("HeiseiKakuGo-W5", 12)
    lines = (
        "国内法人向け市場 調査レポート（2026年10月 X社 経営企画部）",
        "1. 市場規模: 2026年は約 4,800 億円。",
        "2. 成長率: 2023年から年率 3.2% で拡大。",
        "3. 競合: 上位 3 社でシェア 55%。",
    )
    for row, text in enumerate(lines):
        pdf.drawString(60, 780 - row * 24, text)
    pdf.save()


def _seed_project(home: Path, suffix: str) -> Path:
    project = home / "projects" / f"20260101_data-index-{suffix}"
    _write_text(project / ".doggies/settings.json", "{}\n")
    _write_text(project / "0_KeyContext/charter.md", "# 憲章\n架空の X 社の販売チャネル見直し（UAT ダミー）。\n")
    for relative in ("1_Communication/Minutes", "3_Work"):
        (project / relative).mkdir(parents=True, exist_ok=True)
    data = project / "2_Data"
    _write_sales(data / SALES)
    _write_report(data / REPORT)
    _write_text(data / INTERVIEW, INTERVIEW_TEXT)
    _write_text(project / "uat-staging/顧客別売上.csv", STAGED_CSV)
    if suffix == "blocks":
        _write_text(data / "INDEX.md", FRONT.format(suffix=suffix) + BLOCKS_INDEX)
    if suffix == "legacy":
        _write_text(data / "INDEX.md", FRONT.format(suffix=suffix) + LEGACY_INDEX)
        _write_text(data / ".data-list.log", LEGACY_LOG)
    if suffix == "doberman":
        _seed_doberman(project)
    return project


# LLM の値の代わり。ファイルは (種類, 概要)、フォルダは (概要, 話題, 受領元)。
DOBERMAN_FILES = {
    SALES: ("数値データ", "事業部別・月別の売上高と粗利（2026-04〜09）"),
    "20261201_社内資料/売上実績.xlsx": ("数値データ", "事業部別・月別の売上高と粗利（2026-04〜11）"),
    REPORT: ("文書・報告書", "国内の法人向け市場の規模と成長率をまとめた調査レポート"),
    INTERVIEW: ("会議・インタビュー記録", "営業部長への販売チャネルの聞き取り"),
    "その他/blob.bin": ("その他", ""),
    "写真/外観1.png": ("その他", "店舗の外観の写真"),
    "写真/外観2.png": ("その他", "店舗の外観の写真"),
    "ChatAttachments/0b6f3c2a/見積.csv": ("数値データ", "保守の見積の明細"),
}
DOBERMAN_FOLDERS = {
    "20261101_社内資料/": ("2026 年 10 月までの売上実績と市場調査", "月次売上実績", "X 社 経営企画部"),
    "20261201_社内資料/": ("2026 年 11 月までの売上実績", "月次売上実績", "X 社 経営企画部"),
    "20261105_ヒアリング/": ("営業部長への販売チャネルの聞き取り", "営業部長インタビュー", "不明"),
    "その他/": ("", "", "不明"),
    "写真/": ("店舗の外観の写真", "店舗の写真", "不明"),
    "ChatAttachments/0b6f3c2a/": ("保守の見積", "見積", "チャットの添付"),
}


def write_tags(
    project: Path,
    files: dict[str, tuple[str, str]],
    folders: dict[str, tuple[str, str, str]] | None = None,
    fields: dict[str, object] | None = None,
) -> None:
    """各フォルダの ``TAG.md`` とハッシュのキャッシュを、patrol が書くのと同じ形で置く（LLM なし、#3501）。

    ``files`` はファイルの (種類, 概要)、``folders`` はフォルダの (概要, 話題, 受領元)。``fields`` は整備定義の項目の値。
    """
    data = project / "2_Data"
    cache = {}
    for folder in data_scan.scan(project).folders:
        rows, items = {}, []
        for file in folder.files:
            digest = data_scan.hash_file(data / file.path)
            cache[file.path] = {"stamp": file.stamp, "sha256": digest}
            kind, summary = files.get(file.path, ("その他", ""))
            rows[file.name] = data_tag.Row(file.name, kind, summary, digest[: data_tag.MARK_CHARS]).render()
            items.append((file.name, digest[: data_tag.MARK_CHARS]))
        default = (f"{folder.path} のデータ", folder.path.rstrip("/"), data_tag.received_default(folder.path))
        summary, topic, received = (folders or {}).get(folder.path, default)
        values = {"summary": summary or None, "topic": topic or None, "received_from": received}
        digests = {key: data_tag.value_digest(values[key]) for key in data_tag.FOLDER_FIELDS}
        body = [rows[name] for name in sorted(rows)]
        contents = data_tag.contents_mark(items)
        text = data_tag.compose(values, fields, len(folder.files), "lines", contents, digests, "uat-fixture", body)
        (data / folder.path / data_tag.TAG_NAME).write_bytes(text)
    records.publish_document(project, data_scan.DOBERMAN_RELDIR, data_scan.CACHE_NAME, {"format": 1, "units": cache})


def _seed_doberman(project: Path) -> None:
    """データ・タグ・ハッシュのキャッシュ・目次を、patrol と同じ形で置く（既にあれば何もしない）。"""
    data = project / "2_Data"
    if (project / ".doggies/index/data/ALL_INDEX.md").exists():
        return
    newer = data / "20261201_社内資料/売上実績.xlsx"
    newer.parent.mkdir(parents=True, exist_ok=True)
    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.append(["事業部", "月", "売上高（百万円）"])
    for month in ("2026-10", "2026-11"):
        sheet.append(["法人事業部", month, 130])
    book.save(newer)
    (data / "その他").mkdir(exist_ok=True)
    (data / "その他/blob.bin").write_bytes(bytes(range(256)) * 4)
    (data / "写真").mkdir(exist_ok=True)
    for name in ("外観1.png", "外観2.png"):
        (data / "写真" / name).write_bytes(b"\x89PNG " + name.encode())
    _write_text(data / "ChatAttachments/0b6f3c2a/見積.csv", "品目,金額\n保守,30\n")
    write_tags(project, DOBERMAN_FILES, DOBERMAN_FOLDERS)
    with contextlib.redirect_stdout(io.StringIO()):
        if run_patrol(str(project), target="data", limit=0) != 0:
            raise RuntimeError("fixture_data_index_not_written")


def seed(home: Path) -> Path:
    home = fixture_home(home)
    registry = user_config_dir(home) / "projects.json"
    data = json.loads(registry.read_text(encoding="utf-8"))
    projects = {}
    for suffix in ("new", "blocks", "legacy", "doberman"):
        project = _seed_project(home, suffix)
        if not any(Path(row["path"]).resolve() == project.resolve() for row in data["projects"]):
            data["projects"].append({"path": str(project), "name": f"data-index-{suffix}"})
        projects[suffix] = str(project)
    registry.write_text(json.dumps(data, ensure_ascii=False) + "\n", encoding="utf-8")
    target = home / "data-index.json"
    target.write_text(json.dumps({"projects": projects}, ensure_ascii=False) + "\n", encoding="utf-8")
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True, type=Path)
    print(json.dumps({"fixture": "data-index", "path": str(seed(parser.parse_args().home))}, ensure_ascii=False))
