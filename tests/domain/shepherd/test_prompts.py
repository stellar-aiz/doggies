"""Tests for domain/shepherd/prompts.py."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from doggies.domain.shepherd import prompts as prompts_module
from doggies.domain.shepherd.prompts import (
    chat_prompt,
    post_meeting_minutes_prompt,
    post_meeting_minutes_repair_prompt,
    pre_meeting_prompt,
)

_PROMPTS_MODULE = Path(prompts_module.__file__).resolve()

#: `_prompts/` のテンプレート実体（`README.md` は人間向け解説なので loader の対象外）。
_PROMPTS_DIR = _PROMPTS_MODULE.parent / "_prompts"
_TEMPLATES_ON_DISK = frozenset(
    path.relative_to(_PROMPTS_DIR).as_posix() for path in _PROMPTS_DIR.rglob("*.md") if path.name != "README.md"
)


def _load_call_names() -> frozenset[str]:
    """``prompts.py`` の ``_load("...")`` 実引数リテラルを ast で集める。

    「コードが読む名前」の正本をコードそのものから取るため。テストに名前一覧を写経すると、
    写経の方が古くなって検査が形骸化する。
    """
    tree = ast.parse(_PROMPTS_MODULE.read_text(encoding="utf-8"), filename=str(_PROMPTS_MODULE))
    names = set()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "_load"):
            continue
        assert node.args and isinstance(node.args[0], ast.Constant), (
            "`_load` の実引数はリテラルであること（動的だとこの検査が効かなくなる）"
        )
        names.add(node.args[0].value)
    return frozenset(names)


class TestTemplateLoading:
    """#2076 AC-2: 「コードが読む名前」と「実在するテンプレート」の対応を固定する。

    個別 prompt のテスト（下記）は loader が読む**一部**しか通らない。`repair.md` や
    直接テストの無いテンプレートが改名・移動されると、
    その経路を実際に回すまで誰も気づけない。

    **両方向を突き合わせる**のが要点。ディスクを列挙して読めるかだけ見る形にすると、
    テンプレートが消えたときに列挙結果ごと縮んで**空振りで通ってしまう**。
    """

    @pytest.mark.parametrize("name", sorted(_load_call_names()))
    def test_every_name_the_code_loads_resolves(self, name):
        """`_load("...")` が実在のテンプレートを指し、中身が空でない。 # [LOGIC]"""
        assert prompts_module._load(name).strip()

    def test_no_template_is_orphaned(self):
        """実在するテンプレートは全て `_load` から参照されている（逆方向）。 # [LOGIC]

        参照の切れたテンプレートを残すと「直したのに反映されない」調査を生む。
        """
        assert _TEMPLATES_ON_DISK, f"{_PROMPTS_DIR} にテンプレートが 1 件も無い（走査パスの誤り？）"
        assert _TEMPLATES_ON_DISK == _load_call_names()


class TestPreMeetingPrompt:
    def test_mentions_load_context_skill(self):
        result = pre_meeting_prompt()
        assert "load-context" in result

    def test_lists_pre_read_materials_explicitly(self):
        """事前読み込み対象は prompt 自身に明示する（skill 任せにしない）。

        目次は資料が増えるほど長くなるので、会議前準備では読ませない（#10）。
        """
        result = pre_meeting_prompt()
        assert "0_KeyContext/" in result
        assert "1_Communication/Minutes/" in result
        assert "ALL_INDEX" not in result

    def test_instructs_schema_compliant_json(self):
        """出力は schema 準拠 JSON のみ（free text 禁止）。"""
        result = pre_meeting_prompt()
        assert "shepherd_pre_meeting schema" in result
        for field in (
            "root_question",
            "day_one_hypothesis",
            "recent_decisions",
            "suggested_agenda",
            "position_to_agenda",
        ):
            assert field in result


