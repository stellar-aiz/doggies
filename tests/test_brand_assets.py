"""管理下の画像に「未使用」と「参照切れ」が無いことを固定する（#2282）。

ロゴと犬アイコンは一時 5 系統に散らばり、未使用・偽の透過版・存在しないパスへの参照が
誰にも気付かれずに溜まった。原本は ``assets/brand/``（README に派生先の表）で、利用箇所には
派生させた実体だけを置く。この取り決めはコメントでは守れないので、ここで機械的に照合する。

- 未使用: 画像のファイル名が Markdown 以外の管理下テキストのどこにも出てこない。
  Markdown を外すのは、README や経緯の文書に名前が残っているだけで「使用中」になるのを防ぐため
- 参照切れ: desktop の配信パス・Tauri のアイコン・会議 Bot のアバターが実在しない
"""

from __future__ import annotations

import json
import re
import struct
import subprocess
from hashlib import sha256
from io import BytesIO
from pathlib import Path

import pytest
from PIL import IcnsImagePlugin, IcoImagePlugin, Image

from doggies.commands.shepherd import browser

REPO_ROOT = Path(__file__).resolve().parents[1]
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico", ".icns"}

# 製品に同梱しない音声認識の検証記録。Markdown の参照と画像の読み込みを別途検査する。
ASR_EVIDENCE = {
    "20261225_asr_defaults.md": ("20261225_asr_consent.png",),
    "20261225_asr_models.md": ("20261225_asr_preview.png", "20261225_asr_selected.png", "20261225_asr_delete.png"),
}

# 参照がコード上に現れないが使っているもの。足すときは理由を書く
ALLOWED_UNREFERENCED = {
    *(f"docs/history/{name}" for names in ASR_EVIDENCE.values() for name in names),
    # 原本。README の表から派生先を辿る（shepherd.png だけは browser.py が直接読む）
    "assets/brand/doggies.png",
    "assets/brand/shepherd.png",
    "assets/brand/husky.png",
    "assets/brand/doberman.png",
    # `tauri icon` で icons/ を作り直すときの元画像
    "desktop/src-tauri/app-icon.png",
    # Consulting Slides の作例のラフ画像（rough.py render が S{No}.jpg として書き出す。#2890）
    *(f"core/skills/husky/basic/consulting-slides/sample/rough/S{no}.jpg" for no in range(2, 8)),
}

DESKTOP_PUBLIC_PATH = re.compile(r"[\"'`](/[A-Za-z0-9_./@-]+\.(?:png|jpe?g|gif|webp|svg|ico))[\"'`]")
TAURI_ICON_PATH = re.compile(r"\"(icons/[^\"]+)\"")


def _tracked_files() -> list[str]:
    out = subprocess.run(["git", "ls-files", "-z"], cwd=REPO_ROOT, check=True, capture_output=True, text=True).stdout
    # 作業ツリーで削除済みのものは除く（git rm 前の手元実行でも誤検出しない）
    return [p for p in out.split("\0") if p and (REPO_ROOT / p).is_file()]


def _is_image(path: str) -> bool:
    return Path(path).suffix.lower() in IMAGE_EXTS


def _reference_text(files: list[str]) -> str:
    self_path = Path(__file__).resolve().relative_to(REPO_ROOT).as_posix()
    chunks = []
    for path in files:
        if _is_image(path) or path.endswith(".md") or path == self_path:
            continue
        try:
            chunks.append((REPO_ROOT / path).read_text(encoding="utf-8"))
        except (UnicodeDecodeError, OSError):
            continue  # バイナリ（フォント・ロックファイル以外の生成物など）は参照元になり得ない
    return "\n".join(chunks)


def test_every_tracked_image_is_referenced() -> None:
    files = _tracked_files()
    text = _reference_text(files)
    unreferenced = [p for p in files if _is_image(p) and p not in ALLOWED_UNREFERENCED and Path(p).name not in text]
    assert not unreferenced, (
        "どこからも参照されていない画像がある。不要なら削除し、ツールが暗黙に読むものなら "
        f"ALLOWED_UNREFERENCED に理由付きで足す: {unreferenced}"
    )


