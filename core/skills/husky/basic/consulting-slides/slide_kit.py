"""slide_kit.py — コンサル型スライドをテンプレート（01_template.pptx）から組むための部品集

設計思想
- 色・フォント・位置・段落記号の**値**はテンプレート（01_template.pptx）が持つ。この部品集は値を持たず、
  template_profile.toml（役割→テンプレートの対応表）を通してテンプレートから読む。個別スライドで色コードや座標の思いつきを書かない。
- 単位はインチ。余白（ML/MR）と本文エリア（BODY_TOP〜BODY_BOTTOM）は Deck() を作った時点でテンプレートのガイド線から決まる。
- 色は役割名で指定する：base / emph / emph2 / equal / bg_hi / bg_soft / other / rule / note / text / neg / good / warn / white
  （v2 までの名前 ink / blue / sky / tint / pale / lt2 / gray / line / dgray / red / green / amber もそのまま使える）
- レイアウトと枠も役割名で指定する：deck.add("body", tracker=..., message=..., chart_title=...)。
  テンプレートの実名（"05_本文_標準" など）を渡してもよいが、テンプレートを差し替えると動かなくなる。
- 別のテンプレートを使うときは Deck("他社.pptx", profile="他社_profile.toml")。

最小の使い方
    from slide_kit import *
    deck = Deck("01_template.pptx")                       # 見本スライドは自動削除
    s = deck.add("body",
                 tracker="2. 市場環境｜市場規模",
                 message="国内市場は年5%で伸び、2028年に1兆円を超える",
                 chart_title="国内市場規模の推移、2020-28年", unit="単位：億円",
                 source="出所：○○調査（2026）")
    x, y, w, h = s.zone("content")                         # 図表エリア（枠は消える）
    bar_chart(s, x, y, w, h, ["2020", "2024", "2028E"], {"市場規模": [7200, 8800, 10400]})
    deck.save("out.pptx")                                  # 未入力の枠を消して保存

【v5.4】
    deck.cover_info(date="2026年11月5日")                  # 表紙の「X月X日」を埋める。他社名義の資料は org="…", brand=False（ロゴを外し © も書き換え）
    row_header(s, x, y, w, h, "幹線輸送", icon="truck")    # 並列の見出しのアイコンは icon= で（文字に重ならない）
    col_header(s, x, y, w, "幹線輸送", icon="truck") / chevrons(s, x, y, w, h, labels, icons=[…])
"""
import copy, os, re, sys
from pptx import Presentation
from pptx.util import Inches, Pt, Emu
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE, MSO_CONNECTOR
from pptx.enum.text import PP_ALIGN, MSO_ANCHOR, MSO_AUTO_SIZE
from pptx.chart.data import CategoryChartData, XyChartData, BubbleChartData
from pptx.enum.chart import XL_CHART_TYPE, XL_LABEL_POSITION, XL_LEGEND_POSITION, XL_TICK_LABEL_POSITION, XL_TICK_MARK
from pptx.oxml.ns import qn
from lxml import etree
import template_profile as _tp

# ============================================================ design tokens（値はテンプレートから読む）
PALETTE = {}          # 役割名（と旧名）→ RRGGBB
SERIES = []           # 系列色の既定順（役割名）
HEAT = {}             # ヒートマップ high/mid/low → 役割名
SIGNAL = {}           # 信号機 good/warn/bad → 役割名
MARK = {}             # 評価記号 pos/neu/neg → 役割名
LINE_DEFAULT = "note"
_GEO = {}             # 余白・本文エリアの今の値（インチ）。use_template() が入れる


class _Live(float):
    """余白・本文エリアの定数（ML・MR・CW・BODY_TOP …）。`from slide_kit import *` で取り込んだ後に
    別のテンプレートで Deck() を作っても、計算のたびに今のテンプレートの値を使う"""
    def __new__(cls, key):
        o = float.__new__(cls, 0.0); o._k = key; return o
    def _v(self):
        if self._k not in _GEO:
            _ready()
        return _GEO[self._k]
    def __float__(self): return float(self._v())
    def __int__(self): return int(self._v())
    def __round__(self, n=None): return round(self._v(), n)
    def __repr__(self): return repr(self._v())
    __str__ = __repr__
    def __format__(self, spec): return format(self._v(), spec)
    def __hash__(self): return hash(self._v())
    def __bool__(self): return bool(self._v())
    def __neg__(self): return -self._v()
    def __abs__(self): return abs(self._v())


def _bin(name, rev=False):
    import operator
    op = getattr(operator, name.strip("_").lstrip("r") if rev else name.strip("_"))
    def f(self, other):
        o = float(other) if isinstance(other, _Live) else other
        return op(o, self._v()) if rev else op(self._v(), o)
    return f


for _n in ("add", "sub", "mul", "truediv", "floordiv", "mod", "pow"):
    setattr(_Live, f"__{_n}__", _bin(f"__{_n}__"))
    setattr(_Live, f"__r{_n}__", _bin(f"__r{_n}__", rev=True))
for _n in ("lt", "le", "gt", "ge", "eq", "ne"):
    setattr(_Live, f"__{_n}__", _bin(f"__{_n}__"))

SW, SH, ML, MR, CW = _Live("SW"), _Live("SH"), _Live("ML"), _Live("MR"), _Live("CW")
BODY_TOP, BODY_BOTTOM, FOOTER_TOP = _Live("BODY_TOP"), _Live("BODY_BOTTOM"), _Live("FOOTER_TOP")
_BUL, _BUF, _BUC, _MARL, _IND = {}, {}, {}, {}, {}
PROFILE = None
FACTS = None


_LOADED = None        # 読み込み済みの (テンプレート, 対応表, 更新時刻)。同じなら読み直さない
_HINTED = set()


def _say(msg):
    print(f"[slide_kit] {msg}", file=sys.stderr)


def use_template(template=None, profile=None, prs=None):
    """対応表とテンプレートを読み、色・余白・段落記号を設定する（Deck() が自動で呼ぶ）。
    prs を渡すと、開いてあるテンプレートを読み直さずに使う。同じテンプレートと対応表なら2回目以降は何もしない"""
    global PROFILE, FACTS, LINE_DEFAULT, _LOADED
    ppath = os.path.abspath(profile or _tp.DEFAULT_PROFILE)
    if not os.path.exists(ppath):
        raise FileNotFoundError(f"対応表が見つからない：{ppath}（template_profile.toml をスキルのフォルダに置くか、"
                                f"Deck(..., profile=パス) で指定する）")
    prof = _tp.load(ppath)
    tpath = os.path.abspath(template or _tp.template_path(prof))
    if not os.path.exists(tpath):
        raise FileNotFoundError(f"テンプレートが見つからない：{tpath}（{os.path.basename(ppath)} の [meta] template か、"
                                f"Deck(テンプレートのパス) を確認する）")
    key = (tpath, ppath, os.path.getmtime(tpath), os.path.getmtime(ppath))
    if key == _LOADED:
        return
    PROFILE = prof
    FACTS = _tp.Facts(prs if prs is not None else tpath)
    FACTS.path = tpath
    errs = [t for lv, t in _tp.check(PROFILE, tpath, facts=FACTS) if lv == "ERROR"]
    if errs:                                    # 対応表とテンプレートが合わないまま作り始めない
        head = errs[:6] + ([f"ほか {len(errs) - 6} 件（python deck_tools.py profile-check で全部見られる）"] if len(errs) > 6 else [])
        raise ValueError("対応表とテンプレートが合っていない：\n  - " + "\n  - ".join(head) +
                         f"\n→ python deck_tools.py profile-init {os.path.basename(tpath)} で対応表を作り直すか、"
                         f"python deck_tools.py adopt で骨組みごと作り直す（SKILL.md「テンプレートを替えるとき」）")
    PALETTE.clear(); PALETTE.update(_tp.resolve_colors(PROFILE, FACTS))
    sets = PROFILE["sets"]
    SERIES[:] = sets.get("series", ["base", "emph2", "equal", "other", "emph"])
    heat = sets.get("heat", ["base", "emph2", "bg_hi"])
    HEAT.clear(); HEAT.update({"high": heat[0], "mid": heat[1], "low": heat[2]})
    SIGNAL.clear(); SIGNAL.update(sets.get("signal", {"good": "good", "warn": "warn", "bad": "neg"}))
    MARK.clear(); MARK.update(sets.get("mark", {"pos": "emph", "neu": "white", "neg": "neg"}))
    LINE_DEFAULT = PROFILE["lines"].get("default", "note")
    g = _tp.resolve_geometry(PROFILE, FACTS)
    _GEO.update(SW=g["slide_w"], SH=g["slide_h"], ML=g["margin_left"], MR=g["margin_right"],
                CW=g["margin_right"] - g["margin_left"], BODY_TOP=g["body_top"], BODY_BOTTOM=g["body_bottom"],
                FOOTER_TOP=g["footer_top"])
    for k in (_BUL, _BUF, _BUC, _MARL, _IND):
        k.clear()
    for lv, b in enumerate(FACTS.bullet_levels):
        _BUL[lv], _BUF[lv], _BUC[lv] = b["char"], b["font"], b["color"]
        _MARL[lv], _IND[lv] = b["marL"], b["indent"]
    _LOADED = key


