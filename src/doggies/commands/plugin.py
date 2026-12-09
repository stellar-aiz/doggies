"""``doggies plugin add / update / list / remove / schema / validate / scaffold``（#2311、設計の正本は #2310 §12）。

- **schema / validate / scaffold**（#3282・#3664）は plugin を作る人の口。``schema`` は同梱の schema を辿って
  宣言の仕様を出し、``validate`` は手元の checkout を add と同じ判定（``validated``。list と同じ 3 段）に
  かけるだけで、置き場に何も書かない。``scaffold`` は今の本体で ``validate`` を通る最小の plugin を手元に作る
  （作る物が既にあれば書かない。git は触らない）。
- **置き場**は ``~/.doggies/plugins/<name>/``（#2502）。clone した作業ツリーか、``--link`` のリンク（POSIX は symlink、
  Windows はジャンクション。#2999）か、依存パックの ``plugins/<name>/`` から写したフォルダ（``pack``。#59）。
- **上書きしない**。add は同名の entry が既にあれば何もしない。版を変えるのは update だけ。ただし ``pack`` の entry は
  git を持たないので update せず、新しい版のパックを入れ直すと入れ替わる（``install_from_pack``。clone と link は
  入れ替えない）。
- **plugin を import しない**。判定は discover / manifest の 2 phase（``services/plugin_store``）。

出力は ``--json`` なら stdout に 1 envelope（``{ts, level, stage, event, payload}``。``commands/project.py``
と同じ一度きりの静的結果）。``plugin_lifecycle`` の記録は stdout の契約に混ぜず、1 record = 1 行の
JSON として **stderr** に出す。desktop 経由なら applog に全量が残る（``desktop/src-tauri/src/applog.rs``）。
人間向けの表示では failed / skipped の記録だけを stderr に出す（表示の切り替え。直接 CLI 実行の
stderr は永続化されない。manifest の不備は置き場に残る状態なので ``doctor env`` が同じ判定を再現する）。
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.markup import escape
from rich.table import Table

from doggies import __version__, paths
from doggies.commands.jsonl_wire import write_utf8_line
from doggies.services import plugin_git, store_migration
from doggies.services.plugin_store import (
    assessed_entries,
    declared_name,
    MANIFEST_API_VERSION,
    MANIFEST_PATH,
    PACK_MARKER,
    PLUGIN_NAME_RE,
    STAGING_PREFIX,
    TRUST_MODEL,
    PluginEntry,
    PluginError,
    entry_kind,
    entry_lifecycle,
    envelope,
    inspect_entry,
    iter_entry_paths,
    lifecycle_record,
    plugins_root,
    listing,
    suggestion_summary,
    read_origin_url,
    redact_credentials,
    read_pack_marker,
    read_revision,
    schema_path,
)

console = Console(highlight=False)

_GITHUB_SHORTHAND = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_SCP_LIKE = re.compile(r"^(?:[^@/:]+@)?[^/:]{2,}:(?!//)")


# ---------------------------------------------------------------------------
# 出力
# ---------------------------------------------------------------------------


def emit_lifecycle(records: list[dict[str, Any]], *, json_output: bool) -> None:
    """既存 plugin_lifecycle を stderr へ出す。表示のみ失敗・skipに絞れる。"""
    for record in records:
        if json_output or record["payload"]["outcome"] in ("failed", "skipped"):
            write_utf8_line(sys.stderr, json.dumps(record, ensure_ascii=False))


def _envelope(event: str, payload: dict[str, Any], *, level: str = "info") -> str:
    return json.dumps(envelope(event, payload, level=level), ensure_ascii=False)


def _emit(event: str, payload: dict[str, Any], *, json_output: bool, human: str | None = None) -> None:
    if json_output:
        write_utf8_line(sys.stdout, _envelope(event, payload))
    elif human is not None:
        console.print(human)


def _fail(exc: PluginError, *, json_output: bool, phase: str, name: str | None, requested: Any = None) -> int:
    # git の stderr・メッセージに取得元の URL が入りうる（token を埋めた URL でも出さない。#2511）。
    exc.message, exc.stderr = redact_credentials(exc.message) or "", redact_credentials(exc.stderr) or ""
    emit_lifecycle(
        [
            lifecycle_record(
                phase,
                "failed",
                detail_code=exc.detail_code,
                name=name,
                requested=requested,
                exception=exc,
                errors=exc.errors,
                stderr=exc.stderr,
            )
        ],
        json_output=json_output,
    )
    return report_error(exc, json_output=json_output)


def report_error(exc: PluginError, *, json_output: bool) -> int:
    """失敗を stdout の ``error`` envelope か人間向けの表示で出す（exit 1）。``connector`` も使う（#2495）。"""
    payload = {"message": exc.message, "detail_code": exc.detail_code, "errors": exc.errors, "stderr": exc.stderr}
    if json_output:
        write_utf8_line(sys.stdout, _envelope("error", payload, level="error"))
        return 1
    console.print(f"[red]{escape(exc.message)}[/]（{exc.detail_code}）")
    for error in exc.errors:
        console.print(f"  {escape(error['key'])}: {escape(error['message'])}")
    if exc.stderr:
        console.print(f"[dim]{escape(exc.stderr)}[/]")
    return 1


# ---------------------------------------------------------------------------
# add
# ---------------------------------------------------------------------------


def _ref_search_start(spec: str) -> int:
    """``@ref`` の ``@`` を探し始める位置。URL の userinfo（``user@host``）と scp 形式の ``git@`` を避ける。"""
    if "://" in spec:
        after_scheme = spec.index("://") + 3
        slash = spec.find("/", after_scheme)
        return slash if slash >= 0 else len(spec)
    match = _SCP_LIKE.match(spec)
    return match.end() if match else 0


