"""#3289 の再現用比較。製品を変更せず、公開音声から合成した入力だけを新規出力する。

FLEURS の index.json（row_idx/id/file/transcription/seconds）と 16 kHz mono PCM16
を言語別 ja/en ディレクトリに用意する。出力先は未作成のディレクトリに限る。
条件と識別情報を protocol.json に保存してから認識する。生成 WAV と RunLog は出力内に残す。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import re
import unicodedata
import wave
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from doggies.commands.shepherd.audio_recording import FloatWavWriter
from doggies.services.runlog import RunLog
from doggies.services.onnx_speech import Loaded, read_pcm
from doggies.services.transcription_rules import file_body, strip_special_tokens

CONDITIONS = {
    "normal": (1.0, False),
    "quiet": (0.03, False),
    "high_noise": (1.0, True),
    "quiet_high_noise": (0.03, True),
}


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def normalize(lang: str, text: str) -> list[str]:
    """#3175 の lib.norm と同じ定義。日本語は文字、英語は単語。"""
    text = unicodedata.normalize("NFKC", text).lower()
    if lang == "ja":
        return [char for char in text if unicodedata.category(char)[0] in "LN"]
    return re.sub(r"[^a-z0-9' ]+", " ", text).split()


def distance(ref: list[str], hyp: list[str]) -> int:
    previous = list(range(len(hyp) + 1))
    for index, token in enumerate(ref, 1):
        current = [index]
        for other, value in enumerate(hyp, 1):
            current.append(min(previous[other] + 1, current[-1] + 1, previous[other - 1] + (token != value)))
        previous = current
    return previous[-1]


def synthesize(pcm: np.ndarray, gain: float, noisy: bool, seed: int) -> np.ndarray:
    """48 kHz 上で 9–20 kHz 雑音を合成。単なるアップサンプルは無雑音対照だけ。"""
    spectrum = np.fft.rfft(pcm)
    spectrum[-1] = 0  # 元の Nyquist は除く。通常対照で両方式がほぼ一致する。
    speech = np.fft.irfft(spectrum, len(pcm) * 3) * 3
    # RMS -20 dBFS を目標とし、尖った波形は全条件共通でピーク 0.8 以下に抑える。
    speech *= min(0.1 / np.sqrt(np.mean(speech**2)), 0.8 / np.max(np.abs(speech)))
    noise = np.zeros_like(speech)
    if noisy:
        noise = np.random.default_rng(seed).normal(size=len(speech))
        spectrum = np.fft.rfft(noise)
        frequencies = np.fft.rfftfreq(len(noise), 1 / 48000)
        spectrum[(frequencies < 9000) | (frequencies > 20000)] = 0
        noise = np.fft.irfft(spectrum, len(noise))
        noise *= 0.01 / np.sqrt(np.mean(noise**2))  # RMS -40 dBFS、声の大小に依存しない
    result = (speech * gain + noise).astype(np.float32)
    if np.max(np.abs(result)) >= 1:
        raise ValueError("合成入力がクリップするため停止")
    return result


def write_pcm(path: Path, pcm: np.ndarray, rate: int) -> None:
    with path.open("xb") as stream, wave.open(stream, "wb") as wav:
        wav.setparams((1, 2, rate, 0, "NONE", "NONE"))
        wav.writeframes(np.clip(np.trunc(pcm * 32767), -32768, 32767).astype("<i2").tobytes())