def _ready():
    """Deck() より前に部品が呼ばれたときだけ、既定のテンプレートを読む"""
    if not PALETTE or not _GEO:
        use_template()


def role(c):
    """色の指定（役割名・旧名・RRGGBB）を役割名にそろえる"""
    if c in _tp.LEGACY_COLOR and c not in _HINTED:      # 旧名は動くが、役割名に書き直すよう1回だけ知らせる
        _HINTED.add(c)
        _say(f"色の旧名 '{c}' → 役割名 '{_tp.LEGACY_COLOR[c]}' で書く（テンプレートを差し替えても意味が変わらないように）")
    return _tp.LEGACY_COLOR.get(c, c)


def is_dark(c):
    """その色の上の文字を白にするか（相対輝度で判定。テンプレートが変わっても読める色を選ぶ）"""
    _ready()
    h = PALETTE.get(role(c), c)
    r, g_, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    return (0.2126 * r + 0.7152 * g_ + 0.0722 * b) / 255 < 0.7


def on(c):
    """色 c の上に置く文字の色"""
    return "white" if is_dark(c) else "text"


SIZE = {"message": 22, "head": 14, "body": 14, "label": 12, "note": 10}

CLAUDE_NOTE = "CLAUDE_NOTE"        # 人 → Claude の修正指示ステッカー
CLAUDE_QUESTION = "CLAUDE_QUESTION"  # Claude → 人 の確認ステッカー


def rgb(c):
    """役割名・旧名・RRGGBB を RGBColor に"""
    _ready()
    return RGBColor.from_string(PALETTE.get(role(c), c))


# ============================================================ deck / slide
class Deck:
    def __init__(self, template=None, profile=None):
        """template 省略時はプロファイルの [meta] template。profile 省略時は同じフォルダの template_profile.toml"""
        prof = _tp.load(profile)
        path = template or _tp.template_path(prof)
        if not os.path.exists(path):
            raise FileNotFoundError(f"テンプレートが見つからない：{os.path.abspath(path)}")
        self.prs = Presentation(path)                 # テンプレートは1回だけ開き、事実の読み取りにも使い回す
        use_template(path, profile, prs=self.prs)
        self.profile = PROFILE
        lst = self.prs.slides._sldIdLst
        for sid in list(lst):
            self.prs.part.drop_rel(sid.rId)
            lst.remove(sid)

    def layout(self, name):
        """役割名（body / chart_insight …）でもテンプレートの実名でも引ける"""
        actual = _tp.layout_name(self.profile, name)
        if not actual:
            raise ValueError(f"このテンプレートには役割 '{name}' のレイアウトが無い（template_profile.toml の [layouts]）")
        for l in self.prs.slide_layouts:
            if l.name == actual:
                return l
        raise ValueError(f"layout '{name}' not found: {[l.name for l in self.prs.slide_layouts]}")

    def is_layout(self, slide_or_name, role_name):
        nm = slide_or_name if isinstance(slide_or_name, str) else slide_or_name.slide_layout.name
        return bool(self.profile["layouts"].get(role_name)) and _tp.layout_name(self.profile, nm) == self.profile["layouts"][role_name]

    def add(self, layout_name, notes=None, link=True, storyline=None, **fields):
        """layout_name: レイアウトの役割名（body / chart_insight / message_only …）
        fields: 枠の役割名=テキスト（リストなら段落。("文", level) で階層指定）。テンプレートに無い枠は黙って飛ばす
        link: チャート＋示唆（chart_insight）で、チャートと示唆の間に › の丸矢印を置く（テンプレートのレイアウトに入っていれば何もしない）
        storyline: 【v4】骨子の番号（storyline.md の S4 なら 4）。ノートの先頭に「[骨子 S4]」を入れ、ステッカーをどの設計ブロックに書き戻すかがわかるようにする"""
        if storyline is not None:
            tag = f"[骨子 S{storyline}]"
            notes = tag if not notes else (notes if notes.startswith(tag) else tag + "\n" + notes)
        slide = self.prs.slides.add_slide(self.layout(layout_name))
        s = S(slide, self)
        if link and self.is_layout(layout_name, "chart_insight"):
            link_arrow(s)
        for k, v in fields.items():
            if v is None:
                continue
            if k == "sticker" and not s.has(k):
                sticker(s, v)          # レイアウトにステッカー枠がなければ右上に部品で置く
                continue
            if not s.has(k):
                if k in _FALLBACK and _FALLBACK[k](s, v):   # テンプレートに枠が無い → 決まった位置に文字で描く
                    continue
                if k in self.profile["placeholders"]:
                    _say(f"レイアウト {slide.slide_layout.name} に枠 '{k}' が無いので、書けなかった：{str(v)[:30]}")
                    continue
                raise KeyError(f"placeholder '{k}' not in layout {slide.slide_layout.name}")
            s.fill(k, v)
        if self.is_layout(layout_name, "section"):
            _keep_clear_of_art(slide)
        if notes:
            slide.notes_slide.notes_text_frame.text = notes
        return s

    def cover_info(self, date=None, org=None, brand=True, footer=None):
        """【v5.4】表紙（と裏表紙）の固定の文字・ロゴと、フッターの組織名を、この資料の中だけで書き換える（テンプレートは変えない）。
        date="2026年11月5日"・org="桜陽ロジスティクス株式会社"：表紙の「2026年X月X日　Stellar AIz Inc.」の行を書き換える。
        brand=False：表紙・裏表紙のロゴ（マーク・ワードマーク・タグライン）を外す。他社名義の資料（代わりに作る提案書など）で使う。
        footer：全ページ下の「© 2026 Stellar AIz Inc.」を書き換える文字。省略時は brand=False かつ org があれば「© 年 org」"""
        import datetime
        lays = [l for l in self.prs.slide_layouts if self.is_layout(l.name, "cover") or self.is_layout(l.name, "back_cover")]
        for l in lays:
            for shp in list(l.shapes):
                if shp.is_placeholder:
                    continue
                t = shp.text_frame.text if shp.has_text_frame else ""
                if (date or org) and shp.has_text_frame and re.search(r"(X|\d+)月(X|\d+)日", t):
                    cur = re.split(r"[\u3000 ]+", t.strip(), maxsplit=1)
                    new = f"{date or cur[0]}\u3000{org or (cur[1] if len(cur) > 1 else '')}".strip()
                    _set_first_run(shp.text_frame, new)
                if not brand and (shp.name.startswith("Logo") or shp.name.startswith("ロゴ")):
                    shp._element.getparent().remove(shp._element)
        if footer is None and org and not brand:
            footer = f"© {datetime.date.today().year} {org}"
        if footer:
            for m in self.prs.slide_masters:
                for shp in list(m.shapes) + [x for l in m.slide_layouts for x in l.shapes]:
                    if not shp.is_placeholder and shp.has_text_frame and shp.text_frame.text.strip().startswith("©"):
                        _set_first_run(shp.text_frame, footer)
        return self

    def save(self, path, overwrite=False):
        """保存。保存先が既にあれば止める（output_exists）。
        overwrite=True は作り直す前提の物（ラフの rough.pptx・preview・作例）だけに使う"""
        import deck_log
        with deck_log.run() as log:
            log.refuse_existing(path, overwrite)
            self._save(path)
            log.event("publish", slides=len(self.prs.slides))

    def _save(self, path):
        for sl in self.prs.slides:
            for shp in list(sl.placeholders):
                if shp.has_text_frame and not shp.text_frame.text.strip():
                    shp._element.getparent().remove(shp._element)
        _ensure_notes_master_list(self.prs)
        self.prs.save(path)
        scrub_metadata(path, normal_view=True)


def _set_first_run(tf, text_):
    """文字枠の文字を、最初の文字の書式のまま置き換える"""
    p0 = tf.paragraphs[0]
    for p in tf.paragraphs[1:]:
        p._p.getparent().remove(p._p)
    runs = p0.runs
    if runs:
        runs[0].text = text_
        for r in runs[1:]:
            r._r.getparent().remove(r._r)
    else:
        p0.text = text_


