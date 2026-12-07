"""``doggies shepherd setup`` — shepherd の重量依存（whisper/chromium）を進捗観測可能な形で
セットアップする（epic #937 S4, #948）。

対象のアセット: 文字起こしのモデル（手段の表の口の候補から解決。既存
``commands/install.py`` の DL 実装を再利用）・playwright chromium。Windows の whisper.cpp 実行ファイルは
会議中・会議後の文字起こしがどちらも使わなくなったので取らない。
各アセットは ``queued`` → （済んでいなければ）``downloading`` → ``completed``/``failed`` の離散状態で報告する
（バイト単位の % ではない。chromium の DL が Node CLI 経由で進捗フックを持たないため、
粒度を揃える。#948 grill 決定 #1）。

JSONL envelope は husky（#945）と同型の ``{ts, level, stage, event, payload}`` 契約を
踏襲するが、shepherd 用に独立実装する（husky の ``to_envelope`` 等は import しない。
犬ごとのスコープ分離を保つ、#948 grill 決定 #4）。イベント語彙自体は
``domain.shepherd.events.SetupEvent`` に定義がある（会議セッション用の ``ShepherdEvent``
Union とは別。setup は listen/join のイベントパイプラインと無関係な独立コマンドのため）。
"""

from __future__ import annotations

import dataclasses
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import TextIO

from rich.console import Console

from doggies import __version__
from doggies.commands.install import _download_file
from doggies.domain.shepherd.events import (
    AssetDownloadCompleted,
    AssetDownloadFailed,
    AssetDownloadStarted,
    AssetQueued,
    SetupCompleted,
    SetupEvent,
)
from doggies.models import transcription
from doggies.models.transcription import MODELS, Model, ModelState, Purpose, model_dir, model_state

# JSONL envelope の wire 契約バージョン（#948）。envelope 形状を変える際に上げる。
PROTOCOL_VERSION = 1

_EVENT_NAMES: dict[type, str] = {
    AssetQueued: "asset_queued",
    AssetDownloadStarted: "asset_download_started",
    AssetDownloadCompleted: "asset_download_completed",
    AssetDownloadFailed: "asset_download_failed",
    SetupCompleted: "setup_completed",
}

_LEVELS: dict[type, str] = {
    AssetQueued: "info",
    AssetDownloadStarted: "info",
    AssetDownloadCompleted: "info",
    AssetDownloadFailed: "error",
    SetupCompleted: "info",
}


def to_envelope(event: SetupEvent) -> dict:
    """setup イベントを wire envelope ``{ts, level, stage, event, payload}`` に変換する。

    ``stage`` は常に ``None``（setup に phase 概念は無い）。``payload`` はソース
    dataclass の全フィールドをそのまま含む（#945 と同じ lossless 方針）。
    """
    event_type = type(event)
    return {
        "ts": datetime.now().isoformat(timespec="milliseconds"),
        "level": _LEVELS[event_type],
        "stage": None,
        "event": _EVENT_NAMES[event_type],
        "payload": dataclasses.asdict(event),
    }


def write_jsonl_line(out: TextIO, record: dict) -> None:
    """1 レコードを JSON 1 行として書き、即 flush する（パイプ越しの逐次読取のため）。"""
    out.write(json.dumps(record, ensure_ascii=False))
    out.write("\n")
    out.flush()


def stream_started_envelope() -> dict:
    """JSONL ストリーム先頭のメタイベント。受信側のバージョン判定に使う。"""
    return {
        "ts": datetime.now().isoformat(timespec="milliseconds"),
        "level": "info",
        "stage": None,
        "event": "stream_started",
        "payload": {"doggies_version": __version__, "protocol_version": PROTOCOL_VERSION},
    }


