"""activation key file の検証と置き場（``services/activation.py``）。"""

from __future__ import annotations

import base64
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

from doggies.services import activation

NOW = datetime(2027, 1, 15, 12, 0, tzinfo=timezone(timedelta(hours=9)))
ACCOUNT = {"os": "windows", "machine": "PC-001", "domain": "CORP", "name": "taro"}


@pytest.fixture(scope="module")
def key() -> ec.EllipticCurvePrivateKey:
    return ec.generate_private_key(ec.SECP256R1())


def pem_of(key: ec.EllipticCurvePrivateKey) -> str:
    return (
        key.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode("ascii")
    )


def payload_of(**overrides: object) -> dict:
    payload = {
        "format": 1,
        "company": "例の会社",
        "issued_at": "2026-12-01T10:30:00+09:00",
        "effective_from": "2027-01-01T00:00:00+09:00",
        "expires_at": "2027-03-31T23:59:00+09:00",
        "contracted_max_accounts": 10,
        "accounts": [{"os": "windows", "machine": "pc-001", "domain": "corp", "name": "Taro"}],
    }
    payload.update(overrides)
    return payload


def signed(key: ec.EllipticCurvePrivateKey, payload: dict, *, indent: int | None = 2) -> bytes:
    """Key Vault の ES256 と同じ形（r と s を 32 バイトずつ並べた base64url）で署名したファイル。"""
    r, s = decode_dss_signature(key.sign(activation.canonical_payload(payload), ec.ECDSA(hashes.SHA256())))
    raw = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    signature = base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")
    return json.dumps({"payload": payload, "signature": signature}, ensure_ascii=False, indent=indent).encode("utf-8")


def check(key: ec.EllipticCurvePrivateKey, data: bytes, *, account: dict = ACCOUNT, now: datetime = NOW) -> dict:
    return activation.check_bytes(data, account=account, now=now, public_key_pem=pem_of(key))


def test_ok_ignores_case_and_file_layout(key):
    for indent in (None, 2):
        result = check(key, signed(key, payload_of(), indent=indent))
        assert result["result"] == "ok"
        assert result["company"] == "例の会社"
        assert result["accounts_count"] == 1


def test_record_without_domain_matches_any_domain(key):
    payload = payload_of(accounts=[{"os": "windows", "machine": "PC-001", "name": "taro"}])
    assert check(key, signed(key, payload))["result"] == "ok"


@pytest.mark.parametrize(
    "record",
    [
        {"os": "windows", "machine": "pc-002", "name": "taro"},
        {"os": "macos", "machine": "pc-001", "name": "taro"},
        {"os": "windows", "machine": "pc-001", "domain": "other", "name": "taro"},
        {"os": "windows", "machine": "pc-001"},
        {"os": "windows", "machine": "pc-001", "name": "taro", "group": "x"},
        "taro",
    ],
)
def test_account_not_listed(key, record):
    assert check(key, signed(key, payload_of(accounts=[record])))["result"] == "account_not_listed"


def test_record_with_domain_does_not_match_account_without_domain(key):
    account = {"os": "macos", "machine": "mbp", "name": "taro"}
    payload = payload_of(accounts=[{"os": "macos", "machine": "mbp", "domain": "corp", "name": "taro"}])
    assert check(key, signed(key, payload), account=account)["result"] == "account_not_listed"


def test_tampered_payload_is_bad_signature(key):
    document = json.loads(signed(key, payload_of()))
    document["payload"]["expires_at"] = "2099-12-31T00:00:00+09:00"
    result = check(key, json.dumps(document).encode("utf-8"))
    assert result == {"result": "bad_signature"}


def test_other_key_is_bad_signature(key):
    other = ec.generate_private_key(ec.SECP256R1())
    assert check(key, signed(other, payload_of()))["result"] == "bad_signature"


