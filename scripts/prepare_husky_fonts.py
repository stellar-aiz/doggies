#!/usr/bin/env python3
"""Reproduce packaged Husky fonts before shipping; never called by PDF conversion.

The manifest pins the upstream bytes, generator and both static outputs. Only the
400/700 instances are generated; no glyph subsetting, symbol merging or runtime
network access is introduced. Reproduction into a temporary directory is the check.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "src/doggies/fonts/husky"


def prepare(destination: Path, source: Path | None = None) -> None:
    import fontTools
    from fontTools.ttLib import TTFont
    from fontTools.varLib.instancer import instantiateVariableFont

    manifest = json.loads((ASSETS / "manifest.json").read_text())
    if fontTools.__version__ != manifest["generator_version"]:
        raise ValueError("font_generator_version_mismatch")
    if source is None:
        with urllib.request.urlopen(manifest["source"]["url"], timeout=30) as response:
            data = response.read(20_000_001)
    else:
        data = source.read_bytes()
    if hashlib.sha256(data).hexdigest() != manifest["source"]["sha256"]:
        raise ValueError("font_source_checksum_mismatch")
    import io

    destination.mkdir(parents=True, exist_ok=True)
    for entry in manifest["fonts"].values():
        font = TTFont(io.BytesIO(data), recalcTimestamp=False)
        font = instantiateVariableFont(font, {"wght": entry["weight"]}, inplace=True, updateFontNames=True)
        font.recalcTimestamp = False
        output = io.BytesIO()
        font.save(output)
        generated = output.getvalue()
        if hashlib.sha256(generated).hexdigest() != entry["sha256"]:
            raise ValueError("font_output_checksum_mismatch")
        (destination / entry["file"]).write_bytes(generated)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--source", type=Path, help="Already downloaded pinned upstream TTF (offline reproduction)")
    args = parser.parse_args()
    prepare(args.destination, args.source)