def _configure_json_stdio_utf8() -> None:
    """``--json`` の stdout/stderr wireをOS locale非依存のUTF-8へ固定する。

    pytestの``StringIO``など``reconfigure``を持たないstreamはそのまま使う。通常CLIは
    このhelperを呼ばないため、端末向けencodingの既存挙動には影響しない。
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(encoding="utf-8")


def _echo(event: SetupEvent, console: Console, *, from_pack: bool = False) -> None:
    """人間向け rich 出力（``--json`` 未指定時は stdout、指定時は stderr）。"""
    if isinstance(event, AssetQueued):
        return  # 開始前の内部状態。人間向け表示では冗長なので出さない。
    if isinstance(event, AssetDownloadStarted):
        verb = "ファイルから写しています" if from_pack else "ダウンロード中"
        console.print(f"  {event.asset} を{verb}...")
    elif isinstance(event, AssetDownloadCompleted):
        console.print(rf"  [green]\[ok][/] {event.asset}")
    elif isinstance(event, AssetDownloadFailed):
        console.print(rf"  [red]\[x][/] {event.asset}: {event.error}")
    elif isinstance(event, SetupCompleted):
        if event.failed:
            console.print(f"[red]セットアップ失敗: {', '.join(event.failed)}[/]")
        else:
            console.print("[green]セットアップ完了[/]")


# ---------------------------------------------------------------------------
# アセット定義（文字起こしのモデル / chromium）
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class _Asset:
    name: str
    is_ready: Callable[[], bool]
    fetch: Callable[[], None]


def _resolve_model_keys() -> list[str]:
    """取得する文字起こしのモデルのキー。

    会議後の文字起こしの表（``models/transcription.RECOGNIZERS``）の行のモデルをすべて取る（Qwen3-ASR だけ。
    #3176）。会議中の文字起こしは無くなった（#3185）ので、whisper.cpp 用のモデルは既定では取らない。
    """
    keys = {
        rec.model for rec in transcription.RECOGNIZERS if Purpose.POST_MEETING in rec.purposes and rec.model is not None
    }
    return sorted(keys)


def _chromium_ready() -> bool:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        return Path(p.chromium.executable_path).exists()


def _chromium_fetch() -> None:
    subprocess.run([sys.executable, "-m", "playwright", "install", "chromium"], check=True)


def _runtime_available(module: str) -> bool:
    """アセットを消費する runtime（optional extras）が import 可能かを判定する（#1636）。"""
    return importlib.util.find_spec(module) is not None


STT_MODEL_ASSET_PREFIXES = ("ggml:", "gguf:")
"""STT（文字起こし）モデルのアセット名の接頭辞。``_build_assets`` の命名と同じ場所で持つ。

モデルのファイルは ``{形式}:{キー}``（``Model.format``。whisper.cpp 用は ``ggml``、Qwen3-ASR は ``gguf``。#3172）。
"""


def is_stt_model_asset(name: str) -> bool:
    """STT モデルのアセットか（``doggies deps ensure --stt-models`` が ``run_setup(only=...)`` に渡す。#2434）。"""
    return name.startswith(STT_MODEL_ASSET_PREFIXES)


def model_asset(key: str) -> _Asset:
    """文字起こしのモデル 1 本のアセット。名前は ``{形式}:{キー}``（#3172）。

    ``deps ensure --model`` が設定を書く前に取得するのにも使う（#2993）。
    """
    model = MODELS[key]
    path = model_dir() / model.file
    return _Asset(
        name=f"{model.format}:{key}",
        # 存在だけでなくサイズ一致を要求する（中断した DL の残骸を取得済みと
        # 誤判定して取り直さない穴を塞ぐ。#1755）。
        is_ready=lambda: model_state(model, path) is ModelState.READY,
        fetch=lambda: _download_file(model.url, path, sha256=model.sha256),
    )


#: 依存パック（利用者が選ぶフォルダ）の中で、モデルのファイルを置くサブフォルダの名前。
#: ``<フォルダ>/models/<Model.file>`` の形で置く。照合はコードに固定した SHA256 で行うので、目録は持たない。
PACK_MODELS_DIR = "models"