def test_time_window(key):
    data = signed(key, payload_of())
    before = datetime(2026, 12, 31, 23, 59, tzinfo=NOW.tzinfo)
    after = datetime(2027, 3, 31, 23, 59, tzinfo=NOW.tzinfo)
    assert check(key, data, now=before)["result"] == "not_yet_effective"
    assert check(key, data, now=after)["result"] == "expired"


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"format": 2}, "unsupported_format"),
        ({"expires_at": "2027-03-31"}, "malformed"),
        ({"effective_from": None}, "malformed"),
        ({"accounts": {}}, "malformed"),
    ],
)
def test_shape(key, overrides, expected):
    assert check(key, signed(key, payload_of(**overrides)))["result"] == expected


@pytest.mark.parametrize("data", [b"", b"\xff", b"[]", b'{"payload": {}}', b'{"payload": [], "signature": "x"}'])
def test_malformed_bytes(key, data):
    assert check(key, data) == {"result": "malformed"}


def test_empty_builtin_key_fails_closed(key, monkeypatch):
    monkeypatch.delenv(activation.PUBLIC_KEY_ENV, raising=False)
    result = activation.check_bytes(signed(key, payload_of()), account=ACCOUNT, now=NOW)
    assert result == {"result": "public_key_missing"}


def test_import_and_status(key, tmp_path: Path, monkeypatch):
    monkeypatch.setattr(activation, "current_account", lambda: dict(ACCOUNT))
    home = tmp_path / "home"
    pem = pem_of(key)
    assert activation.status(home=home, now=NOW, public_key_pem=pem)["allowed"] is False

    source = tmp_path / "doggieskey-example-20261201.json"
    source.write_bytes(signed(key, payload_of()))
    first = activation.import_file(source, home=home, now=NOW, public_key_pem=pem)
    assert (first["result"], first["stored"]) == ("ok", "copied")
    again = activation.import_file(source, home=home, now=NOW, public_key_pem=pem)
    assert (again["stored"], again["file"]) == ("existing", first["file"])

    # 更新のファイルを早めに読み込んでも、今のファイルは残る
    renewal = tmp_path / "renewal.json"
    renewal.write_bytes(
        signed(key, payload_of(effective_from="2027-04-01T00:00:00+09:00", expires_at="2027-06-30T00:00:00+09:00"))
    )
    assert activation.import_file(renewal, home=home, now=NOW, public_key_pem=pem)["stored"] == "copied"

    refused = tmp_path / "other.json"
    refused.write_bytes(signed(key, payload_of(accounts=[])))
    result = activation.import_file(refused, home=home, now=NOW, public_key_pem=pem)
    assert (result["result"], result["stored"]) == ("account_not_listed", "refused")

    status = activation.status(home=home, now=NOW, public_key_pem=pem)
    assert status["allowed"] is True
    assert sorted(entry["result"] for entry in status["files"]) == ["not_yet_effective", "ok"]
    assert status["account"] == ACCOUNT


def test_import_missing_file(tmp_path: Path):
    result = activation.import_file(tmp_path / "none.json", home=tmp_path)
    assert (result["result"], result["stored"]) == ("unreadable", "refused")


def test_builtin_key_comes_from_build_input(key, tmp_path: Path, monkeypatch):
    data = signed(key, payload_of())
    # 開発の実行は env を読む
    monkeypatch.setenv(activation.PUBLIC_KEY_ENV, pem_of(key))
    assert activation.check_bytes(data, account=ACCOUNT, now=NOW)["result"] == "ok"
    # 配布ビルドは焼き込まれたファイルだけを読む（起動時の env では入れ替わらない）
    monkeypatch.setattr(activation.sys, "frozen", True, raising=False)
    monkeypatch.setattr(activation.paths, "resolve_repo_root", lambda: tmp_path)
    assert activation.check_bytes(data, account=ACCOUNT, now=NOW) == {"result": "public_key_missing"}
    (tmp_path / activation.PUBLIC_KEY_FILENAME).write_text(pem_of(key), encoding="ascii")
    monkeypatch.delenv(activation.PUBLIC_KEY_ENV)
    assert activation.check_bytes(data, account=ACCOUNT, now=NOW)["result"] == "ok"


def test_is_public_key(key):
    assert activation.is_public_key(pem_of(key))
    other_curve = ec.generate_private_key(ec.SECP384R1())
    assert not activation.is_public_key(pem_of(other_curve))
    assert not activation.is_public_key("")
    assert not activation.is_public_key("鍵")
