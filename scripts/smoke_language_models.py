"""#519 配布時の動作確認。公開標本の WAV だけを指定し、音声・本文・パスを出力しない。"""

import argparse
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from doggies.services import file_transcription as ft


async def check(ja: Path, en: Path) -> bool:
    """受け入れ試験では、一時フォルダ内の短い公開標本だけを使う。"""
    results = []
    for lang, path, expected in (("ja", ja, "haas-ja-v1.5-int8"), ("en", en, "parakeet-tdt-0.6b-v2-int8")):
        plan = ft.plan(lang)
        ready = plan.chosen is not None and plan.model == expected
        chars = 0
        if ready:
            with TemporaryDirectory() as temp:
                audio = Path(temp) / "sample.wav"
                audio.write_bytes(path.read_bytes())
                run = await ft.run_file(audio, lang, recognizers=plan.candidates)
                chars = len(run.text or "")
        results.append({"language": lang, "model": plan.model, "ready": ready, "chars": chars})
    print(json.dumps(results))
    return all(row["ready"] and row["chars"] for row in results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ja", type=Path, required=True)
    parser.add_argument("--en", type=Path, required=True)
    args = parser.parse_args()
    raise SystemExit(0 if asyncio.run(check(args.ja, args.en)) else 1)