_COPY_CHUNK = 1024 * 1024


def pack_model_path(pack: Path, key: str) -> Path:
    """依存パックの中で、モデル ``key`` のファイルがあるべき場所。"""
    return pack / PACK_MODELS_DIR / MODELS[key].file


def _copy_from_pack(src: Path, dest: Path, model: Model) -> None:
    """依存パックのモデルを照合しながら置き場へ写す。通信はしない。

    ``_download_file`` と同じく ``.part`` へ書き、サイズと SHA256 が合ったときだけ ``os.replace`` する。
    置き場に現れるのは常に完全なファイルだけで、照合に落ちた中身は残さない。ファイルが無いときに
    ダウンロードへ切り替えないのは、利用者が「ファイルから入れる」を選んでいるため（黙って通信しない）。
    """
    if not src.is_file():
        raise FileNotFoundError(f"依存パックにモデルのファイルがありません: {src}")
    size = src.stat().st_size
    if size != model.size:
        raise ValueError(f"依存パックのモデルのサイズが合いません: {src}（{size} バイト、期待 {model.size} バイト）")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    digest = hashlib.sha256()
    try:
        with open(src, "rb") as reader, open(tmp, "wb") as writer:
            while chunk := reader.read(_COPY_CHUNK):
                digest.update(chunk)
                writer.write(chunk)
        if model.sha256 is not None and digest.hexdigest() != model.sha256:
            raise ValueError(f"依存パックのモデルの SHA256 が合いません: {src}")
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)


def pack_model_asset(key: str, pack: Path) -> _Asset:
    """モデル 1 本を、ダウンロードの代わりに依存パックから入れるアセット。名前と判定は :func:`model_asset` と同じ。"""
    model = MODELS[key]
    path = model_dir() / model.file
    return _Asset(
        name=f"{model.format}:{key}",
        is_ready=lambda: model_state(model, path) is ModelState.READY,
        fetch=lambda: _copy_from_pack(pack_model_path(pack, key), path, model),
    )


def pack_assets(pack: Path) -> list[_Asset]:
    """依存パックから入れるアセット。会議後の文字起こしのモデル（既定の取得と同じ集合）だけ。"""
    return [pack_model_asset(key, pack) for key in _resolve_model_keys()]


def _build_assets() -> list[_Asset]:
    assets: list[_Asset] = [model_asset(key) for key in _resolve_model_keys()]
    # 配布 sidecar は browser extra を同梱しない（#947）。runtime が
    # 無い環境ではブラウザを取得しても使えないため、候補にも載せない（#1636）。
    if _runtime_available("playwright"):
        assets.append(_Asset(name="chromium", is_ready=_chromium_ready, fetch=_chromium_fetch))
    return assets


# ---------------------------------------------------------------------------
# 駆動ロジック
# ---------------------------------------------------------------------------


def _run_assets(assets: list[_Asset], emit: Callable[[SetupEvent], None]) -> tuple[list[str], list[str]]:
    """各アセットを順に処理し、成功/失敗を振り分ける。1 アセットの失敗は残りを止めない。

    ``is_ready()`` の例外も失敗として畳む。try の外に置くと、配布ビルドに同梱されない
    モジュールの import 等でプロセスごと死に、``setup_completed`` が失われて desktop の
    進捗表示が永遠に終端へ達しない（#1633）。
    """
    succeeded: list[str] = []
    failed: list[str] = []
    for asset in assets:
        emit(AssetQueued(asset=asset.name))
        try:
            if asset.is_ready():
                succeeded.append(asset.name)
                continue
            emit(AssetDownloadStarted(asset=asset.name))
            asset.fetch()
        except Exception as exc:  # noqa: BLE001  1アセットの失敗で他のアセット取得を止めない
            emit(AssetDownloadFailed(asset=asset.name, error=str(exc)))
            failed.append(asset.name)
            continue
        emit(AssetDownloadCompleted(asset=asset.name))
        succeeded.append(asset.name)
    return succeeded, failed


