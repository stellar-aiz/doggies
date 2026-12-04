"""deck_tools.py — デッキの検品・レビュー用ツール（Claude が作業の前後に実行する）

使い方:
  python deck_tools.py titles  deck.pptx            # メッセージ（スライドタイトル）の縦読み
  python deck_tools.py notes   deck.pptx            # @doggies ステッカー（修正指示）をスライドの文脈つきで一覧
  python deck_tools.py lint    deck.pptx            # ルール違反の自動チェック
  python deck_tools.py lint    deck.pptx --external --before 元.pptx   # 【v5.3】外で作られた資料の検品（pptx_edit.py lint と同じ。08_edit_external_pptx.md）
  python deck_tools.py render  deck.pptx out_dir
                                                    # 全スライドを画像化（目視確認用、6枚ずつのシートも作る）
  python deck_tools.py ghost   storyline.md template.pptx out.pptx   # 骨子（表＋図の設計）からゴーストデッキを生成。設計はノートにも全文入る
  python deck_tools.py outline storyline.md --stage 1|2|3          # 【v5】人がレビューする1画面（①メッセージ ②論理・証明のしかた ③図のイメージ）
  python deck_tools.py check-design storyline.md [--stage 1|2|3]    # 【v5】骨子の段階ごとの検査。v4 の設計ブロックの骨子もそのまま検査する
                                                                    # 【v4】④作図の入口の検査（中身、チャートは数字・強調、メッセージ60字）
  python deck_tools.py design  storyline.md 4 [5 …|--all]           # 【v4】そのスライドの設計ブロックだけを出す（作図は1枚ずつこれを読む）
  python deck_tools.py coverage storyline.md deck.pptx              # 【v4.1】ゴーストの中身の数字・格子の見出しが本番に出ているかの照合
  python deck_tools.py pattern-code 3-9                             # 【v4.3】型の見本を作っているコードを出す（作図はこれを写して中身を差し替える）
  python deck_tools.py review-sheet storyline.md                    # 【v4.6】レビュー観点集から、スライドごとに当てはまる観点のチェック表を出す
  python deck_tools.py clear-notes deck.pptx out.pptx                # 対応済みの @doggies ステッカーを削除
  python deck_tools.py claims  deck.pptx [--all]                    # 完成報告に添える「言い切っていること」の一覧（判定はしない。人が見る）

ラフ画像【v5】: python rough.py --help（init / render / ghost / compare-all / coverage）

型の詳細:
  python deck_tools.py pattern 3-2 [4-10 …]                        # 05b_pattern_details.md から、その型の項だけを出す
  python deck_tools.py pattern-image 3-2 [4-10 …] [--out dir]      # 【v5.4】見本帳から、その型の枚だけを画像にする（pattern_images/型_3-2.jpg）

テンプレートとプロファイル（v3）:
  python deck_tools.py profile-init  template.pptx [out.toml]   # テンプレートから template_profile.toml の下書きを作る
  python deck_tools.py profile-check [profile.toml]             # 対応表がテンプレートと合っているかを検査する
  python deck_tools.py summary       [profile.toml]             # テンプレートの中身を、その場で読んで出す（保存しない）
  python deck_tools.py adopt 手持ち.pptx [--org 組織名] [--logo auto|logo.png|none] [--keep-art] [--out dir] [--color neg=7A1F2B …]
                                                                # 手持ちの見た目（色・フォント・ロゴ・組織名・大きさ）をスキルの骨組みに移す
  python deck_tools.py preview [out.pptx]                       # 色の役割とレイアウトを確かめる3枚（画像にして人に見せる）
  python deck_tools.py sync-notes 02_chart_patterns.pptx        # 見本のノートを 05b から作り直す
  python deck_tools.py reskin 02_chart_patterns.pptx [out.pptx] # 作り済みの PPTX（見本帳など）を今のテンプレートのマスターに載せ替える
  どのコマンドにも --profile 他社_profile.toml を付けると、別のテンプレートの対応表で動く（既定は同じフォルダの template_profile.toml）。
  レイアウト・枠・色は、テンプレートの実名ではなく役割名（body / message / emph …）で扱う。

v2 での追加（lint）:
  - タイトルの です／ます 終わり、タイトルの「N段階／Nつ／N論点…」と本文の番号・矢羽の数の食い違い、「ラベル：」の前置き（WARN）
  - 同じ書き出しのタイトルの連続（WARN）、表記ゆれの代表ペア（WARN）、AI臭ワード（WARN）
  - 【v3.3】見出しなしで6項目以上並ぶ箇条書き・4行以上の文章（WARN。03 §3）
  - メッセージに出てくる数字が本文に出てこない（INFO）
  - 強い言い切り・評価語（当社だけ・十分・限定的…）に、同じ1枚の数字・グラフ・表の根拠が無い（WARN。§9）
  各メッセージの先頭の §番号は 03_design_rules.md の節番号。
"""
import os, re, sys, glob, json, subprocess, tempfile, shutil
from pptx import Presentation
from pptx.util import Emu
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import template_profile as tp
import deck_log

EMU = 914400
PROFILE_PATH = None      # --profile で上書き
_PROF = None


def _prof():
    global _PROF
    if _PROF is None:
        _PROF = tp.load(PROFILE_PATH)
    return _PROF


def _lay_role(slide):
    """スライドのレイアウトの役割名（cover / body …）。対応表に無ければ None"""
    return tp.layout_role(_prof(), slide.slide_layout.name)


def _palette(prs):
    """このデッキのテーマから、役割に割り当てた色の値を読む（パレット外の色の判定用）"""
    pal = set(v.upper() for v in tp.resolve_colors(_prof(), tp.Facts(prs)).values())
    return pal | {"FFFFFF", "000000"}
# ---- v2: 内容のチェックに使う辞書（自社の流儀に合わせて足し引きしてよい） ----
DESU_END = re.compile(r"(です|ます|でした|ました|でしょう)[。．]?$")
LABEL_PREFIX = re.compile(r"^[^、。：:]{2,12}[：:]")
COUNT_IN_TITLE = re.compile(r"([0-9０-９一二三四五六七八九十]+)\s*(段階|ステップ|フェーズ|つの|本の柱|本柱|論点|要因|施策|打ち手|原則|ポイント|条件)")
KANJI_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
# 表記ゆれの代表ペア（両方が同じデッキに出たら WARN）
YURE_PAIRS = [("ユーザー", "ユーザ"), ("サーバー", "サーバ"), ("顧客", "お客様"), ("売上高", "売上げ"),
              ("取り組み", "取組み"), ("取り組み", "取組"), ("問い合わせ", "問合せ"), ("打ち合わせ", "打合せ"), ("申し込み", "申込み"),
              ("KPI", "ＫＰＩ"), ("AI", "ＡＩ"), ("EC", "ＥＣ")]
# AI臭の高確度語（09_ai_smell_lexicon.md の「1. 単語」から機械で拾えるものだけ）
AI_SMELL = ["まさに", "いわば", "極めて", "圧倒的", "画期的", "革新的", "次世代の", "過言ではない", "他なりません",
            "シームレス", "シナジー", "エンドツーエンド", "ソリューション", "に資する", "寄り添", "伴走",
            "邁進", "さらなる高み", "変化の激しい", "昨今", "鍵となる", "肝となる", "重要なポイント",
            "することが可能", "させていただきます", "と言えるでしょう"]

# §9 強い言い切り・評価語（同じ1枚に数字・グラフ・表の根拠が無ければ lint が WARN、claims が一覧に出す）
OVERCLAIM = ["唯一", "当社だけ", "当社のみ", "弊社だけ", "弊社のみ", "他社にはない", "他社にない", "他にない", "誰も",
             "業界初", "世界初", "日本初", "国内初", "No.1", "ナンバーワン", "最大", "最高", "最も", "最先端", "トップ",
             "十分", "問題ない", "問題なく", "限定的", "最小限", "必ず", "確実", "絶対", "完全に", "すべての", "全ての",
             "大幅", "飛躍的", "劇的", "圧倒的"]
_NUM = re.compile(r"[0-9０-９]")


_SCOPE_USE = {"最小限": re.compile(r"最小限(?!の)")}   # 「最小限の画面」のように範囲を示す使い方は評価語に数えない


def _overclaims(text):
    return [w for w in OVERCLAIM if (_SCOPE_USE[w].search(text) if w in _SCOPE_USE else w in text)]


def _evidence(slide, body):
    """同じ1枚の根拠：本文・表の数字、グラフ。返り値は短い説明の list（空なら根拠なし）"""
    ev = []
    for t in body:
        for frag in re.split(r"[\n。、／]", t):
            if _NUM.search(frag) and len(ev) < 3:
                ev.append(frag.strip()[:24])
    for shp in slide.shapes:
        if getattr(shp, "has_chart", False) and shp.has_chart:
            ct = _ph_text(slide, "chart_title")
            ev.insert(0, f"グラフ：{ct[:20]}" if ct else "グラフ")
            break
    return ev


# §1.11 タイトルに書いた「中身の個数」（数そのものが主張でないことが多い）
ITEM_COUNT = re.compile(r"(?<![中0-9０-９])(?<!うち)([0-9０-９]+|[一二三四五六七八九十]+)\s*(つの|つ|個の|本柱|本の柱|論点|項目|施策|課題|要因|原則|ポイント|条件|記録|段階|ステップ|フェーズ|ゲート|打ち手|理由)(?!中|のうち)")
_VERB_END = set("るたいうくぐすつぬぶむだ")
_ONE = ("1", "１", "一")   # 【v5.4】「一つの窓口」「1つの基盤」は個数の主張ではないので §1.9・§1.11 の対象外


def _ending(t):
    """ブレットの語尾：用言（〜する・〜した・〜ない）か体言止めか"""
    t = t.strip().rstrip("。．")
    if not t:
        return None
    if t.endswith(("べき", "べきだ", "べきである")):
        return "用言"
    return "用言" if t[-1] in _VERB_END else "体言"


NOUN_END = re.compile(r"(分析|比較|概要|まとめ|について|一覧|推移|現状|課題|状況|検討|結果|方向性|全体像|詳細|整理|について)$")


_LN_CACHE, _PH_CACHE = {}, {}   # レイアウトごと・スライドごとの読み取り結果（python-pptx の xpath は遅いので1回だけ読む）


def _layout_names(slide):
    """枠の idx → 役割名（対応表に無い枠は実名のまま。"type:title" などの指定にも対応）"""
    key = slide.slide_layout.part.partname
    if key not in _LN_CACHE:
        lps = list(slide.slide_layout.placeholders)
        phs = {lp.name: (lp.left / EMU, lp.top / EMU, lp.width / EMU, lp.height / EMU, tp._ph_type(lp)) for lp in lps}
        role_of = {}
        for r, spec in _prof()["placeholders"].items():
            hit = tp.ph_match(spec, phs)
            if hit and hit not in role_of:
                role_of[hit] = r
        _LN_CACHE[key] = {lp.placeholder_format.idx: role_of.get(lp.name, lp.name) for lp in lps}
    return _LN_CACHE[key]


def _ph_texts(slide):
    """役割名 → 枠の文字（スライドごとに1回だけ読む）。テンプレートに枠が無く slide_kit が描いた文字（role:◯◯）も含む"""
    key = slide.part.partname
    if key not in _PH_CACHE:
        names, out = _layout_names(slide), {}
        for shp in slide.placeholders:
            nm = names.get(shp.placeholder_format.idx)
            if nm and shp.has_text_frame and nm not in out:
                out[nm] = shp.text_frame.text.strip()
        for shp in slide.shapes:
            if shp.name.startswith("role:") and shp.has_text_frame:
                out.setdefault(shp.name[5:], shp.text_frame.text.strip())
        _PH_CACHE[key] = out
    return _PH_CACHE[key]


def _ph_text(slide, name):
    """name は枠の役割名"""
    return _ph_texts(slide).get(name, "")


def _message(slide):
    for nm in ("message", "title"):
        t = _ph_text(slide, nm)
        if t:
            return t
    # 【v5.3】外で作られた資料（レイアウトが対応表に無い）：タイトルの枠の文字をメッセージとして読む
    if _lay_role(slide) is not None:
        return ""
    for shp in slide.placeholders:
        try:
            if shp.placeholder_format.type in (1, 3) and shp.has_text_frame and shp.text_frame.text.strip():   # TITLE / CENTER_TITLE
                return shp.text_frame.text.strip()
        except Exception:
            pass
    return ""


def _box(shp):
    try:
        return (shp.left / EMU, shp.top / EMU, shp.width / EMU, shp.height / EMU)
    except Exception:
        return None


def _all_text(shp):
    if shp.has_text_frame:
        return shp.text_frame.text.strip()
    if _is_group(shp):   # グループ：中の文字をつなぐ（外で作られた資料はグループが多い）
        return " / ".join(t for t in (_all_text(c) for c in shp.shapes) if t)
    return ""


def _leaves(shapes):
    """グループの中まで含めた図形（グループ自身も含む）"""
    for shp in shapes:
        yield shp
        if _is_group(shp):
            yield from _leaves(shp.shapes)


def _is_group(shp):
    return shp._element.tag.endswith("}grpSp")


