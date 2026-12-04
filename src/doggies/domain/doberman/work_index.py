"""作業の目次 ``.doggies/index/work/ALL_INDEX*.md`` を組み立てる（LLM 不使用、#3210・#3569）。

ファイルを読み書きしない純関数だけを持つ。同じ作業と ``TAG.md`` の集合からは同じバイト列を返す（生成日時を書かない、
改行は LF）。生成の印は議事録の目次と同じ（``minutes_index.MARK``）。

作業 1 件を 1 行で、作成日時の新しい順に載せる（日付の無い作業は最後。データ・議事録の目次と同じ形、#3500）：
``- 3_Work/<場所>/ | <作成日時> | <作業名> | 概要: … | 最新版: v3 | 前の作業: … | 後継: … | ルーチン: … |
<案件の項目>: … | 成果物: … | <TAG.md の状態>``。値の無い列は書かない。概要などの改行・``|`` は ``data_tag.cell`` で
1 行・全角にし、Markdown の記号はエスケープしない（検索する物）。場所・前の作業・後継・成果物の名前は
``data_tag.name_cell``（空白を詰めず、行の形を壊す文字だけを置き換える。名前のとおりに開ける）で、複数あれば
`` / `` でつなぐ（``/`` は名前に入らないので、`` / `` で割れば元に戻る）。成果物は最新版の ``outputs/`` の下（無ければ
最新版の直下）のファイルを ``MAX_OUTPUTS`` 個まで載せ、超えれば前置きに件数を書く。

日付で月・年のフォルダへ移した作業（``work_bury.py``）も、実際の場所（``3_Work/`` からの相対）で載せる。同じ名前が
複数の場所にあれば、場所ごとに 1 件ずつ載せる。前の作業（``continues``）はフォルダ名なので、その名前を持つ全ての
場所を載せる。後継は全作業の ``continues`` を逆にたどって決め、前の作業と同じ名前の作業が複数の場所にあれば、
どれにも同じ後継を載せる。``TAG.md`` の無い・欠けた・読めない作業も、機械で決まる列だけで載せ、最後の列に
その旨を書く。ページは ``index_page`` で分け、1 行が 1 枚に収まらない作業だけ、場所と作成日時以外の列を長い順に
切る（``index_page.fit``）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from doggies.domain.doberman import index_page
from doggies.domain.doberman.data_tag import cell, name_cell
from doggies.domain.doberman.minutes_index import MARK, PROJECT_FIELDS_KEY, _project_fields
from doggies.domain.doberman.project_fields import UNKNOWN_TEXT
from doggies.domain.doberman.work_tag import Shape, WorkTag

RELDIR = ".doggies/index/work"
#: 行の先頭に書く場所の前置き（``WorkEntry.place`` は ``3_Work/`` からの相対）。
WORK_PREFIX = "3_Work/"
MAX_OUTPUTS = 10  # 1 作業に載せる成果物の数
#: 1 枚に収まらない行の列を切ったときに、その列の末尾に付ける印。
TRUNCATED = "…（長いので以降を省きました。全文は作業フォルダにあります）"
_JOIN = " / "
#: ユースケースの目次が言葉を当てる範囲（``texts``、#3572）。
TEXTS_SCOPE = (
    "言葉は、各作業フォルダの場所（3_Work/ からの相対）と、作業名・TAG.md の概要・ルーチン・案件の項目、"
    "成果物の名前に当てている（全角と半角、大文字と小文字は区別しない）。"
)
_INTRO = (
    "doggies が 3_Work/ の各作業フォルダと TAG.md から機械で作った一覧です。1 行が 1 作業で、新しい順に並びます。"
    "探す言葉で検索し、当たった行の作業フォルダの TAG.md と成果物を開いてください。"
)
_PREFIX = re.compile(r"\d{8}_(?:\d{4}_)?")
_NOTES = {
    "missing": "TAG.md: まだありません（次の patrol で作ります）",
    "incomplete": "TAG.md: 項目が欠けています（次の patrol で埋めます）",
    "broken": "TAG.md: 読めません（次の patrol で元を退避して作り直します）",
    "unsupported": "TAG.md: 空の項目の書き方を読み取れないため、埋められません。値を書くか、その行を消してください",
    # 中身の無い作業には TAG.md を書かない（#3257）
    "empty": "中身がありません（TAG.md は、ファイルが入ってから作ります）",
    "empty_tagged": "中身がありません",
    # project_fields を書き足せない形（#3255。整備定義があるときだけ）
    "project_fields_inline": (
        "TAG.md: project_fields が 1 行で書かれているため、案件の項目を書き足せません。"
        "「名前: 値」の行に分けて書いてください"
    ),
    "project_fields_not_mapping": "TAG.md: project_fields が「名前: 値」の形ではないため、案件の項目を書き足せません",
}


@dataclass(frozen=True)
class WorkEntry:
    name: str  # 作業フォルダ名
    place: str  # 3_Work/ からの場所（``<名前>``・``YYYYMM/<名前>``・``YYYY/YYYYMM/<名前>``）
    shape: Shape
    tag: WorkTag | None  # TAG.md の状態。無ければ None
    empty: bool = False  # TAG.md 以外のファイルが無い


def _when(created_at: str | None) -> str:
    if not created_at:
        return "日付なし"
    return created_at[:10] + (f" {created_at[11:16]}" if len(created_at) > 10 else "")


def _places(places: list[str]) -> str:
    return _JOIN.join(name_cell(f"{WORK_PREFIX}{place}/") for place in places)


def _notes(entry: WorkEntry) -> list[str]:
    notes = []
    if entry.empty:
        notes.append(_NOTES["empty"] if entry.tag is None else _NOTES["empty_tagged"])
    elif entry.tag is None:
        notes.append(_NOTES["missing"])
    elif entry.tag.state == "unsupported" and entry.tag.reason in _NOTES:
        notes.append(_NOTES[entry.tag.reason])
    elif note := _NOTES.get(entry.tag.state):
        notes.append(note)
    if entry.tag is not None and entry.tag.invalid:
        notes.append(f"TAG.md の値が決まりに合いません: {', '.join(entry.tag.invalid)}（書き換えていません）")
    return notes


def _head(number: int) -> str:
    return f"---\ngenerated_by: {MARK}\npage: {number}\n---\n\n# 作業のタグの一覧（{number}）\n\n{_INTRO}\n\n"


def index_line(
    entry: WorkEntry,
    successors: list[str],
    places: dict[str, list[str]],
    extra: tuple[tuple[str, str], ...] = (),
) -> tuple[str, tuple[str, ...]]:
    """1 件の行と、切った列の名前（切らなければ空）。

    ``places`` は作業名 → 場所の一覧、``successors`` はこの作業の後継の場所。``extra`` は案件の整備定義の項目
    （キー, 表示名）で、``TAG.md`` の ``project_fields`` の下から定義の順に載せる（#3255。キーの無い項目は載せず、
    値が空の項目は「分からなかった」と載せる、#3295）。1 行は必ず 1 枚に収める。場所と作成日時は切らない（作業名は
    255 字までなので、合わせても 1 枚に収まる）。
    """
    fixed = [f"- {name_cell(f'{WORK_PREFIX}{entry.place}/')}", _when(entry.shape.created_at)]
    title = _PREFIX.sub("", entry.name, count=1) or entry.name
    columns = [("title", "", cell(title))]  # (列の内部の名前, 前置き, 値)。前置きは切らない
    values = entry.tag.values if entry.tag else {}
    if values.get("summary"):
        columns.append(("summary", "概要: ", cell(values["summary"])))
    if entry.shape.latest:
        columns.append(("latest", "最新版: ", name_cell(entry.shape.latest)))
    if previous := values.get("continues"):
        if previous in places:
            columns.append(("continues", "前の作業: ", _places(places[previous])))
        else:
            columns.append(("continues", "前の作業（見つかりません）: ", name_cell(f"{previous}/")))
    if successors:
        columns.append(("successors", "後継: ", _places(successors)))
    if values.get("routine"):
        columns.append(("routine", "ルーチン: ", cell(values["routine"])))
    if extra and entry.tag is not None:
        pairs, _ = _project_fields({PROJECT_FIELDS_KEY: entry.tag.project}, extra)
        columns += [(f"{PROJECT_FIELDS_KEY}.{key}", f"{cell(label)}: ", cell(value)) for key, label, value in pairs]
    if outputs := entry.shape.outputs:
        count = f"（{len(outputs)} 件中 {MAX_OUTPUTS} 件）" if len(outputs) > MAX_OUTPUTS else ""
        listed = _JOIN.join(name_cell(name) for name in outputs[:MAX_OUTPUTS])
        columns.append(("outputs", f"成果物{count}: ", listed))
    if notes := _notes(entry):
        columns.append(("tag_state", "", cell(" ".join(notes))))
    return index_page.fit(fixed, columns, index_page.line_limit(), TRUNCATED)


def texts(entry: WorkEntry, extra: tuple[tuple[str, str], ...] = ()) -> list[str]:
    """ユースケースの目次が言葉を当てる値（#3572）: 場所・作業名・概要・ルーチン・案件の項目・成果物の名前。

    成果物は行と同じく ``MAX_OUTPUTS`` 個まで。作成日時・最新版・前の作業・後継・``TAG.md`` の状態と、
    「分からなかった」の印（``UNKNOWN_TEXT``）には当てない。
    """
    values = entry.tag.values if entry.tag else {}
    found = [entry.place, _PREFIX.sub("", entry.name, count=1) or entry.name]
    found += [values[key] for key in ("summary", "routine") if isinstance(values.get(key), str) and values[key]]
    if extra and entry.tag is not None:
        pairs, _ = _project_fields({PROJECT_FIELDS_KEY: entry.tag.project}, extra)
        found += [value for _, _, value in pairs if value != UNKNOWN_TEXT]
    return found + list(entry.shape.outputs[:MAX_OUTPUTS])


def index_lines(
    entries: list[WorkEntry], extra: tuple[tuple[str, str], ...] = ()
) -> list[tuple[WorkEntry, str, tuple[str, ...]]]:
    """``(項目, 行, 切った列の名前)`` を作成日時の新しい順に（同じ日時は名前・場所の順）。"""
    ordered = sorted(entries, key=lambda e: (e.name, e.place))
    ordered = sorted(ordered, key=lambda e: e.shape.created_at or "", reverse=True)
    places: dict[str, list[str]] = {}
    successors: dict[str, list[str]] = {}
    for entry in ordered:
        places.setdefault(entry.name, []).append(entry.place)
        previous = entry.tag.values.get("continues") if entry.tag else None
        if previous and previous != entry.name:
            successors.setdefault(previous, []).append(entry.place)
    return [(entry, *index_line(entry, successors.get(entry.name, []), places, extra)) for entry in ordered]


def render_pages(entries: list[WorkEntry], extra: tuple[tuple[str, str], ...] = ()) -> list[bytes]:
    """目次の各ページのバイト列（1 枚目から）。作業が 1 件も無くても 1 枚目は作る。"""
    lines = [line for _, line, _ in index_lines(entries, extra)]
    return index_page.paginate(lambda number: _head(number).encode(), lines)