class TestPostMeetingMinutesPrompt:
    def test_embeds_transcript_and_minutes_skill(self):
        result = post_meeting_minutes_prompt("会議内容")
        assert "meeting-minutes" in result
        assert "会議内容" in result

    def test_instructs_return_as_response_without_file_write(self):
        # #805: agent は議事録 Markdown を応答本文として返し、ファイルには書かない。
        result = post_meeting_minutes_prompt("x")
        assert "応答本文として返す" in result
        assert "ファイルには書き込まない" in result
        # Slack mrkdwn 整形指示は撤去済み（応答がそのまま議事録ファイルになるため）。
        assert "Slack mrkdwn" not in result

    def test_injects_charter_context_content(self):
        # #1279 (AC-1): charter/stakeholders は agent に読ませず host が中身を注入する。
        # 渡された charter_context がそのまま prompt に埋め込まれること。
        charter = "### Charter.md\nサンプル社向け新規事業\n\n### Stakeholders.md\n山田CFO"
        result = post_meeting_minutes_prompt("会議内容", charter)
        assert charter in result
        # 旧 #1109 の「agent に読ませる」プロズは残っていない。
        assert "存在すれば読み込む" not in result
        assert "存在しない場合は読み込みをスキップ" not in result

    def test_degrades_with_marker_when_charter_absent(self):
        # #1279 (AC-2): charter_context が空でも例外を投げず、欠損 marker を注入して続行する。
        result = post_meeting_minutes_prompt("x", "")
        assert "背景資料なし" in result
        # 引数省略時（後方互換）も同じ挙動。
        assert "背景資料なし" in post_meeting_minutes_prompt("x")

    def test_injects_existing_minutes_titles(self):
        # #1383: agent は自発的に Minutes/ を列挙しないため、命名規則の手本を host が注入する。
        result = post_meeting_minutes_prompt(
            "会議内容",
            "",
            ["社内PS_ビジネスモデル議論", "社内PS_新規プロダクト戦略"],
        )
        assert "- 社内PS_ビジネスモデル議論" in result
        assert "- 社内PS_新規プロダクト戦略" in result
        assert "同じ規則で H1 を付けて" in result
        # 日付は保存側が付ける。H1 に書かせると二重日付になるため明示的に禁じる。
        assert "H1 には含めないでください" in result

    def test_degrades_with_marker_when_no_existing_minutes(self):
        # #1383: 既存議事録ゼロでも欠損 marker を注入して続行する（引数省略時も同じ）。
        assert "既存議事録なし" in post_meeting_minutes_prompt("x", "", [])
        assert "既存議事録なし" in post_meeting_minutes_prompt("x")

    def test_charter_behavior_rule_not_duplicated_in_user_prompt(self):
        # #1279 (AC-5): 「解釈補助のみ・事実を足すな」の振る舞いルールは stage system_prompt が
        # 唯一の正典として持ち、user prompt (base.md) には重複させない。
        result = post_meeting_minutes_prompt("x", "### Charter.md\n背景")
        assert "解釈の補助" not in result
        assert "トランスクリプトに無い事実を議事録本文" not in result


# ---------------------------------------------------------------------------
# Refactor regression: `_prompts/` 外出し前後で戻り値文字列が完全一致することを保証する。
# 期待値は refactor 前 (Python 文字列リテラル直書き) の戻り値スナップショット。
# テンプレート編集で意図せず instruction が変わった場合に検出する。
# ---------------------------------------------------------------------------


_EXPECTED_PRE_MEETING = (
    "会議を開始します。まず、プロジェクトのコンテキストを把握してください。\n\n"
    "【読み込む資料】以下の資料を読み込んでください:\n"
    "1. `0_KeyContext/` 配下の全ファイル\n"
    "2. `1_Communication/Minutes/` とその下位フォルダの過去 7 日分の議事録（ファイル名 `YYYYMMDD_*.md` で判定。"
    "該当ゼロなら直近 1 本）\n\n"
    "読み込み手順は `load-context` スキルに従ってください。\n\n"
    "【出力形式】回答は shepherd_pre_meeting schema "
    "に準拠した JSON のみを出力してください。"
    "JSON 以外のテキスト・コードブロック括りは含めないでください。"
    "フィールドは 5 つ（件数・文字数は出力形式の説明にある目安に従う）:\n\n"
    "- `root_question`: プロジェクトの中核の問い（1 件・一文）\n"
    "- `day_one_hypothesis`: 現時点での Day 1 Answer。"
    "情報不足でも仮説として言い切る。並列の対立仮説があれば追加\n"
    "- `recent_decisions`: 過去 7 日の決定事項。"
    "インパクトの大きい順。同テーマは統合して 1 件にする\n"
    "- `suggested_agenda`: このミーティングで**解くべき問い**。"
    "**問い形式（疑問文）** で書く\n"
    "- `position_to_agenda`: 各 `suggested_agenda` に対する現時点の position"
    "（**suggested_agenda と同じ件数・配列の i 番目同士が対応**）。"
    "**あえて白黒つける**（曖昧化禁止）。"
    '各要素は `{"position": string (一文), "reasons": [string]}`'
)

