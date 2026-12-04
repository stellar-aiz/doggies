# -*- coding: utf-8 -*-
"""座標を自前で持つ図（凡例 2 枚とツリー 1 枚）。

BPMN のプロセス図は `<src>/flows/*.toml` の宣言から `lib/layout.py` が組む。
ここが持つのは **プロセス図ではない 3 枚**で、Lane も Sequence Flow も
持たないためレイアウトエンジンのモデル（Lane が y、位相順が x）が
当てはまらない。座標は各図の内容から算出する。
"""

import tokens
from data import AREAS, L0_SHORT, STATES, STATE_LABEL, pid
from render import D

# =====================================================================
#  ① 凡例（BPMN 記法 / 本書のメタ情報の 2 ブロック）
# =====================================================================

def fig_lg_bpmn():
    """BPMN 記法の凡例。参照され続ける図なので、幅を 1 画面に近いところで抑える。

    座標は手置き（この図は Lane も Sequence Flow も持たないので、layout.py の
    モデルが当てはまらない）。**文字サイズを上げるとラベルが伸びて隣に食い込む**
    ので、`validate.check_text_fit` と `check_caption_overlap` が外形を見ている。
    """
    W, CX = 1320, 660
    d = D(W, 816, "lg-bpmn")
    P = "lg"
    d.label(CX, 26, "本書で使用する BPMN 2.0 要素（これ以外は使わない）", cls="figtitle")
    # -- 参加者の器
    d.pool("p1", 40, 52, 560, [("役割 A（Lane）", 50), ("役割 B（Lane）", 50)],
           "参加者（Pool）")
    d.label(320, 170, "独立した制御を持つ参加者 1 者につき 1 つ。Lane はその中の役割の区分",
            cls="cap")
    d.blackbox("p2", 660, 52, 620, 62, "参加者")
    d.label(970, 132, "Black Box Pool：内部工程を記述しない参加者。", cls="cap")
    d.label(970, 152, "自 Pool とは Message Flow で結ぶ", cls="cap")
    # -- イベントとゲートウェイ
    ey = 242
    d.label(350, 198, "Start Event（開始。型を必ず指定する）", cls="caphead")
    for x, et, lab in [(100, "none", "None\n起動条件が未確認"),
                       (265, "timer", "Timer\n時刻・周期で起動"),
                       (430, "message", "Message\n他参加者の連絡で起動"),
                       (600, "conditional", "Conditional\n条件成立で起動")]:
        d.ev("e_" + et, x, ey, P, "start", et, lab)
    d.ev("e_mid", 780, ey, P, "mid", "message", "Intermediate\n応答待ち・通知")
    d.ev("e_end", 905, ey, P, "end", None, "End Event\n終了。成果ごとに置く")
    d.gate("g_x", 1050, ey, P, "xor", "Exclusive（排他）")
    d.gate("g_a", 1200, ey, P, "and", "Parallel（並行）")
    d.label(1125, ey + 48, "分岐と合流は同じ種類で対応させる", cls="cap")
    # -- アクティビティ
    ay = 392
    for x, k, lab in [(140, "user", "人がシステムを使う"),
                      (355, "manual", "人がシステムを使わない"),
                      (570, "service", "システムが自動で行う"),
                      (785, "abstract", "型が確定できない（暫定）")]:
        d.task("a_" + k, x, ay, {"user": "User Task", "manual": "Manual Task",
                                 "service": "Service Task",
                                 "abstract": "Abstract Task"}[k], P, kind=k)
        d.label(x, ay + 46, lab, cls="cap")
    d.call("a_call", 1055, ay, ["Call Activity"], P, "A2", w=200, h=64)
    d.label(1055, ay + 48, "中身が別の図で定義されるプロセスの呼び出し", cls="cap")
    # -- データと注記
    dy = 512
    d.store("s_ds", 150, dy, ["Data Store"])
    # 1 行に収めると図の外へ出るので 2 行に割る（サイズを上げたぶん）
    d.label(150, dy + 60, ["情報が留まる場所", "（システム・台帳・共有フォルダ）"], cls="cap")
    d.dobj("s_do", 400, dy, ["Data Object"])
    d.label(400, dy + 54, "工程を流れる文書", cls="cap")
    d.note("a_note", 845, dy, ["Text Annotation", "（図形では表せない補足。意味論を持たない）"],
           w=340, h=58)
    d.label(845, dy + 56, "フローの意味を注記に肩代わりさせない", cls="cap")
    # -- フロー
    for i, (cls, lab) in enumerate([
            ("f-seq", "Sequence Flow（作業の順序。Pool を跨がない）"),
            ("f-msg", "Message Flow（参加者どうしのやり取り。Pool を跨ぐときだけ使う）"),
            ("f-data", "Data Association（作業とデータの読み書き。向きで参照／更新を示す）"),
            ("dflt", "既定フロー（どの条件にも当てはまらなかったときの行き先。斜線マーカ）")]):
        y = 620 + i * 40
        if cls == "dflt":
            d.raw([(70, y), (205, y)], "f-seq")
            d.L["edge"].append(
                f"<line x1='99' y1='{y+9}' x2='113' y2='{y-9}' class='f-default'/>")
        else:
            d.raw([(70, y), (205, y)], cls)
        d.label(221, y, lab, cls="rowlab", anchor="start")
    d.label(CX, 786,
            "使わない要素：Inclusive / Complex / Event-based Gateway、Transaction、Compensation、"
            "Ad-hoc Sub-Process、Signal・Error・Escalation の各イベント。",
            cls="capfoot")
    d.name = "BPMN 凡例"
    return d


