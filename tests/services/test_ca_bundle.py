"""``tool exec --python`` の子が使う証明書の束の判定（#2602）。"""

from __future__ import annotations

import sys

import pytest

from doggies.services import ca_bundle


@pytest.fixture(autouse=True)
def _no_host_setting(monkeypatch):
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)


def test_host_setting_wins(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setenv("SSL_CERT_FILE", "/corp/ca.pem")
    assert ca_bundle.exec_python_ca_bundle() == ("host", {})


def test_dev_runtime_is_left_alone(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert ca_bundle.exec_python_ca_bundle() == ("runtime", {})


def test_frozen_points_at_certifi(monkeypatch):
    import certifi

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert ca_bundle.exec_python_ca_bundle() == ("certifi", {"SSL_CERT_FILE": certifi.where()})


def test_frozen_without_a_bundle_is_none(monkeypatch, tmp_path):
    import certifi

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(certifi, "where", lambda: str(tmp_path / "missing.pem"))
    assert ca_bundle.exec_python_ca_bundle() == ("none", {})
