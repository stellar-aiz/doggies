"""brand_master.py — adopt の後に、Stellar AIz のスライドマスターの「型」をスキルの骨組みに移す

adopt（deck_tools.py adopt）が移すのは、テーマカラー・フォント・ロゴ・組織名・大きさまで。
Stellar AIz のマスターは、それに加えて次の点がこのスキルの既定と違うので、ここで移す。

| 部分 | スキルの既定 | Stellar AIz のマスター | ここでの扱い |
|---|---|---|---|
| 見出し | 小さなトラッカー（10pt）＋メッセージ（22pt・基本色）＋下線 | 見出しラベル（26pt・黒・太字）＋青太字の1行（18pt） | tracker＝見出しラベル、message＝青太字の行。下線は引かない |
| フッター | 罫線＋組織名（左）＋ページ番号（右） | © 表記（左）＋ページ番号（中央）。罫線なし | 同じ形にする |
| 表紙 | 白地＋ロゴ | 地球の全面写真＋ロゴマーク・ワードマーク・タグライン、文字は白 | 同じ形にする |
| 中扉 | 白地 | （マスターに無い） | ロケットの全面写真＋白文字 |
| 写真付き本文 | 無い | 右に地球の写真（1_Title and Content） | 13_本文_写真右（役割名 photo_right）を足す |

本文エリアの上端（1.6インチ〜）と余白（0.5インチ）はスキルの骨組みのまま。見本帳・部品の座標がそのまま使える。
マスターが更新されたら、次の順でやり直す（どちらも何度でもやり直せる）：

    python deck_tools.py adopt 新しいマスターのPPTX --base 配布版の01_template.pptx --color base=… （色は 10_house_rules.md の表）
    python brand_master.py 新しいマスターのPPTX
    python deck_tools.py reskin 02_chart_patterns.pptx       # 見本帳の見た目も新しいテンプレートに合わせる
    python sample/build_sample.py                             # 作例を作り直す
"""
import copy, io, os, re, sys
from lxml import etree
from pptx import Presentation
from pptx.util import Inches, Pt, Emu
from pptx.oxml.ns import qn

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import template_profile as tp

A = "http://schemas.openxmlformats.org/drawingml/2006/main"
P = "http://schemas.openxmlformats.org/presentationml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS = {"a": A, "p": P, "r": R}
E = 914400

# ------------------------------------------------------------ 位置（インチ）。マスターの見出しの型を、スキルの本文エリア（1.6〜）の上に収める
ML, CW = 0.5, 12.333
TRACKER = (ML, 0.34, CW, 0.46)      # 見出しラベル：下揃え。26pt 太字 黒
MESSAGE = (ML, 0.84, CW, 0.64)      # メッセージ：上揃え。18pt 太字 強調色（2行まで）
PHOTO_RIGHT_X = 8.507               # 写真右レイアウトの写真の左端（マスターの 1_Title and Content と同じ）
PHOTO_TEXT_W = 7.74                 # 写真右レイアウトの文字枠の幅（右端 8.24）
FOOTER_Y = 7.10
PHOTO_RIGHT_LAYOUT = "13_本文_写真右"


def _cust(prs):
    th = tp._theme_root(prs)
    lst = th.find(".//a:custClrLst", NS)
    out = {}
    names = {nm: r for r, nm in tp.ADOPT_CUSTOM}
    for cc in (lst if lst is not None else []):
        r = names.get(cc.get("name"))
        c = cc.find("a:srgbClr", NS)
        if r and c is not None:
            out[r] = c.get("val")
    return out


def _el(tag, **attrs):
    ns, t = tag.split(":")
    e = etree.Element("{%s}%s" % (NS[ns], t))
    for k, v in attrs.items():
        e.set(k, str(v))
    return e


def _sub(parent, tag, **attrs):
    e = _el(tag, **attrs)
    parent.append(e)
    return e


def _xfrm(shape_el, x, y, w, h):
    spPr = shape_el.find("p:spPr", NS)
    xf = spPr.find("a:xfrm", NS)
    if xf is None:
        xf = _el("a:xfrm"); spPr.insert(0, xf)
    for ch in list(xf):
        xf.remove(ch)
    _sub(xf, "a:off", x=int(x * E), y=int(y * E))
    _sub(xf, "a:ext", cx=int(w * E), cy=int(h * E))


