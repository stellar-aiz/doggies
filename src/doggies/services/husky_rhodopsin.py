"""同梱 ``rhodopsin``（PPTX → PNG の描画 CLI。stellar-aiz/rhodopsin）の供給と観測（#2900）。

``services/husky_office`` が office ツールとして扱う部品の中身。実体は CI がビルドして同梱する ``vendor/rhodopsin/``
（``paths.rhodopsin_vendor_dir()``）で、檻に見える名前は ``husky_office.ensure_office_shims`` が
office の shim で注入する。ここが持つのは「供給できるか（理由つき）」「版」「同梱フォントだけで
日本語を描けるか」の 3 つで、探索・shim・grant は ``husky_office`` の既存の口を使う。

``husky_office`` を module 先頭で import する（逆向きは関数内 import）。探索の述語・プローブの
形（``OfficeProbe`` と状態語彙）を 1 か所に保つため。
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

from doggies import paths
from doggies.services.husky_office import (
    _LAUNCH_TIMEOUT_SEC,
    _NO_RESPONSE_DETAIL,
    _PROBE_TIMEOUT_SEC,
    PROBE_CONVERT_FAILED,
    PROBE_LAUNCH_FAILED,
    PROBE_MISSING,
    PROBE_OK,
    RHODOPSIN,
    OfficeProbe,
    _cached_probe,
    _stat_token,
    _tool_filename,
    _visible_as_executable,
    find_office_tool,
    rhodopsin_setup_hint,
    shim_launcher_failed,
)

#: ``rhodopsin_unavailable`` の理由（preflight と doctor が同じ綴りを出す）。
RHODOPSIN_NOT_BUILT = "not_built"
RHODOPSIN_NOT_EXECUTABLE = "not_executable"
RHODOPSIN_UNSUPPORTED_PLATFORM = "unsupported_platform"
#: 実体は在るのに檻の中の名前（office の shim）が無い。host が置けなかった（Windows で起動口
#: ``doggies-shim.exe`` が同梱されていない等）か、まだ ``husky chat`` を開いていない。
RHODOPSIN_SHIM_NOT_PLACED = "shim_not_placed"
#: 配布対象の OS。ここ以外で実体が無いときの理由は ``unsupported_platform``（Linux でも ``make rhodopsin``
#: で置けば ``ready`` になる。欠落と「配布していない」を区別するだけで、Linux を禁じてはいない）。
_RHODOPSIN_SHIPPED_PLATFORMS = ("darwin", "win32")


def rhodopsin_binary_path() -> Path | None:
    """同梱 ``rhodopsin`` の実体。無い・実行できないなら ``None``（#2900）。

    置き場は ``paths.rhodopsin_vendor_dir()``（CI が置く ``vendor/rhodopsin/``。frozen は
    ``_internal/vendor/rhodopsin``）。``shim_launcher_path`` と同じく「配布同梱物 → 開発ビルド」だが、
    ``make rhodopsin`` は ``cargo build`` の成果物を同じ ``vendor/`` へ写すので探索点は 1 つで足りる。
    """
    candidate = paths.rhodopsin_vendor_dir() / _tool_filename(RHODOPSIN)
    return candidate if _visible_as_executable(candidate) else None


def rhodopsin_supplied() -> bool:
    """doggies が ``rhodopsin`` を供給できるか（#2900 の ``is_ready``）。shim の有無ではない。"""
    return rhodopsin_binary_path() is not None


def rhodopsin_missing_reason(binary: Path | None = None) -> str | None:
    """供給できないときの理由。供給できるなら ``None``。

    - ``unsupported_platform`` … 配布対象外の OS で実体が無い（CI は macOS arm64 / Windows x64 だけ
      ビルドする）。Linux の開発機でも ``make rhodopsin`` で置けば供給できる
    - ``not_executable`` … 実体のファイルは在るが実行ビットが無い（展開が途中で切れた等）
    - ``not_built`` … 実体が無い（配布物の同梱漏れ、開発機で ``make rhodopsin`` 未実行）
    """
    if (binary or rhodopsin_binary_path()) is not None:
        return None
    if (paths.rhodopsin_vendor_dir() / _tool_filename(RHODOPSIN)).is_file():
        return RHODOPSIN_NOT_EXECUTABLE
    if sys.platform not in _RHODOPSIN_SHIPPED_PLATFORMS:
        return RHODOPSIN_UNSUPPORTED_PLATFORM
    return RHODOPSIN_NOT_BUILT


def rhodopsin_unavailable_reason() -> str | None:
    """檻の中で ``rhodopsin`` を呼べない理由（``rhodopsin_missing_reason`` に ``shim_not_placed`` を足したもの）。

    呼べるなら ``None``。描画プローブと doctor husky（#2890 の ``rhodopsin_reason``）が同じ判定を使う。
    """
    return _resolve_rhodopsin()[0]


