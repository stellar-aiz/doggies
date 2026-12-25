"""``doggies project settings`` — Settings（``.doggies/settings.json`` 等）の dotted-key CRUD（#1233）。

``doggies init``/``doggies install`` が担っていた「プロジェクト設定を対話的に書く」責務を、
非対話・スクリプタブルな set/get/list に置き換える。対象は :class:`Settings`
の scalar フィールド（``project.type``・``llm.backend`` 等）と、導入済み connector が宣言した設定（#2495）。
``models`` プロファイルや ``project.skills`` 等のネストしたコレクションは対象外
（JSON 直編集のまま。コレクション全体を dotted-key の部分更新で扱うのは事故のもとで、YAGNI）。

**層（``--layer``）**: ``services/config.py`` の既存レイヤーモデルに従う。

- ``project``（既定）: ``<dir>/.doggies/settings.json``
- ``org``: レジストリ登録済み project の org_id（#1216）から解決する
  ``~/.doggies/config/orgs/<id>/settings.json``
- ``user``: ``~/.doggies/config/settings.json``

``set`` は常に指定層のファイル 1 つだけを書き換える。``--layer`` 省略時は key ごとの
``default_layer`` へ自動ルーティングする（#1318。secret を一律 project 層に落として OneDrive
同期層へ漏らす footgun を断つ）。secret を project 層へ書くには ``--layer project --force`` の
二重明示が要る。``get``/``list`` は ``--layer`` 省略時、``services/config.py::find_org_settings``
による 3 層（project / org / user）マージ後の実効値を返す（読み取り挙動は #1318 でも不変）。
``--layer`` 指定時はその層のファイルだけを読む（マージしない）。

``_FieldSpec.secret`` 付き key は ``set``/``list`` の出力（text / ``--json`` 両方）で値を
マスクする（末尾 4 文字のみ残す、#1326）。``get`` は明示的な値要求なので対象外（マスクしない）。
"""

from __future__ import annotations

import json
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from rich.console import Console

from doggies.services.jsonl_envelope import envelope
from doggies.models.settings import (
    DELAYED_TRANSCRIPTION_DEFAULT_MINUTES,
    DELAYED_TRANSCRIPTION_MAX_MINUTES,
    LLM_BACKENDS,
    SCHEMA_VERSION,
    valid_model,
    ProjectType,
    Settings,
)
from doggies.models.whisper import MODEL_KEYS
from doggies.paths import SETTINGS_FILE
from doggies.services.config import find_org_settings
from doggies.services.connector_settings import (
    SettingSpec,
    effective_value,
    org_group,
    setting_spec,
    setting_specs,
)
from doggies.services.notifications.migration import MissingConnector, missing_connectors
from doggies.services.project_registry import org_id_for, org_storage_dir

console = Console(highlight=False)

LAYERS = ("project", "org", "user")


class SettingsKeyError(Exception):
    """未知の key、value のバリデーション失敗、または層解決の失敗。"""


@dataclass
class _FieldSpec:
    get: Callable[[Settings], str | None]
    set: Callable[[Settings, str], None]
    # scope × secrecy の二軸（#1318）。key ごとに「自然な層」はほぼ一意に決まるので、
    # ``--layer`` 省略時は ``default_layer`` へ自動ルーティングする（一律 project 層に落ちて
    # secret が OneDrive 同期層へ漏れる footgun を断つ）。``secret`` は project 層に置くと
    # 組織へ漏れうる値かどうか（token / client_secret 等）。
    default_layer: str = "project"
    secret: bool = False
    #: connector が宣言した設定（#2495）。宣言した層（``default_layer``）以外には置かない・読まない。
    fixed_layer: bool = False
    #: その宣言（``--layer`` 省略時の表示は通知と同じ規則で旧キーまで読む）。
    declared: SettingSpec | None = None
    #: 文字起こしのように user 層だけを読む設定。他の層には書かせない。
    user_only: bool = False
    #: ``get`` の応答に添える、値の他に呼び出し側が要る事実（#3172 の ``in_use`` 等）。
    facts: Callable[[], dict[str, object]] | None = None