def _style(shape_el, size, color, bold=True, anchor="t", font="mj", line=None, align=None):
    """プレースホルダの1段落目の書式を lstStyle で決める（スライド側では書式を持たない）"""
    tx = shape_el.find("p:txBody", NS)
    bp = tx.find("a:bodyPr", NS)
    for k in ("lIns", "tIns", "rIns", "bIns"):
        bp.set(k, "0")
    bp.set("anchor", anchor)
    for ch in list(bp):
        bp.remove(ch)
    _sub(bp, "a:noAutofit")
    old = tx.find("a:lstStyle", NS)
    lst = _el("a:lstStyle")
    if old is not None:
        tx.replace(old, lst)
    else:
        tx.insert(1, lst)
    p1 = _sub(lst, "a:lvl1pPr", marL=0, indent=0)
    if align:
        p1.set("algn", align)
    if line:
        ls = _sub(p1, "a:lnSpc"); _sub(ls, "a:spcPct", val=int(line * 1000))
    sb = _sub(p1, "a:spcBef"); _sub(sb, "a:spcPts", val=0)
    _sub(p1, "a:buNone")
    d = _sub(p1, "a:defRPr", sz=int(size * 100), b="1" if bold else "0")
    f = _sub(d, "a:solidFill"); _sub(f, "a:srgbClr", val=color)
    _sub(d, "a:latin", typeface=f"+{font}-lt"); _sub(d, "a:ea", typeface=f"+{font}-ea")
    # スライド側に残っている文字単位の書式（見本の枠の文字）は外して、レイアウトの書式に従わせる
    for r in tx.iter("{%s}rPr" % A, "{%s}endParaRPr" % A):
        for k in ("sz", "b"):
            if k in r.attrib:
                del r.attrib[k]
        for ch in list(r):
            if etree.QName(ch).localname in ("solidFill", "latin", "ea"):
                r.remove(ch)


def _prompt(shape_el, text):
    tx = shape_el.find("p:txBody", NS)
    ps = tx.findall("a:p", NS)
    for p in ps[1:]:
        tx.remove(p)
    p = ps[0]
    for r in p.findall("a:r", NS):
        p.remove(r)
    r = _el("a:r"); _sub(r, "a:rPr", lang="ja-JP", altLang="en-US")
    t = _sub(r, "a:t"); t.text = text
    end = p.find("a:endParaRPr", NS)
    if end is not None:
        end.addprevious(r)
    else:
        p.append(r)


def _picture(part_owner, tree, blob, name, x, y, w, h, back=False, crop_left=None, glow=None):
    from pptx.oxml.shapes.picture import CT_Picture
    _, rid = part_owner.part.get_or_add_image_part(io.BytesIO(blob))
    nid = max([int(e.get("id")) for e in tree.iter("{%s}cNvPr" % P) if e.get("id", "").isdigit()] + [1]) + 1
    pic = CT_Picture.new_pic(nid, name, "", rid, int(x * E), int(y * E), int(w * E), int(h * E))
    if crop_left is not None:
        bf = pic.find("p:blipFill", NS)
        st = bf.find("a:stretch", NS)
        st.addprevious(_el("a:srcRect", l=int(crop_left * 100000)))
    if glow:
        spPr = pic.find("p:spPr", NS)
        spPr.append(etree.fromstring(glow))
    nv = pic.find("p:nvPicPr/p:nvPr", NS)
    nv.set("userDrawn", "1")
    if back:
        tree.insert(2, pic)
    else:
        tree.append(pic)
    return pic


