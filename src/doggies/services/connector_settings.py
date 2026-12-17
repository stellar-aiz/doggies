"""connector の設定の宣言と解決（#2495 修正提案 3）。

connector.json の ``settings.<key>`` が、型（string / boolean）・保存する層（org / project）・必須・secret を
宣言する。保存先のキーは層で決まり、宣言と違う層には置けない:

- org 層: ``connectors.<name>.<key>``（project が紐付いた org の ``~/.doggies/config/orgs/<id>/settings.json``）
- project 層: ``project.connectors.<name>.<key>``（``<project>/.doggies/settings.json``）

**解決は宣言した層の 1 ファイルだけを読む。** 他 org・``Settings.merge()`` の結果は使わない
（資格情報を org をまたいで混ぜない）。org 層のキーを宣言した connector は、org に紐付いていない project
では無効になる。

**例外 1: org 層の項目は「一式」として、org 層か user 層のどちらか 1 か所から読む（#2617 / #2624）。**
token などは端末に 1 回置けばどの org の project でも使え、クライアント専用の workspace を使う org だけ org に置けば
そちらが勝つ。一式の置き場は、その project の org 層の ``connectors.<name>`` にキーが 1 つでもあれば org、無ければ
user（:func:`org_group`）。置き場が org なら user 層の新キーは読まない。認証一式（LINE WORKS の id と secret など）
を層をまたいで混ぜないため。置き場が user なら「旧キー@project → 旧キー@org → user 層の新キー → 旧キー@user」の順
（近い層が勝つ）で、org や project に旧キーで置いた専用の token が、user 層の共通の token に切り替わることは無い。
user 層まで探す必要があるのに user 層が壊れていれば、黙って旧キーに戻らず読めない扱いにする。旧キーの互換は項目ごと
のままで、「混ぜない」の保証は新キーだけ（旧キーを宣言するのは org 層の項目が 1 つの Slack だけ）。

**例外 2: 旧キーの互換（``legacy``）。** connector より前から使われていた設定（例: Slack の
``env.SLACK_BOT_USER_OAUTH_TOKEN`` / ``project.slack.channel.id``）を入れ直さずに使うため、宣言した層に
キーが**無い**ときだけ、宣言に挙げた旧キーを従来どおり project > org > user の順に項目ごとに探す。旧値は
従来の継承と同じく層をまたいで混ざりうるので、使ったキーと層（org なら org の id）を ``sources`` に残す。
宣言した層のキーが空文字なら探さない（止めたつもりの旧値を復活させない）。型違いも探さず ``invalid`` にする。

**有効化**: connector が導入済み（``connector list`` で installed）で、必須のキーがすべて解決できた project
でだけ有効。provider を選ぶ設定は持たない（止めたいときは設定を消す）。

値は ``Settings`` の所有しないキー（``_extra``）に置く。書き込みは ``doggies project settings set`` が
``setting_specs()`` の宣言を使って行う（型の検査・層の固定・secret の伏せ字）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from doggies.models.settings import Settings
from doggies.services.config import settings_layer_paths
from doggies.services.connector_store import ConnectorEntry, connectors_root, discover, inspect_entry
from doggies.services.plugin_store import NAME_RE
from doggies.services.project_registry import org_id_for

#: 解決の結果（``notification_resolved`` の ``status``。doctor の語彙）。
STATUS_READY = "ready"
STATUS_MISSING = "missing_settings"
STATUS_UNREADABLE = "settings_unreadable"
STATUS_INVALID = "invalid"

#: 能力 ``mentions`` の connector が宣言する、この端末の利用者のチャット上の ID のキー（org 層・任意。#177）。
USER_ID = "user_id"


@dataclass(frozen=True)
class SettingSpec:
    """connector.json の ``settings.<key>`` の 1 件。"""

    connector: str
    key: str
    type: str
    layer: str
    required: bool
    secret: bool
    description: str = ""
    #: 旧キー（settings.json の中の dotted path を要素に分けたもの）。宣言した層にキーが無いときだけ探す。
    legacy: tuple[tuple[str, ...], ...] = ()

    @property
    def path(self) -> tuple[str, ...]:
        """settings.json の中の置き場所。"""
        base = ("connectors", self.connector, self.key)
        return ("project", *base) if self.layer == "project" else base

    @property
    def dotted(self) -> str:
        """``doggies project settings`` で使うキーの名前。"""
        return ".".join(self.path)

    def parse(self, raw: str) -> str | bool:
        """``settings set`` に渡された文字列を宣言の型に直す。直せなければ ``ValueError``。"""
        if self.type == "boolean":
            lowered = raw.strip().lower()
            if lowered in ("true", "1", "yes", "on"):
                return True
            if lowered in ("false", "0", "no", "off"):
                return False
            raise ValueError(f"{self.dotted} は boolean です（true / false）: {raw!r}")
        return raw

    def display(self, value: object) -> str | None:
        """``project settings get/list`` に出す文字列。値が無ければ ``None``。"""
        if isinstance(value, bool):
            return "true" if value else "false"
        return value if isinstance(value, str) and value else None

    def accepts(self, value: object) -> bool:
        """読んだ値が宣言の型に合い、値があるとみなせるか（空文字は「無い」）。"""
        if self.type == "boolean":
            return isinstance(value, bool)
        return isinstance(value, str) and value != ""


def declared_settings(entry: ConnectorEntry) -> list[SettingSpec]:
    """installed の entry が宣言した設定（キーの昇順）。invalid の entry は宣言を持たない扱い。"""
    if entry.status != "installed" or entry.manifest is None:
        return []
    declared = entry.manifest.get("settings") or {}
    return [
        SettingSpec(
            connector=entry.name,
            key=key,
            type=spec["type"],
            layer=spec["layer"],
            required=spec["required"],
            secret=spec["secret"],
            description=spec.get("description", ""),
            legacy=tuple(tuple(path.split(".")) for path in spec.get("legacy", ())),
        )
        for key, spec in sorted(declared.items())
    ]


def declared_payload(entry: ConnectorEntry) -> list[dict[str, Any]]:
    """``connector list --json`` の ``declared_settings``（desktop が入力欄を作る材料。#2611）。

    値と ``legacy`` は出さない。
    """
    return [
        {
            "key": spec.dotted,
            "name": spec.key,
            "type": spec.type,
            "layer": spec.layer,
            "required": spec.required,
            "secret": spec.secret,
            "description": spec.description,
        }
        for spec in declared_settings(entry)
    ]


def setting_specs(root: Path | None = None) -> dict[str, SettingSpec]:
    """導入済みの全 connector の宣言を、``project settings`` のキーの名前で引けるようにしたもの。"""
    return {spec.dotted: spec for entry in discover(root) for spec in declared_settings(entry)}


def setting_spec(key: str, root: Path | None = None) -> SettingSpec | None:
    """``project settings`` のキーの名前から宣言を引く（その connector の manifest だけを読む）。"""
    parts = key.split(".")
    name = parts[1] if parts[:1] == ["connectors"] else parts[2] if parts[:2] == ["project", "connectors"] else ""
    if not NAME_RE.fullmatch(name):
        return None
    entry = inspect_entry((root or connectors_root()) / name)
    return next((spec for spec in declared_settings(entry) if spec.dotted == key), None)


@dataclass
class Resolution:
    """1 つの connector の、ある project での解決結果。``values`` は connector に渡す値（宣言したキーだけ）。"""

    connector: str
    status: str
    values: dict[str, Any] = field(default_factory=dict, repr=False)
    missing: list[str] = field(default_factory=list)
    invalid: list[str] = field(default_factory=list)
    secrets: list[str] = field(default_factory=list, repr=False)
    detail: str | None = None
    #: キーごとの値の由来（``project`` / ``org:<id>`` / ``user`` / ``legacy:<旧キー>@<層>``）。値は持たない。
    sources: dict[str, str] = field(default_factory=dict)
    #: org 層の項目の一式の置き場（``org:<id>`` / ``user``）。org 層の項目を宣言していなければ ``None``。
    org_group: str | None = None

    @property
    def ready(self) -> bool:
        return self.status == STATUS_READY

    def log_fields(self) -> dict[str, Any]:
        """記録に出してよい部分（値は出さない。キーの名前と状態だけ）。"""
        return {
            "status": self.status,
            "missing": list(self.missing),
            "invalid": list(self.invalid),
            "resolved": sorted(self.values),
            "sources": dict(self.sources),
            "org_group": self.org_group,
            "detail": self.detail,
        }


#: 宣言した層にキーが「無い」ことを、null や空文字と区別する印。
_ABSENT = object()


def read_layers(project: Path, declared: frozenset[str] = frozenset()) -> tuple[list[tuple[str, Settings]], str | None]:
    """3 層（近い順。無いファイルは空）。宣言した層が壊れていれば 2 つ目に理由。

    宣言していない層は旧キーを探すためだけに読むので、壊れていれば従来の解決と同じく飛ばす。
    """
    layers: list[tuple[str, Settings]] = []
    for layer, path in settings_layer_paths(project):
        try:
            layers.append((layer, Settings.from_file(path)))
        except FileNotFoundError:
            layers.append((layer, Settings()))
        except (OSError, ValueError) as exc:
            if layer in declared:
                return layers, f"{layer} 層の設定を読めません: {exc}"
    return layers, None


def _legacy_label(path: tuple[str, ...], layer: str, org_label: str) -> str:
    return f"legacy:{'.'.join(path)}@{org_label if layer == 'org' else layer}"


def shadows_user_layer(source: str) -> bool:
    """:func:`_lookup` がこの由来で値（空文字も）を決めたなら、user 層に新キーを置いても効かない（user より近い）。"""
    return source != "user" and not source.endswith("@user")


def _group_keys(settings: Settings, connector: str) -> list[str]:
    group = settings.extra_value(("connectors", connector))
    return sorted(group) if isinstance(group, dict) else []


def _group_layer(layers: list[tuple[str, Settings]], connector: str) -> str:
    """org 層の項目の一式の置き場。org 層の ``connectors.<connector>`` にキーが 1 つでもあれば org。"""
    org = dict(layers).get("org")
    return "org" if org is not None and _group_keys(org, connector) else "user"


@dataclass(frozen=True)
class OrgGroup:
    """ある project での、connector の org 層の項目の一式（#2624）。書き込み側（set / setup）の規則を持つ。"""

    connector: str
    #: 今の置き場（``org`` / ``user``）。読み方（:func:`_lookup`）と同じ判定。
    home: str
    #: org 層と user 層の ``connectors.<connector>`` に置かれたキー。
    keys: dict[str, list[str]]

    def save_layer(self, *, to_org: bool) -> str:
        """``setup`` が一式を保存する層。一式の中で層を分けない。"""
        return "org" if to_org or self.home == "org" else "user"

    def moving(self, *, to_org: bool) -> bool:
        """user 層に置いた一式を org 層へ移すか（移した後は user 層を読まないので、一式を聞き直す）。"""
        return self.save_layer(to_org=to_org) == "org" and self.home == "user" and bool(self.keys.get("user"))

    def split_by(self, key: str, layer: str) -> tuple[str, list[str]]:
        """``key`` を ``layer`` に書くと一式が分かれるなら、ほかのキーがある層とそのキー（分かれなければ空）。"""
        other = "user" if layer == "org" else "org"
        return other, [k for k in self.keys.get(other, []) if k != key]


