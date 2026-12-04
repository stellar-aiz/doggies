"""pptx_edit.py — 外で作られた PPTX を、その資料の書式のまま直すための道具（手順は 08_edit_external_pptx.md）

このスキルのテンプレート（01_template.pptx）・対応表・slide_kit には頼らない。色・フォント・大きさは、
直す資料の中にあるもの（テーマの色・既存の図形）から借りる。

CLI:
  python pptx_edit.py inspect deck.pptx --brief                    1枚1行の目次（枚数が多い資料はまずこれ）
  python pptx_edit.py inspect deck.pptx [--slides 2,5] [--json]   中身の一覧（資料の書式・枠・図形・表・グラフ・画像・ノート）
  python pptx_edit.py lint    deck.pptx --before 元.pptx           外の資料向けの検品（直したところだけを見る。資料の作法は問わない）
  python pptx_edit.py compare 元.pptx deck.pptx out_dir           直す前と後を画像にして、変わった枚だけ左右に並べる
  python pptx_edit.py clear-notes deck.pptx out.pptx              @doggies ステッカーを消す（ファイルのプロパティは触らない）
  python pptx_edit.py check   deck.pptx                            壊れていないか（関係の切れ・重複したID）だけを確かめる

ライブラリ（直すスクリプトから import pptx_edit as pe）:
  prs = pe.load("元.pptx")                       開く（.ppt は開けない。PowerPoint で .pptx に保存し直してもらう）
  s = pe.slide(prs, 3)                           3枚目（番号は1から）
  shp = pe.find(s, "売上高", kind="table")       図形を探す：数字＝shape id（inspect の [id]）、文字列＝名前 → 文字の完全一致 → 部分一致（1つに決まらなければ候補を出して止まる）。
                                                 kind で種類を絞る（table・chart・picture・title など）
  pe.set_text(shp, "新しい文")                    文字を置き換える（段落・最初の文字の書式は残す）。["一", (1, "子"), …] で段落とレベル
  pe.replace_text(prs, "旧社名", "新社名")         文字の部分置換（書式の切れ目をまたいでも、周りの書式は残す）。prs / slide / shape に使える。charts=True でグラフの中の文字も
  pe.duplicate_slide(prs, 3, to=4)               3枚目を複製して4枚目に置く（グラフは別物として複製。画像は共有。ステッカーは写さない）
  pe.delete_slide(prs, 5) / pe.move_slide(prs, 5, 2)
  pe.clone_shape(shp, dx=0, dy=1.2)              同じ書式の図形をもう1つ（グループの中なら同じグループに入れる。別の枚に置くなら slide=…）
  pe.table_cell(shp, r, c, "文") / pe.table_add_row(shp, copy_from=-1, texts=[…]) / pe.table_del_row(shp, r)
  pe.table_add_col(shp, copy_from=-1) / pe.table_del_col(shp, c)
  pe.chart_data(shp) → (categories, {系列名: 値}) / pe.chart_update(shp, categories=[…], series={…})
  pe.chart_labels(shp) / pe.chart_set_label(shp, "+140", "+40")   グラフの中の手で書いた文字（値と連動しないラベル・タイトル）
  pe.slide_no(prs, s)                            控えたスライドの今の番号（消す・並べ替えで番号がずれるときに）
  pe.replace_picture(shp, "new.png", fit="contain"|"cover"|"stretch")
  pe.box(s, x, y, w, h, "文", fill="accent1", color="lt1")   新しい箱（色はテーマの名前か inspect に出た RRGGBB。フォントはテーマのまま）
  pe.text(s, x, y, w, h, "文", size=14, color="tx1")
  pe.question(s, "2026年は計画値で良いですか？", near=shp)    @you ステッカー（人への確認）
  pe.save(prs, "v1/outputs/元.pptx")             保存（元のファイルへの上書きは止める。保存前に check と同じ確認をする）
位置・大きさはインチ。
"""
import os, re, sys, json, copy, glob
from collections import Counter
from pptx import Presentation
from pptx.util import Emu, Pt
from pptx.oxml.ns import qn
from pptx.enum.shapes import MSO_SHAPE_TYPE, MSO_SHAPE
from pptx.enum.dml import MSO_THEME_COLOR
from pptx.dml.color import RGBColor
from pptx.opc.constants import RELATIONSHIP_TYPE as RT

EMU = 914400
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
P14 = "http://schemas.microsoft.com/office/powerpoint/2010/main"
DGM_URI = "http://schemas.openxmlformats.org/drawingml/2006/diagram"


def _in(v):
    return round((v or 0) / EMU, 2)


# ============================================================ open / save
def load(path):
    ext = os.path.splitext(path)[1].lower()
    if ext == ".ppt":
        raise SystemExit("[ERROR] .ppt（古い形式）は開けない。PowerPoint で「名前を付けて保存 → .pptx」にしてもらう")
    if ext in (".key", ".odp", ".pdf"):
        raise SystemExit(f"[ERROR] {ext} は PowerPoint の形式ではない。.pptx に書き出してもらう")
    try:
        prs = Presentation(path)
    except Exception as e:
        raise SystemExit(f"[ERROR] 開けない（パスワード付き・壊れている・PPTX でない可能性）：{e}")
    prs._pe_src = os.path.abspath(path)
    return prs


def save(prs, path, overwrite=False):
    """保存。既にあるファイル（元のファイルも、前に出した版のファイルも）への上書きは overwrite=True のときだけ
    （人に頼まれたときだけ使う）。止めたときは output_exists を記録に残す"""
    import deck_log
    with deck_log.run() as log:
        src = getattr(prs, "_pe_src", None)
        if src and os.path.abspath(path) == src and not overwrite:
            log.stop("output_exists", f"保存先 {path} が元ファイルと同じため保存を停止した")
        log.refuse_existing(path, overwrite)
        probs = _check_prs(prs)
        if probs:
            log.stop("save_check_failed", "保存前の確認で壊れている所が見つかった：\n  " + "\n  ".join(probs))
        prs.save(path)
        log.event("publish", slides=len(prs.slides))
    return path


def _check_prs(prs):
    """各スライドの r:id が関係に存在するか・図形 ID の重複・セクションの参照切れ"""
    probs = []
    ids = set()
    for i, s in enumerate(prs.slides, 1):
        rids = set(s.part.rels.keys()) if hasattr(s.part.rels, "keys") else {r for r in s.part.rels}
        for el in s._element.iter():
            for k, v in el.attrib.items():
                if k.startswith("{%s}" % R_NS) and v and v not in rids:
                    probs.append(f"スライド{i}: 関係 {v} が無い（{el.tag.split('}')[-1]}）")
        seen = Counter(el.get("id") for el in s._element.iter(qn("p:cNvPr")))
        dup = [k for k, n in seen.items() if n > 1]
        if dup:
            probs.append(f"スライド{i}: 図形の id が重複 {dup[:5]}")
        ids.add(s.slide_id)
    for sec in prs.part._element.iter("{%s}sldId" % P14):
        if int(sec.get("id")) not in ids:
            probs.append(f"セクションが無いスライド id={sec.get('id')} を指している")
    return probs


def cmd_check(path):
    prs = load(path)
    probs = _check_prs(prs)
    print("OK: 関係の切れ・ID の重複・セクションの参照切れは見つかりませんでした" if not probs else "\n".join("[ERROR] " + p for p in probs))
    return probs


# ============================================================ find
def slide_no(prs, sl):
    """スライドの今の番号（1から）。番号がずれる直しの前に、pe.slide(prs, 6) で枚を控えておき、これで今の番号を引く"""
    for i, s in enumerate(prs.slides, 1):
        if s.slide_id == sl.slide_id:
            return i
    raise SystemExit("[ERROR] その枚はもう無い（消した後かもしれない）")


def _no(prs, x):
    return x if isinstance(x, int) else slide_no(prs, x)


def slide(prs, no):
    if not isinstance(no, int):
        return no
    n = len(prs.slides)
    if not 1 <= no <= n:
        raise SystemExit(f"[ERROR] スライド{no} は無い（全{n}枚）")
    return prs.slides[no - 1]


def iter_shapes(shapes):
    for shp in shapes:
        yield shp
        if shp.shape_type == MSO_SHAPE_TYPE.GROUP:
            yield from iter_shapes(shp.shapes)


