#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""学びの共有版に載せる図の候補を、作業フォルダで画像にして処理する（#3377）。

図はプロジェクト内の PPTX のスライドから作る。画像化は doggies が Husky の会話の PATH に置く
``rhodopsin``（consulting-slides の画像化と同じ経路）と、doggies 同梱の日本語フォントで行う。
作るのはどれも版フォルダ ``v{n}/figures/`` の中だけで、共有先には何も置かない（置くのは publish.py）。

- ``render``  スライド 1 枚を ``figures/{id}.original.png``（rhodopsin の出力を画素だけの PNG に書き直したもの）にし、
              掲載候補の ``figures/{id}.png`` を同じ中身で作る。既存の ID は使い直さない
- ``mask``    ``{id}.original.png`` の指定した矩形を塗りつぶして ``figures/{id}.png`` を作り直す
              （社名・ロゴ・機密数値を隠す。矩形を指定しなければ元画像に戻す）

どちらも作った画像の sha256 を出す。担当者がその画像を見て掲載を認めたら、その値を
``figures.toml`` に書く（publish.py はその値と一致するバイト列だけを共有する）。

使い方:
    doggies tool exec --python figures.py render --version-dir <v{n}> --id F-001 --pptx <project 内の .pptx> --slide 3
    doggies tool exec --python figures.py mask --version-dir <v{n}> --id F-001 --box 40,30,380,90 [--box ...]
