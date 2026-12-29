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
        "akf_version": 1,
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
        ({"akf_version": 3}, "unsupported_format"),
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
    legacy = payload_of()
    legacy["format"] = legacy.pop("akf_version")
    source.write_bytes(signed(key, legacy))
    first = activation.import_file(source, home=home, now=NOW, public_key_pem=pem)
    assert (first["result"], first["stored"]) == ("ok", "copied")
    assert (activation.activation_dir(home) / first["file"]).read_bytes() == source.read_bytes()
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


def record_of(alias: str, **changes: str) -> dict:
    target = {"os": "windows", "machine": "pc-001", "domain": "corp", "username": "Taro", **changes}
    return {"target": target, "alias": {"name": alias}}


@pytest.mark.parametrize(
    "changes",
    [{}, {"os": "macos"}, {"domain": "other"}, {"machine": "PC-002"}, {"name": "other"}],
)
def test_versions_match_the_same_account(key, changes):
    # 別名は照合する OS ユーザーの名前と同じでも許可を与えない。
    account = ACCOUNT | changes
    old = check(key, signed(key, payload_of()), account=account)
    new = check(key, signed(key, payload_of(akf_version=2, accounts=[record_of(account["name"])])), account=account)
    assert old == new
    assert new["result"] == ("account_not_listed" if changes else "ok")


def test_target_shape_and_optional_domain(key):
    record = record_of("member-a")
    del record["target"]["domain"]
    assert check(key, signed(key, payload_of(akf_version=2, accounts=[record])))["result"] == "ok"
    for invalid in (record | {"group": "x"}, record_of("x", group="x"), record_of("x", name="Taro"), ACCOUNT):
        assert check(key, signed(key, payload_of(akf_version=2, accounts=[invalid])))["result"] == "account_not_listed"
    assert check(key, signed(key, payload_of(accounts=[record])))["result"] == "account_not_listed"


@pytest.mark.parametrize("alias", [None, {}, {"name": "  "}, {"next": "x"}, {"name": 1}])
def test_default_usage_name_matches_index(key, tmp_path, monkeypatch, alias):
    from doggies.commands.index.files import owner_name

    monkeypatch.setattr(activation, "current_account", lambda: dict(ACCOUNT))
    monkeypatch.setenv("USER", "not-the-owner")
    store = activation.activation_dir(tmp_path)
    store.mkdir(parents=True)
    record = record_of("unused")
    if alias is None:
        del record["alias"]
    else:
        record["alias"] = alias
    (store / "new.json").write_bytes(signed(key, payload_of(akf_version=2, accounts=[record])))
    (store / "old.json").write_bytes(signed(key, payload_of()))
    assert activation.usage_name(home=tmp_path, now=NOW, public_key_pem=pem_of(key)) == owner_name()
    assert activation.usage_name(home=tmp_path, now=NOW, public_key_pem="") == owner_name()


@pytest.mark.parametrize("field", ["format", "akf_version"])
def test_alias_is_only_for_aggregation(key, tmp_path, monkeypatch, field):
    from doggies.commands import conversation_history
    from doggies.commands.index.files import owner_name
    from doggies.services import local_identity

    first = record_of("member-a")
    first["alias"]["future"] = {"label": "extra"}
    second = record_of("member-a", machine="PC-002", username="A004821")
    payload = payload_of(akf_version=2, accounts=[first, second])
    payload[field] = payload.pop("akf_version")
    data = signed(key, payload)
    clients = []
    owners = []
    for account in (ACCOUNT, ACCOUNT | {"machine": "PC-002", "name": "A004821"}):
        monkeypatch.setattr(activation, "current_account", lambda account=account: account)
        monkeypatch.setattr("socket.gethostname", lambda account=account: account["machine"])
        home = tmp_path / account["machine"]
        store = activation.activation_dir(home)
        store.mkdir(parents=True)
        (store / "key.json").write_bytes(data)
        assert activation.usage_name(home=home, now=NOW, public_key_pem=pem_of(key)) == "member-a"
        status = activation.status(home=home, now=NOW, public_key_pem=pem_of(key))
        assert status["allowed"] and status["files"][0]["accounts_count"] == 2
        assert "member-a" not in json.dumps(status)
        owners.append(owner_name())
        clients.append(local_identity.client_id(home=home))
    assert owners[0] != owners[1]
    record = {"client_id": clients[0], "backend": "claude"}
    assert conversation_history.fork_reason(record, client=clients[0], backend="claude") is None
    assert (
        conversation_history.fork_reason(record, client=clients[1], backend="claude")
        == conversation_history.OTHER_CLIENT
    )


