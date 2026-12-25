"""依存パック（``doggies deps ensure --pack <フォルダ>`` が読むフォルダ）を作る（#59）。

配布者が CI か手元で呼ぶ。作るフォルダの形は 2 つだけ:

- ``<out>/models/<Model.file>`` — 会議後の文字起こしのモデル（``shepherd setup`` の既定の取得と同じ集合）。
  取得元の URL と SHA256 は本体のモデルの表（``models/transcription.MODELS``）が持ち、ここは同じ照合を通す。
- ``<out>/plugins/<name>/`` — ``--plugin <checkout>`` で渡した plugin。``doggies plugin validate`` と同じ判定を通し、
  git が追跡しているファイル（``git ls-files``）だけを写す。``<name>`` は宣言の ``name``。

使い方::

    uv run python scripts/build_deps_pack.py --out dist/deps-pack \\
        [--plugin ../my-plugin ...] [--models-from ~/.doggies/models]

``--models-from <dir>`` を渡すと、モデルをダウンロードせずに ``<dir>/<Model.file>``（既にあるパックの ``models/``
や取得済みの置き場）から写す（CI のキャッシュやテスト用）。どちらの経路でもサイズと SHA256 を照合し、合わなければ
何も置かずに失敗する。``--out`` が既にあって空でなければ上書きせずに止める。
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from doggies.commands import plugin as plugin_cmd
from doggies.commands.console_encoding import harden_console_streams
from doggies.commands.install import _download_file
from doggies.commands.shepherd import setup as shepherd_setup
from doggies.models.transcription import MODELS, ModelState, model_state
from doggies.services.plugin_store import PluginError


def _fetch_models(models_dir: Path, models_from: Path | None) -> list[str]:
    """既定のモデルを ``models_dir`` に置き、置いたファイル名を返す。"""
    placed: list[str] = []
    for key in shepherd_setup.resolve_model_keys():
        model = MODELS[key]
        dest = models_dir / model.file
        if models_from is not None:
            # 依存パックから入れるときと同じ照合（サイズ・SHA256。``.part`` に写してから置く）
            shepherd_setup.copy_from_pack(models_from / model.file, dest, model)
        else:
            if model.sha256 is None:
                raise SystemExit(f"{key} は SHA256 が宣言されていないため、パックに入れられません")
            _download_file(model.url, dest, sha256=model.sha256)
            if dest.stat().st_size != model.size:
                dest.unlink()
                raise SystemExit(f"{key} のサイズが合いません（{model.url}）")
        placed.append(model.file)
    return placed


def _tracked_files(checkout: Path) -> list[Path]:
    """``checkout`` で git が追跡しているファイル（作業ツリーにある物だけ）。"""
    try:
        proc = subprocess.run(
            ["git", "-C", str(checkout), "ls-files", "-z"], check=True, capture_output=True, text=True, encoding="utf-8"
        )
    except FileNotFoundError as exc:
        raise SystemExit(
            "git が見つかりません。依存パックに入れる plugin は git が追跡しているファイルで決めます"
        ) from exc
    except subprocess.CalledProcessError as exc:
        raise SystemExit(
            f"{checkout} は git の checkout ではありません（--plugin には plugin の git checkout を渡してください）: "
            f"{(exc.stderr or '').strip()}"
        ) from exc
    tracked = [Path(name) for name in proc.stdout.split("\0") if name]
    if not tracked:
        # 別の repo の中の未追跡のフォルダでも ls-files は成功して 0 件を返す。何も写さずに後段で落とさない
        raise SystemExit(
            f"{checkout} に git が追跡しているファイルがありません（別の repo の中の未追跡のフォルダか、"
            "まだ何も git add していない checkout です）。依存パックには追跡しているファイルだけを入れます"
        )
    return tracked


def _copy_plugin(checkout: Path, plugins_dir: Path) -> tuple[str, str | None]:
    """plugin を判定し、追跡しているファイルだけを ``plugins/<name>/`` に写して、もう一度判定する。"""
    entry = plugin_cmd.validated(checkout)
    dest = plugins_dir / entry.name
    if dest.exists():
        raise SystemExit(f"同じ名前の plugin を 2 回渡しています: {entry.name}")
    for rel in _tracked_files(checkout):
        src = checkout / rel
        if src.is_symlink():
            raise SystemExit(f"{checkout} の {rel} はリンクです。依存パックはリンクを入れられません")
        if src.is_dir():
            # git が追跡する「ディレクトリ」は submodule（gitlink）だけ。中身は親の ls-files に出ないので写せない
            raise SystemExit(
                f"{checkout} の {rel.as_posix()} は submodule です。依存パックは submodule の中身を入れられません"
            )
        if not src.is_file():
            continue  # 作業ツリーで消したファイル（commit 前）は写さない
        (dest / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest / rel)
    # 追跡していないファイルに頼っている宣言（commit し忘れた skill など）をここで落とす
    copied = plugin_cmd.validated(dest)
    return copied.name, copied.version


def build(out: Path, plugins: list[Path], models_from: Path | None) -> dict[str, list]:
    """依存パックを ``out`` に作り、``{models, plugins}`` を返す。"""
    if out.exists() and any(out.iterdir()):
        raise SystemExit(f"{out} は空ではありません。上書きしないので、別の場所を指定してください")
    # 途中で失敗しても半端なパックを残さないよう、隣の一時フォルダで組み立ててから名前を付ける
    out.parent.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=f".{out.name}.partial-", dir=out.parent))
    try:
        models = _fetch_models(work / shepherd_setup.PACK_MODELS_DIR, models_from)
        placed: list[tuple[str, str | None]] = []
        plugins_dir = work / plugin_cmd.PACK_PLUGINS_DIR
        for checkout in plugins:
            try:
                placed.append(_copy_plugin(checkout.expanduser().resolve(), plugins_dir))
            except PluginError as exc:
                details = "; ".join(f"{e['key']}: {e['message']}" for e in exc.errors)
                raise SystemExit(f"{checkout}: {exc.message}（{exc.detail_code}）{details}") from exc
        if out.exists():
            out.rmdir()  # 空であることは上で確かめた
        work.rename(out)
    finally:
        if work.exists():
            shutil.rmtree(work)
    return {"models": models, "plugins": placed}


def verify_models(pack: Path) -> None:
    """以前作ったパックに旧モデルや不足・破損があれば配布を止める。"""
    root = pack / shepherd_setup.PACK_MODELS_DIR
    expected = {Path(MODELS[k].file): MODELS[k] for k in shepherd_setup.resolve_model_keys()}
    actual = {p.relative_to(root) for p in root.rglob("*") if p.is_file()}
    if actual != set(expected) or any(
        model_state(model, root / path) is not ModelState.READY for path, model in expected.items()
    ):
        raise SystemExit("標準モデルと一致しません。既存パックを別の場所に退避し、現行版で作り直してください。")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="依存パック（models/ と plugins/）を作る（#59）")
    parser.add_argument("--out", type=Path, required=True, help="作るフォルダ（無いか空であること）")
    parser.add_argument(
        "--plugin", type=Path, action="append", default=[], help="入れる plugin の git checkout（繰り返し可）"
    )
    parser.add_argument(
        "--models-from",
        type=Path,
        default=None,
        help="ダウンロードせずにモデルを写す元のフォルダ（<dir>/<ファイル名>）",
    )
    parser.add_argument("--verify", action="store_true", help="既存パックのモデルを通信せず検査する")
    args = parser.parse_args(argv)
    # 進捗の日本語を、コンソールの文字コードが UTF-8 でない Windows（CI のランナーは cp1252）でも出せるようにする。
    # doggies の CLI の入口と同じ seam。
    harden_console_streams()
    if args.verify:
        verify_models(args.out.resolve())
        return 0
    result = build(args.out.resolve(), args.plugin, args.models_from)
    print(f"依存パックを作りました: {args.out.resolve()}")
    for name in result["models"]:
        print(f"  models/{name}")
    for name, version in result["plugins"]:
        print(f"  plugins/{name}/（{version or '-'}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
