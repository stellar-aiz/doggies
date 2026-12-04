"""``doggies org`` — org（``org_id``）の一覧・点検と表示名（#1364 / #3148）。

org は #1216 以降 ``--org-id`` として既に存在する概念だが、**実体が 2 つに分かれている**:

- **紐付け**: ``~/.doggies/config/projects.json`` の各 project の ``org_id``
- **ストレージ**: ``~/.doggies/config/orgs/<org_id>/settings.json``

後者は ``project settings set --layer org`` の ``mkdir`` 副作用でしか作られないため、
**紐付けだけあってストレージが無い**（= その org の project は
user 層設定へ黙ってフォールバックする）状態が誰にも気づかれないまま成立する（#1363 の根っこ）。
本モジュールはその宣言と実体のズレを**能動的に点検する面**を与える。

- ``org list`` — ``projects.json`` の全 ``org_id``（distinct）と ``orgs/*/`` の実ディレクトリの
  **和集合**を出す。⚠ は構造的な 2 条件だけに付ける（Slack 固有の疎通判定は
  ``project check slack`` の責務であり、ここには持ち込まない）:
  ``宣言のみ`` = 所属 project があるのに ``orgs/<id>/settings.json`` が無い /
  ``孤児`` = ストレージはあるのに所属 project が 0 件
- ``org show <id>`` — 所属 project・ストレージ実在・設定 key（secret はマスク）
- ``org set-name <id> <名前>`` — org の表示名を ``orgs/<id>/org.json`` に書く（空文字で消す・#3148）。id は
  紐付けのキーとフォルダ名のまま変わらず、表示名は一覧と画面に出すだけ（CLI で org を指すのは id）

**既定の所属**（#3147）: ``org_id`` が空の project は予約 id ``_default`` の org に属する。一覧では
``orgs/_default/`` の実体と合流させて 1 行にし、⚠ は付けない（何も設定していない利用者に
警告を出さない。既定の所属は宣言されずに存在するので、宣言のみ・孤児のどちらにも当たらない）。

**設定は書かない不変則**（書き込むのは表示名の ``org set-name``・#3148 だけ）:
本モジュールは ``org_storage_dir()`` / ``list_org_ids()``（純粋なパス構築と走査）・``exists``/``is_dir``・
``Settings.from_file`` の読み取り経路だけを使う。``settings.json`` を書く経路である
``project_settings._save_layer``（``mkdir(parents=True)``）へは決して到達しない（``orgs/<id>/`` を作るのは、
``set-name`` が ``org.json`` を書くときだけ）。
3 層マージ（``find_org_settings``）も使わず、org 層のファイルだけを直接読む
（「この org に何が入っているか」が問いなので、user 層の値が混ざると答えにならない）。

``set-name`` が書くのは ``org.json`` だけで、``project_registry.set_org_name`` を通す（設定・
``projects.json``・フォルダ名には触れない）。変更は ``org_name_set`` を 1 行の JSON envelope として stderr に
残す（org は案件のフォルダを持たず RunLog を置けないので、``plugin_lifecycle`` と同じ形）。

書き込み動詞（``org create`` / ``org remove``）は持たない（YAGNI）。``org list --json`` は desktop の
作成・取り込みの所属の候補が使う（#3166）。``orgs_listed`` の 1 行で、既定の所属は実体も案件も無くても常に含める
（宣言されずに存在するので）。表示名は付けたものだけを ``name`` に入れ、無ければ ``null``（代わりの文言は desktop が
画面の言語で決める。``project list --json`` の ``org_name`` と同じ）。``show`` には ``--json`` を持たない。
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

from rich.console import Console
from rich.table import Table
from rich.text import Text

from doggies.commands.console_encoding import MARK_NG, MARK_OK, MARK_WARN
from doggies.commands.jsonl_wire import write_utf8_line
from doggies.commands.project_settings import FIELDS, mask_secret
from doggies.models.settings import Settings
from doggies.services.connector_settings import setting_specs
from doggies.services.jsonl_envelope import envelope
from doggies.services.project_registry import (
    DEFAULT_ORG_ID,
    org_name,
    RegisteredProject,
    effective_org_id,
    list_org_ids,
    load_projects,
    org_display_name,
    org_storage_dir,
    set_org_name,
)

console = Console(highlight=False)

_WARN_ORPHAN = f"{MARK_WARN} 孤児（ストレージのみ・所属プロジェクトなし）"
_WARN_DECLARED_ONLY = f"{MARK_WARN} 宣言のみ（org 層設定が未作成 → user 層へフォールバックします）"


@dataclass
class OrgView:
    """1 org 分の点検結果（レジストリ側の宣言 + ストレージ側の実体）。"""

    org_id: str
    projects: list[RegisteredProject]

    @property
    def storage_dir(self) -> Path:
        return org_storage_dir(self.org_id)

    @cached_property
    def name(self) -> str:
        """一覧と画面に出す名前（表示名、無ければ id。既定の所属は「既定の所属」・#3148）。"""
        return org_display_name(self.org_id)

    @property
    def settings_path(self) -> Path:
        return self.storage_dir / "settings.json"

    @property
    def has_storage(self) -> bool:
        return self.storage_dir.is_dir()

    @property
    def has_settings(self) -> bool:
        return self.settings_path.is_file()

    @property
    def is_default(self) -> bool:
        """既定の所属（``org_id`` が空の project が属する org・#3147）。警告の対象にしない。"""
        return self.org_id == DEFAULT_ORG_ID

    @property
    def declared_only(self) -> bool:
        """紐付けはあるが org 層設定が無い（= user 層へフォールバックしている）。#1363 と同じ欠落。"""
        return bool(self.projects) and not self.has_settings and not self.is_default

    @property
    def orphan(self) -> bool:
        """ストレージだけがあり、この org に属する project がレジストリに無い。"""
        return not self.projects and not self.is_default

    def warning(self) -> str:
        """一覧の 1 行に添える警告（孤児と宣言のみは排他なので、行単位ではどちらか一方）。"""
        if self.orphan:
            return _WARN_ORPHAN
        if self.declared_only:
            return _WARN_DECLARED_ONLY
        return ""