def test_asr_evidence_is_linked_and_readable() -> None:
    for filename, screenshots in ASR_EVIDENCE.items():
        report = REPO_ROOT / "docs/history" / filename
        text = report.read_text(encoding="utf-8")
        for name in screenshots:
            assert f"]({name})" in text
            with Image.open(report.with_name(name)) as image:
                image.verify()


def test_desktop_public_paths_exist() -> None:
    public = REPO_ROOT / "desktop" / "public"
    missing = []
    for src in sorted((REPO_ROOT / "desktop" / "src").rglob("*.ts*")):
        if ".test." in src.name:
            continue
        for match in DESKTOP_PUBLIC_PATH.finditer(src.read_text(encoding="utf-8")):
            if not (public / match.group(1).lstrip("/")).is_file():
                missing.append(f"{src.relative_to(REPO_ROOT)}: {match.group(1)}")
    assert not missing, f"desktop/public に実在しない画像を参照している: {missing}"


def test_all_dog_brand_sources_and_desktop_avatars_exist() -> None:
    """3犬の正本とDesktop派生を、参照文字列だけでなく集合として固定する。"""
    dogs = ("shepherd", "husky", "doberman")
    missing = [
        path
        for dog in dogs
        for path in (
            f"assets/brand/{dog}.png",
            f"desktop/public/avatars/{dog}_logo.png",
        )
        if not (REPO_ROOT / path).is_file()
    ]
    assert not missing, f"犬ブランド画像の正本またはDesktop派生が無い: {missing}"


def test_husky_brand_source_matches_approved_image() -> None:
    """承認済みのA2原本を、別の試作や再生成画像へ取り違えない（#3332）。"""
    path = REPO_ROOT / "assets/brand/husky.png"
    assert sha256(path.read_bytes()).hexdigest() == "c40d632a8dd8ec1e2363f79be6b2f6ac3d8319629f6fec546cd922ff5d44919c"
    with Image.open(path) as image:
        assert image.format == "PNG"
        assert image.size == (1254, 1254)
        assert image.mode == "RGBA"
        assert image.getchannel("A").getextrema() == (0, 255)


def test_dog_brand_sources_keep_white_coat_opaque_on_transparent_background() -> None:
    """背景除去で白い毛まで透明化した #1211 の回帰を防ぐ。"""
    for dog in ("shepherd", "husky", "doberman"):
        image = Image.open(REPO_ROOT / f"assets/brand/{dog}.png").convert("RGBA")
        pixels = image.tobytes()
        opaque_white = sum(
            1
            for offset in range(0, len(pixels), 4)
            if min(pixels[offset : offset + 3]) >= 220 and pixels[offset + 3] >= 240
        )

        assert pixels[3] == 0, f"{dog}: 外側の背景が透明ではない"
        assert opaque_white / (len(pixels) / 4) >= 0.01, f"{dog}: 白い毛が背景と一緒に透明化されている"


def test_tauri_bundle_icons_exist() -> None:
    tauri_dir = REPO_ROOT / "desktop" / "src-tauri"
    icons = TAURI_ICON_PATH.findall((tauri_dir / "tauri.conf.json5").read_text(encoding="utf-8"))
    assert icons, "tauri.conf.json5 に bundle.icon が見つからない"
    missing = [i for i in icons if not (tauri_dir / i).is_file()]
    assert not missing, f"tauri.conf.json5 の bundle.icon が実在しない: {missing}"


def test_shepherd_default_avatar_exists() -> None:
    assert browser._DEFAULT_AVATAR.is_file(), f"会議 Bot のアバターが実在しない: {browser._DEFAULT_AVATAR}"


