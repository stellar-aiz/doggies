"""利用の許諾（activation key file）の検証と置き場。

fat のインストーラ（本体と依存を 1 つに固めた、配布者が顧客ごとに配る配布物）だけが、起動時にこの検証を
求める。求めるかどうかは desktop がビルド時に決め、ここは「置き場のファイルのどれかが通るか」だけを答える。
署名を確かめる公開鍵はソースに置かず、fat を作る配布者がビルド時に渡す（:func:`builtin_public_key`）。
OSS の配布物（slim）と、同梱の CLI を直接使う経路は検証を求めない。

ファイルの形::

    {"payload": {"akf_version": 2, "company": "…", "issued_at": "…", "effective_from": "…", "expires_at": "…",
                 "contracted_max_accounts": 10,
                 "accounts": [{"target": {"os": "windows", "machine": "…", "username": "…"}}]},
     "signature": "<base64url>"}

- 署名の対象は ``payload`` だけ。:func:`canonical_payload` の 1 通りの書き方（項目を名前順・空白なし・UTF-8）に
  並べ直してから、ECDSA P-256 / SHA-256 で確かめる。``signature`` は r と s を 32 バイトずつ並べた 64 バイトの
  base64url（Azure Key Vault の ES256 が返す形）。暗号化はしない
- 時刻（``effective_from``・``expires_at``）は時差つきの ISO 8601。判定はこの PC の時計で行う
- 版は ``akf_version``。旧名 ``format`` も読み、署名対象のキーは書き換えない。
- 形式 1 の ``accounts`` は ``os``・``machine``・``name`` が必須、``domain`` が任意。
  書いてある項目がすべて、この PC の値と大文字・小文字を区別せずに一致したら通す。知らない項目がある記録は通さない
- 形式 2 は各要素の ``target`` だけで照合する。形式 1 の ``name`` は ``target.username``。
  任意の ``alias.name`` は利用実績の集計専用。照合・書き手・会話の作成元には使わない
- 置き場は ``~/.doggies/activation/``。読み込んだファイルは中身の SHA256 を名前にして足していき、既存を上書きしない。
  1 つでもすべての確認を通れば使える

止める相手は悪意のない横展開で、時計の巻き戻し・環境変数の書き換え・改造は止めない（契約で扱う）。
"""

from __future__ import annotations

import base64
import getpass
import hashlib
import json
import os
import platform
import sys
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from doggies import paths
from doggies.services.local_identity import user_at_host

#: 署名を確かめる公開鍵（P-256 の PEM）を渡すビルド時の入力。fat を作る配布者が、自分の鍵の公開鍵を渡す。
#: ソースには鍵を置かない。対の秘密鍵は配布者が持つ。
PUBLIC_KEY_ENV = "DOGGIES_ACTIVATION_PUBLIC_KEY"

#: 配布ビルドに焼き込む公開鍵のファイル名。``scripts/gen_build_info.py`` がビルド時に ``PUBLIC_KEY_ENV`` から作り、
#: ``scripts/doggies-desktop.spec`` が ``resolve_repo_root()`` 直下へ同梱する（``build_info.json`` と同じ仕組み）。
PUBLIC_KEY_FILENAME = "activation_public_key.pem"

#: 読める ``payload.akf_version``。
AKF_VERSIONS = (1, 2)

#: 置き場に写すファイルの大きさの上限（バイト）。名簿が数千件でも収まる。
MAX_BYTES = 1024 * 1024

_ACCOUNT_REQUIRED = frozenset(("os", "machine", "name"))
_ACCOUNT_KEYS = _ACCOUNT_REQUIRED | {"domain"}
_OS_NAMES = {"win32": "windows", "darwin": "macos"}


def builtin_public_key() -> str:
    """このビルドが署名を確かめる公開鍵（PEM）。入っていなければ空で、どのファイルも ``public_key_missing`` で通さない。

    配布ビルドは焼き込まれたファイルだけを読む（起動時の環境変数では入れ替わらない）。開発の実行は
    ``PUBLIC_KEY_ENV`` を読む。
    """
    if getattr(sys, "frozen", False):
        try:
            return (paths.resolve_repo_root() / PUBLIC_KEY_FILENAME).read_text(encoding="ascii")
        except (OSError, UnicodeDecodeError):
            return ""
    return os.environ.get(PUBLIC_KEY_ENV, "")


def is_public_key(pem: str) -> bool:
    """``pem`` が、署名を確かめられる形（P-256 の公開鍵の PEM）か。ビルドが焼き込む前に確かめる。"""
    try:
        key = serialization.load_pem_public_key(pem.encode("ascii"))
    except (ValueError, TypeError, UnicodeEncodeError):
        return False
    return isinstance(key, ec.EllipticCurvePublicKey) and isinstance(key.curve, ec.SECP256R1)