def link_arrow(s, d=0.32):
    """チャート（図表エリア）と示唆の間の余白に › の丸矢印を置き、「チャート→だから示唆」の接続を示す"""
    for shp in s.slide.slide_layout.shapes:      # マスター（レイアウト）に丸矢印が入っていれば何もしない
        if not shp.is_placeholder and shp.has_text_frame and shp.text_frame.text.strip() in ("›", "＞", ">"):
            return None
    lay = {lp.name: lp for lp in s.slide.slide_layout.placeholders}
    c, h = lay.get(s._actual("content")), lay.get(s._actual("implication_head"))
    if c is None or h is None:
        return None
    cx = ((c.left + c.width) + h.left) / 2 / 914400
    cy = (c.top + c.height / 2) / 914400
    return circle_arrow(s, cx, cy, d=d, kind="next")


def _keep_clear_of_art(slide, gap=0.2):
    """レイアウトに置かれた画像（イラスト等）に文字枠が重ならないよう、スライド側で枠の幅を詰める"""
    pics = [sh for sh in slide.slide_layout.shapes if sh.shape_type == 13]
    if not pics:
        return
    for shp in slide.placeholders:
        if not shp.has_text_frame or not shp.text_frame.text.strip():
            continue
        for pic in pics:
            v_overlap = shp.top < pic.top + pic.height and pic.top < shp.top + shp.height
            if v_overlap and shp.left < pic.left < shp.left + shp.width:
                l, t, h = shp.left, shp.top, shp.height
                shp.left, shp.top, shp.height = l, t, h
                shp.width = int(pic.left - l - Inches(gap))


def scrub_metadata(path, normal_view=False):
    """作成者・最終更新者などの個人情報をファイルのプロパティから消す（配布前の安全策）
    normal_view=True：開いたときの表示を標準表示にする（新規資料だけ。テンプレートのマスター表示を持ち越さない。#3426）"""
    import zipfile, shutil, tempfile, datetime, re as _re
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    core = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
            'xmlns:dcmitype="http://purl.org/dc/dcmitype/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
            '<dc:title></dc:title><dc:creator></dc:creator><cp:lastModifiedBy></cp:lastModifiedBy><cp:revision>1</cp:revision>'
            f'<dcterms:created xsi:type="dcterms:W3CDTF">{now}</dcterms:created>'
            f'<dcterms:modified xsi:type="dcterms:W3CDTF">{now}</dcterms:modified></cp:coreProperties>')
    tmp = tempfile.mktemp(suffix=".pptx")
    with zipfile.ZipFile(path) as zin, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "docProps/core.xml":
                data = core.encode("utf-8")
            elif item.filename == "docProps/app.xml":
                # 最小限の内容に置き換える（使ったフォント・アドイン名などの一覧を残さない）
                data = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                        '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties" '
                        'xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">'
                        '<TotalTime>0</TotalTime><Application>Microsoft Office PowerPoint</Application>'
                        '<PresentationFormat>Widescreen</PresentationFormat><Company></Company>'
                        '<AppVersion>16.0000</AppVersion></Properties>').encode("utf-8")
            elif normal_view and item.filename == "ppt/viewProps.xml":
                # ルート要素の lastView だけを sldView にする（無ければ既定が標準表示なので足さない）
                data = _re.sub(rb'(<p:viewPr\b[^>]*?\blastView=")[^"]*"', rb'\g<1>sldView"', data, count=1)
            zout.writestr(item, data)
    shutil.move(tmp, path)


def _ensure_notes_master_list(prs):
    """python-pptx はノートマスターを作っても presentation.xml に notesMasterIdLst を書かないため補う"""
    pres = prs.part._element
    RT_NM = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesMaster"
    rid = None
    for r in prs.part.rels.values():
        if r.reltype == RT_NM:
            rid = r.rId
    if rid is None or pres.find(qn("p:notesMasterIdLst")) is not None:
        return
    lst = pres.makeelement(qn("p:notesMasterIdLst"), {})
    nm = lst.makeelement(qn("p:notesMasterId"), {qn("r:id"): rid})
    lst.append(nm)
    pres.find(qn("p:sldMasterIdLst")).addnext(lst)


class S:
    """スライドの薄いラッパー。s.slide で python-pptx の Slide に触れる"""

    def __init__(self, slide, deck):
        self.slide, self.deck = slide, deck
        self.shapes = slide.shapes

    def _layout_phs(self):
        return {lp.name: (lp.left / 914400, lp.top / 914400, lp.width / 914400, lp.height / 914400, _tp._ph_type(lp))
                for lp in self.slide.slide_layout.placeholders}

    def _actual(self, name):
        """役割名（message / content …）・"type:title"・実名 → このレイアウトの枠の実名"""
        spec = _tp.ph_name(self.deck.profile, name) or name
        return _tp.ph_match(spec, self._layout_phs())

    def ph(self, name):
        """枠を役割名か実名で引く"""
        actual = self._actual(name)
        names = {lp.placeholder_format.idx: lp.name for lp in self.slide.slide_layout.placeholders}
        for shp in self.slide.placeholders:
            if actual and names.get(shp.placeholder_format.idx) == actual:
                return shp
        raise KeyError(f"placeholder '{name}' not in layout {self.slide.slide_layout.name}: {list(names.values())}")

    def has(self, name):
        return self._actual(name) is not None

    def fill(self, name, content, size=None, bold=None, color=None):
        shp = self.ph(name)
        write(shp.text_frame, content, size=size, bold=bold, color=color, explicit_bullets=False)
        return shp

    def zone(self, name):
        """プレースホルダの位置 (x, y, w, h) を返し、その枠を削除する。
        図表タイトル・単位を slide_kit が代わりに描いた場合は、その分だけ下げた領域を返す"""
        shp = self.ph(name)
        x, y, w, h = (v / 914400 for v in (shp.left, shp.top, shp.width, shp.height))
        shp._element.getparent().remove(shp._element)
        d = getattr(self, "_shift", {}).get(name, 0)
        y, h = y + d, h - d
        if y + h > getattr(self, "_bottom", 99):          # 代わりに描いた脚注・出所に重ねない
            h = self._bottom - y
        return (x, y, w, h)

    def notes(self, text):
        self.slide.notes_slide.notes_text_frame.text = text


# ============================================================ text
# 段落レベルの記号・字下げは、テンプレートのマスター（本文スタイル）から use_template() が読む
_ALIGN = {"l": PP_ALIGN.LEFT, "c": PP_ALIGN.CENTER, "r": PP_ALIGN.RIGHT}
_ANCH = {"t": MSO_ANCHOR.TOP, "m": MSO_ANCHOR.MIDDLE, "b": MSO_ANCHOR.BOTTOM}


def _set_bullet(p, level):
    pPr = p._p.get_or_add_pPr()
    pPr.set("marL", str(int(_MARL[level])))
    pPr.set("indent", str(int(_IND[level])))
    for tag in ("a:buNone", "a:buChar", "a:buAutoNum", "a:buFont", "a:buClr", "a:buSzPct"):
        for e in pPr.findall(qn(tag)):
            pPr.remove(e)
    if _BUL[level] is None:
        pPr.append(pPr.makeelement(qn("a:buNone"), {}))
    else:
        clr = pPr.makeelement(qn("a:buClr"), {})
        sc = clr.makeelement(qn("a:srgbClr"), {"val": _BUC[level] or PALETTE.get("base", "000000")})
        clr.append(sc)
        pPr.append(clr)
        if _BUF[level]:
            pPr.append(pPr.makeelement(qn("a:buFont"), {"typeface": _BUF[level]}))
        pPr.append(pPr.makeelement(qn("a:buChar"), {"char": _BUL[level]}))


def write(tf, content, size=None, bold=None, color=None, align=None, explicit_bullets=True, space=None):
    """content: str / list[str | (str, level) | (str, level, {"bold":..,"color":..})]
    level 0=プレーン, 1=▪（ドット）, 2=–（ダッシュ）, 3=»"""
    items = content if isinstance(content, list) else [content]
    tf.clear() if False else None
    first = True
    for it in items:
        opts = {}
        if isinstance(it, tuple):
            text, level = it[0], it[1]
            if len(it) > 2:
                opts = it[2]
        else:
            text, level = it, 0
        p = tf.paragraphs[0] if first else tf.add_paragraph()
        if first:
            for r in list(p.runs):
                r._r.getparent().remove(r._r)
            for extra in tf.paragraphs[1:]:      # 【v5.4】書き直し（s.fill を2回など）で前の段落が残って重複しないように
                extra._p.getparent().remove(extra._p)
        first = False
        p.level = level
        if explicit_bullets:
            _set_bullet(p, level)
        if align:
            p.alignment = _ALIGN[align]
        if space is not None:
            p.space_before = Pt(space if level <= 1 else max(space - 2, 0))
        # inline **bold** support
        parts = str(text).split("**")
        for i, part in enumerate(parts):
            if part == "":
                continue
            r = p.add_run()
            r.text = part
            f = r.font
            sz = opts.get("size", size)
            if sz: f.size = Pt(sz)
            b = opts.get("bold", bold)
            if i % 2 == 1:
                b = True
            if b is not None: f.bold = b
            c = opts.get("color", color)
            if c: f.color.rgb = rgb(c)
    return tf