def parse_repo_spec(spec: str) -> tuple[str, str | None]:
    """``<repo>[@ref]`` を ``(取得元, ref)`` に分ける。

    ``owner/repo`` と ``<host>/<owner>/<repo>`` は正規の形 ``<host>/<owner>/<repo>``（``owner/repo`` の host は
    github.com）にする。``plugin_git.clone`` がこれを ssh → https の順に試す（#2561）。明示した URL
    （``https://`` ``ssh://`` ``git@host:``）はそのまま、手元に在るパスは絶対パスにする。
    """
    base, ref = spec, None
    at = spec.rfind("@")
    if at > 0 and at >= _ref_search_start(spec):
        base, ref = spec[:at], spec[at + 1 :]
        if not ref:
            raise PluginError("invalid_repo_spec", f"@ の後に ref がありません: {spec}")
    local = Path(base).expanduser()
    if local.exists():
        return str(local.resolve()), ref
    if _GITHUB_SHORTHAND.match(base):
        return f"github.com/{base.removesuffix('.git')}", ref
    if (hosted := plugin_git.canonical_hosted(base)) is not None:
        return hosted, ref
    return base, ref


def _occupied(path: Path) -> bool:
    """置き場の名前が使われているか（先の消えたリンクも「使われている」）。"""
    return paths.is_link(path) or path.exists()


def _how_to_change(entry: PluginEntry) -> str:
    """同名の entry が既にあるとき、版を変える方法の案内。依存パックから入れた物は update できない（#59）。"""
    if entry.kind == "pack":
        return (
            f"{entry.name} は依存パック（{(entry.pack or {}).get('path') or '-'}）から入れた plugin です。"
            "版を変えるときは新しい版のパックを `doggies deps ensure --pack <フォルダ>`"
            "（desktop の「ファイルから入れる」）で"
            f"入れ直すか、doggies plugin remove {entry.name} の後に追加し直します"
        )
    return f"版を変えるときは doggies plugin update {entry.name} を使います"


def _already(entry: PluginEntry, *, json_output: bool, requested: Any) -> int:
    emit_lifecycle(
        [
            lifecycle_record(
                "discover",
                "skipped",
                detail_code="already_installed",
                entry=entry,
                requested=requested,
                selected=entry.revision,
            )
        ],
        json_output=json_output,
    )
    _emit(
        "plugin_added",
        {
            "outcome": "already_installed",
            "plugin": entry.to_dict(),
            "trust_model": TRUST_MODEL,
            "hint": _how_to_change(entry),
        },
        json_output=json_output,
        human=(
            f"[yellow]{escape(entry.name)} はすでに導入されています（{entry.path}）。何も変更していません。"
            f"{escape(_how_to_change(entry))}[/]"
        ),
    )
    return 0


def validated(checkout: Path) -> PluginEntry:
    """配置前の checkout を、配置先の名前で 1 回だけ判定する。不備なら配置させない。

    ``plugin list`` と同じ discover → manifest → dependency の 3 段（``plugin_loader.STATIC_PHASES``）で見る。add と
    validate はここを通るので、ここを通った plugin は list でも installed になる（#3282）。
    """
    from doggies.services.plugin_loader import assess

    entry = inspect_entry(checkout, name=declared_name(checkout, MANIFEST_PATH, PLUGIN_NAME_RE))
    assess([entry])
    if entry.status != "installed":
        message = (
            f"{checkout} はこの doggies（{__version__}）では読み込めません"
            if entry.phase == "dependency"
            else f"{checkout} の宣言（{MANIFEST_PATH}）に不備があります"
        )
        raise PluginError(entry.detail_code or "manifest_invalid", message, errors=entry.errors, phase=entry.phase)
    return entry


def _failed_phase(exc: PluginError) -> str:
    """失敗の記録に載せる phase。判定で止まったならその phase、判定の外なら errors の有無で分ける。"""
    return exc.phase or ("manifest" if exc.errors else "discover")


def _report_success(
    entry: PluginEntry, *, json_output: bool, requested: Any, event: str, payload: dict[str, Any], human: Any
) -> int:
    """導入・更新の成功を記録して出す。``human`` は entry から表示文を作る callable。"""
    records = entry_lifecycle(entry, requested=requested, selected=entry.revision)
    emit_lifecycle(records, json_output=json_output)
    _emit(event, {**payload, "plugin": entry.to_dict()}, json_output=json_output, human=human(entry))
    return 0


def _finish_add(entry: PluginEntry, *, json_output: bool, requested: Any, outcome: str) -> int:
    return _report_success(
        entry,
        json_output=json_output,
        requested=requested,
        event="plugin_added",
        payload={"outcome": outcome, "trust_model": TRUST_MODEL},
        human=lambda e: (
            f"[green]{escape(e.name)} {escape(e.version or '')} を導入しました[/]"
            f"（{e.path} @ {(e.revision or '-')[:12]}）"
        ),
    )


def _make_link(target: Path, dest: Path) -> str:
    """``dest`` に ``target`` へのリンクを作り、その種類を返す（#2999 意思決定 D1）。

    Windows は常にジャンクション（権限が要らない。symlink は管理者権限か開発者モードが要る）、POSIX は symlink。
    作った後に、リンクとして判定でき、先をたどれることを確かめる。たどれなければリンクだけを外して失敗にする。
    """
    link_type, label = ("junction", "ジャンクション") if sys.platform == "win32" else ("symlink", "symlink ")
    try:
        if sys.platform == "win32":
            import _winapi

            _winapi.CreateJunction(str(target), str(dest))
        else:
            os.symlink(target, dest, target_is_directory=True)
    except OSError as exc:
        raise PluginError(f"{link_type}_failed", f"{label}を作れません（{dest} → {target}）: {exc}") from exc
    if not (paths.is_link(dest) and dest.is_dir()):
        if paths.is_link(dest):
            dest.unlink()
        raise PluginError(f"{link_type}_failed", f"作った{label}の先をたどれません（{dest} → {target}）")
    return link_type


