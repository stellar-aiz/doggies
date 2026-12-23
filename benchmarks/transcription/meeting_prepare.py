"""時刻付き字幕と同じフォルダに評価用の音声区間を作る。元の音声は変更しない。"""

import argparse
import html
import json
import re
import wave
from pathlib import Path

RATE = 16000


def seconds(value):
    hours, minutes, secs = value.split(":")
    return int(hours) * 3600 + int(minutes) * 60 + float(secs)


def parse_vtt(text):
    pattern = r"(?m)^([\d:.]+) --> ([\d:.]+)[^\n]*\n([\s\S]+?)(?=\n\n|\Z)"
    cues = [
        (seconds(a), seconds(b), html.unescape(re.sub("<[^>]+>", "", line)).strip())
        for a, b, line in re.findall(pattern, text)
    ]
    if not cues or len(cues) != text.count("-->") or any(a >= b for a, b, _ in cues):
        raise ValueError("字幕の時刻を確認してください")
    return cues


def intervals(cues, frames):
    start = max(0, round((cues[0][0] - 2) * RATE))
    gaps = [(d - b, (d + b) / 2) for (_, b, _), (d, _, _) in zip(cues, cues[1:], strict=False) if d >= b]
    while start < frames:
        end = min(start + 20 * RATE, frames)
        if end < frames:
            options = [gap for gap in gaps if end - 5 * RATE <= gap[1] * RATE <= end]
            if options:
                end = round(max(options)[1] * RATE)
        ref = "".join(s for a, b, s in cues if start <= (a + b) * RATE / 2 < end)
        yield start, end, ref
        start = end


def prepare(audio, vtt):
    if audio.resolve().parent != vtt.resolve().parent or audio.is_symlink() or vtt.is_symlink():
        raise ValueError("同じ録音フォルダの実ファイルを指定してください")
    cues = parse_vtt(vtt.read_text(encoding="utf-8-sig"))
    folder = audio.parent / ".asr-466"
    rows = []
    with wave.open(str(audio), "rb") as src:
        if src.getparams()[:3] != (1, 2, RATE):
            raise ValueError("16 kHz 16 bit モノラル WAV を指定してください")
        spans = list(intervals(cues, src.getnframes()))
        if not spans or "".join(r for _, _, r in spans) != "".join(r for _, _, r in cues):
            raise ValueError("音声と字幕の範囲が合いません")
        folder.mkdir(mode=0o700)
        for i, (start, end, ref) in enumerate(spans):
            name = f"{i:04}.wav"
            src.setpos(start)
            with wave.open(str(folder / name), "wb") as out:
                out.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
                out.writeframes(src.readframes(end - start))
            rows.append(dict(id=i, file=name, ref=ref, start=start / RATE, end=end / RATE, group="meeting"))
    (folder / "samples.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("audio", type=Path)
    parser.add_argument("vtt", type=Path)
    args = parser.parse_args()
    prepare(args.audio, args.vtt)