def _resolve_rhodopsin() -> tuple[str | None, Path | None, Path | None]:
    """``(呼べない理由, shim, 実体)``。理由が ``None`` なら shim と実体の両方がある。"""
    binary = rhodopsin_binary_path()
    if binary is None:
        return rhodopsin_missing_reason(binary), None, None
    target = find_office_tool(RHODOPSIN)
    if target is None:
        return RHODOPSIN_SHIM_NOT_PLACED, None, binary
    return None, target, binary


def rhodopsin_version_text() -> str | None:
    """``rhodopsin --version`` の 1 行目。測れなければ ``None``（例外を投げない）。"""
    binary = rhodopsin_binary_path()
    if binary is None:
        return None
    try:
        proc = subprocess.run(
            [str(binary), "--version"],
            cwd=tempfile.gettempdir(),
            capture_output=True,
            text=True,
            timeout=_LAUNCH_TIMEOUT_SEC,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    lines = (proc.stdout.strip() or proc.stderr.strip()).splitlines()
    return lines[0][:200] if proc.returncode == 0 and lines else None


def rhodopsin_status(found: Path | None) -> dict[str, object]:
    """``doctor env`` の ``rhodopsin`` 1 ツール分。``found`` は「供給できるか」で決まり、shim の有無ではない。

    shim は ``husky chat`` の host 側でしか置かれない。shim が置かれていれば
    描画プローブ（``render``）を添える。``ready`` と ``reason`` は preflight の ``rhodopsin_unavailable``
    と同じ綴り（#2900 AC-6）。
    """
    binary = rhodopsin_binary_path()
    status: dict[str, object] = {
        "path": str(found) if found else None,
        "origin": "doggies-shim" if binary is not None else None,
        "found": binary is not None,
        "ready": binary is not None,
        "reason": rhodopsin_missing_reason(binary),
        "hint": None if binary is not None else rhodopsin_setup_hint(),
        "binary": str(binary) if binary else None,
        "shim_placed": found is not None,
        "renderer": rhodopsin_version_text(),
    }
    if found is not None:
        status["render"] = probe_rhodopsin_render()
    return status


#: rhodopsin の描画プローブが描く 1 行。**日本語を含める**のが要件で、Latin だけだと檻の中で
#: システムフォントに頼る失敗（fat/slim 記録 2026-09-10 の「日本語が丸ごと消える」）を検知できない。
_RHODOPSIN_PROBE_TEXT = "rhodopsin 描画プローブ ABC 123"
_RHODOPSIN_PROBE_CACHE_NAME = "doggies-rhodopsin-probe.json"
#: Windows のアプリ制御（スマート アプリ コントロール / WDAC）が未署名の exe の起動を止めたときのエラー
#: （``ERROR_SYSTEM_INTEGRITY_POLICY_VIOLATION``。#3072）。shim 自身が止められると ``OSError.winerror`` に、
#: shim が起動する実体が止められると shim の stderr（Rust の ``io::Error`` の表示）に現れる。起動できない
#: （``launch_failed``）のうち、これだけは detail で原因を名指す。
_WINERROR_APP_CONTROL_BLOCKED = 4551
_SHIM_SPAWN_BLOCKED_MARK = f"(os error {_WINERROR_APP_CONTROL_BLOCKED})"
_APP_CONTROL_BLOCKED_NOTE = (
    "Windows のアプリ制御（スマート アプリ コントロール / WDAC）が起動を止めた。"
    "doggies の Windows 用 exe は未署名なので、これらが有効だと止められる"
)


def _rhodopsin_probe_font() -> Path:
    """プローブに渡す同梱フォント（Husky PDF 用の Noto Sans JP。``src/doggies/fonts/husky``）。

    ``--no-system-fonts`` で測るのが要点: 檻の中ではシステムフォントの read を許していないので、
    システムフォントに頼る描画は本番で黙って文字を落とす。同梱フォントだけで描けることを測る。
    """
    from doggies.assets import husky_pdf_fonts_dir

    return husky_pdf_fonts_dir() / "NotoSansJP-Regular.ttf"


def _build_rhodopsin_probe_fixture(dest: Path) -> None:
    """日本語 1 行の .pptx を実行時生成する。

    同梱資産にしないのは ``assets.own_asset_roots()`` を触らずに済ませるため（宣言を増やすと
    その列挙漏れが次の障害になる。#1621 / #1897）。``python-pptx`` は core 依存なので常に在る。

    書体は Latin（``a:latin``）と East Asian（``a:ea``）の**両方**を同梱フォントに向ける。``a:ea`` を
    省くと既定テンプレートのテーマ書体（ＭＳ Ｐゴシック）が要求され、``--no-system-fonts`` の
    rhodopsin は FONT_NOT_FOUND で止まる（2026-11-01 実測）。プローブが測りたいのは「同梱フォント
    だけで日本語を描けるか」であって、テーマ書体の有無ではない。
    """
    from pptx import Presentation
    from pptx.oxml.ns import qn
    from pptx.util import Inches, Pt

    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    frame = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(8), Inches(2)).text_frame
    run = frame.paragraphs[0].add_run()
    run.text = _RHODOPSIN_PROBE_TEXT
    run.font.name = "Noto Sans JP"
    run.font.size = Pt(24)
    rpr = run.font._element  # noqa: SLF001 — python-pptx は a:ea の API を持たない（``a:rPr`` 要素そのもの）
    latin = rpr.find(qn("a:latin"))
    latin.addnext(rpr.makeelement(qn("a:ea"), {"typeface": "Noto Sans JP"}))
    prs.save(str(dest))