def _simple(attr: str, *, default_layer: str = "project", secret: bool = False) -> _FieldSpec:
    return _FieldSpec(
        get=lambda s: getattr(s, attr) or None,
        set=lambda s, v: setattr(s, attr, v),
        default_layer=default_layer,
        secret=secret,
    )


def _get_project_type(s: Settings) -> str | None:
    return s.project.type.value if s.project.type is not None else None


def _set_project_type(s: Settings, value: str) -> None:
    try:
        s.project.type = ProjectType(value)
    except ValueError:
        valid = ", ".join(t.value for t in ProjectType)
        raise SettingsKeyError(f"project.type の値が不正です: {value!r}（有効な値: {valid}）") from None


def _set_whisper_model(s: Settings, value: str) -> None:
    """日本語の文字起こしのモデルを選ぶ（#2993）。言語別 map の ``ja`` だけを書き、他の言語は保つ。"""
    if value not in MODEL_KEYS:
        raise SettingsKeyError(f"whisper.model の値が不正です: {value!r}（有効な値: {', '.join(MODEL_KEYS)}）")
    s.whisper.model = {**s.whisper.model, "ja": value}


def _whisper_model_facts() -> dict[str, object]:
    """この PC で、会議の言語ごとに、会議後の文字起こしにいま使われる手段。desktop の設定画面が表示する（#3172）。"""
    from doggies.services import file_transcription

    return {"in_use": file_transcription.in_use()}


def _set_llm_backend(s: Settings, value: str) -> None:
    if value not in LLM_BACKENDS:
        valid = ", ".join(LLM_BACKENDS)
        raise SettingsKeyError(f"llm.backend の値が不正です: {value!r}（有効な値: {valid}）")
    s.llm.backend = value


#: Doberman の自動整備（#3489）。Settings の項目にせず、所有しないキー（``_extra``）として層をまたいで読む。
_AUTO_PATROL = ("doberman", "auto_patrol")


def _claude_endpoint_field(attr: str, validator_name: str) -> _FieldSpec:
    """Claude の base URL / プロキシ（#242）。user 層だけに置き、保存時に検査し、空文字で削除する。"""

    def save(settings: Settings, value: str) -> None:
        from doggies.services.llm import claude_endpoint

        value = value.strip()
        try:
            setattr(settings.llm, attr, getattr(claude_endpoint, validator_name)(value) if value else "")
        except ValueError as exc:
            raise SettingsKeyError(str(exc)) from None

    return _FieldSpec(get=lambda s: getattr(s.llm, attr) or None, set=save, default_layer="user", user_only=True)


def _patrol_flag(path: tuple[str, str], *, fixed: bool = False) -> _FieldSpec:
    def get(s: Settings) -> str | None:
        value = s.extra_value(path)
        return None if value is None else json.dumps(value)

    def save(s: Settings, value: str) -> None:
        if value not in ("true", "false"):
            raise SettingsKeyError(f"{'.'.join(path)} の値が不正です: {value!r}（有効な値: true, false）")
        s.set_extra_value(path, value == "true")

    return _FieldSpec(get=get, set=save, default_layer="project", fixed_layer=fixed)


def _set_delayed_transcription(s: Settings, value: str) -> None:
    try:
        parsed = json.loads(value)
    except ValueError:
        parsed = None
    if type(parsed) is not int or not 0 <= parsed <= DELAYED_TRANSCRIPTION_MAX_MINUTES:
        raise SettingsKeyError("遅延文字起こしは0（OFF）または1〜60の整数（分）を指定してください")
    s.delayed_transcription_minutes = parsed
    s.delayed_transcription_invalid = None


