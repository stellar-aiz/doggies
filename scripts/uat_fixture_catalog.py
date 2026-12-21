"""試験案件も通常の巡回で本人の目録を作る。"""

import io
import os
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from uat_fixture_paths import fixture_home

from doggies.commands.doberman.patrol import run_index, run_patrol
from doggies.commands.index import shared


def prepare_catalog(project: Path, target: str | None = None) -> None:
    """対象別の整備か全件の再構築を行う。端末識別子の保存先は画面からの実行と揃える。"""
    home = fixture_home(project.parent.parent)
    with patch.dict(os.environ, HOME=str(home), USERPROFILE=str(home)), redirect_stdout(io.StringIO()):
        status = run_patrol(str(project), target=target, limit=0) if target else run_index(str(project))
        if status:
            raise RuntimeError("fixture_catalog_failed")
        with shared.object_reader(project, check=True):
            pass
