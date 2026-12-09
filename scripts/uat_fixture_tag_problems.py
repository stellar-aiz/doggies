"""Projects for the tag problems shown in Doberman's "整備" section in desktop UAT (Issue #94).

整備では直らない物（形の合わないタグ・元を決められない同じ ID・指す先の無い参照）とルーチンの目次を、整備の欄で
見るための 2 つのプロジェクトを作る。LLM は使わない。UAT は ``sniff`` だけを呼ぶが、手で書き換えても戻せるよう、
provision のたびに作り直す。

- ``20260101_tag-problems``: 新しい形のタグを持つ議事録・作業・データが 1 件ずつ、古い形の ``TAG.md``
  （``summary``）を持つ作業 1 件、タグごと複製した作業 2 件（作業の目次が無いので元を決められない）、消した
  ルーチンを指す作業 1 件、ルーチン 1 件とその目次 ``.doggies/index/routine/ALL_INDEX.md``。作業の行に、形の
  合わないタグ 1 件・決められない重複 1 組・切れた参照 1 件が出て、「ルーチン」の行から目次を開ける
- ``20260101_tag-problems-none``: 新しい形のタグを持つ作業 1 件だけ（ルーチンも目次も無い）。ルーチンの行は出ない
- ``20260101_usecase-things``（Issue #93）: 話題の付いた議事録・作業（前の作業つき）・データと 3 つの目次、論点ごとの
  ユースケースの定義 ``pricing``（物「価格」は「値上げ」も当てる、物「納期」は当たり 0 件）と、古い形（``find``）の定義
  ``legacy``。目次 ``.doggies/index/pricing_INDEX.md`` が論点ごとに行を並べ、整備の欄に ``legacy`` が使えない理由が出る
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from uat_fixture_paths import fixture_home, fresh_project

from doggies.commands.doberman import data_tags, minutes_tags, routine_tags, usecase_index, work_tags
from doggies.domain.common.object_types import bundled_object_types
from doggies.domain.common.tags import write_tag
from doggies.services.runlog import RunLog
from doggies.utils.object_id import new_id

PROBLEMS = "20260101_tag-problems"
NONE = "20260101_tag-problems-none"
USECASE = "20260101_usecase-things"
_DEFINITIONS = Path(".doggies/doberman/definitions/usecases")
_PRICING = (
    "---\ndescription: 価格改定の論点を追う\ntype: 論点\n"
    "things:\n  - {name: 価格, match: [値上げ]}\n  - {name: 納期}\n---\n"
    "価格の論点は、まず最新の議事録で決まったことを確かめる。\n"
)
_LEGACY = "---\ndescription: 古い形の探し方\nfind:\n  - target: data\n    any: [売上]\n---\n"


def _tag(kind: str, values: dict) -> bytes:
    tag = write_tag(None, bundled_object_types(), kind, {"id": new_id(kind)} | values)
    assert isinstance(tag, bytes), tag
    return tag


def _write(path: Path, data: bytes | str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))


def _work(project: Path, name: str, tag: bytes | str) -> None:
    _write(project / "3_Work" / name / "v1" / "memo.md", "# 価格の検討\n")
    _write(project / "3_Work" / name / "TAG.md", tag)


def _usecase_things(home: Path) -> Path:
    """Issue #93: 論点ごとのユースケースの目次と、使えない古い形の定義。"""
    project = fresh_project(home, USECASE)
    for name, topics in (("20261201_1000_定例", ["価格", "体制"]), ("20261208_1000_定例", ["値上げ"])):
        date = f"2026-12-{name[6:8]}T10:00"
        tag = _tag("minutes", {"title": "定例", "date": date, "participants": ["田中"], "topics": topics})
        _write(project / f"1_Communication/Minutes/{name}.md", tag + "# 定例\n本文\n".encode())
    first = new_id("work")
    _work(
        project, "20261202_1000_価格の調査", _tag("work", {"id": first, "date": "2026-12-02T10:00", "topics": ["価格"]})
    )
    later = {"date": "2026-12-09T10:00", "topics": ["値上げ"], "previous_work": first}
    _work(project, "20261209_1000_値上げ案", _tag("work", later))
    _write(project / "2_Data/20261201_売上/売上.csv", "月,売上\n11,100\n")
    _write(project / "2_Data/20261201_売上/TAG.md", _tag("data", {"name": "20261201_売上", "topics": ["売上"]}))
    _write(project / _DEFINITIONS / "pricing.md", _PRICING)
    _write(project / _DEFINITIONS / "legacy.md", _LEGACY)
    with RunLog(cwd=project, dog="doberman", run_kind="fixture") as log:
        minutes_tags.regenerate_index(project, log)
        work_tags.regenerate_index(project, log)
        data_tags.regenerate_index(project, log)
        usecase_index.regenerate(project, log)
    return project


def seed(home: Path) -> Path:
    home = fixture_home(home)
    project = fresh_project(home, PROBLEMS)
    minutes = _tag(
        "minutes", {"title": "定例", "date": "2026-12-01T10:00", "participants": ["田中"], "topics": ["価格"]}
    )
    _write(project / "1_Communication/Minutes/20261201_1000_定例.md", minutes + "# 定例\n本文\n".encode())
    _write(project / "2_Data/20261201_売上/売上.csv", "月,売上\n11,100\n")
    _write(project / "2_Data/20261201_売上/TAG.md", _tag("data", {"name": "20261201_売上", "topics": ["売上"]}))
    _work(project, "20261201_1000_調査", _tag("work", {"date": "2026-12-01T10:00", "topics": ["価格"]}))
    _work(project, "20261102_1000_古い形", "---\nsummary: 古い要約\ncontinues: []\n---\n")
    copied = _tag("work", {"date": "2026-12-02T10:00", "topics": ["価格"]})
    _work(project, "20261202_1000_元", copied)
    _work(project, "20261202_1000_写し", copied)
    _work(project, "20261203_1000_ルーチンの結果", _tag("work", {"routine": new_id("routine"), "topics": ["週次"]}))
    _write(project / "3_Work/Routine/weekly/SKILL.md", "# 週次の集計\n")
    _write(project / "3_Work/Routine/weekly/TAG.md", _tag("routine", {"name": "weekly"}))
    with RunLog(cwd=project, dog="doberman", run_kind="fixture") as log:
        routine_tags.regenerate_index(project, log)

    none = fresh_project(home, NONE)
    _work(none, "20261201_1000_調査", _tag("work", {"date": "2026-12-01T10:00", "topics": ["価格"]}))

    things = _usecase_things(home)

    payload = {
        "fixture": "tag_problems",
        "projects": {"problems": str(project), "none": str(none), "usecase_things": str(things)},
        "expect": {
            "problems": {
                "work": {"mismatched": 1, "duplicates_total": 1, "broken_links_total": 1},
                "routine_index": True,
            },
            "none": {"routine_index": False},
            "usecase_things": {
                "page": ".doggies/index/pricing_INDEX.md",
                "things": {"価格": {"minutes": 2, "work": 2, "data": 0}, "納期": {"minutes": 0, "work": 0, "data": 0}},
                "rejected": [{"name": "legacy", "reason": "legacy_find"}],
            },
        },
    }
    target = home / "tag-problems.json"
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True, type=Path)
    print(json.dumps({"fixture": "tag_problems", "path": str(seed(parser.parse_args().home))}))
