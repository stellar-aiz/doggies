"""Configuration helpers for org/project settings discovery."""

from __future__ import annotations

import logging
from pathlib import Path

from doggies.models.settings import Settings
from doggies.paths import SETTINGS_FILE, user_config_dir
from doggies.services.project_registry import org_id_for, org_storage_dir

logger = logging.getLogger(__name__)


def _append_layer(name: str, path: Path, layers: list[tuple[str, Settings]]) -> None:
    """読めればその層を積む。**読めない層は「無い層」として扱う**（#1605 の回帰対応）。

    confined 子（seatbelt / bwrap）からは ``~/.doggies/config/`` が readable root の外に
    あるため、user 層 / org 層は ``PermissionError`` になる。**存在確認してから読む**のでは
    なく**読んでみて失敗の種類で分岐する**のは、``Path.exists()`` が握り潰す ``OSError`` が
    ENOENT/ENOTDIR/EBADF/ELOOP だけで **EPERM は伝播する**ためである（2026-08-04 実測:
    ``Operation not permitted: /Users/example/.config/doggies/projects.json``）。この書き方は
    ``project_registry.load_projects`` と同型で、confined 経路の
    規約（``tests/services/confinement/canary.py`` の検証項目 #20）に従う。

    **grant で解決してはならない。** ``~/.doggies/config/settings.json`` は
    egress 資格情報を持ち、
    read を許すと #1598 が env から塞いだものをファイル経由で渡すことになる。confined 子が
    user 層を見ないのは**あるべき姿**なので、読めないことを degradation として畳む。

    破損（``JSONDecodeError``）は握り潰さず送出する（#1612 以前からの挙動を維持する。
    「見えない」と違い、設定が壊れているのは人間が直すべき事象である）。
    """
    try:
        layer = Settings.from_file(path)
    except FileNotFoundError:
        return
    except PermissionError:
        # confined 子から見えないのは設計どおり（#1646）。破損ではないので警告しない。
        logger.debug("設定の層が confined 子から見えません（想定内）: %s", path)
        return
    except OSError:  # ENOTDIR 等。旧 ``Path.exists()`` が握り潰していた範囲を維持する
        return
    layers.append((name, layer))


def settings_layer_paths(start_dir: Path) -> list[tuple[str, Path]]:
    """3 層の ``settings.json`` を ``(層名, パス)`` で、**近接優先**に並べて返す。

    **実在は問わない**（無いファイルのパスも返す）。読み取りは
    :func:`collect_settings_layers` が、健康診断は ``doggies doctor env`` が、同じこの並びを
    見る。層の定義（どこを読むか・org 層が出る条件）を 2 か所に書くと、片方だけ直したときに
    「doctor が見ていない層に設定が居る」という最悪の観測性になるので、**パスの正典はここ 1 本**。

    org 層はレジストリの org_id が引けるときだけ現れる（#1216）。
    """
    paths: list[tuple[str, Path]] = [("project", start_dir.resolve() / SETTINGS_FILE)]
    org_id = org_id_for(start_dir)
    if org_id:
        paths.append(("org", org_storage_dir(org_id) / "settings.json"))
    paths.append(("user", user_config_dir() / "settings.json"))
    return paths


def collect_settings_layers(start_dir: Path) -> list[tuple[str, Settings]]:
    """Collect the layered settings as ``(層名, Settings)``, **highest priority first**（近接優先）。

    層名（``"project"`` / ``"org"`` / ``"user"``）を添えるのは、値そのものだけでなく
    **どの層から来たか**を呼び出し側が答えられるようにするため（#2037 の
    ``llm_backend_resolved`` / ``doctor env`` の ``backend_source``）。読めなかった層は
    ``_append_layer`` の規約どおり「無い層」として落ちるので、戻り値に現れない。

    読むのは純粋 3 層の 3 ファイルのみ（近接優先: project > org > user・#1313）:

    1. project 層 ``{start_dir}/.doggies/settings.json``
    2. org 層 ``~/.doggies/config/orgs/<org_id>/settings.json``（#1216。``start_dir`` が
       レジストリ登録済み project でその org_id が引けるときだけ。物理配置＝共通の親フォルダ
       に依存せず org 設定を継承させるための層）
    3. user 層 ``~/.doggies/config/settings.json``

    祖先フォルダの ``.doggies/settings.json`` は**読まない**（org_root 時代の遺物である
    祖先 walk-up は #1313 で廃止。org 継承はレジストリの org_id 経由に一本化した）。
    user 層は project が ``$HOME`` 配下か否かに関係なく**常に**読む（#779）。

    ``profile`` 次元（``settings.{profile}.json``。旧 ``doggies serve --profile``）は
    serve 廃止（#1217）で消費者が無くなったため #1223 で削除した。
    """
    base: list[tuple[str, Settings]] = []
    for name, path in settings_layer_paths(start_dir):
        _append_layer(name, path, base)
    return base


def _collect_settings_files(start_dir: Path) -> list[Settings]:
    """``collect_settings_layers`` の層名を落とした版（既存呼び出し元の互換用）。"""
    return [settings for _, settings in collect_settings_layers(start_dir)]


def find_org_settings(start_dir: Path) -> Settings | None:
    """Collect and merge the project / org / user settings layers（#1313）。

    Closer (more specific) settings override farther (more general) ones
    (project > org > user).
    """
    layers = _collect_settings_files(start_dir)
    if not layers:
        return None
    # layers[0] is highest priority, layers[-1] is lowest.
    # Fold from lowest to highest so higher-priority layers win (merge: self wins).
    result = layers[-1]
    for layer in reversed(layers[:-1]):
        result = layer.merge(result)
    return result
