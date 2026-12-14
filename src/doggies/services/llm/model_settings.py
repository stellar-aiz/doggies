"""処理ごとのモデル指定。隔離した子には選択済み接続先の指定だけを渡す。"""

from __future__ import annotations

import json
import os
import re
from dataclasses import replace

from doggies.models.settings import Settings
from doggies.services.llm.ports import StageSpec

_ENV = "DOGGIES_STAGE_MODELS"


def overrides(backend: str) -> dict[str, str]:
    from doggies.services.confinement import is_confined

    if is_confined():
        return json.loads(os.environ.get(_ENV, "{}"))
    prefix = backend + "."
    return {
        k.removeprefix(prefix): v
        for k, v in Settings.load_user().llm.stage_models.items()
        if k.startswith(prefix) and re.fullmatch(r"[a-z0-9-]{1,100}", k.removeprefix(prefix))
    }


def child_models(backend: str) -> dict[str, str]:
    values = overrides(backend)
    return {_ENV: json.dumps(values)} if values else {}


def configured(spec: StageSpec, backend: str, values: dict[str, str]) -> StageSpec:
    model = values.get(spec.name)
    if not model or not getattr(spec.models, backend, None):
        return spec
    return replace(spec, models=replace(spec.models, **{backend: model}), user_model=model)


def explain_failure(spec: StageSpec, backend: str, error: Exception) -> None:
    """既存の例外分類と原因を保って、指定の確認方法を添える。"""
    if spec.user_model and len(error.args) == 1 and isinstance(error.args[0], str):
        error.args = (
            f"{error}（{spec.name} / {backend} / {spec.user_model}。"
            "設定 → AIプロバイダー → 高度な設定で指定を確認するか「既定に戻す」を選んでください）",
        )
