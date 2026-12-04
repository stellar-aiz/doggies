# ブランド画像の原本

doggies ロゴと犬アイコンの原本。1 キャラ 1 枚、1254×1254 の透過 PNG。利用箇所にはここから派生させた実体を置き、原本を直接参照するのは会議 Bot のアバターだけ（#2282）。

| 原本 | 派生先 | 加工 |
|---|---|---|
| `doggies.png` | `desktop/public/avatars/doggies_logo.png` | 256×256 に縮小 |
| | `mobile/ios/Doggies/Assets.xcassets/Splash.imageset/` | iOS の launch screen。200pt 表示の @1x / @2x / @3x（200 / 400 / 600px）に縮小（#2349） |
| `shepherd.png` | `desktop/src-tauri/app-icon.png` → `desktop/src-tauri/icons/` | 角丸（squircle）の白地に配置し、下記の一括手順で各サイズへ（#2522） |
| | `desktop/src-tauri/icons/Icon.icon/` | macOS 26+ のアプリ版。角丸を含まない不透明な artwork をシステムがマスクする（#1078） |
| | `desktop/src-tauri/icons/icon.icns` | 開発版・旧 macOS のフォールバック。1024px 中央に 824px の角丸タイル（#1078） |
| | `desktop/src-tauri/icons-dev/` | DEV バッジ付き。dev タグ配布時に ICNS/PNG/ICO と新形式の artwork を同時に差し替える |
| | `src/doggies/commands/shepherd/browser.py` の `_DEFAULT_AVATAR` | 加工なし（実行時に Pillow で白背景に合成して fake camera へ流す。#2171） |
| | `desktop/public/avatars/shepherd_logo.png` | 256×256 に縮小 |
| `husky.png` | `desktop/public/avatars/husky_logo.png` | 256×256 に縮小 |
| `doberman.png` | `desktop/public/avatars/doberman_logo.png` | 256×256 に縮小 |

HuskyはA2案を採用し、目の白抜きを小さな角張った形に、左の顎下の青いくさびを細くした（#3332）。
承認済み1254×1254透過PNGを原本とし、画面用の縮小版（`husky_logo.png`）を派生させる。

Slack のカスタム絵文字 `:shepherd:`（#725）はワークスペースに登録済み。`:husky:` は未登録（#3335）。素材は git で管理しない。

## 白い毛のデザイン（#3252）

Shepherd・Doberman の白い毛は純白とし、面ごとのグレーの陰影を付けない。Husky は #3332 の A2 原本で、この処理の対象ではない。
紺色・黒の配色、輪郭、目鼻、原本の寸法と alpha は維持する。
縮小・回転による境界のアンチエイリアスは陰影に含めない。
256px の承認済み試作を拡大せず、1254px の原本に次の画素条件を適用した。

- alpha > 0、RGB の最小値 >= 180、RGB の最大値と最小値の差 <= 20 の画素の RGB だけを `(255, 255, 255)` にする。
- alpha は全画素で変更せず、条件外の RGB も変更しない。背景の透明画素の RGB も保持する。
- 原本の白い領域を確認してこの条件を採用した。別のデザインの画像へ自動適用しない。

原本から静止 PNG・通常/DEV/ローカル版アイコンへ反映する。
会議 Bot は Shepherd 原本を直接読むため、別の素材の置換は不要。
`doggies.png` の可視部分には白い毛の陰影がなく、文字入りロゴと iOS splash は変更不要。
透明部分に残る RGB のグレーは表示されないため、加工しない。

## 作り直し手順

アバターの縮小（リポジトリのルートで実行）:

```bash
uv run python -c "
from PIL import Image
for d in ['doggies', 'shepherd', 'husky', 'doberman']:
    im = Image.open(f'assets/brand/{d}.png').convert('RGBA')
    im.resize((256, 256), Image.LANCZOS).save(f'desktop/public/avatars/{d}_logo.png', optimize=True)
"
```

iOS の launch screen（`UILaunchScreen` は画像を原寸のポイントで中央に置くだけで縮めないので、表示サイズに合わせて縮小する）:

