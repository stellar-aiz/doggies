"""Projects for the work and data rows of Doberman's "整備" section in desktop UAT (#3250).

「整備」の欄の議事録・作業・データの行を見るための 4 つのプロジェクトを作る。fixture は LLM を使わない
（UAT の「整備する」は LLM を使う）。UAT が「整備する」で書き換えるので、provision のたびに作り直す。

- ``20260101_sniff-work``: ``TAG.md`` の無い作業 8 件、読めない ``TAG.md`` の作業 1 件、決まりに合わない値
  （``continues: [前]``）の作業 1 件。目次は無い。``status`` の ``sniff.work`` は未整備 9 件（うち読めない 1 件）・
  決まりに合わない値 1 件・目次が古い、を返す。作業は先月の日付なので、月のフォルダへ移せる件数（``movable``、
  #3308）も 10 件になる。議事録とデータは無い（作業の行だけが出る）
- ``20260101_sniff-data``: ``2_Data/`` にデータ 4 件と、以前の形式（表）の ``INDEX.md``（生成の印が無いので
  ``patrol`` は消さない、#3501）。``sniff.data`` は、まだ調べていない 4 件・目次が古い（``stale``）を返す。議事録と
  作業は無い（データの行だけが出る）
- ``20260101_sniff-tidy``: 議事録・作業・データの 3 つとも整備済み（目次は ``patrol --limit 0`` で書いた最新のもの）。
  欄は出ない
- ``20260101_sniff-one``: 先月の議事録 1 件・``TAG.md`` の無い作業 1 件・まだ調べていないデータ 1 件。3 行とも出て、
  件数はどれも 1 件（英語表示の単数形を見る）。Husky の保存済みの会話に、取り除いた ``/data-list`` を送った
  ターンが 1 つある（その会話を開いてもエラーにならないことを見る）
- ``20260101_sniff-data-rejected``（#3255）: 整備済みのデータ 1 件と、書けないキー（``write_to``）を持つデータの整備定義
  ``.doggies/doberman/definitions/data.md``、先月の議事録 1 件。データの行に拒否の理由と場所が出て「整備する」が
  出ない。議事録の行は押せる
- ``20260101_sniff-data-fields``（#3255）: 整備済みのデータ 2 件のフォルダ 1 つ（項目の無い ``TAG.md``）と、項目を
  2 つ持つデータの整備定義。データの行に「案件の項目が欠けているフォルダ 1 件」が出る（「整備する」は LLM を使う）
- ``20260101_sniff-work-rejected``（#3255）: 整備済みの作業 1 件と、本体の項目と同じ名前（``summary``）を持つ作業の
  整備定義 ``.doggies/doberman/definitions/work.md``、まだ調べていないデータ 1 件。作業の行に拒否の理由と場所が出て
  「整備する」が出ない。データの行は押せる
- ``20260101_sniff-work-fields``（#3255）: Husky が書いた形（3 項目だけ）の ``TAG.md`` の作業 2 件と、
  ``TAG.md`` の無い作業 1 件、項目を 2 つ持つ作業の整備定義。作業の行に「TAG.md が無い・欠けている作業 3 件」
  「うち案件の項目が欠けているもの 2 件」が出る。「整備する」（LLM を使う）の結果は、作った 1 件と書き足した 2 件に
  分かれる（#3295）
- ``20260101_sniff-empty-fields``（#3295）: 議事録・作業・データが 1 件ずつあり、どれも整備定義の項目のキーを持ち、
  うち 1 つは値が空（分からなかった項目）。目次は定義を置く前に作ったので、議事録と作業は「古い」と出る（データの
  目次は案件の項目を載せないので最新のまま、#3501）。「整備する」は LLM を使わずに目次だけを作り直し、「目次を開く」で、
  値のある項目と「（分かりませんでした）」の項目の両方が見える
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
from datetime import datetime, timedelta
from pathlib import Path

from uat_fixture_minutes_sniff import _tagged_minutes
from uat_fixture_data_index import write_tags
from uat_fixture_paths import fixture_home, fresh_project

from doggies.commands.doberman.patrol import run_patrol
from doggies.commands.husky.journal import write_chat_record, write_turn
from doggies.domain.doberman import data_tag
from doggies.paths import user_config_dir

WORK = "20260101_sniff-work"
DATA = "20260101_sniff-data"
TIDY = "20260101_sniff-tidy"
ONE = "20260101_sniff-one"
DATA_REJECTED = "20260101_sniff-data-rejected"
DATA_FIELDS = "20260101_sniff-data-fields"
WORK_REJECTED = "20260101_sniff-work-rejected"
WORK_FIELDS = "20260101_sniff-work-fields"
EMPTY_FIELDS = "20260101_sniff-empty-fields"

LEGACY_INDEX = """# 2_Data インデックス