def _text(shp):
    if getattr(shp, "has_text_frame", False) and shp.has_text_frame:
        return shp.text_frame.text
    if getattr(shp, "has_table", False) and shp.has_table:
        return "\n".join(c.text for r in shp.table.rows for c in r.cells)
    if shp.shape_type == MSO_SHAPE_TYPE.GROUP:
        return "\n".join(t for t in (_text(c) for c in shp.shapes) if t)
    return ""


def _is_sticker(shp):
    t = _text(shp).strip()
    return shp.name in ("CLAUDE_NOTE", "CLAUDE_QUESTION") or t.startswith(("@doggies", "@claude")) or t.startswith("@you")


def find(sl, key, kind=None):
    """数字＝shape id、文字列＝名前の完全一致 → 文字の完全一致 → 部分一致。1つに決まらなければ候補を出して止まる。
    kind で種類を絞る（"table"・"chart"・"picture"・"group"・"text"・"shape"・"ph:title" など。inspect の種類名）"""
    shapes = list(iter_shapes(sl.shapes))
    if kind:
        shapes = [s for s in shapes if _kind(s) == kind or (kind == "title" and _kind(s) in ("ph:title", "ph:center_title"))]
    if isinstance(key, int):
        hit = [s for s in shapes if s.shape_id == key]
    else:
        body = [s for s in shapes if not _is_sticker(s)]          # ステッカー（@doggies・@you）は探さない
        hit = ([s for s in shapes if s.name == key] or [s for s in body if _text(s).strip() == key]
               or [s for s in body if key in _text(s)])
        # グループと中身が両方当たるときは、いちばん内側を選ぶ
        if len(hit) > 1:
            inner = [s for s in hit if s.shape_type != MSO_SHAPE_TYPE.GROUP]
            hit = inner or hit
    if len(hit) == 1:
        return hit[0]
    cand = " / ".join(f"[id {s.shape_id}] {s.name}『{_text(s)[:20]}』" for s in (hit or shapes)[:12])
    raise SystemExit(f"[ERROR] 『{key}』で図形が{'見つからない' if not hit else str(len(hit)) + '個当たる'}。候補：{cand}")


# ============================================================ text
def _txBody(target):
    """shape / table cell / text_frame → txBody 要素"""
    if hasattr(target, "text_frame"):
        target = target.text_frame
    return target._txBody


def _first_rpr(p):
    for r in p.findall(qn("a:r")):
        rpr = r.find(qn("a:rPr"))
        return copy.deepcopy(rpr) if rpr is not None else None
    e = p.find(qn("a:endParaRPr"))
    if e is not None:
        e = copy.deepcopy(e)
        e.tag = qn("a:rPr")
        return e
    return None


def _fill_para(p, txt, rpr):
    for ch in list(p):
        if ch.tag in (qn("a:r"), qn("a:br"), qn("a:fld")):
            p.remove(ch)
    end = p.find(qn("a:endParaRPr"))
    parts = txt.split("\v")
    for k, part in enumerate(parts):
        if k:
            br = p.makeelement(qn("a:br"), {})
            if rpr is not None:
                br.append(copy.deepcopy(rpr))
            (end.addprevious(br) if end is not None else p.append(br))
        if part == "" and len(parts) > 1:
            continue
        r = p.makeelement(qn("a:r"), {})
        if rpr is not None:
            r.append(copy.deepcopy(rpr))
        t = r.makeelement(qn("a:t"), {})
        t.text = part
        r.append(t)
        (end.addprevious(r) if end is not None else p.append(r))


def set_text(target, content):
    """文字を置き換える。content は文字列（改行で段落）か、["文", (レベル, "文"), …]。
    段落の書式（行頭記号・揃え・レベル）と、各段落の最初の文字の書式を残す。段落が増えるときは、同じレベルの段落（無ければ最後の段落）を写す。
    1段落の中の一部だけ太字…のような混ざった書式は1つになる。部分だけ変えるなら replace_text を使う"""
    body = _txBody(target)
    items = content.split("\n") if isinstance(content, str) else list(content)
    items = [(None, x) if isinstance(x, str) else (x[0], x[1]) for x in items]
    old = body.findall(qn("a:p"))
    if not old:
        old = [body.makeelement(qn("a:p"), {})]
        body.append(old[0])

    def lvl(p):
        ppr = p.find(qn("a:pPr"))
        return int(ppr.get("lvl", "0")) if ppr is not None else 0
    protos = [(copy.deepcopy(p), _first_rpr(p)) for p in old]
    for p in old:
        body.remove(p)
    for k, (lv, txt) in enumerate(items):
        if k < len(protos) and (lv is None or lvl(protos[k][0]) == lv):
            src, rpr = protos[k]
        else:
            same = [pr for pr in protos if lv is not None and lvl(pr[0]) == lv]
            src, rpr = (same[-1] if same else protos[min(k, len(protos) - 1)])
        p = copy.deepcopy(src)
        if lv is not None:
            ppr = p.find(qn("a:pPr"))
            if ppr is None:
                ppr = p.makeelement(qn("a:pPr"), {})
                p.insert(0, ppr)
            if lv:
                ppr.set("lvl", str(lv))
            elif "lvl" in ppr.attrib:
                del ppr.attrib["lvl"]
        _fill_para(p, txt, rpr)
        body.append(p)
    return target


def _paras(target):
    """prs / slide / shape / cell / text_frame → a:p のリスト（表・グループの中も）"""
    if hasattr(target, "slides"):
        return [p for s in target.slides for p in _paras(s)]
    if hasattr(target, "shapes") and not hasattr(target, "shape_type"):
        return [p for shp in target.shapes for p in _paras(shp)]
    if getattr(target, "shape_type", None) == MSO_SHAPE_TYPE.GROUP:
        return [p for shp in target.shapes for p in _paras(shp)]
    if getattr(target, "has_table", False) and target.has_table:
        return [p for r in target.table.rows for c in r.cells for p in c.text_frame._txBody.findall(qn("a:p"))]
    if getattr(target, "has_chart", False) and target.has_chart:
        return []
    try:
        return _txBody(target).findall(qn("a:p"))
    except Exception:
        return []


def replace_text(target, old, new, notes=False, charts=False):
    """部分置換。書式の切れ目（run）をまたいでも、一致の始まりの run の書式で置き、ほかの run の書式は残す。置き換えた数を返す"""
    if not old:
        return 0
    paras = _paras(target)
    if notes and hasattr(target, "slides"):
        for s in target.slides:
            if s.has_notes_slide:
                paras += s.notes_slide.notes_text_frame._txBody.findall(qn("a:p"))
    if charts:   # グラフの中の手で書いた文字（タイトル・固定のデータラベル）も
        C = "http://schemas.openxmlformats.org/drawingml/2006/chart"
        sls = list(target.slides) if hasattr(target, "slides") else ([target] if hasattr(target, "shapes") and not hasattr(target, "shape_type") else [])
        shs = [x for sl in sls for x in iter_shapes(sl.shapes)] or [target]
        for x in shs:
            if getattr(x, "has_chart", False) and x.has_chart:
                for rich in x.chart._chartSpace.iter("{%s}rich" % C):
                    paras += rich.findall(qn("a:p"))
    n = 0
    for p in paras:
        runs = [r.find(qn("a:t")) for r in p.findall(qn("a:r"))]
        runs = [t for t in runs if t is not None]
        full = "".join(t.text or "" for t in runs)
        if old not in full:
            continue
        starts = [m.start() for m in re.finditer(re.escape(old), full)]
        for st in reversed(starts):
            en = st + len(old)
            pos = 0
            first = True
            for t in runs:
                s0, s1 = pos, pos + len(t.text or "")
                pos = s1
                if s1 <= st or s0 >= en:
                    continue
                txt = t.text or ""
                a, b = max(st, s0) - s0, min(en, s1) - s0
                t.text = txt[:a] + (new if first else "") + txt[b:]
                first = False
            n += 1
    return n


# ============================================================ relations (copy)
_DEEP = ("/chart", "/diagramData", "/diagramDrawing", "/package", "/oleObject")


def _partname_tpl(pn):
    return re.sub(r"\d+(\.\w+)$", r"%d\1", str(pn))


