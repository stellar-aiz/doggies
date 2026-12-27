"""管理対象プロジェクトのレジストリ（user storage）。#1214

「どのプロジェクトが管理対象か」をディレクトリ走査（マーカー判定）でその都度導出する
代わりに、``~/.doggies/config/projects.json`` に一覧を正典として持つ。desktop
（Tauri subprocess）・CLI 双方が同じ API で CRUD する（旧 org_root 配下の一括走査は
#1317 で撤去済み）。

スキーマ::

    {"projects": [{"path": "/abs/path", "name": "client_a", "org_id": "acme"}]}

- ``path`` が識別キー（絶対パスに正規化）。同一 path の重複追加は上書き（idempotent）。
- ``name`` は表示用（省略時は path の basename から導出）。
- ``org_id`` は利用者の所属（org）のキー（#1216 / #3147）。org は設定を共有する、
  利用者が属する側の組織で、クライアントではない。既定は ``""`` で、**空文字は「既定の所属」**
  （予約 id :data:`DEFAULT_ORG_ID`）を意味する。値は空文字のまま保存し（移行しない）、
  解決するとき（:func:`org_id_for`）に予約 id へ読み替える。物理配置（共通の親フォルダ）では
  なく、この明示キーで org を表現するため、共通の親を持たない複数プロジェクトが同じ org を共有できる。

このモジュールは user storage 空間（``~/.doggies/config/``）だけを触り、project 側の
``.doggies/`` には書かない（配置制約からの解放が本 Issue の目的）。
"""

from __future__ import annotations

import json
import logging
import unicodedata
from dataclasses import dataclass
from pathlib import Path, PurePath

from doggies.paths import KEY_CONTEXT_DIR, COMMUNICATION_DIR, WORK_DIR, user_config_dir
from doggies.services.json_store import write_json_atomic

logger = logging.getLogger(__name__)

# project の目印（このいずれかの subdir を持つ dir を 1 project とみなす）。
PROJECT_MARKERS: tuple[str, ...] = (KEY_CONTEXT_DIR.name, COMMUNICATION_DIR.name, WORK_DIR.name)


#: 既定の所属の予約 id（#3147）。``org_id`` が空の案件はこの org に属する。先頭の ``_`` は予約域で、
#: 利用者が指定する ``org_id`` には使えない（この id だけは「既定の所属」を指す意味で受け付ける）。
DEFAULT_ORG_ID = "_default"


class ProjectRegistryError(Exception):
    """レジストリ操作の失敗（存在しないパス・project でないパスの追加等）。"""


def check_org_id(org_id: str) -> str:
    """利用者が指定した org id を検査してそのまま返す（#3147）。

    ``org_id`` はそのまま ``orgs/<org_id>/`` のフォルダ名になるので、パス区切り・``.``・``..`` と
    予約域（``_`` 始まり。:data:`DEFAULT_ORG_ID` は既定の所属を指すので通す）を弾く。既存の id
    （CJK を含む）は通す。不正なら :class:`ProjectRegistryError`。
    """
    if org_id == DEFAULT_ORG_ID:
        return org_id
    if org_id in ("", ".", "..") or "/" in org_id or "\\" in org_id:
        raise ProjectRegistryError(f"org id に使えない値です: {org_id!r}（空・`.`・`..`・パス区切りは不可）")
    if org_id.startswith("_"):
        raise ProjectRegistryError(
            f"org id に使えない値です: {org_id!r}（`_` で始まる名前は予約済み。既定の所属は `{DEFAULT_ORG_ID}`）"
        )
    return org_id


def stored_org_id(org_id: str) -> str:
    """利用者が指定した org id を、レジストリに保存する値へ変える（既定の所属は空文字・#3147）。"""
    return "" if org_id in ("", DEFAULT_ORG_ID) else check_org_id(org_id)


def effective_org_id(stored: str) -> str:
    """レジストリの ``org_id`` を、実際に使う org の id へ読み替える（空文字は既定の所属・#3147）。"""
    return stored or DEFAULT_ORG_ID


