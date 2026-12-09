"""業務構造ブックから業務フローの HTML を作る bpmn-flow-chart の回帰テスト（#2977）。

テストの中に置いたデータ（tests/fixtures/bpmn_flow_chart/経理部.json）から xlsx を作り、
同梱の build.py を本番と同じく subprocess で叩く。lib/ のモジュール名（layout・render 等）が
他のスキルと重なるので、lib を直接使う検査も別のプロセスで動かす。

作例の HTML を作り直すとき（意匠や配置を変えたとき）:
    uv run python tests/skills/test_bpmn_flow_chart.py
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import textwrap
from pathlib import Path

import openpyxl
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SKILL_DIR = REPO_ROOT / "core" / "skills" / "husky" / "basic" / "bpmn-flow-chart"
BUILD = SKILL_DIR / "scripts" / "build.py"
LIB = SKILL_DIR / "scripts" / "lib"
EXAMPLE = SKILL_DIR / "assets" / "examples" / "経理部" / "業務フロー.html"
SAMPLE = REPO_ROOT / "tests" / "fixtures" / "bpmn_flow_chart" / "経理部.json"
WORKBOOK_MD = REPO_ROOT / "core" / "skills" / "husky" / "basic" / "business-structuring" / "references" / "workbook.md"
OUT_NAME = "業務フロー.html"
# 子の標準出力を UTF-8 で読む（Windows の既定の cp932 だと日本語のログが読めない）
UTF8_ENV = {**os.environ, "PYTHONIOENCODING": "utf-8"}


def _sample() -> dict[str, list[list]]:
    return json.loads(SAMPLE.read_text(encoding="utf-8"))


def _write_book(folder: Path, data: dict[str, list[list]]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    wb = openpyxl.Workbook()
    default = wb.active
    assert default is not None
    wb.remove(default)
    for name, rows in data.items():
        ws = wb.create_sheet(name)
        for r in rows:
            ws.append(r)
    wb.save(folder / "業務構造.xlsx")
    return folder


def _build(folder: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", str(BUILD), "--dir", str(folder)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=UTF8_ENV,
        timeout=120,
        check=False,
    )


def _run_lib(code: str) -> subprocess.CompletedProcess[str]:
    """lib/ を import できる別のプロセスで code を動かす。"""
    prelude = f"import sys\nsys.path.insert(0, {str(LIB)!r})\nsys.path.insert(0, {str(BUILD.parent)!r})\n"
    return subprocess.run(
        [sys.executable, "-B", "-c", prelude + textwrap.dedent(code)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=UTF8_ENV,
        timeout=120,
        check=False,
    )


@pytest.fixture
def built(tmp_path) -> Path:
    folder = _write_book(tmp_path / "v1", _sample())
    r = _build(folder)
    assert r.returncode == 0, r.stdout + r.stderr
    return folder


def test_build_is_deterministic_and_matches_example(built):
    """AC-2: 同じブックから毎回同じ HTML ができ、同梱の作例と一致する。改行は LF、読み取り専用。"""
    out = built / OUT_NAME
    first = out.read_bytes()
    assert not out.stat().st_mode & stat.S_IWRITE
    r = _build(built)  # 同じ版で描き直すと、読み取り専用の前の HTML を置き換える
    assert r.returncode == 0, r.stdout + r.stderr
    assert out.read_bytes() == first
    assert b"\r" not in first
    assert first == EXAMPLE.read_bytes(), "作例が古い。モジュールの docstring の手順で作り直す"
    assert not list(built.glob("*.tmp"))


def test_build_logs_every_l2(built):
    """憲章 5: L2 ごとの図の有無と、検査の結果を標準出力に残す。"""
    r = _build(built)
    for lid in ("A1", "A2", "B1", "B2", "C1", "C2", "D1", "D2", "E1", "E2"):
        assert f"  {lid} " in r.stdout
    assert "形の検査：通過" in r.stdout
    assert "描画の検査：通過" in r.stdout


def _drop_sheet(data):
    del data["フロー"]
    return "シート「フロー」がありません"


def _drop_column(data):
    for row in data["L2業務プロセス"]:
        del row[9]  # 参加者
    return "シート「L2業務プロセス」 行 1 列「参加者」：列がありません"


def _bad_choice(data):
    data["フロー"][3][3] = "順番"  # 4 行目（見出しが 1 行目）の 種別
    return "シート「フロー」 行 4 列「種別」：選択肢に無い値「順番」"


def _unknown_node(data):
    data["フロー"][2][2] = "zz"  # 3 行目の 先
    return "シート「フロー」 行 3 列「先」：「A1」にノードID「zz」がありません"


def _empty_conf(data):
    data["フロー"][2][6] = None  # 3 行目の 確度。空のまま描くと「明示」に見える
    return "シート「フロー」 行 3 列「確度」：空にできません"


def _empty_node_kind(data):
    data["L2業務プロセス"][2][8] = None  # 3 行目（s1）の 種別。箱の形が決まらない
    return "シート「L2業務プロセス」 行 3 列「種別」：空にできません"


@pytest.mark.parametrize(
    "breaker", [_drop_sheet, _drop_column, _bad_choice, _unknown_node, _empty_conf, _empty_node_kind]
)
def test_form_errors_stop_without_html(built, breaker):
    """AC-23: 形が崩れたブックでは、シート名・列名・行番号を出して止まり、前の HTML を変えない。"""
    before = (built / OUT_NAME).read_bytes()
    data = _sample()
    expected = breaker(data)
    _write_book(built, data)
    r = _build(built)
    assert r.returncode == 1, r.stdout + r.stderr
    assert expected in r.stdout
    assert (built / OUT_NAME).read_bytes() == before


# 図の中身に影響しない違反は、警告にして HTML を書く（#3038）。
def _extra_column(data):
    for i, row in enumerate(data["フロー"]):
        row.append("メモ" if i == 0 else None)
    return "シート「フロー」 行 1 列「メモ」：決まりに無い列です"


def _column_order(data):
    for row in data["概要"]:
        row.reverse()
    return "シート「概要」 行 1：列の並びが違います"


def _sheet_order(data):
    rest = {k: data.pop(k) for k in list(data) if k != "フロー"}
    data.update(rest)  # フローを先頭にする
    return "シートの並びが違います"


def _bad_l1_code(data):
    for row in data["L2業務プロセス"][1:]:
        if row[0] == "A":
            row[0] = "AA"
    return "シート「L2業務プロセス」 行 2 列「L1コード」：英大文字 1 字で書きます（「AA」）"


def _heading(code: str, l1name: str, lid: str) -> list:
    """図の無い（未ヒアリングの）L2 の見出し行。"""
    row: list = [None] * 16
    row[:4], row[12] = [code, l1name, lid, "追加の業務"], "未ヒアリング"
    return row


def _l2_id_prefix(data):
    data["L2業務プロセス"].append(_heading("A", data["L2業務プロセス"][1][1], "Z9"))
    return "列「L2 ID」：L1コード「A」で始めます（「Z9」）"


def _node_code_mismatch(data):
    data["L2業務プロセス"][2][0] = "B"
    return "シート「L2業務プロセス」 行 3 列「L1コード」：見出し行（行 2）の L1コード「A」と違います"


def _l1_name_mismatch(data):
    data["L2業務プロセス"].append(_heading("A", "別の名前", "A9"))
    return "同じ L1コード「A」に行 2 と違う名前「別の名前」"


def _overview_twice(data):
    data["概要"].append(["文書名", "別の文書名"])
    return "シート「概要」 行 7 列「項目」：「文書名」が行 2 と重なっています"


def _flow_twice(data):
    data["フロー"].append(list(data["フロー"][2]))
    return f"シート「フロー」 行 {len(data['フロー'])}：「A1」の s1 → t1 が行 3 と重なっています"


def _empty_text(data):
    data["L1業務間の関係"][1][2] = None  # 2 行目の 渡すもの
    return "シート「L1業務間の関係」 行 2 列「渡すもの」：空です"


def _empty_lane(data):
    data["L2業務プロセス"][2][10] = None  # 3 行目（s1）の レーン
    return "シート「L2業務プロセス」 行 3 列「レーン」：空です"


def _bad_default(data):
    data["フロー"][2][5] = "はい"
    return "シート「フロー」 行 3 列「既定」：選択肢に無い値「はい」"


def _unknown_overview_item(data):
    data["概要"].append(["メモ", "自由に書いた行"])
    return "シート「概要」 行 7 列「項目」：選択肢に無い値「メモ」"


@pytest.mark.parametrize(
    "breaker",
    [
        _extra_column,
        _column_order,
        _sheet_order,
        _bad_l1_code,
        _l2_id_prefix,
        _node_code_mismatch,
        _l1_name_mismatch,
        _overview_twice,
        _flow_twice,
        _empty_text,
        _empty_lane,
        _bad_default,
        _unknown_overview_item,
    ],
)
def test_form_warnings_still_write_html(tmp_path, breaker):
    """#3038 AC-1: 図の中身に影響しない違反は、行番号つきの警告を出して HTML を書き、ページの先頭にも出す。"""
    data = _sample()
    expected = breaker(data)
    folder = _write_book(tmp_path / "v1", data)
    r = _build(folder)
    assert r.returncode == 0, r.stdout + r.stderr
    warned = [ln for ln in r.stdout.splitlines() if ln.startswith("警告：")]
    assert any(expected in ln for ln in warned), r.stdout
    html = (folder / OUT_NAME).read_text(encoding="utf-8")
    assert f"検査の警告 {len(warned)} 件" in html


