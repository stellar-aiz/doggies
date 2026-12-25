"""英語会議・日英切替の公開標本を準備し、別プロセスで測定する。"""

import argparse
import hashlib
import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import numpy as np
import soundfile as sf
from fetch import fetch, verify

HERE = Path(__file__).resolve().parent
ROOT = Path("moon-en")
AMI = "datasets/edinburghcstr/ami/resolve/46f28f2503e2ec48f8867a84eef356c70476beab/ihm/test-00000-of-00004.parquet"
MODEL = "onnx-community/moonshine-tiny-ONNX/resolve/a6da1241cd305dcd64eab1edbd615f2bb9aabb95/"
NAMES = set("java google linux edinburgh jonathan".split())
NUMBERS = (
    "zero one two three four five six seven eight nine ten eleven "
    "twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty"
).split()


def words(text):
    return [
        NUMBERS[int(w)] if w.isdigit() and int(w) <= 20 else w
        for w in re.findall("[a-z]+|[0-9]+", text.lower().replace("'", "").replace("’", ""))
    ]


def setup():
    fetch_inputs()
    import pyarrow.parquet as pq

    source = pq.read_table(ROOT / "ami.parquet").to_pylist()
    source.sort(key=lambda r: hashlib.sha256(r["audio_id"].encode()).digest())
    groups = {"sample": [], "names": [], "numbers": []}
    for r in source:
        ref = set(words(r["text"]))
        if not ref or not 1 <= r["end_time"] - r["begin_time"] <= 15:
            continue
        for group, limit, ok in [
            ("sample", 100, True),
            ("names", 15, ref & NAMES),
            ("numbers", 15, ref & set(NUMBERS[2:])),
        ]:
            if ok and len(groups[group]) < limit:
                groups[group].append(r)
                break
    for folder in ["english", "switch"]:
        write_samples(folder, groups)


def hashes():
    items = json.loads((HERE / "bilingual-sha256.json").read_text())
    return {item["path"]: item["sha256"] for item in items}


def fetch_inputs():
    from prepare import prepare

    fetch(False)
    if not Path("public/samples.json").is_file():
        prepare(Path.cwd(), "fleurs", Path("public"))
    ROOT.mkdir(exist_ok=True)
    for name, sha in hashes().items():
        if name in ("english", "switch"):
            continue
        path = ROOT / name
        url = AMI if name == "ami.parquet" else MODEL + ("onnx/" if name.endswith(".onnx") else "") + name
        if not path.exists():
            tmp = path.with_suffix(".part")
            subprocess.run(
                ["curl", "-fsSL", "--retry", "3", "https://huggingface.co/" + url, "-o", str(tmp)], check=True
            )
            verify(tmp, sha)
            tmp.rename(path)
        verify(path, sha)


def write_samples(folder, groups):
    ja = json.loads(Path("public/samples.json").read_text(encoding="utf-8"))
    dest = ROOT / folder
    if dest.is_dir() and (dest / "samples.json").exists():
        return
    dest.mkdir()
    rows = []

    def add(samples, group, en, jp=""):
        uid = f"{group}-{len(rows)}"
        sf.write(dest / f"{uid}.wav", samples, 16000, subtype="PCM_16")
        rows.append(dict(id=uid, file=f"{uid}.wav", group=group, en=en, ja=jp))

    for group, items in groups.items():
        for i, r in enumerate(items):
            en, hz = sf.read(io.BytesIO(r["audio"]["bytes"]), dtype="float32")
            if hz != 16000 or en.ndim != 1:
                raise ValueError("英語標本の形式が異なります")
            if folder == "english":
                add(en, group, r["text"])
            elif group == "sample" and i < 10:
                jp, rate = sf.read(Path("public") / ja[i]["file"], dtype="float32")
                if rate != hz:
                    raise ValueError("日本語標本の形式が異なります")
                for label, a, b in [("ja-en", jp, en), ("en-ja", en, jp)]:
                    add(np.concatenate([a, np.zeros(4000), b]), label, r["text"], ja[i]["ref"])
    (dest / "samples.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    print(folder, len(rows))


def check_inputs():
    from bilingual_report import fingerprint

    if os.environ.get("QWEN_MODEL"):
        raise ValueError("評価用の固定モデルを使うため QWEN_MODEL を解除してください")
    for name, sha in hashes().items():
        if name in ("english", "switch"):
            if fingerprint(ROOT / name) != sha:
                raise ValueError("公開標本が異なります")
        else:
            verify(ROOT / name, sha)
    for item in json.loads((HERE / "sha256.json").read_text()):
        if item["path"] == "qwen.gguf" or item["path"].startswith("haas/"):
            verify(Path(item["path"]), item["sha256"])
    from fetch import HAAS

    if subprocess.check_output(["git", "-C", "haas-src", "rev-parse", "HEAD"], text=True).strip() != HAAS:
        raise ValueError("Haas の版が違います")


def shared(name="moon"):
    from engines import load
    import onnxruntime

    haas = load("haas", Path.cwd(), 4)
    candidate = load(name, Path.cwd(), 4)
    jp = json.loads(Path("public/samples.json").read_text(encoding="utf-8"))[0]
    audio = Path("public") / jp["file"]
    before = haas(audio)
    english = candidate(ROOT / "english" / "sample-0.wav")
    after = haas(audio)
    if not before or not english or before != after:
        raise ValueError("同一プロセスでの交互認識を確認できません")
    print("交互認識成功", name, onnxruntime.__version__)


DEFAULT_TRIALS = [
    ("english", ["moon", "qwen-en"], 3),
    ("switch", ["moon", "haas", "qwen", "qwen-en"], 1),
]


def measure(trials=DEFAULT_TRIALS):
    for folder, engines, count in trials:
        dest = ROOT / folder
        for trial in range(1, count + 1):
            for name in engines if trial % 2 else reversed(engines):
                if (dest / f"{name}-{trial}.jsonl").exists():
                    from bilingual_report import trial as validate_trial

                    validate_trial(folder, name, trial)
                    continue
                subprocess.run(
                    [sys.executable, str(HERE / "run.py"), str(dest), name, "--trial", str(trial)], check=True
                )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["setup", "measure", "shared"])
    args = parser.parse_args()
    if args.action == "setup":
        setup()
    check_inputs()
    if args.action == "shared":
        shared()
    elif args.action == "measure":
        measure()
