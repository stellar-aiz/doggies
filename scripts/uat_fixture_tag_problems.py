"""Projects for the tag problems shown in Doberman's "整備" section in desktop UAT (Issue #94).

整備では直らない物（形の合わないタグ・元を決められない同じ ID・指す先の無い参照）とルーチンの目次を、整備の欄で
見るための 2 つのプロジェクトを作る。LLM は使わない。UAT は ``sniff`` だけを呼ぶが、手で書き換えても戻せるよう、
provision のたびに作り直す。

- ``20260101_tag-problems``: 新しい形のタグを持つ議事録・作業・データが 1 件ずつ、古い形の ``TAG.md``
  （``summary``）を持つ作業 1 件、タグごと複製した作業 2 件（作業の目次が無いので元を決められない）、消した
  ルーチンを指す作業 1 件、ルーチン 1 件とその目次 ``.doggies/index/routine/ALL_INDEX.md``。作業の行に、形の
  合わないタグ 1 件・決められない重複 1 組・切れた参照 1 件が出て、「ルーチン」の行から目次を開ける
- ``20260101_tag-problems-none``: 新しい形のタグを持つ作業 1 件だけ（ルーチンも目次も無い）。ルーチンの行は出ない
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from uat_fixture_paths import fixture_home, fresh_project

from doggies.commands.doberman import routine_tags
from doggies.domain.common.object_types import bundled_object_types
from doggies.domain.common.tags import write_tag
from doggies.services.runlog import RunLog
from doggies.utils.object_id import new_id

PROBLEMS = "20260101_tag-problems"
NONE = "20260101_tag-problems-none"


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

    payload = {
        "fixture": "tag_problems",
        "projects": {"problems": str(project), "none": str(none)},
        "expect": {
            "problems": {
                "work": {"mismatched": 1, "duplicates_total": 1, "broken_links_total": 1},
                "routine_index": True,
            },
            "none": {"routine_index": False},
        },
    }
    target = home / "tag-problems.json"
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True, type=Path)
    print(json.dumps({"fixture": "tag_problems", "path": str(seed(parser.parse_args().home))}))
