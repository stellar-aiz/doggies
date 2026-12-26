"""desk-research 同梱スクリプトの回帰テスト（#2630）。

`check.py` が不変則の破れを非 0 終了で止めること、RunLog との照合（同じ会話・URL の正規化・
取得失敗）、Light / Deep の差が設問ごとに当たること、`init.py` と `check.py` が同じ定義を
読むことを固定する。スクリプトは本番と同じ経路（subprocess）で叩く。
"""

from __future__ import annotations

import csv
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from doggies.services.runlog_spool import SPOOL_ENV, entry_name

REPO_ROOT = Path(__file__).resolve().parents[2]
SKILL_DIR = REPO_ROOT / "core" / "skills" / "husky" / "basic" / "desk-research"
SCRIPTS = SKILL_DIR / "scripts"
CHECK = SCRIPTS / "check.py"
INIT = SCRIPTS / "init.py"

URL_A = "https://www.stat.go.jp/data/a/index.html"
URL_B = "https://example.com/report/2026"
URL_C = "https://media.example.jp/news/123"


def load_script(name: str):
    """同梱スクリプト（``spec`` / ``check``）をモジュールとして読み込む。"""
    s = importlib.util.spec_from_file_location(f"desk_research_{name}", SCRIPTS / f"{name}.py")
    assert s is not None and s.loader is not None
    module = importlib.util.module_from_spec(s)
    # スキルのツリーに __pycache__ を作らない（install の内容ハッシュが揺れ、配送先に生成物が混ざる）
    previous, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        s.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


SPEC = load_script("spec")


def test_codex_actions_and_fetch_receipts_reach_checker(tmp_path):
    from openai_codex.generated.v2_all import McpToolCallThreadItem, WebSearchThreadItem

    from doggies.commands.husky.stages import HUSKY_CHAT
    from doggies.commands.husky.chat import _ChatStageContext
    from doggies.services.llm.backend.codex import CodexBackend
    from doggies.services.runlog import RunLog

    ctx = _ChatStageContext(
        cwd=tmp_path, spec=HUSKY_CHAT, backend_name="codex", resume_session_id=None, opened_dirs=(), chat_key="research"
    )
    assert ctx.external_tool() is not None
    backend = CodexBackend(spec=HUSKY_CHAT, ctx=ctx)
    with RunLog(cwd=tmp_path, dog="husky", run_kind="chat") as log:
        log.event_sync(SPEC.CHAT_OPENED_EVENT, stage="chat-host", chat_key="research")

        def record(item, phase="both"):
            backend._record_item(item, runlog=log, stage="chat", tool_uses=[], tool_results=[], phase=phase)

        search = {"type": "webSearch", "id": "s", "query": ""}
        record(WebSearchThreadItem.model_validate(search), "started")
        record(
            WebSearchThreadItem.model_validate(
                {
                    **search,
                    "action": {"type": "search", "queries": ["First", "Second", "", "  "]},
                    "results": [{"url": URL_C}],
                }
            ),
            "completed",
        )
        record(
            WebSearchThreadItem.model_validate(
                {
                    **search,
                    "id": "open",
                    "action": {"type": "openPage", "url": URL_B},
                }
            )
        )
        for suffix, status, receipt in [
            ("ok", "completed", {"url": URL_A, "body": "evidence", "status": 200}),
            ("failed", "failed", {"url": URL_B, "body": "error", "status": 404}),
            ("unknown", "completed", None),
        ]:
            url = URL_A if suffix == "ok" else URL_B
            record(
                McpToolCallThreadItem.model_validate(
                    {
                        "type": "mcpToolCall",
                        "id": suffix,
                        "server": "doggies_research",
                        "tool": "fetch_page",
                        "arguments": {"url": url},
                        "status": status,
                        "result": {"content": [{"type": "text", "text": "preview"}], "structuredContent": receipt},
                    }
                )
            )
    check = load_script("check")
    _, fetched, searched = check.collect_runlog([log.dir], "research")
    assert fetched == {check.normalize_url(URL_A): URL_A}
    assert searched == {check.normalize_query(q) for q in ("First", "Second")}


def test_only_blank_queries_count_as_zero(tmp_path):
    run = write_run(tmp_path, "one", chat_key="blank", searched=("", " \t ", "　"))
    _, _, searched = load_script("check").collect_runlog([run], "blank")
    assert searched == set()


# ---- fixture builders ----------------------------------------------------------


def _event(event: str, stage: str = "chat", **payload: object) -> str:
    return json.dumps(
        {"ts": "2026-10-21T10:00:00.000", "level": "info", "stage": stage, "event": event, "payload": payload}
    )


