"""Projects with and without minutes to tidy up for desktop UAT (#3208).

「整備」の欄を見るための 3 つのプロジェクトを作る。

- ``20260101_minutes-sniff``: 先月の日付で frontmatter の無い議事録 3 件（直下）と、当月の議事録 1 件（本番の
  ``_write_minutes_md`` で書くので、Shepherd が書く共通の frontmatter つき）。目次は無い。``status`` は
  移す予定 3 件・未整備 3 件・目次が古い、を返す
- ``20260101_minutes-sniff-clean``: 整備済みの議事録 1 件と、``patrol --limit 0`` で作った最新の目次。
  ``status`` は移す予定 0 件・未整備 0 件・目次は最新、を返す（欄が出ない）
- ``20260101_minutes-sniff-rejected``: 先月の議事録 1 件と、書けないキー（``fields.0.secret``）を持つ整備定義
  ``.doggies/doberman/definitions/minutes.md``（#3207）。``status`` は件数を数えず、定義の拒否（``schema`` /
  ``additionalProperties``、場所 ``fields.0.secret``）を返す（欄に理由と場所が出て、「整備する」は出ない）

日付は「今」からの相対で、UAT が「整備する」で議事録を書き換えるので、provision のたびにこの 3 つのフォルダだけを
作り直す。fixture は LLM を使わない（UAT の「整備する」は LLM を使う）。
"""

import argparse
import contextlib
import io
import json
from datetime import datetime, timedelta
from pathlib import Path

from uat_fixture_paths import fixture_home, fresh_project

from doggies.commands.doberman.patrol import run_patrol
from doggies.domain.shepherd.parsers import parse_minutes_fields
from doggies.domain.shepherd.session import _write_minutes_md
from doggies.services import shepherd_session_manifest
from doggies.paths import user_config_dir

PROJECT = "20260101_minutes-sniff"
CLEAN = "20260101_minutes-sniff-clean"
REJECTED = "20260101_minutes-sniff-rejected"
# 書けないキーを 1 つ持つ整備定義。値と本文は画面にも status にも出ないことを UAT で確かめる。
REJECTED_DEFINITION = """---
fields:
  - name: meeting_kind
    label: 会議の種類
    type: text
    description: この会議の種類
    secret: UAT で画面に出てはいけない値
---
UAT で画面に出てはいけない判断基準
"""
BODY = """# 定例: 予算の見直し

**参加者**: 山田、佐藤

## 要点

- 来期の予算案を承認した
"""
FIELDS = {"participants": ["山田", "佐藤"], "agenda": ["予算の見直し"]}


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _project(home: Path, name: str, title: str) -> Path:
    project = fresh_project(home, name)
    _write(project / ".doggies/settings.json", "{}\n")
    _write(project / "0_KeyContext/charter.md", f"# {title}\n")
    return project


def _tagged_minutes(project: Path, now: datetime) -> str:
    """当月の議事録 1 件を本番の書き込みで作る（共通の frontmatter つき）。"""
    session_ts = now.strftime("%Y%m%d-103000")
    session = project / ".doggies/sessions" / session_ts
    session.mkdir(parents=True)
    shepherd_session_manifest.record_language(session, "ja")
    shepherd_session_manifest.record_source_type(session, "live_meeting")
    shepherd_session_manifest.update(
        session, sources={"mic": {"started_at": 1000.0, "ended_at": 3700.0, "frames": 1, "incomplete": False}}
    )
    minutes = _write_minutes_md(BODY, project, session_ts, parse_minutes_fields(json.dumps(FIELDS)))
    assert minutes is not None
    return minutes.name


def seed(home: Path) -> Path:
    home = fixture_home(home)
    now = datetime.now()
    last_month = now.replace(day=1) - timedelta(days=1)

    project = _project(home, PROJECT, "Minutes sniff UAT")
    untagged = []
    for day, topic in ((5, "キックオフ"), (12, "定例"), (19, "課題の整理")):
        name = f"{last_month:%Y%m}{day:02d}_1000_{topic}.md"
        body = f"# {topic}\n\n**参加者**: 山田\n\n- 次回までに資料を準備する\n"
        _write(project / "1_Communication/Minutes" / name, body)
        untagged.append(name)
    tagged = _tagged_minutes(project, now)

    clean = _project(home, CLEAN, "Minutes sniff clean UAT")
    clean_minutes = _tagged_minutes(clean, now)
    with contextlib.redirect_stdout(io.StringIO()):
        if run_patrol(str(clean), target="minutes", limit=0) != 0:
            raise RuntimeError("fixture_index_not_written")

    rejected = _project(home, REJECTED, "Minutes sniff rejected definition UAT")
    _write(rejected / "1_Communication/Minutes" / f"{last_month:%Y%m}05_1000_定例.md", "# 定例\n\n- 予算を確認した\n")
    _write(rejected / ".doggies/doberman/definitions/minutes.md", REJECTED_DEFINITION)

    registry = user_config_dir(home) / "projects.json"
    data = json.loads(registry.read_text(encoding="utf-8"))
    labels = ((project, "minutes-sniff"), (clean, "minutes-sniff-clean"), (rejected, "minutes-sniff-rejected"))
    for path, label in labels:
        if not any(Path(row["path"]).resolve() == path.resolve() for row in data["projects"]):
            data["projects"].append({"path": str(path), "name": label})
    registry.write_text(json.dumps(data, ensure_ascii=False) + "\n", encoding="utf-8")

    payload = {
        "project": str(project),
        "clean_project": str(clean),
        "rejected_project": str(rejected),
        "untagged": untagged,
        "tagged": tagged,
        "clean_minutes": clean_minutes,
        "expected_status": {
            "project": {"incomplete": 3, "complete": 1, "unsupported": 0, "index": "stale", "movable": 3},
            "clean_project": {"incomplete": 0, "complete": 1, "unsupported": 0, "index": "current", "movable": 0},
            "rejected_project": {
                "index": "skipped",
                "definition": {"outcome": "rejected", "reason": "schema", "keyword": "additionalProperties"},
                "location": "fields.0.secret",
            },
        },
    }
    target = home / "minutes-sniff.json"
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True, type=Path)
    print(json.dumps({"fixture": "minutes_sniff", "path": str(seed(parser.parse_args().home))}))
