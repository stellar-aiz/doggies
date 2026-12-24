"""評価用データと同じ場所に試行別の結果を保存する。認識結果は共有禁止。"""

import argparse
import json
import platform
import threading
import time
from importlib.metadata import version
from pathlib import Path

import psutil
import soundfile as sf

from engines import load


def monitor(stop, rss):
    parent = psutil.Process()
    while not stop.is_set():
        total = parent.memory_info().rss
        for child in parent.children(recursive=True):
            try:
                total += child.memory_info().rss
            except psutil.Error:
                continue
        rss[0] = max(total, rss[0])
        stop.wait(0.05)


def run(args):
    folder = args.folder.resolve(strict=True)
    rows = json.loads((folder / "samples.json").read_text(encoding="utf-8"))
    if not rows or len({r["id"] for r in rows}) != len(rows):
        raise ValueError("空の標本または重複ID")
    for row in rows:
        path = (folder / row["file"]).resolve(strict=True)
        if not path.is_relative_to(folder):
            raise ValueError("標本の外のファイルです")
        with sf.SoundFile(path) as f:
            if f.samplerate != 16000 or f.channels != 1 or f.frames == 0:
                raise ValueError("16 kHz モノラルの音声が必要です")
            row["seconds"] = f.frames / f.samplerate
    dest = folder / f"{args.engine}-{args.trial}.jsonl"
    stop = threading.Event()
    rss = [0]
    with dest.open("x", encoding="utf-8") as f:

        def save(record):
            print(json.dumps(record, ensure_ascii=False), file=f, flush=True)

        save(
            dict(
                engine=args.engine,
                trial=args.trial,
                count=len(rows),
                threads=args.threads if args.engine != "apple" else None,
                os=platform.platform(),
                cpu=platform.machine(),
                ram=psutil.virtual_memory().total,
                versions={p: version(p) for p in ["transcribe-cpp", "sherpa-onnx", "onnxruntime", "numpy"]},
            )
        )
        thread = threading.Thread(target=monitor, args=(stop, rss), daemon=True)
        thread.start()
        start = time.perf_counter()
        try:
            recognize = load(args.engine, Path.cwd(), args.threads)
            ready = time.perf_counter()
            save(dict(load_s=ready - start if args.engine != "apple" else None))
            for row in rows:
                begin = time.perf_counter()
                error = None
                try:
                    text = recognize(folder / row["file"])
                except Exception as exc:
                    error = type(exc).__name__
                    text = ""
                save(
                    dict(
                        id=row["id"],
                        seconds=row["seconds"],
                        elapsed=time.perf_counter() - begin,
                        error=error,
                        text=text,
                    )
                )
            elapsed = time.perf_counter() - start
        finally:
            stop.set()
            thread.join()
        save(dict(total_s=elapsed, peak_rss=rss[0]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument(
        "engine", choices=["apple", "qwen", "qwen17", "kanaria", "haas", "moon", "qwen-en", "parakeet", "distil"]
    )
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--trial", type=int, default=1)
    run(parser.parse_args())