def _textbox(tree, name, text, x, y, w, h, size, color, bold=False, align="l", font="mj"):
    nid = max([int(e.get("id")) for e in tree.iter("{%s}cNvPr" % P) if e.get("id", "").isdigit()] + [1]) + 1
    sp = etree.fromstring(
        f'<p:sp xmlns:p="{P}" xmlns:a="{A}"><p:nvSpPr><p:cNvPr id="{nid}" name="{name}"/><p:cNvSpPr txBox="1"/>'
        f'<p:nvPr userDrawn="1"/></p:nvSpPr><p:spPr><a:xfrm><a:off x="{int(x*E)}" y="{int(y*E)}"/>'
        f'<a:ext cx="{int(w*E)}" cy="{int(h*E)}"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:noFill/></p:spPr>'
        f'<p:txBody><a:bodyPr wrap="square" lIns="0" tIns="0" rIns="0" bIns="0" anchor="ctr"><a:noAutofit/></a:bodyPr><a:lstStyle/>'
        f'<a:p><a:pPr algn="{align}"/><a:r><a:rPr lang="ja-JP" altLang="en-US" sz="{int(size*100)}" b="{1 if bold else 0}">'
        f'<a:solidFill><a:srgbClr val="{color}"/></a:solidFill><a:latin typeface="+{font}-lt"/><a:ea typeface="+{font}-ea"/></a:rPr>'
        f'<a:t></a:t></a:r></a:p></p:txBody></p:sp>')
    sp.find(".//a:t", NS).text = text
    tree.append(sp)
    return sp


def _remove(shape):
    shape._element.getparent().remove(shape._element)


def _slide_media(src, slide_idx=None, layout_name=None):
    """元のマスターから画像を拾う：表紙写真・ロケット・ロゴマーク・ワードマーク"""
    out = {}
    for L in src.slide_layouts:
        for shp in L.shapes:
            if shp.shape_type == 13:
                try:
                    blob = shp.image.blob
                except Exception:
                    continue
                full = shp.width >= src.slide_width * 0.95 and shp.height >= src.slide_height * 0.95
                if full and L.name.lower().startswith("cover"):
                    out.setdefault("cover_photo", blob)
                elif full:
                    out.setdefault("dark_photo", blob)
                elif shp.left > src.slide_width * 0.5:
                    out.setdefault("side_photo", blob)
                    out.setdefault("side_crop", None)
                    sr = shp._element.find(".//a:srcRect", NS)
                    if sr is not None and sr.get("l"):
                        out["side_crop"] = int(sr.get("l")) / 100000
    s1 = src.slides[0] if len(src.slides) else None
    if s1 is not None:
        for shp in s1.shapes:
            if shp.shape_type != 13:
                continue
            blip = shp._element.find(".//a:blip", NS)
            svg = None
            for e in blip.iter():
                if etree.QName(e).localname == "svgBlip":
                    svg = e.get("{%s}embed" % R)
            if svg:
                out["wordmark_svg"] = shp.part.related_part(svg).blob
                out["wordmark_box"] = shp
            else:
                try:
                    if shp.image.size[0] < 1200:
                        out["mark"] = shp.image.blob
                        out["mark_box"] = shp
                except Exception:
                    pass
        for shp in s1.shapes:
            if shp.has_text_frame and not shp.is_placeholder and shp.text_frame.text.strip():
                out["tagline"] = shp.text_frame.text.strip()
                out["tagline_box"] = shp
    for k in ("cover_photo", "dark_photo", "side_photo"):
        if out.get(k):
            out[k] = _jpeg(out[k])
    return out


def _jpeg(blob, q=88):
    """全面写真は JPEG にして軽くする（PNG のままだと 1 枚 1.5MB 前後）"""
    from PIL import Image
    im = Image.open(io.BytesIO(blob)).convert("RGB")
    b = io.BytesIO(); im.save(b, "JPEG", quality=q, optimize=True)
    return b.getvalue() if len(b.getvalue()) < len(blob) else blob


def _wordmark_png(svg_blob):
    try:
        import cairosvg
    except ImportError:
        raise SystemExit("cairosvg が必要：pip install cairosvg --break-system-packages")
    return cairosvg.svg2png(bytestring=svg_blob, output_width=2000)


GLOW = (f'<a:effectLst xmlns:a="{A}"><a:glow rad="179960"><a:schemeClr val="accent1"><a:alpha val="40000"/></a:schemeClr>'
        f'</a:glow></a:effectLst>')


