#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""調査成果物の不変則を検査し、破れていれば非 0 で止める（#2630）。

検査するのは `v{n}/` の計画（research-plan.toml）・`draft/` の出典台帳・主張台帳・報告書と、同じ会話
（chat_key）の RunLog 群。書式・語彙・不変則の一覧は `spec.py`（`RULES` / `PROFILE`）が正本。
Light / Deep の違いは設問ごとに `PROFILE` から引く。

照合する会話は、host（husky chat）が子へ渡す環境変数 → `--chat-key` → 走っている run
（この会話プロセス）→ 最新の run、の順に決め、どれで決めたかを判定に残す。

判定は `check-result.json` に残す（既存があれば `check-result-2.json` …。上書きしない）。
照合した RunLog と、照合できなかった URL・検索語もそこに書く。

通ったときだけ、`draft/` の台帳と報告書を `outputs/` へ複製する（#80。`outputs/` の物が納品物で、
`work start` はその有無で納品済みを見る）。`outputs/` に同じ名前で中身の違う物が 1 つでもあれば
何も複製せずに非 0 で止める（上書きしない）。中身が同じなら揃え済みとして何もしない。
どうしたかは判定ファイルの `publish` に残す。

使い方:
    doggies tool exec --python check.py --version-dir <3_Work/.../v{n}> [--project <cwd>] [--chat-key <key>]