def text(s, x, y, w, h, content, size=14, color="text", bold=False, align="l", anchor="t", space=None, name=None):
    """枠なしテキスト。content は write() と同じ形式（ドット＆ダッシュ可）"""
    tb = s.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.auto_size = MSO_AUTO_SIZE.NONE
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
    tf.vertical_anchor = _ANCH[anchor]
    write(tf, content, size=size, bold=bold, color=color, align=align, space=space)
    if name: tb.name = name
    return tb


# ============================================================ shapes
_SHAPES = {
    "rect": MSO_SHAPE.RECTANGLE, "round": MSO_SHAPE.ROUNDED_RECTANGLE, "oval": MSO_SHAPE.OVAL,
    "chevron": MSO_SHAPE.CHEVRON, "pentagon": MSO_SHAPE.PENTAGON, "triangle": MSO_SHAPE.ISOSCELES_TRIANGLE,
    "rarrow": MSO_SHAPE.RIGHT_ARROW, "darrow": MSO_SHAPE.DOWN_ARROW, "lrarrow": MSO_SHAPE.LEFT_RIGHT_ARROW,
    "udarrow": MSO_SHAPE.UP_DOWN_ARROW, "folded": MSO_SHAPE.FOLDED_CORNER, "diamond": MSO_SHAPE.DIAMOND,
    "parallelogram": MSO_SHAPE.PARALLELOGRAM, "trapezoid": MSO_SHAPE.TRAPEZOID, "can": MSO_SHAPE.CAN,
    "hexagon": MSO_SHAPE.HEXAGON, "flow_terminator": MSO_SHAPE.FLOWCHART_TERMINATOR,
    "flow_process": MSO_SHAPE.FLOWCHART_PROCESS, "flow_decision": MSO_SHAPE.FLOWCHART_DECISION,
    "flow_data": MSO_SHAPE.FLOWCHART_DATA, "pie": MSO_SHAPE.PIE, "arc": MSO_SHAPE.BLOCK_ARC,
    "chord": MSO_SHAPE.CHORD, "donut": MSO_SHAPE.DONUT, "callout": MSO_SHAPE.RECTANGULAR_CALLOUT,
    "homeplate": MSO_SHAPE.PENTAGON, "circular_arrow": MSO_SHAPE.CIRCULAR_ARROW,
}


def box(s, x, y, w, h, content="", fill="base", color="white", size=14, bold=False, align="c", anchor="m",
        line=None, line_w=0.75, dash=False, shape="rect", inset=0.06, name=None, space=None):
    """図形＋図形自身のテキスト（上にテキストボックスを重ねない）"""
    shp = s.shapes.add_shape(_SHAPES.get(shape, shape), Inches(x), Inches(y), Inches(w), Inches(h))
    if fill:
        shp.fill.solid(); shp.fill.fore_color.rgb = rgb(fill)
    else:
        shp.fill.background()
    if line:
        shp.line.color.rgb = rgb(line); shp.line.width = Pt(line_w)
        if dash:
            _dash(shp.line)
    else:
        shp.line.fill.background()
    _no_shadow(shp)
    tf = shp.text_frame
    tf.word_wrap = True
    tf.auto_size = MSO_AUTO_SIZE.NONE
    tf.margin_left = tf.margin_right = Inches(inset)
    tf.margin_top = tf.margin_bottom = Inches(min(inset, 0.04))
    tf.vertical_anchor = _ANCH[anchor]
    if content != "":
        write(tf, content, size=size, bold=bold, color=color, align=align, space=space)
    if name: shp.name = name
    return shp


def _no_shadow(shp):
    spPr = shp._element.spPr
    if spPr.find(qn("a:effectLst")) is None:
        spPr.append(spPr.makeelement(qn("a:effectLst"), {}))
    st = shp._element.find(qn("p:style"))
    if st is not None:
        shp._element.remove(st)


def _dash(line_fmt, val="dash"):
    ln = line_fmt._get_or_add_ln()
    for e in ln.findall(qn("a:prstDash")):
        ln.remove(e)
    ln.append(ln.makeelement(qn("a:prstDash"), {"val": val}))


def line(s, x1, y1, x2, y2, color=None, w=0.75, dash=False, arrow=None, name=None):
    """直線。arrow='end'|'start'|'both' で矢じり"""
    color = color or LINE_DEFAULT
    c = s.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, Inches(x1), Inches(y1), Inches(x2), Inches(y2))
    c.line.color.rgb = rgb(color); c.line.width = Pt(w)
    if dash:
        _dash(c.line, "sysDash" if dash is True else dash)
    if arrow:
        ln = c.line._get_or_add_ln()
        if arrow in ("end", "both"):
            ln.append(ln.makeelement(qn("a:tailEnd"), {"type": "triangle", "w": "med", "len": "med"}))
        if arrow in ("start", "both"):
            ln.append(ln.makeelement(qn("a:headEnd"), {"type": "triangle", "w": "med", "len": "med"}))
    st = c._element.find(qn("p:style"))
    if st is not None:
        c._element.remove(st)
    if name: c.name = name
    return c


def hline(s, x, y, w, color="rule", wt=0.75, dash=False):
    return line(s, x, y, x + w, y, color=color, w=wt, dash=dash)


def vline(s, x, y, h, color="rule", wt=0.75, dash=False):
    return line(s, x, y, x, y + h, color=color, w=wt, dash=dash)


def elbow(s, x1, y1, x2, y2, color=None, w=0.75, arrow="end"):
    """カギ線（フローチャート・ツリー用）。横→縦→横 の3本で描く"""
    mx = (x1 + x2) / 2
    line(s, x1, y1, mx, y1, color=color, w=w)
    line(s, mx, y1, mx, y2, color=color, w=w)
    return line(s, mx, y2, x2, y2, color=color, w=w, arrow=arrow)


# ============================================================ consulting parts
def col_header(s, x, y, w, title, unit=None, color="base", size=14, rule=True, align="l", icon=None, icon_size=0.28):
    """軸（列見出し）：太字＋単位（灰）＋下線。軸は箱に入れない。
    【v5.4】icon="truck" で見出しの左にアイコンを置き、文字をその右にずらす（左揃えのとき）"""
    if icon:
        globals()["icon"](s, icon, x, y + 0.3 - icon_size, size=icon_size, color="base")
        if align == "l":
            text(s, x + icon_size + 0.08, y, w - icon_size - 0.08, 0.3, title, size=size, bold=True, color=color,
                 anchor="b", align=align, name="COLHEAD")
        else:
            text(s, x, y, w, 0.3, title, size=size, bold=True, color=color, anchor="b", align=align, name="COLHEAD")
    else:
        text(s, x, y, w, 0.3, title, size=size, bold=True, color=color, anchor="b", align=align, name="COLHEAD")
    yy = y + 0.3
    if unit:
        text(s, x, yy, w, 0.26, unit, size=12, color="note", align=align)
        yy += 0.3          # 【v5.4】単位の文字（12pt）が下線に重なっていたので、下線を下げる
    if rule:
        hline(s, x, yy + 0.04, w, color="base", wt=1.0)
    return yy + 0.1


def row_header(s, x, y, w, h, title, fill="base", color="white", size=14, align="l", icon=None, icon_size=0.3):
    """行見出し：塗りつぶしの箱（ink）に白字。
    【v5.4】icon="truck" で箱の左にアイコンを置き、文字はその右から始める（左の余白だけを広げる。右は詰めない）"""
    b = box(s, x, y, w, h, title, fill=fill, color=color, size=size, bold=True, align=align, anchor="m", inset=0.1,
            name="ROWHEAD")
    if icon:
        _icon_in(s, b, icon, x + 0.1, y + (h - icon_size) / 2, icon_size, fill)
    return b


def _icon_in(s, b, name, ix, iy, size, fill):
    """箱 b の中にアイコンを置き、文字の左の余白だけをアイコンの右まで広げる（右の余白は変えない）"""
    icon(s, name, ix, iy, size=size, color="white" if fill and is_dark(fill) else "base")
    left = ix - b.left / 914400 + size + 0.08
    b.text_frame.margin_left = Inches(max(left, 0.1))


def circle_arrow(s, cx, cy, d=0.32, kind="next", fill="base", size=None):
    """列の間に置く丸矢印。kind: next(›) / vs(↔) / plus(＋) / eq(＝)"""
    ch = {"next": "›", "vs": "↔", "plus": "+", "eq": "=", "x": "×"}[kind]
    return box(s, cx - d / 2, cy - d / 2, d, d, ch, fill=fill, color="white",
               size=size or (16 if kind == "next" else 14), bold=True, shape="oval", inset=0)


