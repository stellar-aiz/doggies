"""#518 の英語モデル比較。#516 の標本・採点・試行ファイルを再利用する。"""

import argparse
import json
import subprocess
from pathlib import Path

from bilingual import HERE, check_inputs, measure, setup, shared
from bilingual_report import export
from fetch import verify

CANDIDATES = ("parakeet", "distil")
TRIALS = [("english", CANDIDATES, 3), ("switch", CANDIDATES, 1)]


def models(download):
    items = json.loads((HERE / "english-models.json").read_text())
    for name, info in items.items():
        path = Path(name)
        if download and not path.exists():
            path.parent.mkdir(exist_ok=True)
            tmp = path.with_name(path.name + ".part")
            subprocess.run(["curl", "-fsSL", "--retry", "3", info["url"], "-o", str(tmp)], check=True)
            verify(tmp, info["sha256"])
            tmp.rename(path)
        verify(path, info["sha256"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["setup", "measure", "shared", "report"])
    action = parser.parse_args().action
    if action == "setup":
        setup()
    check_inputs()
    models(action == "setup")
    if action == "shared":
        for candidate in CANDIDATES:
            shared(candidate)
    elif action == "measure":
        measure(TRIALS)
    elif action == "report":
        export(TRIALS, "english-summary.json")