def canonical_path(path: str | Path) -> str:
    """パス同一性判定用の正準キー（#1304）。

    ``resolve()`` した絶対パスを Unicode NFC で正規化した文字列を返す。macOS の
    ファイルシステム走査（``project import`` / ネイティブダイアログ）は NFD（分解形）を、
    人間のタイプ・コピペは NFC（合成形）を渡してくるため、生文字列比較では見た目同一の
    フォルダが別物扱いになり silent no-op / 二重登録 / org 解決失敗を招く。``resolve()``
    は Unicode 正規化をしないので、比較キーとして本ヘルパーに一元化する。

    **保存形式は変えない**（``RegisteredProject.path`` は従来どおり ``resolve()`` の生値）。
    APFS のパス lookup は正規化非依存なので保存形の混在に実害はなく、migration も不要。

    レジストリ以外の台帳（``bind_consent`` / ``tool_grants``）も project のキーにこれを使う（#2454）。
    """
    return unicodedata.normalize("NFC", str(Path(path).expanduser().resolve()))


@dataclass
class RegisteredProject:
    """レジストリの 1 エントリ。desktop の ``ProjectEntry {name, path}`` と互換。"""

    path: str
    name: str
    org_id: str = ""
    # よく使うプロジェクトを一覧最上部に固定し、起動時に選択する（#1239）。既定 False。
    favorite: bool = False

    def to_dict(self) -> dict:
        d: dict = {"path": self.path, "name": self.name}
        if self.org_id:
            d["org_id"] = self.org_id
        if self.favorite:
            d["favorite"] = True
        return d


def _orgs_root() -> Path:
    """org ごとの置き場を束ねる ``orgs/``（設定と台帳の置き場の下）。"""
    return user_config_dir() / "orgs"


def registry_path() -> Path:
    """``~/.doggies/config/projects.json``（レジストリファイル）。"""
    return user_config_dir() / "projects.json"


def org_storage_dir(org_id: str) -> Path:
    """``~/.doggies/config/orgs/<org_id>/``（org 層設定の置き場・#1216）。"""
    return _orgs_root() / org_id


def list_org_ids() -> list[str]:
    """実在する org ストレージの id を昇順で列挙する（``orgs/`` 未存在は空・#1364）。

    ``doggies org list`` が「宣言（``projects.json`` の ``org_id``）と実体の和集合」を作るための
    実体側。「``orgs/`` 直下の各サブディレクトリが 1 org」というレイアウトは :func:`_orgs_root` と
    同じくこのモジュールが持ち、消費側（``commands/org.py``）へは複写しない。
    """
    root = _orgs_root()
    if not root.is_dir():
        return []
    return sorted(entry.name for entry in root.iterdir() if entry.is_dir())


#: org 自身の属性を置くファイル（``orgs/<org_id>/org.json``・#3148）。``settings.json`` は 3 層で継承されるので
#: 使わない（表示名を案件や端末の設定に混ぜない）。今の属性は表示名 ``name`` だけ。
_ORG_FILE = "org.json"

#: 表示名の無い既定の所属を CLI の一覧と画面で示す名前（#3148）。``project list --json`` には渡さない
#: （desktop は自分の言語で代わりの文言を決める）。
DEFAULT_ORG_LABEL = "既定の所属"


def org_file_path(org_id: str) -> Path:
    """``~/.doggies/config/orgs/<org_id>/org.json``（org の属性・#3148）。"""
    return org_storage_dir(org_id) / _ORG_FILE


