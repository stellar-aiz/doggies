"""推論を開始せず、接続先が提示するモデル候補を取得する。"""

import asyncio
import json

from doggies.services.jsonl_envelope import envelope
from doggies.services.llm.factory import candidates


def run_available(backend: str, json_output: bool) -> int:
    try:
        values = asyncio.run(asyncio.wait_for(candidates(backend), timeout=15))
        if not values:
            raise LookupError("候補なし")
    except Exception as exc:
        message = f"{backend} のモデル候補を取得できませんでした（{type(exc).__name__}）"
        print(json.dumps(envelope("error", {"message": message}), ensure_ascii=False) if json_output else message)
        return 1
    print(
        json.dumps(envelope("models_available", {"backend": backend, "models": values}), ensure_ascii=False)
        if json_output
        else "\n".join(values)
    )
    return 0