def test_duplicate_flow_is_drawn_once(tmp_path):
    """#3038 AC-5: 同じ線が 2 行あっても、線は 1 本だけ描く。"""
    data = _sample()
    data["フロー"].append(list(data["フロー"][2]))  # A1 の s1 → t1
    folder = _write_book(tmp_path / "v1", data)
    assert _build(folder).returncode == 0
    html = (folder / OUT_NAME).read_text(encoding="utf-8")
    a1 = html.split('<div class="canvas" data-l2="A1">', 1)[1].split("</svg>", 1)[0]
    assert a1.count('data-src="s1" data-dst="t1"') == 1


def test_crossing_line_is_marked(built):
    """#3038 AC-4: 線が別の箱を通っても HTML を書き、その線を色を変えて太く描き、ページの先頭に警告を出す。"""
    r = _run_lib(f"""
        import layout, build
        original = layout.layout_l2
        def pierced(l2):
            d = original(l2)
            if d.name == "A1":   # s1→t1 を t3 の箱の中に通す（両端は縁に乗ったまま）
                e = next(e for e in d.edges if e.id == "s1→t1")
                t3 = d.shapes["t3"]
                e.points = [e.points[0], (t3.x, e.points[0][1]), (t3.x, t3.y), e.points[-1]]
            return d
        layout.layout_l2 = pierced
        sys.exit(build.build(__import__("pathlib").Path({str(built)!r})))
    """)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "警告：D2 A1 線 s1→t1" in r.stdout
    html = (built / OUT_NAME).read_text(encoding="utf-8")
    assert 'class="seq crossing" marker-end="url(#arrow)" data-src="s1" data-dst="t1"' in html
    warned = [ln for ln in r.stdout.splitlines() if ln.startswith("警告：")]
    assert f"検査の警告 {len(warned)} 件" in html
    assert html.count(" crossing") == 1


