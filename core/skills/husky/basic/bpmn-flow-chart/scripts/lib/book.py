"""業務構造ブックを読み、図にするためのモデルにする。

read_sheets はセルをそのまま行番号つきで返す（形の検査はこれを見る）。
to_model は形の検査で止まらなかったブックを前提に、L1・L2・ノード・線のモデルを組む。
"""

from collections import defaultdict
from pathlib import Path

import openpyxl


def _text(v):
    """セルの値を文字列にそろえる。空白だけのセルは空とみなす。"""
    return "" if v is None else str(v).strip()


def read_sheets(path: Path) -> dict:
    """シート名 → {"header": [...], "rows": [(行番号, {列名: 値})]}。空の行は飛ばす。"""
    wb = openpyxl.load_workbook(path, read_only=True)
    try:
        out = {}
        for ws in wb.worksheets:
            it = ws.iter_rows(values_only=True)
            header = [_text(h) for h in next(it, ())]
            while header and not header[-1]:
                header.pop()
            rows = []
            for i, r in enumerate(it, start=2):
                vals = [_text(v) for v in r]
                if any(vals):
                    vals += [""] * (len(header) - len(vals))
                    rows.append((i, dict(zip(header, vals))))
            out[ws.title] = {"header": header, "rows": rows}
        return out
    finally:
        wb.close()


def to_model(sheets: dict) -> dict:
    overview = defaultdict(list)
    for _, r in sheets["概要"]["rows"]:
        overview[r["項目"]].append(r["値"])

    l1s, l2s = {}, {}
    for row, r in sheets["L2業務プロセス"]["rows"]:
        if not r["ノードID"]:
            code = r["L1コード"]
            l1s.setdefault(code, {"code": code, "name": r["L1業務名"], "l2": []})
            l1s[code]["l2"].append(r["L2 ID"])
            l2s[r["L2 ID"]] = {
                "id": r["L2 ID"], "l1": code, "name": r["L2業務プロセス名"], "trigger": r["トリガと成果"],
                "span": r["時間スパン"], "conf": r["確度"], "gap": r["確定していないこと"], "row": row,
                "nodes": [], "flows": [],
            }
        else:
            l2s[r["L2 ID"]]["nodes"].append({
                "id": r["ノードID"], "label": r["内容"], "kind": r["種別"], "participant": r["参加者"],
                "lane": r["レーン"], "system": r["システム"], "conf": r["確度"],
                "gap": r["確定していないこと"], "note": r["注記"], "row": row,
            })
    seen = set()
    for row, r in sheets["フロー"]["rows"]:
        key = (r["L2 ID"], r["元"], r["先"])
        if key in seen:  # 同じ線の 2 行目以降は描かない（形の検査が警告を出している）
            continue
        seen.add(key)
        l2s[r["L2 ID"]]["flows"].append({
            "src": r["元"], "dst": r["先"], "kind": r["種別"], "label": r["条件・内容"],
            "default": r["既定"] == "○", "conf": r["確度"], "row": row,
        })
    rels = [{"src": r["元"], "dst": r["先"], "label": r["渡すもの"], "conf": r["確度"],
             "gap": r["確定していないこと"], "row": row} for row, r in sheets["L1業務間の関係"]["rows"]]
    return {"overview": dict(overview), "l1s": l1s, "l2s": l2s, "rels": rels}