# key → 自然な層（default_layer）× 秘匿性（secret）の対応表（#1318）。`--layer` 省略時の
# ルーティング先はここが単一正典（README の「層 × key」表と一致させること）。
# `doggies org show`（commands/org.py・#1364）も設定 key の列挙にこの表を使うため public
# （`mask_secret` も同様。module 外に消費者が居る以上、underscore は嘘になる）。
FIELDS: dict[str, _FieldSpec] = {
    "shepherd.delayed_transcription_minutes": _FieldSpec(
        get=lambda s: str(s.delayed_transcription_minutes),
        set=_set_delayed_transcription,
        default_layer="user",
        user_only=True,
        facts=lambda: {
            "default_on_minutes": DELAYED_TRANSCRIPTION_DEFAULT_MINUTES,
            "max_minutes": DELAYED_TRANSCRIPTION_MAX_MINUTES,
        },
    ),
    "myself.slack_user_id": _simple("myself_slack_user_id", default_layer="user"),
    "myself.email": _simple("myself_email", default_layer="user"),
    "whisper.system_audio": _FieldSpec(
        get=lambda s: str(s.whisper.system_audio),
        set=lambda s, v: setattr(s.whisper, "system_audio", v.strip().lower() in ("1", "true", "yes", "on")),
        default_layer="user",
    ),
    # whisper.cpp 用の日本語のモデル（#2993）。会議後の文字起こしは読まず（#3176）、会議中の文字起こしも外した
    # （#3185）。いまは ``get --json`` の ``in_use``（desktop の設定画面が読む）の口として残る。値は言語別既定まで
    # 解決したもの（未指定でも kotoba-v2 が返る）。user 層に限る。
    "whisper.model": _FieldSpec(
        get=lambda s: s.whisper.resolve_model_key("ja"),
        set=_set_whisper_model,
        default_layer="user",
        user_only=True,
        facts=_whisper_model_facts,
    ),
    "project.type": _FieldSpec(get=_get_project_type, set=_set_project_type, default_layer="project"),
    # Doberman の自動整備を止める（false、#3489）。未設定は有効。案件ごとの判断なので既定層は project。
    "doberman.auto_patrol": _patrol_flag(_AUTO_PATROL),
    "doberman.auto_delete_recordings": _patrol_flag(("doberman", "auto_delete_recordings"), fixed=True),
    # LLM backend の既定（#2037）。個人の好みなので既定層は user。案件単位で固定したいときだけ
    # `--layer project` で上書きする（例: codex 非対応の stage を回す案件）。secret ではない。
    "llm.backend": _FieldSpec(
        get=lambda s: s.llm.backend or None,
        set=_set_llm_backend,
        default_layer="user",
    ),
    # Claude の base URL とプロキシ（#242）。プロンプトと API キーの送り先を決めるので、LLM が書ける
    # project 層には置かせない（user 層だけ）。空文字で削除。資格情報入りの URL は検査で断るので secret ではない。
    "llm.claude_base_url": _claude_endpoint_field("claude_base_url", "validate_base_url"),
    "llm.claude_proxy": _claude_endpoint_field("claude_proxy", "validate_proxy"),
}


def _connector_field(spec: SettingSpec) -> _FieldSpec:
    """導入済み connector が宣言した設定を、既存の key と同じ口で扱えるようにする（#2495）。"""

    def get(settings: Settings) -> str | None:
        return spec.display(settings.extra_value(spec.path))

    def set_(settings: Settings, raw: str) -> None:
        try:
            settings.set_extra_value(spec.path, spec.parse(raw))
        except ValueError as exc:
            raise SettingsKeyError(str(exc)) from None

    return _FieldSpec(get=get, set=set_, default_layer=spec.layer, secret=spec.secret, fixed_layer=True, declared=spec)


def _effective(dir_path: Path, spec: SettingSpec) -> tuple[str | None, str | None]:
    """通知が使うのと同じ値（宣言した層、無ければ旧キー）と由来。"""
    try:
        found = effective_value(dir_path, spec)
    except ValueError as exc:  # 宣言した層の settings.json が壊れている
        raise SettingsKeyError(str(exc)) from None
    return (spec.display(found[0]), found[1]) if found else (None, None)


