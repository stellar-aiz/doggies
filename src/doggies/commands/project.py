"""``doggies project`` — 管理対象プロジェクトのレジストリ操作（#1214/#1215）。

desktop（Tauri subprocess）・CLI 双方の入口。``services/project_registry.py`` の CRUD を
薄くラップし、書き込み系（import / remove / create）は保存後の**レジストリ全件**を
``projects_listed`` の 1 イベントで返す（desktop が再 fetch 不要で反映できる「書いたら
一覧を返す」パターン）。

JSONL envelope は進捗ストリームではない一度きりの静的結果なので、``stream_started`` は
出さず ``projects_listed`` の 1 イベントのみを出す（#945 の ``{ts,level,stage,event,payload}``
契約）。バリデーション失敗（存在しないパス等）は ``error`` イベント + 非 0 終了コードで返す。
"""

from __future__ import annotations

import contextlib
import json
import sys
from pathlib import Path

from rich.console import Console
from rich.prompt import Prompt

from doggies.services.jsonl_envelope import envelope
from doggies.assets import SCHEMA_DIR
from doggies.commands.console_encoding import MARK_OK, MARK_WARN
from doggies.models.settings import ProjectType
from doggies.services.project_registry import (
    DEFAULT_ORG_ID,
    ProjectRegistryError,
    add_project,
    check_org_id,
    effective_org_id,
    is_registered,
    load_projects,
    org_id_for,
    org_name,
    org_storage_dir,
    relink_project,
    remove_project,
    set_favorite,
    set_org_id,
)

console = Console(highlight=False)


def _configure_json_stdio_utf8() -> None:
    """``--json`` の stdout/stderr wireをOS locale非依存のUTF-8へ固定する。

    pytestの``StringIO``など``reconfigure``を持たないstreamはそのまま使う。通常CLIは
    このhelperを呼ばないため、端末向けencodingの既存挙動には影響しない。
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(encoding="utf-8")


def _project_payload(p, org_names: dict[str, str | None]) -> dict:
    """エントリの JSON 表現。path がディスクに無ければ ``missing: true`` を付ける（#1315）。

    missing は実行時に計算する表示用フラグで、projects.json には保存しない
    （レジストリの保存形式を変えず、フォルダが復活すれば自然に消える）。``org_name`` も同じく
    出力時に添える、利用者が付けた所属の表示名（#3148）。付けていなければ ``None``（JSON の ``null``）で、
    既定の所属でも同じ。id や「既定の所属」で代用しない（代わりの文言は表示する側が決める）。
    ``org_names`` は org id → 表示名の表（1 回の出力で org ごとに 1 度だけ ``org.json`` を読む）。
    """
    d = p.to_dict()
    d["org_name"] = org_names[effective_org_id(p.org_id)]
    if not Path(p.path).is_dir():
        d["missing"] = True
    return d


def _emit_projects(*, json_output: bool) -> None:
    if json_output:
        _configure_json_stdio_utf8()
    projects = load_projects()
    if json_output:
        org_names = {org_id: org_name(org_id) for org_id in {effective_org_id(p.org_id) for p in projects}}
        record = envelope("projects_listed", {"projects": [_project_payload(p, org_names) for p in projects]})
        print(json.dumps(record, ensure_ascii=False))
        return
    if not projects:
        console.print("[yellow]管理対象プロジェクトがありません[/]")
        return
    for p in projects:
        if Path(p.path).is_dir():
            console.print(str(p.path))
        else:
            console.print(f"[red]{p.path}（フォルダが見つかりません。doggies project relink で復旧できます）[/]")


def _emit_event(event: str, payload: dict, *, human: str, json_output: bool) -> None:
    """``projects_listed`` 以外の途中経過を 1 行の envelope として出す（#1906）。

    ``project`` グループは元来「1 コマンド = 1 envelope」だが、``--restructure`` は
    結果（プラン / 適用内容）が登録一覧と別次元なので専用イベントを足す。desktop の
    ``runProjects`` は ``projects_listed`` で resolve し未知イベントを読み飛ばすため、
    先に流れるこれらは既存の呼び出し側に影響しない。
    """
    if json_output:
        _configure_json_stdio_utf8()
        record = envelope(event, payload)
        print(json.dumps(record, ensure_ascii=False))
        return
    console.print(human)


def _emit_error(message: str, *, json_output: bool) -> None:
    if json_output:
        _configure_json_stdio_utf8()
        record = envelope("error", {"message": message}, level="error")
        print(json.dumps(record, ensure_ascii=False))
    else:
        console.print(f"[red]{message}[/]")


def run_list(*, json_output: bool = False) -> int:
    """レジストリを読んで列挙する（os.walk しない・#1214 AC-4）。"""
    _emit_projects(json_output=json_output)
    return 0


