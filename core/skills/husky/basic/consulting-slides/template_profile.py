"""template_profile.py — テンプレート（事実）と、ルール・部品が使う「役割」をつなぐ層

3層の設計
- テンプレート（01_template.pptx）……位置・色の値・フォント・段落記号・ガイド・レイアウト。**事実の持ち主**。
- プロファイル（template_profile.toml）……「強調色＝accent2」「チャート＋示唆＝06_本文_チャート＋示唆」のような
  役割と実物の対応表。人が決める部分（色の意味）だけを持ち、値そのものは持たない。
- ルール（03_design_rules.md）・部品（slide_kit.py）・検品（deck_tools.py）……役割名だけで書く。

このモジュールは、テンプレートから事実を読み、プロファイルの対応を解決する。
slide_kit と deck_tools の両方がここを通るので、テンプレートを差し替えても、直すのはプロファイルだけで済む。

CLI は deck_tools.py の profile-init / profile-check / profile-doc から使う。
"""
import os, re, copy, hashlib, datetime
from lxml import etree
from pptx import Presentation
from pptx.presentation import Presentation as _PrsClass
from pptx.opc.constants import RELATIONSHIP_TYPE as RT

# ---- 速度：python-pptx は図形を触るたびに xpath で「枠かどうか」を調べ直すので、同じ意味の find に置き換える
#      （"./*[1]/p:nvPr/p:ph" と "./*[1]" を、lxml の子要素アクセスで引く。結果は元と同じ）
try:
    from pptx.oxml.shapes.shared import BaseShapeElement as _BSE
    _P_NS = "{http://schemas.openxmlformats.org/presentationml/2006/main}"

    def _fast_ph(self):
        if not len(self):
            return None
        nv = self[0].find(_P_NS + "nvPr")
        return None if nv is None else nv.find(_P_NS + "ph")

    _BSE.ph = property(_fast_ph)
    _BSE._nvXxPr = property(lambda self: self[0])
except Exception:          # python-pptx の内部が変わっていたら、何もしない（遅いだけで結果は同じ）
    pass

try:
    import tomllib
except ImportError:                      # Python 3.10 以前
    import tomli as tomllib

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_PROFILE = os.path.join(HERE, "template_profile.toml")
EMU = 914400
NS = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main",
      "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
      "p15": "http://schemas.microsoft.com/office/powerpoint/2012/main"}

# ------------------------------------------------------------ 役割の定義（ルールと部品はこの名前だけを使う）
COLOR_ROLES = [
    # 役割, 旧名（v2までの slide_kit の名前）, 意味
    ("base",    "ink",   "基本色：見出し・主要な図形・1番目の系列・行見出しの箱"),
    ("emph",    "blue",  "強調色：明らかな強調（1枚1か所が目安）"),
    ("emph2",   "sky",   "第2強調色：2番目の系列・第2の強調"),
    ("equal",   "tint",  "同等色：並列の系列・淡い塗り"),
    ("bg_hi",   "pale",  "背景ハイライト：注目する行・ゾーンの淡い背景"),
    ("bg_soft", "lt2",   "ごく淡い背景"),
    ("other",   "gray",  "その他色：「その他」・比較対象・過去"),
    ("rule",    "line",  "罫線色：表の罫線・区切り"),
    ("note",    "dgray", "注記色：注記・単位・既定の線"),
    ("text",    "text",  "本文色"),
    ("neg",     "red",   "ネガティブ色：減少・リスク・未達"),
    ("good",    "green", "信号の「良い」（凡例付きの判定だけに使う）"),
    ("warn",    "amber", "信号の「注意」（凡例付きの判定だけに使う）"),
    ("white",   "white", "白"),
    ("sticky",  "sticky", "レビュー用ステッカー（@doggies）。資料の中身には使わない"),
    ("answer",  "answer", "Doggies からの質問ステッカー。資料の中身には使わない"),
]
LEGACY_COLOR = {old: role for role, old, _ in COLOR_ROLES if old != role}
COLOR_DESC = {role: desc for role, _, desc in COLOR_ROLES}

LAYOUT_ROLES = [
    # 役割, 意味, 名前の推定に使う語
    ("cover",         "表紙",                         ("表紙", "cover", "title slide", "タイトル スライド")),
    ("section",       "中扉",                         ("中扉", "section", "セクション")),
    ("toc",           "目次",                         ("目次", "agenda", "contents", "アジェンダ")),
    ("summary",       "エグゼクティブサマリー",       ("サマリー", "summary")),
    ("chart_insight", "本文：チャート＋示唆",         ("示唆", "chart", "チャート")),
    ("two_col",       "本文：2カラム",                ("2カラム", "2 カラム", "two", "2列", "比較")),
    ("three_col",     "本文：3カラム",                ("3カラム", "3 カラム", "three", "3列")),
    ("message_only",  "本文：メッセージのみ",         ("メッセージのみ", "title only", "タイトルのみ")),
    ("ghost",         "ゴースト（骨子）",             ("ゴースト", "ghost", "骨子")),
    ("blank",         "白紙",                         ("白紙", "blank")),
    ("body",          "本文：標準（図表タイトル＋単位＋図表エリア）", ("標準", "content", "本文", "title and content")),
]
LAYOUT_DESC = {r: d for r, d, _ in LAYOUT_ROLES}
LAYOUT_ORDER = ["cover", "section", "toc", "summary", "body", "chart_insight", "two_col", "three_col",
                "message_only", "ghost", "blank"]   # 表示の順番（LAYOUT_ROLES は名前の推定に使う順番）
NO_MESSAGE_LAYOUTS = ("cover", "section", "toc", "blank")

PH_ROLES = [
    ("tracker",          "トラッカー（章｜節）"),
    ("message",          "メッセージ（スライドタイトル）"),
    ("title",            "表紙・中扉・目次のタイトル"),
    ("subtitle",         "表紙のサブタイトル"),
    ("classification",   "表紙の機密区分欄"),
    ("section_no",       "中扉の章番号"),
    ("lead",             "中扉のリード文"),
    ("body",             "目次・サマリーの本文"),
    ("chart_title",      "図表タイトル"),
    ("unit",             "単位"),
    ("content",          "図表エリア"),
    ("implication_head", "示唆の見出し"),
    ("implication_body", "示唆の本文"),
    ("left_head", "左の見出し"), ("left_body", "左の本文"),
    ("center_head", "中央の見出し"), ("center_body", "中央の本文"),
    ("right_head", "右の見出し"), ("right_body", "右の本文"),
    ("pattern",          "ゴーストの型欄"),
    ("memo",             "ゴーストの中身メモ"),
    ("footnote",         "脚注"),
    ("source",           "出所"),
]
PH_DESC = dict(PH_ROLES)
ARROW_CHARS = ("›", "＞", ">", "▶")


# ------------------------------------------------------------ プロファイルの読み込み
def load(path=None):
    path = path or DEFAULT_PROFILE
    with open(path, "rb") as f:
        prof = tomllib.load(f)
    prof["_path"] = os.path.abspath(path)
    for k in ("colors", "sets", "lines", "layouts", "placeholders", "geometry"):
        prof.setdefault(k, {})
    return prof


def template_path(prof):
    t = prof.get("meta", {}).get("template", "01_template.pptx")
    return t if os.path.isabs(t) else os.path.join(os.path.dirname(prof["_path"]), t)


# ------------------------------------------------------------ テンプレートの事実を読む
def _theme_root(prs):
    part = prs.slide_master.part.part_related_by(RT.THEME)
    return etree.fromstring(part.blob)


def _master_root(prs):
    return prs.slide_master._element


def _hex_of(el):
    """<a:srgbClr>/<a:sysClr> を含む要素から RRGGBB を取り出す"""
    if el is None:
        return None
    s = el.find(".//a:srgbClr", NS)
    if s is not None:
        return s.get("val").upper()
    s = el.find(".//a:sysClr", NS)
    if s is not None:
        return (s.get("lastClr") or "000000").upper()
    return None


def _ph_type(shp):
    """枠の種類（title / ctrTitle / subTitle / body / obj / dt / ftr / sldNum …）"""
    ph = shp._element.ph
    return (ph.get("type") or "obj") if ph is not None else None


def ph_match(spec, phs):
    """枠の指定（実名 / "type:title" など）に合う枠の名前を phs（名前→(x,y,w,h,type)）から選ぶ。
    "type:body" は本文系（body・obj）のうち一番大きい枠"""
    if not spec:
        return None
    if not spec.startswith("type:"):
        return spec if spec in phs else None
    want = spec[5:]
    kinds = {"body": ("body", "obj"), "title": ("title", "ctrTitle"), "ctrTitle": ("ctrTitle", "title")}.get(want, (want,))
    for k in kinds:                      # 指定の種類を優先し、無ければ近い種類
        hits = [(v[2] * v[3], n) for n, v in phs.items() if v[4] == k]
        if hits:
            return max(hits)[1]
    return None


