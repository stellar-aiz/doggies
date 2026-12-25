"""公開標本・認識モデルを版とダイジェストを固定して取得する。会議データは扱わない。"""

import argparse
import hashlib
import json
import subprocess
from pathlib import Path

HAAS = "e8764a8b01a3db66b1260eb43b424c3a3536828a"
BASE = "https://huggingface.co/"
CORPUS = BASE + "datasets/third-intelligence/asr-ja-bench/resolve/e551d1db8e7922e5f3e4ab24ceb7f429400fc1ae/"
FLEURS = BASE + "datasets/google/fleurs/resolve/70bb2e84b976b7e960aa89f1c648e09c59f894dd/data/ja_jp/"
KANARIA = BASE + "Parakeet-Inc/kanaria/resolve/3aa46a13011f357e7acb029e1ab0b4fa0986036a/onnx/v1_0/"
ONNX = BASE + "third-intelligence/Haas-ja-v1.5-ONNX/resolve/c456bae7792f550169e40c6141ce311f112795c7/Haas-ja-v1.5-int8/"
QWEN = BASE + "handy-computer/Qwen3-ASR-0.6B-gguf/resolve/7e7c69a577fa2725dfedbe34b5e999336e30a19b/"
LARGE = BASE + "handy-computer/Qwen3-ASR-1.7B-gguf/resolve/0e0a596e3959c3f3f2ab7d443a5b6f0f4a4bba6f/"


def files():
    for name in ("fleurs", "jvnv"):
        path = f"data/{name}/samples.jsonl"
        yield path, CORPUS + path
    for name in ["test.tsv", "audio/test.tar.gz"]:
        yield "fleurs/" + name, FLEURS + name
    for name in "encoder.q8.onnx tokens.txt decoder.onnx joiner.onnx model.json".split():
        yield "kanaria/" + name, KANARIA + name
    names = (
        "encoder_weights.bin encoder.onnx decoder_joint.onnx decoder_step.onnx "
        "mel_filterbank.f32 mel_window.f32 config.json tokenizer.json vocab.json"
    )
    for name in names.split():
        yield "haas/" + name, ONNX + name
    yield "qwen.gguf", QWEN + "Qwen3-ASR-0.6B-Q5_K_M.gguf"
    yield "qwen17.gguf", LARGE + "Qwen3-ASR-1.7B-Q5_K_M.gguf"


def verify(path, expected):
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != expected:
            raise ValueError(f"{path} が記録した版と一致しません")


def fetch(large):
    items = json.loads(Path(__file__).with_name("sha256.json").read_text())
    hashes = {item["path"]: item["sha256"] for item in items}
    for name, url in files():
        if name == "qwen17.gguf" and not large:
            continue
        path = Path(name)
        if path.exists():
            verify(path, hashes[name])
            continue
        path.parent.mkdir(exist_ok=True, parents=True)
        tmp = path.with_suffix(path.suffix + ".part")
        subprocess.run(["curl", "--fail", "--location", "--retry", "3", url, "--output", str(tmp)], check=True)
        verify(tmp, hashes[name])
        tmp.rename(path)
    if not Path("haas-src").exists():
        subprocess.run(
            ["git", "clone", "--no-checkout", "https://github.com/third-intelligence/Haas-ASR.git", "haas-src"],
            check=True,
        )
        subprocess.run(["git", "-C", "haas-src", "checkout", "--detach", HAAS], check=True)
    if subprocess.check_output(["git", "-C", "haas-src", "rev-parse", "HEAD"], text=True).strip() != HAAS:
        raise ValueError("Haas の実行コードの版が異なります")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--large", action="store_true")
    fetch(parser.parse_args().large)