def fig_lg_meta():
    """本書のメタ情報の凡例。幅は lg-bpmn と揃える（同じ節に並ぶ 2 枚なので）。"""
    W, CX = 1320, 660
    d = D(W, 320, "lg-meta")
    P = "lg"
    d.label(CX, 26, "本書のメタ情報（BPMN の意味論ではなく、記述の確からしさを表す）",
            cls="figtitle")
    # 状態の呼称は data.toml の [[state]] から引く（①のマップと同じ語を使う）。
    # 「推定」だけは L2 の状態ではなく**フローと図形に付くメタ情報**なので、
    # ここが唯一の定義（残課題 ID を必ず持つ、という制約とセットの概念）。
    L = STATE_LABEL
    items = [
        (140, "norm", "task", L["fixed"], "出典に課題の明言がない", ["出典を本文に引用する"]),
        (385, "est", "task", "推定", "構造上必要だが出典に無い", ["必ず残課題 ID を持つ"]),
        (630, "issue", "task", L["issue"], "出典で問題と明言されている", ["出典を本文に引用する"]),
        (900, "gap", "call", L["gap"], "存在は分かるが工程が不明",
         ["L2 にのみ付く。③の図を持たず", "理由ページを持つ"]),
        (1180, "out", "call", L["out"], "スコープ外と合意済み", ["分界の根拠を書く"]),
    ]
    for x, tone, cat, name, mean, cons in items:
        if cat == "task":
            d.task("m_" + tone, x, 100, [name], P, kind="user", tone=tone,
                   gap="G-01" if tone == "est" else None, w=190, h=56)
        else:
            d.call("m_" + tone, x, 100, [name, "（L2 単位）"], P, "A1", tone=tone,
                   gap="G-09" if tone == "gap" else None, w=200, h=62)
        d.label(x, 156, mean, cls="sublab")
        d.label(x, 186, cons, cls="cap")
    d.label(CX, 248,
            "推定を禁じるのではない。推定してよいが、推定であることを表示し確認手段を添える。"
            "表示のない推定を残さない。", cls="capnote")
    d.label(CX, 274,
            "メタ情報は色と枠線の太さだけで表す。線種（破線＝Message Flow／点線＝Data Association）は"
            "独自の意味に転用しないため、", cls="capnote")
    d.label(CX, 298,
            "推定のフローは破線ではなく橙の実線で描く。", cls="capnote")
    d.name = "メタ情報の凡例"
    return d


# =====================================================================
#  ② 業務領域マップ（L1 とその配下の L2。左 → 右のツリー。順序の矢印は引かない）
# =====================================================================

