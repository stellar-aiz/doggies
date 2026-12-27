"""高度な設定専用の一回実行。取得元や機密を引数・失敗ログに含めない。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx

from doggies.commands.console_encoding import pin_utf8_streams
from doggies.services import speech_models as models
from doggies.services.jsonl_envelope import envelope
from doggies.services.runlog import RunLog
from doggies.services.speech_sources import Refused


def send(key: str, payload: object) -> None:
    print(
        json.dumps(
            envelope("settings_value", {"key": key, "value": json.dumps(payload, ensure_ascii=False)}),
            ensure_ascii=False,
        ),
        flush=True,
    )


def run(action: str) -> int:
    with RunLog(cwd=Path.home(), local_only=True, dog="shepherd", run_kind="speech-models") as log:
        return _run(action, log)


def _run(action: str, log: RunLog) -> int:
    try:
        pin_utf8_streams(sys.stdin, sys.stdout)
        request = json.loads(sys.stdin.readline(4096)) if action != "list" else {}
        result = _dispatch(action, request)
        send("speech.models", result)
        log.event_sync(
            "speech_model_action",
            stage="settings",
            action=action,
            ok=True,
            model=request.get("id") if models.custom(request.get("id")) else None,
        )
        return 0
    except Exception as exc:
        if isinstance(exc, Refused):
            message = str(exc)
        elif isinstance(exc, httpx.HTTPError):
            message = "公開モデルを取得できません。配布元と通信を確認して再試行してください。"
        elif isinstance(exc, OSError):
            message = "ファイルを操作できません。空き容量と権限を確認してください。"
        else:
            message = "モデル情報または動作の検証に失敗しました。対応形式を確認してください。"
        log.mark_failed("speech_model_action")
        log.event_sync(
            "speech_model_action",
            stage="settings",
            action=action,
            ok=False,
            level="error",
            error_type=type(exc).__name__,
            reason=message,
        )
        print(json.dumps(envelope("error", {"message": message}, level="error"), ensure_ascii=False))
        return 1


def _dispatch(action: str, request: dict) -> dict:
    if action == "inspect":
        items = [item for item in models.source.inspect(request["source"]) if not models.source.is_standard(item)]
        if not items:
            raise Refused("この版は標準モデルです。標準を選択してください。")
        result = {"candidates": items}
    elif action == "cancel":
        path = models.cancel_path(request["token"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        result = {}
    else:
        if action == "install":
            _install(request)
        elif action == "choose":
            models.choose(request["language"], request["id"])
        elif action == "remove":
            if request.get("confirm") != request["id"]:
                raise Refused("削除するモデルを確認してください。")
            models.remove(request["id"])
        result = models.inventory()
    return result


def _install(request: dict) -> None:
    path = models.cancel_path(request["token"])
    last = -1

    def progress(done: int, total: int) -> None:
        nonlocal last
        if path.exists():
            raise Refused("ダウンロードを中止しました。")
        percent = 100 * done // total
        if percent != last:
            send("speech.progress", percent)
            last = percent

    try:
        progress(0, 1)
        models.install(request["repo"], request["revision"], request["id"], progress)
    finally:
        path.unlink(missing_ok=True)