def test_macos_native_icon_is_unmasked_and_mac_only() -> None:
    """新版 OS の二重タイルと、Windows への設定漏れを防ぐ（#1078）。"""
    tauri_dir = REPO_ROOT / "desktop/src-tauri"
    config = json.loads((tauri_dir / "tauri.macos.conf.json").read_text(encoding="utf-8"))
    assert "target/macos-icon/Assets.car" in config["bundle"]["icon"]
    assert config["build"]["beforeBundleCommand"] == "python3 ../scripts/build-macos-icon.py"
    assert "Icon.icon" not in (tauri_dir / "tauri.conf.json5").read_text(encoding="utf-8")
    icon = tauri_dir / "icons/Icon.icon"
    spec = json.loads((icon / "icon.json").read_text(encoding="utf-8"))
    for group in spec["groups"]:
        for layer in group["layers"]:
            im = Image.open(icon / "Assets" / layer["image-name"]).convert("RGBA")
            assert im.size == (1024, 1024)
            assert im.getchannel("A").getextrema() == (255, 255)
            assert layer["glass"] is False
    dev = Image.open(tauri_dir / "icons-dev/artwork.png").convert("RGBA")
    assert dev.size == (1024, 1024)
    assert dev.getchannel("A").getextrema() == (255, 255)
    workflow = (REPO_ROOT / ".github/workflows/desktop-release.yml").read_text(encoding="utf-8")
    assert "cp -f icons-dev/artwork.png icons/Icon.icon/Assets/artwork.png" in workflow


def test_macos_legacy_icns_has_margin_at_every_resolution() -> None:
    """Tauri の dev 直接設定は OS の自動縮小を通らない（#1078）。"""
    for folder in ("icons", "icons-dev", "icons-local"):
        path = REPO_ROOT / "desktop/src-tauri" / folder / "icon.icns"
        for width, height, scale in Image.open(path).info["sizes"]:
            im = Image.open(path)
            assert isinstance(im, IcnsImagePlugin.IcnsImageFile)
            im.size = (width, height)
            im.load(scale=scale)
            alpha = im.convert("RGBA").getchannel("A")
            # 微小なリサンプリングのhaloを除き、見かけの幅を各表現で確認する。
            row = alpha.point([255 if a >= 128 else 0 for a in range(256)]).crop(
                (0, im.height // 2, im.width, im.height // 2 + 1)
            )
            bounds = row.getbbox()
            assert bounds is not None
            assert abs((bounds[2] - bounds[0]) - im.width * 824 / 1024) <= 2
            assert alpha.getpixel((0, im.height // 2)) in range(128)
            assert abs(bounds[0] - (im.width - bounds[2])) <= 1


@pytest.mark.parametrize("folder", ["icons", "icons-dev", "icons-local"])
def test_windows_icon_first_entry_is_high_resolution(folder: str) -> None:
    """Tauri decodes only the first ICO entry, not Pillow's preferred image (#2833)."""
    data = (REPO_ROOT / "desktop/src-tauri" / folder / "icon.ico").read_bytes()
    reserved, kind, count = struct.unpack_from("<HHH", data)
    assert (reserved, kind, count) == (0, 1, 7)
    sizes = set()
    for index in range(count):
        width, height, _, _, _, _, length, offset = struct.unpack_from("<BBBBHHII", data, 6 + index * 16)
        size = (width or 256, height or 256)
        if index == 0:
            assert size == (256, 256), "Windows receives the first ICO entry as its runtime icon"
        assert offset >= 6 + count * 16
        assert offset + length <= len(data)
        with Image.open(BytesIO(data[offset : offset + length])) as image:
            image.load()
            assert image.size == size
            assert image.mode == "RGBA"
        sizes.add(size)
    assert sizes == {(px, px) for px in (16, 24, 32, 48, 64, 128, 256)}


def test_local_dev_icon_is_blue_and_not_used_in_distribution() -> None:
    tauri = REPO_ROOT / "desktop/src-tauri"
    local = json.loads((tauri / "tauri.local-dev.conf.json").read_text(encoding="utf-8"))
    for path in local["bundle"]["icon"]:
        assert (tauri / path).is_file()
    ico = Image.open(tauri / "icons-local/icon.ico")
    assert isinstance(ico, IcoImagePlugin.IcoImageFile)
    assert {(16, 16), (32, 32), (256, 256)} <= ico.ico.sizes()
    local_image = ico.ico.getimage((256, 256)).convert("RGBA")
    blue = local_image.getpixel((20, 230))
    assert isinstance(blue, tuple)
    assert blue[2] > blue[0] * 2 and blue[2] > blue[1]
    orange = Image.open(tauri / "icons-dev/128x128@2x.png").convert("RGBA").getpixel((20, 230))
    assert isinstance(orange, tuple)
    assert orange[0] > orange[2] * 2
    for config in ("tauri.conf.json5", "tauri.macos.conf.json"):
        assert "icons-local/" not in (tauri / config).read_text(encoding="utf-8")
