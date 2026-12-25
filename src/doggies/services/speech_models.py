"""端末固有の音声モデル台帳。標準配布の宣言と利用者の取得・選択を分ける。"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import tempfile
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager, ExitStack
from pathlib import Path

from doggies import paths
from doggies.models import transcription as stt
from doggies.services import speech_sources as source
from doggies.services.json_store import write_json_atomic
from doggies.services.project_memory import MemoryOperationError, exclusive_lock
from doggies.services.speech_sources import Refused

RECOVERY = "追加モデルを使用できません。高度な設定で同じ版を再取得するか、標準に戻してください。"
OLD = "Qwen3-ASR-0.6B-Q5_K_M.gguf"
OLD_SIZE = 645356192
OLD_SHA = "062a7bcb18675c2fe5ffd0e8b354eac6a1ceada9b2af9ef7168746ae16b54358"


def custom(key: str | None) -> bool:
    return bool(isinstance(key, str) and re.fullmatch("hf-[a-f0-9]{64}", key))


def _config() -> Path:
    return paths.user_config_dir() / "speech-models.json"


def registry() -> dict:
    try:
        data = json.loads(_config().read_text(encoding="utf-8"))
        if isinstance(data.get("items"), dict) and isinstance(data.get("selected"), dict):
            return data
    except FileNotFoundError:
        return {"items": {}, "selected": {}}
    except (ValueError, AttributeError):
        pass
    raise Refused("音声モデルの台帳を読み取れません。")


def selection(language: str) -> str:
    key = registry()["selected"].get(language, "")
    if key and not custom(key):
        raise Refused(RECOVERY)
    return key


def _safe(path: Path) -> Path:
    if any(
        p.is_symlink() or p.is_junction()
        for p in (path, *path.parents)
        if p != Path.home() and Path.home() in p.parents
    ):
        raise Refused("リンク先は操作できません。")
    return path


def _store() -> Path:
    return _safe(stt.model_dir() / "additional")


def root(key: str) -> Path:
    if not custom(key):
        raise Refused("追加モデルの識別子が不正です。")
    return _safe(_store() / key)


def entry(key: str) -> dict:
    row = registry()["items"].get(key)
    if not row or row["loader"] not in source.FORMATS:
        raise Refused(RECOVERY)
    return row


def files(key: str) -> list[Path]:
    folder = root(key)
    return [_safe(folder / name) for name in source.names(entry(key)["loader"])]


def ready(key: str, language: str) -> bool:
    try:
        row = entry(key)
        if language not in row["languages"]:
            return False
        for path in files(key):
            model = stt.Model(
                row["repo"],
                "",
                path.name,
                "",
                row["files"][path.name][0],
                row["license"],
                "onnx",
                row["hashes"][path.name],
            )
            if stt.model_state(model, path) != stt.ModelState.READY or path.stat().st_nlink != 1:
                return False
        return True
    except (OSError, ValueError, KeyError):
        return False


@contextmanager
def _guard() -> Iterator[None]:
    try:
        with exclusive_lock(_config().with_suffix(".lock")):
            yield
    except MemoryOperationError as exc:
        raise Refused("別の操作中です。少し待ってやり直してください。") from exc


@contextmanager
def lease(key: str) -> Iterator[None]:
    """録音・再開ごとの OS ロック。複数会議で同じモデルを使用できる。"""
    if not custom(key):
        yield
        return
    token = _config().parent / "speech-active" / f"{key}.{uuid.uuid4().hex}"
    try:
        with ExitStack() as stack:
            with _guard():
                if key not in registry()["items"]:
                    raise Refused(RECOVERY)
                stack.enter_context(exclusive_lock(token))
            yield
    finally:
        token.unlink(missing_ok=True)


def _idle(key: str) -> None:
    for token in (_config().parent / "speech-active").glob(key + ".*"):
        try:
            with exclusive_lock(token):
                pass
        except MemoryOperationError as exc:
            raise Refused("録音または認識中のモデルです。") from exc


def choose(language: str, key: str) -> None:
    with _guard():
        data = registry()
        if language not in ("ja", "en") or (key and (not custom(key) or not ready(key, language))):
            raise Refused(RECOVERY)
        data["selected"][language] = key
        write_json_atomic(_config(), data)


def old_paths() -> dict[str, Path]:
    return {"old": stt.model_dir() / OLD, "legacy": stt.legacy_model_dir() / OLD}


def _known(path: Path) -> bool:
    try:
        if not _safe(path).is_file() or path.stat().st_size != OLD_SIZE or path.stat().st_nlink != 1:
            return False
        with path.open("rb") as f:
            return hashlib.file_digest(f, "sha256").hexdigest() == OLD_SHA
    except (OSError, Refused):
        return False


def inventory() -> dict:
    data = registry()
    rows = []
    for key in stt.STANDARD_MODEL_IDS:
        assets = [(stt.MODELS[k], stt.model_path_for_key(k)) for k in stt.STANDARD_FILES[key]]
        model = stt.MODELS[key]
        rows.append(
            dict(
                id=key,
                kind="standard",
                repo=model.name,
                revision=model.url.split("/resolve/")[1].split("/")[0],
                languages=sorted(next(r.languages or () for r in stt.RECOGNIZERS if r.model == key)),
                size=sum(p.stat().st_size for _, p in assets if p.is_file()),
                ready=all(stt.model_state(m, p) == stt.ModelState.READY for m, p in assets),
            )
        )
    for key, item in data["items"].items():
        try:
            size = sum(p.stat().st_size for p in files(key) if p.is_file() and p.stat().st_nlink == 1)
        except (OSError, Refused):
            size = 0
        rows.append({**item, "kind": "added", "size": size, "ready": ready(key, item["languages"][0])})
    for key, path in old_paths().items():
        if _known(path):
            rows.append(
                dict(
                    id=key,
                    kind="old",
                    repo="Qwen3-ASR 0.6B",
                    revision="Q5_K_M",
                    languages=[],
                    size=OLD_SIZE,
                    ready=False,
                )
            )
    return {"rows": rows, "selected": data["selected"]}


def _owned(key: str, loader: str) -> Path:
    directory = root(key)
    if directory.exists():
        expected = set(source.names(loader))
        if not directory.is_dir() or any(
            p.name not in expected or not _safe(p).is_file() or p.stat().st_nlink != 1 for p in directory.iterdir()
        ):
            raise Refused("所有を確認できないファイルがあるため操作を中止しました。")
    return directory


def remove(key: str) -> None:
    with _guard():
        data = registry()
        if key in old_paths():
            path = old_paths()[key]
            if not _known(path):
                raise Refused("旧標準のファイルを確認できません。")
            path.unlink()
            return
        if not custom(key) or key not in data["items"] or key in data["selected"].values():
            raise Refused("標準または選択中のモデルは削除できません。")
        _idle(key)
        directory = _owned(key, data["items"].pop(key)["loader"])
        if directory.exists():
            shutil.rmtree(directory)
        write_json_atomic(_config(), data)


def cancel_path(token: str) -> Path:
    if not re.fullmatch("[a-f0-9]{32}", token):
        raise Refused("操作番号が不正です。")
    return _config().parent / "speech-downloads" / token


def install(repo: str, revision: str, key: str, progress: Callable[[int, int], None]) -> None:
    """確認した版だけを再照会し、一時領域で全件の照合・検証を終えてから公開する。"""
    if not custom(key) or not revision:
        raise Refused("取得前に版を確認してください。")
    try:
        with exclusive_lock(_config().parent / "speech-downloads" / (key + ".lock")):
            _install(repo, revision, key, progress)
    except MemoryOperationError as exc:
        raise Refused("同じ版を取得中です。") from exc


def _install(repo: str, revision: str, key: str, progress: Callable[[int, int], None]) -> None:
    from doggies.services.speech_validation import validate

    existing = registry()["items"].get(key)
    if existing and ready(key, existing["languages"][0]):
        return
    item = next((x for x in source.inspect(repo, revision) if x["id"] == key), None)
    if not item:
        raise Refused("確認した版が見つかりません。")
    if source.is_standard(item):
        raise Refused("この版は標準モデルです。標準を選択してください。")
    store = _store()
    store.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(store).free < item["size"]:
        raise Refused("空き容量が不足しています。")
    with tempfile.TemporaryDirectory(dir=store) as temp:
        stage = Path(temp) / "new"
        stage.mkdir()
        item["hashes"] = source.download(item, stage, progress)
        validate(stage, item["loader"])
        progress(item["size"], item["size"])
        _publish(key, item, stage)


def _publish(key: str, item: dict, stage: Path) -> None:
    with _guard():
        data = registry()
        if key in data["items"] and ready(key, item["languages"][0]):
            return
        _idle(key)
        dest = _owned(key, item["loader"])
        backup = stage.parent / "previous"
        if dest.exists():
            if key not in data["items"]:
                raise Refused("管理外のフォルダが存在します。")
            dest.rename(backup)
        try:
            stage.rename(dest)
            data["items"][key] = item
            write_json_atomic(_config(), data)
        except BaseException:
            if not stage.exists():
                dest.rename(stage)
            if backup.exists():
                backup.rename(dest)
            raise