def write_run(
    project: Path,
    name: str,
    *,
    chat_key: str,
    fetched_ok: tuple[str, ...] = (),
    fetched_err: tuple[str, ...] = (),
    searched: tuple[str, ...] = (),
    status: str = "completed",
) -> Path:
    run = project / ".doggies" / "logs" / "husky" / name
    run.mkdir(parents=True)
    lines = [_event(SPEC.CHAT_OPENED_EVENT, stage="chat-host", chat_key=chat_key)]
    for i, url in enumerate(fetched_ok + fetched_err):
        tid = f"toolu_{name}_{i}"
        lines.append(_event("tool_use", tool="WebFetch", tool_use_id=tid, input={"url": url, "prompt": "x"}))
        lines.append(_event("tool_result", tool_use_id=tid, is_error=url in fetched_err, content_preview=""))
    for i, q in enumerate(searched):
        lines.append(_event("tool_use", tool="WebSearch", tool_use_id=f"toolu_s_{name}_{i}", input={"query": q}))
    (run / "events.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (run / "summary.json").write_text(json.dumps({"status": status}), encoding="utf-8")
    return run


def plan_toml(questions: list[dict], depth: str = "light") -> str:
    out = [f'title = "t"\ndepth = "{depth}"\n']
    for q in questions:
        out.append(f'[[questions]]\nid = "{q["id"]}"\ntext = "{q.get("text", "問い")}"\nexpected_facts = ["規模"]\n')
        if "depth" in q:
            out.append(f'depth = "{q["depth"]}"\n')
        for path, query in q.get("searches", [("main", "main query")]):
            out.append(f'[[questions.searches]]\npath = "{path}"\nquery = "{query}"\n')
    return "\n".join(out)


def source(
    sid: str, url: str, publisher: str = "総務省", tier: str = "official", published: str = "2026-01-01"
) -> dict:
    return {
        "source_id": sid,
        "url": url,
        "title": "t",
        "publisher": publisher,
        "tier": tier,
        "published_date": published,
        "retrieved_date": "2026-10-21",
    }


def claim(cid: str, qid: str, source_ids: str, kind: str = "fact", key: str = "yes") -> dict:
    return {
        "claim_id": cid,
        "question_id": qid,
        "claim": "c",
        "kind": kind,
        "source_ids": source_ids,
        "key": key,
        "note": "",
    }


FINDINGS_OK = "".join(
    f"## {h}\n\n{body}\n\n" for h, body in zip(SPEC.REQUIRED_HEADINGS, ("[C-001]", "なし", "なし"), strict=True)
)


def write_version(
    tmp_path: Path,
    *,
    plan: str,
    sources: list[dict],
    claims: list[dict],
    findings: str = FINDINGS_OK,
    name: str = "v1",
) -> Path:
    return fill_version(tmp_path / "3_Work" / "20261021_1000_調査" / name, plan, sources, claims, findings)


def fill_version(version: Path, plan: str, sources: list[dict], claims: list[dict], findings: str) -> Path:
    """版に計画と ``draft/`` の台帳・報告書を書く（``work start`` が作った空の ``outputs/`` があってもよい）。"""
    draft = version / SPEC.DRAFT_DIR
    draft.mkdir(parents=True, exist_ok=True)
    (version / SPEC.PLAN_FILE).write_text(plan, encoding="utf-8")
    for file, columns, rows in (
        (SPEC.SOURCES_FILE, SPEC.SOURCE_COLUMNS, sources),
        (SPEC.CLAIMS_FILE, SPEC.CLAIM_COLUMNS, claims),
    ):
        with open(draft / file, "w", encoding="utf-8", newline="") as fp:
            w = csv.DictWriter(fp, fieldnames=list(columns))
            w.writeheader()
            w.writerows(rows)
    (draft / SPEC.FINDINGS_FILE).write_text(findings, encoding="utf-8")
    return version


def run_check(
    version: Path, project: Path, chat_key: str | None = "sk-1", env_key: str | None = None
) -> tuple[subprocess.CompletedProcess[str], dict]:
    argv = [sys.executable, "-I", str(CHECK), "--version-dir", str(version), "--project", str(project)]
    if chat_key is not None:
        argv += ["--chat-key", chat_key]
    env = {k: v for k, v in os.environ.items() if k != SPEC.CHAT_KEY_ENV}
    if env_key is not None:
        env[SPEC.CHAT_KEY_ENV] = env_key
    r = subprocess.run(argv, capture_output=True, text=True, env=env)
    results = sorted(version.glob(f"{SPEC.RESULT_STEM}*.json"), key=lambda p: p.stat().st_mtime_ns)
    assert results, r.stderr
    return r, json.loads(results[-1].read_text(encoding="utf-8"))


def rules(result: dict) -> set[object]:
    return {v["rule"] for v in result["violations"]}


def ids(result: dict, rule: object) -> set[str]:
    return {v["id"] for v in result["violations"] if v["rule"] == rule}


@pytest.fixture
def project(tmp_path: Path) -> Path:
    write_run(tmp_path, "20261021-100000-chat", chat_key="sk-1", fetched_ok=(URL_A, URL_B), searched=("main query",))
    return tmp_path


# ---- AC-1 / AC-14: 主張と設問 ----------------------------------------------------


def test_fact_without_source_is_rejected(project: Path) -> None:
    """AC-1: kind=fact で source_ids が空 → 非 0、違反に claim_id。"""
    version = write_version(
        project,
        plan=plan_toml([{"id": "Q-001"}]),
        sources=[source("S-001", URL_A)],
        claims=[claim("C-001", "Q-001", "")],
    )
    r, result = run_check(version, project)
    assert r.returncode != 0
    assert ids(result, 1) == {"C-001"}
    assert "C-001" in r.stdout


@pytest.mark.parametrize("depth", ["light", "deep"])
def test_unanswered_question_and_unknown_question_id(project: Path, depth: str) -> None:
    """AC-14: 主張も gap も無い設問、計画に無い question_id → 不変則 6（Light / Deep とも）。"""
    searches = [("main", "main query"), ("primary", "p"), ("counter", "c")]
    plan = plan_toml(
        [{"id": "Q-001", "depth": depth, "searches": searches}, {"id": "Q-002", "depth": depth, "searches": searches}]
    )
    version = write_version(
        project,
        plan=plan,
        sources=[source("S-001", URL_A)],
        claims=[claim("C-001", "Q-001", "S-001"), claim("C-002", "Q-999", "S-001")],
    )
    r, result = run_check(version, project)
    assert r.returncode != 0
    assert {"Q-002", "C-002"} <= ids(result, 6)
    assert "Q-002" in r.stdout and "C-002" in r.stdout


# ---- AC-2 / AC-3: RunLog との照合 ---------------------------------------------------


def test_unopened_url_is_rejected_and_variants_match(project: Path) -> None:
    """AC-2: RunLog に無い URL は違反（source_id と URL が出る）。utm_ 付き・末尾スラッシュ違いは一致。"""
    version = write_version(
        project,
        plan=plan_toml([{"id": "Q-001"}]),
        sources=[
            source("S-001", URL_A + "?utm_source=x&utm_medium=y", publisher="総務省"),
            source("S-002", URL_B + "/", publisher="Example"),
            source("S-003", URL_C, publisher="Media", tier="media"),
        ],
        claims=[claim("C-001", "Q-001", "S-001;S-002")],
    )
    r, result = run_check(version, project)
    assert r.returncode != 0
    assert ids(result, 2) == {"S-003"}
    assert result["unmatched_urls"] == [{"source_id": "S-003", "url": URL_C, "normalized": "media.example.jp/news/123"}]
    assert "S-003" in r.stdout and URL_C in r.stdout


def test_failed_fetch_does_not_count_as_opened(tmp_path: Path) -> None:
    """AC-2: WebFetch の tool_result が is_error:true の URL は「開いた」に数えない。"""
    write_run(tmp_path, "20261021-100000-chat", chat_key="sk-1", fetched_err=(URL_A,))
    version = write_version(
        tmp_path,
        plan=plan_toml([{"id": "Q-001"}]),
        sources=[source("S-001", URL_A)],
        claims=[claim("C-001", "Q-001", "S-001")],
    )
    r, result = run_check(version, tmp_path)
    assert r.returncode != 0
    assert ids(result, 2) == {"S-001"}


def test_urls_across_turns_of_same_chat_match_but_other_chats_do_not(tmp_path: Path) -> None:
    """AC-3: 同じ会話の鍵（chat_key）の複数の run（会話プロセスの開き直し）の URL は一致、別の鍵の URL は数えない。"""
    write_run(tmp_path, "20261021-100000-chat", chat_key="sk-1", fetched_ok=(URL_A,))
    write_run(tmp_path, "20261021-100500-chat", chat_key="sk-1", fetched_ok=(URL_B,))
    write_run(tmp_path, "20261021-101000-chat", chat_key="sk-other", fetched_ok=(URL_C,))
    version = write_version(
        tmp_path,
        plan=plan_toml([{"id": "Q-001"}]),
        sources=[
            source("S-001", URL_A),
            source("S-002", URL_B, publisher="Example"),
            source("S-003", URL_C, publisher="Media", tier="media"),
        ],
        claims=[claim("C-001", "Q-001", "S-001;S-002")],
    )
    r, result = run_check(version, tmp_path)
    assert ids(result, 2) == {"S-003"}
    assert sorted(result["runlogs"]) == [
        ".doggies/logs/husky/20261021-100000-chat",
        ".doggies/logs/husky/20261021-100500-chat",
    ]


def test_chat_is_inferred_from_running_run(tmp_path: Path) -> None:
    """鍵の指定が無ければ、走っている run（この会話プロセス）の会話を照合先にする。"""
    write_run(tmp_path, "20261021-100000-chat", chat_key="sk-old", fetched_ok=(URL_B,))
    write_run(tmp_path, "20261021-100500-chat", chat_key="sk-now", fetched_ok=(URL_A,), status="running")
    version = write_version(
        tmp_path,
        plan=plan_toml([{"id": "Q-001"}]),
        sources=[source("S-001", URL_A)],
        claims=[claim("C-001", "Q-001", "S-001")],
    )
    r, result = run_check(version, tmp_path, chat_key=None)
    assert r.returncode == 0, r.stdout
    assert result["chat_key"] == "sk-now"
    assert result["chat_key_source"] == "running_run"


def test_running_chat_is_checked_before_its_events_are_placed(tmp_path: Path, monkeypatch) -> None:
    """Issue #540 AC-5: 会話の途中は案件に events.jsonl が無いので、host が渡す端末内の置き場から照合する。"""
    checker = load_script("check")
    run = write_run(
        tmp_path,
        "20261021-100000-chat",
        chat_key="k1",
        fetched_ok=("https://example.com/a",),
        searched=("市場 規模",),
        status="running",
    )
    spool = tmp_path / "session" / "digest"
    spool.mkdir(parents=True)
    (run / "events.jsonl").rename(spool / entry_name("husky", run.name))
    runs = checker.chat_runs(tmp_path)
    assert checker.collect_runlog(runs, "k1") == ([], {}, set())
    monkeypatch.setenv(SPEC.RUNLOG_SPOOL_ENV, str(spool.parent))
    assert checker.pick_chat(runs, None) == ("k1", "running_run")
    matched, fetched, searched = checker.collect_runlog(runs, "k1")
    assert matched == [run]
    assert list(fetched.values()) == ["https://example.com/a"]
    assert searched == {"市場 規模"}
    assert SPEC.RUNLOG_SPOOL_ENV == SPOOL_ENV


def test_chat_key_from_host_env_wins(tmp_path: Path) -> None:
    """host（husky chat）が環境変数で渡した鍵が、引数や走っている run より優先される。"""
    write_run(tmp_path, "20261021-100000-chat", chat_key="sk-env", fetched_ok=(URL_A,))
    write_run(tmp_path, "20261021-100500-chat", chat_key="sk-now", fetched_ok=(URL_B,), status="running")
    version = write_version(
        tmp_path,
        plan=plan_toml([{"id": "Q-001"}]),
        sources=[source("S-001", URL_A)],
        claims=[claim("C-001", "Q-001", "S-001")],
    )
    r, result = run_check(version, tmp_path, chat_key="sk-now", env_key="sk-env")
    assert r.returncode == 0, r.stdout
    assert result["chat_key_source"] == "env"
    assert result["runlogs"] == [".doggies/logs/husky/20261021-100000-chat"]


# ---- AC-4 / AC-15: Light / Deep の差 ---------------------------------------------------


def _deep_question(qid: str = "Q-001", depth: str = "deep") -> dict:
    return {
        "id": qid,
        "depth": depth,
        "searches": [("main", "main query"), ("primary", "primary query"), ("counter", "counter query")],
    }


def test_single_publisher_key_claim_passes_light_and_fails_deep(tmp_path: Path) -> None:
    """AC-4: 主要な主張が出典 1 つだけの同じ fixture が、light なら通り、deep なら不変則 7 で落ちる。"""
    write_run(
        tmp_path,
        "20261021-100000-chat",
        chat_key="sk-1",
        fetched_ok=(URL_A,),
        searched=("main query", "primary query", "counter query"),
    )
    sources, claims = [source("S-001", URL_A)], [claim("C-001", "Q-001", "S-001")]
    light = write_version(
        tmp_path, plan=plan_toml([_deep_question(depth="light")]), sources=sources, claims=claims, name="v1"
    )
    deep = write_version(
        tmp_path, plan=plan_toml([_deep_question(depth="deep")]), sources=sources, claims=claims, name="v2"
    )
    r_light, result_light = run_check(light, tmp_path)
    r_deep, result_deep = run_check(deep, tmp_path)
    assert r_light.returncode == 0, r_light.stdout
    assert result_light["rules_passed"] == result_light["rules_checked"] == ["format", 1, 2, 3, 4, 5, 6, 7, 8]
    assert r_deep.returncode != 0
    assert ids(result_deep, 7) == {"C-001"}


def test_summary_source_does_not_corroborate_in_deep(tmp_path: Path) -> None:
    """AC-4: key の主張の出典が summary 1 件＋別発行元 1 件だけの fixture は deep で落ちる。"""
    write_run(
        tmp_path,
        "20261021-100000-chat",
        chat_key="sk-1",
        fetched_ok=(URL_A, URL_B),
        searched=("primary query", "counter query"),
    )
    version = write_version(
        tmp_path,
        plan=plan_toml([_deep_question()]),
        sources=[source("S-001", URL_A), source("S-002", URL_B, publisher="まとめサイト", tier="summary")],
        claims=[claim("C-001", "Q-001", "S-001;S-002")],
    )
    r, result = run_check(version, tmp_path)
    assert r.returncode != 0
    assert ids(result, 7) == {"C-001"}


@pytest.mark.parametrize("depth", ["light", "deep"])
def test_missing_required_heading_fails(tmp_path: Path, depth: str) -> None:
    """AC-4: 必須見出し 3 つのどれかが無い findings.md は Light / Deep とも落ちる。"""
    write_run(
        tmp_path,
        "20261021-100000-chat",
        chat_key="sk-1",
        fetched_ok=(URL_A, URL_B),
        searched=("primary query", "counter query"),
    )
    version = write_version(
        tmp_path,
        plan=plan_toml([_deep_question(depth=depth)]),
        sources=[source("S-001", URL_A), source("S-002", URL_B, publisher="Example")],
        claims=[claim("C-001", "Q-001", "S-001;S-002")],
        findings="## 設問への回答\n\n[C-001]\n\n## 分からなかったこと\n\nなし\n",
    )
    r, result = run_check(version, tmp_path)
    assert r.returncode != 0
    assert rules(result) == {5}
    assert "矛盾・相違" in r.stdout


def test_mixed_depth_applies_deep_rules_only_to_deep_question(tmp_path: Path) -> None:
    """AC-15: light 側は出典 1 つ・反証パスの検索なしでも通り、deep 側だけが不変則 7・8 で落ちる。"""
    write_run(
        tmp_path,
        "20261021-100000-chat",
        chat_key="sk-1",
        fetched_ok=(URL_A, URL_B),
        searched=("main query", "primary query"),
    )
    plan = plan_toml([{"id": "Q-001", "depth": "light"}, _deep_question("Q-002")])
    version = write_version(
        tmp_path,
        plan=plan,
        sources=[source("S-001", URL_A), source("S-002", URL_B, publisher="Example")],
        claims=[claim("C-001", "Q-001", "S-001"), claim("C-002", "Q-002", "S-002")],
        findings=FINDINGS_OK.replace("[C-001]", "[C-001] [C-002]"),
    )
    r, result = run_check(version, tmp_path)
    assert r.returncode != 0
    assert ids(result, 7) == {"C-002"}
    assert ids(result, 8) == {"Q-002"}
    assert result["unmatched_searches"] == [{"question_id": "Q-002", "path": "counter", "queries": ["counter query"]}]
    assert not any(v["id"] in {"C-001", "Q-001"} for v in result["violations"])


def test_deep_passes_with_two_publishers_and_both_paths(tmp_path: Path) -> None:
    write_run(
        tmp_path,
        "20261021-100000-chat",
        chat_key="sk-1",
        fetched_ok=(URL_A, URL_B),
        searched=("main query", " Primary   query ", "counter query"),
    )
    version = write_version(
        tmp_path,
        plan=plan_toml([_deep_question()]),
        sources=[source("S-001", URL_A), source("S-002", URL_B, publisher="Example", tier="research")],
        claims=[claim("C-001", "Q-001", "S-001;S-002")],
    )
    r, result = run_check(version, tmp_path)
    assert r.returncode == 0, r.stdout
    assert result["rules_passed"] == ["format", 1, 2, 3, 4, 5, 6, 7, 8]


# ---- AC-6: 判定ファイル ---------------------------------------------------------------


def test_result_file_is_never_overwritten(project: Path) -> None:
    version = write_version(
        project,
        plan=plan_toml([{"id": "Q-001"}]),
        sources=[source("S-001", URL_A)],
        claims=[claim("C-001", "Q-001", "S-001")],
    )
    first = version / "check-result.json"
    first.write_text('{"ok": false, "marker": "keep"}', encoding="utf-8")
    r, result = run_check(version, project)
    assert r.returncode == 0, r.stdout
    assert json.loads(first.read_text(encoding="utf-8"))["marker"] == "keep"
    assert (version / "check-result-2.json").is_file()
    assert result["runlogs"] == [".doggies/logs/husky/20261021-100000-chat"]
    assert result["unmatched_urls"] == []
    assert result["ok"] is True


def test_format_violations_are_reported_with_allowed_values(project: Path) -> None:
    version = write_version(
        project,
        plan=plan_toml([{"id": "Q-001"}]),
        sources=[source("S-001", URL_A, tier="blog", published="")],
        claims=[claim("C-001", "Q-001", "S-001", kind="truth", key="true")],
    )
    r, result = run_check(version, project)
    assert r.returncode != 0
    assert ids(result, "format") == {"S-001", "C-001"}
    assert ids(result, 4) == {"S-001"}
    assert "official/filing/research/media/summary/other" in r.stdout


# ---- AC-12: init.py と check.py が同じ定義 -----------------------------------------------


def test_unknown_plan_keys_and_missing_required_paths_are_format_errors(project: Path) -> None:
    """計画の打ち間違い（知らない項目）と、深さが求めるパスの検索語の欠落は書式違反として止まる。"""
    plan = "\n".join(
        [
            'title = "t"',
            'depth = "light"',
            "[[questions]]",
            'id = "Q-001"',
            'text = "q"',
            'expected_facts = ["f"]',
            "[[questions.serches]]",
            'path = "main"',
            'query = "x"',
            "[[questions]]",
            'id = "Q-002"',
            'text = "q"',
            'expected_facts = ["f"]',
            'depth = "deep"',
            "[[questions.searches]]",
            'path = "main"',
            'query = "main query"',
        ]
    )
    version = write_version(
        project,
        plan=plan,
        sources=[source("S-001", URL_A)],
        claims=[claim("C-001", "Q-001", "S-001"), claim("C-002", "Q-002", "S-001")],
    )
    r, result = run_check(version, project)
    assert r.returncode != 0
    messages = " / ".join(v["message"] for v in result["violations"] if v["id"] == "Q-001")
    assert "serches" in messages and "main" in messages
    assert "primary" in r.stdout and "counter" in r.stdout
    assert ids(result, "format") == {"Q-001", "Q-002"}


def test_init_writes_headers_from_the_shared_definition(tmp_path: Path) -> None:
    v1 = tmp_path / "3_Work" / "20261021_1000_調査" / "v1"
    r = run_init("--version-dir", str(v1))
    assert r.returncode == 0, r.stderr
    with open(v1 / "draft" / "sources.csv", encoding="utf-8", newline="") as fp:
        assert tuple(next(csv.reader(fp))) == SPEC.SOURCE_COLUMNS
    with open(v1 / "draft" / "claims.csv", encoding="utf-8", newline="") as fp:
        assert tuple(next(csv.reader(fp))) == SPEC.CLAIM_COLUMNS
    findings = (v1 / "draft" / "findings.md").read_text(encoding="utf-8")
    for heading in SPEC.REQUIRED_HEADINGS:
        assert f"## {heading}" in findings
    plan = (v1 / "research-plan.toml").read_text(encoding="utf-8")
    assert SPEC.vocabulary_text().splitlines()[0] in plan


def test_skill_md_does_not_transcribe_the_format() -> None:
    text = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    assert ",".join(SPEC.SOURCE_COLUMNS) not in text
    assert ",".join(SPEC.CLAIM_COLUMNS) not in text
    assert "/".join(SPEC.TIERS) not in text
    assert "Light はすぐ答えが出て費用が安く、Deep は数十分かかり費用も高くなります" in text
    assert "<SKILL_DIR>/scripts/init.py" in text and "<SKILL_DIR>/scripts/check.py" in text


# ---- #76: 作業フォルダと版は work start が決め、init.py は返った版を用意するだけ ----------------


def snapshot(root: Path) -> dict[str, str]:
    """フォルダの中のパスと内容のハッシュ。フォルダ自体も載せる（何も増えていないことを見る）。"""
    if not root.exists():
        return {}
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else "<dir>"
        for p in sorted(root.rglob("*"))
    }