def num_circle(s, cx, cy, n, d=0.3, fill="base", color="white", size=11):
    b = box(s, cx - d / 2, cy - d / 2, d, d, str(n), fill=fill, color=color, size=size, bold=True, shape="oval", inset=0)
    b.text_frame.word_wrap = False
    return b


def moon(s, cx, cy, level, d=0.3, color="base"):
    """ハーベイボール（ムーン）。level 0〜4（0=空、4=満）"""
    ring = box(s, cx - d / 2, cy - d / 2, d, d, "", fill="white", shape="oval", line=color, line_w=1.0)
    if level <= 0:
        return ring
    if level >= 4:
        return box(s, cx - d / 2, cy - d / 2, d, d, "", fill=color, shape="oval", line=color, line_w=1.0)
    pie = box(s, cx - d / 2, cy - d / 2, d, d, "", fill=color, shape="pie")
    # pie: adj1=start angle, adj2=end angle (60000 = 1 degree). start at 12 o'clock (270deg)
    start = 270
    end = (270 + 90 * level) % 360
    av = pie._element.spPr.find(qn("a:prstGeom")).find(qn("a:avLst"))
    for e in list(av): av.remove(e)
    av.append(av.makeelement(qn("a:gd"), {"name": "adj1", "fmla": f"val {start * 60000}"}))
    av.append(av.makeelement(qn("a:gd"), {"name": "adj2", "fmla": f"val {end * 60000}"}))
    return pie


def signal(s, cx, cy, state, d=0.22):
    """信号機の灯（good/ok/bad）と評価記号（pos/neu/neg）。色はプロファイルの [sets] signal / mark で決まる"""
    col = {"good": SIGNAL["good"], "ok": SIGNAL["warn"], "bad": SIGNAL["bad"],
           "pos": MARK["pos"], "neu": MARK["neu"], "neg": MARK["neg"], "na": "rule"}[state]
    return box(s, cx - d / 2, cy - d / 2, d, d, "", fill=col, shape="oval", line="other" if role(col) == "white" else None)


def traffic_light(s, x, y, state, d=0.18, gap=0.05):
    """3灯の信号機（横並び）。点灯していない灯は薄いグレー"""
    order = ["bad", "ok", "good"]
    for i, st in enumerate(order):
        col = {"bad": SIGNAL["bad"], "ok": SIGNAL["warn"], "good": SIGNAL["good"]}[st] if st == state else "rule"
        box(s, x + i * (d + gap), y, d, d, "", fill=col, shape="oval")


def check(s, cx, cy, ok=True, d=0.28):
    return box(s, cx - d / 2, cy - d / 2, d, d, "✓" if ok else "×", fill="base" if ok else "neg", color="white",
               size=12, bold=True, shape="oval", inset=0)


def sticker(s, label="Preliminary", x=None, y=0.18, w=None):
    """スライド右上のステッカー（暫定・議論用・イメージ など）"""
    w = w or max(1.2, 0.14 * len(label) + 0.4)
    x = x if x is not None else MR - w
    return box(s, x, y, w, 0.3, label, fill="white", color="base", size=11, bold=True, line="base", line_w=0.75,
               name="STICKER")


ICON_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icons")


def icon_names():
    """使えるアイコンの名前（icons/INDEX.md に用途つきの一覧）"""
    d = os.path.join(ICON_DIR, "base")
    return sorted(f[:-4] for f in os.listdir(d) if f.endswith(".png")) if os.path.isdir(d) else []


def _white_icon(path, name):
    """白のアイコンは同梱せず、基本色の PNG の形（透明度）から作って一時フォルダに置く（スキルのファイル数を抑えるため）"""
    import tempfile
    from PIL import Image
    d = os.path.join(tempfile.gettempdir(), "slide_kit_icons_white")
    os.makedirs(d, exist_ok=True)
    out = os.path.join(d, name + ".png")
    if not os.path.exists(out) or os.path.getmtime(out) < os.path.getmtime(path):
        im = Image.open(path).convert("RGBA")
        white = Image.new("RGBA", im.size, (255, 255, 255, 0))
        white.putalpha(im.getchannel("A"))
        white.save(out)
    return out


def icon(s, name, x, y, size=0.32, color="base"):
    """【v4.2】線画アイコン（Lucide・ISC ライセンス）。並列の見出し（列見出し・行見出し・矢羽の各段・KPI）の目印にだけ使う。
    同じ並びの全項目に、同じ大きさでそろえて付ける。飾り・余白埋めには使わない（03 §4）。
    color は "base"（白地の上）か "white"（濃い箱の上）。名前は icons/INDEX.md"""
    p = os.path.join(ICON_DIR, "base", name + ".png")
    if not os.path.exists(p):
        raise KeyError(f"icon '{name}' がない。使える名前：{', '.join(icon_names())}")
    if color == "white":
        p = _white_icon(p, name)
    pic = s.shapes.add_picture(p, Inches(x), Inches(y), Inches(size), Inches(size))
    pic.name = f"ICON:{name}"
    return pic


def claude_note(s, instruction, x=None, y=0.2, w=3.2, h=1.0):
    """人→Doggies の修正指示ステッカー（黄色の付箋）。本文は '@doggies ...' で始める"""
    # 旧コードの宛名も新規生成時は @doggies に揃える。関数名と図形名は互換用。
    if instruction.startswith("@claude"):
        instruction = "@doggies" + instruction[len("@claude"):]
    t = instruction if instruction.startswith("@doggies") else "@doggies " + instruction
    x = x if x is not None else MR - w
    return box(s, x, y, w, h, t, fill="sticky", color="text", size=12, align="l", anchor="t", shape="folded",
               inset=0.1, name=CLAUDE_NOTE)


def claude_question(s, question, x=None, y=0.2, w=3.2, h=0.9):
    """Doggies→人 の確認ステッカー（水色）。本文は '@you ...' で始める"""
    t = question if question.startswith("@you") else "@you " + question
    x = x if x is not None else MR - w
    return box(s, x, y, w, h, t, fill="answer", color="text", size=12, align="l", anchor="t", shape="folded",
               inset=0.1, name=CLAUDE_QUESTION)


def legend(s, x, y, items, orient="v", size=12, sw=0.16, gap=0.3, shape="rect", label_w=None):
    """凡例。items=[(ラベル, 色名)]。label_w 省略時は文字数から自動計算"""
    xx = x
    for i, (label, col) in enumerate(items):
        lw = label_w or max(0.6, sum(1.0 if ord(c) > 0x2E80 else 0.55 for c in label) * size / 72 + 0.1)
        yy = y + i * gap if orient == "v" else y
        if orient == "v":
            xx = x
        box(s, xx, yy + 0.03, sw, sw, "", fill=col, shape=shape, line="other" if col == "white" else None)
        text(s, xx + sw + 0.08, yy - 0.02, lw, 0.26, label, size=size, color="text", anchor="m")
        if orient != "v":
            xx += sw + 0.08 + lw + 0.25


def pill(s, cx, cy, content, w=0.8, h=0.28, fill="bg_hi", color="base", size=12, bold=True):
    """角丸のピル（CAGR・合計値などのラベル）"""
    b = box(s, cx - w / 2, cy - h / 2, w, h, content, fill=fill, color=color, size=size, bold=bold, shape="round", inset=0.02)
    b.adjustments[0] = 0.5
    b.text_frame.word_wrap = False
    return b


def takeaway(s, content, y=5.75, h=0.55, x=None, w=None):
    """【使わない】下部のまとめ帯。結論はメッセージか右の示唆に書く（03 §7）。古いコードのために残している"""
    _say("takeaway（下部のまとめ帯）は使わない。結論はメッセージか、chart_insight の示唆に書く（03 §7）")
    x = ML if x is None else x
    w = CW if w is None else w
    return box(s, x, y, w, h, content, fill="bg_hi", color="base", size=14, bold=True, align="l", inset=0.15)


def highlight(s, x, y, w, h, color="emph", dash=False):
    """強調枠（塗りなしの枠線）"""
    return box(s, x, y, w, h, "", fill=None, line=color, line_w=1.5, dash=dash)


def callout_text(s, x, y, w, content, size=12, color="note"):
    return text(s, x, y, w, 0.5, content, size=size, color=color)


# ============================================================ composite layouts
def basic_form(s, x, y, w, h, cols, rows, cells, row_w=2.0, units=None, gap=0.2, size=14, row_fill="base",
               separators=True):
    """チャートの基本形（行見出し×列見出し×中身）。
    cols=['軸1','軸2'], rows=['行1','行2'], cells[r][c] = str | list（ドット＆ダッシュ）"""
    nc = len(cols)
    cw = (w - row_w - gap * nc) / nc
    hy = y
    head_bottom = y
    for c, t in enumerate(cols):
        cx = x + row_w + gap + c * (cw + gap)
        head_bottom = col_header(s, cx, hy, cw, t, unit=units[c] if units else None)
    top = head_bottom + 0.08
    rh = (y + h - top) / len(rows)
    for r, t in enumerate(rows):
        ry = top + r * rh
        row_header(s, x, ry + 0.06, row_w, rh - 0.12, t, fill=row_fill)
        for c in range(nc):
            cx = x + row_w + gap + c * (cw + gap)
            v = cells[r][c]
            if v:
                content = v if isinstance(v, list) else [(v, 1)]
                text(s, cx, ry + 0.1, cw, rh - 0.2, content, size=size)
        if separators and r < len(rows) - 1:
            hline(s, x + row_w + gap, ry + rh, w - row_w - gap, color="rule")
    return top, rh, cw


