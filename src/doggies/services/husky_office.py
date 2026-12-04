"""資料化の画像化に使う、doggies 同梱の office ツール（``rhodopsin``）を檻へ注入する口（#2051 / #2900）。

実体は doggies が同梱し（``services/husky_rhodopsin``）、檻に見えるのは ``shim_dir()`` に置いた名前だけ。
この module が持つのは、shim の置き場・配置・PATH と grant の申告・点検の型（``OfficeProbe`` と状態語彙）。

#2946 で公式 PPTX スキルの経路を撤去し、LibreOffice（``soffice``）と ``pdftoppm`` はここから消えた。旧版が
置いた 2 つの shim は、会話を開くときに host が取り下げる（:func:`withdraw_legacy_office_shims`）。

## なぜ ``services/husky_*`` に置くのか

office ツールを使うのは **husky だけ**なので、犬名を持つファイル名にして husky の持ち物であることを示す
（AGENTS.md の犬スコープ分離）。``commands/husky/`` ではなく ``services/`` なのは **``doctor`` がこれを呼ぶ**
ため。``commands/doctor_env.py`` は犬名を持たない共有モジュールで、
``tests/commands/test_dog_isolation.py::test_shared_modules_do_not_import_dogs`` が「共有モジュールは
どの犬パッケージにも import 依存しない」を AST で強制している。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import TypedDict

from doggies import paths

#: PPTX → PNG の描画 CLI（stellar-aiz/rhodopsin）。doggies が crate として組み込みビルドして同梱し、
#: 実体はランタイム、名前は office の shim で檻へ注入する（#2900）。
RHODOPSIN = "rhodopsin"

# doggies 管理の置き場（ADR 20260910 決定 11）。confined 子への grant と PATH 注入は ``shim_dir()`` から導く。
OFFICE_DIR = paths.doggies_home() / "office"

#: 欠けているときの導線（配布物）。実体は配布物に同梱されるので、直すのは doggies の更新だけ。
RHODOPSIN_SETUP_HINT_BUNDLED = (
    "→ doggies 同梱の rhodopsin（PPTX → PNG の描画）が見つかりません。"
    "doggies を最新版に更新してから、チャットを開き直してください。"
)
#: 欠けているときの導線（ソースツリーで動かす開発環境。``make desktop-dev`` も ``uv run doggies`` なのでこちら）。
#: 実体は repo の ``vendor/rhodopsin/``（``.gitignore``）で、``make rhodopsin`` しか置かない。入れ直しでは直らない。
RHODOPSIN_SETUP_HINT_DEV = (
    "→ 開発環境の vendor/rhodopsin/ に rhodopsin（PPTX → PNG の描画）がありません。"
    "repo で `make rhodopsin`（Windows は `make rhodopsin-windows shim-windows`。cargo が要ります）を実行し、"
    "チャットを開き直してください。vendor/ は git 管理外なので worktree ごとに要ります。"
)


def rhodopsin_setup_hint() -> str:
    """欠けているときの導線。preflight の remedy と doctor の hint が**同じ綴り**になるよう、文言はここだけが持つ。

    配布物（frozen）と開発環境で直し方が違うので出し分ける。開発環境に「入れ直して」を出すと、
    利用者もアシスタントも ``make rhodopsin`` に辿り着けなかった（2026-11-03）。
    """
    return RHODOPSIN_SETUP_HINT_BUNDLED if getattr(sys, "frozen", False) else RHODOPSIN_SETUP_HINT_DEV


#: 旧版（#2946 より前）が ``shim_dir()`` に置いたファイル。:func:`withdraw_legacy_office_shims` が取り下げる。
#: ``soffice`` / ``pdftoppm`` は POSIX の script、``pdftoppm.exe`` と ``pdftoppm.target`` は Windows の組。
LEGACY_SHIM_FILES = ("soffice", "pdftoppm", "pdftoppm.target", "pdftoppm.exe")
#: 旧版の POSIX の shim が 2 行目に書いた目印（2026-09-12 の導入から変わっていない）。``_SHIM_TEMPLATE`` の文言を
#: 変えてもこちらは変えない（旧版が書いた綴りを照合するため）。
_LEGACY_SHIM_MARK = "doggies が生成した {name} shim"
#: 旧版の Windows の ``pdftoppm.exe`` が起動していた描画部品。``pdftoppm.target`` にこの綴りがあれば doggies の物。
#: 旧版が書いた綴りを照合するので、犬の改名（#3335）でも旧名のまま変えない。
_LEGACY_PDFTOPPM_MODULE = "doggies.services.yorkie_pdftoppm"


def _tool_filename(name: str) -> str:
    """直接パスを組むときの実ファイル名（Windows は ``.exe``）。"""
    return f"{name}.exe" if sys.platform == "win32" else name


def _visible_as_executable(candidate: Path) -> bool:
    """``candidate`` が実行可能な通常ファイルとして**このプロセスから見えるか**。

    サンドボックスが deny した path の ``stat`` は ``EPERM`` を返すが、``Path.is_file`` が
    握り潰す errno は ENOENT / ENOTDIR / EBADF / ELOOP だけなので ``PermissionError`` が
    そのまま伝播する。この module の述語は「子の視界」（module docstring）なので、
    **見えない path は偽**であって例外ではない。畳まないと ``deck_preflight`` が警告を
    返す前に落ち、欠落を予告するはずの経路が chat そのものを殺す（#2109）。

    PATH 側の ``shutil.which`` は ``os.access`` しか使わず例外を出さない。ここを揃える。
    """
    try:
        return candidate.is_file() and os.access(candidate, os.X_OK)
    except OSError:
        return False


def find_office_tool(name: str) -> Path | None:
    """檻の中で ``name`` を呼べる名前（``shim_dir()`` の shim）。無ければ ``None``。**例外を投げない。**

    PATH は見ない。doggies が同梱して shim で注入するので、探索点は ``shim_dir()`` だけで足りる（#2119 / #2900）。
    """
    shim = shim_dir() / _tool_filename(name)
    return shim if _visible_as_executable(shim) else None


# ---------------------------------------------------------------------------
# ⑤ 利用可能化 — grant 宣言・PATH 注入（#2092）
# ---------------------------------------------------------------------------


# **``OFFICE_DIR`` から毎回導出する**（定数に焼かない）。焼くと import 時に固まり、置き場を
# 差し替えたテストで shim 側だけが実 ``$HOME`` を指したままになる。
def shim_dir() -> Path:
    """office ツールの shim の置き場（``OFFICE_DIR`` 配下）。"""
    return OFFICE_DIR / "shims"


_SHIM_TEMPLATE = """#!/bin/sh
# doggies が生成した {name} shim（#2092）。手で編集しない — 内容が違えば再生成される。
exec /usr/bin/env {command} "$@"
"""


def shim_launcher_path() -> Path | None:
    """Windows の shim 起動口（``rust/doggies-shim`` の exe）。無ければ ``None``（Windows 以外も ``None``）。

    **Windows では ``.cmd`` / ``.bat`` の shim が使えない。** shell なしの ``subprocess.run(["rhodopsin", …])``
    では、Windows の ``CreateProcess`` は拡張子なしの名前に ``.exe`` しか補わない。そこで「隣のファイルに
    書かれたコマンドを起動するだけ」の小さな exe を ``rhodopsin.exe`` という名前で置く（#2119 / #2900）。

    探す順は ``doggies-systap`` と同じ（``models.whisper.systap_binary_path``）: CI が ``vendor/`` へ
    置いて spec が同梱したもの → ローカルの ``cargo build --release`` の成果物。
    """
    if sys.platform != "win32":
        return None
    root = paths.resolve_repo_root()
    for candidate in (
        root / "vendor" / "doggies-shim" / "doggies-shim.exe",
        root / "rust" / "doggies-shim" / "target" / "release" / "doggies-shim.exe",
    ):
        if _visible_as_executable(candidate):
            return candidate
    return None


#: shim 起動口が自分の仕事をできなかったとき（隣の target が無い・空・実体を起動できない）の終了コードと
#: stderr の頭（``rust/doggies-shim/src/main.rs`` の ``LAUNCHER_FAILURE`` と ``main``）。rc だけでは実体の
#: 終了コードと区別できないので、両方そろって初めて「shim が実体を起動できなかった」と読む（#3072）。
_SHIM_LAUNCHER_FAILURE_RC = 99
_SHIM_STDERR_PREFIX = "doggies-shim: "


def shim_launcher_failed(returncode: int, stderr: str) -> bool:
    """shim 起動口が実体を起動できずに終わったか（実体が動いて落ちたのとは別。#3072）。"""
    return returncode == _SHIM_LAUNCHER_FAILURE_RC and stderr.lstrip().startswith(_SHIM_STDERR_PREFIX)