def run_init(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, "-I", str(INIT), *args], capture_output=True, text=True)


def work_start(project: Path, now: str, name: str = "市場調査") -> dict:
    """実物の ``work start`` で作業フォルダと版を決めて作り、返り値（CLI の JSON と同じ形）を返す。"""
    from doggies.commands.work.start import start

    return start(project, "name", name, "市場の概況", now).payload()


def version_of(project: Path, decided: dict) -> Path:
    return project / decided["folder"] / decided["version"]


def research(version: Path, questions: list[str], sources: list[dict], claims: list[dict]) -> None:
    """版に計画と台帳・報告書を書き、``outputs/`` へ揃える（検査を通って納品した状態）。"""
    fill_version(version, plan_toml([{"id": q} for q in questions]), sources, claims, FINDINGS_OK)
    (version / SPEC.OUTPUTS_DIR).mkdir(exist_ok=True)
    for name in SPEC.DELIVERABLES:
        shutil.copy2(version / SPEC.DRAFT_DIR / name, version / SPEC.OUTPUTS_DIR / name)
    (version / "check-result.json").write_text("{}", encoding="utf-8")


def continues_from(new: Path, old: Path, where: str = SPEC.OUTPUTS_DIR) -> bool:
    """新しい版の計画と ``draft/`` が、前の版の計画と ``where`` の中身と同じで、``outputs/`` は空。"""
    return (
        snapshot(new / SPEC.DRAFT_DIR) == snapshot(old / where)
        and (new / SPEC.PLAN_FILE).read_bytes() == (old / SPEC.PLAN_FILE).read_bytes()
        and ledgers(new, SPEC.OUTPUTS_DIR) == []
    )