def _write_project_type(dir_path: Path, project_type: str, *, json_output: bool) -> bool:
    """``project.type`` を project 層 settings.json へ書く（``--project-type`` 指定時）。

    種別はレジストリでなく ``{project}/.doggies/settings.json`` が正本（``doggies.assets``
    の module docstring）。値の妥当性は CLI の ``click.Choice`` が先に保証する
    ため通常失敗しないが、安全側で ``SettingsKeyError`` を error イベントに落とす。
    """
    from doggies.commands.project_settings import SettingsKeyError, set_value

    try:
        set_value(dir_path, "project.type", project_type)
    except SettingsKeyError as exc:
        _emit_error(str(exc), json_output=json_output)
        return False
    return True


def _org_id_rejected(org_id: str | None, *, json_output: bool) -> bool:
    """使えない ``--org-id`` なら error を出して True（フォルダを作る前に弾く・#3147 AC-8）。"""
    if not org_id:
        return False
    try:
        check_org_id(org_id)
    except ProjectRegistryError as exc:
        _emit_error(str(exc), json_output=json_output)
        return True
    return False


def run_import(
    path: str,
    *,
    org_id: str | None = None,
    project_type: str = "",
    ensure: bool = False,
    restructure: bool = False,
    only: tuple[str, ...] = (),
    backend_name: str = "claude",
    json_output: bool = False,
) -> int:
    """PATH（既存フォルダ）を管理対象として登録する（#1317）。

    「登録動詞」を ``import`` に一本化した（旧 ``add`` を改名。シグネチャは維持）。存在しない
    パス・project マーカーを持たないパスは error + rc=1 でレジストリを変えない。

    ``ensure`` 指定時は登録の**前**に標準フォルダを補完する（#1905。``run_init`` と同じ順序。
    ``add_project`` が marker を持たない dir を拒否するため、注入が先でなければならない）。
    既定は ``False`` で、素の ``import`` は marker ガード（#1214 AC-3）をそのまま保つ。

    ``restructure`` は標準フォルダ外の既存コンテンツの整理（#1906）。整理先の標準フォルダが
    存在している必要があるので ``ensure`` を**含意**する。整理そのものの規律（プランを
    残す・全件適用しない・安全則）は ``commands/project_restructure`` が正本。

    ``org_id`` 省略（``None``）は「指定なし」で、登録済みの project は今の所属を保つ（#3147）。
    """
    if _org_id_rejected(org_id, json_output=json_output):
        return 1
    dir_path = Path(path).expanduser().resolve()
    # ``--restructure`` は整理先が要るので ``--ensure`` を含意する（#1906 AC-5）。
    ensure = ensure or restructure
    if ensure:
        # ``_create_standard_folders`` は ``parents=True`` なので、ガードが無いと存在しない
        # パスをフォルダごと新規作成してしまう（``project create`` の責務を侵す）。
        if not dir_path.is_dir():
            _emit_error(f"フォルダが存在しません: {dir_path}", json_output=json_output)
            return 1
        if not _prepare_folders(dir_path, json_output=json_output):
            return 1
    try:
        add_project(dir_path, org_id=org_id)
    except ProjectRegistryError as exc:
        _emit_error(str(exc), json_output=json_output)
        return 1
    if project_type and not _write_project_type(dir_path, project_type, json_output=json_output):
        return 1
    if restructure and _run_restructure(dir_path, only=only, backend_name=backend_name, json_output=json_output) != 0:
        return 1
    _emit_projects(json_output=json_output)
    return 0


