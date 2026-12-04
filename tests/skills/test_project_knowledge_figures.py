"""project-knowledge 同梱の figures.py の回帰テスト（#3377）。

図の候補は、Husky の会話が PATH に置く ``rhodopsin`` で作業フォルダにだけ画像化すること、元画像をそのまま
残して掲載候補を作ること、塗りつぶしは元画像から作り直すこと、出す sha256 が掲載候補の実バイト列と
一致すること、rhodopsin が無ければ理由を付けて止まることを固定する。スクリプトは本番と同じ経路
（subprocess）で叩く。rhodopsin の実体があれば、本物の描画でも 1 枚通す。
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[2]
FIGURES = REPO_ROOT / "core" / "skills" / "husky" / "basic" / "project-knowledge" / "scripts" / "figures.py"
VERSION = "3_Work/20261120_1500_案件の学び/v1"
DECK = "3_Work/20261101_1000_報告書/v1/outputs/報告.pptx"

FAKE_RHODOPSIN = r"""
import json, sys
from pathlib import Path
from PIL import Image
args = sys.argv[1:]
if args == ["--version"]:
    print("rhodopsin 0.0.0-fake")
    sys.exit(0)
Path(__file__).with_name("argv.json").write_text(json.dumps(args), encoding="utf-8")
out = Path(args[args.index("--out") + 1])
out.mkdir()
slides = []
for n, color in ((1, (255, 255, 255)), (2, (20, 120, 200))):
    Image.new("RGB", (160, 90), color).save(out / f"slide-{n}.png")
    diagnostics = [{"code": "omitted", "message": "graphicFrame"}] if n == 2 else []
    slides.append({"slide": n, "image": f"slide-{n}.png", "diagnostics": diagnostics})
