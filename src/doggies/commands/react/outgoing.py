"""チャットに出す文の検査（#177）。どの犬の答えにも、案内の文にも、人が直した文にも同じ検査をかける。

LLM は誘導される前提で、出してはいけない物を機械が断る。理由の名前ごとに、直し方の説明（:data:`REPAIR`。LLM に出し
直させるときに使う）を持つ。

- ``url``: チャットは URL を自動で開きに行くので、投稿しただけで埋め込まれた情報が外へ出る。ドメインに見える書き方も断る
- ``local_path``: 端末のパス。資料は名前で示す
- ``secret``: 鍵や token のように見える文字列
- ``broadcast``: 全員への呼びかけと、チャットの宛先の書式
- ``empty`` / ``too_long``

全角や見えない文字で検査を避けた形も同じに扱う。人が確かめた文とチャットに出る文を同じにするため、送る文は
:func:`visible` を通してから検査する。
"""

from __future__ import annotations

import re
import unicodedata

#: チャットに出す答えの字数の上限。
ANSWER_LIMIT = 1000

#: 資料の拡張子。``売上.v2.final.xlsx`` のように、最後がこれならファイルの名前、ほかはドメインとみなす。
_FILES = (
    "txt|csv|tsv|log|pdf|xls[xmb]?|ppt[xm]?|doc[xm]?|vsdx?|png|jpe?g|gif|svg|webp|heic|tiff?|bmp|json|js|xml|ya?ml"
    "|html?|msg|eml|ics|rar|sql|ipynb|mp[34]|m4a|wav"
)
#: ドメインの末尾にもある拡張子。後ろに ``/`` や ``?`` やポートが続くか、:data:`_SUBDOMAIN` の形なら URL とみなす。
_FILES_OR_DOMAINS = "md|zip|py|mov"
#: 点が 2 つ以上の名前のうち、ドメインとみなす形。途中が数字だけ（``2026.12.10.md``）か、日本語に続く英字
#: （``議事録.v2.md``）ならファイルの名前。
_SUBDOMAIN = (
    r"(?:[a-z0-9-]\.[a-z0-9-]*[a-z][a-z0-9-]*|[a-z][a-z0-9-]*\.[^\x00-\x7f][^\s./]*)"
    rf"\.(?:{_FILES_OR_DOMAINS})(?![a-z0-9])"
    # ``.zip`` と ``.mov`` は数字だけの名前も取得できるドメインなので、英字を含む名前が左に付けば断る。
    # 版の番号（``v1.2.zip``）は通す
    r"|(?<![a-z0-9-])(?!(?:[a-z0-9-]*-)?v[0-9]+\.)(?=[0-9-]*[a-z])"
    r"[a-z0-9-]+(?:\.[0-9]+)+\.(?:zip|mov)(?![a-z0-9])"
)
#: 空白を空けずに書いた項目の番号（``1.KPI``・``1.As-Is``）。ドメインと紛れるので、URL の検査の前に外す。大文字で始まる
#: 語だけ。``15.AI`` のように 2 桁までの数字だけのドメインは見分けられずに通る。
_NUMBERING = re.compile(
    r"(?<![^\s、。,:;()「」・【\[*])\d{1,2}\.(?=[A-Z][A-Za-z]*(?:-[A-Za-z]+)*(?![A-Za-z0-9./?#-]|:\d))", re.A
)
#: 日本語は空白を空けずに続くので、``\b`` と ``\w`` は ASCII だけで判断する（``re.A``）。
_REJECTIONS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "secret",
        re.compile(
            r"xox[a-z]-|xapp-|\bglpat-|\b[sr]k_(?:live|test)_|\bnpm_[A-Za-z0-9]{20}|\bsk-[A-Za-z0-9_-]{16}|\bgh[a-z]_[A-Za-z0-9]{16}|github_pat_|\bAKIA[0-9A-Z]{12}"
            r"|\bAIza[\w-]{20}|\beyJ[\w-]{10,}\.|-----BEGIN |[A-Za-z0-9+=]{40}"
            # AWS の秘密鍵。``/`` を含むので、大文字・小文字・数字が全部あるものだけを鍵とみなし、資料のパスと分ける
            r"|(?<![A-Za-z0-9/+])(?=[a-z0-9/+]*[A-Z])"
            r"(?=[A-Z0-9/+]*[a-z])(?=[A-Za-z/+]*[0-9])[A-Za-z0-9/+]{40}(?![A-Za-z0-9/+=])",
            re.A,
        ),
    ),
    (
        "url",
        re.compile(
            r"[a-z][a-z0-9+.-]*://|mailto:|\bwww\."
            rf"|[^\s./\\]\.(?!(?:[a-z0-9_-]+\.)*(?:{_FILES})(?![a-z0-9]))"
            rf"(?!(?:{_FILES_OR_DOMAINS})(?![a-z0-9]|[/?#]\S|:\d))[a-z]{{2}}"
            rf"|{_SUBDOMAIN}"
            # IP アドレス。1 桁が 4 つなら節の番号
            r"|\b(?!\d(?:\.\d){3}(?![\d/?#]|:\d))\d{1,3}(?:\.\d{1,3}){3}\b",
            re.I | re.A,
        ),
    ),
    (
        "local_path",
        re.compile(
            r"(?<![A-Za-z0-9_.\-])(?:/(?:Users|home|private|var|tmp|etc|opt|root|mnt|Volumes)/|~/|[a-z]:[\\/])|\\\\",
            re.I | re.A,
        ),
    ),
    ("broadcast", re.compile(r"@(?:here|channel|everyone|all)\b|<[!@#]", re.I | re.A)),
)
#: 理由の名前ごとの、直し方の説明（``{limit}`` は字数）。
REPAIR = {
    "empty": "空です",
    "too_long": "{limit} 字を超えています",
    "url": (
        "URL かドメイン名、またはそう見える書き方（Co.Ltd など）が入っています。資料は名前で示し、"
        "英字の間の点はなくすか、後ろに空白を入れます"
    ),
    "local_path": "端末のパスが入っています。資料は名前で示します",
    "secret": "鍵や token のように見える文字列が入っています",
    "broadcast": "チャットの宛先の指定が入っています",
}


