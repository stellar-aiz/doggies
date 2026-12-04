"""rough.py — ラフ（作図前の完成イメージ）を slide_kit で PPTX に描き、画像の一覧にして人のレビューに使う【v5.2】

人がレビューするのは長い設計の文章ではなく、この「ラフの一覧」（1画面）にする。
ラフは本番と同じテンプレート・同じ部品（slide_kit）で描くので、画像化（rhodopsin）も本番と同じ。
ブラウザ（Playwright・Chromium）も LibreOffice も要らない（Claude API ＋ Skills の実行環境で動く）。
④作図は、合意したラフの S{No}.py を本番のビルドに写して仕上げる（アイコン・見本の部品・強調）。

使い方:
  python rough.py init    rough_dir --from storyline.md   # ラフのひな形 S{No}.py を作る（見出し・メッセージ・出所・図のイメージ入り）
  python rough.py init    rough_dir 4 6 8 …              # 番号を指定してひな形を作る
  python rough.py render  rough_dir [out_dir]            # S*.py を1つのデッキ（rough.pptx）にして画像にし、一覧 sheet_rough.jpg を作る
                                                          #   描画のエラー・lint の指摘も出す。out_dir 省略時は rough_dir
  python rough.py build   rough_dir out.pptx             # ラフのデッキだけ作る（@doggies ステッカーでレビューしたい人に渡す）
  python rough.py ghost   rough_dir out.pptx             # build と同じ（v5 の呼び名）
  python rough.py compare rough.jpg slide.jpg out.jpg            # ラフ（左）と本番（右）を並べた画像
  python rough.py compare-all rough_dir deck.pptx render_dir out_dir
                                                          # 本番のノートの [骨子 S4] でラフと枚を対応づけ、まとめて並べる
  python rough.py coverage rough_dir deck.pptx           # ラフの数字と見出しが本番に出ているかの照合（欠けは ERROR）

ラフの書き方（1枚＝1ファイル rough/S{No}.py。slide_kit の関数は import なしで使える）:

  LAYOUT = "chart_insight"        # deck.add のレイアウトの役割名（body / chart_insight / message_only / summary / photo_right …）
  FIELDS = dict(                  # deck.add に渡す枠（tracker・message・chart_title・unit・implication_head・
      tracker="4. 収益性｜3年目の損益",     #   implication_body・body・footnote・source …）
      message="定期便は3年目に営業利益2.4億円の単年黒字となり、初期投資は6.5億円に収まる",
      chart_title="定期便モデルの3年目の損益", unit="単位：億円",
      source="出所：社内試算")

  def draw(s):                    # s は deck.add の戻り値。図は s.zone("content") の中に描く
      x, y, w, h = s.zone("content")
      waterfall(s, x, y, w, h, [("売上高", 18.0, "total"), ("原価", -8.6), …])

- ラフは「形と中身」を決める下書き。形は骨子の論理と図のイメージから決める（03 §3-0）。
  見本帳の型のコード（pattern-code）はここでは写さない。部品・アイコンの仕上げは④作図で足す
- 本番と同じ言葉・数字で書く（ダミー文字を使わない）。色は役割名、座標は ML・CW・BODY_TOP からの相対か s.zone
- 数字の照合（coverage）から外したい文字（グラフの目盛りの説明など）は text(…, name="nocheck") にする
- 1枚の描画でエラーが出ても、ほかの枚は描く（その枚には赤字でエラーを書く）
"""
import glob
import os
import re
import shutil
import sys
import tempfile
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

TEMPLATE = '''# ラフ S{no}：{tracker}
# 論理：{logic}
# 図のイメージ：{image}
# 形は論理と図のイメージから決める。見本帳のコードは写さない。本番と同じ言葉・数字で書く。

LAYOUT = "{layout}"
FIELDS = dict(
    tracker={tracker!r},
    message={message!r},
{extra}    source={source!r},
)


def draw(s):
{draw}'''
DRAW_FIG = '''    x, y, w, h = s.zone("content") if s.has("content") else (ML, BODY_TOP, CW, BODY_BOTTOM - BODY_TOP)
    text(s, x, y, w, 0.5, "（ここに図を描く）", size=14, color="note")
'''
DRAW_TEXT = '''    pass   # 文章だけの枚。本文は FIELDS の body に書く
'''


