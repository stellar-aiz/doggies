"""Projects for moving work folders into month/year folders by date in desktop UAT (#3308).

Doberman の「整備」の欄の作業の行（移せる件数だけで押せること）と、移った作業への過去の会話のリンクを見るための
2 つのプロジェクトを作る。日付は「今日」からの相対で決める。UAT が「整備する」で実際にフォルダを移すので、
provision のたびにこの 2 つのフォルダだけを作り直す。LLM は使わない。

- ``20260101_work-move``（AC-11・AC-12・AC-13）: ``3_Work/`` の直下に、当月の作業、先月の ``*_業務構造``
  （``v1/業務構造.xlsx``）、2 か月前の作業、去年の作業、
  ルーチンの定義の置き場 ``Routine/sample-routine/SKILL.md`` とそのタグ ``TAG.md``
  （作業ではない。理由 ``routine_definitions`` で残る、#3380）、そのルーチンで実行した当月の作業（``TAG.md`` に
  ``routine``、ルーチンの ID）、日付の無いフォルダ、``_archive/``、移動先に同じ名前が既にある作業。どの作業にも
  ``TAG.md`` があり（未整備の作業は無い）、目次は最新。``status`` の
  ``sniff.work`` は、未整備 0・目次 ``current``・移せる件数（``movable``）だけが 1 以上を返す。業務構造のヒアリングの
  資料が ``2_Data/`` に 1 件ある（AC-12 で Husky に渡す）
- ``20260101_work-move-links``（AC-18・AC-14）: 先月の作業が、すでに月（年が明けていれば年・月）のフォルダの下に
  ある。Husky の保存済みの会話に、その作業の成果物を移る前の場所（``3_Work/<名前>/v1/outputs/…``）で指す
  リンク・画像と、どこにも無いファイルを指すリンクを持つ返答がある。``*_業務構造`` は無い（AC-14 に使える）
"""

from __future__ import annotations

import argparse
import json
from datetime import date, datetime, timedelta
from pathlib import Path

from openpyxl import Workbook
from PIL import Image
from uat_fixture_paths import fixture_home, fresh_project


from doggies.commands.doberman import work_tags
from doggies.commands import conversation_history
from doggies.commands.husky.journal import write_turn
from doggies.domain.doberman import tag as tag_rules
from doggies.paths import user_config_dir
from doggies.services.runlog import RunLog
from doggies.domain.common.object_types import bundled_object_types
from doggies.domain.common.tags import write_tag
from doggies.utils.object_id import new_id

PROJECT = "20260101_work-move"
LINKS = "20260101_work-move-links"
LINKS_CHAT = "sk1-" + f"{3308:032x}"
_SHEETS = {
    "概要": [
        ["項目", "値"],
        ["文書名", "受注業務の業務構造"],
        ["L0 スコープ", "受注から出荷まで"],
        ["資料", "ヒアリング 1 回目"],
    ],
    "L1業務間の関係": [
        ["元", "先", "渡すもの", "確度", "確定していないこと"],
        ["受注", "出荷", "出荷指示", "明示", ""],
    ],
    "L2業務プロセス": [
        [
            "L1コード",
            "L1業務名",
            "L2 ID",
            "L2業務プロセス名",
            "トリガと成果",
            "時間スパン",
            "ノードID",
            "内容",
            "種別",
            "参加者",
            "レーン",
            "システム",
            "確度",
            "確定していないこと",
            "注記",
            "出典",
        ],
        [
            "A",
            "受注",
            "A1",
            "注文の受付",
            "注文書を受け、受注を登録する",
            "日次",
            "s1",
            "注文書を受け取る",
            "開始：メッセージ",
            "営業",
            "営業",
            "",
            "明示",
            "",
            "",
            "ヒアリング 1 回目",
        ],
        [
            "A",
            "受注",
            "A1",
            "注文の受付",
            "注文書を受け、受注を登録する",
            "日次",
            "t1",
            "受注を登録する",
            "作業：人がシステムで",
            "営業",
            "営業",
            "販売管理",
            "明示",
            "",
            "",
            "ヒアリング 1 回目",
        ],
        [
            "A",
            "受注",
            "A1",
            "注文の受付",
            "注文書を受け、受注を登録する",
            "日次",
            "e1",
            "登録した",
            "終了",
            "営業",
            "営業",
            "",
            "明示",
            "",
            "",
            "ヒアリング 1 回目",
        ],
    ],
    "フロー": [
        ["L2 ID", "元", "先", "種別", "条件・内容", "既定", "確度"],
        ["A1", "s1", "t1", "順序", "", "", "明示"],
        ["A1", "t1", "e1", "順序", "", "", "明示"],
    ],
}
HEARING = """# 受注業務のヒアリング（2 回目）

- 受注の登録の前に、在庫の引当を確認する作業がある（営業が販売管理で確認する）
- 在庫が足りないときは、購買へ発注を依頼する
"""


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _destination(name: str, today: date) -> str:
    """移動の規則（``work_bury.py``）で決まる、``3_Work/`` からの場所。"""
    year, month = name[:4], name[:6]
    if month == f"{today:%Y%m}":
        return name
    return f"{year}/{month}/{name}" if int(year) < today.year else f"{month}/{name}"


