"""Where things live: the doggies install root, the user-scope stores, and paths relative to a project.

Nothing here imports from ``doggies``, which is what lets any layer use it —
including ``models.whisper``, whose importers (``assets`` → ``models.settings``)
would otherwise form a cycle around :func:`resolve_repo_root`.

利用者の端末に doggies が置く物の原則（#2502 / #3519）。置き場の root は ``~/.doggies/``（:func:`doggies_home`）
の 1 つだけで、組み立てるのはこの module だけ。その下は名前で 2 種に分かれる:

  - host だけが使う物。どの檻にも開けない: ``config/``（**設定と台帳だけ**。settings.json / projects.json / orgs /
    binds.json / tool_grants.json。実行コードを置かない。:func:`user_config_dir`。#3519 で旧 ``~/.config/doggies``
    から移した。旧の置き場を知るのは ``services/store_migration`` だけ）、``plugins/<name>/``（``doggies plugin add``
    の clone か ``--link`` のリンク〈POSIX は symlink、Windows はジャンクション〉。:func:`plugins_dir`）、
    ``connectors/<name>/``（#2495。:func:`connectors_dir`）、``connector-data/<name>/``（connector が自分で持つ
    資格情報などの置き場。#3506。:func:`connector_data_dir`）、``models/``（音声認識モデルのファイル。
    :func:`models_dir`。#68 で旧 ``~/.local/share/whisper-cpp/models`` から移した）、``runlogs/``（まだ案件へ
    配置していない実行ログ。:func:`runlogs_dir`）。
  - 檻へ渡す物: ``injections/{dog}/<部品名>/skills/<leaf>/``（その犬の檻へ ro で注入する skill。
    Claude Code の ``--plugin-dir`` の形のまま。:func:`injections_dir`）、``repos/``（承認した bind だけ rw。
    :func:`managed_repos_dir`）、``office/``（verb が申告した分だけ）。

新しい置き場は ``~/.doggies`` の「host だけ」か「檻へ渡す」のどちらかに、名前で性質が分かるように足す。設定・台帳は
``config/`` の中に置く。檻に開けるのは「檻へ渡す」物の個別の子だけで、``~/.doggies`` そのものは開けない。
"""

from __future__ import annotations

import logging
import os
import re
import stat
import sys
import unicodedata
from collections.abc import Callable
from pathlib import Path


#: 取得・生成した実体の置き場（``$HOME`` からの相対）。``~/.doggies`` を組み立てるのはここだけ（#2502）。
DOGGIES_HOME_REL = Path(".doggies")


def doggies_home(home: Path | None = None) -> Path:
    """取得・生成した実体の root ``~/.doggies``（解決しない）。``home`` を省くと呼ぶ時点の ``Path.home()``。"""
    return (home if home is not None else Path.home()) / DOGGIES_HOME_REL


def plugins_dir(home: Path | None = None) -> Path:
    """doggies plugin の本体の置き場 ``~/.doggies/plugins``（host だけ。どの檻にも開けない。#2502）。"""
    return doggies_home(home) / "plugins"


def connectors_dir(home: Path | None = None) -> Path:
    """connector の本体の置き場 ``~/.doggies/connectors``（host だけ。どの檻にも開けない。#2495）。"""
    return doggies_home(home) / "connectors"


def models_dir(home: Path | None = None) -> Path:
    """音声認識モデルのファイルの置き場 ``~/.doggies/models``（host だけ。どの檻にも開けない。#68）。"""
    return doggies_home(home) / "models"


def runlogs_dir(home: Path | None = None) -> Path:
    """案件へ配置する前の実行ログの置き場 ``~/.doggies/runlogs``（host だけ。どの檻にも開けない。Issue #540）。"""
    return doggies_home(home) / "runlogs"