class Facts:
    """テンプレート（またはテンプレートから作ったデッキ）から読み取れる事実"""

    def __init__(self, src):
        self.prs = src if isinstance(src, _PrsClass) else Presentation(src)
        self.path = None if isinstance(src, _PrsClass) else os.path.abspath(src)
        th = _theme_root(self.prs)
        # テーマカラー
        self.theme_colors = {}
        cs = th.find(".//a:clrScheme", NS)
        if cs is not None:
            for ch in cs:
                self.theme_colors[etree.QName(ch).localname] = _hex_of(ch)
        # カスタム色（テーマに付く「カスタムの色」）
        self.custom_colors = []
        for c in th.findall(".//a:custClrLst/a:custClr", NS):
            self.custom_colors.append((c.get("name") or "", _hex_of(c)))
        # フォント
        self.fonts = {}
        for kind in ("majorFont", "minorFont"):
            f = th.find(f".//a:fontScheme/a:{kind}", NS)
            if f is not None:
                lat = f.find("a:latin", NS); ea = f.find("a:ea", NS)
                jp = f.find("a:font[@script='Jpan']", NS)
                self.fonts[kind] = {"latin": lat.get("typeface") if lat is not None else "",
                                    "ea": (jp.get("typeface") if jp is not None else
                                           (ea.get("typeface") if ea is not None else ""))}
        # 既定スタイル
        self.defaults = {}
        sp = th.find(".//a:objectDefaults/a:spDef", NS)
        if sp is not None:
            fill = sp.find("a:spPr/a:solidFill/*", NS)
            self.defaults["shape_fill"] = (fill.get("val") if fill is not None else None)
            self.defaults["shape_line"] = "なし" if sp.find("a:spPr/a:ln/a:noFill", NS) is not None else "あり"
            fc = sp.find(".//a:defRPr/a:solidFill/*", NS)
            self.defaults["shape_text"] = fc.get("val") if fc is not None else None
        ln = th.find(".//a:objectDefaults/a:lnDef/a:spPr/a:ln", NS)
        if ln is not None:
            self.defaults["line_hex"] = _hex_of(ln)
            self.defaults["line_pt"] = round(int(ln.get("w", "9525")) / 12700, 2)
        tx = th.find(".//a:objectDefaults/a:txDef/a:bodyPr", NS)
        if tx is not None:
            ins = [tx.get(k) for k in ("lIns", "tIns", "rIns", "bIns")]
            self.defaults["textbox_inset0"] = all(v == "0" for v in ins)
            self.defaults["textbox_autofit"] = "なし" if tx.find("a:noAutofit", NS) is not None else "あり"
        # 段落レベルの記号（マスターの本文スタイル）
        self.bullets, self.bullet_levels = [], []
        ms = _master_root(self.prs)
        cmap = ms.find("p:clrMap", NS)
        self.clr_map = dict(cmap.attrib) if cmap is not None else {}
        body = ms.find(".//p:txStyles/p:bodyStyle", NS)
        for lv in range(1, 10):
            p = body.find(f"a:lvl{lv}pPr", NS) if body is not None else None
            if p is None:
                break
            ch = p.find("a:buChar", NS)
            bf = p.find("a:buFont", NS)
            bc = p.find("a:buClr/*", NS)
            bc_hex = None
            if bc is not None:
                if etree.QName(bc).localname == "schemeClr":
                    v = bc.get("val"); bc_hex = self.theme_colors.get(self.clr_map.get(v, v))
                else:
                    bc_hex = _hex_of(p.find("a:buClr", NS))
            self.bullets.append(ch.get("char") if ch is not None else "")
            self.bullet_levels.append({"char": ch.get("char") if ch is not None else None,
                                       "font": bf.get("typeface") if bf is not None else None,
                                       "color": bc_hex,
                                       "marL": int(p.get("marL", "0")), "indent": int(p.get("indent", "0"))})
        # ガイド線（1/8pt 単位 → インチ）
        self.guides = {"horz": [], "vert": []}
        for g in ms.iter("{%s}guide" % NS["p15"]):
            pos = int(g.get("pos", "0")) / 576
            self.guides["horz" if g.get("orient") == "horz" else "vert"].append(round(pos, 3))
        for k in self.guides:
            self.guides[k].sort()
        self.slide_w = self.prs.slide_width / EMU
        self.slide_h = self.prs.slide_height / EMU
        # マスターの固定要素
        self.master_texts, self.master_lines = [], []
        for shp in self.prs.slide_master.shapes:
            if shp.is_placeholder:
                continue
            if shp.shape_type == 9:
                self.master_lines.append((shp.name, shp.top / EMU))
            elif shp.has_text_frame and shp.text_frame.text.strip():
                self.master_texts.append((shp.name, shp.text_frame.text.strip()))
        self.master_footer_tops = [shp.top / EMU for shp in self.prs.slide_master.placeholders
                                   if _ph_type(shp) in ("dt", "ftr", "sldNum")]
        # レイアウト
        self.layouts = {}
        for L in self.prs.slide_layouts:
            phs, pics, texts, arrows = {}, [], [], False
            for shp in L.shapes:
                if shp.is_placeholder:
                    phs[shp.name] = (shp.left / EMU, shp.top / EMU, shp.width / EMU, shp.height / EMU,
                                     _ph_type(shp))
                elif shp.shape_type == 13:
                    pics.append(shp.name)
                elif shp.has_text_frame and shp.text_frame.text.strip():
                    t = shp.text_frame.text.strip()
                    if t in ARROW_CHARS:
                        arrows = True
                    else:
                        texts.append(t)
            self.layouts[L.name] = {"placeholders": phs, "pictures": pics, "fixed_texts": texts, "arrow": arrows}

    # -------------------------------------------------- 参照の解決
    def color(self, ref):
        """"accent1" / "dk2" / "cust:名前" / "#RRGGBB" / "RRGGBB" を RRGGBB に"""
        if not ref:
            return None
        ref = str(ref).strip()
        if ref.startswith("#"):
            return ref[1:].upper()
        if re.fullmatch(r"[0-9A-Fa-f]{6}", ref):
            return ref.upper()
        if ref.startswith("cust:"):
            nm = ref[5:]
            for n, h in self.custom_colors:
                if n == nm:
                    return h
            return None
        return self.theme_colors.get(ref)

    def color_label(self, hexv):
        """その色がテンプレートのどこにあるか（説明用）"""
        out = [k for k, v in self.theme_colors.items() if v == hexv]
        out += [f"カスタム「{n}」" for n, h in self.custom_colors if h == hexv]
        return "・".join(out) or "テンプレート外"



# ------------------------------------------------------------ 解決（slide_kit / deck_tools が使う）
def resolve_colors(prof, facts):
    """役割 → RRGGBB。旧名（ink など）も同じ値で引けるようにする"""
    pal = {}
    for role, _, _ in COLOR_ROLES:
        h = facts.color(prof["colors"].get(role))
        if h:
            pal[role] = h
    for old, role in LEGACY_COLOR.items():
        if role in pal:
            pal[old] = pal[role]
    return pal


def resolve_geometry(prof, facts):
    """本文エリアと余白（インチ）。テンプレートのガイド線とレイアウトから読み、プロファイルの [geometry] で上書きできる"""
    g = {"slide_w": facts.slide_w, "slide_h": facts.slide_h}
    v = facts.guides["vert"]
    phs = facts.layouts.get(prof["layouts"].get("body", ""), {}).get("placeholders", {})
    msg = phs.get(ph_match(prof["placeholders"].get("message", "message"), phs))
    cont = phs.get(ph_match(prof["placeholders"].get("content", "content"), phs))
    if len(v) >= 2:
        g["margin_left"], g["margin_right"] = v[0], v[-1]
    elif msg:
        g["margin_left"], g["margin_right"] = msg[0], msg[0] + msg[2]
    else:
        g["margin_left"], g["margin_right"] = 0.5, facts.slide_w - 0.5
    if cont:
        g["body_top"], g["body_bottom"] = cont[1], cont[1] + cont[3]
    else:
        g["body_top"], g["body_bottom"] = 2.25, facts.slide_h - 1.2
    lines = [y for _, y in facts.master_lines if y > g["body_bottom"]]
    feet = [y for y in facts.master_footer_tops if y > g["body_bottom"]]
    g["footer_top"] = min(lines) if lines else (min(feet) if feet else facts.slide_h - 0.4)
    for k, val in prof.get("geometry", {}).items():
        g[k] = float(val)
    return g


def layout_name(prof, name):
    """役割名ならレイアウト名に。実名ならそのまま"""
    return prof["layouts"].get(name, name)


def layout_role(prof, actual):
    for r, n in prof["layouts"].items():
        if n == actual:
            return r
    return None


def ph_name(prof, name):
    return prof["placeholders"].get(name, name)


def ph_role(prof, actual):
    for r, n in prof["placeholders"].items():
        if n == actual:
            return r
    return actual


# ------------------------------------------------------------ profile-init：テンプレートから下書きを作る
_CUST_HINTS = [  # カスタム色の名前から役割を推定する語。色相の語（red・blue など）では推定しない（ブランドの赤を
                 # ネガティブ色と取り違えないため）。意味の語（emphasis・negative・others など）だけを見る
    ("good", ("traffic green", "signal green", "good", "success", "良い")), ("warn", ("amber", "warn", "caution", "注意")),
    ("neg", ("negative", "ネガティブ", "マイナス", "bad")), ("sticky", ("sticky", "付箋", "ステッカー")),
    ("note", ("notes", "note)", "注記", "dark gray", "dark grey")), ("rule", ("line", "rule", "罫線", "border")),
    ("bg_hi", ("pale", "background", "highlight", "背景")), ("other", ("others", "その他", "比較対象")),
    ("emph2", ("2nd", "second", "第2")), ("equal", ("equal", "同等")),
    ("emph", ("emphasis", "強調")), ("base", ("ink", "base", "基本", "primary")),
]
_THEME_FALLBACK = {"base": "accent1", "emph": "accent2", "emph2": "accent3", "equal": "accent4", "other": "accent5",
                   "neg": "accent6", "text": "dk1", "white": "lt1", "bg_soft": "lt2", "bg_hi": "lt2"}