def office_tool_roots() -> tuple[Path, ...]:
    """confined 子へ read + exec を grant し、``PATH`` の先頭へ足す office ツールの root（#1733 の申告）。

    **grant と PATH 注入が同じこの関数を通る。** 2 本に分けた瞬間、grant した
    綴りと exec する綴りがずれて子が自分の tool を stat した時点で EPERM になる（#1733 の障害）。
    実体は doggies 自身のランタイム（別途 grant 済み）なので、shim の置き場だけで足りる。
    """
    shims = shim_dir()
    return (shims,) if shims.is_dir() else ()


def ensure_office_shims() -> tuple[Path, ...]:
    """``shim_dir()`` へ office ツールの shim を用意して返す（置けなかったものは含めない）。

    **host 側で呼ぶ**（``shim_dir()`` は confined 子から write できない）。内容が同じなら書かない（冪等）。
    ``rhodopsin`` は同梱の実体が在るときだけ置く（#2900）。
    """
    from doggies.services.husky_rhodopsin import rhodopsin_binary_path

    if (rhodopsin := rhodopsin_binary_path()) is None:
        return ()
    command = (str(rhodopsin),)
    if sys.platform == "win32":
        shim = _place_windows_shim(RHODOPSIN, command)
    else:
        shim = _place_sh_shim(RHODOPSIN, command)
    return (shim,) if shim is not None else ()