def _field(key: str) -> _FieldSpec:
    if key.startswith("llm.stage_models."):
        from doggies.commands.models.list import stages

        name = key.removeprefix("llm.stage_models.")
        backend, _, stage = name.partition(".")
        target = stages().get(stage)
        if backend not in LLM_BACKENDS or not target or not getattr(target.models, backend):
            raise SettingsKeyError(f"未対応の処理または接続先です: {name}")

        def save(settings: Settings, value: str) -> None:
            if value == "":
                settings.llm.stage_models.pop(name, None)
            elif valid_model(value):
                settings.llm.stage_models[name] = value
            else:
                raise SettingsKeyError("モデル名は英数字で始まる空白なしの識別子を指定してください（200文字以内）")

        return _FieldSpec(get=lambda s: s.llm.stage_models.get(name), set=save, default_layer="user", user_only=True)
    spec = FIELDS.get(key)
    if spec is None and (declared := setting_spec(key)) is not None:
        spec = _connector_field(declared)
    if spec is None:
        valid = ", ".join(sorted(FIELDS))
        raise SettingsKeyError(
            f"未知の key です: {key!r}（利用可能な key: {valid}。connector の設定は導入済み connector の"
            "宣言から決まります: `doggies connector list`）"
        )
    return spec


def mask_secret(value: str) -> str:
    """secret 値を末尾 4 桁だけ残してマスクする（#1326）。

    出力（stdout/``--json``）・RunLog 等、``run_set``/``run_list`` の payload を経由する
    先すべてに平文の secret が渡らないよう、payload を組み立てる前にこの関数で潰す
    （payload dict が唯一の出口なので、ここ 1 箇所で全経路を塞げる）。マスク部分は
    固定長（``***``）にして元の値の長さを推測させない。4 文字以下は末尾すら残さず
    全体を潰す。
    """
    if len(value) <= 4:
        return "****"
    return f"***{value[-4:]}"


def _layer_path(dir_path: Path, layer: str) -> Path:
    if layer == "user":
        return Settings.user_path()
    if layer == "org":
        org_id = org_id_for(dir_path)
        if not org_id:
            raise SettingsKeyError(
                f"{dir_path} はレジストリに登録されたプロジェクトではありません"
                "（`doggies project import` で先に登録してください。org を指定しなければ既定の所属に保存します）"
            )
        return org_storage_dir(org_id) / "settings.json"
    return dir_path / SETTINGS_FILE


def _load_layer(path: Path) -> Settings:
    if not path.exists():
        return Settings()
    return Settings.from_file(path)


def _save_layer(path: Path, settings: Settings) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # locale 非依存の UTF-8 固定（#1935）。読み取り側は Settings.from_file 経由
    # （_load_layer）で cp932 fallback を持つのでここでの読み手互換は考慮不要。
    path.write_text(settings.to_json(), encoding="utf-8")


def _resolve_read(dir_path: Path, layer: str | None, *, spec: _FieldSpec | None = None) -> Settings:
    """``--layer`` 指定時はその層のみ、省略時は 3 層マージ後の実効値を返す。

    connector の設定（``spec.fixed_layer``）は省略時も宣言した層だけを読む。通知が使う値（``connector_settings``）と
    表示を食い違わせない（#2495）。user 層だけの設定（``spec.user_only``）も同じで、文字起こしが読む user 層だけを
    読む（project 層に ``whisper`` があっても、実際に使われる値を返す。#2993）。
    """
    if layer is None and spec is not None and (spec.fixed_layer or spec.user_only):
        return _load_layer(_layer_path(dir_path, spec.default_layer))
    if layer is None:
        return find_org_settings(dir_path) or Settings()
    return _load_layer(_layer_path(dir_path, layer))


def _emit(event: str, payload: dict, *, json_output: bool, text: str) -> None:
    if json_output:
        record = envelope(event, payload)
        print(json.dumps(record, ensure_ascii=False))
        return
    console.print(text)