def activation_dir(home: Path | None = None) -> Path:
    """読み込んだ activation key file の置き場（``~/.doggies/activation/``）。"""
    return paths.doggies_home(home) / "activation"


def current_account() -> dict[str, str]:
    """この PC のアカウント（照合に使う値そのもの）。許諾の画面はこれをそのまま表示する。"""
    account = {
        "os": _OS_NAMES.get(sys.platform, "linux"),
        "machine": os.environ.get("COMPUTERNAME") or platform.node(),
        "name": getpass.getuser(),
    }
    domain = os.environ.get("USERDOMAIN") if sys.platform == "win32" else None
    if domain:
        account["domain"] = domain
    return account


def canonical_payload(payload: dict[str, Any]) -> bytes:
    """署名の対象になる、``payload`` の 1 通りの書き方。発行の道具も同じ関数で並べ直す。"""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _account_matches(record: Any, account: dict[str, str], version: int) -> bool:
    if not isinstance(record, dict):
        return False
    if version == 2:
        if not record.keys() <= {"target", "alias"}:
            return False
        target = record.get("target")
        if not isinstance(target, dict) or "username" not in target or "name" in target:
            return False
        record = dict(target)
        record["name"] = record.pop("username")
    if not _ACCOUNT_REQUIRED <= record.keys() <= _ACCOUNT_KEYS:
        return False
    return all(
        isinstance(value, str) and value.casefold() == account.get(key, "").casefold() for key, value in record.items()
    )


def _alias(record: dict) -> str:
    alias = record.get("alias")
    name = alias.get("name") if isinstance(alias, dict) else None
    return name.strip() if isinstance(name, str) else ""