def _key(p):
    m = re.search(r"S(\d+)", os.path.basename(p))
    return int(m.group(1)) if m else 0


def _files(rdir):
    fs = sorted(glob.glob(os.path.join(rdir, "S*.py")), key=_key)
    if not fs:
        sys.exit(f"[ERROR] {rdir} に S*.py がない（python rough.py init {rdir} --from storyline.md）")
    return fs


def _guess_layout(kind, logic, image):
    if kind in ("サマリー", "summary") or (logic.strip() == "文章" and "サマリー" in kind):
        return "summary"
    if "示唆" in image:
        return "chart_insight"
    if logic.strip() == "文章":
        return "message_only"
    return "body"


def init(rdir, args):
    os.makedirs(rdir, exist_ok=True)
    rows = {}
    if "--from" in args:
        import deck_tools as dt
        md = open(args[args.index("--from") + 1], encoding="utf8").read()
        for i, r in enumerate(dt._parse_md_table(md), 1):
            no = dt._row_no(r, i)
            kind = dt._g(r, "型") or ""
            if dt._row_kind(kind) in ("cover", "section"):
                continue
            logic, image = dt._g(r, "論理") or "", dt._g(r, "図のイメージ") or ""
            rows[no] = dict(tracker=dt._g(r, "トラッカー", "章") or "", message=dt._g(r, "メッセージ", "タイトル") or "",
                            logic=logic, image=image, source="出所：" + (dt._g(r, "出所") or "要確認"),
                            layout=_guess_layout(kind, logic, image))
    else:
        rows = {int(n): dict(tracker="（見出しラベル）", message="（メッセージ：結論の文章、60字以内）", logic="", image="",
                             source="出所：要確認", layout="body") for n in args if n.isdigit()}
    for n, r in sorted(rows.items()):
        p = os.path.join(rdir, f"S{n}.py")
        if os.path.exists(p):
            print("既にある（上書きしない）:", p)
            continue
        extra = ""
        if r["layout"] in ("body", "chart_insight"):
            extra += '    chart_title="（図の見出し）",\n'
        if r["layout"] == "chart_insight":
            extra += '    implication_head="示唆",\n    implication_body=[("（示唆1）", 1), ("（示唆2）", 1)],\n'
        if r["layout"] == "summary":
            extra += '    body=[("（結論の1行）", 1), ("（根拠）", 2)],\n'
        draw = DRAW_TEXT if r["layout"] == "summary" else DRAW_FIG
        open(p, "w", encoding="utf8").write(TEMPLATE.format(no=n, extra=extra, draw=draw, **r))
        print("作成:", p)


def _load(path):
    """S{No}.py を slide_kit の名前を入れた名前空間で実行し、LAYOUT・FIELDS・draw を返す"""
    ns = {}
    exec("from slide_kit import *", ns)
    exec(compile(open(path, encoding="utf8").read(), path, "exec"), ns)
    if "LAYOUT" not in ns or "draw" not in ns:
        raise ValueError(f"{os.path.basename(path)} に LAYOUT と draw(s) が無い")
    return ns


def place(deck, path, storyline=None, notes=None):
    """④作図用：ラフ S{No}.py の1枚を本番のデッキに置き、s を返す（このあとアイコン・強調などを足して仕上げる）"""
    ns = _load(path)
    s = deck.add(ns["LAYOUT"], storyline=storyline or _key(path), notes=notes, **ns.get("FIELDS", {}))
    ns["draw"](s)
    return s


