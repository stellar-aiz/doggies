"""husky chat の会話開始前の予告（#1528）。資料化は同梱 rhodopsin だけを見る（#2900 / #2946）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from doggies.commands.husky import preflight
from doggies.services import husky_office as office_tools
from doggies.services.llm import auth
from doggies.services import husky_rhodopsin as rhodopsin_tools

from tests.conftest import install_office_tool


@pytest.fixture(autouse=True)
def rhodopsin_bin(tmp_path, monkeypatch):
    """同梱 ``rhodopsin`` の実体と shim を tmp に置き、既定を「供給できて描ける」にする（#2900）。**autouse**。

    開発機に ``vendor/rhodopsin/`` が在るかは ``make rhodopsin`` の有無で変わるので、置き場を tmp へ
    向ける。既存シナリオの警告集合を変えないため既定は「在る」で、欠落側は各テストが明示的に倒す。
    描画プローブは探索の答えから導出する（スタブは描けない）。
    """
    # shim の置き場も tmp へ（``OFFICE_DIR`` は import 時に決まるので、寄せないと実機の置き場に書く）。
    monkeypatch.setattr(office_tools, "OFFICE_DIR", tmp_path / ".doggies" / "office")
    vendor = tmp_path / "vendor" / "rhodopsin"
    monkeypatch.setattr(office_tools.paths, "rhodopsin_vendor_dir", lambda: vendor)
    install_office_tool(vendor, office_tools.RHODOPSIN)
    install_office_tool(office_tools.shim_dir(), office_tools.RHODOPSIN)

    def _render_from_discovery(*, use_cache: bool = True) -> dict[str, object]:
        if not rhodopsin_tools.rhodopsin_supplied():
            reason = rhodopsin_tools.rhodopsin_missing_reason()
            return {"state": office_tools.PROBE_MISSING, "fonts": [], "detail": reason}
        if office_tools.find_office_tool(office_tools.RHODOPSIN) is None:
            reason = rhodopsin_tools.RHODOPSIN_SHIM_NOT_PLACED
            return {"state": office_tools.PROBE_MISSING, "fonts": [], "detail": reason}
        return {"state": office_tools.PROBE_OK, "fonts": ["Noto Sans JP"], "detail": "rc=0"}

    monkeypatch.setattr(preflight, "probe_rhodopsin_render", _render_from_discovery)


def _keys(warnings) -> set[str]:
    return {w.key for w in warnings}


#: #2946 で撤去した公式 PPTX スキルの経路の警告。もう出ない。
_REMOVED_KEYS = {
    "document_skills_plugin",
    "official_script_moved",
    "deck_manifest_unreadable",
    "pptxgenjs",
    "icon_tools",
    "markitdown",
}


class TestDeckPreflight:
    def test_official_route_warnings_are_gone(self, tmp_path, monkeypatch):
        """公式 skill も deck-tools も無い端末で、撤去した 6 種の警告を出さない（#2946 AC-8）。 # [LOGIC]"""
        monkeypatch.setenv("HOME", str(tmp_path / "empty-home"))

        warnings = preflight.deck_preflight()

        assert warnings == []
        assert not _REMOVED_KEYS & _keys(warnings)

    def test_non_claude_backend_is_silent(self, monkeypatch):
        """Codex の会話開始時には予告しない（#2900 からの挙動）。スキル自身の停止は効く。"""
        monkeypatch.setattr(
            preflight,
            "probe_rhodopsin_render",
            lambda *, use_cache=True: {"state": office_tools.PROBE_MISSING, "fonts": [], "detail": "not_built"},
        )
        assert preflight.deck_preflight(backend_name="codex") == []

    def test_deck_preflight_never_probes_removed_office_tools(self):
        """#2915 / #2946: LibreOffice と pdftoppm のプローブはもう無い。"""
        assert not hasattr(office_tools, "probe_office_conversion")
        assert not hasattr(office_tools, "probe_pdftoppm_launch")

    def test_warning_payload_is_json_safe(self, monkeypatch):
        """desktop は ``preflight_warning`` を JSONL 経由で会話バブルに出す。"""
        monkeypatch.setattr(
            preflight,
            "probe_rhodopsin_render",
            lambda *, use_cache=True: {"state": office_tools.PROBE_MISSING, "fonts": [], "detail": "not_built"},
        )
        payload = preflight.deck_preflight()[0].payload()
        assert set(payload) == {"key", "skill", "title", "impact", "remedy"}
        assert all(isinstance(v, str) for v in payload.values())