def _work(project: Path, place: str, summary: str, *, routine: str | None = None) -> Path:
    """タグ（Issue #90 の型の定義）のある作業。``routine`` は使ったルーチンの ID。"""
    folder = project / "3_Work" / place
    _write(folder / "v1/outputs/findings.md", f"# {summary}\n\n- 調べた結果をまとめた\n")
    name = place.rsplit("/", 1)[-1]
    values: dict[str, object] = {"id": new_id("work"), "date": tag_rules.date_from_name(name) or "2026-01-01"}
    values |= {"routine": routine} if routine else {}
    tag = write_tag(None, bundled_object_types(), "work", values | {"topics": [summary]})
    assert isinstance(tag, bytes), tag
    _write(folder / "TAG.md", tag.decode())
    return folder


def _book(path: Path) -> None:
    book = Workbook()
    first = book.active
    assert first is not None
    book.remove(first)
    for title, rows in _SHEETS.items():
        sheet = book.create_sheet(title)
        for row in rows:
            sheet.append(row)
    path.parent.mkdir(parents=True, exist_ok=True)
    book.save(path)


def _fresh(home: Path, name: str, title: str) -> Path:
    project = fresh_project(home, name)
    _write(project / ".doggies/settings.json", "{}\n")
    _write(project / "0_KeyContext/charter.md", f"# {title}\n")
    return project


def _current_index(project: Path) -> None:
    """未整備が無いときの目次を、移動をせずに書く（``status`` の目次が ``current`` になる）。"""
    found = work_tags.scan(project)
    assert not found.pending, [unit.location for unit in found.pending]
    with RunLog(cwd=project, dog="doberman", run_kind="uat-fixture") as log:
        written = work_tags.regenerate_index(project, log)
    if written.get("outcome") not in ("written", "unchanged"):  # 失敗は結果で返る
        raise RuntimeError(f"fixture_index_not_written: {written.get('outcome')} {written.get('reason')}")