def _local_checkout(path: str) -> Path:
    """手元の checkout の絶対パス（``add --link`` と ``validate`` が同じ規則で解決する）。"""
    target = Path(path).expanduser().resolve()
    if not target.is_dir():
        raise PluginError("not_a_directory", f"{target} はディレクトリではありません")
    return target


def _add_link(link: str, *, json_output: bool) -> int:
    target = _local_checkout(link)
    entry = validated(target)
    root = plugins_root()
    dest = root / entry.name
    if _occupied(dest):
        return _already(inspect_entry(dest), json_output=json_output, requested=str(target))
    root.mkdir(parents=True, exist_ok=True)
    link_type = _make_link(target, dest)
    # 判定済みの entry を、置き場のリンクとしての姿に直す（link 先を辿って判定し直さない）。
    entry.path, entry.kind, entry.link_target, entry.source = dest, "link", str(target), str(target)
    entry.link_type = link_type
    return _finish_add(entry, json_output=json_output, requested=str(target), outcome="linked")


def _add_clone(spec: str, *, json_output: bool) -> int:
    url, ref = parse_repo_spec(spec)
    requested: dict[str, Any] = {"repo": redact_credentials(url), "ref": ref}
    root = plugins_root()
    # clone の前に: 同じ取得元の clone が既にあれば何もしない（2 回目の add は回線も使わない）。
    for path in iter_entry_paths(root):
        if not paths.is_link(path) and plugin_git.same_source(read_origin_url(path), url):
            return _already(inspect_entry(path), json_output=json_output, requested=requested)
    root.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=STAGING_PREFIX, dir=root))
    try:
        if (fetch := plugin_git.clone(url, staging)) is not None:
            requested["fetch"] = fetch
        sha = plugin_git.resolve_commit(staging, ref)
        plugin_git.checkout_detached(staging, sha)
        entry = validated(staging)
        dest = root / entry.name
        if _occupied(dest):
            return _already(inspect_entry(dest), json_output=json_output, requested=requested)
        os.rename(staging, dest)
        entry.path = dest
    finally:
        if staging.exists():
            plugin_git.remove_checkout(staging)
    return _finish_add(entry, json_output=json_output, requested=requested, outcome="installed")


def run_add(repo: str | None, *, link: str | None, json_output: bool) -> int:
    requested = link if link is not None else redact_credentials(repo)
    if not json_output:
        console.print(f"[yellow]{TRUST_MODEL}[/]")
    try:
        if (repo is None) == (link is None):
            raise PluginError("invalid_arguments", "<repo> か --link <path> のどちらか 1 つを指定してください")
        if link is not None:
            return _add_link(link, json_output=json_output)
        return _add_clone(repo or "", json_output=json_output)
    except PluginError as exc:
        return _fail(exc, json_output=json_output, phase=_failed_phase(exc), name=None, requested=requested)


# ---------------------------------------------------------------------------
# update
# ---------------------------------------------------------------------------


def _split_name_ref(name: str, ref: str | None) -> tuple[str, str | None]:
    if ref is not None:
        ref = ref.removeprefix("@") or None
    if "@" in name:
        name, _, inline = name.partition("@")
        ref = ref or inline or None
    return name, ref


def _installed_entry(name: str) -> PluginEntry:
    if not PLUGIN_NAME_RE.match(name):
        raise PluginError("invalid_name", f"plugin 名として使えません: {name!r}")
    if store_migration.pending_body(name):
        raise PluginError(
            "migration_pending",
            f"{name} の本体がまだ旧置き場にあり、新しい置き場へ移せていません（#2502）。"
            "`doggies doctor env` の「置き場の移行」で理由を確かめてください",
        )
    path = plugins_root() / name
    if not _occupied(path):
        raise PluginError("not_installed", f"{name} は導入されていません（{path}）")
    return inspect_entry(path)


def run_update(name: str, ref: str | None, *, json_output: bool) -> int:
    name, ref = _split_name_ref(name, ref)
    try:
        entry = _installed_entry(name)
        if entry.kind == "link":
            raise PluginError(
                "linked_plugin",
                f"{name} は --link で登録した手元の checkout です。update せず、その checkout を直接操作してください",
            )
        if entry.kind == "pack":
            raise PluginError(
                "pack_plugin",
                f"{name} は依存パック（{(entry.pack or {}).get('path') or '-'}）から入れた plugin です。update せず、"
                "新しい版のパックを `doggies deps ensure --pack <フォルダ>`（desktop の「ファイルから入れる」）で"
                "入れ直してください",
            )
        previous = read_revision(entry.path)
        plugin_git.fetch(entry.path)
        sha = plugin_git.resolve_commit(entry.path, ref)
        if sha == previous:
            emit_lifecycle(
                [
                    lifecycle_record(
                        "discover",
                        "skipped",
                        detail_code="already_at_revision",
                        entry=entry,
                        requested=ref,
                        selected=sha,
                    )
                ],
                json_output=json_output,
            )
            _emit(
                "plugin_updated",
                {"outcome": "already_at_revision", "previous_revision": previous, "plugin": entry.to_dict()},
                json_output=json_output,
                human=f"[yellow]{name} はすでに {sha[:12]} です。何も変更していません[/]",
            )
            return 0
        plugin_git.checkout_detached(entry.path, sha)
        updated = inspect_entry(entry.path)
        if updated.status != "installed":
            if previous is not None:
                plugin_git.checkout_detached(entry.path, previous)
            raise PluginError(
                updated.detail_code or "manifest_invalid",
                f"{sha[:12]} の宣言（{MANIFEST_PATH}）に不備があるため、{(previous or '-')[:12]} に戻しました",
                errors=updated.errors,
            )
    except PluginError as exc:
        return _fail(exc, json_output=json_output, phase=_failed_phase(exc), name=name, requested=ref)
    return _report_success(
        updated,
        json_output=json_output,
        requested=ref,
        event="plugin_updated",
        payload={"outcome": "updated", "previous_revision": previous},
        human=lambda e: f"[green]{name} を {(previous or '-')[:12]} → {(e.revision or '-')[:12]} に更新しました[/]",
    )