def _deep_copy_part(part, package):
    """グラフ・SmartArt のデータなど、枚ごとに別物でなければならない部品を、関係ごと複製する"""
    from pptx.opc.package import Part, XmlPart
    pn = package.next_partname(_partname_tpl(part.partname))
    cls = type(part)
    blob = part.blob
    try:
        new = cls.load(pn, part.content_type, package, blob)
    except Exception:
        new = Part.load(pn, part.content_type, package, blob)
    mp = {}
    for rId, rel in list(part.rels.items()):
        if rel.is_external:
            mp[rId] = new.relate_to(rel.target_ref, rel.reltype, is_external=True)
        elif any(rel.reltype.endswith(d) for d in _DEEP):
            mp[rId] = new.relate_to(_deep_copy_part(rel.target_part, package), rel.reltype)
        else:
            mp[rId] = new.relate_to(rel.target_part, rel.reltype)
    if mp and hasattr(new, "_element"):
        _remap(new._element, mp)
    elif mp and any(k != v for k, v in mp.items()):
        # XML でない部品で rId が変わった（まず起きない）
        pass
    return new


def _remap(el, mp):
    for e in el.iter():
        for k, v in list(e.attrib.items()):
            if k.startswith("{%s}" % R_NS) and v in mp:
                e.set(k, mp[v])


def _copy_rels_for(el, src_part, dst_part, package):
    """el の中の r:* が指す関係を dst_part に作り、el の rId を書き換える"""
    need = {v for e in el.iter() for k, v in e.attrib.items() if k.startswith("{%s}" % R_NS)}
    mp = {}
    for rId in need:
        if rId not in src_part.rels:
            continue
        rel = src_part.rels[rId]
        if src_part is dst_part and not any(rel.reltype.endswith(d) for d in _DEEP):
            mp[rId] = rId
        elif rel.is_external:
            mp[rId] = dst_part.relate_to(rel.target_ref, rel.reltype, is_external=True)
        elif any(rel.reltype.endswith(d) for d in _DEEP):
            mp[rId] = dst_part.relate_to(_deep_copy_part(rel.target_part, package), rel.reltype)
        else:
            mp[rId] = dst_part.relate_to(rel.target_part, rel.reltype)
    _remap(el, mp)


def _next_shape_id(sl):
    ids = [int(e.get("id")) for e in sl._element.iter(qn("p:cNvPr")) if (e.get("id") or "").isdigit()]
    return max(ids + [1]) + 1


# ============================================================ slides
def _sections(prs):
    return list(prs.part._element.iter("{%s}sldIdLst" % P14))


def duplicate_slide(prs, no, to=None, keep_stickers=False):
    """no 枚目（番号か控えたスライド）を複製し、to 枚目に置く（省略時はすぐ後ろ）。同じセクションに入れる。ノートも写す。
    @doggies・@you のステッカーは写さない（keep_stickers=True で写す）"""
    no = _no(prs, no)
    src = slide(prs, no)
    new = prs.slides.add_slide(src.slide_layout)
    el = new._element
    # python-pptx は cSld・spTree の要素を覚えているので、要素は入れ替えず中身だけを入れ替える
    csld, src_csld = el.find(qn("p:cSld")), src._element.find(qn("p:cSld"))
    for ch in list(csld):
        csld.remove(ch)
    for k, v in src_csld.attrib.items():
        csld.set(k, v)
    for ch in src_csld:
        c2 = copy.deepcopy(ch)
        csld.append(c2)
    for ch in list(el):
        if ch is not csld:
            el.remove(ch)
    for ch in src._element:
        if ch.tag != qn("p:cSld"):
            el.append(copy.deepcopy(ch))
    for k, v in src._element.attrib.items():
        el.set(k, v)
    _copy_rels_for(el, src.part, new.part, prs.part.package)
    for attr in ("shapes", "placeholders"):          # 覚えている spTree を新しいものに差し替える
        new.__dict__.pop(attr, None)
    if not keep_stickers:
        for x in [x for x in iter_shapes(new.shapes) if _is_sticker(x)]:
            x._element.getparent().remove(x._element)
    if src.has_notes_slide:
        t = src.notes_slide.notes_text_frame
        if t is not None and t.text:
            set_text(new.notes_slide.notes_text_frame, t.text)
    # セクション：元の枚と同じセクションの、元の枚の直後に入れる
    for lst in _sections(prs):
        for e in list(lst):
            if int(e.get("id")) == src.slide_id:
                ne = copy.deepcopy(e)
                ne.set("id", str(new.slide_id))
                e.addnext(ne)
    to = to or no + 1
    move_slide(prs, len(prs.slides), to)
    return slide(prs, to)


def delete_slide(prs, no):
    """no は番号か、先に控えたスライド（番号のずれを気にしなくてよい）"""
    no = _no(prs, no)
    s = slide(prs, no)
    sid = s.slide_id
    lst = prs.slides._sldIdLst
    e = list(lst)[no - 1]
    rid = e.get(qn("r:id"))
    lst.remove(e)
    for sec in _sections(prs):
        for x in list(sec):
            if int(x.get("id")) == sid:
                sec.remove(x)
    for cs in prs.part._element.iter(qn("p:custShow")):
        for x in list(cs.iter(qn("p:sld"))):
            if x.get(qn("r:id")) == rid:
                x.getparent().remove(x)
    prs.part.drop_rel(rid)


def move_slide(prs, no, to):
    """no は番号か控えたスライド。to は移した後の番号（控えたスライドを渡すと、その枚のすぐ後ろ）"""
    no = _no(prs, no)
    if not isinstance(to, int):
        t = slide_no(prs, to)
        to = t + 1 if t < no else t
    lst = prs.slides._sldIdLst
    items = list(lst)
    if not (1 <= no <= len(items) and 1 <= to <= len(items)):
        raise SystemExit(f"[ERROR] 移動先が範囲外（{no} → {to}、全{len(items)}枚）")
    e = items[no - 1]
    lst.remove(e)
    lst.insert(to - 1, e)
    # セクションをまたいだ移動は、移動先の前の枚のセクションに入れ直す
    secs = _sections(prs)
    if secs and to > 1:
        sid = int(e.get("id"))
        prev = int(list(lst)[to - 2].get("id"))
        moved = None
        for sec in secs:
            for x in list(sec):
                if int(x.get("id")) == sid:
                    sec.remove(x); moved = x
        for sec in (secs if moved is not None else []):
            for x in list(sec):
                if int(x.get("id")) == prev:
                    x.addnext(moved)
                    break


def set_hidden(prs, no, hidden=True):
    s = slide(prs, no)
    if hidden:
        s._element.set("show", "0")
    elif "show" in s._element.attrib:
        del s._element.attrib["show"]


def notes(prs, no, text=None):
    """ノートを読む（text を渡すと書き換える）"""
    s = slide(prs, no)
    if text is None:
        return s.notes_slide.notes_text_frame.text if s.has_notes_slide else ""
    set_text(s.notes_slide.notes_text_frame, text)


# ============================================================ shapes
def _xfrm(el):
    for path in ("p:spPr/a:xfrm", "p:grpSpPr/a:xfrm", "p:xfrm"):
        x = el.find(qn(path.split("/")[0]))
        if x is not None and "/" in path:
            x = x.find(qn(path.split("/")[1]))
        if x is not None:
            return x
    return None


def _xywh(x):
    o, e = x.find(qn("a:off")), x.find(qn("a:ext"))
    return int(o.get("x")), int(o.get("y")), int(e.get("cx")), int(e.get("cy"))


def _groups(el):
    """el を含むグループ（内側から外側へ）"""
    out, p = [], el.getparent()
    while p is not None and p.tag == qn("p:grpSp"):
        out.append(p); p = p.getparent()
    return out


def _g_map(g):
    """グループの子の座標 → 親の座標 の (ox, oy, sx, sy, chx, chy)"""
    x = _xfrm(g)
    ox, oy, ex, ey = _xywh(x)
    co, ce = x.find(qn("a:chOff")), x.find(qn("a:chExt"))
    chx, chy = int(co.get("x")), int(co.get("y"))
    cex, cey = int(ce.get("cx")) or 1, int(ce.get("cy")) or 1
    return ox, oy, ex / cex, ey / cey, chx, chy


def _abs_box(el):
    """図形の位置・大きさをスライドの座標（EMU）で"""
    x, y, w, h = _xywh(_xfrm(el))
    for g in _groups(el):
        ox, oy, sx, sy, chx, chy = _g_map(g)
        x, y, w, h = ox + (x - chx) * sx, oy + (y - chy) * sy, w * sx, h * sy
    return x, y, w, h


def _set_abs_pos(el, ax, ay):
    """スライドの座標（EMU）で置く（グループの中なら子の座標に直す）"""
    gs = _groups(el)
    x, y = ax, ay
    for g in reversed(gs):          # 外側から内側へ逆変換
        ox, oy, sx, sy, chx, chy = _g_map(g)
        x, y = chx + (x - ox) / sx, chy + (y - oy) / sy
    off = _xfrm(el).find(qn("a:off"))
    off.set("x", str(int(round(x)))); off.set("y", str(int(round(y))))