def run_setup(
    *,
    json_output: bool = False,
    only: Callable[[str], bool] | None = None,
    assets: list[_Asset] | None = None,
    pack: Path | None = None,
) -> int:
    """``doggies shepherd setup`` のエントリ。失敗アセットが1つでもあれば非0を返す。

    ``json_output=True``（CLI ``--json``）では進捗を機械可読 JSONL として stdout に
    流す。人間向け rich 出力は抑止せず stderr へ退避する（#945 と同じ方針）。

    ``only`` はアセット名で対象を絞る述語（``doggies deps ensure --stt-models``、#2434）。
    ``None`` なら全アセット（``shepherd setup`` の挙動）。``assets`` を渡すと、宣言から組み立てずに
    それだけを扱う（``doggies deps ensure --model``、#2993）。``pack`` を渡すと、文字起こしのモデルを
    ダウンロードせずにそのフォルダ（依存パック）から入れ、経過を RunLog に残す（``doggies deps ensure --pack``）。
    """
    if pack is not None:
        return _run_setup_from_pack(pack, json_output=json_output)
    if json_output:
        _configure_json_stdio_utf8()

    out = sys.stdout
    console = Console(file=sys.stderr, highlight=False) if json_output else Console(highlight=False)

    def emit(event: SetupEvent) -> None:
        if json_output:
            write_jsonl_line(out, to_envelope(event))
        _echo(event, console)

    if json_output:
        write_jsonl_line(out, stream_started_envelope())

    if assets is None:
        assets = [asset for asset in _build_assets() if only is None or only(asset.name)]
    succeeded, failed = _run_assets(assets, emit)
    emit(SetupCompleted(succeeded=succeeded, failed=failed))

    return 1 if failed else 0


def _run_setup_from_pack(pack: Path, *, json_output: bool) -> int:
    """依存パックから文字起こしのモデルを入れる。進捗の JSONL は通常の取得と同じ形で流す。

    取得とちがって利用者が場所を選ぶ操作なので、どのフォルダの、どのファイルを、照合した結果どうなったかを
    RunLog（``~/.doggies/logs/shepherd/<run_id>/``）に残す。project に属さない操作なので置き場は home の下。
    """
    from doggies.services.runlog import RunLog

    if json_output:
        _configure_json_stdio_utf8()
    out = sys.stdout
    console = Console(file=sys.stderr, highlight=False) if json_output else Console(highlight=False)
    pack = Path(os.path.abspath(pack))
    assets = pack_assets(pack)
    keys = _resolve_model_keys()

    with RunLog(cwd=Path.home(), dog="shepherd", run_kind="setup-pack") as runlog:
        runlog.event_sync(
            "setup_pack_started",
            stage="setup",
            pack=str(pack),
            pack_exists=pack.is_dir(),
            files=[
                {"key": key, "path": str(pack_model_path(pack, key)), "exists": pack_model_path(pack, key).is_file()}
                for key in keys
            ],
        )

        def emit(event: SetupEvent) -> None:
            envelope = to_envelope(event)
            runlog.event_sync(
                f"setup_pack_{envelope['event']}", stage="setup", level=envelope["level"], **envelope["payload"]
            )
            if json_output:
                write_jsonl_line(out, envelope)
            _echo(event, console, from_pack=True)

        if json_output:
            write_jsonl_line(out, stream_started_envelope())
        succeeded, failed = _run_assets(assets, emit)
        emit(SetupCompleted(succeeded=succeeded, failed=failed))
        runlog.write_summary(pack=str(pack), succeeded_assets=succeeded, failed_assets=failed)
        if failed:
            runlog.mark_failed("setup_pack_failed", assets=failed)
    return 1 if failed else 0