def _emit_error(message: str, *, json_output: bool) -> None:
    if json_output:
        record = envelope("error", {"message": message}, level="error")
        print(json.dumps(record, ensure_ascii=False))
    else:
        console.print(f"[red]{message}[/]")


def _check_connector_layer(dir_path: Path, key: str, spec: _FieldSpec, layer: str | None, *, force: bool) -> None:
    """connector の宣言した層は ``--force`` でも変えない（資格情報を同期層や他の層へ置かせない。#2495）。

    例外は org 層の項目で、user 層にも置ける（読む側は一式を org か user の 1 か所から読む。#2617 / #2624）。
    一式を org と user に分ける書き込みは ``--force`` なしでは止める。
    """
    declared = spec.declared
    org_item = declared is not None and declared.layer == "org"
    if layer not in (None, spec.default_layer) and not (layer == "user" and org_item):
        if declared is None:
            raise SettingsKeyError(f"{key} は {spec.default_layer} 層だけに設定できます")
        where = f"{spec.default_layer} 層" + ("か user 層" if org_item else "")
        raise SettingsKeyError(
            f"{key} は connector が {spec.default_layer} 層に宣言した設定です（{where}にだけ置けます）"
        )
    target = layer or spec.default_layer
    if target == "org" and not org_id_for(dir_path):
        hint = (
            f"この端末のすべての project で使うなら `--layer user` か `doggies connector setup {declared.connector}`"
            if declared is not None and org_item
            else "user 層には置けません"
        )
        raise SettingsKeyError(
            f"{key} は org 層に置く connector の設定ですが、"
            f"{dir_path} はレジストリに登録されたプロジェクトではありません"
            f"（`doggies project import .` で登録してください。{hint}）"
        )
    if declared is not None and org_item and not force:
        other, others = org_group(dir_path, declared.connector).split_by(declared.key, target)
        if others:
            raise SettingsKeyError(
                f"{key} を {target} 層に書くと、{declared.connector} の設定の一式が分かれます"
                f"（{other} 層に {', '.join(others)}）。"
                f"`--layer {other}` で書くか、`doggies connector setup {declared.connector} --all"
                f"{' --org' if target == 'org' else ''}` で一式を入れ直してください（分けてよいなら --force）"
            )


def set_value(dir_path: Path, key: str, value: str, *, layer: str | None = None, force: bool = False) -> Path:
    """emit を伴わない set 本体。他コマンドからの合成用（``project import/create --project-type`` 等）。

    ``layer`` 省略（``None``）時は key の ``default_layer`` へ自動ルーティングする（#1318）。
    バリデーション失敗・層解決の失敗・secret ガード違反は :class:`SettingsKeyError` を送出する。
    戻り値は書き込んだ settings ファイルのパス。
    """
    spec = _field(key)
    if spec.user_only and layer not in (None, "user"):
        raise SettingsKeyError(f"{key} は user 層だけに設定できます")
    if spec.fixed_layer:
        _check_connector_layer(dir_path, key, spec, layer, force=force)

    effective_layer = layer if layer is not None else spec.default_layer
    # Guard 1: secret を project 層（OneDrive 同期層）へ書くのは footgun。明示 `--layer project`
    # でも `--force` なしはエラーにする（secret の default_layer は project ではないので、これが
    # 発火するのは利用者が意図的に project を指定したときだけ）。
    if spec.secret and effective_layer == "project" and not force:
        raise SettingsKeyError(
            f"{key} は secret です。project 層（.doggies/settings.json）は OneDrive で組織に同期されるため"
            "既定では書けません（org / user 層に置くか、どうしても project 層に置くなら "
            "`--layer project --force` を明示してください）"
        )
    # Guard 2: `--layer` 省略で org 既定の secret を、どの登録プロジェクトの配下でもないフォルダへ
    # 書こうとした場合、user 層へ黙ってフォールバックせずエラーで登録へ導く（user 層に既に別 workspace の
    # token が居るケースを上書きから守るため）。org を指定していない登録プロジェクトは既定の所属に書く（#3147）。
    if layer is None and spec.secret and effective_layer == "org" and not org_id_for(dir_path):
        raise SettingsKeyError(
            f"{key} は既定で org 層に保存する secret ですが、"
            f"{dir_path} はレジストリに登録されたプロジェクトではありません"
            "（`doggies project import .` で登録するか、`--layer user` を明示してください。"
            "user 層へは自動フォールバックしません）"
        )
    path = _layer_path(dir_path, effective_layer)
    settings = _load_layer(path)
    # Guard 3: **この doggies より新しい設定ファイルは書き換えない**（#2097 / 設計は #2064）。
    # ``to_dict`` は自分が知っている形しか書けないので、v3 のファイルを v2 の doggies が保存
    # すると、知らない構造が ``_extra`` 経由で残っても stamp だけ v2 に落ち、次に読む新しい
    # doggies が「v2 なのに v3 の中身」を見ることになる。desktop を配布していて版が混ざる以上、
    # ここで止めるのが唯一の防御である。**読み取りは止めない**（``Settings.from_dict`` 参照）。
    if settings.source_version > SCHEMA_VERSION:
        raise SettingsKeyError(
            f"{path} は schema_version {settings.source_version} で、この doggies が扱える "
            f"v{SCHEMA_VERSION} より新しい設定です。doggies を更新してください"
            "（読み取りは続行できますが、書き換えると新しい版の設定を壊します）"
        )
    spec.set(settings, value)
    _save_layer(path, settings)
    return path