# ---------------------------------------------------------------------------
# 依存パック（#59）
# ---------------------------------------------------------------------------

#: 依存パックの中で plugin を置くサブフォルダ。``<パック>/plugins/<name>/`` に、plugin の root をそのまま置く。
PACK_PLUGINS_DIR = "plugins"

_COPY_CHUNK = 1024 * 1024


def pack_plugin_dirs(pack: Path) -> tuple[list[Path], list[str]]:
    """依存パックの ``plugins/`` の直下の ``(候補, 飛ばした物の名前)``。``plugins/`` が無ければどちらも ``[]``。

    候補はディレクトリとリンクだけ（リンクは :func:`install_from_pack` が断る）。``.`` で始まる物と、ファイル
    （``desktop.ini`` や README など、OS や配布者が置く物）は plugin ではないので飛ばす。飛ばした名前は呼び手が
    RunLog に残す（憲章 5）。``plugins/`` を読めなければ ``OSError``。
    """
    base = pack / PACK_PLUGINS_DIR
    if not base.is_dir():
        return [], []
    found: list[Path] = []
    skipped: list[str] = []
    for path in sorted(base.iterdir(), key=lambda p: p.name):
        if not path.name.startswith(".") and (paths.is_link(path) or path.is_dir()):
            found.append(path)
        else:
            skipped.append(path.name)
    return found, skipped


def pack_plugin_version(src: Path) -> str | None:
    """パックの plugin の宣言の ``version``（判定前の表示用。読めなければ ``None``）。"""
    try:
        version = json.loads((src / MANIFEST_PATH).read_text(encoding="utf-8")).get("version")
    except (OSError, ValueError, AttributeError):
        return None
    return version if isinstance(version, str) else None