def _overflow(slide, role, max_lines=None):
    """見出しラベル・メッセージが枠の行数に収まるか（全角1・半角0.55で概算。枠の大きさと文字サイズはレイアウトから読む）"""
    import math, unicodedata
    lay = {lp.placeholder_format.idx: lp for lp in slide.slide_layout.placeholders}
    for ph in slide.placeholders:
        lp = lay.get(ph.placeholder_format.idx)
        if lp is None or tp.ph_role(_PROF_GET(), lp.name) != role or not ph.text_frame.text.strip():
            continue
        d = lp._element.find(".//a:lstStyle/a:lvl1pPr/a:defRPr", tp.NS)
        sz = int(d.get("sz")) / 100 if d is not None and d.get("sz") else 18
        w = (ph.width or lp.width) / 914400
        h = (ph.height or lp.height) / 914400
        cap = max_lines or max(1, int(h / (sz * 1.3 / 72) + 0.15))
        need = 0
        for para in ph.text_frame.text.split("\n"):
            units = sum(1 if unicodedata.east_asian_width(c) in "WF" else 0.55 for c in para)
            need += max(1, math.ceil(units * sz / 72 / w))
        if need > cap:
            return need, cap
    return None


def _PROF_GET():
    global _PROF
    if _PROF is None:
        _PROF = tp.load(PROFILE_PATH)
    return _PROF


# ------------------------------------------------------------ titles
def cmd_titles(path):
    prs = Presentation(path)
    print("| No | レイアウト | トラッカー | メッセージ |")
    print("|---|---|---|---|")
    lines = []
    for i, s in enumerate(prs.slides, 1):
        msg = _message(s).replace("\n", " ")
        trk = _ph_text(s, "tracker").replace("\n", " ")
        print(f"| {i} | {s.slide_layout.name} | {trk} | {msg} |")
        if _lay_role(s) not in ("cover", "toc", "blank"):
            lines.append((i, _lay_role(s), msg))
    print("\n## 縦読み（メッセージだけを順に読む）\n")
    for i, lay, m in lines:
        prefix = "■ " if lay == "section" else "   "
        print(f"{prefix}{i:>2}. {m}")


# ------------------------------------------------------------ notes (stickers)
def _is_note(shp):
    t = _all_text(shp)
    return shp.name in ("CLAUDE_NOTE",) or t.startswith(("@doggies", "@claude"))


def _is_question(shp):
    t = _all_text(shp)
    return shp.name in ("CLAUDE_QUESTION",) or t.startswith("@you")


def _overlap(a, b):
    ax, ay, aw, ah = a; bx, by, bw, bh = b
    ix = max(0, min(ax + aw, bx + bw) - max(ax, bx)); iy = max(0, min(ay + ah, by + bh) - max(ay, by))
    return ix * iy


def _notes_text(slide):
    try:
        return slide.notes_slide.notes_text_frame.text if slide.has_notes_slide else ""
    except Exception:
        return ""


def _storyline_no(slide):
    """ゴーストのノートの「[骨子 S4]」から骨子の番号を読む（無ければ None）"""
    try:
        t = slide.notes_slide.notes_text_frame.text if slide.has_notes_slide else ""
    except Exception:
        return None
    m = re.search(r"\[骨子 S(\d+)\]", t or "")
    return int(m.group(1)) if m else None


def cmd_notes(path, as_json=False):
    prs = Presentation(path)
    out = []
    for i, s in enumerate(prs.slides, 1):
        shapes = list(_leaves(s.shapes))
        for shp in shapes:
            if not (_is_note(shp) or _is_question(shp)):
                continue
            nb = _box(shp)
            # the element the sticker points at: arrow/overlap/nearest
            ctx = []
            for o in shapes:
                if o is shp or _is_note(o) or _is_question(o):
                    continue
                ob = _box(o)
                if not ob:
                    continue
                t = _all_text(o)
                kind = "chart" if o.has_chart else ("table" if o.has_table else ("text" if t else "shape"))
                ov = _overlap(nb, ob)
                cx, cy = nb[0] + nb[2] / 2, nb[1] + nb[3] / 2
                ox, oy = ob[0] + ob[2] / 2, ob[1] + ob[3] / 2
                dist = ((cx - ox) ** 2 + (cy - oy) ** 2) ** 0.5
                ctx.append((-(ov), dist, kind, o.name, t[:60].replace("\n", " / ")))
            ctx.sort()
            out.append({
                "slide": i,
                "type": "instruction(@doggies)" if _is_note(shp) else "question(@you)",
                "message": _message(s),
                "storyline_no": _storyline_no(s),
                "on_ghost": _lay_role(s) == "ghost" or "[ラフ]" in _notes_text(s),
                "note": _all_text(shp).replace("\n", " "),
                "position_in": [round(v, 2) for v in nb],
                "near": [{"kind": k, "name": n, "text": t} for _, _, k, n, t in ctx[:3]],
            })
    if as_json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return out
    if not out:
        print("ステッカーはありません")
    for o in out:
        sn = f"（骨子 S{o['storyline_no']}{'・ゴースト' if o.get('on_ghost') else ''}）" if o.get("storyline_no") else ""
        print(f"[スライド{o['slide']}]{sn} {o['type']}")
        print(f"  メッセージ: {o['message']}")
        print(f"  指示: {o['note']}")
        print(f"  位置(in): x={o['position_in'][0]} y={o['position_in'][1]}  近くの要素: " +
              " / ".join(f"{n['kind']}:{n['text'] or n['name']}" for n in o['near']))
    return out


def cmd_clear_notes(path, out_path):
    prs = Presentation(path)
    n = 0
    for s in prs.slides:
        for shp in list(s.shapes):
            if _is_note(shp):
                shp._element.getparent().remove(shp._element); n += 1
    prs.save(out_path)
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from slide_kit import scrub_metadata
    scrub_metadata(out_path)
    print(f"removed {n} @doggies notes -> {out_path}")


# ------------------------------------------------------------ lint
def _runs(shp):
    if not shp.has_text_frame:
        return []
    return [r for p in shp.text_frame.paragraphs for r in p.runs if r.text.strip()]


def _to_int(t):
    t = t.translate(str.maketrans("０１２３４５６７８９", "0123456789"))
    if t.isdigit():
        return int(t)
    if t in KANJI_NUM:
        return KANJI_NUM[t]
    if len(t) == 2 and t[0] == "十" and t[1] in KANJI_NUM:
        return 10 + KANJI_NUM[t[1]]
    return None


def _slide_body_texts(slide, names):
    """メッセージ・トラッカー・脚注・出所・ステッカー以外の本文テキスト（図形・表・グループの中も拾う）"""
    out = []
    def walk(shapes):
        for shp in shapes:
            if _is_note(shp) or shp.name in ("STICKER", "CLAUDE_QUESTION"):
                continue
            nm = names.get(shp.placeholder_format.idx) if shp.is_placeholder else (shp.name[5:] if shp.name.startswith("role:") else None)
            if nm in ("message", "title", "tracker", "footnote", "source", "classification"):
                continue
            if shp.shape_type == 6:  # group
                walk(shp.shapes); continue
            if getattr(shp, "has_table", False) and shp.has_table:
                for row in shp.table.rows:
                    for c in row.cells:
                        if c.text.strip(): out.append(c.text.strip())
                continue
            if shp.has_text_frame and shp.text_frame.text.strip():
                out.append(shp.text_frame.text.strip())
    walk(slide.shapes)
    return out


def _chart_values_text(slide):
    out = []
    for sh in slide.shapes:
        if getattr(sh, "has_chart", False) and sh.has_chart:
            try:
                for se in sh.chart.series:
                    for v in se.values:
                        if v is None: continue
                        out.append(f"{v:g}"); out.append(f"{v:,.0f}" if abs(v) >= 1000 else f"{v:g}")
            except Exception:
                pass
    return " ".join(out)


def _count_items(slide, texts, kind):
    """タイトルの数と突き合わせる「本文の個数」を推定する。推定できなければ None"""
    nums = set()
    for t in texts:
        for m in re.finditer(r"(?:STEP|Step|ステップ|フェーズ|Phase|段階|論点|柱)\s*([0-9０-９]+)", t):
            n = _to_int(m.group(1)); n and nums.add(n)
        m = re.match(r"^([0-9０-９]{1,2})[\.．）)]?\s", t)
        if m:
            n = _to_int(m.group(1)); n and nums.add(n)
        for ch in t[:2]:
            if "①" <= ch <= "⑳":
                nums.add(ord(ch) - ord("①") + 1)
    if nums and max(nums) <= 12:
        return max(nums)
    if kind in ("段階", "ステップ", "フェーズ"):
        # 矢羽（chevron / homePlate）の図形数
        xml = etree_tostring(slide)
        c = len(re.findall(r'prstGeom prst="(?:chevron|homePlate)"', xml))
        if c >= 2:
            return c
    return None


def cmd_lint(path):
    """ルール違反の自動チェック。結果の件数（と ERROR があったこと）を記録に残す"""
    with deck_log.run() as log:
        issues = _lint(path)
        errors = sum(1 for _, lv, _ in issues if lv == "ERROR")
        fields = {"warnings": len(issues) - errors, "errors": errors}
        if errors:
            fields["reason"] = "lint_error"
        log.event("validate", **fields)
    return issues


