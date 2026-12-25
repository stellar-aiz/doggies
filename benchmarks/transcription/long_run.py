"""会議後の実際の分割・保存処理を使い、同じ長時間音声を1回測定する。"""

import argparse
import asyncio
import hashlib
import itertools
import json
import platform
import shutil
import statistics
import threading
import time
import wave
from collections import Counter
from pathlib import Path
from unittest.mock import patch

import psutil
from engines import load
from run import monitor

from doggies.models.transcription import FileRun
from doggies.services import file_transcription as ft
from doggies.services import shepherd_transcription as post


def concatenate(folder, dest, seconds):
    rows = json.loads((folder / "samples.json").read_text(encoding="utf-8"))
    if not rows or seconds <= 0:
        raise ValueError("空の音声集合または時間指定")
    frames = 0
    refs = []
    with dest.open("xb") as output, wave.open(output, "wb") as out:
        out.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        for row in itertools.cycle(rows):
            path = (folder / row["file"]).resolve(strict=True)
            if not path.is_relative_to(folder.resolve()):
                raise ValueError("標本の外にあるファイル")
            with wave.open(str(path)) as src:
                if src.getparams()[:3] != (1, 2, 16000) or src.getnframes() == 0:
                    raise ValueError("入力形式が異なります")
                data = src.readframes(src.getnframes())
            out.writeframes(data)
            frames += len(data) // 2
            refs.append(row["ref"])
            if frames >= 16000 * seconds:
                break
    return "".join(refs)


def brief(events):
    done = [
        r for r in events if r["event"] in ("file_transcription_interval_done", "file_transcription_interval_failed")
    ]
    loads = [r["load_s"] for r in events if r["event"] == "file_transcription_runtime_loaded"]
    cpus = [r["system_cpu_percent"] for r in done if r.get("system_cpu_percent") is not None]
    return dict(
        routes=dict(Counter("silent" if r.get("silent") else r.get("engine") or "failed" for r in done)),
        failed=sum(not r["ok"] for r in done),
        empty=sum(not r["silent"] and not r.get("chars") for r in done),
        threads=sorted({r["threads"] for r in done if r.get("threads")}),
        load_s=sum(loads) if loads else None,
        cpu_median=statistics.median(cpus) if cpus else None,
        reused=sum(r["event"] == "file_transcription_resumed" for r in events),
    )


def collect(args, audio):
    start = time.perf_counter()
    plan = ft.plan("ja")
    if plan.chosen is None:
        raise RuntimeError("現行の認識器が見つかりません")
    if args.engine == "current":
        result = asyncio.run(post.transcribe_session_audio(audio))
        return result, None, plan

    recognize = load(args.engine, Path.cwd(), args.threads)
    setup = time.perf_counter() - start

    async def candidate(path, *_args, **_kwargs):
        text = await asyncio.to_thread(recognize, path)
        return FileRun(text or None, args.engine, threads=args.threads, model=args.engine)

    with patch.object(post, "_recognize", candidate):
        result = asyncio.run(post.transcribe_session_audio(audio))
    return result, setup, plan


def measure(args):
    if "transcribe-cpp" not in ft._RUNTIMES or not hasattr(ft, "model_path_for_key"):
        raise SystemExit("60分試験は評価時の 81df7f0 を使ってください（benchmarks/transcription/README.md 参照）。")
    folder = args.audio.resolve().parent / f"{args.audio.stem}-{args.engine}-{args.trial}"
    folder.mkdir()
    audio = folder / "audio.wav"
    shutil.copyfile(args.audio, audio)
    with audio.open("rb") as f:
        identity = hashlib.file_digest(f, "sha256").hexdigest()
    with wave.open(str(audio)) as f:
        seconds = f.getnframes() / f.getframerate()
    events = []

    def capture(name, **values):
        if name.startswith("file_transcription_"):
            events.append(dict(values, event=name))

    psutil.cpu_percent()
    rss = [0]
    stop = threading.Event()
    worker = threading.Thread(target=monitor, args=(stop, rss), daemon=True)
    worker.start()
    start = time.perf_counter()
    try:
        with (
            patch.object(post, "_event", capture),
            patch.object(ft, "_record", capture),
            patch.object(ft, "model_path_for_key", return_value=Path.cwd() / "qwen.gguf"),
        ):
            result, setup, plan = collect(args, audio)
        elapsed = time.perf_counter() - start
    finally:
        stop.set()
        worker.join()
    info = brief(events)
    if setup is not None:
        info["load_s"] = setup
    info.update(
        engine=args.engine,
        trial=args.trial,
        total_s=elapsed,
        peak_rss=rss[0],
        system_cpu_pct=psutil.cpu_percent(),
        logical_processors=psutil.cpu_count(),
        audio_s=seconds,
        complete=result.complete,
        os=platform.platform(),
        ram=psutil.virtual_memory().total,
        split=plan.chunking.kind,
        limit_s=plan.chunking.seconds,
    )
    details = [
        {
            key: r.get(key)
            for key in ("event", "start_frame", "end_frame", "engine", "silent", "chars", "ok", "elapsed_s")
        }
        for r in events
        if r.get("start_frame") is not None
    ]
    (folder / "intervals.json").write_text(json.dumps(details, indent=2))
    (folder / "local.json").write_text(json.dumps(dict(audio_sha256=identity, **info), indent=2))
    print(json.dumps(info))
    if not result.complete or not info["routes"]:
        raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="action", required=True)
    make = sub.add_parser("prepare")
    make.add_argument("folder", type=Path)
    make.add_argument("audio", type=Path)
    make.add_argument("--seconds", type=int, default=3600)
    run = sub.add_parser("run")
    run.add_argument("audio", type=Path)
    run.add_argument("engine", choices=["current", "haas", "kanaria"])
    run.add_argument("trial", type=int)
    run.add_argument("--threads", type=int, default=4)
    args = parser.parse_args()
    if args.action == "prepare":
        ref = concatenate(args.folder, args.audio, args.seconds)
        with args.audio.with_suffix(".ref").open("x", encoding="utf-8") as f:
            f.write(ref)
    else:
        measure(args)
