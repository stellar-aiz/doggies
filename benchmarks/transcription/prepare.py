"""公開音声を公式のテスト標本と照合し、同じ100件を選ぶ。"""

import argparse
import csv
import hashlib
import io
import json
import tarfile
import zipfile
from pathlib import Path

import soundfile as sf
import soxr


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def fleurs(root, selected):
    source = root / "fleurs"
    with (source / "test.tsv").open(encoding="utf-8") as f:
        refs = {Path(r[1]).stem: r[3] for r in csv.reader(f, delimiter="\t", quoting=csv.QUOTE_NONE)}
    with tarfile.open(source / "audio/test.tar.gz", "r|gz") as archive:
        for member in archive:
            uid = Path(member.name).stem
            if member.isfile() and member.name.endswith(".wav") and uid in selected:
                yield uid, refs[uid], archive.extractfile(member).read()


def jvnv(root, selected):
    with zipfile.ZipFile(root / "jvnv.zip") as archive:
        refs = {}
        for row in archive.read("jvnv_v1/transcription.csv").decode().splitlines():
            if row.strip():
                key, _, text = row.split("|")
                refs[key] = text.strip()
        for uid in selected:
            who, key = uid.split("_", 1)
            emotion, session, _ = key.split("_")
            yield uid, refs[key], archive.read(f"jvnv_v1/{who}/{emotion}/{session}/{uid}.wav")


def prepare(root, group, out):
    manifest = root / "data" / group / "samples.jsonl"
    samples = [json.loads(line) for line in manifest.read_text(encoding="utf-8").splitlines()]
    chosen = {s["id"]: s for s in sorted(samples, key=lambda s: digest("466/" + s["id"]))[:100]}
    out.mkdir(exist_ok=False)
    rows = {}
    for uid, ref, data in {"fleurs": fleurs, "jvnv": jvnv}[group](root, chosen):
        sample = chosen[uid]
        if digest(ref) != sample["upstream_sha256"] or uid in rows:
            raise ValueError(uid)
        for start, end, replacement in reversed(sample.get("patch") or []):
            ref = ref[:start] + replacement + ref[end:]
        if digest(ref) != sample["text_sha256"]:
            raise ValueError(uid)
        audio, rate = sf.read(io.BytesIO(data))
        if audio.ndim != 1:
            raise ValueError(uid)
        if rate != 16000:
            audio = soxr.resample(audio, rate, 16000)
        name = uid + ".wav"
        sf.write(out / name, audio, 16000, subtype="PCM_16")
        rows[uid] = dict(id=uid, file=name, ref=ref, group=group)
    if len(rows) != 100:
        raise ValueError("100件揃いません")
    (out / "samples.json").write_text(
        json.dumps([rows[k] for k in chosen], ensure_ascii=False, indent=2), encoding="utf-8"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("group", choices=["fleurs", "jvnv"])
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    prepare(Path.cwd(), args.group, args.out)