def _run_restructure(dir_path: Path, *, only: tuple[str, ...], backend_name: str, json_output: bool) -> int:
    """``--restructure`` のプラン相 / 適用相を回す（#1906）。

    ``only`` が空なら**プランを作って提示するだけ**でファイルは一切動かさない。``only`` が
    与えられたときだけ、保存済みプランの中の該当項目を適用する。LLM を呼ぶのはプラン相
    だけで、そこは ``project_restructure.run_plan`` が confined 子へ逃がす。
    """
    from doggies.commands import project_restructure as pr

    if only:
        items = pr.load_plan(dir_path)
        if items is None:
            _emit_error(
                "整理プランがありません。先に `doggies project import --restructure` を実行してください",
                json_output=json_output,
            )
            return 1
        report = pr.apply_plan(dir_path, items, only=only)
        _emit_event(
            "restructure_applied",
            report.to_payload(),
            human=(
                f"整理: 移動 {len(report.moved)} 件 / 見送り {len(report.skipped)} 件 "
                f"/ 分類不能 {len(report.unclassified)} 件"
            ),
            json_output=json_output,
        )
        return 0

    rc = pr.run_plan(dir_path, backend_name=backend_name)
    items = pr.load_plan(dir_path) if rc == 0 else None
    if items is None:
        _emit_error("整理プランを生成できませんでした", json_output=json_output)
        return 1
    payload = pr.plan_payload(dir_path, items)
    _emit_event(
        "restructure_planned",
        payload,
        human=(
            f"整理プラン: 移動候補 {len(payload['items'])} 件 / 分類不能 {len(payload['unclassified'])} 件"
            "（まだ何も動かしていません。適用するには --only に対象名を並べて再実行してください）"
        ),
        json_output=json_output,
    )
    return 0


def run_remove(path: str, *, json_output: bool = False) -> int:
    try:
        remove_project(path)
    except ProjectRegistryError as exc:
        _emit_error(str(exc), json_output=json_output)
        return 1
    _emit_projects(json_output=json_output)
    return 0


def run_relink(old_path: str, new_path: str, *, json_output: bool = False) -> int:
    """リネーム / 移動で stale になったエントリを新パスへ付け替える（#1315）。"""
    try:
        relink_project(old_path, new_path)
    except ProjectRegistryError as exc:
        _emit_error(str(exc), json_output=json_output)
        return 1
    _emit_projects(json_output=json_output)
    return 0


def run_set_favorite(path: str, *, favorite: bool, json_output: bool = False) -> int:
    """登録済み ``path`` の favorite を設定し、保存後の全件を返す（#1239）。"""
    try:
        set_favorite(path, favorite)
    except ProjectRegistryError as exc:
        _emit_error(str(exc), json_output=json_output)
        return 1
    _emit_projects(json_output=json_output)
    return 0


def _create_standard_folders(dir_path: Path) -> None:
    """標準フォルダ構造（``0_KeyContext`` 等）と、``subfolders`` を持つ項目の下位フォルダを作る。

    ``init_proj`` と同じ正典を読む。既存のフォルダは触らない（冪等）。

    フォルダが空（隠しファイルを含めて何も無い）ときだけ、整理方針の初期設定
    ``.doggies/maintenance/{minutes,data,work}/MAINTENANCE.md`` を標準フォルダより**先に** 3 つ揃えて置く（#3613）。
    置けなければ ``SeedError`` で止める（フォルダは空のまま残るので、再実行で置き直せる）。既存の案件へは足さず、
    再実行でも上書きしない。強制終了で残った初期設定の一時フォルダは「空でない」と数えない。
    """
    from doggies.commands import project_maintenance as maintenance

    if all(maintenance.is_seed_staging(entry.name) for entry in dir_path.iterdir()):
        maintenance.seed(dir_path)
    schema = json.loads((SCHEMA_DIR / "standard_folders.json").read_text(encoding="utf-8"))
    for folder in schema.get("folders", []):
        (dir_path / folder["name"]).mkdir(parents=True, exist_ok=True)
        for sub in folder.get("subfolders", []):
            (dir_path / folder["name"] / sub).mkdir(parents=True, exist_ok=True)


