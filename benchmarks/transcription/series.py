"""公開の60分標本を準備し、OS別の現行経路・候補の順を入れ替えて3回ずつ測る。"""

import argparse
import json
import os
import platform
import subprocess
import sys
from pathlib import Path

from export_long import check_audio, export
from fetch import fetch
from prepare import prepare

HERE = Path(__file__).resolve().parent
HOUR = Path("hour.wav")


def command(*args):
    env = dict(os.environ, PYTHONPATH=str(HERE.parents[1] / "src"), PYTHONUTF8="1")
    subprocess.run([sys.executable, str(HERE / "long_run.py"), *args], check=True, env=env)


def setup():
    fetch(False)
    if not Path("public/samples.json").is_file():
        prepare(Path.cwd(), "fleurs", Path("public"))
    if not HOUR.exists():
        command("prepare", "public", str(HOUR))
    check_audio(HOUR)
    if not HOUR.with_suffix(".ref").is_file():
        raise ValueError("対応する正解文がありません")


def series():
    check_audio(HOUR)
    for trial, order in enumerate(
        [("current", "haas", "kanaria"), ("haas", "kanaria", "current"), ("kanaria", "current", "haas")], 1
    ):
        for name in order:
            existing = Path(f"hour-{name}-{trial}")
            if (existing / "local.json").exists():
                print(f"{name} 第{trial}回は記録済みです。最後の集計時に整合性を確認します。")
                continue
            if existing.exists():
                raise RuntimeError(f"前回中断した {existing} を別名で保存してから再実行してください")
            print(f"{name} 第{trial}回", flush=True)
            command("run", str(HOUR), name, str(trial))
    report = export(Path.cwd())
    if platform.system() == "Windows":
        for row in report["current"]["trials"]:
            if "transcribe-cpp" not in row["routes"]:
                raise ValueError("現行の Qwen が使われていません")
    with Path("summary.json").open("x", encoding="utf-8") as f:
        json.dump(report, f, indent=2)
        f.write("\n")
    print("9試行を確認し summary.json に集計しました。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["setup", "measure"])
    if parser.parse_args().action == "setup":
        setup()
    else:
        series()