def connector_data_dir(name: str, home: Path | None = None) -> Path:
    """connector ``name`` が自分で持つ物の置き場 ``~/.doggies/connector-data/<name>``（#3506）。**解決済み**の絶対パス。

    ログイン済みのセッションのような、connector が作って次の呼び出しで読む物を置く。中身は connector が決め、本体は
    読まない。host だけが使い、どの檻にも開けない。connector の作業ツリー（:func:`connectors_dir`）とは別の場所なので、
    connector を入れ直しても消えない。``name`` は 1 つのパス要素だけを受け付ける。
    """
    if not name or name in (".", "..") or Path(name).name != name or "\\" in name:
        raise ValueError(f"connector の名前として使えません: {name!r}")
    return (doggies_home(home) / "connector-data" / name).resolve()


def conversations_dir(home: Path | None = None) -> Path:
    """confined な会話の LLM CLI 状態（transcript 等）の置き場 ``~/.doggies/conversations``（#2610）。

    ``$TMPDIR`` は OS の掃除で消えるので、``--resume`` が読む状態は永続領域に置く。project 配下
    （OneDrive 等の同期領域）には置かない。檻に開くのは会話ごとの子 dir だけで、root は開けない。
    """
    return (doggies_home(home) / "conversations").resolve()


def injections_root(home: Path | None = None) -> Path:
    """檻へ注入する物の root ``~/.doggies/injections``（#2502）。**解決済み**の絶対パスを返す。

    root そのものはどの檻にも開けない。檻に開くのは、使う verb が ``tool_roots`` で申告した犬の分
    （:func:`injections_dir`）だけ。grant が名指しする綴りなので resolve する（macOS の ``/tmp`` →
    ``/private/tmp``。#1455）。
    """
    return (doggies_home(home) / "injections").resolve()


def injections_dir(dog: str, home: Path | None = None) -> Path:
    """犬 ``dog`` の檻へ注入する物 ``~/.doggies/injections/{dog}``（解決済み。#2502）。

    中は Claude Code の ``--plugin-dir`` の形 ``<部品名>/skills/<leaf>/``（``services/plugin_skills``）。
    ``dog`` は 1 つのパス要素だけを受け付ける（区切り・``..`` で他の犬や root の外を指させない）。
    """
    if not dog or dog in (".", "..") or Path(dog).name != dog or "\\" in dog:
        raise ValueError(f"犬の名前として使えません: {dog!r}")
    return injections_root(home) / dog


def managed_repos_dir(home: Path | None = None) -> Path:
    """plugin の host 道具が作業ツリーを置く場所 ``~/.doggies/repos``（#2421 意思決定 14、#2442）。

    core はここの**配下**（root そのものは不可）だけを ``plugins.<name>.bind`` として受け付け、利用者の
    承認のうえで檻に rw で開ける（``services/bind_consent``）。:func:`injections_root` と同じ「host 所有の
    固定 root」で、解決済みの絶対パスを返す（profile / bind がカーネルの照合する綴りを名指しするため）。
    ``home`` は test の seam。
    """
    return (doggies_home(home) / "repos").expanduser().resolve()


class LinkCheckFailed(OSError):
    """リンクかどうかを調べられなかった（``lstat`` が「無い」以外の理由で失敗した。#3302）。"""


#: リンクかどうかを調べられなかったときに ``(path, error)`` で呼ぶ通知の口（#3302）。``services.runlog`` の
#: 読み込みで置かれ、いまの RunLog に残す（依存の向きは runlog → paths のまま）。``None`` なら標準の logging に
#: warning。口の例外は検査の結果を変えない。
on_link_check_failed: Callable[[Path | str, BaseException], None] | None = None

_log = logging.getLogger(__name__)
#: ジャンクションの reparse tag（``stat`` は Windows でだけ定数を持つ。``ntpath.isjunction`` と同じ判定）。
_IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003


def warn_link_check_failed(path: Path | str, error: BaseException) -> None:
    """RunLog の外で、調べられなかったことを標準の logging に残す。"""
    _log.warning("リンクかどうかを調べられないので、リンクとして扱います（#3302）: %s: %r", path, error)


