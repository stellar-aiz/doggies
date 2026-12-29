"""端末 ID の互換性、競合と隔離を検証する。"""

import pytest

from doggies.paths import user_config_dir
from doggies.services import confinement, local_identity


def test_existing_client_id_is_preserved(tmp_path):
    path = user_config_dir(tmp_path) / "client-id"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"a" * 32 + b"\n")
    assert local_identity.client_id(home=tmp_path) == "a" * 32
    assert path.read_bytes() == b"a" * 32 + b"\n"


def test_confined_child_only_validates(tmp_path, monkeypatch):
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    assert local_identity.is_client_id("a" * 32)
    with pytest.raises(PermissionError):
        local_identity.client_id(home=tmp_path)
    assert not user_config_dir(tmp_path).exists()


def test_client_id_is_made_once_and_kept(tmp_path):
    config = user_config_dir(tmp_path)
    first = local_identity.client_id(home=tmp_path)
    assert local_identity.is_client_id(first)
    assert local_identity.client_id(home=tmp_path) == first  # 再起動しても同じ
    assert [p.name for p in config.iterdir()] == ["client-id"]  # 一時ファイルを残さない


def test_client_id_converges_when_started_together(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    config = user_config_dir(tmp_path)
    with ThreadPoolExecutor(8) as pool:
        ids = set(pool.map(lambda _: local_identity.client_id(home=tmp_path), range(16)))
    assert len(ids) == 1
    assert [p.name for p in config.iterdir()] == ["client-id"]


def test_broken_client_id_is_not_remade(tmp_path):
    config = user_config_dir(tmp_path)
    config.mkdir(parents=True)
    (config / "client-id").write_text("", "ascii")  # 書き込み途中で止まった旧い形など
    with pytest.raises(ValueError, match="client_id_invalid"):
        local_identity.client_id(home=tmp_path)
    assert (config / "client-id").read_text("ascii") == ""