| ファイル | 種類 | 概要 | 受領元 | 受領日 | 備考 |
|---|---|---|---|---|---|
| 20261101_社内資料/売上実績.csv | 数値データ | 月次売上 | X 社 | 2026-11-01 | |
"""
DATA_FILES = {
    "20261101_社内資料/売上実績.csv": "事業部,月,売上高\n法人,2026-09,120\n個人,2026-09,80\n",
    "20261101_社内資料/顧客一覧.csv": "顧客,業種\nA 社,製造\nB 社,小売\n",
    "20261105_ヒアリング/営業部長インタビュー.md": "# 営業部長インタビュー\n\n- 地方の個人向けが落ちている\n",
    "20261110_議事メモ/定例メモ.txt": "定例メモ: 来期は直販を増やす方針。\n",
}
# 整備済みのデータのメタデータ（LLM の値の代わり）。(種類, 概要, 話題)
TIDY_DATA = {"20261101_社内資料/売上実績.csv": ("数値データ", "事業部別の月次売上", "月次売上実績")}
FIELDS_DATA = TIDY_DATA | {"20261101_社内資料/顧客一覧.csv": ("数値データ", "顧客と業種の一覧", "顧客一覧")}
DATA_DEFINITION = ".doggies/doberman/definitions/data.md"
# 書けないキー（write_to）を持つ整備定義（#3255）。status は件数を数えず、定義の拒否（schema / additionalProperties /
# write_to）を返す。
REJECTED_DATA_DEFINITION = "---\nfields: []\nwrite_to: 9_Other\n---\n"
DATA_DEFINITION_TEXT = """---
fields:
  - name: secrecy
    label: 機密の区分
    type: choice
    choices: [社外秘, 公開]
    description: データの機密の区分
  - name: periods
    label: 対象の期間
    type: list
    description: データが対象とする期間
---

売上・顧客の数字は社外秘とする。期間は YYYY-MM で書く。
"""
WORK_DEFINITION = ".doggies/doberman/definitions/work.md"
# 本体の項目と同じ名前（summary）を持つ整備定義（#3255）。status は件数を数えず、定義の拒否（reserved_name /
# fields.0.name）を返す。
REJECTED_WORK_DEFINITION = (
    "---\nfields:\n  - name: summary\n    label: 概要\n    type: text\n    description: 概要\n---\n"
)
WORK_DEFINITION_TEXT = """---
fields:
  - name: owner
    label: 担当者
    type: text
    description: 作業の担当者
  - name: client
    label: 納品先
    type: choice
    choices: [社内, 顧客]
    description: 成果物の納品先
---

顧客に出す資料は「顧客」とする。担当者は成果物に書かれた名前を使う。
"""
TIDY_TAG = "---\nsummary: 整備済みの作業\nstatus: 進行中\n---\n"
MINUTES_DEFINITION = ".doggies/doberman/definitions/minutes.md"
MINUTES_DEFINITION_TEXT = """---
fields:
  - name: meeting_kind
    label: 会議の種類
    type: choice
    choices: [定例, 臨時]
    description: 会議の種類
  - name: decision_owner
    label: 決定の責任者
    type: text
    description: 決まったことの責任者