def lstat_no_follow(path: Path | str) -> os.stat_result | None:
    """``path`` を辿らずに調べた結果。無ければ ``None``。調べられなければ通知して :class:`LinkCheckFailed`（#3302）。

    Windows では拡張長の綴り（:func:`long_path`）で調べる。通常の綴りの 260 文字超は ``WinError 3`` になり、
    ``FileNotFoundError`` として「無い」と区別できないため。拡張長で ``FileNotFoundError`` なら本当に無い
    （途中がファイルの ``NotADirectoryError`` も「無い」）。ほかの失敗（権限・名前の長さ・ループ・名前の不正）は
    「調べられない」で、呼び手はリンクとして扱う（辿らない・対象から外す・止める）。
    """
    try:
        return os.lstat(long_path(path))
    except (FileNotFoundError, NotADirectoryError):
        return None
    except (OSError, ValueError) as error:
        _notify_link_check_failed(path, error)
        raise LinkCheckFailed(str(error)) from error


def _notify_link_check_failed(path: Path | str, error: BaseException) -> None:
    """調べられなかったことを :data:`on_link_check_failed` に通知する。口の例外は検査の結果を変えない（#3302）。"""
    hook = on_link_check_failed
    try:
        if hook is None:
            warn_link_check_failed(path, error)
        else:
            hook(path, error)
    except Exception:  # noqa: BLE001 — 通知の失敗で検査の結果を変えない
        warn_link_check_failed(path, error)


def is_link(path: Path) -> bool:
    """``path`` そのものがリンクか（symlink か、Windows のジャンクション。先が無くても True）。

    ジャンクションは ``Path.is_symlink()`` が False なので、それだけで見ると普通のディレクトリと取り違える。
    取り違えると、先（``--link`` した利用者の作業フォルダ）へ更新・削除・写しが及ぶ（#2999）。
    調べられなければリンクとして扱い、無ければ False（:func:`lstat_no_follow`。#3302）。
    """
    try:
        info = lstat_no_follow(path)
    except LinkCheckFailed:
        return True
    return info is not None and is_link_stat(info)


def is_link_entry(entry: os.DirEntry[str]) -> bool:
    """列挙で得たエントリ ``entry`` そのものがリンクか（:func:`is_link` と同じ答えを、名前から問い合わせ直さずに出す）。

    同期フォルダ（Box Drive など）では 1 件ずつの問い合わせが重いので、列挙の情報だけで決める（Issue #210）。
    調べられなければ :func:`lstat_no_follow` と同じく通知し、リンクとして扱う（#3302）。
    """
    try:
        return entry.is_symlink() or entry.is_junction()
    except OSError as error:
        _notify_link_check_failed(entry.path, error)
        return True


def is_link_stat(info: os.stat_result) -> bool:
    """辿らずに調べた結果 ``info`` がリンク（symlink か、Windows のジャンクション）を指すか（#3563）。"""
    return stat.S_ISLNK(info.st_mode) or getattr(info, "st_reparse_tag", 0) == _IO_REPARSE_TAG_MOUNT_POINT


def is_reparse_stat(info: os.stat_result) -> bool:
    """辿らずに調べた結果 ``info`` が reparse point（symlink を含む。ジャンクションに限らない）を指すか。

    :func:`is_link_stat` より広い。犬の整備と作業フォルダの走査が、OneDrive の置き換えなども含めて辿らない（#3699）。
    """
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def is_reparse_point(path: Path) -> bool:
    """``path`` が reparse point か。無ければ False、調べられなければ True（リンクとして扱う。#3302）。"""
    try:
        info = lstat_no_follow(path)
    except LinkCheckFailed:
        return True
    return info is not None and is_reparse_stat(info)


def link_target(path: Path) -> str:
    """リンク ``path`` の先を、通常のパスの綴りで返す（Windows の ``\\\\?\\`` 接頭辞を外す。#2999）。"""
    target = os.readlink(path)
    if target.startswith("\\\\?\\UNC\\"):
        return "\\\\" + target[len("\\\\?\\UNC\\") :]
    return target.removeprefix("\\\\?\\")