class WithdrawnShims(TypedDict):
    """:func:`withdraw_legacy_office_shims` の結果（ファイル名の列）。

    - ``withdrawn`` … doggies の目印があったので消した
    - ``kept`` … 同じ名前だが目印が無いので残した（利用者の物かもしれない）
    - ``failed`` … 目印はあったが消せなかった
    """

    withdrawn: list[str]
    kept: list[str]
    failed: list[str]


def _legacy_shim_is_ours(path: Path) -> bool:
    """旧版の doggies が置いた shim か（目印で確かめる。読めなければ偽）。"""
    try:
        with path.open("rb") as stream:
            text = stream.read(4096).decode("utf-8", errors="replace")
    except OSError:
        return False
    if path.suffix == ".target":
        return _LEGACY_PDFTOPPM_MODULE in text
    return _LEGACY_SHIM_MARK.format(name=path.name) in text


def withdraw_legacy_office_shims() -> WithdrawnShims:
    """旧版が ``shim_dir()`` に置いた ``soffice`` / ``pdftoppm`` の shim を取り下げる（#2946）。

    残すと PATH の先頭で、もう使わない LibreOffice や doggies の旧い描画部品を指し続ける。消すのは doggies の
    目印がある物だけ: POSIX の script は 2 行目の「doggies が生成した … shim」、Windows の ``pdftoppm.exe`` は
    隣の ``pdftoppm.target`` が旧い描画部品を指していること（exe 自身は汎用の起動口で目印を持たないので、
    exe と ``.target`` を組で判定する）。``rhodopsin`` は触らない。

    **host 側で呼ぶ**（``ensure_office_shims`` と同じ理由）。例外を投げない。
    """
    result = WithdrawnShims(withdrawn=[], kept=[], failed=[])
    root = shim_dir()
    windows_pair_is_ours = _legacy_shim_is_ours(root / "pdftoppm.target")
    for name in LEGACY_SHIM_FILES:
        path = root / name
        if not os.path.lexists(path):
            continue
        ours = windows_pair_is_ours if name.startswith("pdftoppm.") else _legacy_shim_is_ours(path)
        if not ours:
            result["kept"].append(name)
            continue
        try:
            path.unlink()
        except OSError:
            result["failed"].append(name)
        else:
            result["withdrawn"].append(name)
    return result


def legacy_office_shims() -> list[str]:
    """``shim_dir()`` に残っている旧版のファイル名（``doctor env`` が取り下げの漏れを名指しする）。"""
    root = shim_dir()
    return [name for name in LEGACY_SHIM_FILES if os.path.lexists(root / name)]


def _place_sh_shim(name: str, command: tuple[str, ...]) -> Path | None:
    """``/bin/sh`` の shim を置く（内容が同じなら書かない）。置けなければ ``None``。"""
    body = _SHIM_TEMPLATE.format(name=name, command=" ".join(_sh_quote(Path(part)) for part in command))
    shim = shim_dir() / name
    return shim if _write_if_changed(shim, body.encode("utf-8"), executable=True) else None


def _place_windows_shim(name: str, command: tuple[str, ...]) -> Path | None:
    """Windows の shim（起動口の exe ＋ 隣の起動内容ファイル）を置く。置けなければ ``None``。

    起動内容は ``<name>.target`` に 1 行 1 引数の UTF-8 で書く。読む側は ``rust/doggies-shim`` の
    ``parse_target``（形式の正本はそちら。exe 自身は汎用で、名前と隣のファイルで役割が決まる）。
    """
    launcher = shim_launcher_path()
    if launcher is None:
        return None
    shim = shim_dir() / f"{name}.exe"
    target = "".join(f"{part}\n" for part in command).encode("utf-8")
    try:
        exe = launcher.read_bytes()
    except OSError:
        return None
    if not _write_if_changed(shim.with_suffix(".target"), target, executable=False):
        return None
    return shim if _write_if_changed(shim, exe, executable=True) else None