def org_group(project: Path, connector: str) -> OrgGroup:
    """``connector`` の org 層の項目の一式（無い層・読めない層のキーは空）。"""
    layers, _ = read_layers(project)
    keys = {layer: _group_keys(settings, connector) for layer, settings in layers if layer in ("org", "user")}
    return OrgGroup(connector, _group_layer(layers, connector), keys)


def _lookup(spec: SettingSpec, layers: list[tuple[str, Settings]], org_label: str, group: str) -> tuple[object, str]:
    """置き場（org 層の項目は ``group``、ほかは宣言した層）の値と由来。

    置き場にキーが無ければ（空文字・null・型違いではなく無ければ）近い層から順に旧キーを探し、置き場が user なら
    その順番の中で user 層の新キーも読む（空文字でも採る。止めた印）。user 層まで探す必要があるのに user 層を
    読めなければ ``ValueError``。
    """
    by_layer = dict(layers)
    home = group if spec.layer == "org" else spec.layer
    home_source = org_label if home == "org" else home
    if home != "user" and (settings := by_layer.get(home)) is not None:
        value = settings.extra_value(spec.path, _ABSENT)
        if value is not _ABSENT:
            return value, home_source
    for layer, settings in layers:
        if layer == home == "user" and (mine := settings.extra_value(spec.path, _ABSENT)) is not _ABSENT:
            return mine, "user"
        for path in spec.legacy:
            old = settings.extra_value(path)
            if old not in (None, ""):
                return old, _legacy_label(path, layer, org_label)
    if home == "user" and "user" not in by_layer:  # read_layers が壊れた user 層を飛ばした
        raise ValueError(
            f"user 層の設定を読めません（{spec.dotted} を探すため）。`doggies doctor env` で確認してください"
        )
    return None, home_source