def get_value(dir_path: Path, key: str, *, layer: str = "project") -> str | None:
    """emit を伴わない get 本体。他コマンドからの合成用（``set_value`` の読み取り側ミラー）。

    指定層のファイルだけを読む（マージしない）。未知の key・層解決の失敗は
    :class:`SettingsKeyError` を送出する。ファイル未存在は unset（``None`` 側）として扱う。
    """
    spec = _field(key)
    return spec.get(_load_layer(_layer_path(dir_path, layer)))


def run_set(
    dir_path: Path, key: str, value: str, *, layer: str | None = None, force: bool = False, json_output: bool = False
) -> int:
    try:
        # 実際に書く層（省略時はルーティング後の default_layer）を先に解いておく。
        # **書き込み前の版を観測するため**でもある（#2097）: 保存後に読むと必ず現行版なので、
        # 「この保存で形が上がった」という一度きりの事実が記録できなくなる。
        spec = _field(key)
        effective_layer = layer if layer is not None else spec.default_layer
        # ここで層の解決に失敗しても**黙って先へ進む**。エラーの正典は ``set_value`` のガード
        # であり、観測のための先読みがそれを横取りすると、利用者は org 紐付けへ導く案内
        # （Guard 2）ではなく汎用のパス解決エラーを読まされることになる。
        before_version: int | None = None
        with suppress(SettingsKeyError):
            before_version = _load_layer(_layer_path(dir_path, effective_layer)).source_version
        path = set_value(dir_path, key, value, layer=layer, force=force)
    except SettingsKeyError as exc:
        _emit_error(str(exc), json_output=json_output)
        return 1
    # secret key の出力は値をマスクする（#1326）。text / --json 両出力・RunLog 等が読む
    # payload dict を組み立てる前に潰すので、経路が増えても平文が漏れない。
    shown_value = mask_secret(value) if spec.secret else value
    # 書き込み経路はここ 1 本なので、版の遷移もここ 1 行で全部残せる（#2097）。
    # ``migrated_from`` が非 null なら、この保存でファイルの形が上がったということ。
    migrated_from = before_version if before_version is not None and before_version < SCHEMA_VERSION else None
    _emit(
        "settings_saved",
        {
            "key": key,
            "value": shown_value,
            "layer": effective_layer,
            "path": str(path),
            "schema_version": SCHEMA_VERSION,
            "migrated_from": migrated_from,
        },
        json_output=json_output,
        text=f"{key} = {shown_value} ({path})",
    )
    return 0


