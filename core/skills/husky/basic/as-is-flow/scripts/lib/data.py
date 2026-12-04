# -*- coding: utf-8 -*-
"""正本データ（Layer 0）。

`src/data.toml` を読み、以下を供給する。ここから先の層（validate / render /
pages）はこのモジュールだけを見て業務の意味を知る。

  L0 / AREAS / FIGURES / GAPS   … 階層・図の一覧・残課題台帳
  STATES / STATE_LABEL          … L2 の状態（表示名・凡例の文言）
  MM / CAP / SRC                … 図ごとのメインメッセージ・説明・根拠の引用
  DUP_ROWS / TIME_ROWS / CROSS_ROWS … 5 章の表
  PROCS / PROC_AREA / FIGS / ... … 上記からの導出（二重管理しない）
"""

import tomllib

import paths

with open(paths.src("data.toml"), "rb") as _fp:
    _D = tomllib.load(_fp)

# ---- L0 / 根拠資料 ---------------------------------------------------
DOC_TITLE = _D["doc_title"]
L0 = _D["l0"]
L0_SHORT = _D["l0_short"]      # ①のマップに出す L0 の短縮表記（行の配列）

MINUTES = _D["minutes"]

# ---- L1 / L2 の階層 --------------------------------------------------
# 生成側の形（(L1 記号, L1 名, [L2 の dict]) のタプル列）に組み直す。
AREAS = [(a["code"], a["name"], [dict(p) for p in a["proc"]]) for a in _D["area"]]

# ---- 図の一覧と、図ごとの本文 ----------------------------------------
# data.toml では 1 枚の図に関する情報（見出し・メインメッセージ・説明・根拠）を
# 1 つの [[figure]] にまとめている。ここで従来の 4 つの構造に展開する。
_FIG_KEYS = ("id", "kind", "l2", "title", "span")
FIGURES = [{k: f[k] for k in _FIG_KEYS if k in f} for f in _D["figure"]]
MM = {f["id"]: f["message"] for f in _D["figure"] if "message" in f}
CAP = {f["id"]: f["caption"] for f in _D["figure"] if "caption" in f}
SRC = {f["id"]: [(s["quote"], s["ref"].format(**MINUTES)) for s in f["source"]]
       for f in _D["figure"] if "source" in f}

# ---- 残課題台帳 ------------------------------------------------------
GAPS = [dict(g) for g in _D["gap"]]

# ---- 5 章の表 --------------------------------------------------------
DUP_ROWS = [(r["info"], list(r["cells"]), r["procs"]) for r in _D["dup_row"]]
TIME_ROWS = [(r["fact"], r["value"], r["confidence"], r["ref"])
             for r in _D["time_row"]]
CROSS_ROWS = [(r["issue"], r["procs"], r["ref"]) for r in _D["cross_row"]]

# ---- 導出（ここから下は data.toml から機械的に決まる） ----------------
PROCS = {p["id"]: p for _c, _n, ps in AREAS for p in ps}
PROC_AREA = {p["id"]: (c, n) for c, n, ps in AREAS for p in ps}
FIGS = {f["id"]: f for f in FIGURES}
GAPMAP = {g["id"]: g for g in GAPS}
# 状態の表示名と凡例の文言は data.toml の [[state]] が正本（並びも保つ）。
# ここに書き写すと、呼称を変えたときに図と表と散文がずれる
STATES = [dict(x) for x in _D["state"]]
STATE_LABEL = {x["id"]: x["label"] for x in STATES}
CHAINS = [f["id"] for f in FIGURES if f["kind"] == "chain"]
FLOWS = [f["id"] for f in FIGURES if f["kind"] == "flow"]
L2_OF_FIG = {f["id"]: f.get("l2") for f in FIGURES if f["kind"] == "flow"}


def pid(l2):
    """L2 の表示用 ID。内部 ID から導出するので二重管理しない（A1 → A-1）。"""
    return l2[:1] + "-" + l2[1:]