_EXPECTED_POST_MEETING_BASE = (
    "会議が終了しました。以下の完全なトランスクリプトを使って、議事録を生成してください。\n\n"
    "【背景資料（プロジェクト文脈）】\n"
    "(背景資料なし — トランスクリプトのみで作成)\n\n"
    "【既存議事録の H1 タイトル（日付降順・最大 10 件）】\n"
    "(既存議事録なし — スキルのデフォルト規則で命名する)\n\n"
    "【案件ですでに使われている話題（議事録・作業・データの目次から）】\n"
    "(既存の話題を取得できず — 必要に応じて名前を付ける)\n\n"
    "`meeting-minutes` スキルのフォーマット・ルールに厳密に従って"
    "議事録 Markdown を生成してください。\n\n"
    "議事録の H1 見出しは保存時にそのままファイル名へ転写されます。"
    "上記の既存タイトルから命名規則（会議種別の接頭辞・区切り文字・言語・粒度）を読み取り、"
    "**同じ規則で H1 を付けて**ください。日付は保存時に付与されるため "
    "**H1 には含めないでください**（詳細はスキルの「ファイル名の規則」）。\n\n"
    "出力方法（厳守）:\n"
    "- 生成した議事録 Markdown の**全文を、そのまま応答本文として返す**こと。"
    "**ファイルには書き込まない**（保存は別途行われます）。\n"
    "- 議事録本文の直後に、区切り行 `<!-- MINUTES:SUMMARY -->` を単独行で出力し、続けて"
    "要約を出力すること。要約は次の 4 行をこの順で、各行を固定ラベルで始めて書く: "
    "`背景: …`（どんな背景の会議か）/ `トピック: …`（何について話したか）/ "
    "`議論の流れ: …`（議論がどう進んだか）/ `結論: …`（何が決まった・残ったか）。"
    "ラベルの表記は変えず、行を増やしたり減らしたりしない。**各欄は 100 文字以内**で書く。"
    "要約は議事録ファイルには含めない（区切りより前だけがファイルになる）。\n"
    "- 要約の後ろに、区切り行 `<!-- MINUTES:FIELDS -->` を単独行で出力し、続けて 1 行の JSON "
    '`{"participants": ["…"], "topics": ["…"]}` を出力すること。`participants` は会議の参加者の名前、'
    "`topics` はこの会議で話し合った話題（短い名詞。**5 個まで、1 つ 50 字まで**）を、それぞれ文字列の配列で書く。"
    "話題が上の「案件ですでに使われている話題」のどれかに当たるなら、その名前を一字も変えずにそのまま使い、"
    "当たらないときだけ新しい名前を付ける。上限を超えると話題は 1 つも保存されない。"
    "トランスクリプトから特定できないものは推測で埋めず空の配列 `[]` にする。"
    "この JSON は議事録ファイルには含めない（保存時に機械が議事録の先頭へタグとして付ける）。"
    "議事録本文の先頭に `---` で囲んだタグ（frontmatter）は書かない。\n"
    "- 議事録本文・要約とも装飾やコードフェンスで囲まず、クリーンな Markdown のみを返すこと。"
    "前置き・後置きの説明文は付けない。\n\n"
    "[FULL TRANSCRIPT]\nDUMMY_FULL"
)


class TestRefactorRegression:
    """`_prompts/` 外出し前後の戻り値同一性を保証する。"""

    def test_chat_prompt_uses_only_present_input(self):
        prompt = chat_prompt("Q")
        assert "質問: Q" in prompt
        for missing in ("助言履歴", "in-meeting advice", "pre-meeting で読み込んだ", "直近の会議トランスクリプト"):
            assert missing not in prompt

    def test_pre_meeting_prompt_matches_pre_refactor_snapshot(self):
        assert pre_meeting_prompt() == _EXPECTED_PRE_MEETING

    def test_post_meeting_minutes_prompt_matches_snapshot(self):
        # #805: agent は議事録 Markdown を応答本文として返す（ファイル書き込みなし）。
        actual = post_meeting_minutes_prompt("DUMMY_FULL")
        assert actual == _EXPECTED_POST_MEETING_BASE


class TestMinutesSummaryRule:
    """#2196 AC-19: 要約の出力規約 3 か所が同じ 4 ラベル・各 100 字以内を指示し、機械のラベルと一致する。"""

    def test_three_sources_share_labels_and_limit(self):
        from doggies.assets import CORE_DIR
        from doggies.domain.shepherd.parsers import MINUTES_SUMMARY_LABELS

        prompts_dir = Path(__file__).resolve().parents[3] / "src" / "doggies" / "domain" / "shepherd" / "_prompts"
        sources = {
            "stage": (CORE_DIR / "dogs" / "shepherd" / "post-meeting.md").read_text(encoding="utf-8"),
            "base": (prompts_dir / "post-meeting" / "base.md").read_text(encoding="utf-8"),
            "repair": (prompts_dir / "post-meeting" / "repair.md").read_text(encoding="utf-8"),
        }
        for name, text in sources.items():
            for label in MINUTES_SUMMARY_LABELS:
                assert f"`{label}: …`" in text, (name, label)
            assert "**各欄は 100 文字以内**" in text, name
            assert "番号付き箇条書き" not in text, name

    def test_three_sources_share_fields_block(self):
        """#3202・Issue #92: 参加者・話題の区切りとキーが 3 か所で同じで、機械の区切り・キー（宣言）と一致する。"""
        from doggies.assets import CORE_DIR
        from doggies.domain.shepherd.parsers import minutes_field_keys
        from doggies.domain.shepherd.session import _FIELDS_DELIM

        sources = {
            "stage": (CORE_DIR / "dogs" / "shepherd" / "post-meeting.md").read_text(encoding="utf-8"),
            "base": post_meeting_minutes_prompt("DUMMY_FULL"),
            "repair": post_meeting_minutes_repair_prompt(),
        }
        for name, text in sources.items():
            assert f"`{_FIELDS_DELIM}`" in text, name
            assert '{"participants": ["…"], "topics": ["…"]}' in text, name
            for key in minutes_field_keys():
                assert f"`{key}`" in text, (name, key)