def _pack_files(src: Path) -> list[Path]:
    """``src`` の下のファイル（相対パスの昇順）。リンクが 1 つでもあれば写さない（檻の外を指しうる。憲章 1）。

    読めないフォルダも断る（``os.walk`` は既定で黙って飛ばすので、一部が欠けた写しが成功になる）。
    直下の ``.git`` は写さない（plugin の中身ではなく、写すと置き場の種類が ``clone`` になる。
    ``plugin_store.entry_kind``）。``scripts/build_deps_pack.py`` が作るパックには元から無い。
    """

    def unreadable(exc: OSError) -> None:
        where = Path(exc.filename) if exc.filename else src
        raise PluginError(
            "pack_copy_failed",
            f"依存パックの plugin のフォルダを読めないため写しません: {where}（{exc.strerror or exc}）",
            errors=[{"key": where.relative_to(src).as_posix(), "message": f"{type(exc).__name__}: {exc}"}],
        ) from exc

    found: list[Path] = []
    for current, dirs, files in os.walk(src, onerror=unreadable):
        here = Path(current)
        if here == src:
            dirs[:] = [name for name in dirs if name != ".git"]
            files = [name for name in files if name != ".git"]  # worktree の .git はファイル
        for name in [*dirs, *files]:
            if paths.is_link(here / name):
                raise PluginError(
                    "pack_contains_link",
                    f"依存パックの plugin にリンクがあるため写しません: {here / name}",
                    errors=[{"key": (here / name).relative_to(src).as_posix(), "message": "リンク"}],
                )
        found.extend((here / name).relative_to(src) for name in files)
    return sorted((f for f in found if f.as_posix() != PACK_MARKER), key=lambda f: f.as_posix())


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as reader:
        while chunk := reader.read(_COPY_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _linked_below(dest: Path, rel: Path) -> bool:
    """``dest / rel`` か、そこまでの途中のフォルダがリンクか（``dest`` 自身は呼び手が見る）。

    末端だけを見ると、途中のフォルダを外へのリンクに替えた置き場を辿って「同じ」と判定してしまう。
    """
    return any(paths.is_link(dest / part) for part in [rel, *rel.parents][:-1])


def pack_plugin_ready(src: Path) -> bool:
    """置き場に、このパックの plugin と同じ中身の ``pack`` の entry が既にあるか（写し直さない。冪等）。

    目印の記録だけでなく、置き場の実ファイルもパックと照合する。パックのファイルが置き場で消えた・書き換わった
    ときは「同じ」と見なさず、呼び手に入れ替えさせる（目印だけを信じると、入れ直しても壊れた置き場が直らない）。
    入れた後に置き場へ増えただけのファイル（道具が書く ``__pycache__`` など）は見ない。増えただけで入れ替えると、
    同じパックの入れ直しのたびに rename が走り、ファイルを開いたままの Windows では失敗しうる。

    中身が同じでも :func:`install_from_pack` が断る物（``src`` がリンク・``validated`` を通らない・名前が宣言と違う・
    置き場が ``pack`` でない）は ``False`` にして、``fetch`` の断りに届かせる（``unchanged`` の成功にしない）。
    """
    if paths.is_link(src) or not src.is_dir():
        return False
    dest = plugins_root() / src.name
    marker = read_pack_marker(dest) if entry_kind(dest) == "pack" else None
    if marker is None:
        return False
    try:
        if validated(src).name != src.name:
            return False
    except (OSError, PluginError):
        return False
    try:
        current = {f.as_posix(): _digest(src / f) for f in _pack_files(src)}
        if any(_linked_below(dest, Path(key)) for key in current):
            return False
        placed = {key: _digest(dest / key) for key in current}
    except (OSError, PluginError):
        return False
    return marker.get("files") == current == placed


def _copy_tree(src: Path, dest: Path, files: list[Path]) -> dict[str, str]:
    """``files`` を ``dest`` へ写し、写した中身の SHA256 を返す。"""
    copied: dict[str, str] = {}
    for rel in files:
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        with open(src / rel, "rb") as reader, open(target, "wb") as writer:
            while chunk := reader.read(_COPY_CHUNK):
                digest.update(chunk)
                writer.write(chunk)
        shutil.copymode(src / rel, target)
        copied[rel.as_posix()] = digest.hexdigest()
    return copied


def _swap(staging: Path, dest: Path, root: Path) -> None:
    """``staging`` を ``dest`` に据える。``dest`` があれば退避してから入れ替え、失敗したら元に戻す。

    置き場に半端なフォルダが現れないよう、入れ替えは rename だけで行う（退避先も置き場の ``.`` で始まる一時 dir。
    discover は見ない）。据え付けも戻しも失敗したら、退避した前の版を消さずに残し、その場所を
    ``pack_restore_failed`` で伝える（利用者の手元に残る前の版はそこだけになる）。
    """
    if not dest.exists():
        os.rename(staging, dest)
        return
    holder = Path(tempfile.mkdtemp(prefix=STAGING_PREFIX, dir=root))
    old = holder / dest.name
    keep_holder = False
    try:
        os.rename(dest, old)
        try:
            os.rename(staging, dest)
        except OSError as exc:
            try:
                os.rename(old, dest)
            except OSError as restore_exc:
                keep_holder = True
                raise PluginError(
                    "pack_restore_failed",
                    f"{dest.name} を置き場へ入れ替えられず、前の版も戻せませんでした。前の版は {old} に残して"
                    f"あります（{dest} へ名前を変えると戻ります）: {exc} / {restore_exc}",
                    errors=[{"key": "previous", "message": str(old)}],
                ) from exc
            raise
    finally:
        if not keep_holder:
            with contextlib.suppress(OSError):
                plugin_git.remove_checkout(holder)


def install_from_pack(src: Path, pack: Path) -> tuple[PluginEntry, PluginEntry | None]:
    """:func:`_install_from_pack` を呼び、素通しになる ``OSError`` も ``PluginError`` にする。

    宣言を読めない（権限が無い）など、判定の途中の OS エラーは ``services/plugin_store`` が包まない。呼び手
    （``commands/deps/pack.py``）は ``PluginError`` だけを結果として RunLog に残すので、ここで ``pack_copy_failed``
    に揃える（「断るときは ``PluginError``」）。
    """
    try:
        return _install_from_pack(src, pack)
    except OSError as exc:
        raise PluginError(
            "pack_copy_failed", f"依存パックの plugin を読めないか、置き場へ書けません: {type(exc).__name__}: {exc}"
        ) from exc


def _install_from_pack(src: Path, pack: Path) -> tuple[PluginEntry, PluginEntry | None]:
    """依存パックの ``plugins/<name>/``（``src``）を判定し、置き場 ``~/.doggies/plugins/<name>/`` へ写す（#59）。

    ``(入れた entry, 入れ替えた前の entry か None)`` を返す。断るときは ``PluginError``（置き場は変えない。
    ``pack_restore_failed`` だけは例外で、前の版が置き場の一時 dir に退避されたまま残る。:func:`_swap`）。
    置き場の用意・写し・目印の書き込みの OS エラーも ``PluginError``（``pack_copy_failed``）にする。

    1. ``src`` を add と同じ判定（``validated``）にかける。不備なら何も書かない。フォルダの名前は宣言の ``name``
       と同じでなければならない（``pack_name_mismatch``）。
    2. 同じ名前の clone と link は上書きしない（``not_pack_plugin``）。同じ名前の ``pack`` は入れ替える。
    3. 置き場の一時 dir へ写して目印（``PACK_MARKER``）を置き、写した物を判定し直してから入れ替える。途中で
       失敗しても前の版が残る。
    """
    if paths.is_link(src) or not src.is_dir():
        raise PluginError("not_a_directory", f"依存パックの plugin がディレクトリではありません: {src}")
    entry = validated(src)
    if entry.name != src.name:
        raise PluginError(
            "pack_name_mismatch",
            f"依存パックのフォルダの名前 {src.name!r} が宣言の name {entry.name!r} と違います",
            errors=[{"key": "name", "message": f"plugins/{entry.name}/ に置いてください"}],
            phase="manifest",
        )
    name = entry.name
    if store_migration.pending_body(name):
        raise PluginError("migration_pending", f"{name} の本体がまだ旧置き場にあります（#2502）")
    root = plugins_root()
    dest = root / name
    previous = inspect_entry(dest) if _occupied(dest) else None
    if previous is not None and previous.kind != "pack":
        raise PluginError(
            "not_pack_plugin",
            f"{name} は {previous.kind} で入っているため、依存パックの版で上書きしません（{dest}）。"
            f"パックの版に替えるときは doggies plugin remove {name} の後に入れ直してください",
        )
    files = _pack_files(src)
    try:
        root.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=STAGING_PREFIX, dir=root))
    except OSError as exc:
        raise PluginError("pack_copy_failed", f"置き場（{root}）に一時フォルダを作れません: {exc}") from exc
    try:
        try:
            copied = _copy_tree(src, staging, files)
            marker = {
                "v": 1,
                "pack": str(pack),
                "source": str(src),
                "installed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "files": copied,
            }
            (staging / PACK_MARKER).write_text(json.dumps(marker, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as exc:
            raise PluginError("pack_copy_failed", f"依存パックの plugin を写せません: {exc}") from exc
        placed = inspect_entry(staging, name=name)
        if placed.status != "installed":
            raise PluginError(
                placed.detail_code or "manifest_invalid",
                f"写した {name} の宣言に不備があります",
                errors=placed.errors,
                phase=placed.phase,
            )
        try:
            _swap(staging, dest, root)
        except OSError as exc:
            # 前の版が無い新規の導入でもここへ来る。「前の版を残した」と言うのは、前の版があったときだけ。
            kept = "（前の版を残しました）" if previous is not None else ""
            raise PluginError("pack_swap_failed", f"{name} を置き場へ入れ替えられません{kept}: {exc}") from exc
    finally:
        if staging.exists():
            with contextlib.suppress(OSError):
                plugin_git.remove_checkout(staging)
    return inspect_entry(dest), previous


# ---------------------------------------------------------------------------
# remove
# ---------------------------------------------------------------------------


def run_remove(name: str, *, json_output: bool, purge: bool = False) -> int:
    """置き場の登録を消す。``purge`` なら、その plugin のために doggies が作った写しも消す（#2381）。

    ``purge`` のときは登録が既に無くても（``--purge`` 無しの ``remove`` の後）、写しが残っていれば写しだけを消す。
    """
    from doggies.services import plugin_skills

    entry: PluginEntry | None = None
    try:
        entry = _installed_entry(name)
    except PluginError as exc:
        leftover = purge and exc.detail_code == "not_installed" and bool(plugin_skills.managed_dirs(name))
        if not leftover:
            return _fail(exc, json_output=json_output, phase="discover", name=name)
    if entry is not None:
        # link は先を辿らずリンクだけを外す（ジャンクションも。リンクかを先に見る。#2999）。
        if paths.is_link(entry.path) or not entry.path.is_dir():
            entry.path.unlink()
        else:
            plugin_git.remove_checkout(entry.path)
    managed = plugin_skills.purge(name) if purge else None
    payload: dict[str, Any] = {
        "name": name,
        "kind": entry.kind if entry else None,
        "path": str(entry.path) if entry else None,
        "link_target": entry.link_target if entry else None,
        "registered": entry is not None,
        "purge": purge,
    }
    if managed is not None:
        payload["managed"] = managed
    _emit("plugin_removed", payload, json_output=json_output, human=_removed_message(name, entry, managed))
    return 1 if managed is not None and managed["outcome"] == "failed" else 0


def _removed_message(name: str, entry: PluginEntry | None, managed: dict[str, Any] | None) -> str:
    parts = []
    if entry is not None:
        parts.append(
            f"[green]{entry.name} を削除しました[/]（{entry.path}"
            + (f"。link 先 {entry.link_target} は残しています）" if entry.kind == "link" else "）")
        )
    if managed is not None:
        if managed["outcome"] == "purged":
            parts.append(f"[green]{name} の写しを消しました[/]（{managed['path']}）")
        elif managed["outcome"] == "absent":
            parts.append(f"{name} の写しはありませんでした（{managed['path']}）")
        else:
            parts.append(f"[red]{name} の写しを消せませんでした[/]（{managed['path']}: {managed.get('message')}）")
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# list
# ---------------------------------------------------------------------------


def run_list(*, json_output: bool) -> int:
    """plugin の状態とおすすめ操作を静的判定して出す。"""
    from doggies.services.plugin_loader import STATIC_PHASES

    root = plugins_root()
    entries = assessed_entries(root)
    records = [r for entry in entries for r in entry_lifecycle(entry)]
    emit_lifecycle(records, json_output=json_output)
    payload = listing(root, entries, checked_phases=STATIC_PHASES)
    if json_output:
        write_utf8_line(sys.stdout, _envelope("plugins_listed", payload))
        return 0
    if not entries:
        console.print(f"[dim]plugin は導入されていません（{root}）[/]")
        return 0
    table = Table(box=None, pad_edge=False)
    for column in ("name", "状態", "おすすめ操作", "version", "revision", "理由"):
        table.add_column(column, overflow="fold")
    for entry, item in zip(entries, payload["plugins"], strict=True):
        if entry.status == "installed":
            state, reason = "[green]installed[/]", ""
        else:
            state = f"[red]{escape(entry.detail_code or '')}[/]（{entry.phase}）"
            reason = "\n".join(f"{e['key']}: {e['message']}" for e in entry.errors)
        table.add_row(
            escape(entry.name),
            state,
            escape(suggestion_summary(item["suggestions"]) or "-"),
            entry.version or "-",
            (entry.revision or "-")[:12],
            escape(reason),
        )
    console.print(table)
    return 0


# ---------------------------------------------------------------------------
# schema（#3282）
# ---------------------------------------------------------------------------

_DEFS_PREFIX = "#/$defs/"

#: ``$ref`` と同じ階層に書かれたとき、参照先の値と重ねて両方を出すキー。
_STACKED_KEYS = ("description", "pattern")


def _resolved(
    node: dict[str, Any], defs: dict[str, Any], stack: frozenset[str]
) -> tuple[dict[str, Any], frozenset[str]]:
    """同じ schema の中の ``$ref``（``#/$defs/<name>``）を引き、同じ階層のキーを上に重ねる。

    ``family.skills`` の ``description`` や ``tool.run`` の ``pattern`` は ``$ref`` と並んで書かれているので、
    重ねないと消える。辿っている途中の参照は二度辿らない（循環しても止まる）。
    """
    ref = node.get("$ref")
    if not (isinstance(ref, str) and ref.startswith(_DEFS_PREFIX)):
        return node, stack
    name = ref.removeprefix(_DEFS_PREFIX)
    siblings = {k: v for k, v in node.items() if k != "$ref"}
    if name in stack or not isinstance(defs.get(name), dict):
        return siblings, stack
    base, stack = _resolved(defs[name], defs, stack | {name})
    merged = {**base, **siblings}
    # 説明と pattern は両方が効く（JSON Schema では $ref と並んだ pattern も満たす必要がある）ので、どちらも残す。
    for key in _STACKED_KEYS:
        values = [v for v in (*_listed(siblings.get(key)), *_listed(base.get(key))) if v is not None]
        if values:
            merged[key] = list(dict.fromkeys(values))
    return merged, stack


def _listed(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [value]


def _type_label(node: dict[str, Any]) -> str:
    if "const" in node:
        return f"const {json.dumps(node['const'], ensure_ascii=False)}"
    if "enum" in node:
        return " | ".join(json.dumps(v, ensure_ascii=False) for v in node["enum"])
    kind = node.get("type")
    return " | ".join(kind) if isinstance(kind, list) else str(kind or "")


def _schema_rows(
    node: dict[str, Any],
    defs: dict[str, Any],
    *,
    path: str = "",
    required: bool = False,
    stack: frozenset[str] = frozenset(),
) -> list[dict[str, Any]]:
    """schema を辿り、キーごとに ``{path, required, type, patterns, key_pattern, conditional, descriptions}`` を返す。

    説明の文章は schema の ``description`` だけを使い、ここでは足さない（正本は schema 1 つ。#3282 AC-3）。
    配列の要素は ``<path>[]``、名前を自由に付ける object（``additionalProperties`` が schema）は ``<path>.<name>``。
    """
    node, stack = _resolved(node, defs, stack)
    rows: list[dict[str, Any]] = []
    if path:
        rows.append(
            {
                "path": path,
                "required": required,
                "type": _type_label(node),
                "patterns": [p for p in _listed(node.get("pattern")) if p is not None],
                "key_pattern": (node.get("propertyNames") or {}).get("pattern"),
                "conditional": any(k in node for k in ("allOf", "anyOf", "oneOf", "if")),
                "descriptions": [d for d in _listed(node.get("description")) if d is not None],
            }
        )
    must = set(node.get("required") or [])
    for key, child in (node.get("properties") or {}).items():
        rows += _schema_rows(child, defs, path=f"{path}.{key}" if path else key, required=key in must, stack=stack)
    if isinstance(items := node.get("items"), dict):
        rows += _schema_rows(items, defs, path=f"{path}[]", stack=stack)
    if isinstance(extra := node.get("additionalProperties"), dict):
        rows += _schema_rows(extra, defs, path=f"{path}.<name>", stack=stack)
    return rows


def _core_dir() -> str | None:
    """この doggies が読んでいる ``core/`` の絶対パス（#3704）。配布物に ``core/`` が無ければ ``None``。

    clone から動かせば clone の ``core/``、配布ビルドなら同梱の写し（``sys._MEIPASS`` 直下）。repo のルートは
    返さない（配布ビルドではルートが repo ではないため）。
    """
    from doggies.assets import CORE_DIR  # yaml を引き込むので遅らせる

    return str(CORE_DIR) if CORE_DIR.is_dir() else None


def _schema_lines(schema: dict[str, Any], core_dir: str | None) -> list[str]:
    lines = [
        f"doggies {__version__} が読む plugin の宣言",
        f"core: {core_dir or '（この doggies には core/ がありません）'}",
        f"置き場: {MANIFEST_PATH}（plugin root からの相対パス）",
        f"plugin_api: {MANIFEST_API_VERSION}",
    ]
    if schema.get("description"):
        lines.append(str(schema["description"]))
    lines += ["", "キー（* は必須。[] は配列の要素、<name> は自由に付ける名前）:"]
    for row in _schema_rows(schema, schema.get("$defs") or {}):
        head = f"{row['path']}{' *' if row['required'] else ''}"
        detail = [part for part in (row["type"], *(f"pattern {p}" for p in row["patterns"])) if part]
        if row["key_pattern"]:
            detail.append(f"名前の pattern {row['key_pattern']}")
        lines.append(f"- {head}" + (f"  ({', '.join(detail)})" if detail else ""))
        lines += [f"    {description}" for description in row["descriptions"]]
        if row["conditional"]:
            lines.append("    条件つきの制約があります（--json の schema を見てください）")
    return lines


def run_schema(*, json_output: bool) -> int:
    """この本体が受け付ける宣言の仕様を、同梱の schema から出す（#3282）。"""
    schema = json.loads(schema_path().read_text(encoding="utf-8"))
    payload = {
        "doggies_version": __version__,
        "plugin_api": MANIFEST_API_VERSION,
        "manifest_path": MANIFEST_PATH,
        "core_dir": _core_dir(),
        "schema": schema,
    }
    if json_output:
        write_utf8_line(sys.stdout, _envelope("plugin_schema", payload))
        return 0
    for line in _schema_lines(schema, payload["core_dir"]):
        console.print(escape(line), soft_wrap=True)
    return 0


# ---------------------------------------------------------------------------
# validate（#3282）
# ---------------------------------------------------------------------------


def _validated_lines(entry: PluginEntry, families: list[dict[str, Any]]) -> list[str]:
    lines = [f"{entry.name} {entry.version or ''} の宣言は plugin add を通ります（{entry.path}）"]
    for family in families:
        lines.append(f"family {family['title']}（{family['name']}）")
        for card in family["cards"]:
            hint = f" — {card['hint']}" if card["hint"] else ""
            lines.append(f"  カード: {card['title']}{hint}  → {card['prompt']}")
        lines.append(f"  配送する skill: {', '.join(family['delivered']) or '-'}")
        for refused in family["refused"]:
            lines.append(f"  写さない skill: {refused['leaf']}（{refused['reason']}）")
    return lines


def run_validate(path: str, *, json_output: bool) -> int:
    """手元の checkout を、導入せずに ``plugin add`` と同じ判定にかける（#3282）。置き場には何も書かない。"""
    try:
        target = _local_checkout(path)
        entry = validated(target)
    except PluginError as exc:
        return _fail(exc, json_output=json_output, phase=_failed_phase(exc), name=None, requested=path)
    from doggies.services.plugin_loader import STATIC_PHASES

    emit_lifecycle(entry_lifecycle(entry, requested=str(target), selected=entry.revision), json_output=json_output)
    families = entry.families()
    if json_output:
        payload = {
            "outcome": "valid",
            "path": str(target),
            "checked_phases": list(STATIC_PHASES),
            "plugin": entry.to_dict(),
            "families": families,
        }
        write_utf8_line(sys.stdout, _envelope("plugin_validated", payload))
        return 0
    for line in _validated_lines(entry, families):
        console.print(escape(line), soft_wrap=True)
    return 0


# ---------------------------------------------------------------------------
# scaffold（#3664）
# ---------------------------------------------------------------------------

#: 雛形の skill の葉。中身は作る人が書き換える前提の最小の 1 つ。
_SCAFFOLD_LEAF = "hello"
_SCAFFOLD_SKILL_MD = f"""---
name: {_SCAFFOLD_LEAF}
description: 雛形の skill。name・description・本文を、この skill にさせたいことに書き換える。
---

# {_SCAFFOLD_LEAF}

この skill を使うときに犬が従う手順を書く。
"""


def _scaffold_files(target: Path) -> dict[Path, str]:
    """作るファイルと中身。名前が規則に合わないか、作る物が既にあれば何も書かずに断る。"""
    name = target.name
    if not PLUGIN_NAME_RE.fullmatch(name):
        raise PluginError(
            "invalid_name",
            f"plugin 名として使えません: {name!r}"
            f"（ディレクトリ名がそのまま plugin 名になります。{PLUGIN_NAME_RE.pattern}）",
        )
    if target.exists() and not target.is_dir():
        raise PluginError("not_a_directory", f"{target} はディレクトリではありません")
    manifest, leaf = target / MANIFEST_PATH, target / "skills" / _SCAFFOLD_LEAF
    occupied = [p for p in (manifest, leaf) if p.exists() or paths.is_link(p)]
    if occupied:
        raise PluginError(
            "scaffold_target_exists",
            f"{target} には作る物が既にあります。何も書きません",
            errors=[{"key": p.relative_to(target).as_posix(), "message": "既にあります"} for p in occupied],
            phase="discover",
        )
    declared = {
        "name": name,
        "version": "0.1.0",
        "requires": {"doggies": f">={__version__}", "plugin_api": MANIFEST_API_VERSION},
        "families": [{"name": "main", "skills": "skills"}],
    }
    return {
        manifest: json.dumps(declared, ensure_ascii=False, indent=2) + "\n",
        leaf / "SKILL.md": _SCAFFOLD_SKILL_MD,
    }


def _make_dirs(directory: Path) -> list[Path]:
    """``directory`` までの無いディレクトリを上から作り、作った物を作った順に返す。"""
    missing = [d for d in (*reversed(directory.parents), directory) if not d.exists()]
    for d in missing:
        d.mkdir()
    return missing


def _remove_scaffold(made_files: list[Path], made_dirs: list[Path]) -> None:
    """自分が作ったファイルと、自分が作って空になったディレクトリだけを消す（既存には触らない）。"""
    for file in made_files:
        file.unlink(missing_ok=True)
    for directory in reversed(made_dirs):
        with contextlib.suppress(OSError):
            directory.rmdir()


def _scaffold(target: Path) -> tuple[PluginEntry, list[str]]:
    """``target`` に雛形を書いて ``validated`` にかけ、判定と作ったファイルの相対パスを返す。

    既存は上書きしない（``x`` で開く）。書けないか判定で落ちたら、自分が作った物だけを消して断る。
    """
    files = _scaffold_files(target)
    made_dirs: list[Path] = []
    made_files: list[Path] = []
    try:
        for file, text in files.items():
            made_dirs += _make_dirs(file.parent)
            with file.open("x", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
            made_files.append(file)
        entry = validated(target)
    except OSError as exc:
        _remove_scaffold(made_files, made_dirs)
        raise PluginError("scaffold_write_failed", f"{target} に雛形を書けません: {exc}", phase="discover") from exc
    except PluginError:
        _remove_scaffold(made_files, made_dirs)
        raise
    return entry, [f.relative_to(target).as_posix() for f in made_files]


def run_scaffold(path: str, *, json_output: bool) -> int:
    """``validate`` を通る最小の plugin を ``path`` に作る（#3664）。通らなければ作った物を消して失敗にする。"""
    target = Path(path).expanduser().resolve()
    try:
        entry, written = _scaffold(target)
    except PluginError as exc:
        return _fail(exc, json_output=json_output, phase=_failed_phase(exc), name=None, requested=path)
    human = "\n".join(
        [
            f"[green]{escape(entry.name)} の雛形を作りました[/]（{escape(str(target))}）",
            *(f"  {escape(rel)}" for rel in written),
            f"確かめる: doggies plugin validate {escape(path)}",
            f"試しに入れる: doggies plugin add --link {escape(path)}",
        ]
    )
    return _report_success(
        entry,
        json_output=json_output,
        requested=str(target),
        event="plugin_scaffolded",
        payload={"outcome": "scaffolded", "path": str(target), "files": written, "families": entry.families()},
        human=lambda _entry: human,
    )