_LITERAL_FALLBACK = {"good": "#2E9E6B", "warn": "#F2B134", "rule": "#BFC5CC", "note": "#5B6573",
                     "sticky": "#FFF27A", "answer": "#D9ECFF"}


_TYPE_GUESS = {"message": "type:title", "title": "type:ctrTitle", "subtitle": "type:subTitle",
               "content": "type:body", "body": "type:body"}


def init_toml(template):
    f = Facts(template)
    picked, how = {}, {}
    # 1) テーマ枠で決まるもの
    for role in ("text", "white", "bg_soft"):
        picked[role], how[role] = _THEME_FALLBACK[role], "テーマ枠"
    # 2) カスタム色の名前から推定
    used = set()
    for name, hexv in f.custom_colors:
        low = name.lower()
        for role, words in _CUST_HINTS:
            if role in picked or role in used:
                continue
            if any(w in low for w in words):
                slot = next((k for k, v in f.theme_colors.items() if v == hexv and k.startswith("accent")), None)
                picked[role] = slot or f"cust:{name}"
                how[role] = f"カスタム色「{name}」の名前から推定"
                used.add(role)
                break
    # 3) 残りは、テーマカラーの明るさ・鮮やかさから推定する（adopt と同じ推定。人が確認する）
    guess, why = choose_roles({k: v for k, v in f.theme_colors.items() if v})
    guess["answer"], why["answer"] = "D9ECFF", "ツール用"
    for role, _, _ in COLOR_ROLES:
        if role in picked:
            continue
        h = guess.get(role) or _LITERAL_FALLBACK.get(role, "#000000").lstrip("#")
        slot = next((k for k in ("dk1", "lt1", "dk2", "lt2", "accent1", "accent2", "accent3", "accent4", "accent5", "accent6")
                     if f.theme_colors.get(k) == h), None)
        picked[role] = slot or f"#{h}"
        how[role] = f"要確認：{why.get(role, '既定値')}"
    # レイアウト
    lay, lay_how = {}, {}
    names = list(f.layouts)
    taken = set()
    for role, _, words in LAYOUT_ROLES:
        hit = next((n for n in names if n not in taken and any(w.lower() in n.lower() for w in words)), None)
        if hit:
            lay[role], lay_how[role] = hit, "名前から推定"
            taken.add(hit)
        else:
            lay[role], lay_how[role] = "", "要確認：該当なし（無ければ空のまま）"
    # プレースホルダ
    all_ph = sorted({p for L in f.layouts.values() for p in L["placeholders"]})
    ph, ph_how = {}, {}
    for role, _ in PH_ROLES:
        if role in all_ph:
            ph[role], ph_how[role] = role, "同名"
        elif role == "classification" and "date" in all_ph:
            ph[role], ph_how[role] = "date", "表紙の date 欄を機密区分に使う"
        elif role in _TYPE_GUESS:
            ph[role], ph_how[role] = _TYPE_GUESS[role], "名前で当たらないので枠の種類で指定（要確認）"
        else:
            ph[role], ph_how[role] = "", "要確認：該当なし（無ければ空のまま）"

    q = lambda s: '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'
    L = []
    L.append("# template_profile.toml — テンプレートと「役割」の対応表")
    L.append(f"# {os.path.basename(template)} から deck_tools.py profile-init で生成（{datetime.date.today()}）。")
    L.append("# 値（色コード・座標・フォント）はここに書かない。テンプレートが持ち主で、ここは「どれを何に使うか」だけ。")
    L.append("# 「要確認」の行は人が確かめてから消す。色の意味（どれが強調・ネガティブ・その他か）は、名前から推定した行も含めて人が確かめる。")
    L.append("# 確かめたら deck_tools.py profile-check で検査する。")
    L.append("")
    L.append("[meta]")
    L.append(f"template = {q(os.path.basename(template))}")
    L.append("")
    L.append("# 色の役割 → テンプレートの色の参照")
    L.append('# 参照の書き方："accent1"〜"accent6"・"dk1"・"lt1"・"dk2"・"lt2"（テーマ枠）／"cust:名前"（カスタム色）／"#RRGGBB"（テンプレートに無い色）')
    L.append("[colors]")
    for role, _, desc in COLOR_ROLES:
        hexv = f.color(picked[role]) or "?"
        L.append(f"{role:<7} = {q(picked[role]):<30} # {desc}（{hexv}、{how[role]}）")
    L.append("")
    L.append("# 色の組み合わせ（役割名で書く）")
    L.append("[sets]")
    L.append('series = ["base", "emph2", "equal", "other", "emph"]   # 系列色の既定順')
    L.append('heat   = ["base", "emph2", "bg_hi"]                     # ヒートマップ（高・中・低）')
    L.append('signal = { good = "good", warn = "warn", bad = "neg" }   # 信号機（凡例付きの判定）')
    L.append('mark   = { pos = "emph", neu = "white", neg = "neg" }   # 評価記号（ポジティブ／ニュートラル／ネガティブ）')
    L.append("")
    L.append("[lines]")
    L.append('default = "note"   # slide_kit が引く線の既定色（テンプレートの既定の線の色とそろえる）')
    L.append("")
    L.append("# レイアウトの役割 → テンプレートのレイアウト名。無い役割は空にする（slide_kit とルールは「無い」として扱う）")
    L.append(f"# このテンプレートのレイアウト：{' / '.join(names)}")
    L.append("[layouts]")
    for role, desc, _ in LAYOUT_ROLES:
        L.append(f"{role:<13} = {q(lay[role]):<24} # {desc}（{lay_how[role]}）")
    L.append("")
    L.append("# プレースホルダの役割 → テンプレートの枠の名前（全レイアウト共通）")
    L.append(f"# このテンプレートの枠：{' / '.join(all_ph)}")
    L.append("[placeholders]")
    for role, desc in PH_ROLES:
        L.append(f"{role:<16} = {q(ph[role]):<20} # {desc}（{ph_how[role]}）")
    L.append("")
    L.append("# 本文エリアと余白は、テンプレートのガイド線と「body」レイアウトの図表エリアから自動で読む。")
    L.append("# 読み違えるときだけ、ここでインチ単位で上書きする。")
    L.append("[geometry]")
    g = resolve_geometry({"layouts": lay, "placeholders": ph, "geometry": {}}, f)
    for k in ("margin_left", "margin_right", "body_top", "body_bottom", "footer_top"):
        L.append(f"# {k} = {g[k]:.3f}")
    return "\n".join(L) + "\n"


# ------------------------------------------------------------ profile-check：対応表とテンプレートの突き合わせ
def _rgb(h):
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def color_dist(a, b):
    return sum((x - y) ** 2 for x, y in zip(_rgb(a), _rgb(b))) ** 0.5


def check(prof, tpl=None, facts=None):
    """対応表とテンプレートの突き合わせ。[(ERROR|WARN|INFO, 文)]"""
    tpl = tpl or template_path(prof)
    f = facts or Facts(tpl)
    out = []
    add = lambda lv, t: out.append((lv, t))
    for role, _, _ in COLOR_ROLES:
        ref = prof["colors"].get(role)
        if not ref:
            add("ERROR", f"色の役割 {role} が未設定")
            continue
        h = f.color(ref)
        if not h:
            add("ERROR", f"色の役割 {role} の参照「{ref}」がテンプレートに見つからない")
        elif str(ref).startswith("#") and role not in ("sticky", "answer"):
            add("INFO", f"色の役割 {role} はテンプレート外の色（{ref}）。PowerPoint でも同じ色を使うなら、テンプレートのカスタム色に足す")
    for k, roles in prof["sets"].items():
        vals = roles.values() if isinstance(roles, dict) else roles
        for r in vals:
            if r not in COLOR_DESC:
                add("ERROR", f"[sets] {k} に未知の役割「{r}」")
    meaning = ("base", "emph", "emph2", "neg", "other", "good", "warn")
    cols = {r: f.color(prof["colors"].get(r)) for r in meaning}
    for i, a in enumerate(meaning):
        for b in meaning[i + 1:]:
            if cols[a] and cols[b] and color_dist(cols[a], cols[b]) < 60:
                add("ERROR" if {a, b} & {"emph", "neg"} else "WARN",
                    f"色の役割 {a}（{cols[a]}）と {b}（{cols[b]}）がほぼ同じ色。意味の違う役割が見分けられない"
                    "（例：ブランドの強調色が赤なら、ネガティブ色を別の色にする）")
    if cols.get("base"):
        r, g_, b = _rgb(cols["base"])
        if (0.2126 * r + 0.7152 * g_ + 0.0722 * b) / 255 > 0.55:
            add("WARN", f"基本色 base（{cols['base']}）が明るい。行見出しの箱に白字を載せると読みにくい")
    lr = prof["lines"].get("default", "note")
    lh, th = f.color(prof["colors"].get(lr)), f.defaults.get("line_hex")
    if lh and th and lh != th:
        add("WARN", f"[lines] default={lr}（{lh}）が、テンプレートの既定の線の色（{th}）と違う")
    for role, desc, _ in LAYOUT_ROLES:
        n = prof["layouts"].get(role, "")
        if n and n not in f.layouts:
            add("ERROR", f"レイアウトの役割 {role} の「{n}」がテンプレートに無い（{list(f.layouts)}）")
        if not n and role in ("body", "message_only"):
            add("ERROR", f"レイアウトの役割 {role}（{desc}）は必須")
        if not n and role not in ("body", "message_only"):
            add("INFO", f"レイアウトの役割 {role}（{desc}）は無し。ルールとツールは「無い」として扱う")
    for role, desc in PH_ROLES:
        n = prof["placeholders"].get(role, "")
        if n and not any(ph_match(n, L["placeholders"]) for L in f.layouts.values()):
            add("ERROR", f"枠の役割 {role} の「{n}」がどのレイアウトにも無い")
    body = f.layouts.get(prof["layouts"].get("body", ""), {}).get("placeholders", {})
    if prof["layouts"].get("body") and not ph_match(prof["placeholders"].get("message", ""), body):
        add("ERROR", "body レイアウトでメッセージ枠（message）が見つからない。[placeholders] message に枠の名前か \"type:title\" を書く")
    if body and not ph_match(prof["placeholders"].get("content", ""), body):
        add("WARN", "body レイアウトに図表エリア（content）が無いため、本文エリアを既定値で推定している。[geometry] で指定する")
    for role in ("tracker", "footnote", "source", "chart_title", "unit"):
        if not ph_match(prof["placeholders"].get(role, ""), body):
            add("INFO", f"body レイアウトに {PH_DESC[role]}（{role}）の枠が無い → slide_kit が決まった位置に文字で描く")
    return out