def _fit_groups(el):
    """子がはみ出したグループの枠を、縮尺を変えずに広げる（内側から順に）"""
    for g in _groups(el):
        x = _xfrm(g)
        ox, oy, sx, sy, chx, chy = _g_map(g)
        ce = x.find(qn("a:chExt"))
        kids = [_xfrm(c) for c in g if c.tag in (qn("p:sp"), qn("p:pic"), qn("p:grpSp"), qn("p:graphicFrame"), qn("p:cxnSp"))]
        bx = [_xywh(k) for k in kids if k is not None]
        if not bx:
            continue
        l, t = min(b[0] for b in bx), min(b[1] for b in bx)
        r, b_ = max(b[0] + b[2] for b in bx), max(b[1] + b[3] for b in bx)
        l, t = min(l, chx), min(t, chy)
        r, b_ = max(r, chx + int(ce.get("cx"))), max(b_, chy + int(ce.get("cy")))
        nox, noy = ox + (l - chx) * sx, oy + (t - chy) * sy
        x.find(qn("a:chOff")).set("x", str(int(l))); x.find(qn("a:chOff")).set("y", str(int(t)))
        ce.set("cx", str(int(r - l))); ce.set("cy", str(int(b_ - t)))
        x.find(qn("a:off")).set("x", str(int(round(nox)))); x.find(qn("a:off")).set("y", str(int(round(noy))))
        x.find(qn("a:ext")).set("cx", str(int(round((r - l) * sx)))); x.find(qn("a:ext")).set("cy", str(int(round((b_ - t) * sy))))


def clone_shape(shp, slide=None, dx=0.0, dy=0.0, x=None, y=None):
    """同じ書式の図形をもう1つ作る。グループ・画像・グラフも可。dx・dy・x・y はスライドの座標（インチ）。
    同じ枚：元の図形のすぐ上の重なり順に置く。元がグループの中なら同じグループに入れ、グループの枠を広げる。
    別の枚（slide=…）：その枚のいちばん上に、元と同じ見た目の大きさで置く"""
    src_slide = shp.part.slide if hasattr(shp.part, "slide") else None
    dst = slide or src_slide
    sx_, sy_, sw_, sh_ = _abs_box(shp._element)
    el = copy.deepcopy(shp._element)
    same = dst is src_slide or (src_slide is not None and dst.part is src_slide.part)
    if same:
        shp._element.addnext(el)
    else:
        dst.shapes._spTree.append(el)
        xf = _xfrm(el)
        if xf is not None and _groups(shp._element):
            xf.find(qn("a:ext")).set("cx", str(int(sw_))); xf.find(qn("a:ext")).set("cy", str(int(sh_)))
    nid = _next_shape_id(dst)
    for c in el.iter(qn("p:cNvPr")):
        c.set("id", str(nid)); nid += 1
    _copy_rels_for(el, shp.part, dst.part, dst.part.package)
    ax = x * EMU if x is not None else sx_ + dx * EMU
    ay = y * EMU if y is not None else sy_ + dy * EMU
    if _xfrm(el) is not None:
        _set_abs_pos(el, ax, ay)
        _fit_groups(el)
    new = [s for s in iter_shapes(dst.shapes) if s._element is el][0]
    return new


def delete_shape(shp):
    shp._element.getparent().remove(shp._element)


def move_shape(shp, x=None, y=None, w=None, h=None):
    for attr, v in (("left", x), ("top", y), ("width", w), ("height", h)):
        if v is not None:
            setattr(shp, attr, Emu(int(v * EMU)))


# ============================================================ tables
def _tbl(shp):
    if not (getattr(shp, "has_table", False) and shp.has_table):
        raise SystemExit(f"[ERROR] {shp.name} は表ではない")
    return shp.table._tbl


def table_cell(shp, r, c, text):
    """r・c は0から。書式は残す"""
    set_text(shp.table.cell(r, c), text)


def _merged(tr):
    return any(tc.get("rowSpan") or tc.get("vMerge") for tc in tr.findall(qn("a:tc")))


def table_add_row(shp, copy_from=-1, at=None, texts=None):
    """copy_from 行目（0から。-1＝最後）の書式で行を足し、at 行目に置く（省略時は末尾）"""
    tbl = _tbl(shp)
    trs = tbl.findall(qn("a:tr"))
    src = trs[copy_from]
    if _merged(src):
        raise SystemExit("[ERROR] 写す行に縦の結合がある。結合の無い行を copy_from に指定する")
    tr = copy.deepcopy(src)
    if at is None or at >= len(trs):
        trs[-1].addnext(tr)
    else:
        trs[at].addprevious(tr)
    shp.height = Emu(shp.height + int(tr.get("h", "0")))
    from pptx.table import _Cell
    cells = [_Cell(tc, shp.table) for tc in tr.findall(qn("a:tc"))]
    for k, c in enumerate(cells):
        set_text(c, texts[k] if texts and k < len(texts) else "")
    return tr


def table_del_row(shp, r):
    tbl = _tbl(shp)
    tr = tbl.findall(qn("a:tr"))[r]
    if _merged(tr):
        raise SystemExit("[ERROR] この行には縦の結合がある。人に確認してから直す")
    shp.height = Emu(max(0, shp.height - int(tr.get("h", "0"))))
    tbl.remove(tr)


def table_add_col(shp, copy_from=-1, at=None, texts=None):
    tbl = _tbl(shp)
    grid = tbl.find(qn("a:tblGrid"))
    gcs = grid.findall(qn("a:gridCol"))
    g = copy.deepcopy(gcs[copy_from])
    (gcs[-1].addnext(g) if at is None or at >= len(gcs) else gcs[at].addprevious(g))
    from pptx.table import _Cell
    for k, tr in enumerate(tbl.findall(qn("a:tr"))):
        tcs = tr.findall(qn("a:tc"))
        tc = copy.deepcopy(tcs[copy_from])
        for a in ("gridSpan", "hMerge"):
            tc.attrib.pop(a, None)
        (tcs[-1].addnext(tc) if at is None or at >= len(tcs) else tcs[at].addprevious(tc))
        set_text(_Cell(tc, shp.table), texts[k] if texts and k < len(texts) else "")
    shp.width = Emu(shp.width + int(g.get("w", "0")))


def table_del_col(shp, c):
    tbl = _tbl(shp)
    for tr in tbl.findall(qn("a:tr")):
        tc = tr.findall(qn("a:tc"))[c]
        if tc.get("gridSpan") or tc.get("hMerge"):
            raise SystemExit("[ERROR] この列には横の結合がある。人に確認してから直す")
    g = tbl.find(qn("a:tblGrid")).findall(qn("a:gridCol"))[c]
    shp.width = Emu(max(0, shp.width - int(g.get("w", "0"))))
    g.getparent().remove(g)
    for tr in tbl.findall(qn("a:tr")):
        tc = tr.findall(qn("a:tc"))[c]
        tr.remove(tc)


# ============================================================ charts
def chart_data(shp):
    ch = shp.chart
    plot = ch.plots[0]
    cats = list(plot.categories)
    ser = {}
    for p in ch.plots:
        for s in p.series:
            ser[s.name] = list(s.values)
    return cats, ser


def chart_update(shp, categories=None, series=None, number_format=None):
    """グラフのデータを差し替える（系列の色・ラベルなどの書式は、同じ順番の系列に引き継がれる）。
    categories / series を省略した側は今の値のまま。散布図・バブルは対象外"""
    from pptx.chart.data import CategoryChartData
    ch = shp.chart
    if any(k in str(ch.chart_type) for k in ("XY", "BUBBLE")):
        raise SystemExit("[ERROR] 散布図・バブルは chart_update の対象外（XyChartData で直接 replace_data する）")
    cats0, ser0 = chart_data(shp)
    cats = categories if categories is not None else cats0
    ser = series if series is not None else ser0
    for k, v in ser.items():
        if len(v) != len(cats):
            raise SystemExit(f"[ERROR] 系列『{k}』の値が{len(v)}個、項目は{len(cats)}個。数をそろえる")
    cd = CategoryChartData(number_format=number_format) if number_format else CategoryChartData()
    cd.categories = cats
    for k, v in ser.items():
        cd.add_series(k, v)
    ch.replace_data(cd)
    fixed = chart_labels(shp)
    if fixed:
        print(f"[WARN] {shp.name}：グラフに手で書いた文字（値と連動しない）が{len(fixed)}個ある："
              + "、".join(f"『{t}』" for _, t in fixed[:8])
              + " → 値を変えたら pe.chart_set_label(shp, 旧, 新) で直す（ウォーターフォールの増減・合計のラベルに多い）")
    return fixed


