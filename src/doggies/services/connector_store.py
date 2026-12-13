"""connector の置き場と connector.json の読み取り（#2495）。

置き場は ``~/.doggies/connectors/<name>/``（``paths.connectors_dir``。host だけ、どの檻にも開けない）。
``connector add`` が git clone して、解決した commit に detached で置いた作業ツリーが 1 entry になる。

このモジュールは **connector のコードを実行も import もしない**。discover（置き場の entry を見つける）・
manifest（connector.json を schema で検査し、entrypoint の実在を見る）・dependency（``requires.doggies``）の
3 つの静的判定だけを扱う。``connector add`` / ``connector list`` / ``doctor env`` が同じ関数を通るので、
判定が食い違わない。

``.git`` の読み取り・schema の不備の写し方・版の照合は plugin と同じ部品を使う（``plugin_store`` /
``plugin_loader``）。connector 固有なのは置き場・manifest の形・記録の語彙（``connector_lifecycle``）。
"""

from __future__ import annotations

import functools
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from doggies import __version__, paths
from doggies.services.jsonl_envelope import envelope
from doggies.services.plugin_loader import requires_errors
from doggies.services.plugin_store import (
    PluginError,
    redact_credentials,
    read_origin_url,
    iter_entry_paths,
    read_revision,
    schema_errors,
)

#: connector.json（#2495 修正提案 1）。
MANIFEST_NAME = "connector.json"

#: この本体が読む connector.json の版（``requires.connector_api``）。
CONNECTOR_API_VERSION = 1

#: この本体が使う能力（connector.json の ``provides``）。本体は connector を名前ではなく能力で選ぶ（#3506）。
#: ここに無い名前を宣言した connector も導入できる。本体はその能力を呼ばず、名前を ``unused_provides`` に残す。
NOTIFICATION = "notification"
MEETING_SESSION = "meeting_session"
CONVERSATIONS = "conversations"
MENTIONS = "mentions"
KNOWN_CAPABILITIES = frozenset({NOTIFICATION, MEETING_SESSION, CONVERSATIONS, MENTIONS})

#: 判定する phase。add / list / doctor env の全部がここまでを行う。
CHECKED_PHASES: tuple[str, ...] = ("discover", "manifest", "dependency")

#: 信頼のモデル（#2495 修正提案 2）。``connector add`` が必ず表示する。
TRUST_MODEL = (
    "connector は、あなたが信頼して導入する host の拡張です。通知のたびに doggies 同梱のインタプリタ上の"
    "別プロセスとして、檻の外（host）であなたの権限で動き、設定した資格情報（token など）を受け取ります。"
    "LLM の隔離と同じ sandbox ではありません。信頼できる取得元の connector だけを追加してください。"
    "add と list は connector のコードを実行しません。"
)


def connectors_root() -> Path:
    """``~/.doggies/connectors``（host だけ。どの檻にも開けない）。置き場の原則は ``paths`` の docstring。"""
    return paths.connectors_dir()


def schema_path() -> Path:
    from doggies.assets import SCHEMA_DIR

    return SCHEMA_DIR / "connector.schema.json"


class ConnectorError(PluginError):
    """connector の導入の失敗。``detail_code`` は ``connector_lifecycle`` の台帳の語（形は ``PluginError`` と同じ）。"""


@functools.lru_cache(maxsize=1)
def _validator() -> Any:
    import jsonschema

    return jsonschema.Draft202012Validator(json.loads(schema_path().read_text(encoding="utf-8")))


def _api_mismatch(data: Any) -> dict[str, str] | None:
    """``requires.connector_api`` が整数で、この本体の版でなければその不備（schema より先に見る）。"""
    requires = data.get("requires") if isinstance(data, dict) else None
    api = requires.get("connector_api") if isinstance(requires, dict) else None
    if not isinstance(api, int) or isinstance(api, bool) or api == CONNECTOR_API_VERSION:
        return None
    want = CONNECTOR_API_VERSION
    message = (
        f"connector_api {api} の connector.json は読めません。この doggies が読むのは connector_api {want} だけです"
    )
    return {"key": "requires.connector_api", "message": message}


def _entrypoint_error(data: dict[str, Any], checkout: Path) -> dict[str, str] | None:
    """entrypoint が checkout の中の実在のファイルでなければその不備。symlink は実体が checkout の中なら可。"""
    entrypoint = data["entrypoint"]
    target = checkout / entrypoint
    try:
        inside = target.resolve().is_relative_to(checkout.resolve())
    except OSError:
        inside = False
    if not inside:
        return {"key": "entrypoint", "message": f"{entrypoint} の実体が connector の外を指しています"}
    if not target.is_file():
        return {"key": "entrypoint", "message": f"{entrypoint} がありません（connector の中の .py）"}
    return None