def ledgers(version: Path, where: str) -> list[str]:
    d = version / where
    return sorted(p.name for p in d.iterdir()) if d.is_dir() else []


def test_ac1_new_research_uses_the_version_work_start_made(tmp_path: Path) -> None:
    """#76 AC-1 / #80 AC-1: work start の v1 の draft/ に雛形を置き、outputs/ は空のまま。続けて呼んでも v1。"""
    decided = work_start(tmp_path, "20261021_1000")
    assert decided["version"] == "v1" and decided["tag"] == "created"
    r = run_init("--version-dir", str(version_of(tmp_path, decided)))
    assert r.returncode == 0, r.stderr
    folder = tmp_path / decided["folder"]
    assert sorted(p.name for p in folder.iterdir()) == ["TAG.md", "v1"]
    assert sorted(p.name for p in (folder / "v1" / SPEC.DRAFT_DIR).iterdir()) == sorted(SPEC.DELIVERABLES)
    assert list((folder / "v1" / SPEC.OUTPUTS_DIR).iterdir()) == []
    assert (folder / "v1" / SPEC.PLAN_FILE).is_file()
    again = work_start(tmp_path, "20261021_1400")
    assert (again["folder"], again["version"], again["version_rule"]) == (decided["folder"], "v1", "in_progress")