def probe_rhodopsin_render(*, use_cache: bool = True) -> OfficeProbe:
    """``rhodopsin`` が**実際に日本語を描けるか**（#2900）。``ok`` / ``missing`` / ``launch_failed`` /
    ``convert_failed``。

    shim を bare 名ではなく解決したパスで起動し、1 枚の
    .pptx を ``--no-system-fonts --font-file <同梱 Noto Sans JP>`` で PNG にする。``manifest.json`` が
    出て rc=0 なら ``ok``。shim か実体を起動できなければ ``launch_failed``（描けないのとは直し方が違う。
    Windows のアプリ制御による拒否は detail が名指す。#3072）。起動して描けなければ ``convert_failed`` に
    rc と stderr の先頭を残す。
    **例外を投げない。** 鍵は shim と実体の stat（実体を入れ直せば測り直す）。
    """
    reason, target, binary = _resolve_rhodopsin()
    if target is None or binary is None:
        return OfficeProbe(state=PROBE_MISSING, fonts=[], detail=reason)

    cache_path = Path(tempfile.gettempdir()) / _RHODOPSIN_PROBE_CACHE_NAME
    key = "|".join([_stat_token(target), _stat_token(binary), _stat_token(_rhodopsin_probe_font())])
    return _cached_probe(cache_path, key, lambda: _run_rhodopsin_probe(target), use_cache=use_cache)


def _launch_failed(what: str, *, app_control: bool) -> OfficeProbe:
    note = f"{_APP_CONTROL_BLOCKED_NOTE}: " if app_control else ""
    return {"state": PROBE_LAUNCH_FAILED, "fonts": [], "detail": f"起動できない: {note}{what}"}


def _run_rhodopsin_probe(target: Path) -> OfficeProbe:
    with tempfile.TemporaryDirectory(prefix="doggies-rhodopsin-probe-") as raw:
        work = Path(raw)
        src, outdir = work / "probe.pptx", work / "out"
        try:
            _build_rhodopsin_probe_fixture(src)
        except Exception as exc:  # noqa: BLE001
            return {"state": PROBE_CONVERT_FAILED, "fonts": [], "detail": f"fixture 生成に失敗: {exc}"}
        argv = [
            str(target),
            str(src),
            "--out",
            str(outdir),
            "--width",
            "320",
            "--no-system-fonts",
            "--font-file",
            str(_rhodopsin_probe_font()),
        ]
        try:
            proc = subprocess.run(
                argv, cwd=str(work), capture_output=True, text=True, timeout=_PROBE_TIMEOUT_SEC, check=False
            )
        except subprocess.TimeoutExpired:
            return {"state": PROBE_CONVERT_FAILED, "fonts": [], "detail": _NO_RESPONSE_DETAIL}
        except OSError as exc:
            # winerror は str(exc) に出ない環境もあるので、そのまま名前で残す。
            winerror = getattr(exc, "winerror", None)
            cause = f"winerror={winerror} {exc}" if winerror is not None else str(exc)
            return _launch_failed(f"{target}（{cause}）", app_control=winerror == _WINERROR_APP_CONTROL_BLOCKED)
        detail = f"rc={proc.returncode}"
        if proc.stderr.strip():
            detail += f" stderr={proc.stderr.strip()[:400]}"
        if shim_launcher_failed(proc.returncode, proc.stderr):
            # shim は起動したが、shim が実体を起動できなかった（実体は動いていない）。
            blocked = _SHIM_SPAWN_BLOCKED_MARK in proc.stderr
            return _launch_failed(f"shim {target} が起動する実体: {detail}", app_control=blocked)
        rendered = proc.returncode == 0 and (outdir / "manifest.json").is_file()
        return {"state": PROBE_OK if rendered else PROBE_CONVERT_FAILED, "fonts": ["Noto Sans JP"], "detail": detail}
