"""husky スキルの python 実行経路の回帰テスト（Issue #1148, AC-2）。

desktop 配布版（frozen sidecar）は python を外部に露出しないため、SKILL.md が
素の ``python`` 直呼びを指示すると dev では通って配布版で壊れる。全 SKILL.md が
``"${DOGGIES_BIN:-doggies}" tool exec --python`` の単一経路を使うことを機械的に守る。
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
HUSKY_SKILLS_DIR = REPO_ROOT / "core" / "skills" / "husky"

_BARE_PYTHON_INVOCATION = re.compile(r"^\s*python3?\s", re.MULTILINE)
# claude.ai 時代の残骸パス。trailing slash 付き（=ファイル参照）だけを弾き、
# SKILL_DIR の意味を説明する散文（ディレクトリ名単体の言及）は許容する。
_STALE_CLAUDE_AI_PATH = re.compile(r"/mnt/skills/organization/[a-z0-9-]+/")


def _skill_mds() -> list[Path]:
    files = sorted(HUSKY_SKILLS_DIR.rglob("SKILL.md"))
    assert files, f"no SKILL.md found under {HUSKY_SKILLS_DIR}"
    return files


def test_no_bare_python_invocation_in_husky_skills():
    offenders = [
        f"{md.relative_to(REPO_ROOT)}: {m.group(0).strip()!r}"
        for md in _skill_mds()
        for m in _BARE_PYTHON_INVOCATION.finditer(md.read_text(encoding="utf-8"))
    ]
    assert not offenders, (
        "SKILL.md に素の python 直呼びが残っている（#1148）。"
        '`"${DOGGIES_BIN:-doggies}" tool exec --python` を使うこと:\n' + "\n".join(offenders)
    )


def test_no_stale_claude_ai_skill_paths():
    offenders = [
        str(md.relative_to(REPO_ROOT))
        for md in _skill_mds()
        if _STALE_CLAUDE_AI_PATH.search(md.read_text(encoding="utf-8"))
    ]
    assert not offenders, (
        "claude.ai 残骸の /mnt/skills/organization/ ファイル参照が残っている。"
        "<SKILL_DIR>/ を使うこと:\n" + "\n".join(offenders)
    )