def columns_with_arrows(s, x, y, w, h, heads, bodies, kind="next", gap=0.55, size=14, vlines=True):
    """列を › でつなぐ（SCR・前提→打ち手→インパクト 等）"""
    n = len(heads)
    cw = (w - gap * (n - 1)) / n
    for i, (hd, bd) in enumerate(zip(heads, bodies)):
        cx = x + i * (cw + gap)
        top = col_header(s, cx, y, cw, hd)
        text(s, cx, top + 0.05, cw, h - (top - y) - 0.05, bd, size=size)
        if i < n - 1:
            circle_arrow(s, cx + cw + gap / 2, top - 0.05, kind=kind)
            if vlines:
                vline(s, cx + cw + gap / 2, top + 0.2, y + h - top - 0.2, color="rule")
    return cw


def chevrons(s, x, y, w, h, labels, fill="base", color="white", highlight=None, gap=0.04, size=14, first="pentagon",
             dim="bg_hi", icons=None, icon_size=0.3):
    """横の矢羽。highlight=強調するindex（それ以外は dim 色）。戻り値：各矢羽の (x, w)。
    【v5.4】icons=["search", "settings", …] で各段の左にアイコンを置き、文字はその右から始める（全段にそろえて渡す）"""
    n = len(labels)
    cw = (w - gap * (n - 1)) / n
    out = []
    for i, lb in enumerate(labels):
        shp = first if i == 0 else "chevron"
        on = highlight is None or i == highlight
        b = box(s, x + i * (cw + gap), y, cw + (0.12 if i < n - 1 else 0), h, lb, fill=fill if on else dim,
                color=color if on else "base", size=size, bold=True, shape=shp, inset=0.18, name="CHEV")
        try:
            b.adjustments[0] = min(0.35, 0.25 * h / max(cw, 0.1) * 2.2)
        except Exception:
            pass
        if icons:
            bx = x + i * (cw + gap)
            notch = 0 if i == 0 else b.adjustments[0] * min(cw, h)   # 矢羽の左の切り込みの深さ
            _icon_in(s, b, icons[i], bx + notch + 0.12, y + (h - icon_size) / 2, icon_size, fill if on else dim)
            b.text_frame.word_wrap = True
        out.append((x + i * (cw + gap), cw))
    return out


def chevrons_v(s, x, y, w, h, labels, fill="base", size=14, gap=0.06, color="white"):
    """縦の矢羽（上から下へ）。下向きの五角形を積む。戻り値：各段の (y, h)"""
    n = len(labels)
    ch = (h - gap * (n - 1)) / n
    out = []
    for i, lb in enumerate(labels):
        b = box(s, x, y + i * (ch + gap), w, ch + (0.12 if i < n - 1 else 0), lb, fill=fill, color=color, size=size,
                bold=True, shape=MSO_SHAPE.FLOWCHART_OFFPAGE_CONNECTOR, inset=0.08)
        out.append((y + i * (ch + gap), ch))
    return out