def long_path(path: Path | str) -> str:
    """``path`` を、doggies 自身がファイルを開く・置き換えるその場で使う綴りにする（#3296）。

    Windows では、正規化した絶対パス（``os.path.abspath``）に拡張長の接頭辞 ``\\\\?\\`` を付け、260 文字の
    上限を超えて開けるようにする（UNC は ``\\\\?\\UNC\\``、既に拡張長ならそのまま）。接頭辞を付けると Windows は
    パスを正規化しなくなるので、先に ``abspath`` で ``..``・``/``・末尾のドットや空白を、通常の綴りと同じ
    規則で畳む。だから、指すファイルは通常の綴りと同じになる。Windows 以外では ``str(path)`` を返す。

    **返り値は、開く・置き換える・消す呼び出しの引数にだけ使う。** 子に渡す env・引数・作業フォルダ、
    隔離の許可の一覧、RunLog や記録に書く値、パスを比べる処理には使わない（綴りが変わると、同じ場所を
    別の場所として扱うおそれがある）。#2913 の ``windows_appcontainer._extended_path`` と同じ扱い。
    """
    if os.name != "nt":
        return str(path)
    absolute = os.path.abspath(path)
    if absolute.startswith("\\\\?\\"):
        return absolute
    if absolute.startswith("\\\\"):
        return "\\\\?\\UNC\\" + absolute[2:]
    return "\\\\?\\" + absolute


def own_binary() -> str:
    """doggies 自身を呼び戻す実行パス（#1148、#2441）。

    husky スキルのスクリプトは ``"${DOGGIES_BIN:-doggies}" tool exec --python`` で、plugin の host 道具は
    ``doggies tool exec --python`` の子プロセスで動く。frozen（desktop 配布 sidecar）は PATH に居ないため
    自身の実行ファイルを絶対パスで返す。非 frozen は venv の console script を優先し、無ければ argv[0]
    （``uv run doggies`` 等の起動パス）に落とす。
    """
    if getattr(sys, "frozen", False):
        return sys.executable
    local = Path(sys.executable).with_name("doggies.exe" if os.name == "nt" else "doggies")
    return str(local) if local.is_file() else str(Path(sys.argv[0]).absolute())


def user_config_dir(home: Path | None = None) -> Path:
    """設定と台帳の置き場 ``~/.doggies/config``（settings / projects.json / orgs / 承認の台帳の親。#3519）。

    今の置き場を返すのはこの関数だけで、本体・UAT の fixture・テストはここから組み立てる。host だけが使い、どの檻にも
    開けない。``home`` を省くと呼ぶ時点の ``Path.home()``（テストの HOME 差し替えに追従する）。
    """
    return doggies_home(home) / "config"


def resolve_repo_root() -> Path:
    """doggies 自身の資産（``core/`` / ``vendor/``）を含むルートを解決する。

    PyInstaller の onefile ビルド（``sys.frozen`` / ``sys._MEIPASS``）では
    ``__file__`` がソースツリーの位置関係を保たない（展開先の一時ディレクトリに
    フラット化される）。``--add-data`` でそれらを ``sys._MEIPASS`` 直下に
    バンドルする前提で、frozen 時はそこをルートとして扱う（#947）。
    通常実行時は従来通り ``src/doggies/paths.py`` からの相対解決を使う。
    """
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS)  # type: ignore[attr-defined]
    # src/doggies/paths.py -> src/doggies -> src -> repo_root
    return Path(__file__).resolve().parents[2]


def rhodopsin_vendor_dir() -> Path:
    """CI がビルドして同梱する ``rhodopsin``（PPTX → PNG の描画 CLI）の置き場 ``vendor/rhodopsin/``（#2900）。

    doggies-systap / doggies-shim と同じ 3 点セット（CI が ``vendor/`` へ置く → PyInstaller が datas で
    同梱 → frozen は ``sys._MEIPASS`` 配下で解決）。editable install では repo root の ``vendor/``
    （``.gitignore``）で、``make rhodopsin`` が置く。檻に見せる名前は ``services/husky_office`` が
    office の shim で注入し、実体はここから直接 exec される（写さない）。
    """
    return resolve_repo_root() / "vendor" / "rhodopsin"