def test_missing_book_exits_2(tmp_path):
    r = _build(tmp_path)
    assert r.returncode == 2
    assert "ブックを開けません" in r.stdout
    assert not (tmp_path / OUT_NAME).exists()


def _md_rows(text: str) -> list[list[str]]:
    return [[c.strip() for c in line.strip("|").split("|")] for line in text.splitlines() if line.startswith("| ")]


def test_schema_matches_workbook_md():
    """AC-22: business-structuring の workbook.md の列・選択肢と、読む側の schema.py が一致する。"""
    r = _run_lib("""
        import json, schema
        print(json.dumps({"sheets": schema.SHEETS,
                          "choices": [[f"{s}.{c}", list(v)] for (s, c), v in schema.CHOICES.items()]},
                         ensure_ascii=False))
    """)
    assert r.returncode == 0, r.stderr
    schema = json.loads(r.stdout)
    rows = _md_rows(WORKBOOK_MD.read_text(encoding="utf-8"))
    sheets = {row[0]: row[3].split("、") for row in rows if len(row) == 5 and row[0] in schema["sheets"]}
    assert list(sheets.items()) == list(schema["sheets"].items())

    from_schema = dict(schema["choices"])
    choices = {
        row[0]: row[1].split(" / ") for row in rows if row[0] in ("L2業務プロセス.種別", "フロー.種別", "フロー.既定")
    }
    assert len(choices) == 3
    for key, values in choices.items():
        assert from_schema[key] == values, key
    conf = next(row[1].split(" / ") for row in rows if row[0].startswith("確度"))
    for key in ("L1業務間の関係.確度", "L2業務プロセス.確度", "フロー.確度"):
        assert from_schema[key] == conf, key