def _chart_el(shp):
    return shp.chart.part._element if hasattr(shp.chart, "part") else shp.chart._chartSpace


def chart_labels(shp):
    """グラフの中の、手で書いた文字（データラベルの固定文字・グラフタイトル・軸タイトル）。[(種類, 文字)]。値を変えても連動しない"""
    el = shp.chart._chartSpace
    C = "http://schemas.openxmlformats.org/drawingml/2006/chart"
    out = []
    for tx in el.iter("{%s}tx" % C):
        rich = tx.find("{%s}rich" % C)
        if rich is None:
            continue
        kind = tx.getparent().tag.split("}")[-1]
        t = "".join(x.text or "" for x in rich.iter(qn("a:t")))
        if t.strip():
            out.append(({"dLbl": "データラベル", "title": "タイトル"}.get(kind, kind), t))
    return out


def chart_set_label(shp, old, new):
    """グラフの中の手で書いた文字を置き換える（完全一致の文字だけ。置き換えた数を返す）"""
    el = shp.chart._chartSpace
    C = "http://schemas.openxmlformats.org/drawingml/2006/chart"
    n = 0
    for rich in el.iter("{%s}rich" % C):
        ts = list(rich.iter(qn("a:t")))
        if "".join(x.text or "" for x in ts) == old and ts:
            ts[0].text = new
            for x in ts[1:]:
                x.text = ""
            n += 1
    if not n:
        print(f"[WARN] グラフの中に『{old}』という文字が無い（pe.chart_labels(shp) で一覧）")
    return n


