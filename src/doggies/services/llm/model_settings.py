"""処理ごとのモデル指定。隔離した子には選択済み接続先の指定だけを渡す。"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Literal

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


@dataclass(frozen=True)
class ModelSelection:
    """処理の宣言と区別し、起動時に確定した値とその出典を一緒に渡す。"""

    default_model: str | None
    model: str | None
    source: Literal["frontmatter", "user", "runtime"]

    def explain_failure(self, stage: str, backend: str, error: Exception) -> None:
        """既存の例外分類と原因を保って、指定の確認方法を添える。"""
        if self.source == "user" and len(error.args) == 1 and isinstance(error.args[0], str):
            error.args = (
                f"{error}（{stage} / {backend} / {self.model}。"
                "設定 → AIプロバイダー → 高度な設定で指定を確認するか「Doggies に任せる」を選んで保存してください）",
            )


def resolve_model(
    spec: StageSpec, backend: str, *, user: str | None = None, runtime: str | None = None
) -> ModelSelection:
    """未対応の接続先は指定で有効にしない。既定値と同じ指定でも出典を残す。"""
    default = getattr(spec.models, backend, None)
    if default and runtime:
        return ModelSelection(default, runtime, "runtime")
    if default and user:
        return ModelSelection(default, user, "user")
    return ModelSelection(default, default, "frontmatter")