"""

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True

FIGURE_ID = re.compile(r"F-\d{3}")
FIGURES = "figures"
WIDTH = 1600
RENDER_TIMEOUT_SEC = 600
MASK_FILL = (191, 191, 191)


class Stop(Exception):
    """理由（機械が読む語）と説明を持って止まる。"""

    def __init__(self, reason, message):
        super().__init__(message)
        self.reason = reason


def write_atomic(path, data):
    """途中で切れた画像を残さないよう、隣に書いてから置き換える。"""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def find_rhodopsin():
    """Husky の会話が PATH に置く rhodopsin（consulting-slides の画像化と同じ名前）。動かなければ描画が止める。"""
    binary = shutil.which("rhodopsin")
    if not binary:
        raise Stop("rhodopsin_unavailable", "PATH に rhodopsin が無い（`doggies doctor husky` の rhodopsin_hint を見る）")
    return binary


def canonical_png(data):
    """画素だけを PNG に書き直す（描画器が付けたメタデータを共有先に持ち出さない）。"""
    from PIL import Image

    with Image.open(io.BytesIO(data), formats=["PNG"]) as image:
        rgb = image.convert("RGB")
    buffer = io.BytesIO()
    rgb.save(buffer, format="PNG")
    return buffer.getvalue()


def bundled_fonts():
    """doggies 同梱の Noto Sans JP（rhodopsin の描画プローブと同じフォント）。"""
    try:
        from doggies.assets import husky_pdf_fonts_dir
    except ImportError as exc:  # doggies のインタプリタ（tool exec --python）で動かしていない
        raise Stop("font_missing", "doggies 同梱のフォントが見つからない（doggies tool exec --python で実行する）") from exc
    fonts = sorted(husky_pdf_fonts_dir().glob("NotoSansJP-*.ttf"))
    if not fonts:
        raise Stop("font_missing", "doggies 同梱の日本語フォントが無い")
    return fonts


def render_slide(binary, pptx, slide):
    """スライドを rhodopsin で描き、(PNG のバイト列, 描けなかった物) を返す（資料は変えない）。

    rhodopsin はグラフなどを描けない。描けなかった物は manifest の diagnostics から拾って担当者に示す
    （担当者は画像の実物を見て判断するが、欠けている理由も添える）。
    """
    # stellar:debt(perf) rhodopsin にスライド指定が無く、候補ごとに資料全体を描く。upgrade: 1 回の描画で複数の候補を切り出す
    with tempfile.TemporaryDirectory(prefix="pk-figure-") as work:
        out = Path(work) / "out"  # rhodopsin は既存の出力先に書かない
        cmd = [binary, str(pptx), "--out", str(out), "--width", str(WIDTH), "--include-hidden",
               "--font-fallback", "--no-system-fonts"]
        for font in bundled_fonts():
            cmd += ["--font-file", str(font)]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                  timeout=RENDER_TIMEOUT_SEC, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise Stop("render_failed", f"rhodopsin が終わらない・起動できない: {type(exc).__name__}") from exc
        manifest = out / "manifest.json"
        if proc.returncode != 0 or not manifest.is_file():
            raise Stop("render_failed", f"rhodopsin が失敗した: {(proc.stderr or proc.stdout).strip()[:600]}")
        slides = json.loads(manifest.read_text(encoding="utf-8")).get("slides", [])
        entry = next((s for s in slides if s.get("slide") == slide), None)
        if entry is None:
            raise Stop("slide_missing", f"スライド {slide} が無い（この資料は {len(slides)} 枚）")
        not_drawn = sorted({d.get("message", "") for d in entry.get("diagnostics", []) if d.get("code") == "omitted"})
        return canonical_png((out / entry["image"]).read_bytes()), not_drawn


def project_pptx(project, raw):
    path = (project / raw).resolve()
    if not path.is_relative_to(project):
        raise Stop("input", "PPTX が project の外を指している")
    if path.suffix.lower() != ".pptx" or not path.is_file():
        raise Stop("input", "project 内の .pptx を指定する")
    return path


def cmd_render(project, figures, fid, args):
    pptx = project_pptx(project, args.pptx)
    original = figures / f"{fid}.original.png"
    if original.exists():
        raise Stop("id_taken", f"{fid} は使用済み。新しい ID で作る（作り直しも新しい ID）")
    data, not_drawn = render_slide(find_rhodopsin(), pptx, args.slide)
    figures.mkdir(parents=True, exist_ok=True)
    try:
        with open(original, "xb") as handle:
            handle.write(data)
    except FileExistsError as exc:
        raise Stop("id_taken", f"{fid} は使用済み") from exc
    write_atomic(figures / f"{fid}.png", data)
    return data, {"not_drawn": not_drawn}


def parse_box(text):
    try:
        box = tuple(int(v) for v in text.split(","))
    except ValueError:
        box = ()
    if len(box) != 4:
        raise Stop("input", f"--box は x0,y0,x1,y1 の整数（ピクセル）: {text}")
    return box


def cmd_mask(project, figures, fid, args):
    from PIL import Image, ImageDraw

    original = figures / f"{fid}.original.png"
    if not original.is_file():
        raise Stop("input", f"{fid} の元画像が無い（先に render する）")
    with Image.open(original, formats=["PNG"]) as source:
        image = source.convert("RGB")
    draw = ImageDraw.Draw(image)
    for raw in args.box:
        x0, y0, x1, y1 = parse_box(raw)
        if not (0 <= x0 < x1 <= image.width and 0 <= y0 < y1 <= image.height):
            raise Stop("input", f"--box {raw} が画像（{image.width}x{image.height}）の外か空")
        draw.rectangle((x0, y0, x1 - 1, y1 - 1), fill=MASK_FILL)
    if args.box:
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        data = buffer.getvalue()
    else:
        data = original.read_bytes()  # 矩形なし = 元画像に戻す
    write_atomic(figures / f"{fid}.png", data)
    return data, {"masked_boxes": len(args.box)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("render", "mask"):
        p = sub.add_parser(name)
        p.add_argument("--version-dir", required=True, type=Path)
        p.add_argument("--id", required=True)
        p.add_argument("--project", type=Path, default=Path.cwd())
        if name == "render":
            p.add_argument("--pptx", required=True)
            p.add_argument("--slide", required=True, type=int)
        else:
            p.add_argument("--box", action="append", default=[])
    args = parser.parse_args(argv)
    project = args.project.resolve()
    version_dir = (project / args.version_dir).resolve()
    try:
        if not FIGURE_ID.fullmatch(args.id):
            raise Stop("input", "--id は F-001 の形（3 桁）")
        if not version_dir.is_relative_to(project) or not version_dir.is_dir():
            raise Stop("input", "版フォルダが無いか project の外を指している")
        figures = version_dir / FIGURES
        if figures.is_symlink() or (figures.exists() and not figures.resolve().is_relative_to(version_dir)):
            raise Stop("input", "figures/ が版フォルダの外を指している")
        data, detail = (cmd_render if args.command == "render" else cmd_mask)(project, figures, args.id, args)
    except Stop as stop:
        print(json.dumps({"ok": False, "reason": stop.reason, "message": str(stop)}, ensure_ascii=False))
        return 1
    rel = (figures / f"{args.id}.png").relative_to(project).as_posix()
    result = {
        "ok": True,
        "id": args.id,
        "original": (figures / f"{args.id}.original.png").relative_to(project).as_posix(),
        "image": rel,
        "sha256": hashlib.sha256(data).hexdigest(),
        **detail,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