def read_manifest(checkout: Path) -> tuple[dict[str, Any] | None, str | None, list[dict[str, str]]]:
    """``(manifest, detail_code, errors)``。適合なら ``detail_code`` は ``None``。

    ``detail_code`` は ``manifest_missing`` / ``manifest_invalid`` / ``api_mismatch``。
    """
    try:
        text = (checkout / MANIFEST_NAME).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None, "manifest_missing", [{"key": "$", "message": f"{MANIFEST_NAME} がありません"}]
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        return None, "manifest_invalid", [{"key": "$", "message": f"JSON として読めません: {exc}"}]
    mismatch = _api_mismatch(data)
    if mismatch is not None:
        return data if isinstance(data, dict) else None, "api_mismatch", [mismatch]
    errors = schema_errors(_validator(), data)
    if not errors:
        entrypoint = _entrypoint_error(data, checkout)
        errors = [entrypoint] if entrypoint is not None else []
    if errors:
        return data if isinstance(data, dict) else None, "manifest_invalid", errors
    return data, None, []


@dataclass
class ConnectorEntry:
    """置き場の 1 entry と、discover / manifest / dependency の判定結果。"""

    name: str
    path: Path
    phase: str = "discover"  # 判定が止まった phase（installed なら最後に通った phase）
    detail_code: str | None = None
    errors: list[dict[str, str]] = field(default_factory=list)
    manifest: dict[str, Any] | None = None
    revision: str | None = None
    source: str | None = None
    duration_ms: dict[str, int] = field(default_factory=dict)

    @property
    def status(self) -> str:
        """``installed``（3 phase を通った）か ``invalid``（``detail_code`` に理由）。"""
        return "installed" if self.detail_code is None else "invalid"

    @property
    def version(self) -> str | None:
        value = (self.manifest or {}).get("version")
        return value if isinstance(value, str) else None

    def _declared(self, key: str) -> Any:
        return (self.manifest or {}).get(key) if self.status == "installed" else None

    def provides(self, capability: str) -> bool:
        """導入済みで、能力 ``capability`` を宣言しているか（#3506）。"""
        declared = self._declared("provides")
        return isinstance(declared, list) and capability in declared

    @property
    def unused_provides(self) -> list[str]:
        """宣言されているが、この本体が使わない能力の名前（#3506）。"""
        declared = self._declared("provides")
        return sorted(str(c) for c in declared if c not in KNOWN_CAPABILITIES) if isinstance(declared, list) else []

    def reject(self, detail_code: str, errors: list[dict[str, str]]) -> None:
        self.detail_code, self.errors = detail_code, errors

    def to_dict(self) -> dict[str, Any]:
        """``connector list --json`` / ``doctor env`` の 1 entry。設定の状態は持たない（導入の状態だけ）。"""
        return {
            "name": self.name,
            "status": self.status,
            "phase": self.phase,
            "detail_code": self.detail_code,
            "errors": self.errors,
            "path": str(self.path),
            "source": redact_credentials(self.source),
            "revision": self.revision,
            "version": self.version,
            "requires": self._declared("requires"),
            "provides": self._declared("provides"),
            "unused_provides": self.unused_provides,
            "settings": sorted((self._declared("settings") or {}).keys()),
        }


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def inspect_entry(path: Path, *, name: str | None = None, doggies_version: str = __version__) -> ConnectorEntry:
    """1 entry を discover → manifest → dependency の順に判定する。

    ``name`` は置き場の名前（既定は ``path.name``）。``connector add`` は配置前の一時 dir を、manifest の
    名前で判定する（検証を 1 回で済ませ、不備なら配置しない）。
    """
    started = time.monotonic()
    entry = ConnectorEntry(name=name or path.name, path=path)
    if paths.is_link(path) or not path.is_dir():
        entry.reject("not_a_directory", [{"key": "$", "message": "clone したディレクトリではありません"}])
        entry.duration_ms["discover"] = _elapsed_ms(started)
        return entry
    entry.revision = read_revision(path)
    entry.source = read_origin_url(path)
    entry.duration_ms["discover"] = _elapsed_ms(started)

    started = time.monotonic()
    entry.phase = "manifest"
    entry.manifest, detail_code, errors = read_manifest(path)
    if detail_code is None and entry.manifest is not None and entry.manifest["name"] != entry.name:
        detail_code = "manifest_invalid"
        errors = [{"key": "name", "message": f"置き場の名前 {entry.name!r} と一致しません: {entry.manifest['name']!r}"}]
    entry.duration_ms["manifest"] = _elapsed_ms(started)
    if detail_code is not None:
        entry.reject(detail_code, errors)
        return entry

    started = time.monotonic()
    entry.phase = "dependency"
    found = requires_errors(entry.manifest or {}, doggies_version)
    if found:
        entry.reject(found[0][0], [error for _, error in found])
    entry.duration_ms["dependency"] = _elapsed_ms(started)
    return entry


def discover(root: Path | None = None) -> list[ConnectorEntry]:
    """置き場の全 entry を name の昇順で判定する（``.`` で始まる作業中の一時 dir は除く）。"""
    return [inspect_entry(p) for p in iter_entry_paths(root or connectors_root())]