def test_ac2_same_day_after_delivery_copies_the_previous_version(tmp_path: Path) -> None:
    """#76 AC-2 / #80 AC-4: 納品済みの v1 の次の v2 に、--from v1 で計画と outputs/ を draft/ へ複製する。"""
    first = work_start(tmp_path, "20261021_1000")
    v1 = version_of(tmp_path, first)
    research(v1, ["Q-001"], [source("S-001", URL_A)], [claim("C-001", "Q-001", "S-001")])
    before = snapshot(v1)
    second = work_start(tmp_path, "20261021_1400")
    assert (second["folder"], second["version"], second["version_rule"]) == (
        first["folder"],
        "v2",
        "next_after_delivered",
    )
    v2 = version_of(tmp_path, second)
    r = run_init("--version-dir", str(v2), "--from", str(v1))
    assert r.returncode == 0, r.stderr
    assert snapshot(v1) == before
    assert continues_from(v2, v1)
    assert sorted(p.name for p in v1.parent.iterdir()) == ["TAG.md", "v1", "v2"]


def test_ac3_next_day_continues_into_a_new_folder(tmp_path: Path) -> None:
    """#76 AC-3: 日をまたいだ続きは新しいフォルダの v1 に前の最大の版を複製し、前のフォルダは変わらない。"""
    first = work_start(tmp_path, "20261021_1000")
    research(version_of(tmp_path, first), ["Q-001"], [source("S-001", URL_A)], [claim("C-001", "Q-001", "S-001")])
    v2 = version_of(tmp_path, work_start(tmp_path, "20261021_1400"))
    research(
        v2,
        ["Q-001", "Q-002"],
        [source("S-001", URL_A), source("S-002", URL_B)],
        [claim("C-001", "Q-001", "S-001"), claim("C-002", "Q-002", "S-002")],
    )
    old = tmp_path / first["folder"]
    before = snapshot(old)
    nextday = work_start(tmp_path, "20261116_0900")
    assert nextday["rule"] == "new_day" and nextday["continues"] == old.name
    # Issue #91: 札には前の作業のフォルダ名ではなく、その札の ID を書く
    old_id = first["tag_id"]
    assert old_id and f'previous_work: "{old_id}"' in (tmp_path / nextday["folder"] / "TAG.md").read_text(
        encoding="utf-8"
    )
    new_v1 = version_of(tmp_path, nextday)
    r = run_init("--version-dir", str(new_v1), "--from", str(v2))
    assert r.returncode == 0, r.stderr
    assert snapshot(old) == before
    assert continues_from(new_v1, v2)