class TestWarningTitles:
    """#3097: desktop の会話欄は見出し 1 行だけを出す。見出しの無い予告は組み立てられない。 # [LOGIC] AC-4"""

    @pytest.mark.parametrize("title", ["", "  ", "1 行目\n2 行目"])
    def test_a_warning_without_a_one_line_title_cannot_be_built(self, title: str) -> None:
        with pytest.raises(ValueError, match="one-line title"):
            preflight.PreflightWarning(key="k", skill="s", impact="影響。", remedy="対処。", title=title)

    def test_auth_warning_carries_the_shared_title(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(preflight, "long_lived_token_warning", lambda *, backend_name: ("影響。", "対処。"))
        assert preflight.auth_preflight()[0].payload()["title"] == auth.LONG_LIVED_TOKEN_TITLE


class TestPluginSkillsPreflight:
    """入っている plugin（v2）の skill が husky に届くかの予告（#2373）。"""

    @pytest.fixture()
    def home(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        isolated = tmp_path / "home"
        isolated.mkdir()
        monkeypatch.setenv("HOME", str(isolated))
        monkeypatch.setenv("USERPROFILE", str(isolated))
        return isolated

    def test_delivered_and_present_is_silent(self, home: Path) -> None:
        from doggies.services import plugin_skills
        from tests.plugin_fixtures import plugins_root, write_plugin_v2

        write_plugin_v2(plugins_root(home))
        report = plugin_skills.deliver()
        assert preflight.plugin_skills_preflight(report, backend_name="claude") == []

    def test_refused_and_missing_names_are_warned(self, home: Path) -> None:
        import shutil

        from doggies.services import plugin_skills
        from tests.plugin_fixtures import plugins_root, write_plugin_v2

        write_plugin_v2(plugins_root(home), leaves=("prep", "research", ".hidden"))
        report = plugin_skills.deliver()
        shutil.rmtree(home / ".doggies" / "injections" / "husky" / "duediligence" / "skills" / "research")
        warnings = preflight.plugin_skills_preflight(report, backend_name="claude")
        assert [(w.key, w.skill) for w in warnings] == [
            ("plugin_skill_refused", "duediligence:.hidden"),
            ("plugin_skill_missing", "duediligence:research"),
        ]
        assert "invalid_leaf_name" in warnings[0].impact

    def test_host_delivery_failure_is_warned_but_handoff_gaps_are_not(self) -> None:
        failed = {
            "v": 1,
            "outcome": "failed",
            "reason": "delivery_error",
            "exception": "PermissionError",
            "plugins": [],
        }
        (warning,) = preflight.plugin_skills_preflight(failed, backend_name="claude")
        assert warning.key == "plugin_skills_delivery_failed" and "PermissionError" in warning.impact
        missing = {"v": 1, "outcome": "failed", "reason": "handoff_missing", "plugins": []}
        assert preflight.plugin_skills_preflight(missing, backend_name="claude") == []

    def test_sync_failure_of_one_plugin_is_named(self) -> None:
        report = {
            "v": 1,
            "outcome": "delivered",
            "plugins": [{"name": "dd", "outcome": "failed", "exception": "OSError"}],
        }
        (warning,) = preflight.plugin_skills_preflight(report, backend_name="claude")
        assert (warning.key, warning.skill) == ("plugin_skills_sync_failed", "dd")

    def test_backend_without_the_capability_without_plugins_is_silent(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(preflight, "supports_injected_skill_roots", lambda name: False)
        report = {"v": 1, "outcome": "delivered", "plugins": []}
        assert preflight.plugin_skills_preflight(report, backend_name="codex") == []

    def test_codex_has_the_capability_so_it_is_not_withheld(self) -> None:
        report = {"v": 1, "outcome": "delivered", "plugins": [{"name": "dd", "outcome": "synced", "names": []}]}
        assert preflight.plugin_skills_preflight(report, backend_name="codex") == []


class TestRhodopsinPreflight:
    """同梱 rhodopsin が檻の中で使えるかの予告（#2900）。``rhodopsin_bin`` の既定は「供給できて描ける」。"""

    def test_supplied_and_rendering_is_silent(self):
        """実体が在り、shim が置かれ、描画プローブが ok なら黙る。 # [LOGIC] AC-2"""

        assert preflight.deck_preflight() == []

    def test_missing_binary_is_reported_with_its_reason(self, monkeypatch):
        """実体が無ければ ``rhodopsin_unavailable`` 1 件。理由（not_built）が impact に残る。 # [LOGIC] AC-6"""
        install_office_tool(office_tools.paths.rhodopsin_vendor_dir(), office_tools.RHODOPSIN).unlink()
        monkeypatch.setattr(office_tools.sys, "platform", "darwin")

        warnings = preflight.deck_preflight()

        assert _keys(warnings) == {preflight.RHODOPSIN_UNAVAILABLE}
        assert rhodopsin_tools.RHODOPSIN_NOT_BUILT in warnings[0].impact
        assert warnings[0].skill == preflight.CONSULTING_SKILL_NAME
        assert "make rhodopsin" in warnings[0].remedy

    def test_unplaced_shim_is_reported_as_unavailable(self):
        """実体は在るのに shim が無い（host が置けなかった）も「檻からは使えない」。 # [LOGIC]"""
        install_office_tool(office_tools.shim_dir(), office_tools.RHODOPSIN).unlink()

        warnings = preflight.deck_preflight()
        assert _keys(warnings) == {preflight.RHODOPSIN_UNAVAILABLE}
        assert rhodopsin_tools.RHODOPSIN_SHIM_NOT_PLACED in warnings[0].impact

    def test_render_failure_is_its_own_warning(self, monkeypatch):
        """在るのに同梱フォントだけで描けない＝別の警告。remedy はシステムフォント grant を足さない。 # [LOGIC] AC-5"""
        monkeypatch.setattr(
            preflight,
            "probe_rhodopsin_render",
            lambda *, use_cache=True: {
                "state": office_tools.PROBE_CONVERT_FAILED,
                "fonts": [],
                "detail": "rc=1 stderr=x",
            },
        )

        warnings = preflight.deck_preflight()

        assert _keys(warnings) == {f"{office_tools.RHODOPSIN}_{office_tools.PROBE_CONVERT_FAILED}"}
        assert "rc=1" in warnings[0].impact
        assert "システムフォント" in warnings[0].remedy

    def test_launch_failure_is_not_reported_as_a_font_problem(self, monkeypatch):
        """起動できない＝別の警告 1 本。フォントや grant の話をしない（#3072）。 # [LOGIC] AC-2"""
        detail = "起動できない: Windows のアプリ制御が起動を止めた: C:\\shims\\rhodopsin.exe（4551）"
        monkeypatch.setattr(
            preflight,
            "probe_rhodopsin_render",
            lambda *, use_cache=True: {
                "state": office_tools.PROBE_LAUNCH_FAILED,
                "fonts": [],
                "detail": detail,
            },
        )

        warnings = preflight.deck_preflight()

        assert [w.key for w in warnings] == ["rhodopsin_launch_failed"]
        assert "C:\\shims\\rhodopsin.exe" in warnings[0].impact
        text = warnings[0].impact + warnings[0].remedy
        assert "フォント" not in text and "grant" not in text