def _box(shp):
    return tuple(v / E for v in (shp.left, shp.top, shp.width, shp.height))


def _brand_cover(layout, prs, media, roles, keep_date_line=True):
    tree = layout._element.find("p:cSld/p:spTree", NS)
    for shp in list(layout.shapes):                       # adopt が置いた写真・ロゴ・台座を外す
        if not shp.is_placeholder and (shp.shape_type == 13 or shp.name == "Logo plate"):
            _remove(shp)
    W, H = prs.slide_width / E, prs.slide_height / E
    if media.get("cover_photo"):
        _picture(layout, tree, media["cover_photo"], "Cover photo", 0, 0, W, H, back=True)
    for shp in layout.placeholders:
        t = tp._ph_type(shp)
        if t in ("ctrTitle", "title"):
            _xfrm(shp._element, ML, 1.20, CW, 1.60)
            _style(shp._element, 40, "FFFFFF", anchor="b", line=90)
        elif t == "subTitle":
            _xfrm(shp._element, ML, 2.92, CW, 0.40)
            _style(shp._element, 18, "FFFFFF", bold=False)
        elif shp.name == "date":                          # 機密区分（上端。マスターの「○○御中」の位置）
            _xfrm(shp._element, ML, 0.52, 6.0, 0.30)
            _style(shp._element, 12, "FFFFFF", bold=False, anchor="b", font="mn")
    for shp in list(layout.shapes):                       # 固定文字（日付・組織名の行）
        if not shp.is_placeholder and shp.has_text_frame and shp.text_frame.text.strip():
            if keep_date_line:
                _xfrm(shp._element, ML, 3.40, CW, 0.32)
                for r in shp._element.iter("{%s}rPr" % A):
                    for ch in list(r):
                        if etree.QName(ch).localname == "solidFill":
                            r.remove(ch)
                    f = _el("a:solidFill"); _sub(f, "a:srgbClr", val="FFFFFF"); r.insert(0, f)
                    r.set("sz", "1400")
                ts = shp._element.findall(".//a:t", NS)
                if ts:
                    ts[0].text = "2026年X月X日　Stellar AIz Inc."
                    for t in ts[1:]:
                        t.text = ""
            else:
                _remove(shp)
    # ロゴ：マーク＋ワードマーク＋タグライン（元の資料の表紙と同じ位置）
    if media.get("mark"):
        _picture(layout, tree, media["mark"], "Logo mark", *_box(media["mark_box"]), glow=GLOW)
    if media.get("wordmark_svg"):
        _picture(layout, tree, _wordmark_png(media["wordmark_svg"]), "Logo wordmark", *_box(media["wordmark_box"]))
    if media.get("tagline"):
        x, y, w, h = _box(media["tagline_box"])
        _textbox(tree, "Logo tagline", media["tagline"], x, y, w, h, 24, "FFFFFF", bold=True, align="ctr", font="mn")


def _brand_section(layout, prs, media, roles):
    tree = layout._element.find("p:cSld/p:spTree", NS)
    for shp in list(layout.shapes):
        if not shp.is_placeholder and shp.shape_type == 13:
            _remove(shp)
    W, H = prs.slide_width / E, prs.slide_height / E
    photo = media.get("dark_photo") or media.get("cover_photo")
    if photo:
        _picture(layout, tree, photo, "Section photo", 0, 0, W, H, back=True)
    for shp in layout.placeholders:
        if shp.name == "section_no":
            _xfrm(shp._element, ML, 1.90, 4.0, 1.10)
            _style(shp._element, 54, roles["emph2"], anchor="b")
        elif shp.name == "title":
            _xfrm(shp._element, ML, 3.15, 7.2, 1.50)
            _style(shp._element, 36, "FFFFFF", anchor="t", line=90)
        elif shp.name == "lead":
            _xfrm(shp._element, ML, 4.80, 7.0, 0.90)
            _style(shp._element, 16, roles["bg_hi"], bold=False, font="mn")