def _read_org_file(org_id: str) -> dict:
    """``org.json`` の中身。無い・読めない・壊れているときは空（壊れていたら警告に残す）。"""
    path = org_file_path(org_id)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except PermissionError:  # confined 子からは見えない（想定内。load_projects と同じ扱い）
        logger.debug("org.json が confined 子から見えません（想定内）: %s", path)
        return {}
    except (json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
        logger.warning("org.json を読めません。表示名なしとして扱います: %s（%s）", path, exc)
        return {}
    if not isinstance(data, dict):
        logger.warning("org.json の形が違います。表示名なしとして扱います: %s", path)
        return {}
    return data


def _name_of(data: dict) -> str | None:
    """``org.json`` の中身から表示名 ``name`` を取る（無い・空・型違いは ``None``）。"""
    name = data.get("name")
    return name if isinstance(name, str) and name else None


def org_name(org_id: str) -> str | None:
    """利用者が付けた org の表示名。付けていなければ ``None``（id や代わりの文言で埋めない）。#3148"""
    return _name_of(_read_org_file(org_id))


def org_display_name(org_id: str) -> str:
    """CLI の一覧と画面に出す org の名前: 表示名、無ければ id（既定の所属は :data:`DEFAULT_ORG_LABEL`）。#3148"""
    return org_name(org_id) or (DEFAULT_ORG_LABEL if org_id == DEFAULT_ORG_ID else org_id)


def set_org_name(org_id: str, name: str) -> str | None:
    """org の表示名を ``org.json`` に書く。空文字なら消す（ほかの属性が無ければファイルごと、空になった置き場も消す）。

    ``projects.json`` と ``orgs/`` のフォルダ名には触れない（id は変わらない）。戻り値は変更前の表示名。
    org の存在確認は呼び手（``commands/org.py``）が持つ。
    """
    data = _read_org_file(org_id)
    before = _name_of(data)
    path = org_file_path(org_id)
    if name:
        write_json_atomic(path, {**data, "name": name})
    elif "name" in data:
        del data["name"]
        if data:
            write_json_atomic(path, data)
        else:
            path.unlink()
            # set-name が org.json のために作った置き場なら、空になったら片付ける（ほかに何かあれば残す）
            if not any(path.parent.iterdir()):
                path.parent.rmdir()
    return before


def is_project_dir(path: Path) -> bool:
    """``path`` が project（``PROJECT_MARKERS`` のいずれかを subdir に持つ dir）か。"""
    return path.is_dir() and any((path / m).is_dir() for m in PROJECT_MARKERS)


def load_projects() -> list[RegisteredProject]:
    """レジストリを読み、エントリ一覧を返す。未存在 / 破損は空リスト。"""
    path = registry_path()
    # ``path.exists()`` で存在確認しない: ``Path.exists()`` が握り潰すのは
    # ENOENT/ENOTDIR/EBADF/ELOOP だけで **EPERM は伝播する**。confined 子（seatbelt / bwrap）は
    # ``~/.doggies/config`` を読めないため、素通しにすると犬の起動がそのまま落ちる（#1605 の回帰。
    # 2026-08-04 実測）。レジストリは全クライアントのパス一覧なので**読めないのがあるべき姿**で、
    # grant で解決してはならない（同ディレクトリの settings.json は egress 資格情報を持つ）。
    try:
        raw = json.loads(path.read_text(encoding="utf-8")).get("projects", [])
    except FileNotFoundError:
        return []
    except PermissionError:
        # **「見えない」は「壊れている」ではない**（#1646）。confined 子から
        # ``~/.doggies/config/`` が読めないのは設計どおりで、grant で解決してはならない
        # （同ディレクトリの settings.json は egress 資格情報を持ち、レジストリ自体も
        # 全クライアントのパス一覧）。破損として警告すると、正常動作のたびにユーザーへ
        # 「自分のデータが壊れた」と誤解させ、本物の破損警告が信用されなくなる。
        logger.debug("projects.json が confined 子から見えません（想定内）: %s", path)
        return []
    except (json.JSONDecodeError, OSError):
        logger.warning("projects.json が破損しています。空として扱います: %s", path)
        return []
    projects: list[RegisteredProject] = []
    for entry in raw:
        if not isinstance(entry, dict) or not entry.get("path"):
            continue
        p = str(entry["path"])
        projects.append(
            RegisteredProject(
                path=p,
                name=str(entry.get("name") or Path(p).name),
                org_id=str(entry.get("org_id", "") or ""),
                favorite=bool(entry.get("favorite", False)),
            )
        )
    return projects


def save_projects(projects: list[RegisteredProject]) -> None:
    """エントリ一覧をレジストリへ丸ごと書き出す。"""
    write_json_atomic(registry_path(), {"projects": [p.to_dict() for p in projects]})


def add_project(path: str | Path, *, name: str | None = None, org_id: str | None = None) -> RegisteredProject:
    """``path`` を管理対象として登録する（idempotent。同一 path は上書き）。

    存在しないパス・project マーカー（``0_KeyContext`` 等）を持たないパス・使えない ``org_id``
    （:func:`check_org_id`）は ``ProjectRegistryError`` を送出し、レジストリは変更しない（#1214 AC-3）。

    ``org_id`` を省略（``None``）すると、登録済みなら既存の所属を引き継ぐ（取り込み直しで所属を
    黙って変えない・#3147）。既定の所属へ戻すときは :data:`DEFAULT_ORG_ID` を明示する。
    """
    stored = None if org_id is None else stored_org_id(org_id)
    resolved = Path(path).expanduser().resolve()
    if not resolved.exists():
        raise ProjectRegistryError(f"パスが存在しません: {resolved}")
    if not is_project_dir(resolved):
        raise ProjectRegistryError(
            f"project ではありません（{'/'.join(PROJECT_MARKERS)} のいずれも持ちません）: {resolved}"
        )
    # 冪等上書き（再インポート / 再 add）で既存の favorite を消さない（#1239）。name は引数で
    # 差し替わるが、favorite はユーザーの明示操作なので引き継ぐ。org_id も明示したときだけ差し替える（#3147）。
    # 同一性は正準キー（NFC 正規化）で判定し、NFC/NFD 差で二重登録・favorite 取りこぼしを防ぐ（#1304）。
    key = canonical_path(resolved)
    current = load_projects()  # 1 スナップショットを existing 検索と dedup で共有する
    existing = next((p for p in current if canonical_path(p.path) == key), None)
    if stored is None:
        stored = existing.org_id if existing else ""
    entry = RegisteredProject(
        path=str(resolved),
        name=name or resolved.name,
        org_id=stored,
        favorite=existing.favorite if existing else False,
    )
    projects = [p for p in current if canonical_path(p.path) != key]
    projects.append(entry)
    save_projects(projects)
    return entry


def set_favorite(path: str | Path, favorite: bool) -> RegisteredProject:
    """登録済み ``path`` の favorite フラグを設定する（#1239）。

    未登録の path は ``ProjectRegistryError`` を送出する（favorite はレジストリ登録済み
    プロジェクトの metadata であり、登録と分離されているため）。
    """
    resolved = Path(path).expanduser().resolve()
    key = canonical_path(resolved)  # NFC/NFD 差でも登録済みなら一致させる（#1304）
    projects = load_projects()
    target = next((p for p in projects if canonical_path(p.path) == key), None)
    if target is None:
        raise ProjectRegistryError(f"レジストリに登録されていません: {resolved}")
    target.favorite = favorite
    save_projects(projects)
    return target


def set_org_id(path: str | Path, org_id: str) -> RegisteredProject:
    """登録済み ``path`` の ``org_id`` を設定する（``project init`` の org 紐付け・#1317）。

    未登録の path は ``ProjectRegistryError`` を送出する。``add_project`` の冪等上書きと違い
    ``name`` / ``favorite`` を保持したまま org 紐付けだけを差し替えるため、init の再走
    （既存の登録名 / お気に入りを維持したまま org を後付けする）に使える。使えない ``org_id`` は
    :func:`add_project` と同じく ``ProjectRegistryError``（:data:`DEFAULT_ORG_ID` は空文字で保存する）。
    """
    org_id = stored_org_id(org_id)
    resolved = Path(path).expanduser().resolve()
    key = canonical_path(resolved)  # NFC/NFD 差でも登録済みなら一致させる（#1304）
    projects = load_projects()
    target = next((p for p in projects if canonical_path(p.path) == key), None)
    if target is None:
        raise ProjectRegistryError(f"レジストリに登録されていません: {resolved}")
    target.org_id = org_id
    save_projects(projects)
    return target


def remove_project(path: str | Path) -> bool:
    """``path`` を管理対象から外す。除去したら True、居なければ False（no-op）。"""
    key = canonical_path(path)  # NFC/NFD 差でも同一フォルダなら消す（silent no-op を防ぐ・#1304）
    before = load_projects()
    after = [p for p in before if canonical_path(p.path) != key]
    if len(after) == len(before):
        return False
    from doggies.services.runlog_paths import remove_project_logs

    try:
        remove_project_logs(Path(path))
    except OSError as exc:
        raise ProjectRegistryError(f"実行ログを削除できないため登録を維持します（{exc}）") from exc
    save_projects(after)
    return True


def relink_project(old_path: str | Path, new_path: str | Path) -> RegisteredProject:
    """登録済み ``old_path`` のエントリを ``new_path`` へ付け替える（#1315）。

    フォルダのリネーム / 移動でレジストリが stale になったエントリの復旧手段。favorite /
    org_id は引き継ぎ、``name`` は旧フォルダ名のままだった場合のみ新フォルダ名へ追随する
    （``create --name`` 等のカスタム名は保持）。``new_path`` には ``add_project`` と同じ
    存在 + project マーカー検証をかけ、``new_path`` 側に既存エントリがあれば統合する。
    """
    resolved = Path(new_path).expanduser().resolve()
    if not resolved.exists():
        raise ProjectRegistryError(f"パスが存在しません: {resolved}")
    if not is_project_dir(resolved):
        raise ProjectRegistryError(
            f"project ではありません（{'/'.join(PROJECT_MARKERS)} のいずれも持ちません）: {resolved}"
        )
    old_key = canonical_path(old_path)
    new_key = canonical_path(resolved)
    projects = load_projects()
    target = next((p for p in projects if canonical_path(p.path) == old_key), None)
    if target is None:
        raise ProjectRegistryError(f"レジストリに登録されていません: {Path(old_path).expanduser()}")
    # リネーム後に add し直した等で new_path 側にもエントリがあれば 1 件に統合する
    dup = next((p for p in projects if canonical_path(p.path) == new_key and p is not target), None)
    if dup is not None:
        target.favorite = target.favorite or dup.favorite
        target.org_id = target.org_id or dup.org_id
        projects = [p for p in projects if p is not dup]
    if target.name == Path(target.path).name:
        target.name = resolved.name
    target.path = str(resolved)
    save_projects(projects)
    return target


def is_registered(path: str | Path) -> bool:
    """``path`` が正準キー（NFC 正規化）でレジストリに登録済みかを返す（#1304）。

    ``run_init`` 等の消費側が生文字列比較を各自持たず、registry の正準化判定を共有するための
    最小 public helper。NFC/NFD 差でも同一フォルダを登録済みと認識する。
    """
    key = canonical_path(path)
    return any(canonical_path(p.path) == key for p in load_projects())


def registered_org_id(path: str | Path) -> str | None:
    """``path`` が**そのフォルダ自身として**登録されていれば、その所属の id（空なら既定の所属）。無ければ ``None``。

    配下のフォルダからも引く :func:`org_id_for` と違い、登録された案件の根だけを受ける（名簿の取り込み先・#3621）。
    """
    key = canonical_path(path)
    entry = next((p for p in load_projects() if canonical_path(p.path) == key), None)
    return None if entry is None else effective_org_id(entry.org_id)


def org_id_for(start_dir: Path) -> str | None:
    """``start_dir`` が属するレジストリ済み project の org id を解決する（#1216）。

    ``start_dir`` 自身が登録 project ならそれ、そうでなければ ``start_dir`` を配下に持つ
    最も近い登録 project の org id を返す（プロジェクト直下の cwd から起動しても
    org を引けるようにする）。``org_id`` が空の project は既定の所属 :data:`DEFAULT_ORG_ID`
    を返す（#3147）。どの登録 project の配下でもなければ ``None``（confined 子はレジストリを
    読めないので、常にこちら）。
    """
    try:
        target_parts = PurePath(canonical_path(start_dir)).parts
    except OSError:
        return None
    best: RegisteredProject | None = None
    best_len = -1
    for entry in load_projects():
        try:
            entry_parts = PurePath(canonical_path(entry.path)).parts
        except OSError:
            continue
        # 正準キー（NFC 正規化）の PurePath 部品で「一致 or 祖先」を判定する（#1304）。
        # 生文字列プレフィックス比較ではパス境界を壊す（/a/bc を /a/b の子と誤判定する）ため、
        # parts の prefix 比較で境界を守る。
        if entry_parts == target_parts[: len(entry_parts)]:
            depth = len(entry_parts)
            if depth > best_len:
                best, best_len = entry, depth
    return effective_org_id(best.org_id) if best else None