def session_audio_path(session_dir: Path) -> Path | None:
    """セッション配下の録音ファイル（``audio.*`` の先頭 1 件）。無ければ ``None``。

    live 録音は ``audio.wav`` 固定だが、外部取り込み（#1294）は元拡張子を保持するため
    glob で探す。「このセッションに録音があるか」は host の gate
    （``commands/shepherd/post_meeting``）・post-meeting の domain・録音一覧
    （``commands/shepherd/recordings``）の 3 箇所が同じ答えを必要とするので、
    どの層にも属さないここを唯一の判定にする（#1557）。
    """
    return next((p for p in sorted(session_dir.glob("audio.*")) if p.is_file()), None)


# --- 以下は project ルート（``cwd``）からの相対パス。
# 呼び出し側がプロジェクトディレクトリと合成する: ``cwd / paths.COMMUNICATION_DIR``。

KEY_CONTEXT_DIR = Path("0_KeyContext")
COMMUNICATION_DIR = Path("1_Communication")
WORK_DIR = Path("3_Work")
#: 作業フォルダの中の版のフォルダ名（``v{n}``）。``work start``・``work find`` と Doberman の整備が同じ形を使う。
WORK_VERSION = re.compile(r"v(\d+)")
#: 対象フォルダの直下に作るフォルダに使えない、本体が意味を与える名前（大文字と小文字を区別しない）。
RESERVED_FOLDERS = frozenset(("routine", "chatattachments", "maintenance.md", "tag.md"))
_DEVICE = re.compile(r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", re.IGNORECASE)
_PERIOD = re.compile(r"\d{4}|\d{6}")
_FORBIDDEN = frozenset('/\\:*?"<>|')


def folder_name_problem(name: str) -> str | None:
    """対象フォルダの直下に作るフォルダの名前の問題（``invalid_folder_name``・``reserved_folder``）。無ければ ``None``。

    ``work start`` の作業名と、``MAINTENANCE.md`` のフォルダの名前（``domain/doberman/maintenance.py``）が同じこの
    規則を使う。区切り・Windows で使えない文字・改行と制御文字・末尾のドットと空白は ``invalid_folder_name``、ドット・
    ``_`` で始まる名前・4 桁と 6 桁の数字（月・年のフォルダの形）・Windows の装置名・``RESERVED_FOLDERS`` は
    ``reserved_folder``。
    """
    # ``paths`` は doggies を import しないので、``object_types.breaks_line`` と同じ判定をここに持つ。
    breaks = any(unicodedata.category(char) == "Cc" or char in "\u2028\u2029" for char in name)
    if breaks or any(char in _FORBIDDEN for char in name) or name in (".", ".."):
        return "invalid_folder_name"
    if name != name.strip() or name.endswith("."):
        return "invalid_folder_name"
    if name.startswith((".", "_")) or _PERIOD.fullmatch(name) or _DEVICE.fullmatch(name):
        return "reserved_folder"
    if name.casefold() in RESERVED_FOLDERS:
        return "reserved_folder"
    return None


DOGGIES_DIR = Path(".doggies")
SESSIONS_DIR = DOGGIES_DIR / "sessions"
LOGS_DIR = DOGGIES_DIR / "logs"
#: 議事録の修正中の印の置き場。修正のターンが置いて正常に終われば消す。残っていれば中断を表し ``doctor`` が読む
#: （#1302 / #1999。読み書きの規則は ``services/inflight.py``）。議事録を動かす処理は、印が指す議事録を動かさない
#: （#3205）。ディスク上の名前は変えない（#3336）。
CORRECTION_INFLIGHT_DIR = DOGGIES_DIR / "chat" / "shepherd" / "correct" / "in-flight"
SETTINGS_FILE = DOGGIES_DIR / "settings.json"
