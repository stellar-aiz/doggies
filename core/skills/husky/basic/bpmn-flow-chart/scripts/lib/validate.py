"""ブックの形の検査。

シートと列、空にできない列、選択肢、指している ID が実在するか、キーが重ならないかを見る。
どの違反も、人がブックで探せるように シート名・行番号・列名 を添えて返す。
業務の不変則（開始から終了まで辿れるか等）はここでは見ない。

止めるのは、そのまま描くと図が業務の中身を取り違えるか、そもそも描けない違反だけである
（シート・列が無い、ID・種別・確度が空か選択肢に無い、線の元・先が実在しない、ID が重なる）。
並びや書式の違い、文字だけの列の空欄、同じ線の 2 行は、警告にして描く。
ブックは列名で読むので、列やシートの並びは図に影響しない。
"""

import re

import schema


def _at(sheet, row, col=None):
    return f"シート「{sheet}」 行 {row}" + (f" 列「{col}」" if col else "")


def check_form(sheets: dict) -> tuple[list[str], list[str]]:
    """(止める違反, 警告) を返す。"""
    err: list[str] = []
    warn: list[str] = []
    ok = []
    names = [n for n in sheets if n in schema.SHEETS]
    for name, cols in schema.SHEETS.items():
        if name not in sheets:
            err.append(f"シート「{name}」がありません")
            continue
        header = sheets[name]["header"]
        missing = [c for c in cols if c not in header]
        extra = [c for c in header if c not in cols]
        for c in missing:
            err.append(f"{_at(name, 1, c)}：列がありません")
        for c in extra:
            warn.append(f"{_at(name, 1, c)}：決まりに無い列です（読まずに描きます）")
        if not missing and not extra and header != cols:
            warn.append(f"{_at(name, 1)}：列の並びが違います（正しくは {'、'.join(cols)}）")
        if not missing:
            ok.append(name)
    if names != [n for n in schema.SHEETS if n in sheets]:
        warn.append(f"シートの並びが違います（正しくは {'、'.join(schema.SHEETS)}）")

    for name in ok:
        for row, r in sheets[name]["rows"]:
            _check_cells(name, row, r, err, warn)
    if "概要" in ok:
        _check_overview(sheets["概要"]["rows"], warn)
    if "L2業務プロセス" in ok:
        nodes = _check_l2(sheets["L2業務プロセス"]["rows"], err, warn)
        if "フロー" in ok:
            _check_flows(sheets["フロー"]["rows"], nodes, err, warn)
    return err, warn


def _check_cells(name, row, r, err, warn):
    if name == "L2業務プロセス":
        required = schema.REQUIRED_NODE if r["ノードID"] else schema.REQUIRED_HEADING
    else:
        required = schema.REQUIRED[name]
    for c in required:
        if not r[c]:
            if (name, c) in schema.EMPTY_OK:
                warn.append(f"{_at(name, row, c)}：空です（空欄のまま描きます）")
            else:
                err.append(f"{_at(name, row, c)}：空にできません")
    for (sheet, c), choices in schema.CHOICES.items():
        if sheet == name and r[c] and r[c] not in choices:
            msg = f"{_at(name, row, c)}：選択肢に無い値「{r[c]}」（選べるのは {' / '.join(choices)}）"
            (warn if (sheet, c) in schema.CHOICE_OK else err).append(msg)


def _check_overview(rows, warn):
    seen = {}
    for row, r in rows:
        if r["項目"] in ("文書名", "L0 スコープ"):
            if r["項目"] in seen:
                warn.append(f"{_at('概要', row, '項目')}：「{r['項目']}」が行 {seen[r['項目']]} と重なっています（行 {seen[r['項目']]} を使います）")
            seen.setdefault(r["項目"], row)


def _check_l2(rows, err, warn) -> dict[str, set[str]]:
    """見出し行とノードの行の組み立てを確かめ、L2 ID → ノードID の集合を返す。"""
    sheet = "L2業務プロセス"
    heads: dict[str, tuple[int, str]] = {}
    l1names: dict[str, tuple[int, str]] = {}
    nodes: dict[str, set[str]] = {}
    for row, r in rows:
        code, lid, nid = r["L1コード"], r["L2 ID"], r["ノードID"]
        if code and not re.fullmatch(r"[A-Z]", code):
            warn.append(f"{_at(sheet, row, 'L1コード')}：英大文字 1 字で書きます（「{code}」）")
        if not nid:
            if lid in heads:
                err.append(f"{_at(sheet, row, 'L2 ID')}：見出し行「{lid}」が行 {heads[lid][0]} と重なっています")
                continue
            if code and lid and not lid.startswith(code):
                warn.append(f"{_at(sheet, row, 'L2 ID')}：L1コード「{code}」で始めます（「{lid}」）")
            if code and r["L1業務名"]:
                prev = l1names.setdefault(code, (row, r["L1業務名"]))
                if prev[1] != r["L1業務名"]:
                    warn.append(f"{_at(sheet, row, 'L1業務名')}：同じ L1コード「{code}」に行 {prev[0]} と違う名前「{r['L1業務名']}」（行 {prev[0]} の名前を使います）")
            heads[lid] = (row, code)
            nodes[lid] = set()
            continue
        if lid not in heads:
            err.append(f"{_at(sheet, row, 'L2 ID')}：この行より上に「{lid}」の見出し行がありません")
            continue
        if code != heads[lid][1]:
            warn.append(f"{_at(sheet, row, 'L1コード')}：見出し行（行 {heads[lid][0]}）の L1コード「{heads[lid][1]}」と違います（見出し行の側を使います）")
        if nid in nodes[lid]:
            err.append(f"{_at(sheet, row, 'ノードID')}：「{lid}」の中でノードID「{nid}」が重なっています")
        nodes[lid].add(nid)
    return nodes


def _check_flows(rows, nodes, err, warn):
    sheet = "フロー"
    seen: dict[tuple[str, str, str], int] = {}
    for row, r in rows:
        lid, src, dst = r["L2 ID"], r["元"], r["先"]
        if not (lid and src and dst):
            continue
        if lid not in nodes:
            err.append(f"{_at(sheet, row, 'L2 ID')}：L2業務プロセスに「{lid}」がありません")
            continue
        if not nodes[lid]:
            err.append(f"{_at(sheet, row, 'L2 ID')}：「{lid}」にはノードの行がありません")
            continue
        key = (lid, src, dst)
        if key in seen:
            warn.append(f"{_at(sheet, row)}：「{lid}」の {src} → {dst} が行 {seen[key]} と重なっています（行 {seen[key]} だけを描きます）")
        seen.setdefault(key, row)
        if r["種別"] == "順序":
            for c, v in (("元", src), ("先", dst)):
                if v not in nodes[lid]:
                    err.append(f"{_at(sheet, row, c)}：「{lid}」にノードID「{v}」がありません（順序の線はノードどうしをつなぎます）")
        elif r["種別"] == "メッセージ":
            if (src in nodes[lid]) == (dst in nodes[lid]):
                err.append(f"{_at(sheet, row)}：メッセージの線は、元か先の片方だけが「{lid}」のノードIDで、もう片方は外部の参加者名です（{src} → {dst}）")
