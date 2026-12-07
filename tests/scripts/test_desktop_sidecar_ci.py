"""#2420: sidecar を常時、Tauri パッケージングを明示選択で検証する契約。"""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/desktop-sidecar-ci.yml"
DESKTOP_IF = "github.event_name == 'workflow_dispatch' && inputs.build_desktop"


def test_desktop_is_opt_in_and_triggers_remain_narrow():
    data = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    triggers = data[True]  # PyYAML の YAML 1.1 では on が True になる。
    option = triggers["workflow_dispatch"]["inputs"]["build_desktop"]
    assert option["type"] == "boolean"
    assert option["default"] is False
    assert set(triggers) == {"pull_request", "schedule", "workflow_dispatch"}
    assert triggers["schedule"] == [{"cron": "40 18 * * *"}]
    assert triggers["pull_request"]["paths"] == [
        ".github/workflows/desktop-sidecar-ci.yml",
        "scripts/portable-git-bundle.txt",
        "rust/doggies-shim/**",
    ]
    steps = data["jobs"]["build"]["steps"]
    placement = next(i for i, s in enumerate(steps) if s.get("name", "").startswith("Place bundled"))
    upload = next(i for i, s in enumerate(steps) if s.get("uses") == "actions/upload-artifact@v7")
    for step in steps[placement:upload]:
        assert step["if"] == DESKTOP_IF or step["if"] in {
            DESKTOP_IF + " && matrix.os == 'macos-latest'",
            DESKTOP_IF + " && matrix.os == 'windows-latest'",
        }
    for step in steps[:placement]:
        assert "build_desktop" not in step.get("if", "")
    assert steps[upload]["if"] == "github.event_name == 'workflow_dispatch'"
    assert steps[upload]["with"]["path"] == "dist/doggies"


def test_compile_once_and_bundle_windows_nsis_and_msi():
    steps = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["build"]["steps"]
    installs = [s for s in steps if s.get("run") == "npm ci"]
    builds = [s for s in steps if "npm run tauri -- build" in s.get("run", "")]
    bundles = [s for s in steps if "npm run tauri -- bundle" in s.get("run", "")]
    assert len(installs) == len(builds) == len(bundles) == 1
    assert steps.index(installs[0]) < steps.index(builds[0]) < steps.index(bundles[0])
    assert builds[0]["run"] == "npm run tauri -- build --no-bundle"
    assert bundles[0]["shell"] == "bash"
    assert (
        'if [ "$RUNNER_OS" = Windows ]; then\n'
        "  npm run tauri -- bundle --bundles nsis,msi\nelse\n"
        "  npm run tauri -- bundle\nfi" in bundles[0]["run"]
    )
    windows = next(s for s in steps if s.get("name", "").endswith("Windows only)"))
    assert "ls desktop/src-tauri/target/release/bundle/msi/*.msi" in windows["run"]
    mac = next(s for s in steps if s.get("name", "").endswith("macOS only)"))
    assert "doggies-desktop.app" in mac["run"]
    assert '"$core" --version' in mac["run"]


def test_mode_and_cache_observability_and_documented_commands():
    steps = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["build"]["steps"]
    mode = next(s for s in steps if s.get("name") == "Report validation mode")
    assert mode["env"]["BUILD_DESKTOP"] == "${{ " + DESKTOP_IF + " || false }}"
    assert "mode=sidecar" in mode["run"]
    assert '"$BUILD_DESKTOP" = true' in mode["run"]
    assert "GITHUB_STEP_SUMMARY" in mode["run"]
    cache = next(s for s in steps if s.get("uses") == "Swatinem/rust-cache@v2")
    report = next(s for s in steps if s.get("name") == "Report desktop Rust cache")
    assert report["env"]["CACHE_HIT"] == "${{ steps." + cache["id"] + ".outputs.cache-hit }}"
    assert "GITHUB_STEP_SUMMARY" in report["run"]
    # 手動実行の案内はワークフロー冒頭のコメントが正本。YAML として読むとコメントが消えるので生テキストを見る。
    text = WORKFLOW.read_text(encoding="utf-8")
    for command in (
        "gh workflow run desktop-sidecar-ci.yml --ref <branch>",
        "gh workflow run desktop-sidecar-ci.yml --ref <branch> -f build_desktop=true",
        "gh workflow run desktop-sidecar-ci.yml --ref main -f build_desktop=true",
    ):
        assert command in text


def test_manual_run_uploads_windows_installers():
    """実機での確認用に、手動実行のときだけ Windows の exe と MSI を成果物に残す（#59）。"""
    steps = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["build"]["steps"]
    upload = next(s for s in steps if s.get("with", {}).get("name") == "doggies-desktop-setup-windows")
    assert upload["if"] == (
        "${{ !cancelled() && github.event_name == 'workflow_dispatch' && inputs.build_desktop"
        " && matrix.os == 'windows-latest' }}"
    )
    assert upload["with"]["path"].split() == [
        "desktop/src-tauri/target/release/bundle/nsis/*.exe",
        "desktop/src-tauri/target/release/bundle/msi/*.msi",
    ]
    assert upload["with"]["if-no-files-found"] == "error"
