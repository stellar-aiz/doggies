"""#2188: リリースの Draft に SBOM（``sbom.cdx.json``）を単体資産として載せる step の契約。

v0.12.1 のリリースでは、PyInstaller が焼き込んだ SBOM（``build/sbom.cdx.json``、#2052）が
インストーラの中にしか入っておらず、情シスが配布物を展開せずに SBOM だけを取れなかった
（人手で埋め込みの実物を資産へ追加して回避した）。ここで固定するのは:

1. **macOS レッグにだけ、資産化する step がある**（SBOM は platform 非依存。#2096 の
   corresponding-sources と同じ理由で、Windows レッグと二重に上げない）
2. **PyInstaller が焼き込んだ実物をそのままコピーする**（作り直さない。作り直すと
   埋め込みと提出物の同一性を機械が保証しなくなる）
3. **資産名の version は tauri.conf.json5 から取る**（他の資産と同じ出所。#2096 の
   corresponding-sources は ``gen_sbom.py`` 経由で別の出所（``src/doggies/__init__.py``）
   から取っているため、意図的に揃えていない）
4. **既存の資産アップロード step が拾う staging dir（``steps.stage.outputs.dir``）へ置く**

実際に Draft Release へ載るか・serialNumber がインストーラ内の実体と一致するかは
``v*`` / ``dev-*`` タグの実ビルドでのみ検証できる（AC-2、CI の run に委ねる）。
"""

from __future__ import annotations

from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
DESKTOP_RELEASE_YML = REPO_ROOT / ".github" / "workflows" / "desktop-release.yml"


def _release_steps() -> list[dict]:
    data = yaml.safe_load(DESKTOP_RELEASE_YML.read_text(encoding="utf-8"))
    return data["jobs"]["release"]["steps"]


def _find_step(steps: list[dict], name_substr: str) -> dict:
    for step in steps:
        if name_substr in step.get("name", ""):
            return step
    raise AssertionError(f"step '{name_substr}' が desktop-release.yml に無い")


class TestSbomReleaseAsset:
    """AC-1: ``build/sbom.cdx.json`` を単体資産として足す step の存在と形。"""

    def test_ac1_stage_sbom_step_exists_and_is_macos_only(self):
        """SBOM を資産へ足す step が在り、macOS レッグ限定になっている。 # [LOGIC]"""
        step = _find_step(_release_steps(), "Stage SBOM asset")
        assert step.get("if") == "matrix.os == 'macos-latest'", (
            "SBOM の資産化が macOS レッグ限定になっていない（Windows と二重に上がる恐れ）"
        )

    def test_ac1_step_copies_the_pyinstaller_baked_sbom_without_regenerating(self):
        """PyInstaller が焼き込んだ実物をそのままコピーしている（作り直していない）。 # [LOGIC]"""
        step = _find_step(_release_steps(), "Stage SBOM asset")
        run = step["run"]
        assert "build/sbom.cdx.json" in run, "PyInstaller が焼き込んだ SBOM（build/sbom.cdx.json）を参照していない"
        assert "gen_sbom.py" not in run, "SBOM をこの step で作り直している疑い（埋め込みと提出物の同一性が崩れる）"

    def test_ac1_asset_name_uses_tauri_conf_version_and_naming_convention(self):
        """資産名の version が tauri.conf.json5 と同じ出所から来ており、命名規則に沿う。 # [LOGIC]"""
        step = _find_step(_release_steps(), "Stage SBOM asset")
        run = step["run"]
        assert "tauri.conf.json5" in run, "資産名の version を tauri.conf.json5 から取っていない"
        assert "doggies-desktop-${version}-sbom.cdx.json" in run

    def test_ac1_step_writes_into_the_existing_staging_dir(self):
        """既存の資産アップロード step が拾う staging dir（steps.stage.outputs.dir）へ置く。 # [LOGIC]"""
        step = _find_step(_release_steps(), "Stage SBOM asset")
        env = step.get("env", {})
        assert env.get("STAGE") == "${{ steps.stage.outputs.dir }}", (
            '`gh release upload "$TAG" "$STAGE_DIR"/* --clobber` が拾う staging dir に'
            " 置いていない（資産が Draft Release に載らない）"
        )

    def test_ac1_step_runs_after_staging_and_before_release_creation(self):
        """Stage release assets の後・Create draft release の前に置かれている。 # [LOGIC]"""
        steps = _release_steps()
        names = [step.get("name", "") for step in steps]
        stage_idx = next(i for i, n in enumerate(names) if "Stage release assets" in n)
        sbom_idx = next(i for i, n in enumerate(names) if "Stage SBOM asset" in n)
        release_idx = next(i for i, n in enumerate(names) if "Create draft release" in n)
        assert stage_idx < sbom_idx < release_idx
