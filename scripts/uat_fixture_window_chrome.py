"""Named empty/one-project homes for native window chrome UAT (#2826); no client data."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from doggies.paths import user_config_dir


def seed(home: Path) -> Path:
    home = home.resolve()
    if not home.is_relative_to(Path("/tmp/doggies-uat").resolve()):
        raise ValueError("fixture_home_required")
    cases: dict[str, str] = {}
    for case in ("empty", "one"):
        root = home / "window-chrome" / case
        registry = user_config_dir(root) / "projects.json"
        registry.parent.mkdir(parents=True, exist_ok=True)
        projects = []
        if case == "one":
            project = root / "projects/20261028_window-chrome"
            (project / "0_KeyContext").mkdir(parents=True, exist_ok=True)
            (project / ".doggies").mkdir(exist_ok=True)
            settings = project / ".doggies/settings.json"
            if not settings.exists():
                settings.write_text("{}\n", encoding="utf-8")
            projects = [{"name": "window-chrome", "path": str(project)}]
        if not registry.exists():
            registry.write_text(json.dumps({"projects": projects}), encoding="utf-8")
        cases[case] = str(root)
    target = home / "window-chrome.json"
    target.write_text(json.dumps(cases), encoding="utf-8")
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--home", type=Path, required=True)
    print(json.dumps({"fixture": "window_chrome", "path": str(seed(parser.parse_args().home))}))
