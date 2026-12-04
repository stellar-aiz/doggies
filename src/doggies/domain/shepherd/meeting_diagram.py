"""会議の図解 HTML の検査と保存（#2536 / #2540）。

図解は LLM が ``meeting-diagram`` skill に従って HTML 全文を書く（``/diagram`` と同じ自由度）。
その代わり、保存の前に host がここで決定論の検査を掛け、1 つでも外れたら書き出さない（憲章 4）。
検査は「開いた端末で何も動かない・外へ取りに行かない・図解の形をしている」の 3 点に絞る。
見た目の良し悪しは見ない（skill の規則と人の目に任せる）。

``run_pdf_step``（``session.py``）と同じく、event を queue へ流さずリストで返す。図解の LLM は
confined 子で回り、檻から親へ返せるのは exit code と sidecar だけなので、保存と event の描画は
親（``commands/shepherd/post_meeting_diagram.py``）が受け持つ。失敗はすべて soft-fail で、議事録の結末を
反転させない。
"""

from __future__ import annotations

import os
import re
from html.parser import HTMLParser
from pathlib import Path

from doggies.domain.shepherd.events import PostMeetingStepFailed, PostMeetingStepStarted
from doggies.domain.shepherd.session import _record_runlog, _strip_code_fence
from doggies.paths import is_link

STEP = "meeting_diagram"

#: 胴の図の枚数。skill は 2〜7 枚を指示する。検査の下限を 1 にしているのは、1 枚しか返らなかった
#: ときに図解を丸ごと捨てないための緩め（#2536）。
MIN_FIGURES = 1
MAX_FIGURES = 7

# 外れた項目の名前。RunLog・警告文・doctor が同じ綴りで読む。
NOT_HTML_DOCUMENT = "not_html_document"
FORBIDDEN_TAG = "forbidden_tag"
EVENT_HANDLER_ATTRIBUTE = "event_handler_attribute"
EXTERNAL_REFERENCE = "external_reference"
FIGURE_COUNT = "figure_count"

# 実行やページ外への遷移・読み込みを起こせるタグ。SVG のアニメーション系は属性（href や on*）を
# 後から書き換えられるので、属性の検査をすり抜ける。図解の template と部品はどれも使わない。
_FORBIDDEN_TAGS = frozenset(
    {
        "script",
        "link",
        "iframe",
        "frame",
        "frameset",
        "object",
        "embed",
        "base",
        "form",
        "animate",
        "set",
        "animatemotion",
        "animatetransform",
        "foreignobject",
    }
)
# 値が URL として解釈される属性。ページ内参照（``#...``）だけを許す。
_URL_ATTRIBUTES = frozenset(
    {"src", "href", "xlink:href", "action", "formaction", "poster", "srcset", "background", "data", "ping"}
)
_DOCTYPE_RE = re.compile(r"\A<!doctype\s+html\s*>", re.IGNORECASE)
_HTML_END_RE = re.compile(r"</html\s*>\Z", re.IGNORECASE)
_CSS_URL_RE = re.compile(r"url\(\s*['\"]?\s*([^)'\"\s]*)", re.IGNORECASE)
_CSS_IMPORT_RE = re.compile(r"@import\b", re.IGNORECASE)
#: 保存する HTML に host が差し込む Content-Security-Policy。上の検査は正規表現と parser による
#: 近似で、CSS のエスケープなどの書き方次第ですり抜けうる。ブラウザが強制するこの方針を最後の
#: 防壁にし、script の実行とページ外からの読み込みを書き方によらず止める。
CONTENT_SECURITY_POLICY = (
    '<meta http-equiv="Content-Security-Policy" '
    "content=\"default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:\">"
)


class _Scanner(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.violations: set[str] = set()
        self.html_tags = 0
        self.figures = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "html":
            self.html_tags += 1
        if tag in _FORBIDDEN_TAGS or (tag == "meta" and any(name == "http-equiv" for name, _ in attrs)):
            self.violations.add(FORBIDDEN_TAG)
        for name, value in attrs:
            if name.startswith("on"):
                self.violations.add(EVENT_HANDLER_ATTRIBUTE)
            elif name in _URL_ATTRIBUTES and not (value or "").strip().startswith("#"):
                self.violations.add(EXTERNAL_REFERENCE)
            elif name == "style" and value and _css_has_external_reference(value):
                self.violations.add(EXTERNAL_REFERENCE)
        if tag == "figure" and "fig" in (dict(attrs).get("class") or "").split():
            self.figures += 1

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)


def _css_has_external_reference(css: str) -> bool:
    if _CSS_IMPORT_RE.search(css):
        return True
    return any(not ref.startswith("#") for ref in _CSS_URL_RE.findall(css))


def check_meeting_diagram(response: str) -> tuple[str, tuple[str, ...]]:
    """LLM の応答を検査し、``(保存する HTML, 外れた項目の名前)`` を返す。項目が空なら合格。

    応答全体がコードフェンスで囲まれていれば剥がす（議事録の ``_strip_code_fence`` と同じ扱い）。
    前後に説明文があるものは HTML 文書 1 つとはみなさない。
    """
    html = _strip_code_fence(response).strip()
    violations: set[str] = set()
    if not (_DOCTYPE_RE.search(html) and _HTML_END_RE.search(html)):
        violations.add(NOT_HTML_DOCUMENT)
    if _css_has_external_reference(html):
        # ``<style>`` の中身は parser の属性検査に乗らないので、本文全体で url() と @import を見る。
        violations.add(EXTERNAL_REFERENCE)
    scanner = _Scanner()
    scanner.feed(html)
    scanner.close()
    violations |= scanner.violations
    if scanner.html_tags != 1:
        violations.add(NOT_HTML_DOCUMENT)
    if not MIN_FIGURES <= scanner.figures <= MAX_FIGURES:
        violations.add(FIGURE_COUNT)
    return _with_content_security_policy(html) + "\n", tuple(sorted(violations))