def effective_value(project: Path, spec: SettingSpec) -> tuple[object, str] | None:
    """``project settings get/list`` の表示用。:func:`resolve` と同じ規則（一式の置き場も）で 1 キーの値と由来を返す。

    宣言した層が壊れていれば（user 層まで探す必要があるのに user 層が壊れていても）``ValueError``。
    """
    layers, unreadable = read_layers(project, frozenset({spec.layer}))
    if unreadable:
        raise ValueError(unreadable)
    value, source = _lookup(spec, layers, f"org:{org_id_for(project)}", _group_layer(layers, spec.connector))
    return None if value is None else (value, source)


def resolve(project: Path, entry: ConnectorEntry) -> Resolution:
    """``entry`` の宣言を ``project`` で解決する。通信しない・connector を起動しない。"""
    if entry.status != "installed":
        return Resolution(entry.name, STATUS_INVALID, detail=entry.detail_code)
    specs = declared_settings(entry)
    layers, unreadable = read_layers(project, frozenset(spec.layer for spec in specs))
    if unreadable:
        return Resolution(entry.name, STATUS_UNREADABLE, detail=unreadable)
    org_id = org_id_for(project)
    group = _group_layer(layers, entry.name)
    org_group = (f"org:{org_id}" if group == "org" else "user") if any(s.layer == "org" for s in specs) else None
    values: dict[str, Any] = {}
    sources: dict[str, str] = {}
    missing: list[str] = []
    invalid: list[str] = []
    blocked = False
    try:
        found = [(spec, *_lookup(spec, layers, f"org:{org_id}", group)) for spec in specs]
    except ValueError as exc:
        return Resolution(entry.name, STATUS_UNREADABLE, detail=str(exc), org_group=org_group)
    for spec, value, source in found:
        if spec.accepts(value):
            values[spec.key], sources[spec.dotted] = value, source
            continue
        if value not in (None, ""):
            invalid.append(spec.dotted)  # 手で書かれた型違い。必須でなくても記録する
            sources[spec.dotted] = source
        elif spec.required:
            missing.append(spec.dotted)  # 空文字は「無い」
            if value == "":
                sources[spec.dotted] = source  # 空文字で止めた層（未設定と見分ける）
        blocked = blocked or spec.required
    if not blocked:
        secrets = [values[s.key] for s in specs if s.secret and isinstance(values.get(s.key), str)]
        return Resolution(
            entry.name,
            STATUS_READY,
            values=values,
            invalid=invalid,
            secrets=secrets,
            sources=sources,
            org_group=org_group,
        )
    return Resolution(
        entry.name, STATUS_MISSING, missing=missing, invalid=invalid, sources=sources, org_group=org_group
    )