```bash
uv run python -c "
from PIL import Image
im = Image.open('assets/brand/doggies.png').convert('RGBA')
for s in (1, 2, 3):
    im.resize((200 * s, 200 * s), Image.LANCZOS).save(f'mobile/ios/Doggies/Assets.xcassets/Splash.imageset/splash@{s}x.png', optimize=True)
"
```

Desktop の犬画像は常に静止 PNG を使う（#3270）。画像変更時に動画像の生成は不要。

Desktop のアプリアイコン（#2522）:

原本は `shepherd.png`。通常版は原本全体を1024pxに縮小し、白地へ合成する。
DEV版は820pxに縮小して `(102, 20)` に配置し、既存の下部DEV帯（y=808以降）を維持する。
白い毛を透過処理し直さない。アプリ内のロゴとiOSの画像は引き続き `doggies.png` 由来。

次のコマンドをrepo root / macOSで実行すると、通常・DEVの全使用形式を再生成できる。
Pillowは既存の開発依存、`iconutil` はOS同梱。角丸マスクは `app-icon.png` のアルファ、
DEV帯は `icons-dev/artwork.png` から先に保持する（どちらも生成後も同じ位置・形状を保つ）。
PNG/ICOは1024pxタイルから、Mac ICNSは824pxタイルから生成する。
生成後は下記「Windows ICO のエントリー順」を必ず実行する。

```sh
uv run python - <<'PYICON'
from pathlib import Path
from PIL import Image
import subprocess
import tempfile

base = Path("desktop/src-tauri")
mask = Image.open(base / "app-icon.png").convert("RGBA").getchannel("A")
badge = Image.open(base / "icons-dev/artwork.png").convert("RGBA").crop((0, 808, 1024, 1024))
shepherd = Image.open("assets/brand/shepherd.png").convert("RGBA")
for folder, size, xy in [("icons", 1024, (0, 0)), ("icons-dev", 820, (102, 20))]:
    artwork = Image.new("RGBA", (1024, 1024), "white")
    artwork.alpha_composite(shepherd.resize((size, size), Image.Resampling.LANCZOS), xy)
    if folder == "icons-dev":
        artwork.alpha_composite(badge, (0, 808))
    out = base / folder
    artwork.save(out / ("Icon.icon/Assets/artwork.png" if folder == "icons" else "artwork.png"), optimize=True)
    tile = artwork.copy()
    tile.putalpha(mask)
    if folder == "icons":
        tile.save(base / "app-icon.png", optimize=True)
    for name, px in [("32x32.png", 32), ("128x128.png", 128), ("128x128@2x.png", 256)]:
        tile.resize((px, px), Image.Resampling.LANCZOS).save(out / name, optimize=True)
    tile.save(out / "icon.ico", sizes=[(px, px) for px in (16, 24, 32, 48, 64, 128, 256)])
    canvas = Image.new("RGBA", (1024, 1024))
    canvas.alpha_composite(tile.resize((824, 824), Image.Resampling.LANCZOS), (100, 100))
    with tempfile.TemporaryDirectory() as tmp:
        iconset = Path(tmp) / "icon.iconset"
        iconset.mkdir()
        for pt in (16, 32, 128, 256, 512):
            for scale in (1, 2):
                suffix = "@2x" if scale == 2 else ""
                canvas.resize((pt * scale, pt * scale), Image.Resampling.LANCZOS).save(
                    iconset / f"icon_{pt}x{pt}{suffix}.png"
                )
        subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(out / "icon.icns")], check=True)
PYICON
```

共通設定の `bundle.icon` に載る5ファイルと、別管理の `icons/Icon.icon/`、DEV版の6ファイルだけを更新する。
Linux・ストア・モバイル向けの未使用画像を追加しない
（`tests/test_brand_assets.py` が未使用の画像を検出して落ちる）。

### ローカル開発版の青いDEV帯

`make desktop-dev` は main checkout・worktree・Windowsのどの経路でも
`tauri.local-dev.conf.json` を明示して、`icons-local/` の青いDEV帯を使う。
通常配布は帯なし、`dev-*` タグ配布は従来のオレンジ帯。
ローカル開発用の設定は配布ビルドでは読み込まない。