def test_only_valid_matching_aliases_compete_by_issue_time_then_name(key, tmp_path, monkeypatch):
    from doggies.commands.index.files import owner_name

    monkeypatch.setattr(activation, "current_account", lambda: dict(ACCOUNT))
    store = activation.activation_dir(tmp_path)
    store.mkdir(parents=True)

    def name() -> str:
        return activation.usage_name(home=tmp_path, now=NOW, public_key_pem=pem_of(key))

    bad = payload_of(akf_version=2, accounts=[record_of("invalid")], issued_at=NOW.isoformat())
    (store / "expired.json").write_bytes(signed(key, bad | {"expires_at": NOW.isoformat()}))
    (store / "future.json").write_bytes(signed(key, bad | {"effective_from": (NOW + timedelta(days=1)).isoformat()}))
    (store / "tampered.json").write_bytes(signed(key, bad).replace(b"invalid", b"modified"))
    (store / "other.json").write_bytes(signed(key, bad | {"accounts": [record_of("invalid", machine="PC-002")]}))
    assert name() == owner_name()
    records = [record_of("member-z"), record_of("member-b"), record_of("aaa", username="other")]
    options = [
        payload_of(akf_version=2, accounts=[record_of("aaa")], issued_at="2026-12-01T10:30:00+10:00"),
        payload_of(akf_version=2, accounts=records),
        payload_of(akf_version=2, accounts=[record_of("member-c")]),
    ]
    for order in (options, reversed(options)):
        for i, payload in enumerate(order):
            (store / f"{i}.json").write_bytes(signed(key, payload))
        assert name() == "member-b"
        records.reverse()


@pytest.mark.parametrize("version", [1, 2])
def test_signed_version_fields(key, version):
    payload = payload_of(akf_version=version)
    if version == 2:
        payload["accounts"] = [record_of("member")]
    legacy = dict(payload)
    legacy["format"] = legacy.pop("akf_version")
    for body in (legacy, payload, payload | legacy):
        assert check(key, signed(key, body))["result"] == "ok"

    # 既存の署名を新名に付け替えることはできない。
    document = json.loads(signed(key, legacy))
    document["payload"] = payload
    assert check(key, json.dumps(document).encode())["result"] == "bad_signature"


@pytest.mark.parametrize("invalid", [None, True, 1.0, "1", 3])
def test_version_never_falls_back_to_other_field(key, invalid):
    for field, other in (("akf_version", "format"), ("format", "akf_version")):
        payload = payload_of() | {field: invalid, other: 1}
        assert check(key, signed(key, payload)) == {"result": "malformed"}


def test_inconsistent_or_missing_version(key):
    payload = payload_of()
    assert check(key, signed(key, payload | {"format": 2}))["result"] == "malformed"
    del payload["akf_version"]
    assert check(key, signed(key, payload))["result"] == "unsupported_format"


@pytest.mark.parametrize("field", ["format", "akf_version"])
@pytest.mark.parametrize("value", [None, True, 1.0, "1", 3, {"name": "非公開の入力"}])
def test_invalid_version_does_not_echo_unverified_input(key, field, value):
    document = {"payload": {field: value}, "signature": ""}
    assert check(key, json.dumps(document).encode()) == {"result": "unsupported_format"}