# ============================================================ pictures
def replace_picture(shp, path, fit="contain"):
    """画像を差し替える。fit：contain＝今の枠に収まるよう縮め中央に置く／cover＝枠いっぱいにして、はみ出しをトリミング／stretch＝枠に合わせて伸ばす"""
    if shp.shape_type != MSO_SHAPE_TYPE.PICTURE:
        raise SystemExit(f"[ERROR] {shp.name} は画像ではない")
    img_part, rId = shp.part.get_or_add_image_part(path)
    blip_fill = shp._element.find(qn("p:blipFill"))
    blip_fill.find(qn("a:blip")).set(qn("r:embed"), rId)
    src = blip_fill.find(qn("a:srcRect"))
    if src is not None:
        blip_fill.remove(src)
    pw, ph = img_part.image.size
    x, y, w, h = shp.left, shp.top, shp.width, shp.height
    ra, rb = pw / ph, w / h
    if fit == "contain":
        if ra > rb:
            nh = int(w / ra); shp.top = Emu(y + (h - nh) // 2); shp.height = Emu(nh)
        else:
            nw = int(h * ra); shp.left = Emu(x + (w - nw) // 2); shp.width = Emu(nw)
    elif fit == "cover":
        sr = blip_fill.makeelement(qn("a:srcRect"), {})
        if ra > rb:
            cut = int((1 - rb / ra) / 2 * 100000); sr.set("l", str(cut)); sr.set("r", str(cut))
        else:
            cut = int((1 - ra / rb) / 2 * 100000); sr.set("t", str(cut)); sr.set("b", str(cut))
        blip_fill.find(qn("a:blip")).addnext(sr)
    return shp


# ============================================================ new shapes (theme-following)
_THEME = {"accent1": MSO_THEME_COLOR.ACCENT_1, "accent2": MSO_THEME_COLOR.ACCENT_2, "accent3": MSO_THEME_COLOR.ACCENT_3,
          "accent4": MSO_THEME_COLOR.ACCENT_4, "accent5": MSO_THEME_COLOR.ACCENT_5, "accent6": MSO_THEME_COLOR.ACCENT_6,
          "dk1": MSO_THEME_COLOR.DARK_1, "lt1": MSO_THEME_COLOR.LIGHT_1, "dk2": MSO_THEME_COLOR.DARK_2, "lt2": MSO_THEME_COLOR.LIGHT_2,
          "tx1": MSO_THEME_COLOR.TEXT_1, "bg1": MSO_THEME_COLOR.BACKGROUND_1, "tx2": MSO_THEME_COLOR.TEXT_2, "bg2": MSO_THEME_COLOR.BACKGROUND_2}


def _color(colorfmt, c):
    if c in _THEME:
        colorfmt.theme_color = _THEME[c]
    elif re.fullmatch(r"#?[0-9A-Fa-f]{6}", c or ""):
        colorfmt.rgb = RGBColor.from_string(c.lstrip("#").upper())
    else:
        raise SystemExit(f"[ERROR] 色『{c}』：テーマの名前（accent1〜6・dk1・lt1・dk2・lt2・tx1・bg1）か、inspect に出た RRGGBB で指定する")


_ALIGN = {"l": 1, "c": 2, "r": 3}


def _style_text(tf, content, size, color, bold, align):
    from pptx.enum.text import PP_ALIGN
    lines = content.split("\n") if isinstance(content, str) else content
    for k, t in enumerate(lines):
        p = tf.paragraphs[0] if k == 0 else tf.add_paragraph()
        p.text = t
        p.alignment = {"l": PP_ALIGN.LEFT, "c": PP_ALIGN.CENTER, "r": PP_ALIGN.RIGHT}[align]
        for r in p.runs:
            if size: r.font.size = Pt(size)
            if bold: r.font.bold = True
            if color: _color(r.font.color, color)


def box(sl, x, y, w, h, content="", fill="accent1", color="lt1", size=None, bold=False, line=None,
        shape="rect", align="c", anchor="m", name=None):
    """新しい箱。色はテーマの名前（資料のテーマに付いて変わる）か RRGGBB。フォントはテーマのまま（指定しない）。影なし"""
    from pptx.enum.text import MSO_ANCHOR
    kind = {"rect": MSO_SHAPE.RECTANGLE, "round": MSO_SHAPE.ROUNDED_RECTANGLE, "oval": MSO_SHAPE.OVAL,
            "chevron": MSO_SHAPE.CHEVRON, "pentagon": MSO_SHAPE.PENTAGON, "arrow": MSO_SHAPE.RIGHT_ARROW,
            "folded": MSO_SHAPE.FOLDED_CORNER}[shape]
    b = sl.shapes.add_shape(kind, Emu(int(x * EMU)), Emu(int(y * EMU)), Emu(int(w * EMU)), Emu(int(h * EMU)))
    st = b._element.find(qn("p:style"))
    if st is not None:
        b._element.remove(st)
    if fill:
        b.fill.solid(); _color(b.fill.fore_color, fill)
    else:
        b.fill.background()
    if line:
        b.line.width = Pt(0.75); _color(b.line.color, line)
    else:
        b.line.fill.background()
    tf = b.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = {"t": MSO_ANCHOR.TOP, "m": MSO_ANCHOR.MIDDLE, "b": MSO_ANCHOR.BOTTOM}[anchor]
    for side in ("left", "right"):
        setattr(tf, f"margin_{side}", Emu(int(0.08 * EMU)))
    _style_text(tf, content, size, color, bold, align)
    if name:
        b.name = name
    return b


def text(sl, x, y, w, h, content, size=None, color="tx1", bold=False, align="l", name=None):
    """新しい文字（枠線・塗りなし）。フォントはテーマのまま"""
    t = sl.shapes.add_textbox(Emu(int(x * EMU)), Emu(int(y * EMU)), Emu(int(w * EMU)), Emu(int(h * EMU)))
    t.text_frame.word_wrap = True
    _style_text(t.text_frame, content, size, color, bold, align)
    if name:
        t.name = name
    return t


def question(sl, msg, near=None, w=3.0, h=0.8):
    """@you ステッカー（人への確認）。対象の図形の右上に重ねる（無ければ右上）。人が確認したら消す前提なので色は固定の水色"""
    t = msg if msg.startswith("@you") else "@you " + msg
    prs_w = sl.part.package.presentation_part.presentation.slide_width
    if near is not None:
        x = min(_in(near.left + near.width) - 0.4, prs_w / EMU - w - 0.1)
        y = max(0.05, _in(near.top) - 0.3)
    else:
        x, y = prs_w / EMU - w - 0.2, 0.15
    q = box(sl, x, y, w, h, t, fill="DDEEFF", color="1F2937", size=12, shape="folded", align="l", anchor="t", line="7FA7D9", name="CLAUDE_QUESTION")
    return q


# ============================================================ inspect
def _theme(prs):
    out = {"colors": {}, "fonts": {}}
    try:
        tpart = prs.slide_masters[0].part.part_related_by(RT.THEME)
        from lxml import etree
        el = etree.fromstring(tpart.blob)
        cs = el.find(".//{%s}clrScheme" % A_NS)
        for c in cs:
            v = c[0].get("val") or c[0].get("lastClr")
            out["colors"][c.tag.split("}")[-1]] = v
        fs = el.find(".//{%s}fontScheme" % A_NS)
        for kind in ("majorFont", "minorFont"):
            f = fs.find("{%s}%s" % (A_NS, kind))
            out["fonts"][kind] = {k: (f.find("{%s}%s" % (A_NS, k)).get("typeface") if f.find("{%s}%s" % (A_NS, k)) is not None else "")
                                  for k in ("latin", "ea")}
            jp = f.find("{%s}font[@script='Jpan']" % A_NS)
            if jp is not None and not out["fonts"][kind]["ea"]:
                out["fonts"][kind]["ea"] = jp.get("typeface")
    except Exception as e:
        out["error"] = str(e)
    return out


def _usage(prs):
    """資料が直接指定している色・フォント・文字サイズの多い順（新しく足すものはここから借りる）"""
    col, font, size, scheme = Counter(), Counter(), Counter(), Counter()
    for s in prs.slides:
        els = [s._element] + [r.target_part._element for r in s.part.rels.values()
                              if not r.is_external and r.reltype.endswith("/chart") and hasattr(r.target_part, "_element")]
        for e in (x for el in els for x in el.iter()):
            tag = e.tag.split("}")[-1]
            if tag == "srgbClr":
                col[e.get("val").upper()] += 1
            elif tag == "schemeClr":
                scheme[e.get("val")] += 1
            elif tag in ("latin", "ea") and e.get("typeface") and not e.get("typeface").startswith("+"):
                font[e.get("typeface")] += 1
            elif tag in ("rPr", "defRPr", "endParaRPr") and e.get("sz"):
                size[int(e.get("sz")) / 100] += 1
    return col, scheme, font, size


def _kind(shp):
    el = shp._element
    if shp.is_placeholder:
        try:
            k = "ph:" + str(shp.placeholder_format.type).split(".")[-1].split(" ")[0].lower()
        except Exception:
            k = "ph"
    else:
        k = {MSO_SHAPE_TYPE.PICTURE: "picture", MSO_SHAPE_TYPE.GROUP: "group", MSO_SHAPE_TYPE.TEXT_BOX: "text",
             MSO_SHAPE_TYPE.LINE: "line", MSO_SHAPE_TYPE.TABLE: "table", MSO_SHAPE_TYPE.CHART: "chart",
             MSO_SHAPE_TYPE.EMBEDDED_OLE_OBJECT: "ole", MSO_SHAPE_TYPE.MEDIA: "media",
             MSO_SHAPE_TYPE.FREEFORM: "freeform"}.get(shp.shape_type, "shape")
    if getattr(shp, "has_chart", False) and shp.has_chart:
        k = "chart"
    elif getattr(shp, "has_table", False) and shp.has_table:
        k = "table"
    elif el.tag == qn("p:graphicFrame") and DGM_URI in (el.find(".//" + qn("a:graphicData")).get("uri") or ""):
        k = "smartart"
    elif el.tag == qn("p:cxnSp"):
        k = "connector"
    return k


def _para_desc(p):
    lv = p.level
    sizes = sorted({r.font.size.pt for r in p.runs if r.font.size})
    b = any(r.font.bold for r in p.runs)
    fmt = ",".join([f"{s:g}pt" for s in sizes] + (["B"] if b else []))
    t = p.text.replace("\v", "⏎")
    return f"{'  ' * lv}{'L%d ' % lv if lv else ''}{t[:200]}{'…' if len(t) > 200 else ''}" + (f"  [{fmt}]" if fmt else "")


def _shape_info(shp):
    k = _kind(shp)
    d = {"id": shp.shape_id, "name": shp.name, "kind": k,
         "box": [_in(shp.left), _in(shp.top), _in(shp.width), _in(shp.height)]}
    if getattr(shp, "has_text_frame", False) and shp.has_text_frame and shp.text_frame.text.strip():
        d["paras"] = [_para_desc(p) for p in shp.text_frame.paragraphs]
    if k == "table":
        d["table"] = [[c.text.replace("\n", " / ") for c in r.cells] for r in shp.table.rows]
    if k == "chart":
        try:
            cats, ser = chart_data(shp)
            ch = shp.chart
            d["chart"] = {"type": str(ch.chart_type).split(".")[-1].split(" ")[0],
                          "title": ch.chart_title.text_frame.text if ch.has_title and ch.chart_title.has_text_frame else "",
                          "categories": [str(c) for c in cats], "series": ser}
        except Exception as e:
            d["chart"] = {"error": str(e)}
    if k == "picture":
        try:
            d["image"] = {"file": os.path.basename(str(shp.image.filename or "")), "px": list(shp.image.size)}
        except Exception:
            pass
    if k == "group":
        d["children"] = [_shape_info(c) for c in shp.shapes]
    return d


def inspect(path, slides=None):
    prs = load(path)
    th = _theme(prs)
    col, scheme, font, size = _usage(prs)
    head = {"file": os.path.basename(path), "slides": len(prs.slides),
            "size_in": [_in(prs.slide_width), _in(prs.slide_height)], "theme": th,
            "used_rgb": col.most_common(12), "used_theme_colors": scheme.most_common(8),
            "used_fonts": font.most_common(6), "used_sizes": size.most_common(8),
            "layouts": sorted({s.slide_layout.name for s in prs.slides}),
            "masters": len(prs.slide_masters)}
    secs = []
    for sec in prs.part._element.iter("{%s}section" % P14):
        ids = [int(x.get("id")) for x in sec.iter("{%s}sldId" % P14)]
        nos = [i for i, s in enumerate(prs.slides, 1) if s.slide_id in ids]
        secs.append({"name": sec.get("name"), "slides": nos})
    head["sections"] = secs
    out = []
    for i, s in enumerate(prs.slides, 1):
        if slides and i not in slides:
            continue
        sd = {"no": i, "slide_id": s.slide_id, "layout": s.slide_layout.name, "hidden": s._element.get("show") == "0",
              "shapes": [_shape_info(x) for x in s.shapes]}
        n = notes(prs, i)
        if n:
            sd["notes"] = n[:300]
        out.append(sd)
    return head, out


def _print_shape(d, ind=""):
    x, y, w, h = d["box"]
    print(f"{ind}[id {d['id']}] {d['kind']}『{d['name']}』 ({x},{y},{w},{h})")
    for p in d.get("paras", []):
        print(f"{ind}    {p}")
    if "table" in d:
        t = d["table"]
        print(f"{ind}    表 {len(t)}行×{len(t[0]) if t else 0}列")
        for r in t[:30]:
            print(f"{ind}    | " + " | ".join(c[:24] for c in r) + " |")
        if len(t) > 30:
            print(f"{ind}    …（ほか{len(t) - 30}行）")
    if "chart" in d:
        c = d["chart"]
        if "error" in c:
            print(f"{ind}    グラフ（読めない：{c['error']}）")
        else:
            print(f"{ind}    グラフ {c['type']} 題『{c['title']}』 項目={c['categories']}")
            for k, v in c["series"].items():
                print(f"{ind}      系列『{k}』= {v}")
    if "image" in d:
        print(f"{ind}    画像 {d['image']}")
    if d["kind"] == "smartart":
        print(f"{ind}    SmartArt：文字はデータの部品にあり、このツールでは直せない（07 の外。人に相談する）")
    if d["kind"] in ("ole", "media"):
        print(f"{ind}    埋め込み（{d['kind']}）：中身は直せない。位置・大きさだけ動かせる")
    for c in d.get("children", []):
        _print_shape(c, ind + "    ")


def cmd_inspect(path, slides=None, as_json=False, brief=False):
    head, out = inspect(path, slides)
    if brief:
        print(f"# {head['file']}  全{head['slides']}枚（1枚1行。中身は --slides 3,5 で見る）")
        print("| No | レイアウト | タイトル | 中身 |")
        print("|---|---|---|---|")
        for sd in out:
            kinds = Counter()
            def walk(ds):
                for d in ds:
                    kinds[d["kind"].split(":")[0]] += 1
                    walk(d.get("children", []))
            walk(sd["shapes"])
            title = next((p for d in sd["shapes"] if d["kind"] in ("ph:title", "ph:center_title") for p in d.get("paras", [])[:1]), "")
            title = re.sub(r"\s+\[[^\]]*\]$", "", title).strip()
            title = re.sub(r"[\n\v⏎]+", " ", title)
            print(f"| {sd['no']}{'（非表示）' if sd['hidden'] else ''} | {sd['layout']} | {title[:40]} | "
                  + "・".join(f"{k}{v}" for k, v in kinds.most_common() if k != "ph") + " |")
        return
    if as_json:
        print(json.dumps({"deck": head, "slides": out}, ensure_ascii=False, indent=1, default=str))
        return
    th = head["theme"]
    print(f"# {head['file']}  全{head['slides']}枚  {head['size_in'][0]}×{head['size_in'][1]}in  マスター{head['masters']}つ")
    print("## 資料の書式（新しく足す図形・文字はここから借りる）")
    print("- テーマの色：" + "  ".join(f"{k}={v}" for k, v in th.get("colors", {}).items()))
    f = th.get("fonts", {})
    print(f"- テーマのフォント：見出し {f.get('majorFont', {})}／本文 {f.get('minorFont', {})}")
    print("- よく使われている色（直接指定）：" + ("  ".join(f"{c}×{n}" for c, n in head["used_rgb"]) or "なし（テーマの色だけ）"))
    print("- よく使われているテーマの色：" + "  ".join(f"{c}×{n}" for c, n in head["used_theme_colors"]))
    print("- 直接指定のフォント：" + ("  ".join(f"{c}×{n}" for c, n in head["used_fonts"]) or "なし（テーマのフォントだけ）"))
    print("- 文字サイズ（多い順）：" + "  ".join(f"{c:g}pt×{n}" for c, n in head["used_sizes"]))
    print("- レイアウト：" + "、".join(head["layouts"]))
    if head["sections"]:
        print("- セクション：" + "、".join(f"{s['name']}（{s['slides'][0] if s['slides'] else '-'}〜{s['slides'][-1] if s['slides'] else '-'}）" for s in head["sections"]))
    for sd in out:
        print(f"\n## スライド{sd['no']}（レイアウト：{sd['layout']}{'｜非表示' if sd['hidden'] else ''}）")
        for d in sd["shapes"]:
            _print_shape(d)
        if sd.get("notes"):
            print("  ノート：" + sd["notes"].replace("\n", " / "))


# ============================================================ lint (external)
def _shape_texts(prs):
    """{(slide_id, shape_id): text}"""
    m = {}
    for s in prs.slides:
        for shp in iter_shapes(s.shapes):
            m[(s.slide_id, shp.shape_id)] = _sig(shp)
    return m


def _sig(shp):
    """変わったかどうかを見るための中身（文字・表・グラフの値）"""
    t = _text(shp)
    if getattr(shp, "has_chart", False) and shp.has_chart:
        try:
            t += repr(chart_data(shp))
        except Exception:
            pass
    return t


def _est_lines(shp):
    """文字があふれていないかの概算（はっきり当てはまる大きさのときだけ判定。自動縮小の枠は見ない）"""
    tf = shp.text_frame
    bp = tf._txBody.find(qn("a:bodyPr"))
    if bp is not None and (bp.find(qn("a:normAutofit")) is not None or bp.find(qn("a:spAutoFit")) is not None):
        return None
    if bp is not None and bp.get("wrap") == "none":
        return None
    w = _in(shp.width) - 0.2
    h = _in(shp.height) - 0.1
    if w <= 0.2 or h <= 0.1:
        return None
    need = 0
    for p in tf.paragraphs:
        sz = max([r.font.size.pt for r in p.runs if r.font.size] or [0])
        if not sz:
            return None              # 大きさがテンプレート任せの段落があれば判定しない
        cpl = max(1, w * 72 / sz)
        for ln in (p.text.split("\v") or [""]):
            units = sum(1 if ord(c) > 0x2E80 else 0.55 for c in ln)
            need += max(1, -(-units // cpl)) * sz * 1.25 / 72
    return need, h


def _slide_xml(s):
    """スライドとグラフの XML（ステッカーを除く）"""
    from lxml import etree
    el = copy.deepcopy(s._element)
    stick = {x.shape_id for x in iter_shapes(s.shapes) if _is_sticker(x)}
    for c in list(el.iter(qn("p:cNvPr"))):
        if c.get("id") and int(c.get("id")) in stick:
            sp = c.getparent().getparent()
            if sp.getparent() is not None:
                sp.getparent().remove(sp)
    x = etree.tostring(el, encoding="unicode")
    for rel in s.part.rels.values():
        if not rel.is_external and rel.reltype.endswith("/chart") and hasattr(rel.target_part, "_element"):
            x += etree.tostring(rel.target_part._element, encoding="unicode")
    return x


def cmd_lint(path, before=None):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import deck_tools as dt
    prs = load(path)
    sw, sh = prs.slide_width, prs.slide_height
    old = load(before) if before else None
    old_txt = _shape_texts(old) if old else {}
    old_col, _, old_font, old_size = _usage(old) if old else (Counter(), None, Counter(), Counter())
    old_ids = {s.slide_id for s in old.slides} if old else set()
    issues = []
    changed_text, kept_text = [], []
    for i, s in enumerate(prs.slides, 1):
        def add(lv, t): issues.append((i, lv, t))
        new_slide = old is not None and s.slide_id not in old_ids
        data_changed = set()
        for shp in iter_shapes(s.shapes):
            key = (s.slide_id, shp.shape_id)
            t = _text(shp)
            changed = old is None or key not in old_txt or old_txt[key] != _sig(shp)
            if changed and old is not None and _kind(shp) in ("chart", "table"):
                data_changed.add(_kind(shp))
            if shp.name == "CLAUDE_NOTE" or t.strip().startswith(("@doggies", "@claude")):
                add("WARN", f"@doggies ステッカーが残っている：{t[:30]}"); continue
            if t.strip().startswith("@you") or shp.name == "CLAUDE_QUESTION":
                add("INFO", f"@you の確認が残っている：{t[:30]}"); continue
            (changed_text if changed else kept_text).append(t)
            if not changed:
                continue
            if shp.left is not None and shp.width is not None and (
                    shp.left < -Emu(9144) or shp.top < -Emu(9144) or shp.left + shp.width > sw + 9144 or shp.top + shp.height > sh + 9144):
                add("WARN", f"スライドの外にはみ出している：[id {shp.shape_id}] {shp.name}")
            if getattr(shp, "has_text_frame", False) and shp.has_text_frame and t.strip():
                est = _est_lines(shp)
                if est and est[0] > est[1] * 1.15 + 0.1:
                    add("WARN", f"文字があふれている可能性：[id {shp.shape_id}]『{t[:16]}…』必要な高さ≈{est[0]:.2f}in／枠{est[1]:.2f}in → 文を縮めるか枠を広げる（文字を小さくするのは資料のほかの枚とそろう範囲で）")
                for r in [r for p in shp.text_frame.paragraphs for r in p.runs]:
                    if r.font.size and r.font.size.pt < 9:
                        add("WARN", f"9pt未満の文字：{r.font.size.pt:g}pt『{r.text[:12]}』"); break
        if data_changed:
            ttl = next((_text(x) for x in s.placeholders if _kind(x) in ("ph:title", "ph:center_title")), "")
            nums = re.findall(r"[0-9０-９][0-9０-９,\.]*\s*(?:倍|%|％|億|万|千|社|件|年|pt)?", ttl)
            add("INFO", f"{'・'.join({'chart': 'グラフ', 'table': '表'}[k] for k in sorted(data_changed))}の値を直した → "
                + (f"タイトルの「{'」「'.join(n.strip() for n in nums[:3])}」と、まだ合っているか確かめる" if nums else "タイトル・本文の言い分と合っているか確かめる")
                + "（ほかの枚に同じ数字があれば、そちらとも。食い違いは直さず報告）")
        if old is not None:
            xml = _slide_xml(s)
            new_cols = sorted({c.upper() for c in re.findall(r'srgbClr val="([0-9A-Fa-f]{6})"', xml)} - set(old_col))
            if new_cols:
                add("WARN", f"元の資料に無かった色：{', '.join(new_cols)} → 資料のテーマの色・使われている色から選ぶ（inspect の「資料の書式」）")
            new_fonts = sorted({f for f in re.findall(r'(?:latin|ea) typeface="([^"+][^"]*)"', xml)} - set(old_font))
            if new_fonts:
                add("WARN", f"元の資料に無かったフォント：{', '.join(new_fonts)} → フォントは指定せずテーマに任せるか、資料のフォントを使う")
            new_sizes = sorted({int(v) / 100 for v in re.findall(r' sz="(\d+)"', xml)} - set(old_size))
            if new_sizes:
                add("INFO", f"元の資料に無かった文字サイズ：{', '.join(f'{v:g}pt' for v in new_sizes)}（同じ役割の文字がほかの枚と同じ大きさか確かめる）")
            if new_slide:
                add("INFO", "新しく足した枚（複製・追加）")
    # 言葉：直した文字だけを見る
    ch = "\n".join(changed_text)
    kept = "\n".join(kept_text)
    hit = [w for w in dt.AI_SMELL if w in ch and w not in kept]
    if hit:
        issues.append((0, "WARN", f"直した文にAI臭ワード：{'、'.join(hit)} → 09_ai_smell_lexicon.md の言い換えで、資料の言い方に合わせる"))
    for a, b in dt.YURE_PAIRS:
        longer, shorter = (a, b) if len(a) >= len(b) else (b, a)
        for mine, theirs in ((longer, shorter), (shorter, longer)):
            mine_in = (mine in ch) if mine == longer else (mine in ch.replace(longer, ""))
            theirs_in = (theirs in kept) if theirs == longer else (theirs in kept.replace(longer, ""))
            if old is not None and mine_in and theirs_in:
                issues.append((0, "WARN", f"表記ゆれ：直した文は『{mine}』、資料のほかの所は『{theirs}』→ 資料に合わせる"))
    if old is not None and kept:
        sent = [p for p in re.split(r"\n", kept) if len(p.strip()) > 8]
        keigo = sum(1 for p in sent if dt.DESU_END.search(p.strip()))
        if sent and keigo / len(sent) > 0.5:
            plain = [p for p in ch.split("\n") if len(p.strip()) > 8 and re.search(r"(る|た|だ|ない)[。．]?$", p.strip())]
            if plain:
                issues.append((0, "INFO", f"資料は敬体（です・ます）が多いが、直した文に常体がある：『{plain[0][-14:]}』→ 資料に合わせる"))
    if old is not None:
        issues.append((0, "INFO", f"枚数：{len(old.slides)} → {len(prs.slides)}"))
    for p in _check_prs(prs):
        issues.append((0, "ERROR", p))
    issues.sort(key=lambda x: (x[0], {"ERROR": 0, "WARN": 1, "INFO": 2}[x[1]]))
    if not before:
        print("[INFO] --before 元.pptx を付けると、直した所だけを見て、元の資料に無かった色・フォントも拾う")
    if not issues:
        print("OK: 問題は見つかりませんでした")
    for i, lv, t in issues:
        print(f"[{lv}] " + (f"スライド{i}: " if i else "") + t)
    return issues


# ============================================================ compare
def cmd_compare(before, after, out_dir):
    """両方を画像にして、slide_id で対応させ、変わった枚・足した枚だけを並べる"""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import deck_tools as dt
    from PIL import Image, ImageChops, ImageDraw
    os.makedirs(out_dir, exist_ok=True)
    # ステッカー（@doggies・@you）を外した写しで比べる（ステッカーの重なりで「変わった範囲」が広がらないように）
    import tempfile
    tmp = tempfile.mkdtemp()
    def bare(path, name):
        p = load(path)
        for sl in p.slides:
            for x in [x for x in iter_shapes(sl.shapes) if _is_sticker(x)]:
                x._element.getparent().remove(x._element)
        out = os.path.join(tmp, name)
        p.save(out)
        return out
    fa = dt.cmd_render(bare(before, "before.pptx"), os.path.join(out_dir, "before"), quiet=True)
    fb = dt.cmd_render(bare(after, "after.pptx"), os.path.join(out_dir, "after"), quiet=True)
    ia = [s.slide_id for s in load(before).slides]
    ib = [s.slide_id for s in load(after).slides]
    pa = dict(zip(ia, fa))
    for f in glob.glob(os.path.join(out_dir, "cmp_*.jpg")):
        os.remove(f)
    changed, added, same = [], [], []
    for no, (sid, img) in enumerate(zip(ib, fb), 1):
        B = Image.open(img).convert("RGB")
        if sid not in pa:
            A, tag = Image.new("RGB", B.size, (245, 245, 245)), "NEW"
            added.append(no)
        else:
            A = Image.open(pa[sid]).convert("RGB")
            if A.size != B.size:
                A = A.resize(B.size)
            bb = ImageChops.difference(A, B).getbbox()
            if not bb:
                same.append(no); continue
            tag = f"was {ia.index(sid) + 1}"
            changed.append(no)
            d = ImageDraw.Draw(B)
            d.rectangle([max(0, bb[0] - 4), max(0, bb[1] - 4), bb[2] + 4, bb[3] + 4], outline=(230, 0, 0), width=3)
        W, H = B.size
        S = Image.new("RGB", (W * 2 + 60, H + 40), "white")
        S.paste(A, (20, 30)); S.paste(B, (W + 40, 30))
        d = ImageDraw.Draw(S)
        d.text((20, 10), f"BEFORE ({tag})", fill="black"); d.text((W + 40, 10), f"AFTER slide {no} (red = changed area)", fill="black")
        S.save(os.path.join(out_dir, f"cmp_{no:02d}.jpg"), quality=88)
    removed = [ia.index(sid) + 1 for sid in ia if sid not in ib]
    # 並びが変わった枚：共通の枚の元の順番のうち、最長の増加列に入らないもの（消した・足した分のずれは数えない）
    common = [(no, ia.index(sid)) for no, sid in enumerate(ib, 1) if sid in ia]
    seq = [o for _, o in common]
    import bisect
    tails, idx, prev = [], [], [-1] * len(seq)
    for k, v in enumerate(seq):
        j = bisect.bisect_left([seq[t] for t in tails], v)
        if j == len(tails): tails.append(k)
        else: tails[j] = k
        prev[k] = tails[j - 1] if j else -1
    keep, k = set(), (tails[-1] if tails else -1)
    while k >= 0:
        keep.add(k); k = prev[k]
    moved = [f"{o + 1}→{no}" for k, (no, o) in enumerate(common) if k not in keep]
    print(f"[compare] 変わった枚：{changed or 'なし'}　足した枚：{added or 'なし'}　消した枚（元の番号）：{removed or 'なし'}")
    if moved:
        print(f"[compare] 並びが変わった枚（元→今）：{', '.join(moved[:20])}")
    print("[compare] ステッカー（@doggies・@you）は外して描いている")
    print(f"[compare] 変わっていない枚：{len(same)}枚。並べた画像 → {out_dir}/cmp_NN.jpg（1枚ずつ Read して、頼まれていない所が変わっていないかを見る）")
    return changed, added, removed


def cmd_clear_notes(path, out_path):
    prs = load(path)
    n = 0
    for s in prs.slides:
        for shp in list(iter_shapes(s.shapes)):
            if shp.name == "CLAUDE_NOTE" or _text(shp).strip().startswith(("@doggies", "@claude")):
                shp._element.getparent().remove(shp._element); n += 1
    save(prs, out_path)
    print(f"removed {n} @doggies notes -> {out_path}（ファイルのプロパティはそのまま）")


if __name__ == "__main__":
    a = sys.argv[1:]
    if not a:
        print(__doc__); sys.exit(0)
    c = a[0]
    if c == "inspect":
        sl = [int(x) for x in a[a.index("--slides") + 1].split(",")] if "--slides" in a else None
        cmd_inspect(a[1], sl, as_json="--json" in a, brief="--brief" in a)
    elif c == "lint":
        cmd_lint(a[1], a[a.index("--before") + 1] if "--before" in a else None)
    elif c == "compare":
        cmd_compare(a[1], a[2], a[3])
    elif c == "clear-notes":
        cmd_clear_notes(a[1], a[2])
    elif c == "check":
        sys.exit(1 if cmd_check(a[1]) else 0)
    else:
        print(__doc__)