#: 書式文字（Cf）のほかに、何も見えない字。
_BLANKS = frozenset("\u034f\u115f\u1160\u2800\u3164\uffa0")


def visible(text: str) -> str:
    """見えない文字を除いた文。人が確かめた文と、チャットに出る文を同じにする。

    絵文字をつなぐ ZWJ と、字の形を選ぶ異体字セレクタ（``葛󠄀`` など）は、意味のある位置の 1 つだけを残す。
    """
    kept: list[str] = []
    for c in text:
        before = unicodedata.category(kept[-1]) if kept else ""
        if c == "\u200d":
            keep = before in ("So", "Sk") or (bool(kept) and kept[-1] == "\ufe0f")
        elif c in "\ufe0e\ufe0f":
            keep = before[:1] in ("S", "P", "N")
        elif "\ufe00" <= c <= "\ufe0d" or "\U000e0100" <= c <= "\U000e01ef":
            keep = before == "Lo"
        else:
            keep = unicodedata.category(c) != "Cf" and c not in _BLANKS
        if keep:
            kept.append(c)
    return "".join(kept).strip()


def rejection(text: str, *, limit: int) -> str | None:
    """チャットに出せない文なら、その理由の名前。全角や見えない文字で検査を避けた形も同じに扱う。"""
    if not text.strip():
        return "empty"
    if len(text) > limit:
        return "too_long"
    # 全角の「：」は文の区切りで、ポートの前には来ない。半角にそろえる前に離す
    text = re.sub("：(?![/／])", "： ", text)
    plain = "".join(c for c in unicodedata.normalize("NFKC", text) if unicodedata.category(c) != "Cf")
    plain = _NUMBERING.sub("", plain)
    return next((reason for reason, pattern in _REJECTIONS if pattern.search(plain)), None)