# ------------------------------------------------------------ profile-doc：テンプレートの中身の要約（03 §0 の参照先）
def doc(prof, tpl=None):
    tpl = tpl or template_path(prof)
    f = Facts(tpl)
    pal = resolve_colors(prof, f)
    geo = resolve_geometry(prof, f)
    lay = prof["layouts"]; ph = prof["placeholders"]
    W = []
    W.append(f"# テンプレートの中身：{os.path.basename(tpl)}（{os.path.basename(prof['_path'])} で役割に対応づけ）")
    W.append("")
    W.append("> `python deck_tools.py summary` がその場でテンプレートから読んで出している（ファイルに保存しないので古くならない）。"
             "ここに出る値は**テンプレートが持っている事実**なので、Claude は作り直さず、レイアウト・枠・役割名で使うだけにする（`03_design_rules.md` §0）。")
    W.append("")
    W.append("## レイアウトと枠")
    W.append("")
    W.append("| 役割 | 意味 | テンプレートのレイアウト | 使える枠（役割名） |")
    W.append("|---|---|---|---|")
    def roles_in(phs):
        out = []
        for r, _ in PH_ROLES:
            if ph_match(ph.get(r, ""), phs):
                out.append(r)
        return out
    for role in LAYOUT_ORDER:
        desc = LAYOUT_DESC[role]
        n = lay.get(role, "")
        if not n:
            W.append(f"| `{role}` | {desc} | （無し） | |")
            continue
        miss = [r for r in ("tracker", "chart_title", "unit", "footnote", "source")
                if r not in roles_in(f.layouts[n]["placeholders"]) and role not in ("cover", "section", "toc", "blank")]
        note = f"（枠が無いので slide_kit が描く：{', '.join(miss)}）" if miss else ""
        W.append(f"| `{role}` | {desc} | {n} | {', '.join(roles_in(f.layouts[n]['placeholders']))}{note} |")
    W.append("")
    W.append("## 色")
    W.append("")
    W.append("| 役割 | 意味 | 値 | テンプレート上の場所 |")
    W.append("|---|---|---|---|")
    for role, _, desc in COLOR_ROLES:
        h = pal.get(role, "?")
        W.append(f"| `{role}` | {desc} | {h} | {f.color_label(h)} |")
    s = prof["sets"]
    W.append("")
    W.append(f"- 系列色の既定順：{' → '.join(s.get('series', []))}")
    W.append(f"- ヒートマップ（高・中・低）：{' ＞ '.join(s.get('heat', []))}")
    sig = s.get("signal", {}); mk = s.get("mark", {})
    W.append(f"- 信号機：良い＝{sig.get('good')}、注意＝{sig.get('warn')}、悪い＝{sig.get('bad')}")
    W.append(f"- 評価記号：ポジティブ＝{mk.get('pos')}、ニュートラル＝{mk.get('neu')}、ネガティブ＝{mk.get('neg')}")
    W.append("")
    W.append("## フォント・段落・既定スタイル")
    W.append("")
    mj, mn = f.fonts.get("majorFont", {}), f.fonts.get("minorFont", {})
    W.append(f"- テーマフォント：見出し＝{mj.get('ea')}＋{mj.get('latin')}、本文＝{mn.get('ea')}＋{mn.get('latin')}")
    marks = [(b or "記号なし") for b in f.bullets]
    W.append("- 段落レベルの記号：" + "、".join(f"レベル{i}＝{m}" for i, m in enumerate(marks)))
    d = f.defaults
    lr = prof["lines"].get("default", "note")
    def slot_role(slot):
        h = f.color(f.clr_map.get(slot, slot)) if slot else None
        rs = [r for r, _, _ in COLOR_ROLES if pal.get(r) == h and r not in ("sticky", "answer")]
        return f"{slot}（{'・'.join(rs) or '役割なし'}）"
    W.append(f"- 図形の既定：塗り＝{slot_role(d.get('shape_fill'))}、枠線＝{d.get('shape_line')}、文字色＝{slot_role(d.get('shape_text'))}")
    W.append(f"- 線の既定：{d.get('line_hex')}・{d.get('line_pt')}pt（役割 `{lr}` に対応）")
    W.append(f"- テキストボックスの既定：余白{'0' if d.get('textbox_inset0') else 'あり'}・自動調整{d.get('textbox_autofit')}")
    W.append("")
    W.append("## ガイドと本文エリア（インチ）")
    W.append("")
    W.append(f"- スライド：{geo['slide_w']:.3f} × {geo['slide_h']:.3f}")
    W.append(f"- 左右の余白：{geo['margin_left']:.3f} ／ {geo['margin_right']:.3f}")
    W.append(f"- 本文エリア：上端 {geo['body_top']:.3f} ／ 下端 {geo['body_bottom']:.3f}")
    W.append(f"- フッターの境界（区切り線）：{geo['footer_top']:.3f}（これより下に図形を置かない）")
    W.append(f"- ガイド線：縦 {f.guides['vert']}、横 {f.guides['horz']}")
    W.append("")
    W.append("## 固定要素と機能の有無")
    W.append("")
    cov = f.layouts.get(lay.get("cover", ""), {})
    sec = f.layouts.get(lay.get("section", ""), {})
    ci = f.layouts.get(lay.get("chart_insight", ""), {})
    has_ph = lambda role: any(ph_match(ph.get(role, ""), L["placeholders"]) for L in f.layouts.values())
    W.append(f"- トラッカー欄：{'あり' if has_ph('tracker') else '無し（章の位置は中扉・目次で示す）'}")
    W.append(f"- 表紙の機密区分欄：{'あり' if ph_match(ph.get('classification', ''), cov.get('placeholders', {})) else '無し'}")
    W.append(f"- 表紙の固定文字（人が PowerPoint で直す）：{' ／ '.join(cov.get('fixed_texts', [])) or '無し'}")
    W.append(f"- 表紙の画像：{len(cov.get('pictures', []))}点、中扉の画像：{len(sec.get('pictures', []))}点（触らない・重ねない）")
    W.append(f"- チャート＋示唆の丸矢印：{'レイアウトに入っている（自分で置かない）' if ci.get('arrow') else 'レイアウトに無い（slide_kit が置く）'}")
    org = [t for _, t in f.master_texts if "‹#›" not in t and not t.isdigit()]
    W.append(f"- 全ページ下の固定文字：{' ／ '.join(org) or '無し'}")
    return "\n".join(W) + "\n"


# ------------------------------------------------------------ adopt：手持ちの PPTX の見た目に合わせてテンプレートを作り直す
# 骨組み（レイアウト・枠の名前・ガイド・既定スタイル）はこのスキルの 01_template.pptx のまま、
# 見た目（テーマカラー・フォント・ロゴ・組織名・スライドの大きさ）だけを手持ちの PPTX から取る。
# 枠の名前が変わらないので、対応表は役割名のまま使え、ルール・部品・見本はそのまま動く。
ADOPT_CUSTOM = [  # 役割, カスタム色の名前（意味の名前にする。色相の名前は付けない）
    ("base", "Base"), ("emph", "Emphasis"), ("emph2", "2nd emphasis"), ("equal", "Equal weight"),
    ("bg_hi", "Pale (background)"), ("bg_soft", "Soft (background 2)"), ("other", "Others"), ("rule", "Line"),
    ("note", "Dark gray (notes)"), ("text", "Text"), ("neg", "Negative"), ("good", "Traffic green"),
    ("warn", "Traffic amber"), ("sticky", "Sticky (review note)"),
]
# 01_template.pptx のマスター・レイアウトに直書きされている色 → 役割（作り直すときに置き換える）
_BASE_HEX_ROLE = {"0E2841": "base", "5B6573": "note", "8C96A3": "other", "58B4E6": "emph2", "A9C4E4": "equal",
                  "1A1A1A": "text", "1F6FEB": "emph", "E6ECF3": "bg_hi", "EEF1F5": "bg_soft", "BFC5CC": "rule",
                  "D64541": "neg", "2E9E6B": "good", "F2B134": "warn"}