def collect_orgs() -> list[OrgView]:
    """レジストリ宣言（``org_id``）とストレージ実体（``orgs/*/``）の和集合を org_id 昇順で返す。"""
    by_id: dict[str, list[RegisteredProject]] = {}
    for project in load_projects():
        by_id.setdefault(effective_org_id(project.org_id), []).append(project)
    for org_id in list_org_ids():
        by_id.setdefault(org_id, [])
    return [OrgView(org_id=org_id, projects=by_id[org_id]) for org_id in sorted(by_id)]


def find_org(org_id: str) -> OrgView | None:
    """``org_id`` の点検結果を返す。宣言もストレージも無ければ ``None``。"""
    return next((view for view in collect_orgs() if view.org_id == org_id), None)


def _settings_entries(path: Path) -> list[tuple[str, str]] | None:
    """org 層 settings.json の、**既定値と異なる** key を ``(key, 表示値)`` で返す。

    JSON が壊れていれば ``None``。key 表と secret 判定は ``project_settings`` の ``FIELDS`` /
    ``mask_secret`` が単一正典（#1326 のマスク規約をそのまま継承する）。

    既定値との差分で絞るのは、``org show`` の問いが「この org に何が入っているか」だから。
    ``FieldSpec.get`` は key によって未設定でも既定値を返す（``whisper.system_audio`` は
    ``str(bool)`` を返し ``None`` にならない）ため、``None`` チェックだけでは書かれていない
    key まで並び、答えがノイズに埋もれる。副作用として「既定値と同じ値を明示的に書いた key」は
    出ない（この歪みの正しい直し方は ``FIELDS`` 側の getter を ``None`` 返しに揃えることだが、
    それは ``project settings list`` の出力も変える共有正典の変更なので本 Issue では触らない）。
    """
    try:
        settings = Settings.from_file(path)
    except Exception:  # 壊れた settings.json でも点検自体は続行する（project check と同じ寛容さ）
        return None
    defaults = Settings()
    entries: list[tuple[str, str]] = []
    for key, spec in FIELDS.items():
        value = spec.get(settings)
        if value is None or value == spec.get(defaults):
            continue
        entries.append((key, mask_secret(value) if spec.secret else value))
    # 導入済み connector が org 層に宣言した設定（token など。#2495）。
    for key, declared in setting_specs().items():
        if declared.layer == "org" and (value := declared.display(settings.extra_value(declared.path))):
            entries.append((key, mask_secret(value) if declared.secret else value))
    return entries