def build(rdir, out_path, quiet=False):
    """S*.py を1つのデッキにする。ノートに [骨子 S4] と [ラフ] を入れる。返り値：[(骨子No, エラー or None)]"""
    import slide_kit as sk
    deck = sk.Deck()
    done = []
    for f in _files(rdir):
        no = _key(f)
        note = f"[ラフ] rough/{os.path.basename(f)}。直すときはこのファイル（と storyline.md）を直して作り直す"
        err = None
        try:
            ns = _load(f)
            s = deck.add(ns["LAYOUT"], storyline=no, notes=note, **ns.get("FIELDS", {}))
            ns["draw"](s)
        except Exception as e:
            tb = traceback.extract_tb(e.__traceback__)
            line = next((fr.lineno for fr in reversed(tb) if fr.filename == f), None)
            err = f"{type(e).__name__}: {e}" + (f"（{os.path.basename(f)} {line}行目）" if line else "")
            s = deck.add("message_only", storyline=no, notes=note, tracker=f"S{no}（描画エラー）", message="ラフの描画でエラー")
            sk.text(s, sk.ML, sk.BODY_TOP, sk.CW, 1.0, err[:300], size=14, color="neg")
        done.append((no, err))
    deck.save(out_path, overwrite=True)  # ラフは直すたびに作り直す
    if not quiet:
        print(f"ラフのデッキ：{len(done)}枚 → {out_path}")
        for no, err in done:
            if err:
                print(f"[ERROR] S{no}: {err}")
    return done