def providers(capability: str, entries: list[ConnectorEntry] | None = None) -> list[ConnectorEntry]:
    """導入済みで、能力 ``capability`` を宣言した connector（name の昇順。#3506）。本体は名前ではなくこれで選ぶ。

    ``entries`` を渡せばその中から選ぶ（同じ実行で置き場を 2 度読まないため）。
    """
    return [entry for entry in (discover() if entries is None else entries) if entry.provides(capability)]


# ---------------------------------------------------------------------------
# 観測（connector_lifecycle）
# ---------------------------------------------------------------------------


def lifecycle_record(
    phase: str,
    outcome: str,
    *,
    detail_code: str | None = None,
    entry: ConnectorEntry | None = None,
    requested: Any = None,
    selected: Any = None,
    duration_ms: int | None = None,
    exception: BaseException | None = None,
    errors: list[dict[str, str]] | None = None,
    stderr: str | None = None,
) -> dict[str, Any]:
    """``connector_lifecycle`` の 1 record（``{ts, level, stage, event, payload}`` の envelope）。

    形は ``plugin_lifecycle`` と同じで、``plugin`` の代わりに ``connector{name, version, revision, source}`` を持つ。
    """
    payload: dict[str, Any] = {
        "phase": phase,
        "outcome": outcome,
        "detail_code": detail_code,
        "connector": {
            "name": entry.name if entry is not None else None,
            "version": entry.version if entry is not None else None,
            "revision": entry.revision if entry is not None else None,
            "source": redact_credentials(entry.source) if entry is not None else None,
            "unused_provides": entry.unused_provides if entry is not None else [],
        },
        "requested": requested,
        "selected": selected,
        "duration_ms": duration_ms,
        "exception": type(exception).__name__ if exception is not None else None,
        "errors": errors if errors is not None else (entry.errors if entry is not None else []),
        "stderr": redact_credentials(stderr) or None,
    }
    # level の写しは plugin_lifecycle と同じ。
    level = "error" if outcome == "failed" else ("warning" if outcome == "skipped" else "info")
    return envelope("connector_lifecycle", payload, level=level)


def entry_lifecycle(entry: ConnectorEntry, *, requested: Any = None, selected: Any = None) -> list[dict[str, Any]]:
    """判定した phase ごとに 1 record を出す（``inspect_entry`` は止まった phase で判定を終える）。"""
    records = []
    for phase, duration in entry.duration_ms.items():
        stopped_here = entry.status == "invalid" and phase == entry.phase
        extra = {"requested": requested, "selected": selected} if phase == "discover" else {}
        records.append(
            lifecycle_record(
                phase,
                "failed" if stopped_here else "succeeded",
                detail_code=entry.detail_code if stopped_here else None,
                entry=entry,
                duration_ms=duration,
                errors=entry.errors if stopped_here else [],
                **extra,
            )
        )
    return records


# ---------------------------------------------------------------------------
# list と doctor env
# ---------------------------------------------------------------------------


def listing(root: Path, entries: list[ConnectorEntry]) -> dict[str, Any]:
    """``connector list --json`` の payload と ``doctor env`` の connectors 節に共通の形。

    各 entry には設定の宣言（``declared_settings``。desktop が入力欄を作る材料。#2611）も添える。
    """
    from doggies.services.connector_settings import declared_payload  # connector_settings がこの module を import する

    return {
        "root": str(root),
        "root_exists": root.is_dir(),
        "checked_phases": list(CHECKED_PHASES),
        "connectors": [{**entry.to_dict(), "declared_settings": declared_payload(entry)} for entry in entries],
    }


def probe_connectors(root: Path | None = None) -> dict[str, Any]:
    """doctor env と connector list が共有する静的診断（connector のコードを実行しない）。"""
    base = root or connectors_root()
    return listing(base, discover(base))


def connector_rows(report: dict[str, Any]) -> list[tuple[str, str]]:
    """``doctor env`` の人間向け表示の行。不備はキーの名前まで出す。"""
    from rich.markup import escape

    rows = [("置き場", str(report.get("root") or "-"))]
    if report.get("error"):
        rows.append(("error", f"[red]{escape(str(report['error']))}[/]"))
        return rows
    connectors = report.get("connectors") or []
    if not connectors:
        rows.append(("connector", "[dim]未導入[/]"))
    for item in connectors:
        head = escape(f"{item.get('version') or '-'} {(item.get('revision') or '-')[:12]} {item.get('source') or '-'}")
        if item.get("status") == "installed":
            rows.append((str(item.get("name")), f"[green]installed[/] {head}"))
            continue
        detail = escape("\n".join(f"  {e.get('key')}: {e.get('message')}" for e in item.get("errors") or []))
        rows.append(
            (str(item.get("name")), f"[red]{item.get('detail_code')}[/]（{item.get('phase')}）{head}\n{detail}")
        )
    return rows