def _brand_body(layout, roles):
    for shp in list(layout.shapes):
        if shp.name == "Title rule":
            _remove(shp)
    for shp in layout.placeholders:
        if shp.name == "tracker":
            _xfrm(shp._element, *TRACKER)
            _style(shp._element, 26, roles["text"], anchor="b")
            _prompt(shp._element, "見出しラベル（章｜節）")
        elif shp.name == "message":
            _xfrm(shp._element, *MESSAGE)
            _style(shp._element, 18, roles["emph"], anchor="t", line=100)
            _prompt(shp._element, "メッセージ：このスライドの結論を1〜2行の文章で書く")


def _tx2_to_base(prs, roles):
    """配布版は「tx2（dk2）＝基本色」で組んである。Stellar AIz のテーマでは dk2 がスレート（2E404D）なので、
    マスター・レイアウトの tx2 参照（箇条書きの記号・見出しなど）を基本色に置き換える"""
    for el in [prs.slide_master._element] + [L._element for L in prs.slide_layouts]:
        for e in list(el.iter("{%s}schemeClr" % A)):
            if e.get("val") in ("tx2", "dk2"):
                new = _el("a:srgbClr", val=roles["base"])
                for ch in e:
                    new.append(ch)
                e.getparent().replace(e, new)


def _brand_master(prs, roles):
    _tx2_to_base(prs, roles)
    m = prs.slide_master
    for shp in list(m.shapes):
        if shp.name == "Footer rule":
            _remove(shp)
        elif shp.name == "Organization":
            _xfrm(shp._element, ML, FOOTER_Y, 6.0, 0.16)
        elif shp.name == "Page number":
            W = prs.slide_width / E
            _xfrm(shp._element, W / 2 - 0.5, FOOTER_Y, 1.0, 0.16)
            for p in shp._element.iter("{%s}pPr" % A):
                p.set("algn", "ctr")
            for r in shp._element.iter("{%s}rPr" % A):
                r.set("sz", "800")
        elif shp.is_placeholder and tp._ph_type(shp) == "title":
            _xfrm(shp._element, *MESSAGE)
    ts = m._element.find(".//p:titleStyle/a:lvl1pPr/a:defRPr", NS)    # マスターのタイトル＝メッセージ（青太字 18pt）
    if ts is not None:
        ts.set("sz", "1800")
        for ch in list(ts):
            if etree.QName(ch).localname == "solidFill":
                ts.remove(ch)
        f = _el("a:solidFill"); _sub(f, "a:srgbClr", val=roles["emph"]); ts.insert(0, f)


def _photo_right(prs, media, roles):
    if not media.get("side_photo"):
        return None
    have = next((L for L in prs.slide_layouts if L.name == PHOTO_RIGHT_LAYOUT), None)
    if have is not None:
        return have
    body = next(L for L in prs.slide_layouts if L.name == "05_本文_標準")
    L = tp._clone_layout(prs, body, PHOTO_RIGHT_LAYOUT)
    for shp in L.shapes:
        if shp.width / E > PHOTO_TEXT_W + 0.01 and shp.left / E < 1.0:
            shp.width = Inches(PHOTO_TEXT_W)
    tree = L._element.find("p:cSld/p:spTree", NS)
    W, H = prs.slide_width / E, prs.slide_height / E
    _picture(L, tree, media["side_photo"], "Side photo", PHOTO_RIGHT_X, 0, W - PHOTO_RIGHT_X, H,
             back=True, crop_left=media.get("side_crop") or 0.638)
    return L


def _profile_add_photo_right(prof_path):
    t = open(prof_path, encoding="utf-8").read()
    if "photo_right" in t:
        return
    line = (f'photo_right   = "{PHOTO_RIGHT_LAYOUT}"  # 本文：写真右（右3分の1にブランド写真）。導入・課題・実績など、'
            f'1デッキに1〜2枚まで。図は s.zone("content") の中だけに描く\n')
    t = re.sub(r"(\[layouts\]\n(?:.*\n)*?)(\n\[placeholders\])", lambda m: m.group(1) + line + m.group(2), t, count=1)
    open(prof_path, "w", encoding="utf-8").write(t)