def test_ac10a_version_in_progress_is_left_as_it_is(tmp_path: Path) -> None:
    """#76 AC-10 (a): 計画と台帳・報告書がそろった版は書き換えず、終了 0。"""
    version = version_of(tmp_path, work_start(tmp_path, "20261021_1000"))
    assert run_init("--version-dir", str(version)).returncode == 0
    (version / SPEC.DRAFT_DIR / SPEC.FINDINGS_FILE).write_text("書きかけ", encoding="utf-8")
    before = snapshot(version)
    r = run_init("--version-dir", str(version))
    assert r.returncode == 0, r.stderr
    assert "作業中の版" in r.stdout
    assert snapshot(version) == before


@pytest.mark.parametrize("case", ["missing_ledger", "from_onto_a_plan", "from_without_plan", "from_missing", "same"])
def test_ac10_refuses_and_writes_nothing(tmp_path: Path, case: str) -> None:
    """#76 AC-10 (b)〜(d): 欠けた版・計画のある版への --from・計画の無い --from は 0 以外で止まり、何も書かない。"""
    first = work_start(tmp_path, "20261021_1000")
    v1 = version_of(tmp_path, first)
    research(v1, ["Q-001"], [source("S-001", URL_A)], [claim("C-001", "Q-001", "S-001")])
    target, args = version_of(tmp_path, work_start(tmp_path, "20261021_1400")), []
    if case == "missing_ledger":
        assert run_init("--version-dir", str(target)).returncode == 0
        (target / SPEC.DRAFT_DIR / SPEC.CLAIMS_FILE).unlink()
        reason = f"{SPEC.DRAFT_DIR}/{SPEC.CLAIMS_FILE}"
    elif case == "from_onto_a_plan":
        assert run_init("--version-dir", str(target)).returncode == 0
        args, reason = ["--from", str(v1)], "上書きしない"
    elif case == "from_without_plan":
        empty = v1.parent / "v9"
        (empty / SPEC.OUTPUTS_DIR).mkdir(parents=True)
        args, reason = ["--from", str(empty)], "計画のある版を渡す"
    elif case == "from_missing":
        args, reason = ["--from", str(v1.parent / "無い")], "前の版が無い"
    else:
        args, reason = ["--from", str(target)], "同じ版"
    before = snapshot(tmp_path / "3_Work")
    r = run_init("--version-dir", str(target), *args)
    assert r.returncode != 0
    assert reason in r.stderr
    assert snapshot(tmp_path / "3_Work") == before