def _prepare_folders(dir_path: Path, *, json_output: bool) -> bool:
    """``_create_standard_folders`` を回し、失敗したら理由を出して False（成功と報告しない）。"""
    from doggies.commands.project_maintenance import SeedError

    try:
        _create_standard_folders(dir_path)
    except SeedError as exc:
        _emit_error(f"整理方針の初期設定を置けませんでした（{exc.reason}）: {dir_path}", json_output=json_output)
        return False
    except OSError as exc:
        _emit_error(f"標準フォルダを用意できませんでした（{type(exc).__name__}: {exc}）", json_output=json_output)
        return False
    return True


def run_create(
    path: str, *, name: str | None = None, org_id: str | None = None, project_type: str = "", json_output: bool = False
) -> int:
    """``path`` に新規プロジェクトフォルダ（標準構造）を作り、登録する（#1215 AC-3）。

    ``name`` 省略時は ``path`` のフォルダ名をそのまま登録名として使う（フォルダ名 ≒
    プロジェクト名）。かつて ``path`` を親フォルダ・``--name`` を必須のフォルダ名として
    合成していたが、両者に同じ値を渡すと `<path>/<name>` の二重階層になる footgun があった。
    """
    if name is not None and not name.strip():
        _emit_error("プロジェクト名が空です", json_output=json_output)
        return 1
    if _org_id_rejected(org_id, json_output=json_output):
        return 1
    project_dir = Path(path).expanduser().resolve()
    clean = name.strip() if name is not None else project_dir.name
    if not project_dir.parent.is_dir():
        _emit_error(f"保存先フォルダが存在しません: {project_dir.parent}", json_output=json_output)
        return 1
    if project_dir.exists():
        _emit_error(f"同名のフォルダが既に存在します: {project_dir}", json_output=json_output)
        return 1
    project_dir.mkdir(parents=True)
    if not _prepare_folders(project_dir, json_output=json_output):
        with contextlib.suppress(OSError):
            project_dir.rmdir()  # 作ったばかりで空のままなら片付ける（中身があれば残す）
        return 1
    try:
        add_project(project_dir, name=clean, org_id=org_id)
    except ProjectRegistryError as exc:  # 生成直後なので通常起きないが安全側で握る
        _emit_error(str(exc), json_output=json_output)
        return 1
    if project_type and not _write_project_type(project_dir, project_type, json_output=json_output):
        return 1
    _emit_projects(json_output=json_output)
    return 0


def _prompt_project_type(current: str | None) -> ProjectType | None:
    """``project.type`` の番号選択メニュー。空 Enter は現状維持（``None`` = 書き込みなし）。"""
    types = list(ProjectType)
    console.print()
    console.print("[bold]Project type[/]（skill 注入の出し分けに使う）")
    for i, t in enumerate(types, start=1):
        marker = "  [dim](現在の値)[/]" if t.value == current else ""
        console.print(f"  {i}) {t.value}{marker}")
    while True:
        raw = Prompt.ask("番号を入力（Enter で現状維持）", default="").strip()
        if raw == "":
            return None
        if raw.isdigit() and 1 <= int(raw) <= len(types):
            return types[int(raw) - 1]
        console.print(f"[yellow]1〜{len(types)} の番号で選択してください[/]")


def _notice_org_layer_absent(dir_path: Path, org_id: str) -> None:
    """新規に紐付けた org の層ファイルがまだ無ければ、その場で気づかせる（非ブロッキング・#1363）。

    通知の connector が org 層に宣言した設定（token など）は、org 層のファイルに置くまで使えない。
    ``init`` は止めず案内だけ出す（#608 / #1319 の流儀）。判定は **層ファイルの実在のみ**（``init`` の
    時点ではそのプロジェクトが何を使うか分からないため、中身には踏み込まない。中身の確かめは
    ``doggies connector test <name>``。#2495）。
    """
    path = org_storage_dir(org_id) / "settings.json"
    if path.exists():
        return
    console.print(f"[yellow]  {MARK_WARN} org `{org_id}` の設定はまだありません（{path}）[/]")
    console.print(
        f"[yellow]    → 通知の connector の token などは `doggies project settings set {dir_path}"
        " connectors.<name>.<key> …` で org 層に置けます（`doggies connector list` で導入済みの connector を確認）[/]"
    )