def convert(pcm: np.ndarray, output: Path) -> dict[str, Path]:
    """現行 writer と、同じ float32 を FFT 帯域制限して同じ量子化をする比較用保存。"""
    paths = {method: output.with_name(output.name + f"-{method}.wav") for method in ("decimate", "bandlimited")}
    writer = FloatWavWriter(paths["decimate"])
    try:
        writer.write(pcm.tobytes())
    finally:
        writer.close()
    length = len(pcm) // 3
    spectrum = np.fft.rfft(pcm)[: length // 2 + 1]
    spectrum[-1] = 0  # 8 kHz を含めて落とす。ストリーミング方式の提案ではない。
    filtered = np.fft.irfft(spectrum, length) / 3
    write_pcm(paths["bandlimited"], filtered, 16000)
    return paths


def inputs(data: Path, count: int) -> list[dict]:
    rows = []
    for lang in ("ja", "en"):
        index = json.loads((data / lang / "index.json").read_text())
        selected = sorted((row for row in index if 3 <= row["seconds"] <= 25), key=lambda row: row["row_idx"])[:count]
        if len(selected) != count:
            raise ValueError(f"{lang}: 素材不足")
        for row in selected:
            path = data / lang / row["file"]
            pcm, conversion = read_pcm(path)
            if conversion is not None or not len(pcm) or not normalize(lang, row["transcription"]):
                raise ValueError(f"入力条件違反: {path}")
            rows.append({**row, "lang": lang, "sha256": digest(path), "frames": len(pcm)})
    return rows


def summary(rows: list[dict]) -> list[dict]:
    groups = defaultdict(list)
    for row in rows:
        groups[(row["lang"], row["condition"], row["method"], row["repeat"])].append(row)
    result = []
    for (lang, condition, method, repeat), group in sorted(groups.items()):
        ref = sum(row["reference_units"] for row in group)
        result.append(
            {
                "lang": lang,
                "condition": condition,
                "method": method,
                "repeat": repeat,
                "error_pct": 100 * sum(row["edits"] for row in group) / ref,
                "coverage_pct": 100 * sum(row["hypothesis_units"] for row in group) / ref,
                "empty": sum(not row["hypothesis"] for row in group),
                "failures": sum(row.get("failure") is not None for row in group),
                "clips": len(group),
            }
        )
    return result


def recognize(model: Loaded, pcm: np.ndarray, lang: str) -> tuple[str, dict, float | None, str | None]:
    """現行の言語別認識器で処理。環境故障を空出力に丸めない。"""
    import time

    start = time.process_time()
    raw = model.run(pcm)
    return raw, {}, time.process_time() - start, None


def measure(model: Loaded, data: Path, output: Path, sources: list[dict]) -> list[dict]:
    rows = []
    with (output / "measurements.jsonl").open("x", encoding="utf-8") as stream:
        for source in sources:
            lang = source["lang"]
            original, _ = read_pcm(data / lang / source["file"])
            for condition, (gain, noisy) in CONDITIONS.items():
                pcm = synthesize(original, gain, noisy, 3289 + source["row_idx"])
                name = f"{lang}-{source['row_idx']:03d}-{condition}"
                paths = convert(pcm, output / name)
                input_sha = hashlib.sha256(pcm.tobytes()).hexdigest()
                for repeat in (1, 2):
                    order = list(paths) if repeat == 1 else list(reversed(paths))
                    for method in order:
                        saved, _ = read_pcm(paths[method])
                        raw, timings, cpu_s, failure = recognize(model, saved, lang)
                        cleaned, removed, dropped = strip_special_tokens(raw)
                        hyp = file_body(cleaned) or ""
                        ref_units, hyp_units = normalize(lang, source["transcription"]), normalize(lang, hyp)
                        row = {
                            "lang": lang,
                            "row_idx": source["row_idx"],
                            "condition": condition,
                            "method": method,
                            "repeat": repeat,
                            "input_float32_sha256": input_sha,
                            "wav_sha256": digest(paths[method]),
                            "interval": [0, len(saved)],
                            "raw": raw,
                            "hypothesis": hyp,
                            "removed": removed,
                            "dropped": dropped,
                            "reference_units": len(ref_units),
                            "hypothesis_units": len(hyp_units),
                            "edits": distance(ref_units, hyp_units),
                            "timings": timings,
                            "cpu_s": cpu_s,
                            "failure": failure,
                        }
                        rows.append(row)
                        stream.write(json.dumps(row, ensure_ascii=False) + "\n")
                        stream.flush()
                print(name, "完了", flush=True)
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", required=True, type=Path)
    parser.add_argument("--model", required=True, type=Path, help="日英の標準モデルを格納した models フォルダ")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--count", default=8, type=int)
    args = parser.parse_args()
    if args.count <= 0:
        parser.error("count は正の整数")
    sources = inputs(args.data, args.count)
    from doggies.models.transcription import MODELS, Purpose, resolve, resolve_model_bundle

    paths = {}
    loaders = {}
    for lang in ("ja", "en"):
        key = resolve(Purpose.POST_MEETING, lang).model
        if not key:
            parser.error("言語別の標準モデルが必要です")
        loaders[lang] = resolve_model_bundle(key).loader
        paths[lang] = args.model / MODELS[key].file
    protocol = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "platform": platform.platform(),
        "model": args.model.name,
        "model_sha256": {lang: digest(path) for lang, path in paths.items()},
        "sources": sources,
        "script_sha256": digest(Path(__file__)),
        "conditions": CONDITIONS,
        "threads": 2,
        "repeats": 2,
        "numpy": np.__version__,
        "speech_normalization": "RMS 0.1 を目標、peak 0.8 上限。小声は共通基準の0.03倍。",
        "noise": "48 kHzで9-20 kHz、RMS 0.01、seed=3289+row_idx",
        "timestamps": "none",
        "backend": "cpu",
        "decision": "各言語・条件で誤り率差が1ポイント以上、かつ同一方式の反復差を超え、両反復で同方向なら差あり。",
        "coverage": "出力単位数/正解単位数。100%超も許す。内容の保持率ではない。",
        "recognition_failure": "空出力は誤り率100%・残る量0%。実行時例外は停止。",
    }
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output / "protocol.json").write_text(json.dumps(protocol, ensure_ascii=False, indent=2) + "\n")
    with RunLog(args.output, dog="shepherd", run_kind="resampling-study"):
        rows = []
        (args.output / "runtime.json").write_text(
            json.dumps({"provider": "CPUExecutionProvider", "models": {k: v.parent.name for k, v in paths.items()}})
        )
        for lang, path in paths.items():
            model = Loaded(path, threads=2, loader=loaders[lang])
            try:
                directory = args.output / lang
                directory.mkdir()
                rows.extend(measure(model, args.data, directory, [x for x in sources if x["lang"] == lang]))
            finally:
                model.close()
    (args.output / "summary.json").write_text(json.dumps(summary(rows), ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
