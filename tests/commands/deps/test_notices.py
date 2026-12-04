"""Tests for `doggies deps notices` (Issue #2096).

AC-7 [LOGIC] の読み口。``deps sbom`` と同型なので、守る不変則も同じ ——
**読めないときに空白ではなく理由が出る**、**読めないのは CLI の失敗ではない**。
"""

from __future__ import annotations

import json

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.deps import notices as notices_cmd

NOTICES_BODY = "# Third-Party Notices\n\n| MIT | [licenses/MIT.txt](licenses/MIT.txt) | 400 |\n"


@pytest.fixture
def fake_root(tmp_path, monkeypatch):
    """``resolve_repo_root()`` を tmp に差し替える（frozen でない = dev 経路）。"""
    monkeypatch.setattr(notices_cmd, "resolve_repo_root", lambda: tmp_path)
    return tmp_path


def _write_notices(root, body: str = NOTICES_BODY, texts: tuple[str, ...] = ("MIT", "Apache-2.0")):
    dest = root / notices_cmd.DEV_NOTICES_DIR
    dest.mkdir(parents=True, exist_ok=True)
    (dest / notices_cmd.NOTICES_FILENAME).write_text(body, encoding="utf-8")
    if texts:
        texts_dir = dest / notices_cmd.LICENSE_TEXTS_DIRNAME
        texts_dir.mkdir(parents=True, exist_ok=True)
        for name in texts:
            (texts_dir / f"{name}.txt").write_text(f"{name} license text\n", encoding="utf-8")
    return dest


class TestReadNotices:
    def test_reads_bundled_notices_verbatim(self, fake_root):
        _write_notices(fake_root)
        result = notices_cmd.read_notices()
        assert result["status"] == "ok"
        # 生成物をそのまま渡す（画面側で組み直さない = 表示と配布物が食い違わない）。
        assert result["notices"] == NOTICES_BODY
        assert result["source"].endswith(notices_cmd.NOTICES_FILENAME)

    def test_lists_bundled_license_texts_by_id(self, fake_root):
        """本文そのものではなく**何が同梱されているか**を返す（AC-2 / payload を太らせない）。"""
        _write_notices(fake_root)
        result = notices_cmd.read_notices()
        assert result["license_texts"] == ["Apache-2.0", "MIT"]
        assert result["license_texts_dir"].endswith(notices_cmd.LICENSE_TEXTS_DIRNAME)

    def test_missing_license_texts_is_not_an_error(self, fake_root):
        """本文が 0 件でも NOTICE は読めている。「読めなかった」に丸めない。"""
        _write_notices(fake_root, texts=())
        result = notices_cmd.read_notices()
        assert result["status"] == "ok"
        assert result["license_texts"] == []

    def test_missing_file_reports_reason_not_blank(self, fake_root):
        result = notices_cmd.read_notices()
        assert result["status"] == "missing"
        assert result["reason"], "理由を空にしない"
        # dev では「どうすれば生えるか」まで出す。
        assert "gen_sbom.py" in result["reason"]
        assert "notices" not in result

    def test_unreadable_file_reports_reason_not_blank(self, fake_root, monkeypatch):
        _write_notices(fake_root)

        def boom(*args, **kwargs):
            raise OSError("permission denied")

        monkeypatch.setattr(notices_cmd.Path, "read_text", boom)
        result = notices_cmd.read_notices()
        assert result["status"] == "unreadable"
        assert result["reason"]
        assert "notices" not in result

    def test_frozen_looks_at_repo_root_directly(self, fake_root, monkeypatch):
        """frozen（配布ビルド）は ``sys._MEIPASS`` 直下を見る（build/ 配下ではない）。"""
        monkeypatch.setattr(notices_cmd.sys, "frozen", True, raising=False)
        assert notices_cmd.resolve_notices_path() == fake_root / notices_cmd.NOTICES_FILENAME


class TestCliEnvelope:
    def test_json_envelope_shape(self, fake_root):
        _write_notices(fake_root)
        result = CliRunner().invoke(cli, ["deps", "notices", "--json"])
        assert result.exit_code == 0, result.output
        env = json.loads(result.output.strip())
        assert env["event"] == "notices_read"
        assert env["stage"] is None
        assert env["level"] == "info"
        assert env["payload"]["status"] == "ok"
        assert env["payload"]["notices"] == NOTICES_BODY

    def test_missing_still_exits_zero_with_reason(self, fake_root):
        """読めないのは CLI の失敗ではない。非 0 にすると desktop が理由を拾えない。"""
        result = CliRunner().invoke(cli, ["deps", "notices", "--json"])
        assert result.exit_code == 0, result.output
        env = json.loads(result.output.strip())
        assert env["level"] == "warning"
        assert env["payload"]["status"] == "missing"
        assert env["payload"]["reason"]