# ------------------------------------------------------------ 見本スライド（使い方の数枚）をマスターの型に合わせる
_SAMPLE_TEXT = [
    ("① トラッカー：章｜節（今どこの話か）", "① 見出しラベル（トラッカー）：章｜節"),
    ("メッセージ：22pt 太字（基本色）", "見出しラベル26pt 黒／メッセージ18pt 強調色（太字）"),
    ("メッセージ：22pt太字（基本色）", "見出しラベル26pt 黒／メッセージ18pt 強調色（太字）"),
    ("脚注・出所・トラッカー：10pt（テンプレ既定）", "脚注・出所：10pt（テンプレ既定）"),
    ("⑨ ページ番号と組織名はマスターが自動表示", "⑨ © 表記とページ番号はマスターが自動表示"),
]


def _set_text(shp, text):
    tf = shp.text_frame
    lvl = 0 if isinstance(text, str) else 1           # リストは段落レベル1（記号はテンプレートが付ける）
    if isinstance(text, str):
        text = [text]
    tf.text = text[0]
    tf.paragraphs[0].level = lvl
    for t in text[1:]:
        p = tf.add_paragraph(); p.text = t; p.level = lvl


def _named(slide):
    """スライドの枠を、レイアウトの枠の名前（役割名）で引けるようにする"""
    lay = {lp.placeholder_format.idx: lp.name for lp in slide.slide_layout.placeholders}
    return [(lay.get(ph.placeholder_format.idx, ph.name), ph) for ph in slide.placeholders]


def _brand_samples(prs, roles):
    import pptx
    slides = list(prs.slides)
    if not slides:
        return
    for sl in slides:
        tp._rewrite_paragraphs(sl._element, lambda t: _rewrite(t))
        for shp in sl.placeholders:            # 見出しラベル・メッセージは、スライド側の文字書式を外してレイアウトに従わせる
            try:
                nm = shp.placeholder_format.idx
            except Exception:
                continue
            lay = {lp.placeholder_format.idx: lp for lp in sl.slide_layout.placeholders}
            lp = lay.get(nm)
            if lp is not None and lp.name in ("tracker", "message"):
                for r in shp._element.iter("{%s}rPr" % A):
                    for k in ("sz", "b"):
                        r.attrib.pop(k, None)
                    for ch in list(r):
                        if etree.QName(ch).localname == "solidFill":
                            r.remove(ch)
    cover = slides[0]
    if cover.slide_layout.name == "01_表紙":
        for shp in list(cover.placeholders):
            t = shp.text_frame.text if shp.has_text_frame else ""
            if t.strip() == "テンプレート見本":
                _remove(shp)
            elif t.startswith("v2.0"):
                _set_text(shp, "社外秘　｜　テンプレート見本（資料を作るときは Deck() が自動で外す）")
    by = {L.name: L for L in prs.slide_layouts}
    lst = prs.slides._sldIdLst
    back_at = next((i for i, sl in enumerate(prs.slides) if sl.slide_layout.name == tp.BACK_COVER_LAYOUT), len(lst))
    new = []
    if "02_中扉" in by and not any(sl.slide_layout.name == "02_中扉" for sl in prs.slides):
        s = prs.slides.add_slide(by["02_中扉"])
        for nm, ph in _named(s):
            if nm == "section_no": _set_text(ph, "01")
            elif nm == "title": _set_text(ph, "中扉：章の名前")
            elif nm == "lead": _set_text(ph, "役割名 section。章が3つ以上ある資料だけに入れる（03 §13）")
        new.append(s)
    if PHOTO_RIGHT_LAYOUT in by and not any(sl.slide_layout.name == PHOTO_RIGHT_LAYOUT for sl in prs.slides):
        s = prs.slides.add_slide(by[PHOTO_RIGHT_LAYOUT])
        for nm, ph in _named(s):
            if nm == "tracker": _set_text(ph, "テンプレートの使い方｜写真右")
            elif nm == "message": _set_text(ph, "写真右は導入・課題・実績の要所に絞り、図表は左の本文エリアだけに置く")
            elif nm == "chart_title": _set_text(ph, "使いどころ（役割名 photo_right）")
            elif nm == "content": _set_text(ph, [
                "1デッキに1〜2枚まで。課題・市場・実績など、読み手の注意を集めたい要所に使う",
                "図表と文字は s.zone(\"content\") の中だけに描き、写真に重ねない",
                "チャート＋示唆・表・3カラムなど、横幅が要る型には使わない",
                "本文の幅は約7.7インチ。メッセージも2行に収まる長さにする"])
            elif nm == "source": _set_text(ph, "出所：Stellar AIz マスター")
        new.append(s)
    for s in new:                                        # 裏表紙の見本の前に並べる
        sid = lst[-1] if False else next(x for x in lst if prs.part.related_part(x.rId) is s.part)
        lst.remove(sid)
        lst.insert(back_at, sid)
        back_at += 1