---
"""
# 分からなかった項目（値が空）を 1 つずつ持つ、整備済みの値（#3295）。
EMPTY_MINUTES_FIELDS = "project_fields:\n  meeting_kind: 定例\n  decision_owner: null\n"
EMPTY_WORK_TAG = "---\nsummary: 価格の調査\nstatus: 進行中\nproject_fields:\n  owner: null\n  client: 顧客\n---\n"
EMPTY_DATA_FIELDS = {"secrecy": "社外秘", "periods": []}
DATA_LIST_CHAT = "sk1-" + f"{3250:032x}"
BROKEN_TAG = "---\nsummary: [閉じていない\nstatus: 進行中\n---\n"  # YAML として読めない（broken）
INVALID_TAG = "---\nsummary: 値が決まりに合わない作業\ncontinues: [前]\n---\n"  # 整備済みだが invalid
MINUTES = "# 定例\n\n**参加者**: 山田\n\n- 予算を確認した\n"


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _project(home: Path, name: str, title: str) -> Path:
    project = fresh_project(home, name)
    _write(project / ".doggies/settings.json", "{}\n")
    _write(project / "0_KeyContext/charter.md", f"# {title}\n")
    return project


def _work(project: Path, name: str, tag: str | None = None) -> None:
    folder = project / "3_Work" / name
    _write(folder / "v1/outputs/findings.md", f"# {name}\n\n- 調べた結果をまとめた\n")
    if tag is not None:
        _write(folder / "TAG.md", tag)


def _quiet_sniff(project: Path, target: str) -> None:
    """LLM を使わず目次だけを書く（``--limit 0``）。"""
    with contextlib.redirect_stdout(io.StringIO()):
        if run_patrol(str(project), target=target, limit=0) != 0:
            raise RuntimeError(f"fixture_{target}_index_not_written")


def _tidy_data(
    project: Path, tidy: dict[str, tuple[str, str, str]] = TIDY_DATA, fields: dict[str, object] | None = None
) -> None:
    """データとフォルダのタグとハッシュのキャッシュを、patrol と同じ形で置く（#3501）。

    ``fields`` は整備定義の項目の値（``project_fields`` の下に書く）。
    """
    data = project / "2_Data"
    for path in tidy:
        _write(data / path, DATA_FILES[path])
    files = {path: (kind, summary) for path, (kind, summary, _) in tidy.items()}
    folders: dict[str, tuple[str, str, str]] = {}
    for path, (_, summary, topic) in tidy.items():
        folder = path.rsplit("/", 1)[0] + "/"
        folders.setdefault(folder, (summary, topic, data_tag.received_default(folder)))
    write_tags(project, files, folders, fields)


def seed(home: Path) -> Path:
    home = fixture_home(home)
    now = datetime.now()
    last_month = now.replace(day=1) - timedelta(days=1)

    work = _project(home, WORK, "Sniff rows: work folders")
    for day in range(1, 9):
        _work(work, f"{last_month:%Y%m}{day:02d}_0900_調査{day}")
    _work(work, f"{last_month:%Y%m}10_0900_読めないタグ", BROKEN_TAG)
    _work(work, f"{last_month:%Y%m}11_0900_決まりに合わない値", INVALID_TAG)

    data = _project(home, DATA, "Sniff rows: data")
    for path, body in DATA_FILES.items():
        _write(data / "2_Data" / path, body)
    _write(data / "2_Data/INDEX.md", LEGACY_INDEX)

    tidy = _project(home, TIDY, "Sniff rows: all tidy")
    _tagged_minutes(tidy, now)
    _work(tidy, f"{now:%Y%m}01_0900_整備済み", "---\nsummary: 整備済みの作業\nstatus: 進行中\n---\n")
    _tidy_data(tidy)
    for target in ("minutes", "work", "data"):
        _quiet_sniff(tidy, target)

    one = _project(home, ONE, "Sniff rows: one of each")
    _write(one / "1_Communication/Minutes" / f"{last_month:%Y%m}05_1000_定例.md", MINUTES)
    _work(one, f"{last_month:%Y%m}01_0900_調査")
    _write(one / "2_Data/20261101_社内資料/売上実績.csv", DATA_FILES["20261101_社内資料/売上実績.csv"])
    write_chat_record(one, chat_key=DATA_LIST_CHAT, session_id=None, title="データの棚卸し")
    write_turn(
        one,
        chat_key=DATA_LIST_CHAT,
        run_id="tk1-" + f"{3250:032x}",
        prompt="/data-list",
        reply="2_Data/INDEX.md を更新しました（以前の版の data-list スキルの応答）。",
        session_id=None,
        resume_session_id=None,
    )

    rejected = _project(home, DATA_REJECTED, "Sniff rows: rejected data definition")
    _write(rejected / "1_Communication/Minutes" / f"{last_month:%Y%m}05_1000_定例.md", MINUTES)
    _tidy_data(rejected)
    _quiet_sniff(rejected, "data")
    _write(rejected / DATA_DEFINITION, REJECTED_DATA_DEFINITION)

    fields = _project(home, DATA_FIELDS, "Sniff rows: data definition fields")
    _tidy_data(fields, FIELDS_DATA)
    _quiet_sniff(fields, "data")
    _write(fields / DATA_DEFINITION, DATA_DEFINITION_TEXT)

    work_rejected = _project(home, WORK_REJECTED, "Sniff rows: rejected work definition")
    _work(work_rejected, f"{now:%Y%m}01_0900_整備済み", TIDY_TAG)
    _quiet_sniff(work_rejected, "work")
    _write(work_rejected / "2_Data/20261101_社内資料/売上実績.csv", DATA_FILES["20261101_社内資料/売上実績.csv"])
    _write(work_rejected / WORK_DEFINITION, REJECTED_WORK_DEFINITION)

    work_fields = _project(home, WORK_FIELDS, "Sniff rows: work definition fields")
    _work(work_fields, f"{now:%Y%m}01_0900_市場調査", TIDY_TAG)
    _work(work_fields, f"{now:%Y%m}02_0900_提案書", "---\nsummary: 提案書の作成\nstatus: 進行中\n---\n")
    _work(work_fields, f"{now:%Y%m}03_0900_追加分析")  # 新しく作る TAG.md（#3295）
    _quiet_sniff(work_fields, "work")
    _write(work_fields / WORK_DEFINITION, WORK_DEFINITION_TEXT)

    empty_fields = _project(home, EMPTY_FIELDS, "Sniff rows: unknown project fields")
    minutes = empty_fields / "1_Communication/Minutes" / _tagged_minutes(empty_fields, now)
    text = minutes.read_text(encoding="utf-8")
    end = text.index("\n---\n") + 1  # 閉じの行の前に、整備済みの案件の項目を足す
    _write(minutes, text[:end] + EMPTY_MINUTES_FIELDS + text[end:])
    _work(empty_fields, f"{now:%Y%m}01_0900_価格調査", EMPTY_WORK_TAG)
    _tidy_data(empty_fields, fields=EMPTY_DATA_FIELDS)
    for target in ("minutes", "work", "data"):
        _quiet_sniff(empty_fields, target)  # 定義を置く前の目次（案件の項目の行が無い）
    _write(empty_fields / MINUTES_DEFINITION, MINUTES_DEFINITION_TEXT)
    _write(empty_fields / WORK_DEFINITION, WORK_DEFINITION_TEXT)
    _write(empty_fields / DATA_DEFINITION, DATA_DEFINITION_TEXT)

    registry = user_config_dir(home) / "projects.json"
    listed = json.loads(registry.read_text(encoding="utf-8"))
    projects = {
        "work": work,
        "data": data,
        "tidy": tidy,
        "one": one,
        "data_rejected": rejected,
        "data_fields": fields,
        "work_rejected": work_rejected,
        "work_fields": work_fields,
        "empty_fields": empty_fields,
    }
    for label, path in projects.items():
        if not any(Path(row["path"]).resolve() == path.resolve() for row in listed["projects"]):
            listed["projects"].append({"path": str(path), "name": f"sniff-{label}"})
    registry.write_text(json.dumps(listed, ensure_ascii=False) + "\n", encoding="utf-8")

    payload = {
        "projects": {label: str(path) for label, path in projects.items()},
        "data_list_chat": DATA_LIST_CHAT,
        "expected_status": {
            "work": {"work": {"incomplete": 9, "broken": 1, "invalid": 1, "index": "stale", "movable": 10}},
            "data": {"data": {"incomplete": 0, "unexamined": 4, "index": "stale"}},
            "tidy": {
                "minutes": {"incomplete": 0, "movable": 0, "index": "current"},
                "work": {"incomplete": 0, "index": "current", "movable": 0},
                "data": {"incomplete": 0, "unexamined": 0, "index": "current"},
            },
            "one": {
                "minutes": {"incomplete": 1, "movable": 1, "index": "stale"},
                "work": {"incomplete": 1, "index": "stale", "movable": 1},
                "data": {"unexamined": 1, "index": "stale"},
            },
            "data_rejected": {
                "minutes": {"incomplete": 1, "movable": 1, "index": "stale"},
                "data": {
                    "index": "skipped",
                    "definition": {
                        "outcome": "rejected",
                        "reason": "schema",
                        "keyword": "additionalProperties",
                        "location": "write_to",
                    },
                },
            },
            "data_fields": {"data": {"incomplete": 0, "unexamined": 0, "fields_missing": 2, "index": "current"}},
            "work_rejected": {
                "work": {
                    "index": "skipped",
                    "definition": {
                        "outcome": "rejected",
                        "reason": "reserved_name",
                        "keyword": None,
                        "location": "fields.0.name",
                    },
                },
                "data": {"unexamined": 1, "index": "stale"},
            },
            "work_fields": {"work": {"incomplete": 3, "fields_missing": 2, "broken": 0, "index": "stale"}},
            "empty_fields": {
                "minutes": {"incomplete": 0, "movable": 0, "index": "stale"},
                "work": {"incomplete": 0, "fields_missing": 0, "index": "stale"},
                "data": {"incomplete": 0, "unexamined": 0, "fields_missing": 0, "index": "stale"},
            },
        },
    }
    target = home / "sniff-rows.json"
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True, type=Path)
    print(json.dumps({"fixture": "sniff_rows", "path": str(seed(parser.parse_args().home))}))
