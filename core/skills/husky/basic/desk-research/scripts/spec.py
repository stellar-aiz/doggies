#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""desk-research の書式の正本（#2630）。

台帳の列・計画の項目・報告書の必須見出し・語彙・不変則・Light / Deep の差は、ここだけが定義する。
`init.py`（雛形を作る）と `check.py`（不変則を検査する）が同じ定義を読むので、雛形と検査が
ずれない。`SKILL.md` にはこの内容を書き写さない（書いてあるのに検査されない型を作らないため）。
依存は標準ライブラリのみ。
"""

import re

# ---- 置き場（v{n}/ からの相対） ---------------------------------------------

PLAN_FILE = "research-plan.toml"
DRAFT_DIR = "draft"  # 書きかけの台帳と報告書。check.py が通ったときだけ OUTPUTS_DIR へ揃える（#80）
OUTPUTS_DIR = "outputs"  # 検査を通った台帳と報告書だけ（work start はここの有無で納品済みを見る）
SOURCES_FILE = "sources.csv"
CLAIMS_FILE = "claims.csv"
FINDINGS_FILE = "findings.md"
DELIVERABLES = (SOURCES_FILE, CLAIMS_FILE, FINDINGS_FILE)  # draft/ で書き、outputs/ へ揃えるもの
RESULT_STEM = "check-result"  # check-result.json、2 回目以降は check-result-2.json …（上書きしない）

# ---- ID -----------------------------------------------------------------

QUESTION_ID = re.compile(r"^Q-\d{3,}$")
SOURCE_ID = re.compile(r"^S-\d{3,}$")
CLAIM_ID = re.compile(r"^C-\d{3,}$")
CLAIM_REF = re.compile(r"\[(C-\d{3,})\]")  # findings.md 本文の主張参照
SOURCE_IDS_SEP = ";"  # claims.csv の source_ids は "S-001;S-002"

# ---- 台帳の列と語彙 -------------------------------------------------------

SOURCE_COLUMNS = ("source_id", "url", "title", "publisher", "tier", "published_date", "retrieved_date")
CLAIM_COLUMNS = ("claim_id", "question_id", "claim", "kind", "source_ids", "key", "note")

TIERS = {
    "official": "公式統計・官公庁・国際機関",
    "filing": "企業の法定開示・IR",
    "research": "調査会社・業界団体・研究機関",
    "media": "報道",
    "summary": "まとめ・解説記事（元記事の言い換え。裏付けの数に数えない）",
    "other": "上のどれでもない",
}
NON_CORROBORATING_TIERS = ("summary",)

KINDS = {
    "fact": "出典にそのまま書いてある事実",
    "estimate": "数字・規模・増減の見積もり",
    "calculation": "出典の数字から自分で計算した値",
    "opinion": "出典の意見・見解",
    "gap": "探したが見つからなかったこと（出典は空でよい）",
}
SOURCED_KINDS = ("fact", "estimate", "calculation")  # 出典 ID が必須
ANSWER_KINDS = SOURCED_KINDS + ("gap",)  # 設問が「答えられた」と数える種類

KEY_YES, KEY_NO = "yes", "no"  # 主要な主張か
KEY_VALUES = (KEY_YES, KEY_NO)
UNKNOWN_DATE = "不明"  # published_date にだけ許す

# ---- 計画（research-plan.toml） -------------------------------------------

SEARCH_PATHS = {
    "main": "主パス（設問に直接答える検索）",
    "primary": "一次情報パス（公式統計・法定開示・規制当局）",
    "counter": "反証パス（逆の結論・否定するデータを探す）",
}

# 設問ごとの深さの違いはここだけ。不変則 1〜6 は深さによらず共通。
#   required_paths         計画に検索語を書くパス（無ければ書式違反）
#   runlog_checked_paths   その検索が RunLog の WebSearch に 1 件以上あることを求めるパス（不変則 8）
#   key_claim_min_publishers  主要な主張に必要な、summary 以外の異なる発行元の数（不変則 7。0 なら検査しない）
PROFILE = {
    "light": {"required_paths": ("main",), "runlog_checked_paths": (), "key_claim_min_publishers": 0},
    "deep": {
        "required_paths": ("main", "primary", "counter"),
        "runlog_checked_paths": ("primary", "counter"),
        "key_claim_min_publishers": 2,
    },
}
DEPTHS = tuple(PROFILE)
DEFAULT_DEPTH = "light"

PLAN_TOP_KEYS = ("title", "depth", "questions")
QUESTION_KEYS = ("id", "text", "expected_facts", "candidate_sources", "depth", "searches")
QUESTION_REQUIRED_KEYS = ("id", "text", "expected_facts", "searches")
SEARCH_KEYS = ("path", "query")

# ---- 報告書（findings.md） --------------------------------------------------

REQUIRED_HEADINGS = ("設問への回答", "矛盾・相違", "分からなかったこと")

# ---- 不変則（check.py が検査する。番号は Issue #2630 のもの） ------------------------

FORMAT_RULE = "format"  # 列・語彙・ID の形・計画の項目
RULES = {
    1: f"{'/'.join(SOURCED_KINDS)} の主張は出典 ID を 1 つ以上持ち、すべて {SOURCES_FILE} にある",
    2: f"{SOURCES_FILE} の URL は、同じ会話の RunLog で WebFetch が成功している",
    3: f"{FINDINGS_FILE} の [C-xxx] はすべて {CLAIMS_FILE} にある",
    4: f"出典の published_date と retrieved_date が空でない（発行日は「{UNKNOWN_DATE}」を許す）",
    5: f"{FINDINGS_FILE} に必須見出し「{'」「'.join(REQUIRED_HEADINGS)}」がある",
    6: f"計画の全設問に {'/'.join(ANSWER_KINDS)} の主張が 1 つ以上あり、主張の設問 ID は計画にある",
    7: f"deep の設問: key={KEY_YES} の主張は {'/'.join(NON_CORROBORATING_TIERS)} 以外で発行元の異なる出典を"
    f" {PROFILE['deep']['key_claim_min_publishers']} つ以上持つ",
    8: f"deep の設問: {' と '.join(PROFILE['deep']['runlog_checked_paths'])} の検索が RunLog の WebSearch に各 1 件以上ある",
}

# ---- RunLog（照合先） --------------------------------------------------------

RUNLOG_DIR = ".doggies/logs/husky"
CHAT_RUN = re.compile(r"^\d{8}-\d{6}-chat(?:-\d+)?$")  # husky chat の RunLog（1 会話プロセス = 1 run）
RUNLOG_SPOOL_ENV = "DOGGIES_RUNLOG_SPOOL"  # 実行中の run の記録の置き場。会話が終わると RUNLOG_DIR へ移る
CHAT_OPENED_EVENT = "chat_opened"  # 会話の鍵（payload.chat_key）を載せる行
CHAT_KEY_ENV = "DOGGIES_CHAT_KEY"  # host（husky chat）がこの会話の鍵を子へ渡す
DROPPED_QUERY_PARAMS = ("utm_",)  # 前方一致で落とすクエリ引数


def vocabulary_text():
    """init.py が利用者（LLM）へ示す語彙と決まり。計画ファイルのコメントにも同じ文を入れる。"""
    lines = [
        f"sources.csv の列: {', '.join(SOURCE_COLUMNS)}",
        "  tier: " + " / ".join(f"{k}={v}" for k, v in TIERS.items()),
        f"  published_date は不明なら「{UNKNOWN_DATE}」、retrieved_date は開いた日（どちらも空にしない）",
        f"claims.csv の列: {', '.join(CLAIM_COLUMNS)}",
        "  kind: " + " / ".join(f"{k}={v}" for k, v in KINDS.items()),
        f"  source_ids は「{SOURCE_IDS_SEP}」区切り（例 S-001{SOURCE_IDS_SEP}S-002）。{'/'.join(SOURCED_KINDS)} は 1 つ以上必須",
        f"  key: {' / '.join(KEY_VALUES)}（設問の答えを支える主要な主張なら {KEY_YES}）",
        f"research-plan.toml: depth は {' / '.join(DEPTHS)}（設問ごと。無ければ計画全体の値）、"
        f"searches[].path は {' / '.join(SEARCH_PATHS)}",
    ]
    for depth, profile in PROFILE.items():
        lines.append(
            f"  {depth} の設問: 計画に {'・'.join(profile['required_paths'])} の検索語"
            + (
                f"。{'・'.join(profile['runlog_checked_paths'])} の検索は実際に投げること"
                if profile["runlog_checked_paths"]
                else ""
            )
            + (
                f"。key={KEY_YES} の主張は {'/'.join(NON_CORROBORATING_TIERS)} 以外の "
                f"{profile['key_claim_min_publishers']} 発行元以上"
                if profile["key_claim_min_publishers"]
                else ""
            )
        )
    lines.append(
        f"findings.md: 見出し「{'」「'.join(REQUIRED_HEADINGS)}」は消さない（空なら「なし」）。"
        "本文の主張には [C-001] の形で主張 ID を付ける"
    )
    return "\n".join(lines)
