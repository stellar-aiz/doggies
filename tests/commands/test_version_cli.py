"""``doggies --version`` が semantic version + ビルド sha を出すこと（③ 版数表示）。

desktop の設定画面はこの ``--version`` 出力をそのまま表示する（#953 AC-6）ため、出力の
形が版数表示の契約になる。
"""

from __future__ import annotations

from pathlib import Path

from click.testing import CliRunner

import doggies.cli as climod
from doggies import __version__, build_info
from scripts.gen_build_info import write_build_info


def test_version_includes_build_sha_and_date(monkeypatch) -> None:
    monkeypatch.setattr(climod, "build_info", lambda: ("abcdef123456", "2026-08-16T15:00:00+09:00"))
    result = CliRunner().invoke(climod.cli, ["--version"])
    assert result.exit_code == 0
    assert result.output.strip() == (f"doggies {__version__} (abcdef123456, 2026-08-16T15:00:00+09:00)")


def test_version_unknown_build_reads_gracefully(monkeypatch) -> None:
    monkeypatch.setattr(climod, "build_info", lambda: ("unknown", None))
    result = CliRunner().invoke(climod.cli, ["--version"])
    assert result.exit_code == 0
    assert result.output.strip() == f"doggies {__version__} (unknown build)"


def test_build_info_editable_returns_short_sha() -> None:
    # editable dev（本テストは frozen でない）では実行時 git から 12 桁 sha を引く。
    sha, _date = build_info()
    assert sha == "unknown" or len(sha) == 12


def test_write_build_info_emits_bundle_json(tmp_path: Path) -> None:
    import json

    target = write_build_info(tmp_path / "out", tmp_path)  # tmp_path は git repo でない
    assert target.name == "build_info.json"
    data = json.loads(target.read_text(encoding="utf-8"))
    # git を引けない dir なので unknown / None にフォールバックする。
    assert data["git_sha"] == "unknown"
    assert data["commit_date"] is None