def _sheet(imgs, labels, path, cols=2):
    from PIL import Image, ImageDraw
    ims = [Image.open(p).convert("RGB") for p in imgs]
    w, h = 800, 450
    cols = 1 if len(ims) == 1 else cols
    rows = (len(ims) + cols - 1) // cols
    S = Image.new("RGB", (cols * (w + 24) + 24, rows * (h + 40) + 24), "white")
    d = ImageDraw.Draw(S)
    for i, (im, lab) in enumerate(zip(ims, labels)):
        x, y = 24 + (i % cols) * (w + 24), 24 + (i // cols) * (h + 40)
        S.paste(im.resize((w, h)), (x, y + 18))
        d.rectangle([x, y + 18, x + w - 1, y + 18 + h - 1], outline="#999")
        d.text((x, y + 2), lab, fill="black")
    S.save(path, quality=88)
    return path


def render(rdir, out=None, quiet=False):
    """ラフを rough.pptx にして画像化し、S{No}.jpg と一覧 sheet_rough.jpg を作る。lint の指摘も出す"""
    import deck_log
    with deck_log.run() as log:
        imgs, errors = _render(rdir, out, quiet)
        log.event("draw", slides=len(imgs), images=len(imgs), errors=errors)
    return imgs


def _render(rdir, out, quiet):
    import contextlib, io
    import deck_tools as dt
    out = out or rdir
    os.makedirs(out, exist_ok=True)
    pptx = os.path.join(out, "rough.pptx")
    done = build(rdir, pptx, quiet=True)
    work = tempfile.mkdtemp(prefix="rough_")
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        files = dt.cmd_render(pptx, work)
    notes = [l for l in buf.getvalue().splitlines() if l.startswith("[render]")]
    imgs, labels = [], []
    for f in glob.glob(os.path.join(out, "S*.jpg")):
        os.remove(f)
    for (no, err), f in zip(done, files):
        dst = os.path.join(out, f"S{no}.jpg")
        shutil.copyfile(f, dst)
        imgs.append(dst)
        labels.append(f"S{no}" + ("  描画エラー" if err else ""))
    sheet = _sheet(imgs, labels, os.path.join(out, "sheet_rough.jpg"))
    shutil.rmtree(work, ignore_errors=True)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        try:
            dt.cmd_lint(pptx)
        except SystemExit:
            pass
    smap = {i: no for i, (no, _) in enumerate(done, 1)}
    lint = []
    for l in buf.getvalue().splitlines():
        m = re.match(r"\[(ERROR|WARN)\]\s*スライド(\d+)[:：]\s*(.*)", l)
        if m:
            lint.append(f"[{m.group(1)}] S{smap.get(int(m.group(2)), m.group(2))}: {m.group(3)}")
    if not quiet:
        print(f"[rough] {len(imgs)}枚 → {out}　一覧：{sheet}　デッキ：{pptx}")
        for no, err in done:
            if err:
                print(f"[ERROR] S{no}: 描画エラー：{err}")
        for l in lint:
            print(l)
        if not lint:
            print("[rough] lint：ERROR・WARN なし（目で見る観点は review-sheet と一覧の画像で）")
        for n_ in notes:   # 枚番号を骨子の番号（S4 など）に読み替える
            n_ = re.sub(r"(?<=[：、])(\d+)(?=[（、。]|$)", lambda m: f"S{smap.get(int(m.group(1)), m.group(1))}", n_)
            print(n_.replace("[render]", "[rough]"))
    return imgs, sum(1 for _, err in done if err)


def compare(a, b, out):
    from PIL import Image, ImageDraw
    A, B = Image.open(a).convert("RGB"), Image.open(b).convert("RGB")
    h = 640
    A = A.resize((int(A.width * h / A.height), h)); B = B.resize((int(B.width * h / B.height), h))
    S = Image.new("RGB", (A.width + B.width + 60, h + 40), "white")
    S.paste(A, (20, 30)); S.paste(B, (A.width + 40, 30))
    d = ImageDraw.Draw(S)
    d.text((20, 10), "ROUGH (agreed)", fill="black"); d.text((A.width + 40, 10), "PPTX (rendered)", fill="black")
    S.save(out, quality=88)
    return out


def _deck_map(pptx_path):
    """デッキのノートの [骨子 S4] から {骨子No: 枚番号} を作る"""
    import deck_tools as dt
    from pptx import Presentation
    m = {}
    for i, s in enumerate(Presentation(pptx_path).slides, 1):
        n = dt._storyline_no(s)
        if n and n not in m:
            m[n] = i
    return m


def compare_all(rdir, pptx_path, rend, out):
    os.makedirs(out, exist_ok=True)
    mp = _deck_map(pptx_path)
    imgs = sorted(glob.glob(os.path.join(rdir, "S*.jpg")), key=_key)
    if not imgs:
        sys.exit(f"[ERROR] {rdir} に S*.jpg が無い（先に python rough.py render {rdir}）")
    done = []
    for img in imgs:
        no = _key(img)
        if no not in mp:
            print(f"[WARN] S{no}：デッキに [骨子 S{no}] の札が付いた枚が無い（deck.add(…, storyline={no})）")
            continue
        cands = glob.glob(os.path.join(rend, f"slide-*{mp[no]}.jpg"))
        jpg = next((c for c in cands if int(re.findall(r"slide-(\d+)", c)[0]) == mp[no]), None)
        if not jpg:
            print(f"[WARN] スライド{mp[no]} の画像が {rend} に無い（先に deck_tools.py render する）")
            continue
        done.append(compare(img, jpg, os.path.join(out, f"cmp_S{no}.jpg")))
    print(f"[compare] {len(done)}枚 → {out}（1枚ずつ Read して、位置・大きさ・抜け・強調・折り返しの違いを直す）")


def _norm_num(t):
    """4.0 と 4、12.50 と 12.5 を同じ数として扱う（グラフの値は 4.0 が 4 になって出てくる）"""
    return re.sub(r"(\d+)\.(\d*?)0+(?!\d)", lambda m: m.group(1) + ("." + m.group(2) if m.group(2) else ""), t)


def _rough_texts(slide):
    """ラフの1枚から（照合する文字の全体, 見出しになる短い文字）を拾う。tracker・message・nocheck は外す"""
    import deck_tools as dt
    texts, labels = [], []

    def add_label(t):
        t = t.strip()
        if t and len(t) <= 16 and not re.fullmatch(r"[\d.,%−\-+\s]+", t):
            labels.append(t)

    def walk(shapes):
        for sh in shapes:
            if (sh.name or "").lower().startswith("nocheck"):
                continue
            if sh.shape_type == 6:
                walk(sh.shapes)
                continue
            if sh.is_placeholder:
                try:
                    role = dt._ph_role(sh) if hasattr(dt, "_ph_role") else None
                except Exception:
                    role = None
                nm = (sh.name or "").lower()
                if role in ("tracker", "message") or any(k in nm for k in ("tracker", "message", "title")):
                    continue
            if getattr(sh, "has_text_frame", False) and sh.has_text_frame:
                texts.append(sh.text_frame.text)
                if not sh.is_placeholder:
                    for p in sh.text_frame.paragraphs:
                        add_label(p.text)
            if getattr(sh, "has_table", False) and sh.has_table:
                for row in sh.table.rows:
                    for c in row.cells:
                        texts.append(c.text)
                        add_label(c.text)
            if getattr(sh, "has_chart", False) and sh.has_chart:
                ch = sh.chart
                try:
                    for c in ch.plots[0].categories:
                        texts.append(str(c)); add_label(str(c))
                except Exception:
                    pass
                for pl in ch.plots:
                    for se in pl.series:
                        texts.extend(str(v) for v in se.values if v is not None)

    walk(slide.shapes)
    return "\n".join(texts), labels


def coverage(rdir, pptx_path):
    import deck_tools as dt
    from pptx import Presentation
    prs = Presentation(pptx_path)
    by_no = {}
    for i, s in enumerate(prs.slides, 1):
        n = dt._storyline_no(s)
        if n:
            by_no.setdefault(n, []).append((i, s))
    if not by_no:
        print(f"[ERROR] {os.path.basename(pptx_path)} に [骨子 S{{No}}] の札が付いた枚が1枚も無い。照合できない"
              f"（作図で deck.add(…, storyline=No) か rough.place(deck, …) を使う）")
        sys.exit(1)
    tmp = os.path.join(tempfile.mkdtemp(prefix="rough_cov_"), "rough.pptx")
    build(rdir, tmp, quiet=True)
    rough = {dt._storyline_no(s): s for s in Presentation(tmp).slides}
    errs, warns = [], []
    for no, rs in sorted(rough.items()):
        if no not in by_no:
            warns.append(f"S{no}: 本番に [骨子 S{no}] の札が付いた枚が無い（deck.add(…, storyline={no})）")
            continue
        src, labels = _rough_texts(rs)
        txt = _norm_num("\n".join(dt._slide_alltext(s) for _, s in by_no[no]).replace(",", ""))
        flat = re.sub(r"\s", "", txt)
        pages = "・".join(str(i) for i, _ in by_no[no])
        src = _norm_num(src.replace(",", ""))
        nums = sorted(set(re.findall(r"\d+(?:\.\d+)?", src)), key=lambda x: (len(x), x))
        lost = [n for n in nums if not re.search(r"(?<![\d.])" + re.escape(n) + r"(?![\d]|\.\d)", txt)]
        if lost:
            errs.append(f"S{no}（スライド{pages}）: ラフの数字が本番に無い：{'、'.join(lost[:10])}")
        # 見出しも本番の文字と同じに正規化して比べる（「約1,200か所」の桁区切りで誤って落ちないように）
        miss = [h for h in dict.fromkeys(labels) if re.sub(r"\s", "", _norm_num(h.replace(",", ""))) not in flat]
        if miss:
            errs.append(f"S{no}（スライド{pages}）: ラフの見出しが本番に無い（構造が崩れている）：{'、'.join(miss[:10])}")
    for e in errs:
        print("[ERROR]", e)
    for w in warns:
        print("[WARN] ", w)
    if not errs and not warns:
        print("ラフとの照合：問題なし")
    print(f"--- ERROR {len(errs)} / WARN {len(warns)}")
    if errs:
        sys.exit(1)


def main(a):
    if not a or a[0] in ("-h", "--help") or len(a) < 2 or "--help" in a or "-h" in a:
        print(__doc__); return
    cmd = a[0]
    if cmd == "init":
        init(a[1], a[2:])
    elif cmd == "render":
        render(a[1], a[2] if len(a) > 2 else None)
    elif cmd in ("build", "ghost"):
        build(a[1], a[2])
    elif cmd == "compare":
        print("[compare]", compare(a[1], a[2], a[3]))
    elif cmd == "compare-all":
        compare_all(a[1], a[2], a[3], a[4])
    elif cmd == "coverage":
        coverage(a[1], a[2])
    else:
        print(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