def seed(home: Path) -> Path:
    home = fixture_home(home)
    now = datetime.now()
    today = now.date()
    last_month = today.replace(day=1) - timedelta(days=1)
    two_months_ago = last_month.replace(day=1) - timedelta(days=1)
    last_year = today.year - 1

    this_month = f"{today:%Y%m%d}_0800_今月の調査"
    structure = f"{last_month:%Y%m}05_0900_業務構造"
    older = f"{two_months_ago:%Y%m}12_1000_競合調査"
    previous_year = f"{last_year}1203_1000_昨年の分析"
    routine_run = f"{today:%Y%m%d}_0700_週次レポート"
    undated = "雑多な資料"
    clash = f"{last_month:%Y%m}10_0900_同名の調査"

    project = _fresh(home, PROJECT, "Work move UAT")
    _work(project, this_month, "今月の市場調査")
    _book(_work(project, structure, "受注業務の業務構造（ヒアリング 1 回目）") / "v1/業務構造.xlsx")
    _work(project, older, "競合の調査")
    _work(project, previous_year, "昨年の売上分析")
    _write(project / "3_Work/Routine/sample-routine/SKILL.md", "# 週次レポート\n毎週月曜に売上をまとめる\n")
    routine_id = new_id("routine")  # ルーチンのタグは work routine-id が書く形（id・name）
    routine_tag = write_tag(None, bundled_object_types(), "routine", {"id": routine_id, "name": "sample-routine"})
    assert isinstance(routine_tag, bytes), routine_tag
    _write(project / "3_Work/Routine/sample-routine/TAG.md", routine_tag.decode())
    _work(project, routine_run, "週次の売上レポート", routine=routine_id)
    _work(project, undated, "日付の無い資料置き場")
    _work(project, "_archive/20250101_0900_以前の退避", "以前の退避先に置いたもの")
    _work(project, clash, "直下の同名の調査")
    _work(project, _destination(clash, today), "移動先に先にあった同名の調査")
    _write(project / "2_Data/ヒアリングメモ_受注業務_2回目.md", HEARING)
    _current_index(project)

    links = _fresh(home, LINKS, "Work move links UAT")
    moved_name = f"{last_month:%Y%m}20_0900_市場調査"
    moved = _work(links, _destination(moved_name, today), "先月の市場調査")
    image = moved / "v1/outputs/chart.png"
    Image.new("RGB", (240, 120), (40, 110, 200)).save(image)
    _current_index(links)
    old = f"3_Work/{moved_name}/v1/outputs"
    conversation_history.write_record(
        links,
        "husky",
        LINKS_CHAT,
        {"title": "先月の市場調査", "backend": "claude", "session_id": None, "client_id": None},
    )
    write_turn(
        links,
        chat_key=LINKS_CHAT,
        run_id="tk1-" + f"{3308:032x}",
        prompt="市場調査をまとめて",
        reply=(
            "市場調査をまとめました。\n\n"
            f"![市場規模のグラフ]({old}/chart.png)\n\n"
            f"- 保存先: `{old}/findings.md`\n"
            f"- 下書き: `{old}/draft.md`\n"
        ),
        session_id=None,
        resume_session_id=None,
    )

    registry = user_config_dir(home) / "projects.json"
    data = json.loads(registry.read_text(encoding="utf-8"))
    for path, label in ((project, "work-move"), (links, "work-move-links")):
        if not any(Path(row["path"]).resolve() == path.resolve() for row in data["projects"]):
            data["projects"].append({"path": str(path), "name": label})
    registry.write_text(json.dumps(data, ensure_ascii=False) + "\n", encoding="utf-8")

    moves = {name: f"3_Work/{_destination(name, today)}" for name in (structure, older, previous_year)}
    payload = {
        "project": str(project),
        "links_project": str(links),
        "today": today.isoformat(),
        "expected_status": {"work": {"incomplete": 0, "index": "current", "movable": len(moves)}},
        "expected_moves": moves,
        "expected_kept": {
            this_month: "current_month (not listed)",
            routine_run: "current_month (not listed)",
            "Routine": "routine_definitions",
            undated: "undated",
            "_archive": "reserved_name",
            clash: "destination_exists",
        },
        "structure_work": {"name": structure, "moved_to": moves[structure]},
        "links": {
            "session_key": LINKS_CHAT,
            "work": moved_name,
            "moved_to": f"3_Work/{_destination(moved_name, today)}",
            "link": f"{old}/findings.md",
            "image": f"{old}/chart.png",
            "missing_link": f"{old}/draft.md",
        },
    }
    target = home / "work-move.json"
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True, type=Path)
    print(json.dumps({"fixture": "work_move", "path": str(seed(parser.parse_args().home))}))