def test_skill_md_leaves_the_folder_to_work_start_and_passes_from() -> None:
    """#76 AC-4: 作業フォルダの刻印も版も自分で作らず、work start の返り値と --from <前の版> を使う。"""
    text = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    assert "同じ作業フォルダを使い" not in text
    assert "「作業の置き場と版」" in text
    assert "work start name" in text
    assert "--version-dir {folder}/{version}" in text
    assert "--from <前の版>" in text
    assert "--work-dir" not in text


# ---- AC-7 / AC-11: 既存ファイルの変更 ------------------------------------------------------


def test_chat_md_drops_the_self_verification_rule_and_keeps_limits() -> None:
    text = (REPO_ROOT / "core" / "dogs" / "husky" / "chat.md").read_text(encoding="utf-8")
    assert "自己検証だけを目的に別のサブエージェントを増やさず" not in text
    assert "desk-research" in text
    limits = re.search(r"execution_limits:\n(.*?)\nrequires:", text, re.DOTALL)
    assert limits is not None
    assert limits.group(1) == "\n".join(
        [
            "  max_turns: 200",
            "  max_model_responses: 200",
            "  max_duration_seconds: 1800",
            "  max_cost_usd: 20",
            "  subagents:",
            "    max_depth: 1",
            "    max_concurrent: 4",
            "    max_total: 4",
        ]
    )


# ---- #80: 書きかけは draft/、検査を通った物だけを check.py が outputs/ へ揃える ------------------------