(out / "manifest.json").write_text(json.dumps({"slides": slides}), encoding="utf-8")
"""


@pytest.fixture
def fake_bin(tmp_path: Path) -> Path:
    """PATH に置く偽の rhodopsin（Husky の会話では office の shim が同じ名前で PATH に入る）。"""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "fake_rhodopsin.py").write_text(FAKE_RHODOPSIN, encoding="utf-8")
    if os.name == "nt":
        (bin_dir / "rhodopsin.cmd").write_text(f'@"{sys.executable}" "%~dp0fake_rhodopsin.py" %*\r\n', encoding="utf-8")
    else:
        launcher = bin_dir / "rhodopsin"
        launcher.write_text(f'#!/bin/sh\nexec "{sys.executable}" "${{0%/*}}/fake_rhodopsin.py" "$@"\n')
        launcher.chmod(0o755)
    return bin_dir


def make_project(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    (project / VERSION).mkdir(parents=True)
    deck = project / DECK
    deck.parent.mkdir(parents=True)
    deck.write_bytes(b"PK fake pptx")
    return project


def run(project: Path, path_dirs: list[Path], *args: str) -> tuple[int, dict]:
    env = os.environ | {
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONIOENCODING": "utf-8",
        "PATH": os.pathsep.join([*map(str, path_dirs), str(Path(sys.executable).parent)]),
    }
    proc = subprocess.run(
        [sys.executable, str(FIGURES), args[0], "--version-dir", VERSION, *args[1:]],
        cwd=project,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=False,
    )
    assert proc.stdout, proc.stderr
    return proc.returncode, json.loads(proc.stdout)


def figure(project: Path, name: str) -> Path:
    return project / VERSION / "figures" / name


def test_render_keeps_the_original_and_reports_the_candidate_hash(tmp_path, fake_bin):
    """AC-1: 選んだスライドが作業フォルダで画像になり、元画像と掲載候補が同じバイト列で残る。"""
    project = make_project(tmp_path)
    code, result = run(project, [fake_bin], "render", "--id", "F-001", "--pptx", DECK, "--slide", "2")
    assert code == 0, result
    original = figure(project, "F-001.original.png").read_bytes()
    candidate = figure(project, "F-001.png").read_bytes()
    assert original == candidate
    assert Image.open(io.BytesIO(candidate)).getpixel((0, 0)) == (20, 120, 200)  # 2 枚目
    assert result["sha256"] == hashlib.sha256(candidate).hexdigest()
    assert result["image"] == f"{VERSION}/figures/F-001.png"
    assert result["not_drawn"] == ["graphicFrame"]  # 描けなかった物（グラフなど）を担当者に示す
    # 同梱の日本語フォントだけで描く（システムフォントに頼らない）
    argv = json.loads((fake_bin / "argv.json").read_text(encoding="utf-8"))
    assert "--no-system-fonts" in argv and "--font-fallback" in argv
    fonts = [argv[i + 1] for i, a in enumerate(argv) if a == "--font-file"]
    assert fonts and all(Path(f).name.startswith("NotoSansJP-") for f in fonts)
    # 共有先には何も置かない
    assert not (project / "9_FinalOutput").exists()


def test_render_does_not_reuse_an_id(tmp_path, fake_bin):
    project = make_project(tmp_path)
    assert run(project, [fake_bin], "render", "--id", "F-001", "--pptx", DECK, "--slide", "1")[0] == 0
    before = figure(project, "F-001.original.png").read_bytes()
    code, result = run(project, [fake_bin], "render", "--id", "F-001", "--pptx", DECK, "--slide", "2")
    assert code == 1 and result["reason"] == "id_taken"
    assert figure(project, "F-001.original.png").read_bytes() == before


def test_missing_slide_and_outside_pptx_stop(tmp_path, fake_bin):
    project = make_project(tmp_path)
    code, result = run(project, [fake_bin], "render", "--id", "F-001", "--pptx", DECK, "--slide", "9")
    assert code == 1 and result["reason"] == "slide_missing"
    assert not figure(project, "F-001.original.png").exists()
    outside = tmp_path / "other.pptx"
    outside.write_bytes(b"PK")
    code, result = run(project, [fake_bin], "render", "--id", "F-002", "--pptx", str(outside), "--slide", "1")
    assert code == 1 and result["reason"] == "input"


def test_without_rhodopsin_on_path_it_stops_with_a_reason(tmp_path):
    project = make_project(tmp_path)
    code, result = run(project, [], "render", "--id", "F-001", "--pptx", DECK, "--slide", "1")
    assert code == 1 and result["reason"] == "rhodopsin_unavailable"


def test_mask_rebuilds_the_candidate_from_the_original(tmp_path, fake_bin):
    """AC-2: 処理後の実画像が掲載候補になり、元画像は変えない。矩形なしなら元画像に戻る。"""
    project = make_project(tmp_path)
    run(project, [fake_bin], "render", "--id", "F-001", "--pptx", DECK, "--slide", "2")
    original = figure(project, "F-001.original.png").read_bytes()
    code, result = run(project, [fake_bin], "mask", "--id", "F-001", "--box", "0,0,40,20")
    assert code == 0, result
    masked = figure(project, "F-001.png").read_bytes()
    assert result["sha256"] == hashlib.sha256(masked).hexdigest() and result["masked_boxes"] == 1
    image = Image.open(io.BytesIO(masked))
    assert image.getpixel((10, 10)) == (191, 191, 191)
    assert image.getpixel((100, 60)) == (20, 120, 200)
    # 2 回目は 1 回目に重ねず、元画像から作り直す
    run(project, [fake_bin], "mask", "--id", "F-001", "--box", "100,50,160,90")
    again = Image.open(figure(project, "F-001.png"))
    assert again.getpixel((10, 10)) == (20, 120, 200)
    assert figure(project, "F-001.original.png").read_bytes() == original
    code, result = run(project, [fake_bin], "mask", "--id", "F-001")
    assert code == 0 and figure(project, "F-001.png").read_bytes() == original
    assert result["sha256"] == hashlib.sha256(original).hexdigest()


@pytest.mark.parametrize("box", ["0,0,999,20", "10,10,10,20", "a,b,c,d", "1,2,3"])
def test_mask_rejects_boxes_outside_the_image(tmp_path, fake_bin, box):
    project = make_project(tmp_path)
    run(project, [fake_bin], "render", "--id", "F-001", "--pptx", DECK, "--slide", "2")
    before = figure(project, "F-001.png").read_bytes()
    code, result = run(project, [fake_bin], "mask", "--id", "F-001", "--box", box)
    assert code == 1 and result["reason"] == "input"
    assert figure(project, "F-001.png").read_bytes() == before


def test_bad_id_is_rejected(tmp_path, fake_bin):
    project = make_project(tmp_path)
    code, result = run(project, [fake_bin], "render", "--id", "../x", "--pptx", DECK, "--slide", "1")
    assert code == 1 and result["reason"] == "input"


def _real_rhodopsin() -> Path | None:
    from doggies.services.husky_rhodopsin import rhodopsin_binary_path

    return rhodopsin_binary_path()


@pytest.mark.skipif(_real_rhodopsin() is None, reason="rhodopsin の実体が無い（make rhodopsin 未実行）")
def test_real_rhodopsin_renders_a_japanese_slide(tmp_path):
    """同梱の rhodopsin と同梱フォントだけで、日本語のスライドが PNG になる。"""
    from pptx import Presentation
    from pptx.util import Inches, Pt

    project = make_project(tmp_path)
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    run_ = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(8), Inches(2)).text_frame.paragraphs[0].add_run()
    run_.text = "週次の確認の場 ABC 123"
    run_.font.size = Pt(28)
    prs.save(str(project / DECK))
    bin_dir = tmp_path / "real-bin"
    bin_dir.mkdir()
    binary = _real_rhodopsin()
    assert binary is not None
    shutil.copy2(binary, bin_dir / binary.name)
    code, result = run(project, [bin_dir], "render", "--id", "F-001", "--pptx", DECK, "--slide", "1")
    assert code == 0, result
    data = figure(project, "F-001.png").read_bytes()
    assert data.startswith(b"\x89PNG\r\n\x1a\n")
    assert Image.open(io.BytesIO(data)).width == 1600