# 配置の結果をわざと壊して、描画の検査が見つけるかを確かめる。
BREAK_LAYOUT = """
    import json
    import book, drawcheck, layout
    model = book.to_model(book.read_sheets(__import__("pathlib").Path({book!r})))
    d = layout.layout_l2(model["l2s"]["A1"])
    how = {how!r}
    if how == "endpoint":    # 購買部への線の端を、購買部の箱の外まで横にずらす
        e = next(e for e in d.edges if e.dst == "購買部")
        x, y = e.points[-1]
        e.points[-1] = (x - 200, y)
    elif how == "pierce":    # 順序の線を t3 の箱の中に通す
        e = next(e for e in d.edges if e.id == "s1→t1")
        t3 = d.shapes["t3"]
        e.points = [e.points[0], (t3.x, e.points[0][1]), (t3.x, t3.y), e.points[-1]]
    elif how == "overlap":   # t2 を t3 に重ねる
        d.shapes["t2"].x, d.shapes["t2"].y = d.shapes["t3"].x + 20, d.shapes["t3"].y + 10
    errors, warnings = drawcheck.check(d)
    print(json.dumps(dict(errors=errors, warnings=warnings), ensure_ascii=False))
"""


@pytest.mark.parametrize(
    ("how", "code", "where", "kind"),
    [
        ("endpoint", "D1", "線 t2→購買部", "errors"),
        ("pierce", "D2", "線 s1→t1（シート「フロー」 行 3）：「t3」の箱を通っています", "warnings"),
        ("overlap", "D3", "「t2」と「t3」", "errors"),
    ],
)
def test_drawcheck_finds_broken_layout(built, how, code, where, kind):
    """AC-24: 線の端のずれ・箱を通る線・重なった箱を、D1・D2・D3 として L2 と線の ID つきで見つける。
    D1・D3 は止める違反、D2 は警告（#3038）。"""
    r = _run_lib(BREAK_LAYOUT.format(book=str(built / "業務構造.xlsx"), how=how))
    assert r.returncode == 0, r.stderr
    found = json.loads(r.stdout)[kind]
    assert any(e.startswith(f"{code} A1") and where in e for e in found), found


def test_sample_layout_passes_drawcheck(built):
    """作例のブックの配置は、描画の検査を警告なしで通る。"""
    r = _build(built)
    assert "描画の検査：通過（図 3 枚、警告 0 件）" in r.stdout


@pytest.mark.parametrize(
    "pairs",
    [
        [("支払", "取引先"), ("取引先", "支払")],
        [("支払", "経費精算"), ("経費精算", "入金"), ("入金", "決算"), ("決算", "支払")],
    ],
)
def test_l1_cycles_build_and_are_deterministic(tmp_path, pairs):
    """往復や一周があっても、行ごとの図は警告なしで描ける。L1 どうしの行は両方の L1 の行に出る（#3064）。"""
    data = _sample()
    data["L1業務間の関係"] = [data["L1業務間の関係"][0]] + [
        [src, dst, f"やり取り{i}", "明示", None] for i, (src, dst) in enumerate(pairs)
    ]
    folder = _write_book(tmp_path / "v1", data)
    result = _build(folder)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "描画の検査：通過（図 3 枚、警告 0 件）" in result.stdout
    first = (folder / OUT_NAME).read_text(encoding="utf-8")
    l1s = {"支払", "経費精算", "入金", "決算", "固定資産"}
    for i, (src, dst) in enumerate(pairs):
        assert first.count(f">やり取り{i}</tspan>") == (src in l1s) + (dst in l1s)
    result = _build(folder)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (folder / OUT_NAME).read_text(encoding="utf-8") == first


