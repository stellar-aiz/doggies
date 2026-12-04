"""``make_sized_file`` が Windows でも実ディスクを使わないこと（#3226）。"""

from __future__ import annotations

import sys

import pytest

from tests.sized_file_fixtures import allocated_size


@pytest.mark.skipif(sys.platform != "win32", reason="ディスク上のサイズの測り方は Windows 用")
def test_write_ggml_model_does_not_allocate_the_size_on_disk(tmp_path, write_ggml_model):
    """論理サイズはモデルと同じで、ディスク上のサイズは 1MB 未満。 # [LOGIC]"""
    size = 600_000_000
    path = write_ggml_model(tmp_path / "ggml-big.bin", size)
    assert path.stat().st_size == size
    assert allocated_size(path) < 1_000_000
