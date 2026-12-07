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
from typing import TYPE_CHECKING, TextIO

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
from doggies.models.transcription import (
    MODELS,
    Model,
    ModelState,
    Purpose,
    legacy_model_dir,
    model_dir,
    model_state,
)

if TYPE_CHECKING:
    from doggies.services.runlog import RunLog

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


def model_asset(key: str, pack: Path | None = None) -> _Asset:
    """文字起こしのモデル 1 本のアセット。名前は ``{形式}:{キー}``（#3172）。

    ``deps ensure --model`` が設定を書く前に取得するのにも使う（#2993）。``pack`` を渡すと、取得元だけが
    ダウンロードから依存パックのファイル（:func:`_copy_from_pack`）に替わる。名前・置き場・判定は同じ（#55）。
    """
    model = MODELS[key]
    path = model_dir() / model.file

    def fetch() -> None:
        if pack is None:
            _download_file(model.url, path, sha256=model.sha256)
        else:
            _copy_from_pack(pack_model_path(pack, key), path, model)

    return _Asset(
        name=f"{model.format}:{key}",
        # 存在だけでなくサイズ一致を要求する（中断した DL の残骸を取得済みと
        # 誤判定して取り直さない穴を塞ぐ。#1755）。
        is_ready=lambda: model_state(model, path) is ModelState.READY,
        fetch=fetch,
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


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as reader:
        while chunk := reader.read(_COPY_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _move_legacy_model(key: str, record: Callable[..., None]) -> None:
    """旧の置き場（:func:`legacy_model_dir`）にあるモデル ``key`` を、照合してから今の置き場へ移す（#68）。

    取り直し（約 645 MB）を避けるための一度きりの移動。今の置き場に準備済みのモデルがあれば何もしない。旧の
    ファイルのサイズか SHA256 が合わなければ移さず、旧のファイルも消さない（この後の取得が今の置き場へ取り直す）。
    同じドライブなら ``os.replace``、違えば ``.part`` に写して照合してから置き換え、旧のファイルを消す。移したら、
    空になった旧のフォルダ（``models``、その親の ``whisper-cpp``）だけを消す。経過は ``record`` で残す。
    """
    model = MODELS[key]
    src = legacy_model_dir() / model.file
    dest = model_dir() / model.file
    if not src.is_file() or model_state(model, dest) is ModelState.READY:
        return
    size = src.stat().st_size
    if size != model.size:
        record("model_move_skipped", level="warning", key=key, src=str(src), reason="size_mismatch", size=size)
        return
    if model.sha256 is not None and _file_sha256(src) != model.sha256:
        record("model_move_skipped", level="warning", key=key, src=str(src), reason="sha256_mismatch")
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(src, dest)
        how = "rename"
    except OSError:
        _copy_from_pack(src, dest, model)
        src.unlink()
        how = "copy"
    record("model_moved", key=key, src=str(src), dest=str(dest), how=how)
    for folder in (src.parent, src.parent.parent):
        try:
            folder.rmdir()  # 空のときだけ消える。中身があれば OSError で残す
        except OSError:
            break
        record("model_move_removed_empty_dir", path=str(folder))


def _move_legacy_models(keys: list[str], record: Callable[..., None]) -> None:
    """:func:`_move_legacy_model` を各キーに。1 本の失敗は取得を止めない（取得が取り直す）。"""
    for key in keys:
        try:
            _move_legacy_model(key, record)
        except Exception as exc:  # noqa: BLE001  移せなくても取得へ進める
            record("model_move_failed", level="error", key=key, error=str(exc))


def _legacy_models_present(keys: list[str]) -> bool:
    return any((legacy_model_dir() / MODELS[key].file).is_file() for key in keys)


def plugin_asset(src: Path, pack: Path, runlog: RunLog) -> _Asset:
    """依存パックの ``plugins/<name>/`` 1 つのアセット（#59）。名前は ``plugin:<name>@<version>``（版が読めなければ
    ``plugin:<name>``）。desktop は ``plugin:`` の名前から、入れた plugin の名前と版を出す。

    判定・写し・入れ替えは ``commands/plugin.install_from_pack``（``plugin add`` と同じ判定）が持ち、ここは
    結果を RunLog の ``setup_pack_plugin_installed`` / ``setup_pack_plugin_refused`` に残すだけ。同じ中身の ``pack`` が
    既に入っていれば写さない（``is_ready``）。
    """
    from doggies.commands import plugin as plugin_cmd
    from doggies.services.plugin_store import PluginError

    version = plugin_cmd.pack_plugin_version(src)
    name = f"plugin:{src.name}" + (f"@{version}" if version else "")

    def fetch() -> None:
        try:
            entry, previous = plugin_cmd.install_from_pack(src, pack)
        except PluginError as exc:
            runlog.event_sync(
                "setup_pack_plugin_refused",
                stage="setup",
                level="error",
                name=src.name,
                path=str(src),
                version=version,
                detail_code=exc.detail_code,
                phase=exc.phase,
                message=exc.message,
                errors=exc.errors,
            )
            raise RuntimeError(f"{exc.message}（{exc.detail_code}）") from exc
        runlog.event_sync(
            "setup_pack_plugin_installed",
            stage="setup",
            name=entry.name,
            path=str(src),
            version=entry.version,
            outcome="replaced" if previous is not None else "installed",
            previous_version=previous.version if previous is not None else None,
            dest=str(entry.path),
            kind=entry.kind,
            files=(entry.pack or {}).get("files"),
        )

    return _Asset(name=name, is_ready=lambda: plugin_cmd.pack_plugin_ready(src), fetch=fetch)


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
    パックに ``plugins/<name>/`` があれば、モデルに続けて plugin も入れる（:func:`plugin_asset`。#59）。
    """
    if assets is not None:
        return _run_setup(assets, only=only, json_output=json_output)
    keys = _resolve_model_keys()
    if pack is None and not _legacy_models_present(keys):
        # desktop は起動のたびに流すので、移す物も依存パックも無いふつうの起動では RunLog を作らない。
        return _run_setup(_build_assets(), only=only, json_output=json_output)
    # 依存パックは利用者が場所を選ぶ操作、旧の置き場から移すのは利用者の知らない一度きりの操作なので、どちらも
    # 移す・取得の経過を 1 つの RunLog に残す。project に属さない操作なので置き場は home の下
    # （``~/.doggies/logs/shepherd/<run_id>/``）。#55 #68
    from doggies.services.runlog import RunLog

    if pack is not None:
        pack = Path(os.path.abspath(pack))
    with RunLog(
        cwd=Path.home(), dog="shepherd", run_kind="setup-model-move" if pack is None else "setup-pack"
    ) as runlog:
        plugin_dirs: list[Path] = []
        if pack is None:
            runlog.write_summary(legacy_dir=str(legacy_model_dir()), model_dir=str(model_dir()))
        else:
            from doggies.commands.plugin import pack_plugin_dirs

            plugin_dirs = pack_plugin_dirs(pack)
            runlog.event_sync(
                "setup_pack_started",
                stage="setup",
                pack=str(pack),
                pack_exists=pack.is_dir(),
                files=[
                    {
                        "key": key,
                        "path": str(pack_model_path(pack, key)),
                        "exists": pack_model_path(pack, key).is_file(),
                    }
                    for key in keys
                ],
                plugins=[{"name": src.name, "path": str(src), "is_dir": src.is_dir()} for src in plugin_dirs],
            )
            runlog.write_summary(pack=str(pack))
        _move_legacy_models(keys, _runlog_recorder(runlog))
        if pack is None:
            code = _run_setup(_build_assets(), only=only, json_output=json_output, runlog=runlog)
        else:
            assets = [model_asset(key, pack) for key in keys] + [plugin_asset(src, pack, runlog) for src in plugin_dirs]
            code = _run_setup(assets, json_output=json_output, runlog=runlog, from_pack=True)
        if code:
            runlog.mark_failed("setup_failed" if pack is None else "setup_pack_failed")
    return code


def _runlog_recorder(runlog: RunLog) -> Callable[..., None]:
    def record(event: str, *, level: str = "info", **fields: object) -> None:
        runlog.event_sync(event, stage="setup", level=level, **fields)

    return record


def _run_setup(
    assets: list[_Asset],
    *,
    json_output: bool,
    only: Callable[[str], bool] | None = None,
    runlog: RunLog | None = None,
    from_pack: bool = False,
) -> int:
    """アセットを順に揃え、進捗を JSONL（``--json``）と人間向け表示に流す。``runlog`` があれば同じ事実を残す。

    ``from_pack`` は取得元が依存パックか。RunLog のイベント名（依存パックだけ ``setup_pack_*``、ほかは envelope の
    名前のまま）と表示の言い方を決める。
    """
    if json_output:
        _configure_json_stdio_utf8()

    out = sys.stdout
    console = Console(file=sys.stderr, highlight=False) if json_output else Console(highlight=False)

    prefix = "setup_pack_" if from_pack else ""

    def emit(event: SetupEvent) -> None:
        envelope = to_envelope(event)
        if runlog is not None:
            runlog.event_sync(
                f"{prefix}{envelope['event']}", stage="setup", level=envelope["level"], **envelope["payload"]
            )
        if json_output:
            write_jsonl_line(out, envelope)
        _echo(event, console, from_pack=from_pack)

    if json_output:
        write_jsonl_line(out, stream_started_envelope())

    targets = [asset for asset in assets if only is None or only(asset.name)]
    succeeded, failed = _run_assets(targets, emit)
    emit(SetupCompleted(succeeded=succeeded, failed=failed))
    if runlog is not None:
        runlog.write_summary(succeeded_assets=succeeded, failed_assets=failed)
    return 1 if failed else 0