def _lint(path):
    prs = Presentation(path)
    facts = tp.Facts(prs)
    geo = tp.resolve_geometry(_prof(), facts)
    PALETTE = _palette(prs)
    tol = 0.06
    x_min, x_max = geo["margin_left"] - tol, geo["margin_right"] + tol
    y_max = geo["footer_top"] - 0.03
    NO_MSG = tp.NO_MESSAGE_LAYOUTS
    issues = []
    per_slide = []   # デッキ全体のチェックで使い回す（本文の読み取りは1枚1回だけ）
    for i, s in enumerate(prs.slides, 1):
        lay = _lay_role(s)
        names = _layout_names(s)
        msg = _message(s)
        body = [] if lay == "ghost" else _slide_body_texts(s, names)   # ゴーストの枠と付箋は作業メモ。本文の検査はしない
        per_slide.append((i, lay, msg, body))
        def add(level, t): issues.append((i, level, t))
        # 【v4.2】アイコンは並列の見出しの目印。1つだけ・大きさ違いは飾りになっている
        icons = [sh for sh in s.shapes if sh.name.startswith("ICON:")]
        if len(icons) == 1:
            add("WARN", f"§4 アイコンが1つだけ（{icons[0].name[5:]}）→ 並列の見出しにそろえて付けるか、外す（飾りにしない）")
        if len({round(sh.width / 914400, 2) for sh in icons}) > 1:
            add("WARN", "§4 アイコンの大きさがそろっていない → 1枚の中は同じ大きさにする")
        # 【v5.2】並列の見出し（行見出し・列見出し・矢羽）が3つ以上あるのに、アイコンが1つも無い（11 R11）
        heads = {k: sum(1 for sh in s.shapes if sh.name == k) for k in ("ROWHEAD", "COLHEAD", "CHEV")}
        many = [f"{ {'ROWHEAD': '行見出し', 'COLHEAD': '列見出し', 'CHEV': '矢羽'}[k]}{v}個" for k, v in heads.items() if v >= 3]
        if many and not icons:
            add("WARN", f"§4 並列の見出し（{'・'.join(many)}）にアイコンが無い → 全項目にそろえて付ける（icon()。名前は icons/INDEX.md）")
        if lay in ("cover", "back_cover"):   # 【v5.4】表紙の固定の文字（日付・組織名）と副題の重なり
            fixed = [sh.text_frame.text for sh in s.slide_layout.shapes if not sh.is_placeholder and sh.has_text_frame]
            if any("X月X日" in t for t in fixed):
                add("WARN", "表紙の日付が「X月X日」のまま → deck.cover_info(date=\"2026年11月5日\")。"
                            "提案者が Stellar AIz でない資料は org=…・brand=False も（10_house_rules.md §0）")
            ov = _overflow(s, "subtitle", max_lines=1)
            if ov:
                add("WARN", f"表紙の副題が1行に収まらない（約{ov[0]}行）→ 2行目が下の日付・組織名に重なる。1行に縮める")
        ov = _overflow(s, "tracker", max_lines=1)
        if ov:
            add("WARN", f"§5 見出しラベル（トラッカー）が1行に収まらない（約{ov[0]}行）→「章｜節」を短くする（10_house_rules.md §2）")
        ov = _overflow(s, "message")
        if ov:
            add("WARN", f"§1 メッセージが枠に収まらない（約{ov[0]}行／枠は{ov[1]}行）→ 短くする")
        strong = sorted(set(_overclaims(msg) + [w for t in body for w in _overclaims(t)]) - set(AI_SMELL))  # AI臭ワードは §10 で別に出す
        if strong and lay not in ("cover", "section", "toc", "blank") and not _evidence(s, body):
            add("WARN", f"§9 強い言い切り・評価語「{'・'.join(strong)}」に、同じ1枚の根拠（数字・グラフ・表）が見当たらない → 根拠を置くか、言い方を縮める")
        if lay not in NO_MSG:
            if not msg:
                add("ERROR", "メッセージ（スライドタイトル）が空")
            else:
                if len(msg) > 62: add("WARN", f"メッセージが長い（{len(msg)}字）。2行・全角60字以内に")
                if NOUN_END.search(msg) and lay != "summary": add("WARN", f"メッセージが名詞で終わっている：『{msg[-12:]}』→結論の文章に")
                if DESU_END.search(msg): add("WARN", f"§1.7 メッセージが です／ます で終わっている：『{msg[-12:]}』→常体に（敬体の指定がある資料なら全体でそろっているか確認）")
                ic = next((m_ for m_ in ITEM_COUNT.finditer(msg) if m_.group(1) not in _ONE), None)   # 「一つの窓口」の「一つ」は個数ではない
                if ic and lay not in ("summary",):
                    add("WARN", f"§1.11 タイトルに中身の個数「{ic.group(0)}」→数そのものが主張でなければ、個数の代わりに中身・結論を書く（数が主張なら残してよい）")
                if re.search(r"[（(]", msg):
                    add("WARN", f"§1.12 タイトルに丸括弧：『{msg[max(0, msg.find('（') - 6):][:16]}』→括弧の中身を文に組み込むか、本文・脚注へ")
                if LABEL_PREFIX.match(msg) and lay != "summary" and not re.match(r"^[（(【]?(参考|補足|付録|Appendix|appendix)", msg):
                    add("WARN", f"§1.6 メッセージに「ラベル：」が前置きされている：『{msg[:14]}』→話題はトラッカーへ、メッセージは主張だけに")
                m = next((m_ for m_ in COUNT_IN_TITLE.finditer(msg) if m_.group(1) not in _ONE), None)
                if m:
                    want = _to_int(m.group(1)); kind = m.group(2)
                    got = _count_items(s, body, kind)
                    if want and got and want != got:
                        add("WARN", f"§1.9 メッセージは「{m.group(0)}」だが、本文の番号・矢羽は{got}個 → 数をそろえる（段階の中に小ステップがある型なら目視で確認）")
                joined = "".join(body) + _chart_values_text(s)
                for num in re.findall(r"[0-9][0-9,\.]*", msg):
                    core = num.rstrip(".,")
                    if len(core) >= 2 and joined and core not in joined and core.replace(",", "") not in joined.replace(",", ""):
                        add("INFO", f"§2 メッセージの数字「{core}」が本文・図表に見当たらない（グラフの元データなら目視で確認）")
        has_chart = any(sh.has_chart for sh in s.shapes)
        src = _ph_text(s, "source")
        if has_chart and not src:
            add("WARN", "チャートがあるのに出所が空")
        body_sizes = set()
        for shp in s.shapes:
            b = _box(shp)
            nm = names.get(shp.placeholder_format.idx) if shp.is_placeholder else (shp.name[5:] if shp.name.startswith("role:") else None)
            if _is_note(shp):
                add("INFO", f"@doggies ステッカーが残っている：{_all_text(shp)[:30]}")
                continue
            if b and nm in ("source", "footnote") and shp.has_text_frame and shp.text_frame.text.strip():
                # 【v5.4】出所・脚注が折り返して、フッター（© とページ番号）の領域まで下りていないか
                sz = max([r.font.size.pt for r in _runs(shp) if r.font.size] or [10])
                cpl = max(1, (b[2] - 0.1) * 72 / sz)
                lines_ = sum(max(1, -(-sum(1 if ord(c) > 0x2E80 else 0.55 for c in ln_) // cpl))
                             for ln_ in shp.text_frame.text.replace("\v", "\n").split("\n"))
                bottom = b[1] + 0.05 + lines_ * sz * 1.5 / 72
                if bottom > geo["footer_top"] - 0.02:
                    add("WARN", f"{'出所' if nm == 'source' else '脚注'}が約{int(lines_)}行に折り返し、フッターの領域にかかっている → 短くするか、注に分ける")
            if b and nm not in ("footnote", "source", "tracker", "classification", "sticker") and shp.name not in ("STICKER", "CLAUDE_QUESTION"):
                x, y, w, h = b
                if x < x_min or x + w > x_max or y + h > y_max or y < 0.1:
                    if not (y < 0.5 and shp.name == "STICKER"):
                        add("WARN", f"余白・フッター領域にはみ出し：{shp.name} ({x:.2f},{y:.2f},{w:.2f},{h:.2f})")
            if shp.is_placeholder and shp.has_text_frame:
                lp = None
                for l in s.slide_layout.placeholders:
                    if l.placeholder_format.idx == shp.placeholder_format.idx:
                        lp = l
                generic = ("メッセージ：", "（", "見出し", "内容", "図表", "脚注", "資料名", "トラッカー", "本文", "章タイトル", "資料タイトル")
                if (lp is not None and lp.has_text_frame and shp.text_frame.text.strip() == lp.text_frame.text.strip()
                        and any(g in lp.text_frame.text for g in generic)):
                    add("ERROR", f"プレースホルダの見本文字が残っている：{nm}")
            for r in _runs(shp):
                sz = r.font.size.pt if r.font.size else None
                if sz and sz < 11 and nm not in ("footnote", "source", "tracker", "classification"):
                    add("WARN", f"§5 11pt未満の文字：{sz}pt『{r.text[:15]}』")
                if sz and nm not in ("message", "title", "footnote", "source", "tracker", "section_no", "classification", "subtitle"):
                    body_sizes.add(sz)
            if (shp.has_text_frame and b and lay not in ("summary", "toc", "cover", "section", "ghost")
                    and nm not in ("message", "title", "footnote", "source", "tracker", "subtitle", "lead", "memo", "pattern")):
                # §3：6つ以上の箇条書き・4行以上の文章をそのまま置かない
                paras = [p for p in shp.text_frame.paragraphs if p.text.strip()]
                # 同じ親の下に並ぶ同じ階層の項目数（見出しで束ねてあれば、束ごとに数える）
                run, worst = {}, 0
                for p in paras:
                    lv = p.level
                    for k in [k for k in run if k > lv]:
                        del run[k]
                    run[lv] = run.get(lv, 0) + 1
                    worst = max(worst, run[lv])
                # §5 同じ親の下に並ぶ同じ階層のブレットの語尾（体言止め／用言止め）の混在。判定は概算なので INFO
                grp, stack = {}, {}
                for p in paras:
                    lv = p.level
                    for k in [k for k in stack if k > lv]:
                        del stack[k]
                    key = (lv, tuple(sorted((k, v) for k, v in stack.items() if k < lv)))
                    grp.setdefault(key, []).append(p.text.strip())
                    stack[lv] = stack.get(lv, 0) + 1
                for (lv_, _), items in grp.items():
                    if lv_ < 1:                       # 箇条書き（レベル1以上）だけを見る。レベル0は見出し・ラベル
                        continue
                    ks = {_ending(t) for t in items}
                    if len(items) >= 3 and len(ks) > 1:
                        add("INFO", f"§5 同じ階層のブレットで語尾（体言止め／用言）が混ざっている可能性：『{items[0][-8:]}』『{items[-1][-8:]}』→どちらかにそろえる")
                        break
                if worst >= 6 and sum(len(p.text.strip()) for p in paras) / len(paras) > 3:
                    add("WARN", f"§3 見出しなしで{worst}項目並ぶ箇条書き：『{paras[0].text[:12]}…』→グループに分けて見出しを付けるか、表にする")
                for p in paras:
                    psz = max([r.font.size.pt for r in p.runs if r.font.size] or [14])
                    cpl = max(1, b[2] * 72 / psz)
                    if sum(1 if ord(c) > 0x2E80 else 0.55 for c in p.text) / cpl > 3.2:
                        add("WARN", f"§3 4行以上の文章：『{p.text[:14]}…』→要素に分けて構造化する")
                        break
            if (shp.has_text_frame and b and lay not in ("toc", "cover", "section", "ghost")
                    and nm not in ("message", "title", "footnote", "source", "tracker", "subtitle", "memo", "pattern")):
                # 【v5.4】§5 子が1つしかない入れ子。並列の親が2つ以上あり、ほかの親は子を2つ以上持つのに、1つの親だけ子が1つのとき
                # （表のセルの「主文＋説明1行」のように、どの親も子が1つの組み方は対象外）
                ps = [p for p in shp.text_frame.paragraphs if p.text.strip()]
                for lv0 in sorted({p.level for p in ps}):
                    kids = []
                    for k_, p in enumerate(ps):
                        if p.level != lv0:
                            continue
                        n_ = 0
                        for q in ps[k_ + 1:]:
                            if q.level <= lv0:
                                break
                            n_ += q.level == lv0 + 1
                        kids.append((n_, p.text.strip()))
                    ones = [t for n_, t in kids if n_ == 1]
                    if len(kids) >= 2 and ones and any(n_ >= 2 for n_, _ in kids):
                        add("WARN", f"§5 子が1つしかない入れ子：『{ones[0][:14]}…』の下だけ1行 → 親の文に組み込むか、並列の子を2つにする")
                        break
            if shp.has_text_frame and b:
                # rough overflow estimate
                # 段落ごとに、その段落の文字サイズで行数を見積もる（1行目だけ大きい見出しで全体を見積もらない）
                txt = shp.text_frame.text
                default = max([r.font.size.pt for r in _runs(shp) if r.font.size] or [14])
                need_pt = 0
                for para in shp.text_frame.paragraphs:
                    psz = max([r.font.size.pt for r in para.runs if r.font.size and r.text.strip()] or [default])
                    cpl = max(1, (b[2] * 72) / psz)
                    for line_ in (para.text.split("\v") if para.text else [""]):
                        wide = sum(1 if ord(c) > 0x2E80 else 0.55 for c in line_)
                        need_pt += max(1, -(-wide // cpl)) * psz * 1.35
                need_h = need_pt / 72
                if txt.strip() and need_h > b[3] + 0.15 and not shp.is_placeholder:
                    add("WARN", f"文字があふれている可能性：『{txt[:18]}…』 必要高さ≈{need_h:.2f}in / 枠{b[3]:.2f}in")
        big = sorted(x for x in body_sizes if x > 12)
        if len(big) > 2:
            add("WARN", f"本文の文字サイズが多い：{big}（1枚の中で統一。見出し14＋本文14が基本）")
        xml = etree_tostring(s)
        bad = sorted({c for c in re.findall(r'srgbClr val="([0-9A-Fa-f]{6})"', xml) if c.upper() not in PALETTE})
        if bad:
            add("WARN", f"パレット外の色：{', '.join(bad)}")
    # ---- v2: デッキ全体のチェック ----
    msgs, all_text = [], []
    for i, lay, m, body in per_slide:
        if lay not in tp.NO_MESSAGE_LAYOUTS and m and lay != "summary":
            msgs.append((i, m))
        all_text.append((i, m + "\n" + "\n".join(body)))
    for k in range(len(msgs) - 2):
        heads = {m[:3] for _, m in msgs[k:k + 3]}
        if len(heads) == 1:
            issues.append((msgs[k][0], "WARN", f"§1.8 同じ書き出しのメッセージが3枚続いている（スライド{msgs[k][0]}〜{msgs[k+2][0]}『{msgs[k][1][:3]}…』）→見本の文型に引っ張られていないか"))
            break
    full = "\n".join(t for _, t in all_text)
    for a, b in YURE_PAIRS:
        # 「ユーザー」の中の「ユーザ」を誤検出しないよう、長いほうを消してから短いほうを探す
        longer, shorter = (a, b) if len(a) >= len(b) else (b, a)
        if longer in full and shorter in full.replace(longer, ""):
            p_s = [i for i, t in all_text if shorter in t.replace(longer, "")]
            p_l = [i for i, t in all_text if longer in t]
            issues.append((p_s[0], "WARN", f"§5 表記ゆれ：『{longer}』（スライド{p_l}）と『{shorter}』（スライド{p_s}）が混在 →どちらかに統一"))
    for i, t in all_text:
        hit = [w for w in AI_SMELL if w in t]
        if hit:
            issues.append((i, "WARN", f"§10 AI臭ワード：{'、'.join(hit)} → 09_ai_smell_lexicon.md の言い換えを参照"))
    issues.sort(key=lambda x: (x[0], {"ERROR": 0, "WARN": 1, "INFO": 2}.get(x[1], 3)))
    if not issues:
        print("OK: 問題は見つかりませんでした")
    for i, lv, t in issues:
        print(f"[{lv}] " + (f"スライド{i}: " if i else "") + t)
    return issues


def etree_tostring(slide):
    from lxml import etree
    x = etree.tostring(slide._element, encoding="unicode")
    for rel in slide.part.rels.values():
        if "chart" in rel.reltype:
            x += etree.tostring(rel.target_part._element, encoding="unicode") if hasattr(rel.target_part, "_element") else ""
    return x


# ------------------------------------------------------------ claims
def cmd_claims(path, limit=10):
    """完成報告に添える「この資料で言い切っていること」の一覧。Claude は良し悪しを判定せず、抜き出すだけ。
    人が数十秒で眺めて「これは言い過ぎ」を判断する（意味の最終判断は人が持つ）。
    出すもの：強い言い切り・評価語を含む文／同じ1枚に数字・グラフ・表の根拠が無いメッセージ。根拠の無いものから並べる"""
    prs = Presentation(path)
    rows = []
    for i, s in enumerate(prs.slides, 1):
        lay = _lay_role(s)
        if lay in ("cover", "section", "toc", "blank", "back_cover"):
            continue
        names = _layout_names(s)
        msg = _message(s)
        body = _slide_body_texts(s, names)
        ev = _evidence(s, body)
        src = _ph_text(s, "source")
        cands = []
        if msg and (_overclaims(msg) or not ev):
            cands.append(msg)
        for t in body:
            for sent in re.split(r"(?<=[。])|\n", t):
                if _overclaims(sent) and sent.strip() not in cands:
                    cands.append(sent.strip())
        for c in cands:
            own = [e for e in ev if e not in c]          # その文自身は根拠に数えない
            rows.append((0 if not own else 1, i, c, "／".join(own) or "（数字・グラフ・表なし）", src or "（出所なし）"))
    rows.sort(key=lambda r: (r[0], r[1]))
    print("## この資料で言い切っていること（人が確かめる）\n")
    if not rows:
        print("強い言い切り・根拠の無いメッセージは見つからなかった。")
        return rows
    print("| No | 言い切っていること | 同じ1枚の根拠 | 出所 |")
    print("|---|---|---|---|")
    for _, i, c, ev, src in rows[:limit]:
        print(f"| {i} | {c[:60]} | {ev[:50]} | {src[:30]} |")
    if len(rows) > limit:
        print(f"\nほか {len(rows) - limit} 件（python deck_tools.py claims {path} --all で全件）")
    return rows

# ------------------------------------------------------------ render
# 画像化は rhodopsin（独立 CLI。stellar-aiz/rhodopsin）で行う。doggies が檻の中の PATH に置く。Office・LibreOffice・ブラウザ・ネットは要らない。
#   - rhodopsin が無い・動かないときは理由を残して止まる（画像を飛ばして続けない）
#   - 書体は fonts/ の同梱フォントだけを使う（--no-system-fonts）。どの環境でも同じ絵になる
#       日本語・欧文ゴシック（Meiryo UI・游ゴシック・Arial など）→ Noto Sans CJK JP
#       欧文セリフ（Georgia・Times New Roman など）→ Gelasio（Georgia と字幅が同じ）
#   - グラフ（graphicFrame）は描けない。その枚は一覧の番号に「未検証」を付ける（PowerPoint で開いて見る）
#   - 同梱フォントに無い文字（JIS 第3・第4水準の漢字・絵文字など）は「〓」に置き換えて描き、その文字を知らせる
_BLIND_MSG = ("未対応の要素を省略しました", "未対応のプリセット図形", "図形の調整値は未対応", "図形の調整式は未対応", "未対応の画像",
              "Unsupported preset shape", "Unsupported custom geometry path")
_HERE = os.path.dirname(os.path.abspath(__file__))
_FONT_DIR = os.path.join(_HERE, "fonts")
_SANS, _SERIF = "Noto Sans CJK JP", "Gelasio"
_SERIF_HINT = ("georgia", "times", "garamond", "cambria", "century", "serif", "book antiqua", "palatino", "baskerville")


def _bundled_fonts():
    return sorted(glob.glob(os.path.join(_FONT_DIR, "*.otf")) + glob.glob(os.path.join(_FONT_DIR, "*.ttf")))


def _deck_fonts(path):
    """資料（スライド・レイアウト・マスター・テーマ）で指定されている書体名の集合"""
    import zipfile
    names = set()
    try:
        with zipfile.ZipFile(path) as z:
            for n in z.namelist():
                if n.startswith(("ppt/slides/", "ppt/slideLayouts/", "ppt/slideMasters/", "ppt/theme/")) and n.endswith(".xml"):
                    names.update(re.findall(r'typeface="([^"+][^"]*)"', z.read(n).decode("utf8", "ignore")))
    except Exception:
        pass
    return {n for n in names if n.strip()}


def _font_pairs(path):
    """（資料の書体, 同梱フォントの書体）の組。欧文セリフは Gelasio、それ以外は Noto Sans CJK JP"""
    pairs = []
    for f in sorted(_deck_fonts(path)):
        if f in (_SANS, _SERIF):
            continue
        low = f.lower()
        pairs.append((f, _SERIF if any(h in low for h in _SERIF_HINT) else _SANS))
    return pairs


def _find_rhodopsin():
    """PATH の rhodopsin（doggies が檻の中に置く）を探し、この環境で実際に動くか（--version）まで確かめる。
    (実行ファイル or None, 探した結果の名前, 使えないときの理由の文)。名前は記録用
    （found / not_on_path / launch_failed / version_failed）"""
    import shutil
    c = shutil.which("rhodopsin")
    if not c:
        return None, "not_on_path", "PATH に rhodopsin が無い"
    try:
        r = subprocess.run([c, "--version"], capture_output=True, text=True, timeout=30)
    except OSError as e:
        return None, "launch_failed", f"{c} を起動できない：{e}"
    if r.returncode != 0:
        return None, "version_failed", f"{c} が動かない：" + (r.stderr or r.stdout).strip()[:200]
    return c, "found", None


def _replace_chars(path, chars, work):
    """同梱フォントに無い文字を「〓」に置き換えた写しを作る（画像化のためだけ。資料は直さない）"""
    import zipfile
    dst = os.path.join(work, "glyph_safe.pptx")
    with zipfile.ZipFile(path) as zi, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zo:
        for it in zi.infolist():
            data = zi.read(it.filename)
            if it.filename.startswith("ppt/") and it.filename.endswith(".xml"):
                t = data.decode("utf8")
                for ch in chars:
                    t = t.replace(ch, "〓")
                data = t.encode("utf8")
            zo.writestr(it, data)
    return dst


def _render_rhodopsin(binary, path, out_dir, width, pairs):
    """rhodopsin で描き、slide-NN.jpg と、枚ごとの「描けていない物」と、〓に置き換えた文字を返す"""
    from PIL import Image
    work = tempfile.mkdtemp(prefix="p2i_")
    fonts = _bundled_fonts()
    if not fonts:
        raise FileNotFoundError("fonts/ に同梱フォントがありません（スキルのフォルダから fonts/ が欠けている）")
    src, replaced, charted = path, [], {}
    try:  # グラフは rhodopsin が描けないので、matplotlib の近似画像に差し替えた写しを描く（資料は変えない）
        import zipfile
        with zipfile.ZipFile(path) as z:
            has_chart = any(n.startswith("ppt/charts/chart") for n in z.namelist())
        if has_chart:
            import chart_preview
            from pptx import Presentation as _P
            pv = os.path.join(work, "chart_preview.pptx")
            failed, ndone = chart_preview.make_preview(path, pv)
            if ndone:
                src = pv
                for i, sl in enumerate(_P(path).slides, 1):
                    k = sum(1 for sh in sl.shapes if getattr(sh, "has_chart", False) and sh.has_chart) - len(failed.get(i, []))
                    if k > 0:
                        charted[i] = k
    except Exception:
        src = path
    orig = src
    for attempt in range(2):
        dst = os.path.join(work, f"out{attempt}")  # rhodopsin は既存の出力先を上書きしない
        cmd = [binary, src, "--out", dst, "--width", str(width), "--include-hidden", "--font-fallback", "--no-system-fonts"]
        for f in fonts:
            cmd += ["--font-file", f]
        for s, d in pairs:
            cmd += ["--font-map", f"{s}={d}"]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        man = os.path.join(dst, "manifest.json")
        if r.returncode == 0 and os.path.exists(man):
            break
        err = (r.stderr or r.stdout or "").strip()
        cps = re.findall(r"codepoint:\s*\"?U\+([0-9A-Fa-f]+)", err)
        if attempt == 0 and cps and "FONT_GLYPH_MISSING" in err:
            replaced = sorted({chr(int(c, 16)) for c in cps})
            src = _replace_chars(orig, replaced, work)
            continue
        raise RuntimeError("rhodopsin が失敗しました: " + err[:800])
    m = json.load(open(man, encoding="utf8"))
    n = len(m["slides"])
    files, blind = [], {}
    for s in m["slides"]:
        f = os.path.join(out_dir, f"slide-{s['slide']:0{max(2, len(str(n)))}d}.jpg")
        Image.open(os.path.join(dst, s["image"])).convert("RGB").save(f, quality=90)
        files.append(f)
        labs = set()
        for d in s.get("diagnostics", []):
            msg = d.get("message", "")
            if d.get("code") == "omitted" or msg.startswith(_BLIND_MSG):
                lab = msg.split(":")[-1].strip() if ":" in msg else msg
                labs.add({"graphicFrame（表以外）": "グラフ等", "non-table graphicFrame": "グラフ等",
                          "図形の調整値は未対応です": "図形の調整値"}.get(lab, lab))
        if labs:
            blind[s["slide"]] = sorted(labs)
    return files, blind, replaced, charted


def _make_sheets(files, out_dir, tags, prefix="sheet_"):
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return
    for f in glob.glob(os.path.join(out_dir, prefix + "*.jpg")):
        os.remove(f)
    for k in range(0, len(files), 6):
        ims = [Image.open(f).convert("RGB") for f in files[k:k + 6]]
        w, h = ims[0].size
        ims = [im if im.size == (w, h) else im.resize((w, h)) for im in ims]
        g = Image.new("RGB", (w * 2 + 12, (h + 12) * 3), "white")
        d = ImageDraw.Draw(g)
        for j, im in enumerate(ims):
            x, y = (j % 2) * (w + 12), (j // 2) * (h + 12)
            g.paste(im, (x, y)); d.rectangle([x, y, x + w - 1, y + h - 1], outline=(180, 180, 180))
            lab = tags.get(("label", k + j + 1), str(k + j + 1))
            d.text((x + 6, y + 4), f"{lab}{tags.get(k + j + 1, '')}", fill=(220, 0, 0))
        g.save(os.path.join(out_dir, f"{prefix}{k // 6 + 1:02d}.jpg"))


def cmd_render(path, out_dir, dpi=80, quiet=False):
    """全スライドを rhodopsin で画像化し、6枚ずつの一覧（sheet_NN.jpg）を作る。描けなければ理由を残して止まる"""
    with deck_log.run() as log:
        files = _render(path, out_dir, dpi, quiet, log)
        log.event("render", slides=len(files), images=len(files))
    return files


def _render(path, out_dir, dpi, quiet, log):
    os.makedirs(out_dir, exist_ok=True)
    for f in glob.glob(os.path.join(out_dir, "slide-*.jpg")):
        os.remove(f)
    pairs = _font_pairs(path)
    tags, notes = {}, []
    binary, lookup, why = _find_rhodopsin()
    # 子の中で実際に探した結果を残す（backend によって PATH が違いうる。#2933）
    log.event("prepare", rhodopsin_lookup=lookup)
    if not binary:
        log.stop("rhodopsin_unavailable", "画像にできません：rhodopsin が使えない（" + why + "）。"
                 "画像での確かめを飛ばして続けない。この結果をそのまま報告する")
    try:
        files, blind, replaced, charted = _render_rhodopsin(binary, path, out_dir, int(round(dpi * 40 / 3)), pairs)
    except FileNotFoundError as e:
        log.stop("font_missing", str(e))
    except (RuntimeError, OSError, subprocess.SubprocessError) as e:
        log.stop("render_failed", f"画像にできません：{e}")
    if charted:
        for i in charted:
            tags.setdefault(i, " グラフ近似")
        notes.append("グラフは matplotlib の近似画像で描いた（一覧の番号に「グラフ近似」）："
                     + "、".join(str(i) for i in charted)
                     + "。棒・線の形・色・数字ラベルの抜けは見てよいが、目盛り・凡例の細部は PowerPoint と違うことがある")
    if blind:
        for i in blind:
            tags[i] = " 未検証"
        notes.append("次の枚は描けない物（グラフなど）があり、画像では確かめられていない（一覧の番号に「未検証」。"
                     "数字は lint・coverage で確かめ、見た目は PowerPoint で開いて見てもらう）："
                     + "、".join(f"{i}（{'・'.join(b)}）" for i, b in blind.items()))
    if replaced:
        notes.append("同梱フォントに無い文字を「〓」に置き換えて描いた（資料はそのまま）：" + " ".join(replaced))
    notes.append("書体は同梱フォントで描いている（日本語・ゴシック→Noto Sans CJK JP、欧文セリフ→Gelasio）。"
                 "文字の折り返し・行間は近似で、影・光彩・自動縮小の比率は出ない。1文字はみ出す程度の差は描画側の制約のことがある")
    _make_sheets(files, out_dir, tags)
    if not quiet:
        for f in files:
            print(f)
        for n_ in notes:
            print("[render] " + n_)
    return files


# ------------------------------------------------------------ ghost deck
def _parse_md_table(md):
    rows = []
    header = None
    for line in md.splitlines():
        if not line.strip().startswith("|"):
            if header and rows:
                break
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if header is None:
            header = cells
            continue
        if set("".join(cells)) <= set("-: "):
            continue
        rows.append(dict(zip(header, cells)))
    return rows


# 【v4.1】スライド別の設計ブロック（### S4 …）の項目。左＝書き方、右＝正規の名前
DESIGN_KEYS = {
    "論理": "論理", "読み筋": "読み筋",
    "形式": "形式", "図の形式": "形式",
    "中身": "中身", "描く要素": "中身", "書く要素": "中身",
    "格子": "格子", "行×列": "格子",
    "主旨": "主旨", "示唆": "主旨",
    "示唆欄": "示唆欄",
    "図の見出し": "図の見出し", "Chart Title": "図の見出し", "チャートタイトル": "図の見出し",
    "比べるもの": "比べるもの",
    "構図": "構図", "軸・系列": "構図", "軸": "構図",
    "使う数字": "使う数字", "数字": "使う数字",
    "強調": "強調",
    "本文要素": "本文要素",
    "支持ファクト": "支持ファクト", "根拠": "支持ファクト",
    "決定メモ": "決定メモ",
    "図の設計": None, "ゴースト": None,   # 見出しだけ（中身は下の項目）
}
DESIGN_REQUIRED = ("中身",)                       # 本文スライドはすべて必須（図でも文章でも。格子の型は格子で代えてよい）。主旨・示唆欄は1枚ずつ判断（必須にしない）
# 【v4.3】格子（行見出し×列見出し×マス）でできている型。ゴーストで「格子」を表で書くのが必須
# 【v4.5】中身の論理 → 基本の組み方（03 §3-0）。型はこの文法の完成例。左＝論理、右＝その論理に合う型の番号の頭
LOGICS = {
    "比較": ("1-3", "1-8", "2-", "3-1", "3-2", "3-4", "3-5", "3-6", "3-7", "4-1", "4-4", "4-5", "4-7", "4-8", "4-10", "4-11"),
    "変化": ("1-5", "2-1", "4-4", "5-10"),
    "流れ": ("5-2", "5-3", "5-6", "3-9"),
    "因果・分解": ("1-7", "4-1-2", "4-3", "4-6"),
    "順序": ("3-9", "5-1", "5-4", "5-5", "5-7", "5-8"),
    "構成": ("3-11", "3-12", "3-14", "4-2", "4-3", "4-9", "6-1"),
    "文章": ("1-2", "サマリー"),
}
GRID_PATTERNS = ("1-3", "1-5", "1-8", "2-1", "3-1", "3-2", "3-4", "3-5", "3-6", "3-7", "3-8", "3-9", "3-13",
                 "4-11", "5-1", "5-3", "5-7", "5-8", "5-10")
CHART_REQUIRED = ("使う数字", "強調")               # 数字のチャート（4-x・3-2・3-3）だけ追加で必須
DESIGN_LEFT = ("形式", "図の見出し", "比べるもの", "構図", "中身", "使う数字", "強調")  # ゴースト左の枠に出す順
DESIGN_SHOWN = ("論理", "読み筋") + DESIGN_LEFT + ("主旨", "示唆欄")
_FIELD_RE = re.compile(r"^\s*[-*・]\s*([^：:\n]{1,14}?)\s*[：:]\s*(.*)$")
_BLOCK_RE = re.compile(r"^###\s*S?\s*(\d+)\b\s*(.*)$")


def _is_chart(pattern):
    p = (pattern or "").strip()
    return p.startswith("4-") or p.startswith("3-2") or p.startswith("3-3")


def _is_grid(pattern):
    p = (pattern or "").strip()
    return any(p == g or p.startswith(g + " ") or p.startswith(g + "（") for g in GRID_PATTERNS)


def _grid(b):
    """設計ブロックの「格子」（Markdown の表）を [[セル…]…] にする。1行目が列見出し、各行の1列目が行見出し"""
    rows = []
    for ln in (b.get("格子") or "").splitlines():
        t = ln.strip()
        if not t.startswith("|"):
            continue
        cells = [c.strip() for c in t.strip("|").split("|")]
        if set("".join(cells)) <= set("-: "):
            continue
        rows.append(cells)
    return rows


def _items(v):
    """設計ブロックの複数行の値を項目のリストにする（先頭の「- 」を外す）"""
    out = []
    for ln in (v or "").splitlines():
        t = re.sub(r"^\s*[-*・]\s*", "", ln).strip()
        if t:
            out.append(t)
    return out


def _parse_slide_blocks(md):
    """骨子ファイルの「### S{No}」ブロックを読み、{No: {項目: 文}} を返す。知らない項目の行は直前の項目に続ける"""
    blocks, cur, key = {}, None, None
    for line in md.splitlines():
        m = _BLOCK_RE.match(line)
        if m:
            cur = blocks.setdefault(int(m.group(1)), {"_label": m.group(2).strip()})
            key = None
            continue
        if line.startswith("## ") or line.startswith("# "):
            cur, key = None, None
            continue
        if cur is None:
            continue
        f = _FIELD_RE.match(line)
        if f and f.group(1).strip() in DESIGN_KEYS:
            key = DESIGN_KEYS[f.group(1).strip()]
            if key:
                v = f.group(2).strip()
                cur[key] = (cur[key] + "\n" + v).strip() if cur.get(key) else v
            continue
        if key and line.strip():
            t = line.rstrip()
            cur[key] = (cur.get(key, "") + "\n" + t.strip()).strip()
    return blocks


def _row_no(r, i):
    for k in r:
        if k.strip().lower() in ("no", "#", "番号"):
            try:
                return int(re.sub(r"\D", "", r[k]))
            except ValueError:
                break
    return i


def _row_kind(pattern):
    if "表紙" in pattern: return "cover"
    if "中扉" in pattern: return "section"
    if "サマリー" in pattern or "目次" in pattern: return "summary"
    return "body"


def _empty(v):
    return not v or v.strip() in ("-", "―", "－", "未定", "TBD")


def _g(r, *keys):
    for k in keys:
        for kk in r:
            if k in kk and r[kk] and r[kk] not in ("-", "―"):
                return r[kk]
    return None


# 【v5】骨子表の列で、人がレビューする3段階を持つ（①メッセージ ②論理・証明のしかた ③図のイメージ）。
# 設計ブロック（### S4）は Claude の作業メモ扱いで任意。表にこれらの列があれば v5 の骨子として読む
V5_COLS = ("論理", "証明のしかた", "図のイメージ")


def _is_v5(rows):
    return bool(rows) and any(any(c in k for k in rows[0]) for c in V5_COLS)


def _merge_row(r, b):
    """【v5】骨子表の列（論理・証明のしかた・図のイメージ・読み筋）を設計ブロックの項目に重ねる（表が優先）。
    図のイメージは「形式」として扱う（縦積み・矢印などの検査と、レビュー観点の当てはめに使う）"""
    b = dict(b or {})
    for col, key in (("論理", "論理"), ("証明のしかた", "比べるもの"), ("図のイメージ", "形式"), ("読み筋", "読み筋")):
        v = _g(r, col)
        if v and not _empty(v):
            b[key] = v.replace("<br>", " ")
    return b


def _design_text(b, fields=DESIGN_SHOWN):
    return "\n".join(f"{k}：{b[k]}" for k in fields if not _empty(b.get(k)))


def _ghost_notes(no, msg, pattern, b, memo):
    """ゴーストのノート：骨子のブロックを丸ごと持たせる（④作図・ステッカーの書き戻しで、どのスライドの話かがわかる）"""
    lines = [f"[骨子 S{no}] {msg}", f"型：{pattern or '（未定）'}"]
    if b:
        for k in DESIGN_SHOWN + ("支持ファクト", "本文要素", "決定メモ"):
            if not _empty(b.get(k)):
                lines.append(f"■ {k}\n{b[k]}")
    elif memo:
        lines.append("■ 中身メモ\n" + memo)
    lines.append("※ このノートは storyline.md から作ったもの。直すときは storyline.md を直してから ghost を作り直す。")
    return "\n".join(lines)


GHOST_TOP, GHOST_BOTTOM = 2.15, 6.3      # 型ラベルの下〜出所の上（インチ）
GHOST_SPLIT = 0.655                      # 左（中身）の幅の割合。右が主旨の付箋


def _draw_ghost_grid(s, sk, g, x, y, w, hmax):
    """【v4.3】ゴーストに格子を小さな表で描く：列見出しは太字＋下線、行見出しは base の箱に白字。返り値は下端のy"""
    nr, nc = len(g), max(len(r) for r in g)
    rw = min(1.5, w * 0.2)
    cw = (w - rw) / max(1, nc - 1)
    longest = max((len(c) for r in g[1:] for c in r[1:]), default=10)
    per_line = max(6, int(cw * 72 / 11) - 1)
    lines = max(1, min(4, -(-longest // per_line)))
    rh = min(0.2 * lines + 0.14, (hmax - 0.35) / max(1, nr - 1))
    for c in range(1, nc):
        sk.text(s, x + rw + (c - 1) * cw + 0.04, y, cw - 0.08, 0.3, g[0][c] if c < len(g[0]) else "", size=11, bold=True,
                color="base", anchor="b", name="GHOST_GRID")
    sk.hline(s, x + rw, y + 0.32, w - rw, color="base", wt=1.0)
    yy = y + 0.36
    for r in g[1:]:
        sk.box(s, x, yy + 0.02, rw - 0.06, rh - 0.04, r[0] if r else "", fill="base", color="white", size=11, bold=True,
               name="GHOST_GRID")
        c = 1
        while c < nc:
            v = r[c] if c < len(r) else ""
            span = 1
            while c + span < nc and c + span < len(r) and r[c + span].strip() == "←":
                span += 1
            sk.text(s, x + rw + (c - 1) * cw + 0.04, yy + 0.02, cw * span - 0.08, rh - 0.04, v, size=11, color="text",
                    anchor="m", name="GHOST_GRID")
            c += span
        yy += rh
        sk.hline(s, x + rw, yy, w - rw, color="rule", wt=0.5)
    return yy + 0.1


def _draw_ghost_body(s, sk, b, memo, lack, kind):
    """【v4.1】ゴーストの本体：左＝中身の点線枠（図なら形式・描く要素・数字・強調）、右＝主旨の付箋。
    旧来の memo 枠は使わず、ここで描く（付箋は名前 GHOST_POINT。@doggies の指示とは別物）"""
    x0, x1 = float(sk.ML), float(sk.MR)
    W = x1 - x0
    top, bot = GHOST_TOP, GHOST_BOTTOM
    lw = W * GHOST_SPLIT if (b and _items(b.get("主旨"))) else W
    rx, rw = x0 + lw + 0.25, W - lw - 0.25
    # 左：中身の枠
    sk.box(s, x0, top, lw, bot - top, "", fill="bg_soft", line="note", dash=True, name="GHOST_BODY")
    form = b.get("形式", "") if b else ""
    label = "中身" if (kind == "summary" or form.startswith(("文", "表"))) else "図"
    sk.box(s, x0 + 0.15, top + 0.15, 0.7, 0.28, label, fill="base", color="white", size=11, bold=True, name="GHOST_CHIP")
    y = top + 0.55
    paras = []
    if lack:
        paras.append(f"【未記入：{'・'.join(lack)}】")
    lg, rd = (b.get("論理", "") if b else ""), (b.get("読み筋", "") if b else "")
    if lg or rd:
        t = (f"論理：{lg}" if lg else "") + ("　｜　読み筋：" + rd if rd else "")
        per_line = max(10, int((lw - 1.2) * 72 / 12))
        nl = -(-len(t) // per_line)
        sk.text(s, x0 + 1.0, top + 0.13, lw - 1.15, 0.22 * nl + 0.05, t, size=12, bold=True, color="emph", name="GHOST_LOGIC")
        y = max(y, top + 0.2 + 0.22 * nl + 0.12)
    if not _empty(form):
        t = "形式：" + form
        per_line = max(10, int((lw - 0.3) * 72 / 13))
        nl = -(-len(t) // per_line)
        sk.text(s, x0 + 0.15, y, lw - 0.3, 0.24 * nl + 0.05, t, size=13, bold=True, color="text", name="GHOST_FORM")
        y += 0.24 * nl + 0.15
    g = _grid(b) if b else []
    if g:
        y = _draw_ghost_grid(s, sk, g, x0 + 0.15, y, lw - 0.3, bot - 0.15 - y)
    for k in ("図の見出し", "比べるもの", "構図"):
        if not _empty(b.get(k)):
            paras.append(f"{k}：{b[k]}")
    items = _items(b.get("中身")) if b else []
    if g and not items:
        items = []
    elif not items and memo:
        items = _items(memo) or [memo]
    if items:
        paras.append("そのほかに載せる要素" if g else ("描く要素" if label == "図" else "書く要素"))
        paras += [("・" + t, 1) for t in items]
    for k in ("使う数字", "強調"):
        if not _empty(b.get(k)):
            paras.append(f"{k}：{b[k]}")
    if paras and bot - y > 0.3:
        content = [p if isinstance(p, str) else p[0] for p in paras]
        sk.text(s, x0 + 0.15, y, lw - 0.3, bot - y - 0.1, content, size=12, color="text", space=3, name="GHOST_TEXT")
    # 右：主旨の付箋（書いてあるときだけ）。見出しに「示唆欄に置くか」の判断を出す
    pts = _items(b.get("主旨")) if b else []
    if not pts:
        return
    judge = (b.get("示唆欄") or "").strip()
    head = "主旨" + (f"｜示唆欄に{re.split(r'[（(。]', judge)[0].strip()}" if judge else "")
    sk.box(s, rx, top, min(rw, 0.9 + 0.17 * (len(head) - 2)), 0.28, head, fill="base", color="white", size=11, bold=True,
           name="GHOST_CHIP")
    n = len(pts)
    gap = 0.14
    sy = top + 0.42
    sh = (bot - sy - gap * (n - 1)) / n
    for i, t in enumerate(pts):
        sk.box(s, rx, sy + i * (sh + gap), rw, sh, t, fill="bg_hi", color="text", size=12, align="l", anchor="m",
               shape="folded", inset=0.12, name="GHOST_POINT")


def cmd_ghost(md_path, template, out_path):
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, here)
    import slide_kit as sk
    from slide_kit import Deck
    md = open(md_path, encoding="utf8").read()
    rows = _parse_md_table(md)
    blocks = _parse_slide_blocks(md)
    deck = Deck(template, profile=PROFILE_PATH)
    has_ghost = bool(deck.profile["layouts"].get("ghost"))
    v5 = _is_v5(rows)
    if v5:
        print("[INFO] v5 の骨子：③のレビューはラフ（python rough.py ghost rough ghost.pptx）を使う。ここでは論理・証明のしかた・図のイメージの文字のゴーストを作る")

    missing = []
    for i, r in enumerate(rows, 1):
        no = _row_no(r, i)
        pattern = _g(r, "型") or ""
        msg = _g(r, "メッセージ", "タイトル") or ""
        trk = _g(r, "トラッカー", "章") or ""
        memo = (_g(r, "中身", "メモ") or "").replace("<br>", "\n")
        src = _g(r, "出所") or None
        if src and not src.startswith("出所"):
            src = "出所：" + src
        b = blocks.get(no, {})
        if v5:
            b = _merge_row(r, b)
            if not _empty(b.get("比べるもの")):
                b["中身"] = "証明のしかた：" + b["比べるもの"]
        kind = _row_kind(pattern)
        notes = _ghost_notes(no, msg, pattern, b, memo)
        if kind == "cover":
            deck.add("cover", title=msg, subtitle=memo or None, notes=notes)
            continue
        if kind == "section":
            deck.add("section", title=msg, section_no=trk or None, notes=notes)
            continue
        lack = [] if v5 else [k for k in DESIGN_REQUIRED if _empty(b.get(k)) and not (k == "中身" and _grid(b))]
        if kind == "body" and _is_chart(pattern) and not v5:
            lack += [k for k in CHART_REQUIRED if _empty(b.get(k))]
        if kind == "body" and _is_grid(pattern) and not _grid(b) and not v5:
            lack.append("格子")
        if lack:
            missing.append((no, lack))
        if kind == "summary":
            trk = trk or "エグゼクティブサマリー"
            msg = msg or "エグゼクティブサマリー"
        plabel = ("型：" + pattern) if pattern else None
        if has_ghost:
            s = deck.add("ghost", tracker=trk or None, message=msg, pattern=plabel, source=src, notes=notes)
        else:
            s = deck.add("message_only", tracker=trk or None, message=msg, source=src, notes=notes)
            if plabel:
                sk.text(s, float(sk.ML), GHOST_TOP - 0.5, 5.0, 0.3, plabel, size=12, bold=True, color="base")
        _draw_ghost_body(s, sk, b, memo, lack, kind)
    deck.save(out_path)
    print(f"ghost deck: {len(rows)} slides -> {out_path}")
    if missing:
        print(f"[WARN] 中身が埋まっていないスライドが {len(missing)} 枚ある（④作図の前に埋める。`check-design` で確認）：")
        for no, lack in missing:
            print(f"  S{no}: {'・'.join(lack)}")


def cmd_design(md_path, nos):
    """骨子ファイルから、指定したスライドの設計ブロックだけを出す（④作図で1枚ずつ読む。ファイル全体は読まない）"""
    md = open(md_path, encoding="utf8").read()
    rows = {_row_no(r, i): r for i, r in enumerate(_parse_md_table(md), 1)}
    blocks = _parse_slide_blocks(md)
    targets = sorted(rows) if (not nos or nos == ["--all"]) else [int(re.sub(r"\D", "", n)) for n in nos]
    for no in targets:
        r, b = rows.get(no, {}), blocks.get(no, {})
        print(f"=== S{no} ===")
        print(f"章：{_g(r, 'トラッカー', '章') or ''}")
        print(f"メッセージ：{_g(r, 'メッセージ', 'タイトル') or ''}")
        print(f"型：{_g(r, '型') or ''}")
        print(f"出所：{_g(r, '出所') or ''}")
        if not b:
            print(f"中身メモ：{(_g(r, '中身', 'メモ') or '').replace('<br>', ' / ')}")
            print("（設計ブロックなし）")
        for k in DESIGN_SHOWN + ("支持ファクト", "本文要素", "決定メモ"):
            if not _empty(b.get(k)):
                print(f"■ {k}\n{b[k]}")
        print()


def cmd_check_design(md_path, stage=3):
    """④作図の入口の検査：骨子表と設計ブロックの対応、中身（チャートは数字・強調）、メッセージの長さ。ERROR があれば終了コード1
    【v5】骨子表に「論理・証明のしかた・図のイメージ」の列があれば v5 の骨子として検査する。stage で段階を指定する
    （1＝メッセージだけ、2＝論理と証明のしかたまで、3＝図のイメージまで。既定 3）"""
    md = open(md_path, encoding="utf8").read()
    rows = _parse_md_table(md)
    blocks = _parse_slide_blocks(md)
    errs, warns = [], []
    seen = set()
    v5 = _is_v5(rows)
    if v5:
        print(f"（v5 の骨子として検査：段階 {stage}）")
    for i, r in enumerate(rows, 1):
        no = _row_no(r, i)
        seen.add(no)
        pattern = _g(r, "型") or ""
        msg = _g(r, "メッセージ", "タイトル") or ""
        kind = _row_kind(pattern)
        if kind in ("cover", "section"):
            continue
        b = blocks.get(no)
        if not pattern and not v5:
            errs.append(f"S{no}: 型が決まっていない")
        if len(msg) > 60:
            errs.append(f"S{no}: メッセージが {len(msg)} 字（全角60字以内。storyline から持ち込んだ80字の文は詰め直す）")
        if not msg:
            errs.append(f"S{no}: メッセージが無い")
        if v5:
            b = _merge_row(r, b)
            if kind == "body" and stage >= 2:
                pr = (b.get("比べるもの") or "").strip()
                if not pr:
                    errs.append(f"S{no}: 証明のしかた（何と何を比べて／どうつないでメッセージを証明するか、1行）が無い")
                elif len(pr) > 70:
                    warns.append(f"S{no}: 証明のしかたが {len(pr)} 字（1行・70字以内。長いのは論理が2つ混ざっている）")
            if kind == "body" and stage >= 3:
                im = (b.get("形式") or "").strip()
                if not im:
                    errs.append(f"S{no}: 図のイメージ（どんな絵にするかを言葉で2〜3文）が無い")
                elif (b.get("論理") or "").strip() == "比較" and not re.search(r"行|列|軸|観点|見出し|マップ|グラフ|棒|順位|表|線|推移", im):
                    warns.append(f"S{no}: 論理が「比較」なのに、図のイメージに比べる観点（軸）が見えない。観点を行見出し（または列見出し）として外に出す（11 R15）")
                elif len(im) > 180:
                    warns.append(f"S{no}: 図のイメージが {len(im)} 字（2〜3文・180字以内。細かい中身はラフに描く）")
                if (b.get("論理") or "").strip() == "変化" and im and "矢印" not in im and not re.search(r"折れ線|推移|グラフ|棒|ライン|ウォーターフォール", im):
                    warns.append(f"S{no}: 論理が「変化」なのに、図のイメージに前と後を矢印でつなぐ形が無い（03 §3-0）")
            if stage < 2 or kind != "body":
                continue
        if not b:
            errs.append(f"S{no}: 設計ブロック（### S{no}）が無い")
            continue
        # 【v4.5】論理と読み筋：中身の論理から形を導く（03 §3-0）。本文スライドで必須
        if kind == "body":
            lg = (b.get("論理") or "").strip()
            rd = (b.get("読み筋") or "").strip()
            if v5 and not rd:
                rd = "（v5：図のイメージで代える）"
            if not lg:
                errs.append(f"S{no}: 論理（{'・'.join(k for k in LOGICS if k != '文章')}・文章 のどれか）が無い")
            elif lg not in LOGICS:
                errs.append(f"S{no}: 論理「{lg}」は分類に無い（{'・'.join(LOGICS)}）")
            if not rd:
                errs.append(f"S{no}: 読み筋（読み手の目がどう動くかを1文で）が無い。1文で書けないなら形が決まっていない")
            elif len(rd) > 90:
                warns.append(f"S{no}: 読み筋が {len(rd)} 字（1文・90字以内。長いのは目の動きが複雑すぎる）")
            if lg in LOGICS and pattern and not pattern.startswith("独自"):
                pid = pattern.split()[0]
                if not any(pid == p or pid.startswith(p) for p in LOGICS[lg]):
                    warns.append(f"S{no}: 論理「{lg}」に型 {pid} は合っていない可能性（合う型：{'・'.join(LOGICS[lg])}。"
                                 f"合う型が無ければ「独自：…」として 03 §3-0 の組み方で組む）")
            if lg == "変化" and pattern.startswith("独自") and "矢印" not in (b.get("形式") or "") + rd:
                warns.append(f"S{no}: 論理が「変化」なのに、前と後を矢印でつなぐ形になっていない（03 §3-0）")
            # 【v4.6】見立ての手がかり（03 §3-0）：前後を表す言葉があるのに「変化」でない／章名に2つの話
            g_ = _grid(b)
            heads_ = " ".join((g_[0] if g_ else [])) + " " + msg + " " + (b.get("形式") or "")
            cue = re.search(r"現行.{0,12}(再設計|提案後|打ち手後|導入後|移行後|あるべき)|現状.{0,12}(打ち手後|導入後|あるべき|目標)|"
                            r"Before.{0,6}After|いま.{0,6}(これから|3年後)|いままで.{0,6}これから|から.{0,20}に(下が|上が|変わ|減|増)", heads_)
            if cue and lg and lg != "変化":
                warns.append(f"S{no}: 前後を表す言葉（「{cue.group(0)[:16]}」）があるのに論理が「{lg}」。並べて見えても前→後なら"
                             f"「変化」（矢印でつなぐ）ではないか（03 §3-0 見立ての手がかり）")
            trk_ = _g(r, "トラッカー", "章") or ""
            if re.search(r"[^\d]・[^\d]", trk_) and len(trk_) >= 6 and not re.search(r"(体制と|と品質|・流通加工|管理)", trk_):
                warns.append(f"S{no}: 章名「{trk_}」に話が2つある可能性。1枚に論理は1つ（2つなら左右に分けるか2枚に割る。11 R6）")
            vert = re.search(r"(?<!矢印の)上に.*(?<!矢印の)下に|上段.*下段|右下に|左下に|下に別|上から下", b.get("形式") or "")
            if vert and re.search(r"矢羽|列見出し|格子|行見出し|帯", b.get("形式") or ""):
                vert = None   # 矢羽や列見出しの下に格子を置くのは1つの図（縦積みではない）
            if vert:
                warns.append(f"S{no}: 形式・読み筋が縦に積む書き方（「{vert.group(0)[:12]}」）。関連しない内容は左右に分ける（03 §7 上下に読ませない）")
        req = DESIGN_REQUIRED + (CHART_REQUIRED if (kind == "body" and _is_chart(pattern)) else ())
        g = _grid(b)
        lack = [] if v5 else [k for k in req if _empty(b.get(k)) and not (k == "中身" and g)]
        if lack:
            errs.append(f"S{no}: {'・'.join(lack)} が無い")
        if kind == "body" and _is_grid(pattern) and not (v5 and not g):
            if not g:
                errs.append(f"S{no}: 型 {pattern.split()[0]} は格子の型なのに「格子」（行見出し×列見出しの表）が無い。箇条書きで書かない")
            else:
                nr, nc = len(g) - 1, max(len(r) for r in g) - 1
                if nr < 2 or nc < 2:
                    errs.append(f"S{no}: 格子が {nr}行×{nc}列（2行×2列以上。1行・1列なら格子の型を使わない）")
                if nr > 6:
                    warns.append(f"S{no}: 格子の行が {nr}（6行まで。多ければ束ねるか2枚に割る）")
                if nc > 7:
                    warns.append(f"S{no}: 格子の列が {nc}（7列まで）")
                empty = sum(1 for r in g[1:] for c in r[1:] if not c.strip())
                if empty and empty > (nr * nc) // 3:
                    warns.append(f"S{no}: 格子の空きマスが {empty}（意図した空白でなければ、行か列の切り方を見直す）")
                # 【v4.4】無理な当てはめの検査①：同じ中身が縦に並ぶ（「（①に同じ）」「同上」）→ その行の切り方は情報を持っていない
                rep = re.compile(r"に同じ|同上|〃|^↑$")
                reps = sum(1 for r in g[1:] for c in r[1:] if rep.search(c.strip()))
                if reps and reps * 10 >= nr * nc * 3:
                    errs.append(f"S{no}: 格子の {reps}/{nr * nc} マスが「同じ」の繰り返し。行（または列）が情報を持っていない＝"
                                f"型に無理に当てはめている。型を変えるか、型に無い図として描く（03 §3・§11）")
                # 【v4.4】無理な当てはめの検査②（ガント）：どの行も同じ区切りで切り替わる → 段階の言い直し。矢羽（3-9）で足りる
                if pattern.strip().startswith("5-8"):
                    bounds = []
                    for r in g[1:]:
                        bs = set()
                        for c in r[1:]:
                            for a_, b_ in re.findall(r"(\d+)\s*[〜~～-]\s*(\d+)\s*か月", c):
                                bs |= {int(a_), int(b_)}
                        bounds.append(bs)
                    if sum(1 for b in bounds if b) >= 3:
                        from collections import Counter
                        cnt = Counter(v for b in bounds for v in b)
                        common = {v for v, k in cnt.items() if k * 2 >= len(bounds)}
                        same = sum(1 for b in bounds if b and b <= common)
                        if same * 10 >= len(bounds) * 6:
                            errs.append(f"S{no}: ガントの {same}/{len(bounds)} 行が同じ区切り（{'・'.join(str(v) for v in sorted(common))}か月）で切り替わる。"
                                        f"行が段階を言い直しているだけ＝5-8 に無理に当てはめている。段階ごとの中身を見せる 3-9 矢羽で足りる")
        pts, items = _items(b.get("主旨")), _items(b.get("中身"))
        if pts and len(pts) > 3:
            warns.append(f"S{no}: 主旨が {len(pts)} 点（多くても3点。4点以上は2枚に割る）")
        mb = _bigrams(msg)
        for t in pts:
            tb_ = _bigrams(t)
            sim = len(tb_ & mb) / max(1, min(len(tb_), len(mb)))
            if t.strip("。") in msg or msg.strip("。") in t or sim >= 0.5:
                tail = "。示唆の欄に置くなら言い直しにしない" if (b.get("示唆欄") or "").startswith("置く") else ""
                warns.append(f"S{no}: 主旨「{t[:20]}…」がメッセージの言い直しになっている（重なり {sim:.0%}）{tail}")
        for t in pts:
            for c in items:
                if len(t) > 8 and (t in c or c in t):
                    warns.append(f"S{no}: 主旨「{t[:20]}…」が中身の言い直し（主旨は図・本文から言える「だから何か」を書く）")
        if v5:
            continue   # 中身・数字・支持ファクトはラフ（rough/S{No}.py）に書く。照合は rough.py coverage
        if items and len(items) < 3 and kind == "body" and not g:
            warns.append(f"S{no}: 中身が {len(items)} 項目しかない（載せる内容をほぼ完成形の言葉で書く。薄いまま作図に進まない）")
        if kind == "body" and _empty(b.get("形式")):
            warns.append(f"S{no}: 形式（図なら何の図か／文章・表なら何を並べるか）が無い")
        if _empty(b.get("支持ファクト")) and kind != "summary":
            warns.append(f"S{no}: 支持ファクト（根拠のファイル・表・数値の所在）が無い")
        pool = " ".join(b.get(k, "") for k in ("中身", "格子", "使う数字", "主旨", "本文要素", "図の見出し")).replace(",", "")
        for n in re.findall(r"\d+(?:\.\d+)?", msg.replace(",", "")):
            if n not in pool:
                warns.append(f"S{no}: メッセージの数字「{n}」が中身・使う数字に無い（03 §2）")
        num = b.get("使う数字", "")
        if num and re.search(r"\d", num) and not re.search(r"[（(].+[)）]|表|図|\.md|\.csv|\.xlsx|出所|p\.|頁|ページ", num):
            warns.append(f"S{no}: 使う数字に所在（ファイル・表・ページ）が書かれていない")
        if b.get("強調") and len(re.findall(r"\bemph\b", b["強調"])) > 1:
            warns.append(f"S{no}: 強調色 emph の指定が2か所以上ある（1枚1か所。03 §4）")
    for no in blocks:
        if no not in seen:
            warns.append(f"S{no}: 設計ブロックはあるが、骨子表に行が無い")
    if v5 and not errs:
        nxt = {1: "②論理と証明のしかた", 2: "③図のイメージとラフ", 3: "ラフ（rough.py init → render）"}[min(stage, 3)]
        print(f"次：{nxt}")
    for e in errs:
        print("[ERROR]", e)
    for w in warns:
        print("[WARN] ", w)
    if not errs and not warns:
        print("骨子の設計：問題なし")
    print(f"--- {len(rows)} 枚：ERROR {len(errs)} / WARN {len(warns)}")
    if errs:
        sys.exit(1)


def _slide_alltext(slide):
    """スライドの全テキスト（グループ・表・グラフの項目名と値を含む）"""
    out = []

    def walk(shapes):
        for sh in shapes:
            if sh.shape_type == 6:  # group
                walk(sh.shapes)
                continue
            if getattr(sh, "has_text_frame", False) and sh.has_text_frame:
                out.append(sh.text_frame.text)
            if getattr(sh, "has_table", False) and sh.has_table:
                for row in sh.table.rows:
                    for c in row.cells:
                        out.append(c.text)
            if getattr(sh, "has_chart", False) and sh.has_chart:
                ch = sh.chart
                try:
                    out.extend(str(c) for c in ch.plots[0].categories)
                except Exception:
                    pass
                for pl in ch.plots:
                    for se in pl.series:
                        out.append(se.name or "")
                        for v in se.values:
                            if v is None:
                                continue
                            out.append(str(int(v)) if float(v).is_integer() else str(v))
    walk(slide.shapes)
    return "\n".join(out)


def _bigrams(t):
    t = re.sub(r"[\s、。，．・：:（）()「」『』【】／/\-—―～〜]", "", t)
    return {t[i:i + 2] for i in range(len(t) - 1)}


def cmd_coverage(md_path, pptx_path):
    """【v4.1】作図後の照合：ゴーストに書いた中身・使う数字の数字が、本番のスライド（表・グラフの値を含む）に出ているか。
    欠けは ERROR（終了コード1）。主旨は照合しない（示唆として載せるかは1枚ずつの判断）"""
    md = open(md_path, encoding="utf8").read()
    rows = {_row_no(r, i): r for i, r in enumerate(_parse_md_table(md), 1)}
    blocks = _parse_slide_blocks(md)
    prs = Presentation(pptx_path)
    by_no = {}
    for idx, s in enumerate(prs.slides, 1):
        n = _storyline_no(s)
        if n:
            by_no.setdefault(n, []).append((idx, s))
    errs, warns = [], []
    for no, r in sorted(rows.items()):
        kind = _row_kind(_g(r, "型") or "")
        b = blocks.get(no)
        if kind in ("cover", "section") or not b:
            continue
        if no not in by_no:
            warns.append(f"S{no}: 本番に [骨子 S{no}] の札が付いたスライドが無い（deck.add(…, storyline={no}) で付ける）")
            continue
        txt = "\n".join(_slide_alltext(s) for _, s in by_no[no]).replace(",", "")
        pages = "・".join(str(i) for i, _ in by_no[no])
        src = " ".join(b.get(k, "") for k in ("中身", "格子", "使う数字"))
        src = re.sub(r"[（(][^）)]*[）)]", "", src).replace(",", "")
        nums = sorted(set(re.findall(r"\d+(?:\.\d+)?", src)), key=lambda x: (len(x), x))
        lost = [n for n in nums if not re.search(r"(?<![\d.])" + re.escape(n) + r"(?![\d]|\.\d)", txt)]
        if lost:
            errs.append(f"S{no}（スライド{pages}）: ゴーストの数字が本番に無い：{'、'.join(lost[:8])}")
        g = _grid(b)
        if g:
            heads = [c for c in g[0][1:] if c.strip()] + [r[0] for r in g[1:] if r and r[0].strip()]
            flat = re.sub(r"\s", "", txt)
            miss = [h for h in heads if re.sub(r"[\s（(].*$", "", h) and re.sub(r"[\s（(].*$", "", h) not in flat]
            if miss:
                errs.append(f"S{no}（スライド{pages}）: 格子の見出しが本番に無い（構造が崩れている）：{'、'.join(miss[:8])}")
    for e in errs:
        print("[ERROR]", e)
    for w in warns:
        print("[WARN] ", w)
    if not errs and not warns:
        print("ゴーストとの照合：問題なし")
    print(f"--- ERROR {len(errs)} / WARN {len(warns)}")
    if errs:
        sys.exit(1)


def cmd_outline(md_path, stage=1):
    """【v5】人がレビューする1画面を出す。段階ごとに見るものを絞る（長い設計ブロックは人に見せない）
    1＝論点・結論とメッセージの縦読み／2＝論理と証明のしかた／3＝図のイメージ（ラフの一覧と一緒に見せる）"""
    md = open(md_path, encoding="utf8").read()
    rows = _parse_md_table(md)
    head = [ln for ln in md.splitlines()[:30] if re.match(r"^\s*-\s*(論点|全体の結論|結論|読み手|場面|資料の種類)", ln)]
    title = {1: "① ストーリー：メッセージの縦読み", 2: "② ロジック：何でメッセージを証明するか", 3: "③ 可視化：どんな絵にするか"}[stage]
    print(f"### {title}\n")
    if stage == 1:
        for ln in head:
            print(ln)
        print()
        print("| No | 章 | メッセージ |\n|---|---|---|")
    elif stage == 2:
        print("| No | メッセージ | 論理 | 証明のしかた |\n|---|---|---|---|")
    else:
        print("| No | メッセージ | 図のイメージ |\n|---|---|---|")
    for i, r in enumerate(rows, 1):
        no = _row_no(r, i)
        kind = _row_kind(_g(r, "型") or "")
        msg = _g(r, "メッセージ", "タイトル") or ""
        if stage == 1:
            print(f"| {no} | {_g(r, 'トラッカー', '章') or ''} | {msg} |")
            continue
        if kind in ("cover", "section"):
            continue
        short = msg
        if stage == 2:
            print(f"| {no} | {short} | {_g(r, '論理') or '（未記入）'} | {_g(r, '証明のしかた') or '（未記入）'} |")
        else:
            print(f"| {no} | {short} | {(_g(r, '図のイメージ') or '（未記入）').replace('<br>', ' ')} |")
    if stage == 1:
        print("\n確かめてほしいこと：1本の話として読めるか／各章の最後がその章の結論か／サマリーと本文の結論が一致するか／最後に「で、どうするか」に答えているか")
    elif stage == 2:
        print("\n確かめてほしいこと：その比べ方・つなぎ方で、メッセージが証明できるか／足りない根拠・比較対象はないか")
    else:
        print("\n確かめてほしいこと：ラフの一覧（rough/sheet_rough.jpg）を見て、一目で言いたいことが伝わるか／中身の抜け・言い過ぎはないか")


def cmd_pattern_code(pid):
    """【v4.3】型の見本を作っているコード（patterns_src の関数）をそのまま出す。④作図はこれを写して中身だけ差し替える"""
    import ast
    here = os.path.dirname(os.path.abspath(__file__))
    fn = "_p" + pid.replace("-", "_")
    for f in sorted(glob.glob(os.path.join(here, "patterns_src", "p*.py"))):
        s = open(f, encoding="utf8").read()
        for n in ast.parse(s).body:
            if isinstance(n, ast.FunctionDef) and n.name == fn:
                mod = os.path.basename(f)[:-3]
                print(f"# patterns_src/{mod}.py の {fn}()（見本 {pid}）。座標・部品・格子の組み方をそのまま使い、中身だけ差し替える")
                print(f"# 部品（_chev・_num・_legend_row・_margins など）は sys.path に patterns_src を足して `from {mod} import ...`")
                print("\n".join(s.splitlines()[n.lineno - 1:n.end_lineno]))
                return
    print(f"型 {pid} の見本コードが無い（手で作った見本。02_chart_patterns.pptx の該当スライドを見る）")
    sys.exit(1)


def cmd_review_sheet(md_path, lessons_path=None):
    """【v4.6】レビュー観点集（11_review_lessons.md）から、スライドごとに当てはまる観点だけを抜き出してチェック表にする。
    ゴーストを人に見せる前と描画のあとに、この表で1枚ずつ見直し、直したことを決定メモに残す"""
    here = os.path.dirname(os.path.abspath(__file__))
    lp = lessons_path or os.path.join(here, "11_review_lessons.md")
    lessons = []
    for ln in open(lp, encoding="utf8"):
        t = ln.strip()
        if not t.startswith("| R"):
            continue
        c = [x.strip() for x in t.strip("|").split("|")]
        if len(c) >= 3:
            lessons.append((c[0], c[1], [x.strip() for x in c[2].split(",")]))
    md = open(md_path, encoding="utf8").read()
    rows = _parse_md_table(md)
    blocks = _parse_slide_blocks(md)
    v5 = _is_v5(rows)

    def hit(cond, pattern, b):
        if cond == "全部":
            return True
        k, _, v = cond.partition("=")
        if k == "論理":
            return (b.get("論理") or "").strip() == v
        if k == "示唆欄":
            return (b.get("示唆欄") or "").strip().startswith(v)
        if k == "型":
            if v == "格子": return _is_grid(pattern)
            if v == "チャート": return _is_chart(pattern)
            if v == "独自": return pattern.startswith("独自")
        if k == "形式":
            return (b.get("形式") or "").startswith(v) or ("図" in v and not (b.get("形式") or "").startswith(("文", "表")))
        return False

    print(f"# レビューのチェック表（{os.path.basename(lp)} の {len(lessons)} 観点から、当てはまるものだけ）")
    for i, r in enumerate(rows, 1):
        no = _row_no(r, i)
        pattern = _g(r, "型") or ""
        if _row_kind(pattern) in ("cover", "section"):
            continue
        b = _merge_row(r, blocks.get(no, {})) if v5 else blocks.get(no, {})
        hits = [(lid, txt) for lid, txt, conds in lessons if any(hit(cd, pattern, b) for cd in conds)]
        print(f"\n## S{no} {_g(r, 'メッセージ', 'タイトル') or ''}")
        if v5:
            print(f"論理：{b.get('論理', '（未記入）')}／証明のしかた：{b.get('比べるもの', '（未記入）')}")
            print(f"図のイメージ：{b.get('形式', '（未記入）')}")
        else:
            print(f"論理：{b.get('論理', '（未記入）')}／型：{pattern}／示唆欄：{(b.get('示唆欄') or '（未記入）').split('（')[0]}")
            print(f"読み筋：{b.get('読み筋', '（未記入）')}")
        for lid, txt in hits:
            print(f"- [ ] {lid} {txt}")


# ------------------------------------------------------------ pattern（型の詳細を1つだけ取り出す）
def cmd_pattern(ids):
    here = os.path.dirname(os.path.abspath(__file__))
    text = open(os.path.join(here, "05b_pattern_details.md"), encoding="utf8").read()
    blocks = re.split(r"(?m)^(?=### )", text)
    found = set()
    for pid in ids:
        for b in blocks:
            m = re.match(r"### (\S+) ", b)
            if m and m.group(1) == pid:
                print(b.split("\n## ")[0].rstrip())
                fn = "_p" + pid.replace("-", "_")
                hits = [os.path.basename(f) for f in glob.glob(os.path.join(here, "patterns_src", "p*.py"))
                        if re.search(rf"^def {fn}\(", open(f, encoding="utf8").read(), re.M)]
                print(f"- **コード**：" + (f"patterns_src/{hits[0]} の {fn}()" if hits else "なし（手で作った見本。02 のスライドを見る）") + "\n")
                found.add(pid)
    for pid in ids:
        if pid not in found:
            print(f"型 {pid} は見つからない（05_chart_pattern_catalog.md の早見表の番号を確認）")


def cmd_pattern_image(ids, out_dir="pattern_images"):
    """【v5.4】見本帳（02）から、その型の枚だけを画像にする（③で「近い見本の画像を見る」ため。02 を丸ごと描かなくてよい）。
    画像は out_dir/型_4-1.jpg。作業フォルダに書く（スキルのフォルダは書けないことがある）"""
    import pptx_edit as pe
    here = os.path.dirname(os.path.abspath(__file__))
    src = os.path.join(here, "02_chart_patterns.pptx")
    prs = pe.load(src)
    want, nos = [], {}
    for i, s in enumerate(prs.slides, 1):
        t = s.notes_slide.notes_text_frame.text if s.has_notes_slide else ""
        m = re.match(r"【型】(\S+)", t)
        if m and m.group(1) in ids and m.group(1) not in nos.values():
            nos[i] = m.group(1)
    for pid in ids:
        if pid not in nos.values():
            print(f"型 {pid} の見本スライドが 02 に無い（05_chart_pattern_catalog.md の番号を確認）")
    if not nos:
        return []
    for i in range(len(prs.slides), 0, -1):
        if i not in nos:
            pe.delete_slide(prs, i)
    work = tempfile.mkdtemp(prefix="pat_")
    tmp = os.path.join(work, "patterns.pptx")
    prs.save(tmp)
    files = cmd_render(tmp, os.path.join(work, "r"), quiet=True)
    os.makedirs(out_dir, exist_ok=True)
    out = []
    for f, pid in zip(files, [nos[k] for k in sorted(nos)]):
        dst = os.path.join(out_dir, f"型_{pid}.jpg")
        shutil.copy(f, dst)
        out.append(dst)
        print(dst)
    print("[pattern-image] 見本は作例（中身を合わせにいかない）。部品と作法（行見出しの箱・矢印・強調）だけ借りる")
    return out


# ------------------------------------------------------------ profile（v3）
def cmd_profile_init(template, out_path=None):
    text = tp.init_toml(template)
    if out_path:
        if os.path.exists(out_path):
            print(f"{out_path} は既にあります。上書きしないので、別名で出して見比べてください"); sys.exit(1)
        open(out_path, "w", encoding="utf8").write(text)
        print(f"profile draft -> {out_path}（「要確認」の行を人が確かめてから profile-check を実行）")
    else:
        print(text)


def cmd_profile_check(path=None):
    prof = tp.load(path or PROFILE_PATH)
    res = tp.check(prof)
    if not [r for r in res if r[0] in ("ERROR", "WARN")]:
        print(f"OK: {os.path.basename(prof['_path'])} は {os.path.basename(tp.template_path(prof))} と合っています")
    for lv, t in sorted(res, key=lambda x: {"ERROR": 0, "WARN": 1, "INFO": 2}[x[0]]):
        print(f"[{lv}] {t}")
    return res


def cmd_summary(path=None, out_path=None):
    """テンプレートの中身を、その場でテンプレートから読んで出す（ファイルに保存しないので古くならない）"""
    md = tp.doc(tp.load(path or PROFILE_PATH))
    if out_path:
        open(out_path, "w", encoding="utf8").write(md); print(f"summary -> {out_path}")
    else:
        print(md)


def cmd_reskin(path, out=None):
    """見本帳・作例など作り済みの PPTX を、今のテンプレート（adopt・brand_master の後）のマスターに載せ替える"""
    prof = tp.load(PROFILE_PATH)
    tpl = tp.template_path(prof)
    out = out or path
    for line in tp.reskin(path, tpl, out):
        print(line)
    print(f"out -> {out}（render で見た目を確かめる。見出しラベルが長い枚は lint の WARN を見る）")


def cmd_adopt(source, out_dir=None, org=None, logo="auto", keep_art=False, colors=None, keep_samples=True, cover_photo=True,
              base=None):
    """手持ちの PPTX の見た目（色・フォント・ロゴ・組織名・大きさ）を、このスキルの骨組みに移したテンプレートを作る
    base：元の骨組み（配布版の 01_template.pptx）。省略時はこのフォルダの 01_template.pptx。
    控えのファイルは作らない。作り直し済みのテンプレートを骨組みにしようとしたら止める（色の置き換えが壊れるため）"""
    import shutil, tempfile
    here = os.path.dirname(os.path.abspath(__file__))
    out_dir = out_dir or here
    os.makedirs(out_dir, exist_ok=True)
    tpl = os.path.join(out_dir, "01_template.pptx")
    explicit = bool(base)
    base = base or os.path.join(here, "01_template.pptx")
    keep = os.path.join(here, "brand", "base_01_template.pptx")       # 配布版の骨組みの控え（あれば自動で使う）
    if not explicit and tp.is_adopted(base) and os.path.exists(keep):
        base = keep
    if tp.is_adopted(base):
        print(f"[ERROR] {base} は adopt で作り直し済みのテンプレートなので、骨組みに使えない。\n"
              "  配布版のスキルの 01_template.pptx（元の骨組み）を --base で指定して、もう一度 adopt する。\n"
              "  例：python deck_tools.py adopt 渡されたPPTX --base 配布版/consulting-slides/01_template.pptx --color …")
        sys.exit(1)
    tmpdir = tempfile.mkdtemp()                              # 骨組みは一時フォルダに写して読む（スキルのフォルダに控えを残さない）
    tmp_base = os.path.join(tmpdir, "base.pptx"); shutil.copy(base, tmp_base); base = tmp_base
    roles, why, notes = tp.adopt(source, base, tpl, org=org, logo=logo, keep_art=keep_art, colors=colors,
                                 keep_samples=keep_samples, cover_photo=cover_photo)
    prof_path = os.path.join(out_dir, "template_profile.toml")
    text = tp.adopted_profile_toml("01_template.pptx", out_dir)      # 先に作る（書き込みで元の対応表を空にする前に読む）
    open(prof_path, "w", encoding="utf8").write(text)
    print(f"template -> {tpl}\nprofile  -> {prof_path}")
    print("取り込んだもの：" + "／".join(notes))
    print("\n色の役割（人が確かめる。違っていたら PowerPoint でカスタム色を直すか、もう一度 adopt する）")
    print("| 役割 | 意味 | 色 | 決め方 |\n|---|---|---|---|")
    for r, _, desc in tp.COLOR_ROLES:
        if r in roles:
            print(f"| `{r}` | {desc.split('：')[0]} | {roles[r]} | {why.get(r, '')} |")
    res = tp.check(tp.load(prof_path))
    for lv, t in res:
        if lv != "INFO":
            print(f"[{lv}] {t}")


def cmd_preview(out_path):
    """色の役割とレイアウトを確かめる3枚のプレビュー（adopt・profile-init の後に、画像にして人に見せる）"""
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, here)
    import slide_kit as sk
    d = sk.Deck(profile=PROFILE_PATH)
    if d.profile["layouts"].get("cover"):
        d.add("cover", title="プレビュー：テンプレートの見た目", subtitle="ロゴ・組織名・フォントを確かめる", classification="社外秘")
    s = d.add("message_only", tracker="プレビュー｜色の役割", message="強調は emph だけに使い、ネガティブは neg、信号は good・warn・neg で示す",
              source="出所：プレビュー")
    roles = [r for r, _, _ in tp.COLOR_ROLES if r not in ("sticky", "answer")]
    for i, r in enumerate(roles):
        x = sk.ML + (i % 7) * (sk.CW / 7); y = sk.BODY_TOP + (i // 7) * 1.5
        sk.box(s, x + 0.05, y, sk.CW / 7 - 0.2, 0.7, r, fill=r, color=sk.on(r), size=12, bold=True,
               line="rule" if r == "white" else None)
        sk.text(s, x + 0.05, y + 0.75, sk.CW / 7 - 0.2, 0.5, tp.COLOR_DESC[r].split("：")[0], size=11, color="note")
    s = d.add("chart_insight" if d.profile["layouts"].get("chart_insight") else "body", tracker="プレビュー｜チャート",
              message="メッセージが指す1本だけを強調色にし、他はその他色に落とす", chart_title="架空の数値、2026年",
              unit="単位：億円", source="出所：プレビュー（架空）", footnote="1. 脚注の位置の確認",
              implication_head="示唆", implication_body=[("強調は1か所だけ", 1), ("その他は other", 1)])
    x, y, w, h = s.zone("content")
    sk.bar_chart(s, x, y, w, h, ["A", "B", "C", "D"], {"値": [42, 35, 28, 12]}, highlight=0, colors=["other"])
    s = d.add("message_only", tracker="プレビュー｜基本形", message="行見出しは基本色の箱に白字、注目する行は背景ハイライト",
              source="出所：プレビュー")
    sk.basic_form(s, sk.ML, sk.BODY_TOP, sk.CW, 2.6, ["観点1", "観点2"], ["対象A", "対象B"],
                  [[["中身"], ["中身"]], [["中身"], ["中身"]]])
    if d.profile["layouts"].get("back_cover"):
        d.add("back_cover", title="プレビュー：裏表紙", subtitle="表紙と同じ見た目で締める（頼まれたときだけ使う）")
    d.save(out_path, overwrite=True)  # 確かめ用の3枚。作り直すたびに同じ名前で出してよい
    print(f"preview -> {out_path}（python deck_tools.py render {out_path} out/ で画像にして確かめる）")


def cmd_sync_notes(path, out_path=None):
    """02 の見本スライドのノートを 05b_pattern_details.md から作り直す（解説の正本は05b）"""
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, here)
    import slide_kit as sk
    prs = Presentation(path); n = 0
    for s in prs.slides:
        m = re.match(r"型\s*([0-9][0-9-]*)｜", _ph_text(s, "tracker"))
        if m and sk.pattern_doc(m.group(1)):
            s.notes_slide.notes_text_frame.text = sk.pattern_notes(m.group(1), _message(s)); n += 1
    prs.save(out_path or path)
    print(f"notes synced: {n} slides -> {out_path or path}")


def _main(a):
    global PROFILE_PATH
    if "--profile" in a:
        k = a.index("--profile"); PROFILE_PATH = a[k + 1]; del a[k:k + 2]
    if not a:
        print(__doc__); sys.exit(0)
    c = a[0]
    if c == "titles": cmd_titles(a[1])
    elif c == "notes": cmd_notes(a[1], as_json="--json" in a)
    elif c == "clear-notes": cmd_clear_notes(a[1], a[2])
    elif c == "lint" and "--external" in a:      # 【v5.3】外で作られた資料（08_edit_external_pptx.md）
        import pptx_edit
        pptx_edit.cmd_lint(a[1], a[a.index("--before") + 1] if "--before" in a else None)
    elif c == "lint": cmd_lint(a[1])
    elif c == "render": cmd_render(a[1], a[2], int(a[3]) if len(a) > 3 else 80)
    elif c == "ghost": cmd_ghost(a[1], a[2], a[3])
    elif c == "design": cmd_design(a[1], a[2:])
    elif c == "check-design": cmd_check_design(a[1], int(a[a.index("--stage") + 1]) if "--stage" in a else 3)
    elif c == "outline": cmd_outline(a[1], int(a[a.index("--stage") + 1]) if "--stage" in a else 1)
    elif c == "coverage": cmd_coverage(a[1], a[2])
    elif c == "pattern-code": cmd_pattern_code(a[1])
    elif c == "review-sheet": cmd_review_sheet(a[1], a[2] if len(a) > 2 else None)
    elif c == "claims": cmd_claims(a[1], limit=10**6 if "--all" in a else 10)
    elif c == "pattern": cmd_pattern(a[1:])
    elif c == "pattern-image":
        od = a[a.index("--out") + 1] if "--out" in a else "pattern_images"
        cmd_pattern_image([x for i, x in enumerate(a[1:], 1) if not x.startswith("--") and a[i - 1] != "--out"], od)
    elif c == "profile-init": cmd_profile_init(a[1], a[2] if len(a) > 2 else None)
    elif c == "profile-check": cmd_profile_check(a[1] if len(a) > 1 else None)
    elif c in ("summary", "profile-doc"): cmd_summary(a[1] if len(a) > 1 else None, a[2] if len(a) > 2 else None)
    elif c == "adopt":
        opt = lambda k, d=None: a[a.index(k) + 1] if k in a else d
        pos = [x for i, x in enumerate(a[1:], 1) if not x.startswith("--") and not a[i - 1] in ("--org", "--logo", "--out", "--color", "--base")]
        cols = dict(a[i + 1].split("=", 1) for i, x in enumerate(a) if x == "--color")
        cmd_adopt(pos[0], out_dir=opt("--out"), org=opt("--org"), logo=opt("--logo", "auto"), keep_art="--keep-art" in a,
                  colors=cols, keep_samples="--no-samples" not in a, cover_photo="--no-cover-photo" not in a,
                  base=opt("--base"))
    elif c == "preview": cmd_preview(a[1] if len(a) > 1 else "preview.pptx")
    elif c == "sync-notes": cmd_sync_notes(a[1], a[2] if len(a) > 2 else None)
    elif c == "reskin": cmd_reskin(a[1], a[2] if len(a) > 2 and not a[2].startswith("--") else None)
    else: print(__doc__)


if __name__ == "__main__":
    with deck_log.guard():
        _main(sys.argv[1:])