def _prompt_org(dir_path: Path) -> None:
    """init の 2 問目: org の紐付け。空 Enter は現状維持 / skip。使えない id は ``ProjectRegistryError``。

    org は利用者の所属で、同じ所属の他プロジェクトと通知の token / メンバーマスタ（org 層）を共有する
    ためのキー（#3147）。紐付けはレジストリ（projects.json）が正本で、dir_path 自身が登録 project なので
    ``org_id_for`` は自分の org を返す。既定の所属は空欄として聞き、警告も出さない（#3147 AC-7）。
    """
    current = org_id_for(dir_path)
    current_org = "" if current in (None, DEFAULT_ORG_ID) else current
    raw_org = Prompt.ask(
        f"org ID（所属。例 acme。指定しなければ既定の所属、戻すときは {DEFAULT_ORG_ID}。Enter で現状維持 / skip）",
        default=current_org,
    ).strip()
    if raw_org and raw_org != current_org:  # 空 Enter は skip（type と同じく現状維持）
        set_org_id(dir_path, raw_org)
        if raw_org != DEFAULT_ORG_ID:
            _notice_org_layer_absent(dir_path, raw_org)


def run_init(path: str = ".") -> int:
    """既存フォルダに doggies の仕組みをインジェクトし、プロジェクトとして登録する（#1299）。

    対話式・再走可能・冪等。既存正典（``_create_standard_folders`` / ``add_project`` /
    ``set_org_id`` / ``project_settings.set_value``）の薄い合成であり、独自の永続化経路を
    持たない。

    - 標準フォルダ注入をレジストリ登録より先に行う（``add_project`` は marker を持たない
      dir を拒否するため）
    - 登録済み path では ``add_project`` を呼ばない（再登録は name / org_id を引数値で
      リセットする冪等上書き仕様のため。favorite のみ引き継がれる）
    - プロンプトは type / org の 2 問。既存値を default とし、空 Enter は現状維持
      （#204 の再走可能設計を踏襲）。org 紐付けは ``set_org_id`` で name / favorite を保った
      まま差し替える（#1317。#1318 の secret org 層ルーティングの前提をここで済ませる）
    """
    from doggies.commands.project_settings import SettingsKeyError, get_value, set_value

    dir_path = Path(path).expanduser().resolve()
    if not dir_path.is_dir():
        console.print(f"[red]フォルダが存在しません: {dir_path}[/]")
        console.print("新規プロジェクトの作成は `doggies project create <path>` を使ってください")
        return 1

    if not _prepare_folders(dir_path, json_output=False):
        return 1
    console.print(f"[green]{MARK_OK}[/] 標準フォルダを用意しました: {dir_path}")

    if is_registered(dir_path):  # NFC/NFD 差でも登録済みを取りこぼさない（#1304）
        console.print(f"[green]{MARK_OK}[/] レジストリ登録済み（そのまま維持）")
    else:
        try:
            add_project(dir_path)
        except ProjectRegistryError as exc:  # 直前にフォルダ注入済みなので通常起きないが安全側で握る
            console.print(f"[red]{exc}[/]")
            return 1
        console.print(f"[green]{MARK_OK}[/] レジストリに登録しました")

    try:
        current_type = get_value(dir_path, "project.type")
    except Exception:  # 壊れた settings.json でも init 自体は続行する（旧 init と同じ寛容さ）
        current_type = None
    try:
        selected = _prompt_project_type(current_type)
        if selected is not None and selected.value != current_type:
            set_value(dir_path, "project.type", selected.value)
        _prompt_org(dir_path)
    except ProjectRegistryError as exc:
        console.print(f"[red]{exc}[/]")
        return 1
    except SettingsKeyError as exc:  # enum 由来の値のみ渡すため通常起きないが安全側で握る
        console.print(f"[red]{exc}[/]")
        return 1

    console.print(f"\n{MARK_OK} Initialized: {dir_path}")
    return 0