def _print(line: str, *, warn: bool = False) -> None:
    """データ行を出力する（``[`` を含むパスを rich markup と誤解釈させないため markup を切る）。"""
    console.print(line, markup=False, style="yellow" if warn else None)


def _org_json(view: OrgView) -> dict:
    return {
        "org_id": view.org_id,
        "name": org_name(view.org_id),
        "is_default": view.is_default,
        "project_count": len(view.projects),
    }


def run_list(*, json_output: bool = False) -> int:
    """org を一覧する（宣言 ∪ 実体）。read-only。"""
    orgs = collect_orgs()
    if json_output:
        if not any(view.is_default for view in orgs):
            orgs.insert(0, OrgView(org_id=DEFAULT_ORG_ID, projects=[]))
        orgs.sort(key=lambda view: (not view.is_default, view.org_id))
        payload = {"orgs": [_org_json(view) for view in orgs]}
        write_utf8_line(sys.stdout, json.dumps(envelope("orgs_listed", payload), ensure_ascii=False))
        return 0
    if not orgs:
        console.print("[yellow]org がありません[/]")
        console.print("`doggies project import <path> --org-id <id>` でプロジェクトを org に紐付けられます")
        return 0
    # 桁揃えは rich.Table に任せる（``len()`` による手計算だと ``[OK]``/``[NG]``/``[!]`` や CJK の org_id が
    # ambiguous-width で 2 セル描画される端末で列がずれる）。cell は Text で包み、``[`` を
    # 含む値を markup と誤解釈させない。
    table = Table(box=None, pad_edge=False, show_edge=False)
    for header in ("ORG ID", "NAME", "PROJECTS", "SETTINGS", ""):
        table.add_column(header)
    for view in orgs:
        warning = view.warning()
        table.add_row(
            Text(view.org_id),
            Text(view.name),
            Text(str(len(view.projects))),
            Text(MARK_OK if view.has_settings else MARK_NG),
            Text(warning),
            style="yellow" if warning else "",
        )
    console.print(table)
    return 0


def run_show(org_id: str) -> int:
    """``org_id`` の中身（所属 project / ストレージ / 設定 key）を表示する。read-only。"""
    view = find_org(org_id)
    if view is None:
        console.print(f"org が見つかりません: {org_id}", markup=False, style="red")
        console.print("`doggies org list` で存在する org を確認してください")
        return 1

    _print(f"org: {view.name}（{view.org_id}）" if view.name != view.org_id else f"org: {view.org_id}")
    _print(f"  storage: {view.storage_dir}{'' if view.has_storage else '（未作成）'}")

    if view.projects:
        _print("  projects:")
        for project in sorted(view.projects, key=lambda p: p.name):
            _print(f"    - {project.name} ({project.path})")
    else:
        _print(f"  projects: なし  {_WARN_ORPHAN}" if view.orphan else "  projects: なし", warn=view.orphan)

    entries = _settings_entries(view.settings_path) if view.has_settings else []
    if entries is None:
        _print(f"  settings: 読み取り失敗（JSON が壊れています: {view.settings_path}）", warn=True)
    elif entries:
        _print("  settings:")
        for key, value in entries:
            _print(f"    {key} = {value}")
    else:
        # 「ファイルが無い」と「ファイルはあるが素のまま」はどちらも実効設定ゼロ。差は ``[!]`` の有無
        # （所属 project があるのにファイルが無い = user 層へフォールバックしている）だけ。
        warning = _WARN_DECLARED_ONLY if view.declared_only else ""
        _print(f"  settings: なし  {warning}".rstrip(), warn=bool(warning))
    return 0


def run_set_name(org_id: str, name: str) -> int:
    """``org_id`` の表示名を ``name`` にする（空文字で消す・#3148）。

    ``org list`` に出る org（宣言 ∪ 実体）と既定の所属だけが対象。無い org には何も作らない。
    """
    if org_id != DEFAULT_ORG_ID and find_org(org_id) is None:
        console.print(f"org が見つかりません: {org_id}", markup=False, style="red")
        console.print("`doggies org list` で存在する org を確認してください")
        return 1
    name = name.strip()
    before = set_org_name(org_id, name)
    record = envelope("org_name_set", {"org_id": org_id, "had_name": before is not None, "has_name": bool(name)})
    write_utf8_line(sys.stderr, json.dumps(record, ensure_ascii=False))
    _print(f"org {org_id} の表示名: {org_display_name(org_id)}" + ("" if name else "（表示名なし）"))
    return 0