def test_ac2_passing_check_publishes_and_work_start_moves_on(project: Path) -> None:
    """#80 AC-2: 検査が通ると draft/ の 3 つが outputs/ に揃い、次の work start は v2（next_after_delivered）。"""
    decided = work_start(project, "20261021_1000")
    version = version_of(project, decided)
    fill_version(
        version, plan_toml([{"id": "Q-001"}]), [source("S-001", URL_A)], [claim("C-001", "Q-001", "S-001")], FINDINGS_OK
    )
    r, result = run_check(version, project)
    assert r.returncode == 0, r.stdout + r.stderr
    assert result["publish"] == {"status": "copied", "files": list(SPEC.DELIVERABLES)}
    assert ledgers(version, SPEC.OUTPUTS_DIR) == sorted(SPEC.DELIVERABLES)
    for name in SPEC.DELIVERABLES:
        assert (version / SPEC.OUTPUTS_DIR / name).read_bytes() == (version / SPEC.DRAFT_DIR / name).read_bytes()
    after = work_start(project, "20261021_1400")
    assert (after["folder"], after["version"], after["version_rule"]) == (
        decided["folder"],
        "v2",
        "next_after_delivered",
    )


def test_ac3_failing_check_leaves_outputs_empty(project: Path) -> None:
    """#80 AC-3: 違反で止まったら outputs/ は空のまま、次の work start も同じ版（in_progress）。"""
    decided = work_start(project, "20261021_1000")
    version = version_of(project, decided)
    fill_version(
        version, plan_toml([{"id": "Q-001"}]), [source("S-001", URL_A)], [claim("C-001", "Q-001", "")], FINDINGS_OK
    )
    r, result = run_check(version, project)
    assert r.returncode != 0
    assert result["publish"] == {"status": "skipped", "reason": "violations"}
    assert ledgers(version, SPEC.OUTPUTS_DIR) == []
    assert work_start(project, "20261021_1400")["version_rule"] == "in_progress"


def test_ac4_from_an_unfinished_version_copies_its_draft(tmp_path: Path) -> None:
    """#80 AC-4 補足: 納品物の無い（途中でやめた）前の版からは draft/ を写す。前の版は変わらない。"""
    old = version_of(tmp_path, work_start(tmp_path, "20261021_1000"))
    fill_version(
        old, plan_toml([{"id": "Q-001"}]), [source("S-001", URL_A)], [claim("C-001", "Q-001", "S-001")], FINDINGS_OK
    )
    before = snapshot(old)
    new = version_of(tmp_path, work_start(tmp_path, "20261116_0900"))
    r = run_init("--version-dir", str(new), "--from", str(old))
    assert r.returncode == 0, r.stderr
    assert snapshot(old) == before
    assert continues_from(new, old, SPEC.DRAFT_DIR)


def test_ac4_from_a_version_missing_a_ledger_is_refused(tmp_path: Path) -> None:
    """#80 AC-4 補足: 前の版の outputs/ にも draft/ にも 3 つが揃っていなければ、何も書かずに止まる。"""
    old = version_of(tmp_path, work_start(tmp_path, "20261021_1000"))
    research(old, ["Q-001"], [source("S-001", URL_A)], [claim("C-001", "Q-001", "S-001")])
    for where in (SPEC.OUTPUTS_DIR, SPEC.DRAFT_DIR):
        (old / where / SPEC.CLAIMS_FILE).unlink()
    new = version_of(tmp_path, work_start(tmp_path, "20261116_0900"))
    before = snapshot(tmp_path / "3_Work")
    r = run_init("--version-dir", str(new), "--from", str(old))
    assert r.returncode != 0 and "揃った台帳・報告書が無い" in r.stderr
    assert snapshot(tmp_path / "3_Work") == before


def test_ac5_differing_outputs_are_not_overwritten_and_same_ones_are_left(project: Path) -> None:
    """#80 AC-5: outputs/ に中身の違う同名があれば何も揃えず 0 以外。中身が同じなら揃え済みで 0。"""
    version = write_version(
        project,
        plan=plan_toml([{"id": "Q-001"}]),
        sources=[source("S-001", URL_A)],
        claims=[claim("C-001", "Q-001", "S-001")],
    )
    assert run_check(version, project)[0].returncode == 0
    r, result = run_check(version, project)
    assert r.returncode == 0 and result["publish"] == {"status": "already", "files": []}

    (version / SPEC.OUTPUTS_DIR / SPEC.FINDINGS_FILE).write_text("納品済み", encoding="utf-8")
    (version / SPEC.OUTPUTS_DIR / SPEC.CLAIMS_FILE).unlink()
    before = snapshot(version / SPEC.OUTPUTS_DIR)
    r, result = run_check(version, project)
    assert r.returncode != 0
    assert result["ok"] is True and result["publish"] == {"status": "refused", "conflicts": [SPEC.FINDINGS_FILE]}
    assert "上書きしない" in r.stderr
    assert snapshot(version / SPEC.OUTPUTS_DIR) == before


def test_ac6_skill_md_writes_in_draft_and_drops_the_turn_rule() -> None:
    """#80 AC-6: ターンをまたいで版を使い続ける特別な決まりが無く、報告書は draft/ に書く。"""
    text = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    assert "ターンをまたいでも" not in text
    assert "`v{n}/draft/findings.md` を書く" in text
    assert "`v{n}/outputs/findings.md` を書く" not in text