L1_ROWS = """
    import json
    import book, drawcheck, layout
    model = book.to_model(book.read_sheets(__import__("pathlib").Path({book!r})))
    d = layout.layout_l1(model)
    print(json.dumps(dict(
        shapes={{s.id: [s.role, s.text] for s in d.shapes.values()}},
        edges=[[e.src, e.dst] for e in d.edges],
        check=drawcheck.check(d),
    ), ensure_ascii=False))
"""


def _l1_rows(folder: Path) -> dict:
    r = _run_lib(L1_ROWS.format(book=str(folder / "業務構造.xlsx")))
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_l1_rows_do_not_join_l1s_or_share_partners(tmp_path):
    """#3064 AC-1・AC-2・AC-4: L1 どうしを線で結ばず、相手は行ごとに別の箱にする。
    L1 → L1 の行は、元の行の出と先の行の入りに参照の箱として出る。検査の違反も警告も無い。"""
    folder = _write_book(tmp_path / "v1", _sample())
    got = _l1_rows(folder)
    shapes = got["shapes"]
    for src, dst in got["edges"]:
        assert [shapes[src][0], shapes[dst][0]].count("l1") == 1, (src, dst)
    buyers = [sid for sid, (role, text) in shapes.items() if text == "購買部"]
    assert sorted(buyers) == ["固定資産の入り1：購買部", "支払の入り2：購買部"]
    assert all(shapes[sid][0] == "outside" for sid in buyers)
    assert shapes["支払の出1：決算"] == ["ref", "決算"]
    assert shapes["決算の入り1：支払"] == ["ref", "支払"]
    assert got["check"] == [[], []]


def test_names_break_before_the_parenthesis():
    """#3064 AC-6: 相手や L1 の名前を、括弧の途中で折り返さない。"""
    r = _run_lib("""
        import json, render
        names = ["サンプル社（役員）", "取引先"]
        print(json.dumps([render.wrap_name(n, 92, 13) for n in names], ensure_ascii=False))
    """)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == [["サンプル社", "（役員）"], ["取引先"]]


def test_l1_without_relations_stays_as_its_own_row(tmp_path):
    """#3064 AC-3: どの行にも出てこない L1 は、L1 の箱だけの行として残る。"""
    data = _sample()
    data["L2業務プロセス"].append(_heading("F", "総務", "F1"))
    folder = _write_book(tmp_path / "v1", data)
    got = _l1_rows(folder)
    assert got["shapes"]["総務"] == ["l1", ""]
    assert not [e for e in got["edges"] if "総務" in e]
    assert got["check"] == [[], []]


def test_drawcheck_failure_exits_3_and_keeps_previous_html(built):
    """AC-24: 描画の検査で止まったら終了コード 3 で、HTML を書かず前の HTML を変えない。"""
    before = (built / OUT_NAME).read_bytes()
    r = _run_lib(f"""
        import layout, build
        original = layout.layout_l2
        def broken(l2):
            d = original(l2)
            x, y = d.edges[0].points[-1]
            d.edges[0].points[-1] = (x, y + 30)
            return d
        layout.layout_l2 = broken
        sys.exit(build.build(__import__("pathlib").Path({str(built)!r})))
    """)
    assert r.returncode == 3, r.stdout + r.stderr
    assert "描画の検査（配置の不具合）" in r.stdout
    assert "D1 A1 " in r.stdout
    assert (built / OUT_NAME).read_bytes() == before


