#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""合意した学びの共有版を検査し、`9_FinalOutput/Sanitized/` に置く（#3363・#3373・#3375・#3377）。

図が無ければ `{stem}.md` を 1 つ、担当者が掲載を認めた図があれば `{stem}/`（`{stem}.md` と
`figures/F-xxx.png` だけ）を 1 つ置く。フォルダは版フォルダの中で組み立ててから 1 回の rename で公開する。

入力は作業フォルダ `3_Work/.../v{n}/` のもの（どれも共有版には入れない）:

- `lessons.md`      担当者と合意した共有版の本文（必須見出しは `REQUIRED_SECTIONS`。先頭の 2 つは
                    この順でタイトルの直後に置き、`## ナレッジサマリー` には `SUMMARY_FIELDS` の 3 欄を値つきで書く）
- `redactions.toml` サニタイズの台帳。共有用の呼称 `alias` と、候補ごとの対象・理由・修正案・担当者の判断
- `figures.toml`    図の台帳（任意）。ID・担当者が見た画像の sha256・掲載の判断（`approve` / `skip`）だけ
- `figures/F-xxx.png` figures.py が作った掲載候補。本文から `![説明](figures/F-xxx.png)` で参照する

本文の画像参照は、掲載を認めた図の `figures/F-xxx.png` だけを許す（URL・絶対パス・`..`・HTML の
<img> は止める）。認めた図と本文の参照は一致しなければならず、画像のバイト列は台帳の sha256 と
一致しなければならない（担当者が見た後に差し替わった画像は共有しない）。

検査するのは**採用・変更したサニタイズだけ**（`decision = "adopt" | "change"`）。その対象の語が本文・
ファイル名に残っていたら止める。見送り（`skip`）は担当者の判断として検査しない。
本文が原資料の場所（`0_KeyContext/` 等）を指していても止める（共有版に根拠の所在を持ち出さない）。

共有版は `lessons.md` をそのまま書き出す。スライドにするかは担当者が決め、必要なら共有版を
`consulting-slides` に渡す（このスクリプトは PPTX を作らない）。既存のファイルは上書きしない。
判定は `v{n}/publish-result.json` に残す（既存があれば `-2` … を付ける）。台帳の語そのものは書かず、
サニタイズは ID で指す。

使い方:
    doggies tool exec --python publish.py --version-dir <3_Work/.../v{n}> --stamp <YYYYMMDD_hhmm> [--dry-run]