def _lum(h):
    r, g, b = _rgb(h)
    return (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255


def _sat(h):
    r, g, b = (v / 255 for v in _rgb(h))
    mx, mn = max(r, g, b), min(r, g, b)
    return 0 if mx == 0 else (mx - mn) / mx


def _mix(h, other, t):
    """h を other に t の割合で寄せる（t=0.9 なら other にほぼ寄る）"""
    a, b = _rgb(h), _rgb(other)
    return "".join(f"{round(x + (y - x) * t):02X}" for x, y in zip(a, b))


def choose_roles(theme):
    """手持ちのテーマカラーから、役割ごとの色を推定する。推定の理由も返す（人が確かめるため）"""
    acc = [theme.get(f"accent{i}") for i in range(1, 7)]
    acc = [a for a in acc if a]
    why, c = {}, {}
    cands = [theme.get("dk2")] + acc
    dark = [h for h in cands if h and _lum(h) < 0.35 and _sat(h) > 0.15]
    if dark:
        c["base"], why["base"] = dark[0], "テーマの濃い色（dk2→accent の順で最初の濃い色）"
    else:
        h = min((h for h in cands if h), key=_lum)
        c["base"] = h if _lum(h) < 0.45 else _mix(h, "000000", 0.45)
        why["base"] = "一番濃いテーマ色（明るければ黒に寄せた）"
    vivid = [h for h in acc if _sat(h) > 0.35 and 0.15 < _lum(h) < 0.75 and color_dist(h, c["base"]) > 60]
    c["emph"] = vivid[0] if vivid else _mix(c["base"], "FFFFFF", 0.35)
    why["emph"] = "最初の鮮やかなアクセント色" if vivid else "鮮やかな色が無いので基本色を明るくした"
    rest = [h for h in vivid[1:] if color_dist(h, c["emph"]) > 80 and color_dist(h, "D64541") > 120
            and color_dist(h, "2E9E6B") > 90 and color_dist(h, "F2B134") > 90]   # 信号の色と紛れない色
    c["emph2"] = rest[0] if rest else _mix(c["emph"], "FFFFFF", 0.4)
    why["emph2"] = "2番目の鮮やかなアクセント色" if rest else "強調色を明るくした"
    c["equal"], why["equal"] = _mix(c["base"], "FFFFFF", 0.6), "基本色を淡くした"
    c["bg_hi"], why["bg_hi"] = _mix(c["base"], "FFFFFF", 0.9), "基本色をごく淡くした"
    lt2 = theme.get("lt2")
    c["bg_soft"] = lt2 if lt2 and _lum(lt2) > 0.85 else "F2F2F2"
    why["bg_soft"] = "テーマの lt2" if c["bg_soft"] == lt2 else "既定の淡いグレー"
    grays = [h for h in acc if _sat(h) < 0.15 and 0.35 < _lum(h) < 0.75]
    c["other"] = grays[0] if grays else "8C96A3"
    why["other"] = "テーマのグレー系アクセント" if grays else "既定のグレー"
    c["rule"], c["note"], why["rule"], why["note"] = "BFC5CC", "5B6573", "既定（中立のグレー）", "既定（中立のグレー）"
    c["text"], why["text"] = theme.get("dk1") or "1A1A1A", "テーマの dk1"
    c["neg"], why["neg"] = "D64541", "既定の赤"
    if color_dist(c["neg"], c["emph"]) < 120:
        c["neg"], why["neg"] = "B23A48", "要確認：強調色が赤系なので、ネガティブ色と見分けにくい（人が決める）"
    c["good"], c["warn"], c["sticky"] = "2E9E6B", "F2B134", "FFF27A"
    why["good"] = why["warn"] = "既定の信号色"
    why["sticky"] = "ツール用"
    return c, why


# ------------------------------------------------------------ adopt の補助（見本スライド・表紙写真・裏表紙・実際のフォント）
_R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
BACK_COVER_LAYOUT = "12_裏表紙"

# 見本スライドの色の呼び名 → 役割の呼び名（色相の名前は、取り込んだ先の色と合わなくなるので役割の名前にする）
_SAMPLE_WORDS = [
    ("インク（基本色）", "基本色"), ("ブルー（強調）", "強調色"), ("スカイ（第2強調）", "第2強調色"),
    ("ティント（同等）", "同等色"), ("ペール（背景）", "背景ハイライト"), ("グレー（その他）", "その他色"),
    ("レッド（ネガティブ）", "ネガティブ色"),
    ("インク＋グレーで組み", "基本色＋グレーで組み"), ("1か所だけをブルーにする", "1か所だけを強調色にする"),
    ("「ブルー1か所」、他はインクとグレー", "「強調色1か所」、他は基本色とグレー"),
    ("インク＞スカイ＞ペール", "基本色＞第2強調色＞背景ハイライト"),
    ("だけインク、他はペール", "だけ基本色、他は背景ハイライト"), ("インクの箱", "基本色の箱"),
    ("太字（インク）", "太字（基本色）"), ("だけブルーに", "だけ強調色に"),
]


def _direct_latin_font(prs, share=0.6):
    """資料の本文が直接指定しているフォント（6割以上がその1つなら返す）。テーマのフォントと同じなら None"""
    from collections import Counter
    c = Counter()
    for sl in prs.slides:
        for e in sl._element.iter("{%s}latin" % NS["a"]):
            if etree.QName(e.getparent()).localname in ("rPr", "defRPr", "endParaRPr") and e.get("typeface"):
                c[e.get("typeface")] += 1
    if not c:
        return None
    name, n = c.most_common(1)[0]
    if name.startswith("+") or n < share * sum(c.values()):
        return None
    minor = _theme_root(prs).find(".//a:fontScheme/a:minorFont/a:latin", NS)
    return None if minor is not None and minor.get("typeface") == name else name


def _is_office_default_scheme(cs):
    if cs is None:
        return False
    v = lambda t: (cs.find(f"a:{t}/a:srgbClr", NS).get("val").upper() if cs.find(f"a:{t}/a:srgbClr", NS) is not None else "")
    return (v("accent1"), v("accent2")) in (("4472C4", "ED7D31"), ("156082", "E97132"))


def _rebuild_scheme(cs, roles):
    """dk2＝基本色（タイトル）、lt2＝ごく淡い背景、accent1〜6＝強調・基本・その他・同等・第2強調・背景ハイライト"""
    a = NS["a"]
    want = {"dk1": roles.get("text", "000000"), "lt1": "FFFFFF", "dk2": roles["base"], "lt2": roles.get("bg_soft", "F2F2F2"),
            "accent1": roles["emph"], "accent2": roles["base"], "accent3": roles.get("other", "A5A5A5"),
            "accent4": roles.get("equal", roles["base"]), "accent5": roles.get("emph2", roles["emph"]),
            "accent6": roles.get("bg_hi", "EEEEEE"), "hlink": roles["emph"], "folHlink": roles.get("note", "6B7280")}
    for tag, val in want.items():
        e = cs.find(f"a:{tag}", NS)
        if e is None:
            continue
        for ch in list(e):
            e.remove(ch)
        etree.SubElement(e, "{%s}srgbClr" % a, val=val)
    cs.set("name", "Adopted")


def _full_bleed_pic(slide, prs):
    area = prs.slide_width * prs.slide_height
    pics = [p for p in slide.shapes if p.shape_type == 13 and p.width * p.height >= 0.8 * area]
    return max(pics, key=lambda p: p.width * p.height) if pics else None


def _set_white_text(shape_el):
    """表紙写真の上の文字：白＋うすい影（写真の明るい部分でも読めるように。元資料の表紙の作り）"""
    a = NS["a"]
    def fill_first(rpr):
        for ch in list(rpr):
            if etree.QName(ch).localname in ("solidFill", "noFill", "gradFill", "schemeClr", "effectLst"):
                rpr.remove(ch)
        idx = 1 if len(rpr) and etree.QName(rpr[0]).localname == "ln" else 0
        sf = etree.Element("{%s}solidFill" % a); etree.SubElement(sf, "{%s}srgbClr" % a, val="FFFFFF")
        ef = etree.fromstring('<a:effectLst xmlns:a="%s"><a:outerShdw blurRad="50800" dist="12700" dir="5400000" '
                              'algn="t" rotWithShape="0"><a:srgbClr val="000000"><a:alpha val="45000"/></a:srgbClr>'
                              '</a:outerShdw></a:effectLst>' % a)
        rpr.insert(idx, sf); rpr.insert(idx + 1, ef)
    tx = shape_el.find(".//p:txBody", NS)
    if tx is None:
        return
    lst = tx.find("a:lstStyle", NS)
    if lst is None:
        lst = etree.Element("{%s}lstStyle" % a); tx.insert(1, lst)
    lvl = lst.find("a:lvl1pPr", NS)
    if lvl is None:
        lvl = etree.SubElement(lst, "{%s}lvl1pPr" % a)
    d = lvl.find("a:defRPr", NS)
    if d is None:
        d = etree.SubElement(lvl, "{%s}defRPr" % a)
    fill_first(d)
    for r in tx.iter("{%s}rPr" % a, "{%s}endParaRPr" % a):
        fill_first(r)


def _put_photo(layout, blob, prs):
    import io
    from pptx.oxml.shapes.picture import CT_Picture
    _, rid = layout.part.get_or_add_image_part(io.BytesIO(blob))
    tree = layout._element.find("p:cSld/p:spTree", NS)
    nid = max([int(e.get("id")) for e in tree.iter("{%s}cNvPr" % NS["p"]) if e.get("id", "").isdigit()] + [1]) + 1
    pic = CT_Picture.new_pic(nid, "Cover photo", "", rid, 0, 0, prs.slide_width, prs.slide_height)
    tree.insert(2, pic)                                          # 一番奥（nvGrpSpPr・grpSpPr の次）
    for shp in layout.shapes:
        if shp.has_text_frame:
            _set_white_text(shp._element)
    return pic


def _carry_cover_look(prs, src, cover, cover_photo, notes):
    """資料の1枚目から、全面写真・ロゴの位置・ロゴの台座（白い角丸など）を表紙レイアウトに移す"""
    import copy as _copy
    if not len(src.prs.slides):
        return
    s1 = src.prs.slides[0]
    sx, sy = prs.slide_width / src.prs.slide_width, prs.slide_height / src.prs.slide_height
    photo = _full_bleed_pic(s1, src.prs) if cover_photo else None
    small = [p for p in s1.shapes if p.shape_type == 13 and p is not photo]
    logo_src = min(small, key=lambda p: p.width * p.height) if small else None
    logo_dst = [p for p in cover.shapes if p.shape_type == 13 and p.name != "Cover photo"]
    if logo_src is not None and logo_dst:
        L = min(logo_dst, key=lambda p: p.width * p.height)
        L.left, L.top = int(logo_src.left * sx), int(logo_src.top * sy)
        L.width, L.height = int(logo_src.width * sx), int(logo_src.height * sy)
        for shp in s1.shapes:                                    # ロゴを囲む台座（写真でも図でもない図形）
            if shp.shape_type == 1 and shp is not photo and not (shp.has_text_frame and shp.text_frame.text.strip()) \
                    and shp.left <= logo_src.left and shp.top <= logo_src.top \
                    and shp.left + shp.width >= logo_src.left + logo_src.width \
                    and shp.top + shp.height >= logo_src.top + logo_src.height:
                plate = _copy.deepcopy(shp._element)
                plate.find(".//p:cNvPr", NS).set("name", "Logo plate")
                for off in plate.iter("{%s}off" % NS["a"]):
                    off.set("x", str(int(int(off.get("x")) * sx))); off.set("y", str(int(int(off.get("y")) * sy)))
                for ext in plate.iter("{%s}ext" % NS["a"]):
                    if ext.get("cx") is not None:
                        ext.set("cx", str(int(int(ext.get("cx")) * sx))); ext.set("cy", str(int(int(ext.get("cy")) * sy)))
                L._element.addprevious(plate)
                break
        notes.append("ロゴ（資料の表紙と同じ位置%s）" % ("・台座つき" if cover.shapes and any(s.name == "Logo plate" for s in cover.shapes) else ""))
    if photo is not None:
        _put_photo(cover, photo.image.blob, prs)
        notes.append("表紙の全面写真（文字は白。外すときは --no-cover-photo）")


def _clone_layout(prs, src_layout, name):
    """レイアウトを複製してマスターの最後に足す（画像などの関係も写す）"""
    import copy as _copy
    from pptx.opc.packuri import PackURI
    from pptx.parts.slide import SlideLayoutPart
    pkg = prs.part.package
    used = {str(p.partname) for p in pkg.iter_parts()}
    k = 1
    while f"/ppt/slideLayouts/slideLayout{k}.xml" in used:
        k += 1
    el = _copy.deepcopy(src_layout._element)
    el.find("p:cSld", NS).set("name", name)
    part = SlideLayoutPart(PackURI(f"/ppt/slideLayouts/slideLayout{k}.xml"), src_layout.part.content_type, pkg, el)
    remap = {}
    for rId, rel in src_layout.part.rels.items():
        if rel.is_external:
            remap[rId] = part.rels.get_or_add_ext_rel(rel.reltype, rel.target_ref)
        else:
            remap[rId] = part.relate_to(rel.target_part, rel.reltype)
    for e in el.iter():
        for att in list(e.attrib):
            if att.startswith("{%s}" % _R_NS) and e.get(att) in remap:
                e.set(att, remap[e.get(att)])
    master = prs.slide_master
    rid = master.part.relate_to(part, RT.SLIDE_LAYOUT)
    lst = master._element.find("p:sldLayoutIdLst", NS)
    ids = [int(x.get("id")) for x in prs.part._element.iter("{%s}sldMasterId" % NS["p"])]
    for m in prs.slide_masters:
        ids += [int(x.get("id")) for x in m._element.iter("{%s}sldLayoutId" % NS["p"])]
    new = etree.SubElement(lst, "{%s}sldLayoutId" % NS["p"])
    new.set("id", str(max(ids + [2147483648]) + 1)); new.set("{%s}id" % _R_NS, rid)
    return next(L for L in prs.slide_layouts if L.name == name)


def _ensure_back_cover(prs, src, cover, cover_photo, notes):
    """裏表紙（12_裏表紙）：表紙を複製して作る。資料の最終ページに別の全面写真があればそれにする"""
    have = next((L for L in prs.slide_layouts if L.name == BACK_COVER_LAYOUT), None)
    if have is not None or cover is None:
        return have
    back = _clone_layout(prs, cover, BACK_COVER_LAYOUT)
    for shp in list(back.shapes):                              # 表紙の固定文字（日付・組織名の行など）は裏表紙に要らない
        if not shp.is_placeholder and shp.has_text_frame and shp.text_frame.text.strip():
            shp._element.getparent().remove(shp._element)
    if cover_photo and len(src.prs.slides) > 1:
        last = _full_bleed_pic(src.prs.slides[-1], src.prs)
        first = _full_bleed_pic(src.prs.slides[0], src.prs)
        old = next((p for p in back.shapes if p.name == "Cover photo"), None)
        if last is not None and (first is None or last.image.sha1 != first.image.sha1):
            if old is not None:
                old._element.getparent().remove(old._element)
            _put_photo(back, last.image.blob, prs)
    notes.append(f"裏表紙のレイアウト「{BACK_COVER_LAYOUT}」（役割名 back_cover）")
    return back


def _rewrite_paragraphs(root, fn):
    a = NS["a"]
    for p in root.iter("{%s}p" % a):
        runs = [r for r in p.findall("a:r", NS)]
        ts = [r.find("a:t", NS) for r in runs]
        full = "".join(t.text or "" for t in ts if t is not None)
        new = fn(full)
        if new != full and ts and ts[0] is not None:
            ts[0].text = new
            for t in ts[1:]:
                if t is not None:
                    t.text = ""


def _restyle_samples(prs, roles, recolor, th, back, notes):
    """見本スライド（使い方の5枚）を、新しい色・色の呼び名・フォント名に書き換える。裏表紙の見本も1枚足す"""
    minor = th.find(".//a:fontScheme/a:minorFont", NS)
    latin = minor.find("a:latin", NS).get("typeface") if minor is not None else "Arial"
    jp = minor.find("a:font[@script='Jpan']", NS) if minor is not None else None
    ea = jp.get("typeface") if jp is not None and jp.get("typeface") else latin
    def words(t):
        for old, new in _SAMPLE_WORDS:
            t = t.replace(old, new)
        t = re.sub(r"#([0-9A-Fa-f]{6})", lambda m: "#" + roles.get(_BASE_HEX_ROLE.get(m.group(1).upper(), ""), m.group(1)), t)
        t = re.sub(r"テーマ（[^）]*＋[^）]*）", f"テーマ（{ea}＋{latin}）", t)
        return t
    for sl in prs.slides:
        recolor(sl._element)
        _rewrite_paragraphs(sl._element, words)
        for rel in sl.part.rels.values():                       # グラフの色
            if not rel.is_external and rel.reltype == RT.CHART:
                cp = rel.target_part
                recolor(cp._element)
    if back is not None:
        s = prs.slides.add_slide(back)
        for ph in s.placeholders:
            t = _ph_type(ph)
            if t in ("ctrTitle", "title"):
                ph.text_frame.text = "裏表紙：締めの一言"
            elif t == "subTitle":
                ph.text_frame.text = "役割名 back_cover。頼まれたときだけ使う"
        for shp in s.shapes:                                    # 中身の無い枠は消す
            if shp.is_placeholder and not shp.text_frame.text.strip():
                shp._element.getparent().remove(shp._element)
    notes.append(f"見本スライド {len(prs.slides)} 枚（新しい色・呼び名に書き換え。資料を作るときは Deck() が自動で外す）")


def is_adopted(template):
    """adopt で作り直したテンプレートか（カスタム色が役割の名前になっている）"""
    try:
        lst = _theme_root(Presentation(template)).find(".//a:custClrLst", NS)
        names = {e.get("name") for e in (lst if lst is not None else [])}
        return ADOPT_CUSTOM[0][1] in names
    except Exception:
        return False


def adopt(source, base_template, out_path, org=None, logo="auto", keep_art=False, colors=None,
          keep_samples=True, cover_photo=True):
    """source（手持ちの PPTX・テンプレート）の見た目を base_template（01_template.pptx）の骨組みに移す。
    返り値：(役割→色, 推定の理由, 取り込んだもののメモ)"""
    import zipfile, io, copy as _copy
    from pptx.util import Emu as _Emu
    src = Facts(source)
    theme = {k: v for k, v in src.theme_colors.items() if v}
    roles, why = choose_roles(theme)
    for r, h in (colors or {}).items():                    # 人が決めた色で上書き（例：neg=7A1F2B）
        if r not in COLOR_DESC:
            raise ValueError(f"色の役割 {r} は無い（{', '.join(COLOR_DESC)}）")
        roles[r], why[r] = h.lstrip("#").upper(), "人が指定"
    notes = []
    prs = Presentation(base_template)
    if not keep_samples:                                      # 見本スライドを消す（--no-samples のときだけ）
        for sid in list(prs.slides._sldIdLst):
            prs.part.drop_rel(sid.rId); prs.slides._sldIdLst.remove(sid)
    # 1) テーマ：配色・フォントは手持ちのもの、カスタム色は役割の名前で作り直す
    tpart = prs.slide_master.part.part_related_by(RT.THEME)
    th = etree.fromstring(tpart.blob)
    s_th = _theme_root(src.prs)
    cs, s_cs = th.find(".//a:clrScheme", NS), s_th.find(".//a:clrScheme", NS)
    if s_cs is not None:
        cs.getparent().replace(cs, _copy.deepcopy(s_cs)); notes.append("テーマカラー")
    for kind in ("majorFont", "minorFont"):
        mine, theirs = th.find(f".//a:fontScheme/a:{kind}", NS), s_th.find(f".//a:fontScheme/a:{kind}", NS)
        if mine is None or theirs is None:
            continue
        for tag in ("latin", "ea"):
            a, b = mine.find(f"a:{tag}", NS), theirs.find(f"a:{tag}", NS)
            if a is not None and b is not None and b.get("typeface"):
                a.set("typeface", b.get("typeface"))
        jp = theirs.find("a:font[@script='Jpan']", NS)
        if jp is not None and jp.get("typeface"):
            for e in mine.findall("a:font[@script='Jpan']", NS) + mine.findall("a:ea", NS):
                e.set("typeface", jp.get("typeface"))
    notes.append("フォント（見出し：%s／本文：%s）" % (src.fonts.get("majorFont", {}).get("ea") or src.fonts.get("majorFont", {}).get("latin"),
                                                src.fonts.get("minorFont", {}).get("ea") or src.fonts.get("minorFont", {}).get("latin")))
    # 1b) 実際に使われているフォント：テーマが既定のままで、本文が直接指定のフォントで書かれている資料に合わせる
    direct = _direct_latin_font(src.prs)
    if direct:
        for kind in ("majorFont", "minorFont"):
            a = th.find(f".//a:fontScheme/a:{kind}/a:latin", NS)
            if a is not None and a.get("typeface") != direct:
                a.set("typeface", direct)
                for k in [k for k in a.attrib if k != "typeface"]:
                    del a.attrib[k]
        notes.append(f"欧文フォント「{direct}」（資料で直接指定されていたもの）")
    # 1c) テーマ配色が Office の既定のままなら、タイトル色・アクセントを役割の色で組み直す
    cs = th.find(".//a:clrScheme", NS)
    def _in_scheme(h):                                      # 人が決めた色が、すでに手持ちのテーマ配色にあるか
        return any(e.get("val", "").upper() == h.upper() for e in cs.iter("{%s}srgbClr" % NS["a"]))
    if _is_office_default_scheme(cs) or (colors and any(r in colors and not _in_scheme(roles[r]) for r in ("base", "emph"))):
        _rebuild_scheme(cs, roles)
        notes.append("テーマ配色（タイトル色＝基本色、アクセント1＝強調色）")
    lst = th.find(".//a:custClrLst", NS)
    if lst is None:
        lst = etree.SubElement(th, "{%s}custClrLst" % NS["a"])
    for e in list(lst):
        lst.remove(e)
    for r, nm in ADOPT_CUSTOM:
        cc = etree.SubElement(lst, "{%s}custClr" % NS["a"], name=nm)
        etree.SubElement(cc, "{%s}srgbClr" % NS["a"], val=roles[r])
    sp_fill = th.find(".//a:objectDefaults/a:spDef/a:spPr/a:solidFill", NS)
    if sp_fill is not None:                                   # 図形の既定の塗り＝基本色
        for e in list(sp_fill):
            sp_fill.remove(e)
        etree.SubElement(sp_fill, "{%s}srgbClr" % NS["a"], val=roles["base"])

    def recolor(root):
        for e in root.iter("{%s}srgbClr" % NS["a"]):
            if any(etree.QName(a).localname == "guide" for a in e.iterancestors()):
                continue
            r = _BASE_HEX_ROLE.get(e.get("val", "").upper())
            if r:
                e.set("val", roles[r])
    recolor(th)
    tpart._blob = etree.tostring(th, xml_declaration=True, encoding="UTF-8", standalone=True)
    for el in [prs.slide_master._element] + [L._element for L in prs.slide_layouts]:
        recolor(el)
    # 2) スライドの大きさ（違えばマスター・レイアウト・ガイドを拡大縮小する）
    sx, sy = src.prs.slide_width / prs.slide_width, src.prs.slide_height / prs.slide_height
    if abs(sx - 1) > 0.01 or abs(sy - 1) > 0.01:
        for el in [prs.slide_master._element] + [L._element for L in prs.slide_layouts] + [S._element for S in prs.slides]:
            for off in el.iter("{%s}off" % NS["a"]):
                off.set("x", str(int(int(off.get("x")) * sx))); off.set("y", str(int(int(off.get("y")) * sy)))
            for ext in el.iter("{%s}ext" % NS["a"]):
                if ext.get("cx") is not None:
                    ext.set("cx", str(int(int(ext.get("cx")) * sx))); ext.set("cy", str(int(int(ext.get("cy")) * sy)))
            for g in el.iter("{%s}guide" % NS["p15"]):
                k = sy if g.get("orient") == "horz" else sx
                g.set("pos", str(int(int(g.get("pos")) * k)))
        prs.slide_width, prs.slide_height = src.prs.slide_width, src.prs.slide_height
        notes.append(f"スライドの大きさ（{src.slide_w:.2f}×{src.slide_h:.2f} インチ。レイアウトを拡大縮小した）")
    # 3) 組織名（全ページ下）
    if org is None:
        found = [t for _, t in src.master_texts if "‹#›" not in t and not t.isdigit() and len(t) < 40]
        for L in src.prs.slide_layouts:
            for shp in L.placeholders:
                if _ph_type(shp) == "ftr" and shp.text_frame.text.strip():
                    found.append(shp.text_frame.text.strip())
        org = found[0] if found else None
    for shp in prs.slide_master.shapes:
        if not shp.is_placeholder and shp.has_text_frame and shp.name == "Organization":
            if org:
                shp.text_frame.paragraphs[0].runs[0].text = org
                for r in shp.text_frame.paragraphs[0].runs[1:]:
                    r.text = ""
                notes.append(f"組織名「{org}」")
            else:
                notes.append("組織名：見つからない（要確認。--org で指定する）")
    # 4) ロゴと、このスキルのイラスト
    logo_blob = None
    if logo and logo != "auto" and logo != "none" and os.path.exists(logo):
        logo_blob = open(logo, "rb").read()
    elif logo == "auto":
        pics = [shp for shp in src.prs.slide_master.shapes if shp.shape_type == 13]
        if not pics:
            pics = [shp for L in src.prs.slide_layouts for shp in L.shapes if shp.shape_type == 13][:1]
        if not pics and len(src.prs.slides):          # 資料そのものを渡された場合は、1枚目（表紙）の一番小さい画像
            pics = [shp for shp in src.prs.slides[0].shapes if shp.shape_type == 13]
        if pics:
            logo_blob = min(pics, key=lambda p: p.width * p.height).image.blob
    cover = next((L for L in prs.slide_layouts if L.name == "01_表紙"), None)
    sec = next((L for L in prs.slide_layouts if L.name == "02_中扉"), None)
    if cover is not None:
        pics = [shp for shp in cover.shapes if shp.shape_type == 13]
        if pics:
            logo_shp = min(pics, key=lambda p: p.width * p.height)
            if logo_blob:
                from PIL import Image
                im = Image.open(io.BytesIO(logo_blob))
                _, rid = cover.part.get_or_add_image_part(io.BytesIO(logo_blob))
                logo_shp._element.blipFill.find("{%s}blip" % NS["a"]).set(
                    "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed", rid)
                logo_shp.width = int(logo_shp.height * im.width / im.height)
                notes.append("ロゴ")
            else:
                logo_shp._element.getparent().remove(logo_shp._element)
                notes.append("ロゴ：見つからない（表紙のロゴ枠は外した。--logo で指定できる）")
            if not keep_art:
                for p in pics:
                    if p is not logo_shp:
                        p._element.getparent().remove(p._element)
    if cover is not None and not keep_art:                # イラストを外した分、表紙の文字枠を広げる
        for shp in cover.placeholders:
            if _ph_type(shp) in ("ctrTitle", "title", "subTitle"):
                shp.width = int(prs.slide_width * 0.72)
    if sec is not None and not keep_art:
        for p in [shp for shp in sec.shapes if shp.shape_type == 13]:
            p._element.getparent().remove(p._element)
    if not keep_art:
        notes.append("このスキルの表紙・中扉のイラストは外した（--keep-art で残せる）")
    # 5) 表紙：資料の表紙写真とロゴの台座を移す（写真があるときは文字を白に）
    if cover is not None:
        _carry_cover_look(prs, src, cover, cover_photo, notes)
    # 6) 裏表紙：表紙を複製して 12_裏表紙 を作る（資料の最終ページの写真があれば差し替える）
    back = _ensure_back_cover(prs, src, cover, cover_photo, notes)
    # 7) 見本スライド：消さずに新しい色・名前・フォントに書き換える
    if keep_samples and len(prs.slides):
        _restyle_samples(prs, roles, recolor, th, back, notes)
    prs.save(out_path)
    return roles, why, notes


def adopted_profile_toml(template_file, template_dir=None):
    """adopt で作ったテンプレート用の対応表。色はすべて意味の名前のカスタム色を参照する"""
    base = load(DEFAULT_PROFILE)
    q = lambda v: '"' + str(v) + '"'
    L = ["# template_profile.toml — deck_tools.py adopt で作ったテンプレート用（枠・レイアウトの名前はスキルの骨組みのまま）",
         "# 色は意味の名前のカスタム色を参照する。値はテンプレートが持つ（色を変えるときはテンプレートのカスタム色を変える）", "",
         "[meta]", f"template = {q(template_file)}", "", "[colors]"]
    names = dict(ADOPT_CUSTOM)
    for role, _, desc in COLOR_ROLES:
        ref = "lt1" if role == "white" else ("#D9ECFF" if role == "answer" else f"cust:{names[role]}")
        L.append(f"{role:<7} = {q(ref):<26} # {desc}")
    L += ["", "[sets]"]
    for k, v in base["sets"].items():
        if isinstance(v, dict):
            L.append(f"{k} = {{ " + ", ".join(f'{a} = {q(b)}' for a, b in v.items()) + " }")
        else:
            L.append(f"{k} = [" + ", ".join(q(x) for x in v) + "]")
    L += ["", "[lines]", 'default = "note"', "", "[layouts]"]
    for r, n in base["layouts"].items():
        L.append(f"{r:<13} = {q(n)}")
    try:                                                   # adopt で足した裏表紙
        tdir = template_dir or os.path.dirname(os.path.abspath(DEFAULT_PROFILE))
        if any(Lx.name == BACK_COVER_LAYOUT for Lx in Presentation(os.path.join(tdir, template_file)).slide_layouts) \
                and "back_cover" not in base["layouts"]:
            L.append(f"{'back_cover':<13} = {q(BACK_COVER_LAYOUT)}  # 裏表紙：頼まれたときだけ使う（既定の資料には入れない）")
    except Exception:
        pass
    L += ["", "[placeholders]"]
    for r, n in base["placeholders"].items():
        L.append(f"{r:<16} = {q(n)}")
    L += ["", "[geometry]"]
    return "\n".join(L) + "\n"


# ------------------------------------------------------------ reskin：作り済みの PPTX（見本帳・作例）を今のテンプレートの見た目に載せ替える
def reskin(source, template, out_path):
    """source のスライドを残したまま、マスター・レイアウト・テーマを template のものに入れ替える。
    レイアウトは名前で対応させる（同じ骨組みのテンプレート同士で使う。adopt で作ったテンプレートなど）。
    スライドに直書きされた配布版の色（_BASE_HEX_ROLE）は、template の役割の色に置き換える。返り値：メモ"""
    import zipfile, posixpath
    MAIN = "http://schemas.openxmlformats.org/package/2006/relationships"
    CT = "http://schemas.openxmlformats.org/package/2006/content-types"
    A_, B_ = zipfile.ZipFile(source), zipfile.ZipFile(template)
    a_files = {n: A_.read(n) for n in A_.namelist()}
    b_files = {n: B_.read(n) for n in B_.namelist()}

    def rels_of(part):
        d, f = posixpath.split(part)
        return posixpath.join(d, "_rels", f + ".rels")

    def targets(files, part):
        r = files.get(rels_of(part))
        if r is None:
            return []
        root = etree.fromstring(r)
        return [(e, posixpath.normpath(posixpath.join(posixpath.dirname(part), e.get("Target"))))
                for e in root if e.get("TargetMode") != "External"]

    def lay_name(files, part):
        m = re.search(rb'<p:cSld[^>]*name="([^"]*)"', files[part])
        return m.group(1).decode() if m else None

    a_lay = {n: lay_name(a_files, n) for n in a_files if re.match(r"ppt/slideLayouts/slideLayout\d+\.xml$", n)}
    b_lay = {lay_name(b_files, n): n for n in b_files if re.match(r"ppt/slideLayouts/slideLayout\d+\.xml$", n)}
    missing = sorted({v for v in a_lay.values() if v not in b_lay})
    used = set()
    for n in a_files:
        if re.match(r"ppt/slides/slide\d+\.xml$", n):
            for e, t in targets(a_files, n):
                if t in a_lay:
                    used.add(a_lay[t])
    if used & set(missing):
        raise ValueError(f"テンプレートに無いレイアウトを使うスライドがある：{sorted(used & set(missing))}")
    b_master = "ppt/slideMasters/slideMaster1.xml"
    b_theme = next(t for e, t in targets(b_files, b_master) if t.startswith("ppt/theme/"))
    out = {n: v for n, v in a_files.items()
           if not n.startswith(("ppt/slideLayouts/", "ppt/slideMasters/")) and n != b_theme}
    # テンプレートのマスター・レイアウトとそれが使う画像を写す（画像は名前を変えて衝突を避ける）
    for part in [b_master] + sorted(b_lay.values()):
        out[part] = b_files[part]
        r = b_files.get(rels_of(part))
        if r is None:
            continue
        root = etree.fromstring(r)
        for e in root:
            if e.get("TargetMode") == "External":
                continue
            t = posixpath.normpath(posixpath.join(posixpath.dirname(part), e.get("Target")))
            if t.startswith("ppt/media/"):
                new = "ppt/media/tpl_" + posixpath.basename(t)
                out[new] = b_files[t]
                e.set("Target", posixpath.relpath(new, posixpath.dirname(part)))
            elif t.startswith(("ppt/tags/", "ppt/embeddings/")):
                out[t] = b_files[t]
        out[rels_of(part)] = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
    out[b_theme] = b_files[b_theme]
    # スライド → レイアウトを名前で付け替える
    for n in list(out):
        if re.match(r"ppt/slides/_rels/slide\d+\.xml\.rels$", n):
            root = etree.fromstring(out[n])
            for e in root:
                t = posixpath.normpath(posixpath.join("ppt/slides", e.get("Target")))
                if t in a_lay:
                    e.set("Target", posixpath.relpath(b_lay[a_lay[t]], "ppt/slides"))
            out[n] = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
    # マスターの ID（presentation.xml）
    bid = re.search(rb'<p:sldMasterId id="(\d+)"', b_files["ppt/presentation.xml"]).group(1)
    out["ppt/presentation.xml"] = re.sub(rb'(<p:sldMasterId id=")\d+', rb"\g<1>" + bid, out["ppt/presentation.xml"], count=1)
    # [Content_Types].xml
    ct = etree.fromstring(out["[Content_Types].xml"])
    for e in list(ct):
        pn = e.get("PartName", "")
        if pn.startswith(("/ppt/slideLayouts/", "/ppt/slideMasters/")):
            ct.remove(e)
    bct = etree.fromstring(b_files["[Content_Types].xml"])
    have_ext = {e.get("Extension", "").lower() for e in ct if e.get("Extension")}
    for e in bct:
        pn = e.get("PartName", "")
        if pn.startswith(("/ppt/slideLayouts/", "/ppt/slideMasters/")) or \
                (pn.startswith("/ppt/tags/") and pn[1:] in out and not any(x.get("PartName") == pn for x in ct)):
            ct.append(copy.deepcopy(e))
        elif e.get("Extension") and e.get("Extension").lower() not in have_ext:
            ct.insert(0, copy.deepcopy(e))
    out["[Content_Types].xml"] = etree.tostring(ct, xml_declaration=True, encoding="UTF-8", standalone=True)
    tmp = out_path + ".tmp"
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", out.pop("[Content_Types].xml"))
        for n, v in out.items():
            z.writestr(n, v)
    # 色と、見出し枠の文字書式
    prs = Presentation(tmp)
    lst = _theme_root(prs).find(".//a:custClrLst", NS)
    names = {nm: r for r, nm in ADOPT_CUSTOM}
    roles = {names[c.get("name")]: c.find("a:srgbClr", NS).get("val") for c in (lst if lst is not None else [])
             if c.get("name") in names and c.find("a:srgbClr", NS) is not None}

    def recolor(root):
        for e in root.iter("{%s}srgbClr" % NS["a"]):
            r = _BASE_HEX_ROLE.get(e.get("val", "").upper())
            if r and r in roles:
                e.set("val", roles[r])

    def words(t):
        for old, new in _SAMPLE_WORDS:
            t = t.replace(old, new)
        return re.sub(r"#([0-9A-Fa-f]{6})", lambda m: "#" + roles.get(_BASE_HEX_ROLE.get(m.group(1).upper(), ""), m.group(1)), t)

    for sl in prs.slides:
        recolor(sl._element)
        _rewrite_paragraphs(sl._element, words)
        for rel in sl.part.rels.values():
            if not rel.is_external and rel.reltype == RT.CHART:
                recolor(rel.target_part._element)
        lay = {lp.placeholder_format.idx: lp.name for lp in sl.slide_layout.placeholders}
        photo_layout = any(sh.shape_type == 13 for sh in sl.slide_layout.shapes)
        for ph in sl.placeholders:
            if photo_layout and not lay.get(ph.placeholder_format.idx) in ("tracker", "message"):
                sp = ph._element.find("p:spPr/a:xfrm", NS)   # 表紙・中扉：枠の位置は新しいレイアウトに従わせる
                if sp is not None:
                    sp.getparent().remove(sp)
            if lay.get(ph.placeholder_format.idx) in ("tracker", "message"):
                for r in ph._element.iter("{%s}rPr" % NS["a"], "{%s}endParaRPr" % NS["a"]):
                    for k in ("sz", "b"):
                        r.attrib.pop(k, None)
                    for ch in list(r):
                        if etree.QName(ch).localname == "solidFill":
                            r.remove(ch)
                sp = ph._element.find("p:spPr/a:xfrm", NS)          # 位置もレイアウトに従わせる
                if sp is not None:
                    sp.getparent().remove(sp)
    prs.save(out_path)
    os.remove(tmp)
    return [f"スライド {len(prs.slides)} 枚を「{os.path.basename(template)}」のマスターに載せ替えた",
            f"使われていないレイアウト（テンプレートに無い）：{', '.join(missing) or 'なし'}"]