def _with_content_security_policy(html: str) -> str:
    """先頭の ``<!doctype html>`` の直後（``<html>`` より前）に host の CSP を差し込む。

    ``<head>`` を文字列で探して差し込むと、LLM がその前にコメント等で ``<head>`` を書いたとき CSP が
    コメントの中に入り効かない。doctype は文書の先頭にあることを検査で強制しているので、その直後には
    LLM の書いたものが割り込めない。ブラウザはこの位置の ``<meta>`` を ``<head>`` の中身として扱う。
    doctype が無い応答は検査で落ちて保存されないので、そのまま返す。
    """
    doctype = _DOCTYPE_RE.search(html)
    if doctype is None:
        return html
    return html[: doctype.end()] + CONTENT_SECURITY_POLICY + html[doctype.end() :]


def count_figures(html: str) -> int:
    scanner = _Scanner()
    scanner.feed(html)
    scanner.close()
    return scanner.figures


def meeting_diagram_path(minutes_path: Path, project_dir: Path) -> Path | None:
    """議事録 ``1_Communication/Minutes/{stem}.md`` に対応する図解の書き先。議事録が想定の場所に無ければ ``None``。

    書き先は ``1_Communication/Materials/{stem}/{stem}.html``。会議ごとのフォルダ名もファイル名も議事録の
    stem と揃える（#2536）。議事録の場所を確かめるのは、パスが confined 子の sidecar 由来で、host が
    project の外へ書き出さないようにするため（#2540 意思決定 D3）。
    """
    minutes_dir = (project_dir / "1_Communication" / "Minutes").resolve()
    resolved = minutes_path.resolve()
    if (
        not minutes_dir.is_relative_to(project_dir.resolve())
        or not resolved.is_relative_to(minutes_dir)
        or resolved.suffix != ".md"
        or not resolved.is_file()
    ):
        return None
    stem = resolved.stem
    return project_dir.resolve() / "1_Communication" / "Materials" / stem / f"{stem}.html"


def _is_safe_target(target: Path, project_dir: Path) -> bool:
    """書き先までの ``Materials`` / 会議ごとのフォルダ / ファイルがリンク（Windows のジャンクションを含む）でないか。

    project は confined 子が書ける場所なので、前の run の LLM がリンクを置いて host の書き込みを
    project の外へ向けられる。Windows ではジャンクションが権限なしで作れる（#3023）。
    ``1_Communication`` 自体のリンク（OneDrive 等への付け替え）は許す。
    """
    materials = target.parent.parent
    if any(is_link(path) for path in (materials, target.parent, target)):
        return False
    communication_dir = (project_dir / "1_Communication").resolve()
    return materials.resolve().parent == communication_dir


def _write_no_follow(target: Path, html: str) -> None:
    """``O_NOFOLLOW`` で開いて書く（検査と書き込みの間にリンクへ差し替えられても辿らない）。"""
    # stellar:debt(scope) Windows に O_NOFOLLOW は無く、検査後のジャンクションへの差し替えは辿る（#3023）。
    # upgrade: runlog.py と同じく CreateFileW(OPEN_REPARSE_POINT) で開く
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(target, flags, 0o644)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(html)


def save_meeting_diagram(
    response: str, minutes_path: Path, project_dir: Path
) -> "list[PostMeetingStepStarted | PostMeetingStepFailed]":
    """図解の応答を検査し、通れば議事録と同じ stem で書き出す。出た event を返す。

    フォルダは既にあればそのまま使い、中の他のファイルには触れない。書き先の 1 本だけは、議事録
    md と同じく既存でも上書きする（同じ session の再実行。#2540 意思決定 D4）。
    """
    events: list[PostMeetingStepStarted | PostMeetingStepFailed] = [PostMeetingStepStarted(STEP)]
    target = meeting_diagram_path(minutes_path, project_dir)
    if target is None:
        _record_runlog(
            "meeting_diagram_rejected",
            stage="post_meeting",
            level="warn",
            violations=["minutes_path_outside_minutes_dir"],
            minutes_path=str(minutes_path),
        )
        return [*events, PostMeetingStepFailed(STEP, "議事録の場所が想定外のため図解を保存しませんでした")]
    html, violations = check_meeting_diagram(response)
    if violations:
        _record_runlog(
            "meeting_diagram_rejected",
            stage="post_meeting",
            level="warn",
            violations=list(violations),
            response_chars=len(response),
        )
        return [*events, PostMeetingStepFailed(STEP, f"図解が検査を通りませんでした（{', '.join(violations)}）")]
    if not _is_safe_target(target, project_dir):
        _record_runlog(
            "meeting_diagram_rejected",
            stage="post_meeting",
            level="warn",
            violations=["unsafe_target_path"],
            path=str(target),
        )
        return [
            *events,
            PostMeetingStepFailed(
                STEP, "図解の保存先にリンク（シンボリックリンク・ジャンクション）があるため保存しませんでした"
            ),
        ]
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        _write_no_follow(target, html)
    except OSError as e:
        _record_runlog(
            "meeting_diagram_write_failed",
            stage="post_meeting",
            level="warn",
            error_kind=type(e).__name__,
            message=str(e),
            path=str(target),
        )
        return [*events, PostMeetingStepFailed(STEP, f"図解の保存に失敗しました: {e}")]
    _record_runlog("meeting_diagram_written", stage="post_meeting", path=str(target), figures=count_figures(html))
    return events