def _aware(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _signature_valid(payload: dict[str, Any], signature: str, public_key_pem: str) -> bool:
    try:
        raw = base64.urlsafe_b64decode(signature + "=" * (-len(signature) % 4))
        key = serialization.load_pem_public_key(public_key_pem.encode("ascii"))
    except (ValueError, TypeError):
        return False
    if len(raw) != 64 or not isinstance(key, ec.EllipticCurvePublicKey):
        return False
    der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    try:
        key.verify(der, canonical_payload(payload), ec.ECDSA(hashes.SHA256()))
    except InvalidSignature:
        return False
    return True


def check_bytes(
    data: bytes, *, account: dict[str, str], now: datetime, public_key_pem: str | None = None
) -> dict[str, Any]:
    """1 つのファイルの中身を確かめる。``result`` は ``ok`` か、最初に落ちた確認の名前。

    確認の順は、形 → 版 → 署名 → 開始 → 期限 → アカウント。署名を通る前の中身は信用しないので、``company`` などの
    添える項目は署名を通ったときだけ返す。名簿の中身（ほかの人の PC とユーザーの名前）は返さない（件数だけ）。
    """
    result, _ = _check(data, account=account, now=now, public_key_pem=public_key_pem)
    return result


def _akf_version(payload: dict[str, Any]) -> int | Literal["malformed", "unsupported_format"]:
    """署名対象に手を加えず、対応する版か固定の失敗理由だけを返す。"""
    version = payload.get("akf_version", payload.get("format"))
    if "akf_version" in payload and "format" in payload:
        legacy = payload["format"]
        if type(version) is not int or type(legacy) is not int or version != legacy:
            return "malformed"
    if type(version) is not int or version not in AKF_VERSIONS:
        return "unsupported_format"
    return version


def _check(
    data: bytes, *, account: dict[str, str], now: datetime, public_key_pem: str | None
) -> tuple[dict[str, Any], list[str]]:
    """本人分の別名は検証後にだけ取り出し、CLI や診断ログへ返す情報と分ける。"""
    pem = builtin_public_key() if public_key_pem is None else public_key_pem
    try:
        document = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return {"result": "malformed"}, []
    payload = document.get("payload") if isinstance(document, dict) else None
    signature = document.get("signature") if isinstance(document, dict) else None
    if not isinstance(payload, dict) or not isinstance(signature, str):
        return {"result": "malformed"}, []
    version = _akf_version(payload)
    if isinstance(version, str):
        return {"result": version}, []
    if not pem.strip():
        return {"result": "public_key_missing"}, []
    if not _signature_valid(payload, signature, pem):
        return {"result": "bad_signature"}, []

    accounts = payload.get("accounts")
    effective_from, expires_at = _aware(payload.get("effective_from")), _aware(payload.get("expires_at"))
    detail = {
        "company": payload.get("company"),
        "issued_at": payload.get("issued_at"),
        "effective_from": payload.get("effective_from"),
        "expires_at": payload.get("expires_at"),
        "contracted_max_accounts": payload.get("contracted_max_accounts"),
        "accounts_count": len(accounts) if isinstance(accounts, list) else None,
    }
    if effective_from is None or expires_at is None or not isinstance(accounts, list):
        return {"result": "malformed", **detail}, []
    if now < effective_from:
        return {"result": "not_yet_effective", **detail}, []
    if now >= expires_at:
        return {"result": "expired", **detail}, []
    matches = [record for record in accounts if _account_matches(record, account, version)]
    if not matches:
        return {"result": "account_not_listed", **detail}, []
    return {"result": "ok", **detail}, [name for record in matches if (name := _alias(record))]


def _read(path: Path) -> bytes | None:
    try:
        if paths.is_link(path) or not path.is_file() or path.stat().st_size > MAX_BYTES:
            return None
        return path.read_bytes()
    except OSError:
        return None


def _stored_files(store: Path) -> Iterator[tuple[str, bytes | None]]:
    try:
        names = sorted(entry.name for entry in store.iterdir() if entry.name.endswith(".json"))
    except OSError:
        names = []
    for name in names:
        yield name, _read(store / name)


def usage_name(*, home: Path | None = None, now: datetime | None = None, public_key_pem: str | None = None) -> str:
    """集計名をホストで決める。最新の発行日時を優先し、同時なら辞書順の先頭を使う。"""
    pem = builtin_public_key() if public_key_pem is None else public_key_pem
    if not pem.strip():
        return user_at_host()
    now = now or datetime.now().astimezone()
    account = current_account()
    candidates: list[tuple[datetime, str]] = []
    for _, data in _stored_files(activation_dir(home)):
        if data is None:
            continue
        result, names = _check(data, account=account, now=now, public_key_pem=pem)
        if names:
            issued = _aware(result["issued_at"]) or datetime.min.replace(tzinfo=timezone.utc)
            candidates.extend((issued, name) for name in names)
    if not candidates:
        return user_at_host()
    newest = max(issued for issued, _ in candidates)
    return min(name for issued, name in candidates if issued == newest)


def status(
    *, home: Path | None = None, now: datetime | None = None, public_key_pem: str | None = None
) -> dict[str, Any]:
    """置き場のファイルを順に確かめた結果。``allowed`` は、1 つでも ``ok`` があれば真。"""
    now = now or datetime.now().astimezone()
    account = current_account()
    store = activation_dir(home)
    files: list[dict[str, Any]] = []
    for name, data in _stored_files(store):
        checked = (
            {"result": "unreadable"}
            if data is None
            else check_bytes(data, account=account, now=now, public_key_pem=public_key_pem)
        )
        files.append({"file": name, **checked})
    return {
        "allowed": any(entry["result"] == "ok" for entry in files),
        "account": account,
        "store": str(store),
        "checked_at": now.isoformat(timespec="seconds"),
        "files": files,
    }


def import_file(
    source: Path, *, home: Path | None = None, now: datetime | None = None, public_key_pem: str | None = None
) -> dict[str, Any]:
    """利用者が選んだファイルを確かめ、通るもの（と、開始の時刻を待つだけのもの）を置き場へ写す。

    署名が合わない・期限が切れている・この PC のアカウントが無いファイルは写さない。同じ中身が既にあれば写さない
    （``stored`` は ``existing``）。返すのは ``check_bytes`` の結果に ``stored`` と ``file`` を足したもの。
    """
    now = now or datetime.now().astimezone()
    data = _read(source)
    if data is None:
        return {"result": "unreadable", "stored": "refused", "file": None}
    checked = check_bytes(data, account=current_account(), now=now, public_key_pem=public_key_pem)
    if checked["result"] not in ("ok", "not_yet_effective"):
        return {**checked, "stored": "refused", "file": None}
    store = activation_dir(home)
    name = f"{hashlib.sha256(data).hexdigest()[:32]}.json"
    target = store / name
    try:
        store.mkdir(parents=True, exist_ok=True)
        if paths.is_link(store):
            return {
                **checked,
                "result": "store_unwritable",
                "stored": "refused",
                "file": None,
                "error": "store_is_link",
            }
        if target.exists():
            return {**checked, "stored": "existing", "file": name}
        with open(target, "xb") as handle:
            handle.write(data)
    except OSError as exc:
        return {**checked, "result": "store_unwritable", "stored": "refused", "file": None, "error": type(exc).__name__}
    return {**checked, "stored": "copied", "file": name}
