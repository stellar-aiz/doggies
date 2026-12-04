"""shepherd 固有の join docker helper のテスト（#913 S1a → #1494 で seam 部を分離 → #1803 で
auth 検出を撤去 → #1804 で ``_ensure_docker`` のエラー文を復活・新設）。

confinement seam（``run_confined`` / ``launch_confined`` / sentinel / enforcement 解決）は
#1494 で ``services/confinement`` へ移設し、テストも ``tests/services/confinement/test_seam.py``
へ移った。ここに残るのは ``shepherd join --container``（meeting image）だけが使う
``_ensure_docker`` の存在確認とエラー文である。
"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from click import ClickException

from doggies.commands.shepherd import runner


def test_ensure_docker_passes_when_image_present(monkeypatch):
    monkeypatch.setattr(runner.shutil, "which", lambda cmd: "/usr/local/bin/docker")
    with patch.object(runner.subprocess, "run") as run:
        run.return_value.returncode = 0
        runner._ensure_docker("doggies-shepherd-meeting:latest")


def test_ensure_docker_raises_when_docker_missing(monkeypatch):
    monkeypatch.setattr(runner.shutil, "which", lambda cmd: None)
    with pytest.raises(ClickException, match="Zoom 会議参加には docker が見つかりません"):
        runner._ensure_docker("doggies-shepherd-meeting:latest")


def test_ensure_docker_error_is_context_independent_when_image_missing(monkeypatch):
    """image 不在時のエラー文は、実行文脈（doggies リポジトリ内かどうか）に依らず
    次の一手が分かること（#1804）: リポジトリでの ``make container`` と
    ``DOGGIES_CONTAINER_IMAGE`` 差し替えの両方を案内し、素の ``make container`` 単独
    指示ではない。"""
    monkeypatch.setattr(runner.shutil, "which", lambda cmd: "/usr/local/bin/docker")
    with patch.object(runner.subprocess, "run") as run:
        run.return_value.returncode = 1
        with pytest.raises(ClickException) as exc_info:
            runner._ensure_docker("doggies-shepherd-meeting:latest")

    message = str(exc_info.value)
    assert "リポジトリ" in message
    assert "DOGGIES_CONTAINER_IMAGE" in message
    assert "doggies-shepherd-meeting:latest" in message