def matrix2x2(s, x, y, w, h, xlabel, ylabel, quads=None, highlight=None, xticks=("低", "高"), yticks=("低", "高"),
              size=12):
    """2x2 マトリクス。quads=[左上, 右上, 左下, 右下] のラベル。highlight=強調する象限index"""
    tw = lambda t, sz: max(0.6, sum(1.0 if ord(c) > 0x2E80 else 0.55 for c in t) * sz / 72 + 0.12)  # 折り返さない幅
    lw = max(0.45, max(tw(t, size) for t in (ylabel,) + tuple(yticks)) + 0.05)   # 縦軸の名前が収まる左の余白
    ax = x + lw
    aw, ah = w - lw, h - 0.45
    for i in range(4):
        qx = ax + (i % 2) * aw / 2
        qy = y + (i // 2) * ah / 2
        fill = "bg_hi" if highlight == i else None
        if fill:
            box(s, qx, qy, aw / 2, ah / 2, "", fill=fill)
        if quads and quads[i]:
            text(s, qx + 0.1, qy + 0.08, aw / 2 - 0.2, 0.3, quads[i], size=size, bold=True, color="base")
    line(s, ax, y + ah, ax + aw, y + ah, color="text", w=1.0, arrow="end")
    line(s, ax, y + ah, ax, y, color="text", w=1.0, arrow="end")
    line(s, ax + aw / 2, y, ax + aw / 2, y + ah, color="rule", dash=True)
    line(s, ax, y + ah / 2, ax + aw, y + ah / 2, color="rule", dash=True)
    text(s, ax, y + ah + 0.05, aw, 0.25, xlabel, size=size, color="note", align="c")
    w0, w1 = tw(xticks[0], size - 1), tw(xticks[1], size - 1)
    text(s, ax + 0.02, y + ah + 0.05, w0, 0.25, xticks[0], size=size - 1, color="note")
    text(s, ax + aw - w1, y + ah + 0.05, w1, 0.25, xticks[1], size=size - 1, color="note", align="r")
    tb = text(s, x, y + ah / 2 - 0.15, lw - 0.05, 0.3, ylabel, size=size, color="note", align="c")
    text(s, x, y + ah - 0.3, lw - 0.05, 0.25, yticks[0], size=size - 1, color="note", align="c")
    text(s, x, y, lw - 0.05, 0.25, yticks[1], size=size - 1, color="note", align="c")
    return ax, y, aw, ah


def bubble(s, cx, cy, d, label="", fill="base", color="white", size=11, alpha=None, line_c=None):
    b = box(s, cx - d / 2, cy - d / 2, d, d, label, fill=fill, color=color, size=size, bold=True, shape="oval", inset=0,
            line=line_c)
    if alpha is not None and fill:
        sf = b._element.spPr.find(qn("a:solidFill")).find(qn("a:srgbClr"))
        sf.append(sf.makeelement(qn("a:alpha"), {"val": str(int(alpha * 1000))}))
    return b


def heat_cell(s, x, y, w, h, content, level, size=12):
    """ヒートマップのセル。level: 'high'/'mid'/'low' or 0-2"""
    lv = {0: "low", 1: "mid", 2: "high"}.get(level, level)
    col = PALETTE[HEAT[lv]] if lv in HEAT else PALETTE.get(level, level)
    fc = "white" if lv in ("high", "mid") else "text"
    return box(s, x, y, w, h, content, fill=col, color=fc, size=size, align="c", inset=0.04)


def table(s, x, y, w, rows, col_w=None, row_h=0.45, header=True, size=12, first_col_bold=True, zebra=False,
          align=None, highlight_col=None, highlight_row=None):
    """コンサル型の表（図形で組む）：縦罫線なし、見出し下に濃い線、行間に薄い線"""
    nc = len(rows[0])
    col_w = col_w or [w / nc] * nc
    align = align or ["l"] * nc
    if highlight_col is not None:
        hx = x + sum(col_w[:highlight_col])
        box(s, hx, y, col_w[highlight_col], row_h * len(rows), "", fill="bg_hi")
    cy = y
    for r, row in enumerate(rows):
        is_h = header and r == 0
        if highlight_row is not None and r == highlight_row:
            box(s, x, cy, w, row_h, "", fill="bg_hi")
        elif zebra and not is_h and r % 2 == 0:
            box(s, x, cy, w, row_h, "", fill="bg_soft")
        cx = x
        for c, val in enumerate(row):
            text(s, cx + 0.06, cy, col_w[c] - 0.12, row_h, val, size=size,
                 bold=is_h or (first_col_bold and c == 0), color="base" if is_h else "text",
                 align=align[c], anchor="b" if is_h else "m")
            cx += col_w[c]
        cy += row_h
        if is_h or r < len(rows) - 1:          # 最終行の下には罫線を引かない（区切る先がない。03 §3）
            hline(s, x, cy, w, color="base" if is_h else "rule", wt=1.0 if is_h else 0.5)
    return cy


def agenda(deck, chapters, current=None, title="目次"):
    """目次スライド。current=ハイライトする章のindex（0始まり）"""
    s = deck.add("toc", title=title)
    x, y, w, h = s.zone("body")
    rh = 0.5
    for i, ch in enumerate(chapters):
        yy = y + i * (rh + 0.08)
        on = current is not None and i == current
        box(s, x, yy, w, rh, f"{i + 1}.　{ch}", fill="base" if on else None, color="white" if on else "text",
            size=16, bold=on, align="l", inset=0.15)
        if not on:
            hline(s, x, yy + rh + 0.04, w, color="rule")
    return s


# ============================================================ native charts
def _style_chart(ch, size=12, legend=None, nseries=1):
    ch.has_title = False
    ch.font.size = Pt(size)
    ch.font.color.rgb = rgb("text")
    show_leg = legend if legend is not None else nseries > 1
    ch.has_legend = bool(show_leg)
    if ch.has_legend:
        ch.legend.position = XL_LEGEND_POSITION.TOP
        ch.legend.include_in_layout = False
        ch.legend.font.size = Pt(size)


def _axis_clean(ax, visible=True, line_col="other"):
    ax.has_major_gridlines = False
    ax.has_minor_gridlines = False
    ax.major_tick_mark = XL_TICK_MARK.NONE
    ax.minor_tick_mark = XL_TICK_MARK.NONE
    if visible:
        ax.format.line.color.rgb = rgb(line_col)
        ax.format.line.width = Pt(0.75)
    else:
        ax.visible = False


def bar_chart(s, x, y, w, h, categories, series, horizontal=False, stacked=False, percent=False, colors=None,
              number_format='#,##0', labels=True, legend=None, gap=60, highlight=None, size=12, overlap=None,
              label_color=None, value_axis=False):
    """棒グラフ（ネイティブ）。目盛り線なし・値軸なし・データラベル直接表示が既定。
    highlight=強調するカテゴリindex（単一系列時のみ：その棒だけ emph、他は colors[0]。既定は base。
    4-10 のように他を落とすなら colors=["other"]）"""
    cd = CategoryChartData()
    cd.categories = categories
    for k, v in series.items():
        cd.add_series(k, v)
    if horizontal:
        ct = XL_CHART_TYPE.BAR_STACKED_100 if percent else (XL_CHART_TYPE.BAR_STACKED if stacked else XL_CHART_TYPE.BAR_CLUSTERED)
    else:
        ct = XL_CHART_TYPE.COLUMN_STACKED_100 if percent else (XL_CHART_TYPE.COLUMN_STACKED if stacked else XL_CHART_TYPE.COLUMN_CLUSTERED)
    gf = s.shapes.add_chart(ct, Inches(x), Inches(y), Inches(w), Inches(h), cd)
    ch = gf.chart
    _style_chart(ch, size, legend, len(series))
    _axis_clean(ch.category_axis, True)
    ch.category_axis.tick_labels.font.size = Pt(size)
    if horizontal:
        ch.category_axis.reverse_order = True
    va = ch.value_axis
    _axis_clean(va, value_axis)
    if value_axis:
        va.tick_labels.font.size = Pt(size)
    if horizontal and not value_axis:
        pass
    plot = ch.plots[0]
    plot.gap_width = gap
    if stacked or percent:
        plot.overlap = 100
    elif overlap is not None:
        plot.overlap = overlap
    colors = colors or SERIES
    for i, sr in enumerate(plot.series):
        c = colors[i % len(colors)]
        sr.format.fill.solid(); sr.format.fill.fore_color.rgb = rgb(c)
        sr.format.line.fill.background()
        sr.invert_if_negative = False
        if labels:
            dl = sr.data_labels
            dl.show_value = True
            dl.number_format = number_format
            dl.number_format_is_linked = False
            dl.font.size = Pt(size)
            if stacked or percent:
                dl.position = XL_LABEL_POSITION.CENTER
                dl.font.color.rgb = rgb(label_color or on(c))
            else:
                dl.position = XL_LABEL_POSITION.OUTSIDE_END
                dl.font.color.rgb = rgb(label_color or "text")
    if highlight is not None and len(series) == 1:
        sr = plot.series[0]
        for j in range(len(categories)):
            pt = sr.points[j]
            pt.format.fill.solid()
            pt.format.fill.fore_color.rgb = rgb("emph" if j == highlight else (colors[0] if colors else "base"))
    return ch


def line_chart(s, x, y, w, h, categories, series, colors=None, number_format='#,##0', labels="last", legend=None,
               size=12, value_axis=True, markers=True, width=2.25, highlight=None):
    """折れ線。labels='last'（右端だけ値表示）/ 'all' / None。highlight=強調する系列名（他は gray）"""
    cd = CategoryChartData()
    cd.categories = categories
    for k, v in series.items():
        cd.add_series(k, v)
    gf = s.shapes.add_chart(XL_CHART_TYPE.LINE_MARKERS if markers else XL_CHART_TYPE.LINE,
                            Inches(x), Inches(y), Inches(w), Inches(h), cd)
    ch = gf.chart
    _style_chart(ch, size, legend, len(series))
    _axis_clean(ch.category_axis, True)
    va = ch.value_axis
    _axis_clean(va, value_axis, line_col="white")
    if value_axis:
        va.has_major_gridlines = True
        va.major_gridlines.format.line.color.rgb = rgb("bg_hi")
        va.tick_labels.font.size = Pt(size)
        va.tick_labels.font.color.rgb = rgb("note")
        va.tick_labels.number_format = number_format
        va.tick_labels.number_format_is_linked = False
    colors = colors or SERIES
    names = list(series.keys())
    for i, sr in enumerate(ch.plots[0].series):
        c = colors[i % len(colors)]
        if highlight is not None:
            c = "emph" if names[i] == highlight else "other"
        sr.format.line.color.rgb = rgb(c)
        sr.format.line.width = Pt(width)
        sr.smooth = False
        if markers:
            sr.marker.style = 8  # circle
            sr.marker.size = 6
            sr.marker.format.fill.solid(); sr.marker.format.fill.fore_color.rgb = rgb(c)
            sr.marker.format.line.color.rgb = rgb(c)
        if labels == "all":
            sr.data_labels.show_value = True
            sr.data_labels.number_format = number_format
            sr.data_labels.number_format_is_linked = False
            sr.data_labels.position = XL_LABEL_POSITION.ABOVE
            sr.data_labels.font.size = Pt(size)
        elif labels == "last":
            pt = sr.points[len(categories) - 1]
            pt.data_label.has_text_frame = False
            pt.data_label.show_value = True
            pt.data_label.position = XL_LABEL_POSITION.RIGHT
            pt.data_label.font.size = Pt(size)
            pt.data_label.font.bold = True
            pt.data_label.font.color.rgb = rgb(c)
    return ch


def scatter_chart(s, x, y, w, h, series, colors=None, size=12, xtitle=None, ytitle=None, marker_size=9,
                  x_fmt='#,##0', y_fmt='#,##0', legend=None, point_labels=None):
    """散布図。series={'系列名': [(x, y), ...]}、point_labels={'系列名': ['A社', ...]}"""
    cd = XyChartData()
    for k, pts in series.items():
        sr = cd.add_series(k)
        for px, py in pts:
            sr.add_data_point(px, py)
    gf = s.shapes.add_chart(XL_CHART_TYPE.XY_SCATTER, Inches(x), Inches(y), Inches(w), Inches(h), cd)
    ch = gf.chart
    _style_chart(ch, size, legend, len(series))
    for ax, fmt in ((ch.category_axis, x_fmt), (ch.value_axis, y_fmt)):
        _axis_clean(ax, True)
        ax.tick_labels.font.size = Pt(size)
        ax.tick_labels.font.color.rgb = rgb("note")
        ax.tick_labels.number_format = fmt
        ax.tick_labels.number_format_is_linked = False
    colors = colors or SERIES
    for i, sr in enumerate(ch.plots[0].series):
        c = colors[i % len(colors)]
        sr.marker.style = 8
        sr.marker.size = marker_size
        sr.marker.format.fill.solid(); sr.marker.format.fill.fore_color.rgb = rgb(c)
        sr.marker.format.line.color.rgb = rgb("white")
        sr.format.line.fill.background()
        name = list(series.keys())[i]
        if point_labels and name in point_labels:
            for j, lb in enumerate(point_labels[name]):
                dl = sr.points[j].data_label
                dl.has_text_frame = True
                dl.text_frame.text = lb
                dl.position = XL_LABEL_POSITION.RIGHT
                dl.font.size = Pt(size - 1)
    if xtitle:
        ch.category_axis.has_title = True
        ch.category_axis.axis_title.text_frame.text = xtitle
        ch.category_axis.axis_title.text_frame.paragraphs[0].runs[0].font.size = Pt(size)
    if ytitle:
        ch.value_axis.has_title = True
        ch.value_axis.axis_title.text_frame.text = ytitle
        ch.value_axis.axis_title.text_frame.paragraphs[0].runs[0].font.size = Pt(size)
    return ch


def waterfall(s, x, y, w, h, steps, total_label="合計", start_label=None, size=12, number_format='#,##0',
              up="base", down="neg", total="other", gap=40, label_pad=None, signed=True):
    """ウォーターフォール（ネイティブの積み上げ縦棒で作る）。値ラベルは各棒の上に表示。
    縦軸を0以外から始める場合は label_pad（ラベル用の余白、データの単位）を小さめに指定する。
    steps=[('2024年 売上', 100, 'total'), ('価格', +12), ('数量', -5), ..., ('2025年 売上', None, 'total')]
    'total' の値が None なら累計を自動計算
    signed=False：内訳を0から積み上げて合計にする「分解」のとき（増減ではないので値に＋−を付けない）。number_format='0.0' で小数1桁"""
    cats, base, pos, neg, tot, labels = [], [], [], [], [], []
    run = 0

    def fmt(v):
        if number_format in ('0.0', '#,##0.0'):
            return f"{v:,.1f}"
        return f"{v:,.0f}"

    for st in steps:
        label, val = st[0], st[1]
        kind = st[2] if len(st) > 2 else "delta"
        cats.append(label)
        if kind == "total":
            v = run if val is None else val
            run = v
            base.append(0); pos.append(0); neg.append(0); tot.append(v)
            labels.append(fmt(v))
        else:
            if val >= 0:
                base.append(run); pos.append(val); neg.append(0); tot.append(0)
                run += val
                labels.append(("+" if signed else "") + fmt(val))
            else:
                run += val
                base.append(run); pos.append(0); neg.append(-val); tot.append(0)
                labels.append(("−" if signed else "") + fmt(-val))
    top = max(b + p + n + t for b, p, n, t in zip(base, pos, neg, tot))
    pad = [label_pad if label_pad is not None else top * 0.09] * len(cats)
    cd = CategoryChartData()
    cd.categories = cats
    cd.add_series("base", base)
    cd.add_series("増加", pos)
    cd.add_series("減少", neg)
    cd.add_series("合計", tot)
    cd.add_series("label", pad)
    gf = s.shapes.add_chart(XL_CHART_TYPE.COLUMN_STACKED, Inches(x), Inches(y), Inches(w), Inches(h), cd)
    ch = gf.chart
    _style_chart(ch, size, False, 1)
    _axis_clean(ch.category_axis, True)
    ch.category_axis.tick_labels.font.size = Pt(size)
    _axis_clean(ch.value_axis, False)
    plot = ch.plots[0]
    plot.gap_width = gap
    plot.overlap = 100
    cols = [None, up, down, total, None]
    for i, sr in enumerate(plot.series):
        if cols[i] is None:
            sr.format.fill.background()
            sr.format.line.fill.background()
        else:
            sr.format.fill.solid(); sr.format.fill.fore_color.rgb = rgb(cols[i])
            sr.format.line.fill.background()
    # labels: carried by the invisible 'label' series sitting on top of each bar
    lab_sr = plot.series[4]
    for j, t in enumerate(labels):
        dl = lab_sr.points[j].data_label
        dl.has_text_frame = True
        dl.text_frame.text = t
        dl.position = XL_LABEL_POSITION.INSIDE_BASE
        dl.font.size = Pt(size)
        dl.font.bold = True
        dl.font.color.rgb = rgb("neg" if t.startswith("−") and role(down) == "neg" else "text")
    return ch


def marimekko(s, x, y, w, h, segments, series_names, colors=None, size=11, show_width=True, gap=0.03, unit_w=None):
    """マリメッコ（面積チャート）を図形で描く。
    segments=[('市場A', 50, [30, 25, 20, 25]), ...]  横幅=規模、縦=構成比(%)"""
    colors = colors or ["base", "emph2", "equal", "bg_soft"]
    total = sum(sg[1] for sg in segments)
    avail = w - gap * (len(segments) - 1)
    cx = x
    top_pad = 0.3 if show_width else 0
    for sg in segments:
        name, size_v, shares = sg
        sw_ = avail * size_v / total
        ssum = sum(shares)
        cy = y + h - 0.3
        for k, sh in enumerate(shares):
            hh = (h - 0.3 - top_pad) * sh / ssum
            cy -= hh
            c = colors[k % len(colors)]
            box(s, cx, cy, sw_, hh, f"{sh:.0f}%" if hh > 0.22 and sw_ > 0.45 else "", fill=c,
                color=on(c), size=size, inset=0.02)
        text(s, cx, y + h - 0.27, sw_, 0.27, name, size=size, align="c", anchor="m")
        if show_width:
            text(s, cx, y, sw_, 0.25, f"{size_v:,}", size=size, color="note", align="c", anchor="b")
        cx += sw_ + gap
    return colors


# ============================================================ 型の解説（05b_pattern_details.md が正本）
_PATTERN_DOC = None


def pattern_doc(pid):
    """05b_pattern_details.md から、型 pid の (名前, {項目: 文}) を返す。無ければ None"""
    global _PATTERN_DOC
    if _PATTERN_DOC is None:
        import re as _re
        _PATTERN_DOC = {}
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "05b_pattern_details.md")
        for b in _re.split(r"(?m)^(?=### )", open(path, encoding="utf8").read()):
            m = _re.match(r"### (\S+) (.+?)(?:（見本：\d+枚目）)?\s*\n", b)
            if not m:
                continue
            fields = dict(_re.findall(r"(?m)^- \*\*(.+?)\*\*：(.*)$", b.split("\n## ")[0]))
            _PATTERN_DOC[m.group(1)] = (m.group(2).strip(), fields)
    return _PATTERN_DOC.get(pid)