def _write_if_changed(path: Path, data: bytes, *, executable: bool) -> bool:
    """``path`` を ``data`` にする（同じなら書かない）。書けなければ偽。"""
    try:
        if not (path.is_file() and path.read_bytes() == data):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            if executable:
                path.chmod(0o755)
    except OSError:
        # 置けなくても資料化そのものは（フォントが化けた状態で）続行できる。落とさない。
        return False
    return True


def _sh_quote(path: Path) -> str:
    """``/bin/sh`` の単一引用で安全に括る（``.app`` の path は空白を含みうる）。"""
    return "'" + str(path).replace("'", "'\\''") + "'"


# ---------------------------------------------------------------------------
# 点検の型（#2092 / #2900）
# ---------------------------------------------------------------------------

#: 点検の状態語彙。``rhodopsin`` の描画プローブ（``husky_rhodopsin.probe_rhodopsin_render``）が使う。
#:
#: - ``ok`` … 描けた
#: - ``missing`` … 檻の中に名前が無い（detail に理由）
#: - ``launch_failed`` … 名前は在るのに起動できない（shim か実体の起動の失敗。起動しようとしたパスと
#:   OS のエラーを detail に残す。Windows のアプリ制御による拒否もここで、detail がそう名指す。#3072）
#: - ``convert_failed`` … 起動したのに描けない（rc・stderr・応答なしを detail に残す）
PROBE_OK = "ok"
PROBE_MISSING = "missing"
PROBE_LAUNCH_FAILED = "launch_failed"
PROBE_CONVERT_FAILED = "convert_failed"

# 描画の待ち時間。檻の grant が欠けると落ちずにハングしうるので必須。
_PROBE_TIMEOUT_SEC = 90
# 応答なしのときの ``detail``。**この結果だけはキャッシュしない**（``_is_transient``）。散発的な固まりの 1 回を
# 焼くと、以後の会話が全部「描けない」になる。
_NO_RESPONSE_DETAIL = f"{_PROBE_TIMEOUT_SEC}s 応答なし"
# ``--version`` の待ち時間。バージョン表示だけなので長くは要らない。
_LAUNCH_TIMEOUT_SEC = 15


class OfficeProbe(TypedDict):
    """能力プローブの結果。**JSON に素で載る形**にしてある（doctor の出力と session tmp の
    キャッシュが同じ構造を使う。語彙を 2 つ持つと doctor と犬で食い違う）。

    ``detail`` は「なぜそう判定したか」（rc / stderr / 応答なし）。**``None`` へ丸めるのは
    測っていないときだけ**で、測って落ちたなら理由を必ず入れる（#5 observability）。
    """

    state: str
    fonts: list[str]
    detail: str | None


def _stat_token(path: Path) -> str:
    try:
        st = path.stat()
        return f"{path}:{st.st_size}:{st.st_mtime_ns}"
    except OSError:
        return str(path)


def _is_transient(result: OfficeProbe) -> bool:
    """次のターンで測り直すべき結果か（＝キャッシュに焼かない）。応答なしと、起動できない（``launch_failed``）が該当する。

    起動の可否は OS のポリシーや評判（Windows のアプリ制御など）でも変わり、キャッシュの鍵（stat）には
    現れない。焼くとポリシーが変わっても古い失敗が残る。起動の失敗はすぐ返るので、毎回測っても待ちは
    増えない（#3072）。
    """
    return result["detail"] == _NO_RESPONSE_DETAIL or result["state"] == PROBE_LAUNCH_FAILED


def _cached_probe(cache_path: Path, key: str, run, *, use_cache: bool) -> OfficeProbe:
    """プローブの共通の枠: 鍵が合えばキャッシュを返し、測って焼く。**例外を投げない**（#2092 / #2900）。"""
    if use_cache:
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if cached.get("key") == key:
                return OfficeProbe(state=cached["state"], fonts=cached["fonts"], detail=cached["detail"])
        except (OSError, json.JSONDecodeError, KeyError):
            pass

    try:
        result = run()
    except Exception as exc:  # noqa: BLE001
        # **総関数のまま保つ。** ここは preflight から呼ばれるので、例外を漏らすと欠落を予告する
        # はずの経路が chat そのものを殺す（#2109 と同じ失敗様式）。測れなかったことは
        # 「できない」と同義に倒し、理由は detail に残す（``unknown`` へ丸めない。#5 observability）。
        result = OfficeProbe(state=PROBE_CONVERT_FAILED, fonts=[], detail=f"測定できない: {exc!r}")
    if _is_transient(result):
        return result  # 応答なしは焼かない（``_NO_RESPONSE_DETAIL`` の注記）。次のターンで測り直す。
    try:
        cache_path.write_text(json.dumps({"key": key, **result}, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass  # キャッシュできなくても判定は返す（毎ターン測り直しになるだけ）。
    return result