"""

import argparse
import hashlib
import json
import re
import shutil
import sys
import tempfile
import tomllib
import unicodedata
from pathlib import Path

sys.dont_write_bytecode = True

OUTPUT_DIR = Path("9_FinalOutput") / "Sanitized"
LESSONS = "lessons.md"
LEDGER = "redactions.toml"
FIGURE_LEDGER = "figures.toml"
FIGURE_ID = re.compile(r"F-\d{3}")
FIGURE_REF = re.compile(r"figures/(F-\d{3})\.png")
FIGURE_DECISIONS = ("approve", "skip")
SHA256 = re.compile(r"[0-9a-f]{64}")
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
MAX_FIGURE_BYTES = 10_000_000  # markdown-to-pdf が描く上限と同じ
HTML_IMAGE = re.compile(r"<\s*img\b", re.IGNORECASE)
SUMMARY = "ナレッジサマリー"
REQUIRED_SECTIONS = (SUMMARY, "本資料の目的", "期間と主な活動", "課題", "進め方の学び", "技術上の学び")
LEADING_SECTIONS = REQUIRED_SECTIONS[:2]  # タイトルの直後にこの順で置く（#3375）
SUMMARY_FIELDS = ("プロジェクト/仕事名", "ナレッジ対象期間", "対象となる業務領域/顧客業界名")
SUMMARY_FIELD = re.compile(r"[-*]\s*(.+?)\s*[:：]\s*(.*)")
REASONS = ("identifiable", "confidential")
ACTIONS = ("replace", "generalize", "delete")
DECISIONS = ("adopt", "change", "skip")
APPLIED = ("adopt", "change")
SOURCE_PATH = re.compile(r"(?:0_KeyContext|1_Communication|2_Data|3_Knowledge|3_Work|4_Work|9_FinalOutput)[/\\]")
STAMP = re.compile(r"\d{8}_\d{4}")
UNSAFE_NAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def normalize(text):
    """全角半角・大小・空白の違いで照合をすり抜けないようにそろえる。"""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).casefold()


def read_ledger(path, fail):
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        fail("ledger_format", LEDGER, f"{LEDGER} を読めない: {type(exc).__name__}")
        return "", []
    alias = data.get("alias")
    if not isinstance(alias, str) or not alias.strip():
        fail("ledger_format", "alias", "共有用の呼称 alias を書く")
        alias = ""
    rows = data.get("redaction", [])
    if not isinstance(rows, list):
        fail("ledger_format", "redaction", "[[redaction]] の表で書く")
        return alias.strip(), []
    seen = set()
    for i, row in enumerate(rows, 1):
        rid = row.get("id") if isinstance(row, dict) else None
        rid = rid if isinstance(rid, str) and rid else f"#{i}"
        if not isinstance(row, dict):
            fail("ledger_format", rid, "[[redaction]] の行は表で書く")
            continue
        if rid in seen:
            fail("ledger_format", rid, "ID が重複している")
        seen.add(rid)
        if not isinstance(row.get("target"), str) or not normalize(row["target"]):
            fail("ledger_format", rid, "target（元の記述）が空")
        for key, vocab in (("reason", REASONS), ("action", ACTIONS), ("decision", DECISIONS)):
            if row.get(key) not in vocab:
                fail("ledger_format", rid, f"{key} は {' / '.join(vocab)} のどれか")
        if row.get("action") in ("replace", "generalize") and row.get("decision") in APPLIED:
            if not isinstance(row.get("replacement"), str) or not row["replacement"].strip():
                fail("ledger_format", rid, "置換・一般化には replacement（共有版での書き方）を書く")
    return alias.strip(), [r for r in rows if isinstance(r, dict)]


def parse_sections(text):
    """最初の H1 と、H2 の見出しごとの本文行の並び。"""
    title, sections = "", []
    for line in text.splitlines():
        if line.startswith("# ") and not title:
            title = line[2:].strip()
        elif line.startswith("## "):
            sections.append((line[3:].strip(), []))
        elif sections:
            sections[-1][1].append(line)
    return title, sections


def summary_values(lines):
    """`- {欄}: {値}` の行から、欄ごとの値を拾う。"""
    values = {}
    for line in lines:
        match = SUMMARY_FIELD.fullmatch(line.strip())
        if match:
            values.setdefault(match[1], match[2].strip())
    return values


def read_figure_ledger(path, fail):
    """図の台帳。無ければ図なし。ID → 行（担当者が見た画像の sha256 と判断）。"""
    if not path.exists():
        return {}
    try:
        rows = tomllib.loads(path.read_text(encoding="utf-8")).get("figure", [])
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        fail("figure_ledger", FIGURE_LEDGER, f"{FIGURE_LEDGER} を読めない: {type(exc).__name__}")
        return {}
    if not isinstance(rows, list):
        fail("figure_ledger", "figure", "[[figure]] の表で書く")
        return {}
    figures = {}
    for i, row in enumerate(rows, 1):
        fid = row.get("id") if isinstance(row, dict) else None
        if not isinstance(fid, str) or not FIGURE_ID.fullmatch(fid):
            fail("figure_ledger", f"#{i}", "id は F-001 の形で書く")
            continue
        if fid in figures:
            fail("figure_ledger", fid, "ID が重複している")
            continue
        if row.get("decision") not in FIGURE_DECISIONS:
            fail("figure_ledger", fid, f"decision は {' / '.join(FIGURE_DECISIONS)} のどれか")
        elif row["decision"] == "approve" and not SHA256.fullmatch(str(row.get("sha256", ""))):
            fail("figure_ledger", fid, "掲載を認めた図には、担当者が見た画像の sha256（figures.py の出力）を書く")
        figures[fid] = row
    return figures


def image_sources(text):
    """本文の画像参照（CommonMark の構文木で拾った画像の src）と、HTML の <img> があるか。"""
    from markdown_it import MarkdownIt

    sources, html_image = [], False
    for token in MarkdownIt("commonmark").enable("table").parse(text):
        if token.type == "html_block" and HTML_IMAGE.search(token.content):
            html_image = True
        for child in token.children or []:
            if child.type == "image":
                sources.append(child.attrGet("src") or "")
            elif child.type == "html_inline" and HTML_IMAGE.search(child.content):
                html_image = True
    return sources, html_image


def read_figure(version_dir, fid, expected):
    """担当者が見たとおりのバイト列なら返す。違えば None。symlink・PNG 以外・上限超えも None。"""
    path = version_dir / "figures" / f"{fid}.png"
    try:
        if path.is_symlink() or not path.resolve().is_relative_to(version_dir) or not path.is_file():
            return None
        with path.open("rb") as handle:
            data = handle.read(MAX_FIGURE_BYTES + 1)
    except OSError:
        return None
    if len(data) > MAX_FIGURE_BYTES or not data.startswith(PNG_SIGNATURE):
        return None
    return data if hashlib.sha256(data).hexdigest() == expected else None


def check_figures(version_dir, text, fail):
    """本文が参照する図を検査し、共有する図（ID → 担当者が見たバイト列）と判断の件数を返す。"""
    ledger = read_figure_ledger(version_dir / FIGURE_LEDGER, fail)
    approved = {fid for fid, row in ledger.items() if row.get("decision") == "approve"}
    sources, html_image = image_sources(text)
    if html_image:
        fail("figure_ref", "html", "画像は <img> ではなく `![説明](figures/F-xxx.png)` で参照する")
    referenced = set()
    for src in sources:
        match = FIGURE_REF.fullmatch(src)
        if not match:
            fail("figure_ref", src[:80], "画像は版フォルダの `figures/F-xxx.png` だけを参照する（URL・絶対パス・他形式は不可）")
        elif match[1] not in approved:
            fail("figure_unapproved", match[1], "担当者が掲載を認めていない図を参照している")
        else:
            referenced.add(match[1])
    for fid in sorted(approved - referenced):
        fail("figure_unreferenced", fid, "掲載を認めた図を本文が参照していない（参照するか、台帳を skip にする）")
    figures = {}
    for fid in sorted(referenced):
        data = read_figure(version_dir, fid, ledger[fid].get("sha256"))
        if data is None:
            fail("figure_mismatch", fid, "画像が担当者の見たもの（台帳の sha256）と違う・無い・PNG でない。見せ直して台帳を直す")
        else:
            figures[fid] = data
    counts = {d: sum(1 for row in ledger.values() if row.get("decision") == d) for d in FIGURE_DECISIONS}
    return figures, counts


def publish_folder(version_dir, out_dir, stem, body, figures):
    """版フォルダの中で組み立て、1 回の rename で `{stem}/` として公開する。

    組み立て途中の物は共有先に現れない（中断しても残骸は作業フォルダ側に残る）。失敗したら消す。
    """
    staging = Path(tempfile.mkdtemp(prefix=".publish-", dir=version_dir))
    try:
        (staging / f"{stem}.md").write_bytes(body)
        (staging / "figures").mkdir()
        for fid, data in figures.items():
            (staging / "figures" / f"{fid}.png").write_bytes(data)
        target = out_dir / stem
        if target.exists() or (out_dir / f"{stem}.md").exists():
            raise FileExistsError(target)
        # stellar:debt(scope) POSIX の rename は空のフォルダを置き換えうるので直前の存在確認で防ぐ。upgrade: renameat2(RENAME_NOREPLACE)
        staging.rename(target)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def write_result(version_dir, content):
    """既存を上書きせず、排他的に作成できた最初の名前へ書く（同時実行でも衝突しない）。"""
    n = 1
    while True:
        path = version_dir / ("publish-result.json" if n == 1 else f"publish-result-{n}.json")
        try:
            with open(path, "x", encoding="utf-8") as handle:
                handle.write(content)
            return path
        except FileExistsError:
            n += 1


def run(project, version_dir, stamp, dry_run):
    violations = []

    def fail(rule, target, message):
        violations.append({"rule": rule, "id": target, "message": message})

    if not STAMP.fullmatch(stamp):
        fail("file_name", "stamp", "--stamp は YYYYMMDD_hhmm（ターン冒頭の「# 現在時刻」）")
    try:
        body = (version_dir / LESSONS).read_bytes()  # 承認した本文を改行コードまでそのまま書き出す
        text = body.decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        fail("lessons_format", LESSONS, f"{LESSONS} を読めない: {type(exc).__name__}")
        body, text = b"", ""
    alias, rows = read_ledger(version_dir / LEDGER, fail)
    if alias and (UNSAFE_NAME.search(alias) or alias != alias.strip(" .") or len(alias) > 60):
        fail("file_name", "alias", '呼称に \\ / : * ? " < > | や前後の空白・ピリオドを使わず、60 字以内にする')

    title, sections = parse_sections(text)
    headings = [name for name, _ in sections]
    if not title:
        fail("lessons_format", "title", "1 行目に `# {共有用の呼称}` の見出しを書く")
    for required in REQUIRED_SECTIONS:
        if required not in headings:
            fail("lessons_format", required, f"`## {required}` の見出しが無い")
    if tuple(headings[: len(LEADING_SECTIONS)]) != LEADING_SECTIONS:
        order = " → ".join(f"`## {name}`" for name in LEADING_SECTIONS)
        fail("lessons_format", "section_order", f"タイトルの直後に {order} の順で置く")
    summary = summary_values(next((lines for name, lines in sections if name == SUMMARY), []))
    for field in SUMMARY_FIELDS:
        if not summary.get(field):
            fail("lessons_format", field, f"`## {SUMMARY}` に `- {field}: {{値}}` を書く")
    for i, line in enumerate(text.splitlines(), 1):
        if SOURCE_PATH.search(line):
            fail("no_source_paths", f"line {i}", "共有版に原資料の場所を書かない（根拠の所在は作業フォルダに残す）")

    figures, figure_counts = check_figures(version_dir, text, fail)

    stem = f"{stamp}_{alias}"
    surfaces = {"md": normalize(text), "file_name": normalize(stem)}
    for row in rows:
        if row.get("decision") not in APPLIED or not isinstance(row.get("target"), str):
            continue
        needle = normalize(row["target"])
        for where, haystack in surfaces.items():
            if needle and needle in haystack:
                fail("redaction_left", row.get("id", "?"), f"採用したサニタイズの対象が {where} に残っている")

    # 図が無ければ従来どおり .md 1 つ、図があれば .md と figures/ を持つフォルダ 1 つ
    md_name = f"{stem}.md"
    published = OUTPUT_DIR / (stem if figures else md_name)
    out_dir = (project / OUTPUT_DIR).resolve()
    if not out_dir.is_relative_to(project):
        fail("output_dir", OUTPUT_DIR.as_posix(), "出力先が project の外を指している")
    elif (out_dir / md_name).exists() or (out_dir / stem).exists():  # 形の違う既存の共有版とも衝突させない
        fail("no_overwrite", published.as_posix(), "同じ名前の共有版がある。上書きせず、今の時刻で作り直す")

    written = []
    if not violations and not dry_run:
        target = out_dir / md_name
        created = False
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
            if not out_dir.resolve().is_relative_to(project):
                raise OSError("output dir escapes project")
            if figures:
                publish_folder(version_dir, out_dir, stem, body, figures)
                written.append((published / md_name).as_posix())
                written += [(published / "figures" / f"{fid}.png").as_posix() for fid in figures]
            else:
                with open(target, "xb") as handle:
                    created = True  # 今回作ったものだけを後始末の対象にする
                    handle.write(body)
                written.append(published.as_posix())
        except OSError as exc:
            if created:
                try:
                    target.unlink()
                except OSError:
                    pass
            fail("write_failed", OUTPUT_DIR.as_posix(), f"共有版を書けなかったため今回作った分を消した: {type(exc).__name__}")

    counts = {d: sum(1 for r in rows if r.get("decision") == d) for d in DECISIONS}
    result = {
        "ok": not violations,
        "dry_run": dry_run,
        "version_dir": version_dir.relative_to(project).as_posix(),
        "outputs": written,
        "redactions": counts,
        "figures": figure_counts,
        "violations": violations,
    }
    result_path = write_result(version_dir, json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(result | {"result_file": result_path.name}, ensure_ascii=False, indent=2))
    return 0 if not violations else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version-dir", required=True, type=Path)
    parser.add_argument("--stamp", required=True)
    parser.add_argument("--project", type=Path, default=Path.cwd())
    parser.add_argument("--dry-run", action="store_true", help="検査だけ行い、共有版を書かない")
    args = parser.parse_args(argv)
    project = args.project.resolve()
    version_dir = (project / args.version_dir).resolve()
    problem = (
        "版フォルダが project の外を指している"
        if not version_dir.is_relative_to(project)
        else "版フォルダが無い"
        if not version_dir.is_dir()
        else None
    )
    if problem:
        violation = {"rule": "input", "id": "version-dir", "message": problem}
        print(json.dumps({"ok": False, "violations": [violation]}, ensure_ascii=False))
        return 2
    return run(project, version_dir, args.stamp, args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