def _rewrite(t):
    for a, b in _SAMPLE_TEXT:
        t = t.replace(a, b)
    return re.sub(r"テーマ（Meiryo＋", "テーマ（Meiryo UI＋", t)


def _fix_jpan_font(prs):
    th_part = prs.slide_master.part.part_related_by(
        "http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme")
    th = etree.fromstring(th_part.blob)
    for kind in ("majorFont", "minorFont"):
        f = th.find(f".//a:fontScheme/a:{kind}", NS)
        ea = f.find("a:ea", NS).get("typeface") if f is not None and f.find("a:ea", NS) is not None else None
        if ea:
            for e in f.findall("a:font[@script='Jpan']", NS):
                e.set("typeface", ea)
    th_part._blob = etree.tostring(th, xml_declaration=True, encoding="UTF-8", standalone=True)


def _drop_unused_images(prs):
    """外した写真・ロゴの画像がレイアウトに残らないようにする（ファイルが重くなるため）"""
    from pptx.opc.constants import RELATIONSHIP_TYPE as RT
    for L in list(prs.slide_layouts) + list(prs.slides):
        xml = etree.tostring(L._element).decode()
        for rid, rel in list(L.part.rels.items()):
            if rel.reltype == RT.IMAGE and f'"{rid}"' not in xml:
                L.part.drop_rel(rid) if hasattr(L.part, "drop_rel") else None
                if rid in L.part.rels:
                    L.part.rels.pop(rid)


def main(source, template=None, profile=None):
    template = template or os.path.join(HERE, "01_template.pptx")
    profile = profile or os.path.join(HERE, "template_profile.toml")
    if not tp.is_adopted(template):
        raise SystemExit("先に deck_tools.py adopt でテンプレートを作り直す（このスクリプトは adopt の後に使う）")
    src = Presentation(source)
    prs = Presentation(template)
    if any(shp.name == "Logo mark" for L in prs.slide_layouts for shp in L.shapes):
        raise SystemExit("このテンプレートには、もうマスターの型を移してある。やり直すときは adopt（--base 配布版）からやり直す")
    roles = _cust(prs)
    media = _slide_media(src)
    _brand_master(prs, roles)
    for L in prs.slide_layouts:
        if L.name == "01_表紙":
            _brand_cover(L, prs, media, roles)
        elif L.name == tp.BACK_COVER_LAYOUT:
            _brand_cover(L, prs, media, roles, keep_date_line=False)
        elif L.name == "02_中扉":
            _brand_section(L, prs, media, roles)
        elif L.name == "03_目次":                         # 目次の「目次」は見出しラベルと同じ書式
            for shp in L.placeholders:
                if shp.name == "title":
                    _style(shp._element, 26, roles["text"], anchor="t")
        elif any(p.name in ("tracker", "message") for p in L.placeholders):
            _brand_body(L, roles)
    _photo_right(prs, media, roles)
    _fix_jpan_font(prs)
    _brand_samples(prs, roles)
    _drop_unused_images(prs)
    prs.save(template)
    _profile_add_photo_right(profile)
    print(f"マスターの型を移した：見出し（ラベル＋青太字のメッセージ）／フッター（© 左・番号中央）／表紙・裏表紙／中扉／{PHOTO_RIGHT_LAYOUT}")
    print(f"template -> {template}\nprofile  -> {profile}")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__); sys.exit(1)
    import deck_log
    with deck_log.guard():
        main(sys.argv[1])