`icons-local/` は `shepherd.png` から派生した `icons-dev/artwork.png` の帯だけを
青（HSV色相220度）に変えたPNG/ICO/ICNS。文字・顔・白い毛は保持する。
MacのICNSは通常版と同じ824pxタイル。Mac新形式CARは裸の開発起動には不要。
再生成は通常・DEV版の一括手順の後、repo root / macOSで次を実行する。
生成後は下記「Windows ICO のエントリー順」を必ず実行する。

```sh
uv run python - <<'PYLOCAL'
from pathlib import Path
from PIL import Image
import colorsys
import subprocess
import tempfile
base = Path('desktop/src-tauri')
tile = Image.open(base / 'icons-dev/artwork.png').convert('RGBA')
# Preserve the existing lettering and edge shading; shift only the DEV stripe hue.
for y in range(808, 1024):
    for x in range(1024):
        r, g, b, a = tile.getpixel((x, y))
        h, s, v = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
        r, g, b = colorsys.hsv_to_rgb(220 / 360, s, v)
        tile.putpixel((x, y), (round(r * 255), round(g * 255), round(b * 255), a))
tile.putalpha(Image.open(base / 'app-icon.png').convert('RGBA').getchannel('A'))
out = base / 'icons-local'
out.mkdir(exist_ok=True)
tile.resize((32, 32), Image.Resampling.LANCZOS).save(out / '32x32.png', optimize=True)
tile.save(out / 'icon.ico', sizes=[(px, px) for px in (16, 24, 32, 48, 64, 128, 256)])
canvas = Image.new('RGBA', (1024, 1024))
canvas.alpha_composite(tile.resize((824, 824), Image.Resampling.LANCZOS), (100, 100))
with tempfile.TemporaryDirectory() as tmp:
    iconset = Path(tmp) / 'icon.iconset'
    iconset.mkdir()
    for pt in (16, 32, 128, 256, 512):
        for scale in (1, 2):
            suffix = '@2x' if scale == 2 else ''
            canvas.resize((pt * scale, pt * scale), Image.Resampling.LANCZOS).save(
                iconset / f'icon_{pt}x{pt}{suffix}.png'
            )
    subprocess.run(['iconutil', '-c', 'icns', str(iconset), '-o', str(out / 'icon.icns')], check=True)
PYLOCAL
```

### Windows ICO のエントリー順（#2833）

通常・DEV・ローカルのICOを生成した後、repo rootから次を実行する。Windowsでも実行可能。
`tauri-codegen 2.6.3` はICOの先頭エントリーだけを実行時ウィンドウ用に復号する。
Pillowは保存時にサイズを昇順に並べるため、`sizes` の指定順を変えても16pxが先頭になる。
256pxを先頭へ移し、小サイズの画像と各画像へのオフセットはそのまま保持する。
画像データ・PNG・ICNSには触れない。同じ処理を繰り返しても結果は変わらない。

```sh
uv run python - <<'PYICO'
from pathlib import Path
import struct

for folder in ("icons", "icons-dev", "icons-local"):
    path = Path("desktop/src-tauri") / folder / "icon.ico"
    data = path.read_bytes()
    reserved, kind, count = struct.unpack_from("<HHH", data)
    assert (reserved, kind) == (0, 1)
    entries = [data[6 + i * 16:6 + (i + 1) * 16] for i in range(count)]
    entries.sort(key=lambda entry: (entry[0] or 256) * (entry[1] or 256), reverse=True)
    assert entries[0][:2] == b"\0\0"  # ICO stores 256px as zero.
    path.write_bytes(data[:6] + b"".join(entries) + data[6 + count * 16:])
PYICO
```

`uv run pytest tests/test_brand_assets.py` で3種すべての実際の先頭、全画像の復号とサイズ集合を検証する。
Pillowの読み込みAPIは画像を大きい順に並べ直すため、先頭の検証はファイル内のディレクトリを直接読む。

### macOS のアイコン（#1078）