def fig_map_l1():
    """①業務領域マップ。L1 とその配下の L2 のツリーを **左 → 右**に展開する。

        L0 ──┬── A. 顧客接点活動 ──┬── A-1 …
             │                      ├── A-2 …
             │                      └── A-3 …
             ├── B. 営業活動の記録 ─┬── B-1 …
             …

    左 → 右に展開するのは、この図が本書のカバレッジ表を兼ねるためである。
    上から下だと L1 が横に並び、L1 が増えるほど図幅が伸びて一望できなくなる。
    左 → 右なら L1 は縦に積まれ、伸びるのは高さだけで一覧性が落ちない。

    **座標は data.toml から算出する。** 列の幅はラベルの実寸から、行の位置は
    各 L1 が持つ L2 の個数から決まる。決め打ちにすると L1 を増やしたときに
    図から静かに落ち、出力は成立してしまう。
    """
    B, S = tokens.BOX, tokens.SPACE
    pad = tokens.METRIC["label_pad_x"]
    mg, gap = S["map_margin"], S["map_col_gap"]

    # ---- ラベル（幅の算出と描画で同じ文字列を使う。二重管理しない）------
    l0_lines = ["L0 スコープ"] + list(L0_SHORT)
    l1_labs = [f"{code}. {name}" for code, name, _ps in AREAS]
    procs = [p for _c, _n, ps in AREAS for p in ps]
    name_of = {p["id"]: f"{pid(p['id'])}　{p['name']}" for p in procs}
    state_of = {p["id"]: f"［{STATE_LABEL[p['state']]}］" for p in procs}

    def _wide(labs, cls, floor):
        """ラベルの実寸から列の幅を出す（トークンの値は下限）。"""
        fs = tokens.size(cls)
        return int(round(max([floor] + [tokens.text_w(t, fs) + pad for t in labs])))

    l0_w = _wide(l0_lines, "boxlab", B["map_l0_min_w"])
    l1_w = _wide(l1_labs, "boxlab", B["map_l1_min_w"])
    # L2 の箱は「ID＋名前」を左に、状態を右に置く。幅は両者の和で決まる
    l2_w = int(round(max([B["map_l2_min_w"]] + [
        tokens.text_w(name_of[q], tokens.size("l2lab"))
        + tokens.text_w(state_of[q], tokens.size("cap")) + 3 * pad / 2
        for q in name_of])))

    # ---- 凡例に出す状態：**この図に実際に現れたものだけ** ----------------
    # 該当が 0 個の状態を凡例に並べると、読み手は図の中に無い区分を探すことに
    # なる（「確定」がそれだった。①には 1 つも無い）。data.toml から数える
    # ので、状態が現れた／消えたときに凡例が黙って古くなることがない。
    present = [st for st in STATES if st["id"] in {p["state"] for p in procs}]

    x_l0 = mg
    x_l1 = x_l0 + l0_w + gap
    x_l2 = x_l1 + l1_w + gap
    x_leg = mg + S["map_legend_x"]
    x_legtext = x_leg + B["map_swatch_w"] + S["map_legend_pad"]
    # 図幅はツリーと凡例の**広いほう**で決める。凡例だけを見ずに幅を決めると、
    # 説明の文言を伸ばしたときに凡例が図の外へ出る（文字は切れて消える）
    w = max(x_l2 + l2_w + mg,
            int(x_legtext + mg + max(tokens.text_w(st["legend"],
                                                   tokens.size("rowlab"))
                                     for st in present)))
    cx = w // 2
    bus_l1 = x_l0 + l0_w + gap // 2          # L0 → L1 の母線（縦）
    bus_l2 = x_l1 + l1_w + gap // 2          # L1 → L2 の母線（縦・L1 ごと）

    # ---- 行の位置：L1 のグループを縦に積む ------------------------------
    step = B["map_l2_h"] + S["map_row_gap"]
    y_top = S["map_head_gap"]
    groups, y = [], y_top
    for code, name, ps in AREAS:
        gh = len(ps) * B["map_l2_h"] + (len(ps) - 1) * S["map_row_gap"]
        groups.append((code, name, ps, y, y + gh // 2))
        y += gh + S["map_group_gap"]
    tree_bot = y - S["map_group_gap"]

    y_legend = tree_bot + S["map_legend_gap"]
    # 図の下端は凡例の最終行。以前はここに注記 3 行を置いていたが本文から外した
    leg_bot = (y_legend + (len(present) - 1) * S["map_legend_row"]
               + B["map_swatch_h"])
    h = leg_bot + S["map_bottom"]

    d = D(w, h, "map-l1")
    d.label(cx, 26, "業務領域（L1）と業務プロセス（L2）", cls="figtitle")

    # ---- L0（左端。ツリー全体の高さの中央に置く）-----------------------
    y_l0 = (y_top + tree_bot) // 2 - B["map_l0_h"] // 2
    cy_l0 = y_l0 + B["map_l0_h"] // 2
    d.box(x_l0, y_l0, l0_w, B["map_l0_h"], l0_lines, cls="hbox l0", lab="boxlab")
    d.line(x_l0 + l0_w, cy_l0, bus_l1, cy_l0)
    d.line(bus_l1, groups[0][4], bus_l1, groups[-1][4])

    tone_cls = {"fixed": "hbox l2 fixed", "issue": "hbox l2 issue",
                "gap": "hbox l2 gap", "out": "hbox l2 out"}
    for code, name, ps, y0, cy in groups:
        # L0 の母線 → L1
        d.line(bus_l1, cy, x_l1, cy)
        d.box(x_l1, cy - B["map_l1_h"] // 2, l1_w, B["map_l1_h"],
              f"{code}. {name}", cls="hbox l1", lab="boxlab",
              anchor="start", pad=pad / 2)
        # L1 → その配下の L2（母線は L1 ごとに立てる）
        rows = [y0 + i * step + B["map_l2_h"] // 2 for i in range(len(ps))]
        d.line(x_l1 + l1_w, cy, bus_l2, cy)
        d.line(bus_l2, min(rows + [cy]), bus_l2, max(rows + [cy]))
        for pr, ry in zip(ps, rows):
            d.line(bus_l2, ry, x_l2, ry)
            d.box(x_l2, ry - B["map_l2_h"] // 2, l2_w, B["map_l2_h"],
                  name_of[pr["id"]], cls=tone_cls[pr["state"]], lab="l2lab",
                  proc=pr["id"], anchor="start", pad=pad / 2)
            d.label(x_l2 + l2_w - pad / 2, ry, state_of[pr["id"]],
                    cls="cap", anchor="end")

    # ---- 凡例と注記 ----------------------------------------------------
    # 1 状態 1 行で縦に積む。横 1 列だと 1 状態あたり 20 字ほどしか置けず、
    # 「課題（③の図を持つ）」のような、読んでも意味の分からない略記になる
    for i, st in enumerate(present):
        y = y_legend + i * S["map_legend_row"]
        d.box(x_leg, y, B["map_swatch_w"], B["map_swatch_h"], "",
              cls=tone_cls[st["id"]])
        d.label(x_legtext, y + B["map_swatch_h"] // 2, st["legend"],
                cls="rowlab", anchor="start")
    d.name = "業務領域マップ"
    return d


# =====================================================================
#  ②業務プロセス間の連携図 — シナリオごとに 1 枚。時間スパンを混ぜない
# =====================================================================

# 手置きのまま残す図。BPMN のプロセス図ではないので、layout.py の
# 「Lane が y を、Sequence Flow の位相順が x を決める」モデルが当てはまらない。
#   lg-bpmn / lg-meta … 記法とメタ情報のカタログ（フローを持たない）
#   map-l1            … 分類のツリー（左 → 右。順序を意味する矢印を引かない）
BUILDERS = {
    "lg-bpmn": fig_lg_bpmn, "lg-meta": fig_lg_meta, "map-l1": fig_map_l1,
}

_DCACHE = {}


def diag(fid):
    """図を 1 度だけ組み、ノード・フローのグラフを検査と描画で共有する。

    `<src>/flows/<fid>.toml` があればそれを正本として `lib/layout.py` に
    組ませる。無ければこのモジュールの `fig_*`（凡例・ツリー）を使う。
    """
    if fid not in _DCACHE:
        import flowbuild
        _DCACHE[fid] = (flowbuild.build(fid) if fid in flowbuild.MIGRATED
                        else BUILDERS[fid]())
    return _DCACHE[fid]


def svg(fid):
    d = diag(fid)
    return d.svg(d.name)


def tasks_of(fid):
    """図の中の Task（L3）の一覧。L2 の粒度検査と L3 個数の表示に使う。"""
    return [n for n, v in diag(fid).n.items() if v["cat"] == "task"]