def _skill_texts() -> dict[str, str]:
    return {
        p.relative_to(SKILL_DIR).as_posix(): p.read_text(encoding="utf-8")
        for p in SKILL_DIR.rglob("*")
        if p.is_file() and p.suffix in (".md", ".py", ".js", ".css", ".html")
    }


def test_skill_md_asks_before_fixing():
    """AC-25: 止まったら原因と直し方の案を示して許可を求め、許可を得てから直す。スキルのコードは直さない。"""
    skill = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    assert "直し方の案" in skill
    assert "許可を得てから" in skill
    assert "スキルの中のファイルは直さない" in skill
    assert '"${DOGGIES_BIN:-doggies}" tool exec --python' in skill


def test_does_not_know_the_legacy_flow_skill():
    """AC-20: 既存の業務フローのスキルの名前を一切出さない。"""
    for name, text in _skill_texts().items():
        assert "as-is-flow" not in text, name
        assert "asis-flow" not in text, name


def test_output_folder():
    """AC-14: 対象は {YYYYMMDD}_{HHMM}_業務構造/v{n}/outputs/ で、既存の *_現状業務フロー/ を使わない。"""
    texts = _skill_texts()
    assert "3_Work/{YYYYMMDD}_{HHMM}_業務構造/v{n}/outputs/業務構造.xlsx" in texts["SKILL.md"]
    for name, text in texts.items():
        assert "_現状業務フロー/" not in text, name


def test_build_leaves_no_bytecode(built):
    """AC-12: ビルドしてもスキルのフォルダに __pycache__ を作らない（install の内容が揺れる）。"""
    assert not list(SKILL_DIR.rglob("__pycache__"))


def test_continuation_follows_husky_rule():
    """#3307 AC-7: 複数あるだけで確認せず、Husky の規則を指す。新しい作業フォルダではブックを複製して描く。"""
    skill = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    assert "「作業の置き場と版」" in skill
    assert "どれを描くかをユーザーに確認する" not in skill
    assert "前の版・前のフォルダには書き込まない" in skill


def test_draws_into_the_outputs_of_the_version_work_start_returned():
    """#76 AC-5: 描く版は work start が決め、build.py にはその版の outputs/ を渡す。旧来の置き場は複製元にだけ使う。"""
    skill = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    assert 'work start name --summary "<概要>" -- "業務構造"' in skill
    assert '--dir "{folder}/{version}/outputs"' in skill
    assert "納品済みの版には描かず" in skill
    assert "旧来の置き場（`v{n}/業務構造.xlsx`。`outputs/` が無い）の版も複製元にしてよい" in skill


def test_redraw_in_outputs_replaces_the_copied_figure(tmp_path):
    """#76 AC-11: 複製した図のある outputs/ でブックを直して描き直すと、同じフォルダの図が新しいブックの内容になる。"""
    outputs = _write_book(tmp_path / "3_Work" / "20261021_1000_業務構造" / "v2" / "outputs", _sample())
    assert _build(outputs).returncode == 0
    before = (outputs / OUT_NAME).read_text(encoding="utf-8")
    data = _sample()
    rename = "経理部", "経理財務部"
    data["概要"] = [[c.replace(*rename) if isinstance(c, str) else c for c in row] for row in data["概要"]]
    _write_book(outputs, data)
    r = _build(outputs)
    assert r.returncode == 0, r.stdout
    after = (outputs / OUT_NAME).read_text(encoding="utf-8")
    assert after != before and "経理財務部" in after
    assert sorted(p.name for p in outputs.iterdir()) == ["業務フロー.html", "業務構造.xlsx"]


if __name__ == "__main__":
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        folder = _write_book(Path(tmp) / "v1", _sample())
        result = _build(folder)
        print(result.stdout, result.stderr)
        if result.returncode:
            sys.exit(result.returncode)
        EXAMPLE.parent.mkdir(parents=True, exist_ok=True)
        if EXAMPLE.exists():
            EXAMPLE.chmod(stat.S_IREAD | stat.S_IWRITE)
        shutil.copyfile(folder / OUT_NAME, EXAMPLE)
        EXAMPLE.chmod(stat.S_IREAD | stat.S_IWRITE)
        print(f"作例を作り直した: {EXAMPLE}")