def pattern_notes(pid, message=""):
    """見本スライドのノート。05b の項目と、そのスライドのメッセージから作る（ノートを手で書かない）"""
    doc = pattern_doc(pid)
    if not doc:
        return ""
    name, f = doc
    lay, _, parts = f.get("レイアウト／部品", "").partition("／")
    t = [f"【型】{pid} {name}"]
    for k in ("使う場面", "構成"):
        if k in f:
            t.append(f"【{k}】{f[k]}")
    t.append(f"【作り方】レイアウト：{lay}／部品：{parts}")
    if "落とし穴" in f:
        t.append(f"【落とし穴】{f['落とし穴']}")
    for k, v in f.items():
        if k not in ("使う場面", "構成", "落とし穴", "レイアウト／部品", "追加"):
            t.append(f"【{k.replace('【v2】', '')}】{v}")
    if message:
        t.append(f"【メッセージ例】{message}")
    return "\n".join(t)


# ============================================================ テンプレートに枠が無いときの代わり（黙って捨てない）
def _role_box(s, role, x, y, w, h, content, **kw):
    tb = text(s, x, y, w, h, content, **kw)
    tb.name = f"role:{role}"                       # lint・claims が枠と同じに扱う
    for p in tb.text_frame.paragraphs:             # テンプレート側の箇条書きの記号を引き継がない
        pPr = p._p.get_or_add_pPr()
        if pPr.find(qn("a:buNone")) is None:
            pPr.append(pPr.makeelement(qn("a:buNone"), {}))
    return tb


def _reserve_bottom(s, y):
    """フッター側に文字を置いたぶん、図表エリア（zone）の下端を上げる"""
    s._bottom = min(getattr(s, "_bottom", 99), y - 0.08)


def _fb_source(s, v):
    _role_box(s, "source", ML, FOOTER_TOP - 0.3, CW, 0.24, v, size=10, color="note")
    _reserve_bottom(s, FOOTER_TOP - 0.3)
    return True


def _fb_footnote(s, v):
    _role_box(s, "footnote", ML, FOOTER_TOP - 0.56, CW, 0.24, v, size=10, color="note")
    _reserve_bottom(s, FOOTER_TOP - 0.56)
    return True


def _fb_tracker(s, v):
    try:
        top = s.ph("message").top / 914400
    except KeyError:
        top = 0.5
    if top < 0.35:
        _say("メッセージ枠の上にトラッカーを置く余白が無いので、トラッカーは省いた（章の位置は中扉で示す）")
        return True
    _role_box(s, "tracker", ML, max(0.08, top - 0.3), CW * 0.7, 0.24, v, size=10, color="note")
    return True


def _fb_chart_head(role, dy, size, bold, color):
    def f(s, v):
        if not s.has("content"):
            return False
        c = s.ph("content")
        x, y, w = c.left / 914400, c.top / 914400, c.width / 914400
        sh = getattr(s, "_shift", {})
        _role_box(s, role, x, y + sh.get("content", 0), w, 0.28, v, size=size, bold=bold, color=color)
        sh["content"] = sh.get("content", 0) + dy
        s._shift = sh
        return True
    return f


_FALLBACK = {"source": _fb_source, "footnote": _fb_footnote, "tracker": _fb_tracker,
             "chart_title": _fb_chart_head("chart_title", 0.32, 14, True, "text"),
             "unit": _fb_chart_head("unit", 0.28, 12, False, "note")}