"""

import argparse
import csv
import json
import os
import re
import shutil
import sys
import tomllib
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE))

import spec  # noqa: E402

ALL_RULES = (spec.FORMAT_RULE, *spec.RULES)


class Report:
    """違反の集積。不変則は全部を毎回検査するので、通った一覧は違反の無かったものとして導く。"""

    def __init__(self):
        self.violations = []

    def fail(self, rule, target, message):
        self.violations.append({"rule": rule, "id": target, "message": message})

    def format_error(self, target, message):
        self.fail(spec.FORMAT_RULE, target, message)

    @property
    def passed(self):
        failed = {v["rule"] for v in self.violations}
        return [r for r in ALL_RULES if r not in failed]


# ---- 読み込み -----------------------------------------------------------------


def read_csv(path, columns, rep):
    """見出し行が spec と一致する CSV を dict の list で返す。一致しなければ書式違反で空。"""
    if not path.is_file():
        rep.format_error(path.name, "ファイルが無い")
        return []
    with open(path, encoding="utf-8", newline="") as fp:
        rows = list(csv.reader(fp))
    if not rows or tuple(rows[0]) != tuple(columns):
        rep.format_error(path.name, f"見出し行が違う。正しくは: {','.join(columns)}")
        return []
    out = []
    for n, row in enumerate(rows[1:], start=2):
        if not any(cell.strip() for cell in row):
            continue
        if len(row) != len(columns):
            rep.format_error(f"{path.name}:{n}", f"列数が {len(row)}（{len(columns)} 列のはず）")
            continue
        out.append({k: v.strip() for k, v in zip(columns, row)})
    return out


def unknown_keys(table, allowed):
    return sorted(set(table) - set(allowed))


def load_question(q, default_depth, index, rep):
    """計画の設問 1 つを検査して {id, depth, searches} に整える。"""
    qid = str(q.get("id", "")).strip()
    label = qid or f"questions[{index}]"
    if not spec.QUESTION_ID.match(qid):
        rep.format_error(label, "設問 ID の形が違う（Q-001 のように Q- と 3 桁以上の数字）")
    if extra := unknown_keys(q, spec.QUESTION_KEYS):
        rep.format_error(label, f"設問に知らない項目がある: {extra}（使えるのは {', '.join(spec.QUESTION_KEYS)}）")
    for key in spec.QUESTION_REQUIRED_KEYS:
        value = q.get(key)
        if isinstance(value, list):
            value = [x for x in value if str(x).strip()]
        if not value:
            rep.format_error(label, f"設問に {key} が無い")
    depth = q.get("depth", default_depth)
    if depth not in spec.DEPTHS:
        rep.format_error(label, f"depth が {'/'.join(spec.DEPTHS)} 以外: {depth!r}")
        depth = default_depth
    searches = []
    for s in q.get("searches") or []:
        if not isinstance(s, dict):
            rep.format_error(label, f"searches の要素が表ではない: {s!r}")
            continue
        if extra := unknown_keys(s, spec.SEARCH_KEYS):
            rep.format_error(label, f"searches に知らない項目がある: {extra}（使えるのは {', '.join(spec.SEARCH_KEYS)}）")
        path_, query = str(s.get("path", "")).strip(), str(s.get("query", "")).strip()
        if path_ not in spec.SEARCH_PATHS:
            rep.format_error(label, f"searches の path が {'/'.join(spec.SEARCH_PATHS)} 以外: {path_!r}")
        elif not query:
            rep.format_error(label, f"path={path_} の query が空")
        else:
            searches.append({"path": path_, "query": query})
    declared = {s["path"] for s in searches}
    for path_ in spec.PROFILE[depth]["required_paths"]:
        if path_ not in declared:
            rep.format_error(label, f"{depth} なのに計画に {path_} パスの検索語が無い")
    return {"id": qid, "depth": depth, "searches": searches}


def load_plan(path, rep):
    """計画の設問の list（id / depth / searches）。読めなければ空。"""
    if not path.is_file():
        rep.format_error(spec.PLAN_FILE, "計画ファイルが無い")
        return []
    try:
        with open(path, "rb") as fp:
            plan = tomllib.load(fp)
    except tomllib.TOMLDecodeError as e:
        rep.format_error(spec.PLAN_FILE, f"TOML の構文エラー: {e}")
        return []
    if extra := unknown_keys(plan, spec.PLAN_TOP_KEYS):
        rep.format_error(spec.PLAN_FILE, f"知らない項目がある: {extra}（使えるのは {', '.join(spec.PLAN_TOP_KEYS)}）")
    depth = plan.get("depth", spec.DEFAULT_DEPTH)
    if depth not in spec.DEPTHS:
        rep.format_error(spec.PLAN_FILE, f"depth が {'/'.join(spec.DEPTHS)} 以外: {depth!r}")
        depth = spec.DEFAULT_DEPTH
    questions = plan.get("questions")
    if not isinstance(questions, list) or not questions:
        rep.format_error(spec.PLAN_FILE, "questions が無い")
        return []
    cleaned = [load_question(q, depth, i, rep) for i, q in enumerate(questions, start=1)]
    seen = set()
    for q in cleaned:
        if q["id"] in seen:
            rep.format_error(q["id"], "設問 ID が重複")
        seen.add(q["id"])
    return cleaned


def load_sources(path, rep):
    """出典台帳を source_id → 行 で返す。書式と不変則 4 をここで見る。"""
    rows = read_csv(path, spec.SOURCE_COLUMNS, rep)
    seen = set()
    for r in rows:
        sid = r["source_id"]
        if not spec.SOURCE_ID.match(sid):
            rep.format_error(sid or "(空)", "出典 ID の形が違う（S-001 のように S- と 3 桁以上の数字）")
        if sid in seen:
            rep.format_error(sid, "出典 ID が重複")
        seen.add(sid)
        if not r["url"]:
            rep.format_error(sid, "url が空")
        if r["tier"] not in spec.TIERS:
            rep.format_error(sid, f"tier が {'/'.join(spec.TIERS)} 以外: {r['tier']!r}")
        if not r["published_date"]:
            rep.fail(4, sid, f"published_date が空（分からなければ「{spec.UNKNOWN_DATE}」）")
        if not r["retrieved_date"]:
            rep.fail(4, sid, "retrieved_date が空")
    return {r["source_id"]: r for r in rows}


def load_claims(path, rep):
    """主張台帳の行の list。各行に分解済みの出典 ID の list（source_id_list）を足す。"""
    rows = read_csv(path, spec.CLAIM_COLUMNS, rep)
    seen = set()
    for r in rows:
        cid = r["claim_id"]
        if not spec.CLAIM_ID.match(cid):
            rep.format_error(cid or "(空)", "主張 ID の形が違う（C-001 のように C- と 3 桁以上の数字）")
        if cid in seen:
            rep.format_error(cid, "主張 ID が重複")
        seen.add(cid)
        if r["kind"] not in spec.KINDS:
            rep.format_error(cid, f"kind が {'/'.join(spec.KINDS)} 以外: {r['kind']!r}")
        if r["key"] not in spec.KEY_VALUES:
            rep.format_error(cid, f"key が {'/'.join(spec.KEY_VALUES)} 以外: {r['key']!r}")
        ids = [s.strip() for s in r["source_ids"].split(spec.SOURCE_IDS_SEP) if s.strip()]
        for sid in ids:
            if not spec.SOURCE_ID.match(sid):
                rep.format_error(cid, f"source_ids の形が違う: {sid!r}（「{spec.SOURCE_IDS_SEP}」区切り）")
        r["source_id_list"] = ids
    return rows


# ---- RunLog --------------------------------------------------------------------


def normalize_url(url):
    """スキーム・末尾スラッシュ・utm_* 等・フラグメントの違いを吸収した比較用の形。"""
    parts = urlsplit(url.strip())
    host = parts.netloc.lower()
    path = parts.path.rstrip("/")
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not k.startswith(spec.DROPPED_QUERY_PARAMS)]
    return f"{host}{path}?{urlencode(sorted(query))}" if query else f"{host}{path}"


def normalize_query(query):
    return " ".join(query.split()).casefold()


def iter_events(path):
    """events.jsonl を 1 行ずつ dict で返す（壊れた行・読めないファイルは飛ばす）。"""
    try:
        with open(path, encoding="utf-8") as fp:
            for line in fp:
                if not line.strip():
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict) and isinstance(rec.get("payload"), dict):
                    yield rec
    except OSError:
        return


def events_path(run):
    """run の記録。会話が終わるまでは案件に無いので、host から渡された端末内の置き場から探す。"""
    placed = run / "events.jsonl"
    spool = os.environ.get(spec.RUNLOG_SPOOL_ENV)
    if placed.exists() or not spool:
        return placed
    return next(Path(spool).glob(f"*/husky+{run.name}.jsonl"), placed)


def run_chat_key(run):
    """chat_opened の行まで読んで会話の鍵を返す（他の会話の run を全部 parse しない）。"""
    for rec in iter_events(events_path(run)):
        if rec.get("event") == spec.CHAT_OPENED_EVENT:
            key = rec["payload"].get("chat_key")
            return key if isinstance(key, str) else None
    return None


def run_status(run):
    try:
        return json.loads((run / "summary.json").read_text(encoding="utf-8")).get("status")
    except (OSError, ValueError, AttributeError):
        return None


def chat_runs(project):
    base = project / spec.RUNLOG_DIR
    if not base.is_dir():
        return []
    return sorted(p for p in base.iterdir() if p.is_dir() and spec.CHAT_RUN.match(p.name))


def pick_chat(runs, argument):
    """照合する会話の鍵と、その決め方。host の環境変数 → 引数 → 走っている run（この会話プロセス）→ 最新の run。"""
    if key := os.environ.get(spec.CHAT_KEY_ENV):
        return key, "env"
    if argument:
        return argument, "argument"
    if not runs:
        return None, "no_runlog"
    running = [r for r in runs if run_status(r) == "running"]
    run = (running or runs)[-1]
    return run_chat_key(run), ("running_run" if running else "newest_run")


def collect_runlog(runs, chat_key):
    """同じ会話の run 群から、開いた URL（WebFetch 成功。正規形 → 元の URL）と検索語（WebSearch の正規形）を集める。"""
    matched, fetched, searched = [], {}, set()
    for run in runs:
        if chat_key is None or run_chat_key(run) != chat_key:
            continue
        matched.append(run)
        pending = {}
        for rec in iter_events(events_path(run)):
            p, ev = rec["payload"], rec.get("event")
            if ev == "tool_use" and isinstance(p.get("input"), dict):
                if p.get("tool") == "WebFetch" and p.get("tool_use_id") and isinstance(p["input"].get("url"), str):
                    pending[p.get("tool_use_id")] = p["input"]["url"]
                elif p.get("tool") == "WebSearch":
                    queries = p["input"].get("queries", [p["input"].get("query")])
                    if isinstance(queries, list):
                        searched.update(q for raw in queries if isinstance(raw, str) and (q := normalize_query(raw)))
            elif ev == "tool_result" and p.get("tool_use_id") in pending:
                url = pending.pop(p["tool_use_id"])
                if p.get("is_error") is False:
                    fetched.setdefault(normalize_url(url), url)
    return matched, fetched, searched


# ---- 不変則 ------------------------------------------------------------------------


def check_claims(claims, sources, questions, rep):
    """不変則 1（出典 ID）と 6（設問の充足・設問 ID の存在）。"""
    question_ids = {q["id"] for q in questions}
    answered = set()
    for c in claims:
        if c["kind"] in spec.SOURCED_KINDS:
            if not c["source_id_list"]:
                rep.fail(1, c["claim_id"], f"kind={c['kind']} なのに source_ids が空")
            for sid in c["source_id_list"]:
                if sid not in sources:
                    rep.fail(1, c["claim_id"], f"出典 {sid} が {spec.SOURCES_FILE} に無い")
        if c["question_id"] not in question_ids:
            rep.fail(6, c["claim_id"], f"設問 {c['question_id']!r} が計画に無い")
        if c["kind"] in spec.ANSWER_KINDS:
            answered.add(c["question_id"])
    for qid in question_ids - answered:
        rep.fail(6, qid, f"この設問に {'/'.join(spec.ANSWER_KINDS)} の主張が無い")


def check_sources_opened(sources, fetched, rep):
    """不変則 2。照合できなかった URL を元の形と比較用の形で返す。"""
    unmatched = []
    for sid, s in sources.items():
        if s["url"] and normalize_url(s["url"]) not in fetched:
            rep.fail(2, sid, f"この会話の RunLog に WebFetch の成功記録が無い: {s['url']}")
            unmatched.append({"source_id": sid, "url": s["url"], "normalized": normalize_url(s["url"])})
    return unmatched


def check_findings(path, claims, rep):
    """不変則 3（主張参照）と 5（必須見出し）。"""
    if not path.is_file():
        rep.fail(5, spec.FINDINGS_FILE, "報告書が無い")
        return
    text = path.read_text(encoding="utf-8")
    for h in spec.REQUIRED_HEADINGS:
        if not re.search(rf"^#{{1,6}}\s+{re.escape(h)}\s*$", text, re.MULTILINE):
            rep.fail(5, spec.FINDINGS_FILE, f"必須見出し「{h}」が無い")
    claim_ids = {c["claim_id"] for c in claims}
    for ref in sorted(set(spec.CLAIM_REF.findall(text))):
        if ref not in claim_ids:
            rep.fail(3, ref, f"報告書が参照する主張が {spec.CLAIMS_FILE} に無い")


def check_key_claims(q, need, claims, sources, rep):
    """不変則 7。設問 q の主要な主張に、summary 以外の異なる発行元が need 以上あるか。"""
    for c in claims:
        if c["question_id"] != q["id"] or c["key"] != spec.KEY_YES or c["kind"] not in spec.SOURCED_KINDS:
            continue
        publishers = {
            sources[sid]["publisher"]
            for sid in c["source_id_list"]
            if sid in sources and sources[sid]["tier"] not in spec.NON_CORROBORATING_TIERS
        }
        if len(publishers) < need:
            rep.fail(
                7,
                c["claim_id"],
                f"主要な主張の裏付けが {len(publishers)} 発行元（{'/'.join(spec.NON_CORROBORATING_TIERS)} を除く）。"
                f"{q['id']} は {q['depth']} なので {need} 発行元以上が必要",
            )


def check_paths_searched(q, paths, searched, rep):
    """不変則 8。設問 q の各パスの検索語のどれかが RunLog の WebSearch にあるか。照合できなかったものを返す。"""
    unmatched = []
    for path_ in paths:
        queries = [s["query"] for s in q["searches"] if s["path"] == path_]
        if queries and not any(normalize_query(x) in searched for x in queries):
            rep.fail(8, q["id"], f"{path_} パスの検索語が RunLog の WebSearch に無い: {queries}")
            unmatched.append({"question_id": q["id"], "path": path_, "queries": queries})
    return unmatched


def check_by_depth(questions, claims, sources, searched, rep):
    """設問ごとの深さの決まり（PROFILE）を当てる。"""
    unmatched = []
    for q in questions:
        profile = spec.PROFILE[q["depth"]]
        if profile["key_claim_min_publishers"]:
            check_key_claims(q, profile["key_claim_min_publishers"], claims, sources, rep)
        unmatched += check_paths_searched(q, profile["runlog_checked_paths"], searched, rep)
    return unmatched


# ---- 出力 ----------------------------------------------------------------------


def publish(version_dir, ok):
    """通ったときに draft/ の台帳と報告書を outputs/ へ揃える。どうしたかを返す（判定ファイルの publish）。"""
    if not ok:
        return {"status": "skipped", "reason": "violations"}
    draft, outputs = version_dir / spec.DRAFT_DIR, version_dir / spec.OUTPUTS_DIR
    pending, conflicts = [], []
    for name in spec.DELIVERABLES:
        target = outputs / name
        if not target.exists():
            pending.append(name)
        elif not target.is_file() or target.read_bytes() != (draft / name).read_bytes():
            conflicts.append(name)
    if conflicts:
        return {"status": "refused", "conflicts": conflicts}
    # 途中で失敗して 1 つだけ揃った outputs/ を残さない（work start は 1 つでもあれば納品済みと見る）。
    # 版の中の一時フォルダに複製し終えてから、同じファイルシステム内の改名で outputs/ へ移す
    staging = version_dir / f".{spec.OUTPUTS_DIR}-staging"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir()
    for name in pending:
        shutil.copy2(draft / name, staging / name)
    outputs.mkdir(exist_ok=True)
    for name in pending:
        os.replace(staging / name, outputs / name)
    staging.rmdir()
    return {"status": "copied" if pending else "already", "files": pending}


def result_path(version_dir):
    path = version_dir / f"{spec.RESULT_STEM}.json"
    n = 2
    while path.exists():
        path = version_dir / f"{spec.RESULT_STEM}-{n}.json"
        n += 1
    return path


def main():
    ap = argparse.ArgumentParser(description="desk-research の成果物を検査する")
    ap.add_argument("--version-dir", required=True, help="検査する v{n}/")
    ap.add_argument("--project", default=".", help="プロジェクトルート（RunLog の置き場。既定は cwd）")
    ap.add_argument("--chat-key", dest="chat_key", default=None, help="照合する会話の鍵（省略時は host の環境変数か走っている run の会話）")
    a = ap.parse_args()

    version_dir, project = Path(a.version_dir), Path(a.project)
    if not version_dir.is_dir():
        raise SystemExit(f"v{{n}}/ が無い: {version_dir}")
    draft = version_dir / spec.DRAFT_DIR
    rep = Report()

    questions = load_plan(version_dir / spec.PLAN_FILE, rep)
    sources = load_sources(draft / spec.SOURCES_FILE, rep)
    claims = load_claims(draft / spec.CLAIMS_FILE, rep)

    runs_all = chat_runs(project)
    chat_key, key_source = pick_chat(runs_all, a.chat_key)
    runs, fetched, searched = collect_runlog(runs_all, chat_key)

    check_claims(claims, sources, questions, rep)
    unmatched_urls = check_sources_opened(sources, fetched, rep)
    check_findings(draft / spec.FINDINGS_FILE, claims, rep)
    unmatched_searches = check_by_depth(questions, claims, sources, searched, rep)

    published = publish(version_dir, not rep.violations)
    result = {
        "ok": not rep.violations,
        "publish": published,
        "checked_at": datetime.now().isoformat(timespec="seconds"),
        "version_dir": str(version_dir),
        "questions": {q["id"]: q["depth"] for q in questions},
        "chat_key": chat_key,
        "chat_key_source": key_source,
        "runlogs": [r.relative_to(project).as_posix() if r.is_relative_to(project) else str(r) for r in runs],
        "fetched_urls": len(fetched),
        "searched_queries": len(searched),
        "rules_checked": list(ALL_RULES),
        "rules_passed": rep.passed,
        "violations": rep.violations,
        "unmatched_urls": unmatched_urls,
        "unmatched_searches": unmatched_searches,
    }
    out = result_path(version_dir)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"判定: {'OK' if result['ok'] else 'NG'}  → {out}")
    print(
        f"照合した RunLog: {len(runs)} 件（会話 {chat_key or '不明'}、決め方 {key_source}）、"
        f"開いた URL {len(fetched)}、検索 {len(searched)}"
    )
    for v in rep.violations:
        print(f"  [rule {v['rule']}] {v['id']}: {v['message']}")
    outputs = version_dir / spec.OUTPUTS_DIR
    if published["status"] == "copied":
        print(f"{spec.DRAFT_DIR}/ の {', '.join(published['files'])} を {outputs} へ揃えた（これが納品物）")
    elif published["status"] == "already":
        print(f"{outputs} は {spec.DRAFT_DIR}/ と同じ中身で揃え済み")
    elif published["status"] == "refused":
        print(
            f"{outputs} に中身の違う {', '.join(published['conflicts'])} があるので揃えない（上書きしない）。"
            "納品済みの版は書き換えず、work start で次の版を用意して --from で続ける",
            file=sys.stderr,
        )
    return 0 if result["ok"] and published["status"] != "refused" else 1


if __name__ == "__main__":
    sys.exit(main())
