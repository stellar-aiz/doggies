"""``doctor doberman`` の、議事録からの案件理解（``catchup``、Issue #274）の RunLog の読み方。

- ``onboard_finished``: 初回調査の結果。created は足りなかった基本文脈をすべて作成、partially_created は一部だけ作成、
  no_confirmed は確証のある情報が無く未作成（後の 2 つは次の実行で残りを調べ直す）。already_exists は 2 つとも
  あるので調査を省略。no_minutes は資料待ち。incomplete は何も作らず再試行可で、
  理由は ``gaps``（unread_minutes は未読、unverified_context は未照合、input_changed は入力変更、
  followup_failed は追加調査の生成の失敗）。
  生成・読取失敗は catchup_finished、
  busy は整備か初回調査と競合、lock_failed は排他失敗、read_failed は既にある基本文脈の読取失敗（理由は
  context_file_operation）、write_failed は作成の失敗（理由は次の行）。#292 より前の記録は proposed・needs_review・
  no_change（表示済み）と already_shown（省略）を持ち、read_failed・write_failed は onboard.json のもの。
- ``onboard_file``: 足りなかったファイル ``path`` ごとの結果。``outcome`` は created・no_confirmed・failed。
  failed の ``reason`` は conflict（調査の間に手で作られたので残した）か書き込みの失敗の名前。``confirmed`` は自動で
  書ける提案の件数、``inferred``（推定）・``undecided``（未決）・
  ``conflict``（食い違いの問いと同じ箇所が根拠）は保留の件数
- ``onboard_approval``: 作れたファイルについて保留した提案 ``held`` 件の承認。``outcome`` は answered（承認は
  ``approved`` 件）・not_terminal（端末でないので聞かない）・interrupted（中断。反映なし）・input_changed（聞く間に
  議事録が変わり反映なし）・write_failed（ファイルが変わったか書けない。理由は context_file_operation）。
  後の 2 つは失敗の理由が approval_failed になる。行が無ければ聞く提案が無い
- ``catchup_started``: 期間の日数 ``days``、期間ごとの件数の上限 ``limit``、``backend``
- ``catchup_selected``: 選んだ件数 ``count`` と場所 ``paths``。``status`` は ``ok``・``partially_unreadable``・
  ``no_minutes``・``all_unreadable``
- ``catchup_not_selected``: 選ばなかったものを理由ごとに 1 行。``reason`` は ``out_of_range``（期間の外）・
  ``over_limit``（件数の上限）・``undated``（名前に日付が無い）・``unreadable``（読めない議事録）・
  ``unreadable_folder``（中を一覧できないフォルダ）。読めなかった理由は ``detail``（例外の型か ``minutes_too_large``）
- ``key_context_size``: 照合した基本文脈。``unreadable`` があれば未照合のまま続けた
- ``catchup_input_changed``: 生成の間に変わった（``reason`` が ``changed``）か、読み直せなかった資料。作り直さない
- ``catchup_followup``: 確認事項の答えを未読の議事録から探した結果（``onboard`` だけ、Issue #289）。``outcome`` は
  ``added``（加えて生成し直した）・``no_candidates``（未読が無い）・``no_questions``（確認事項が無い）・``no_terms``（使える
  検索語が無い）・``no_match``（一致なし。読めなかったものは次の行）・``too_large``（一致したが入力の上限に収まらない）。
  ``candidates`` は未読の件数、``proposals``・``questions`` は加える前の結果の件数、``count``・``paths`` は加えた議事録
- ``catchup_followup_skipped``: 加えなかった議事録を理由ごとに 1 行。``over_limit``・``too_large`` は予算による打ち切り
  で、未完了にしない。``unreadable`` は未検討で、``gaps`` に unread_minutes が立つ
- ``catchup_followup_failed``: 加えた後の生成の失敗。``reason`` などは ``catchup_finished`` の生成の失敗と同じ。結果は
  加える前のもの
- ``catchup_finished``: 終わり方 ``outcome``。``proposed``・``needs_review``・``no_change`` は件数 ``proposals``・
  ``questions``・``stale``（変わった資料）を持つ。``no_minutes`` は資料なし。``all_unreadable`` と
  ``generation_failed`` は失敗に数える。生成の失敗の ``reason`` は ``input_too_large``（``input_bytes`` と
  ``limit_bytes``）・``timeout``・``call_failed``（``detail`` は例外の型）・``provider_limit``・
  ``provider_rate_limited`` と、応答の不採用（破れた場所は ``place``）。行の指定の誤りは
  ``unknown_source``（その番号の資料が無い）・``wrong_source``（今の記述が項目のファイルを、根拠が議事録を指していない）・
  ``line_out_of_range``（行が資料の外）・``reversed_lines``（開始が終了より後）・``blank_quote``（空白だけの行）。AI が
  指定した ``source``（基本文脈、議事録の順の通し番号）・``start_line``・``end_line`` と、その資料の行数
  ``line_count``・場所 ``path`` を持つ（``unknown_source`` は資料が無いので後の 2 つを持たない）。ほかは
  ``missing_evidence``（根拠が足りない）・``blank_text``・``invalid_output``（形の誤り）

``catchup_finished`` が無ければ途中で止まっている。LLM の応答は原文の引用を含むので ``events.jsonl`` にも書かず、
落とした欄の名前だけが ``omitted`` に残る。
"""

from __future__ import annotations

#: 生成の失敗が持つ数（``tagging.Failed.fields``）。
_FAILURE_NUMBERS = (
    "input_bytes",
    "limit_bytes",
    "waited_seconds",
    "limit_seconds",
    "source",
    "start_line",
    "end_line",
    "line_count",
)
# 形は ``doctor._VOCABULARY`` と同じ。失敗は ``mark_failed`` の理由で数えるので、ここでは数えない。
VOCABULARY: dict[str, tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...], bool]] = {
    "catchup_started": (("backend",), ("days", "limit"), (), False),
    "onboard_finished": (("outcome", "detail", "gaps"), (), (), False),
    "onboard_file": (("outcome", "reason"), ("confirmed", "inferred", "undecided", "conflict"), (), False),
    "onboard_approval": (("outcome",), ("held", "approved"), (), False),
    "catchup_selected": (("status",), ("count",), (), False),
    "catchup_not_selected": (("reason", "detail"), ("count",), (), False),
    "catchup_input_changed": (("reason",), (), (), False),
    "catchup_followup": (("outcome",), ("limit", "candidates", "proposals", "questions", "count"), (), False),
    "catchup_followup_skipped": (("reason", "detail"), ("count",), (), False),
    "catchup_followup_failed": (("reason", "detail"), _FAILURE_NUMBERS, (), False),
    "catchup_finished": (
        ("outcome", "reason", "detail"),
        ("proposals", "questions", "stale", *_FAILURE_NUMBERS),
        (),
        False,
    ),
}
#: project からの相対パスのまま写すフィールド（``doctor._RELATIVE_PATHS`` に足す）。``place`` は応答の中の場所。
RELATIVE_PATHS: dict[str, tuple[str, tuple[str, ...]]] = {
    "onboard_file": ("", ("path",)),
    "catchup_selected": ("", ("paths",)),
    "catchup_not_selected": ("", ("paths",)),
    "catchup_input_changed": ("", ("path",)),
    "catchup_followup": ("", ("paths",)),
    "catchup_followup_skipped": ("", ("paths",)),
    "catchup_followup_failed": ("", ("place", "path")),
    "catchup_finished": ("", ("place", "path")),
}
