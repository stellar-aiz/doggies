"""v2 plugin の dependency 検査。"""

from pathlib import Path

import pytest

from doggies.services import plugin_loader, plugin_store
from tests.plugin_fixtures import V2_MANIFEST, write_plugin_v2


class TestVersionSatisfies:
    @pytest.mark.parametrize(
        ("version", "spec", "expected"),
        [
            ("0.14.0", ">=0.15", False),
            ("0.15.0", ">=0.15", True),
            ("0.14.0", ">=0.14,<0.15", True),
            ("0.14.2", "~=0.14.0", True),
            ("0.15.0", "~=0.14.0", False),
            ("0.14.9", "==0.14.*", True),
            ("0.14.0", "!=0.14.0", False),
            ("0.14.0", "latest", None),
            ("0.14.0", "", None),
            ("0.15.0", ">=0.15.0rc1", None),  # pre / post / 不正な suffix は読まない（release 番号だけの部分集合）
            ("0.15.0", ">=0.15.0garbage", None),
            ("0.15.0", ">=1.0.post1", None),
            ("0.14.0", "===0.14.0", None),
            ("0.15.0rc1", ">=0.15", None),  # 本体の版の側の suffix も黙って 0.15.0 と扱わない
            ("0.14.0", ">=0.14\n", True),
        ],
    )
    def test_release_subset(self, version: str, spec: str, expected: bool | None) -> None:
        assert plugin_loader.version_satisfies(version, spec) is expected


@pytest.mark.parametrize(
    ("requirement", "code"),
    [(">=99", "doggies_version_mismatch"), ("latest", "doggies_requirement_unparseable"), (">=0.14", None)],
)
def test_dependency_records_requested_version(tmp_path: Path, requirement: str, code: str | None) -> None:
    manifest = {**V2_MANIFEST, "requires": {"doggies": requirement, "plugin_api": 3}}
    root = write_plugin_v2(tmp_path, manifest=manifest)
    (entry,) = plugin_loader.assess([plugin_store.inspect_entry(root)], doggies_version="0.15.0")
    assert entry.phase == "dependency"
    assert entry.status == ("invalid" if code else "installed")
    assert entry.detail_code == code
    records = plugin_store.entry_lifecycle(entry)
    assert records[-1]["payload"]["phase"] == "dependency"
    assert records[-1]["payload"]["outcome"] == ("failed" if code else "succeeded")
    assert "dependency" in entry.duration_ms
