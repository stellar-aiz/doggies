"""Tests for `doggies deps sbom` (Issue #2094).

AC-7 [LOGIC]「SBOM が読めない場合に空白ではなく理由が出る」をミラーする。
"""

from __future__ import annotations

import json

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.deps import sbom as sbom_cmd


@pytest.fixture
def fake_root(tmp_path, monkeypatch):
    """``resolve_repo_root()`` を tmp に差し替える（frozen でない = dev 経路）。"""
    monkeypatch.setattr(sbom_cmd, "resolve_repo_root", lambda: tmp_path)
    return tmp_path


def _write_sbom(root, doc: dict):
    dest = root / sbom_cmd.DEV_SBOM_DIR
    dest.mkdir(parents=True, exist_ok=True)
    (dest / sbom_cmd.SBOM_FILENAME).write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")


MINIMAL_SBOM = {
    "bomFormat": "CycloneDX",
    "specVersion": "1.6",
    "metadata": {
        "component": {
            "name": "doggies-desktop",
            "version": "0.12.0",
            "properties": [
                {"name": "doggies:commit", "value": "deadbeef"},
                {"name": "doggies:build-kind", "value": "slim"},
            ],
        },
        "properties": [{"name": "doggies:unresolved", "value": "なし"}],
    },
    "components": [{"type": "library", "name": "requests", "version": "2.34.2", "scope": "required"}],
}


class TestReadSbom:
    def test_reads_bundled_document_verbatim(self, fake_root):
        _write_sbom(fake_root, MINIMAL_SBOM)
        result = sbom_cmd.read_sbom()
        assert result["status"] == "ok"
        # CycloneDX 文書は加工せずそのまま渡す（既存 schema を単一の正典として使う）。
        assert result["sbom"] == MINIMAL_SBOM
        assert result["source"].endswith(sbom_cmd.SBOM_FILENAME)

    def test_missing_file_reports_reason_not_blank(self, fake_root):
        result = sbom_cmd.read_sbom()
        assert result["status"] == "missing"
        assert result["reason"], "理由を空にしない（AC-7）"
        # dev では「どうすれば生えるか」まで出す。
        assert "gen_sbom.py" in result["reason"]
        assert "sbom" not in result

    def test_broken_json_reports_reason_not_blank(self, fake_root):
        dest = fake_root / sbom_cmd.DEV_SBOM_DIR
        dest.mkdir(parents=True)
        (dest / sbom_cmd.SBOM_FILENAME).write_text('{"components": [', encoding="utf-8")
        result = sbom_cmd.read_sbom()
        assert result["status"] == "unreadable"
        assert result["reason"]
        assert "sbom" not in result

    def test_frozen_looks_at_repo_root_directly(self, fake_root, monkeypatch):
        """frozen（配布ビルド）は ``sys._MEIPASS`` 直下を見る（build/ 配下ではない）。"""
        monkeypatch.setattr(sbom_cmd.sys, "frozen", True, raising=False)
        assert sbom_cmd.resolve_sbom_path() == fake_root / sbom_cmd.SBOM_FILENAME


class TestCliEnvelope:
    def test_json_envelope_shape(self, fake_root):
        _write_sbom(fake_root, MINIMAL_SBOM)
        result = CliRunner().invoke(cli, ["deps", "sbom", "--json"])
        assert result.exit_code == 0, result.output
        env = json.loads(result.output.strip())
        assert env["event"] == "sbom_read"
        assert env["stage"] is None
        assert env["level"] == "info"
        assert env["payload"]["status"] == "ok"
        assert env["payload"]["sbom"]["specVersion"] == "1.6"

    def test_missing_still_exits_zero_with_reason(self, fake_root):
        """読めないのは CLI の失敗ではない。非 0 にすると desktop が理由を拾えない。"""
        result = CliRunner().invoke(cli, ["deps", "sbom", "--json"])
        assert result.exit_code == 0, result.output
        env = json.loads(result.output.strip())
        assert env["level"] == "warning"
        assert env["payload"]["status"] == "missing"
        assert env["payload"]["reason"]