def run_get(dir_path: Path, key: str, *, layer: str | None = None, json_output: bool = False) -> int:
    try:
        spec = _field(key)
        if layer is None and spec.declared is not None:
            value, source = _effective(dir_path, spec.declared)
        else:
            value, source = spec.get(_resolve_read(dir_path, layer, spec=spec)), None
    except SettingsKeyError as exc:
        _emit_error(str(exc), json_output=json_output)
        return 1
    _emit(
        "settings_value",
        {"key": key, "value": value, **({"source": source} if source else {}), **(spec.facts() if spec.facts else {})},
        json_output=json_output,
        text=value if value is not None else "(unset)",
    )
    return 0


def _covered_legacy(specs: dict[str, SettingSpec]) -> set[tuple[str, ...]]:
    """導入済み connector が ``legacy`` に宣言して引き継いでいる旧キー。"""
    return {path for declared in specs.values() for path in declared.legacy}


def _missing_payload(missing: MissingConnector) -> dict[str, object]:
    return {"provider": missing.provider, "keys": list(missing.keys), "install": missing.install}


def run_list(dir_path: Path, *, layer: str | None = None, json_output: bool = False) -> int:
    try:
        settings = _resolve_read(dir_path, layer)
    except SettingsKeyError as exc:
        _emit_error(str(exc), json_output=json_output)
        return 1
    # secret key は list でもマスクする（#1326）。get は明示的な値要求として対象外だが、
    # list は「一覧を見せる」用途で secret を平文表示する理由が無く、set と同じ出口を
    # 通る以上、同じ穴を残さない判断（PR の越境・残置判断に明記）。
    values: dict[str, str | None] = {}
    # user 層だけの設定は、層の指定が無ければ user 層から読む（_resolve_read と同じ規則。#2993）
    user_settings = _load_layer(_layer_path(dir_path, "user")) if layer is None else settings
    for key, spec in FIELDS.items():
        v = spec.get(user_settings if spec.user_only else settings)
        values[key] = mask_secret(v) if spec.secret and v is not None else v
    # connector の設定は通知と同じ規則で読む（宣言した層、無ければ旧キー。#2495）。
    # --layer 指定時はその層に置ける宣言分だけ（org 層の項目は user 層にも置ける。#2617 / #2624）。
    legacy: dict[str, str] = {}
    specs = setting_specs()
    for key, declared in specs.items():
        if layer not in (None, declared.layer) and not (layer == "user" and declared.layer == "org"):
            continue
        if layer is None:
            v, source = _effective(dir_path, declared)
            if source and source.startswith("legacy:"):
                legacy[key] = source
        else:
            v = declared.display(settings.extra_value(declared.path))
        values[key] = mask_secret(v) if declared.secret and v is not None else v
    # 旧設定を引き継ぐ connector が入っていなければ、本体の移行表の導入コマンドを添える（desktop が表示する。#2611）。
    # 層を指定した一覧は「その層の中身」なので混ぜない。
    missing = missing_connectors(dir_path, _covered_legacy(specs)) if layer is None else []
    if json_output:
        payload = {
            "settings": values,
            **({"legacy_sources": legacy} if legacy else {}),
            **({"missing_connectors": [_missing_payload(m) for m in missing]} if missing else {}),
        }
        print(json.dumps(envelope("settings_listed", payload), ensure_ascii=False))
        return 0
    _print_listed(values, legacy, missing)
    return 0


def _print_listed(values: dict[str, str | None], legacy: dict[str, str], missing: list[MissingConnector]) -> None:
    for m in missing:
        console.print(f"[yellow]{m.message}[/]")
    shown = {k: v for k, v in values.items() if v is not None}
    if not shown:
        console.print("(no settings configured)")
        return
    for k, v in shown.items():
        console.print(f"{k} = {v}" + (f"  [dim]（{legacy[k]}）[/]" if k in legacy else ""))