`tauri.macos.conf.json` は Mac でのみ bundle 前に `scripts/build-macos-icon.py` を実行する。
Xcode 26+ の `actool` で `icons/Icon.icon` を `target/macos-icon/Assets.car` に変換し、
Tauri がこの CAR をコピーして `CFBundleIconName` を設定する。
ホストプロセス配下で Xcode のプール済み変換器が `Bad file descriptor` を返すことがあるため、
変換は `IBToolNeverDeque=YES` と継承ファイル記述子のクローズを指定した新規プロセスで行う。
コンパイラが exit 0 でも CAR を生成しなければフックが停止する。`icon.icns` は引き続き
`CFBundleIconFile` に残り、裸の開発バイナリ（Tauri の直接設定）と旧 macOS で使う。
macOS 26+ のアプリバンドルに角丸付き ICNS だけを渡すと、OS のタイルの内側に白い角丸が
縮小表示されるため、新形式と旧形式を分ける。Xcode 26+ は Mac 配布ビルド時の要件であり、
利用者の追加インストールは不要。Tauri が古い Xcode で新形式を省略したログを出した場合は
配布せず、生成 `.app/Contents/Resources/Assets.car` の存在を確認する。

Mac の正本は `icons/Icon.icon/Assets/artwork.png`（通常）と `icons-dev/artwork.png`（DEV）。
どちらも 1024×1024、不透明で角丸・外周余白を含まない。新形式は `icon.json` の設定で
ロゴにガラス効果や影を追加せず、外周の形状を OS に任せる。Windows の PNG/ICO は独立して維持する。
通常・DEVとも上記の一括手順で新形式とICNSを同時に再生成する。
ICNSのタイル幅824px・中央オフセット100pxを変更しない。

### Windows での ICNS 再生成（#3252）

`iconutil` がない場合も、上記と同じ824pxタイルから標準のPNG表現を格納したICNSを生成できる。
通常・DEV・ローカルのPNG/ICO/artworkを先に再生成してから、次をrepo rootで実行する。
16/32/128/256/512pt の各1x/2x、計10表現を維持する。16/32pxの1xもPNG型に揃える。
これはファイル生成・復号の確認であり、macOSでの表示検証の代わりにはしない。

```python
from io import BytesIO
from pathlib import Path
import colorsys
import struct
from PIL import Image

base = Path("desktop/src-tauri")
mask = Image.open(base / "app-icon.png").convert("RGBA").getchannel("A")
representations = [
    (b"icp4", 16),
    (b"ic11", 32),
    (b"icp5", 32),
    (b"ic12", 64),
    (b"ic07", 128),
    (b"ic13", 256),
    (b"ic08", 256),
    (b"ic14", 512),
    (b"ic09", 512),
    (b"ic10", 1024),
]
for folder in ("icons", "icons-dev", "icons-local"):
    source = "app-icon.png" if folder == "icons" else "icons-dev/artwork.png"
    tile = Image.open(base / source).convert("RGBA")
    if folder == "icons-local":
        for y in range(808, 1024):
            for x in range(1024):
                r, g, b, a = tile.getpixel((x, y))
                _, s, v = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
                rgb = colorsys.hsv_to_rgb(220 / 360, s, v)
                tile.putpixel((x, y), (*[round(c * 255) for c in rgb], a))
    tile.putalpha(mask)
    canvas = Image.new("RGBA", (1024, 1024))
    canvas.alpha_composite(tile.resize((824, 824), Image.Resampling.LANCZOS), (100, 100))
    entries = []
    for kind, px in representations:
        stream = BytesIO()
        canvas.resize((px, px), Image.Resampling.LANCZOS).save(stream, format="PNG")
        entries.append((kind, stream.getvalue()))
    toc = b"".join(kind + struct.pack(">I", len(data) + 8) for kind, data in entries)
    chunks = b"TOC " + struct.pack(">I", len(toc) + 8) + toc
    chunks += b"".join(kind + struct.pack(">I", len(data) + 8) + data for kind, data in entries)
    (base / folder / "icon.icns").write_bytes(b"icns" + struct.pack(">I", len(chunks) + 8) + chunks)
```

DEV タグ配布では workflow が `icons-dev/artwork.png` を `Icon.icon/Assets/artwork.png` にも
被せる。バッジのない新形式が DEV 配布へ混入しないよう、両形式を同時に更新する。
Dock / Cmd+Tab は開発版とバンドル版を別々に起動して検証する。debug `.app` だけでは
裸の開発バイナリを検証したことにならない。キャッシュの削除を修正の代わりにしない。
