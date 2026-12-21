"""ドーベルマンの文脈メンテ・確認台帳の実行を既存 RunLog から診断する（LLM 不使用、#2590）。
会話（``chat``）は終端記録と会話ロックから稼働中・終了・中断を区別する。読めない状態は未確認。
単発実行は ``summary.json`` の状態で判定する。ログ作成前の終了は対象外。
summary_status_running と summary_missing は interrupted 扱い。last_event で停止位置を示す（#3257）。
``patrol``・``tag``・``bury`` は各 ``*_started`` に対象を残す。段のイベントは共通（#3399）。
直置きのデータは ``layout`` が ``folder`` の移動と見送り理由を出す（#3501）。
個人索引の writer_conflict は旧版または端末の不一致。更新を停止し、旧端末と公開版を確認して index claim で引き継ぐ。
個人索引は ``index_finished`` に結果と理由を出す。入力上限は ``input_limit``、AI 上限は ``ai_limit``。
提案の不備は ``invalid_proposal``、位置不正・キー重複は ``invalid_location``、使用の根拠不足は ``unconfirmed_link``。
巡回時は manual が範囲未設定、unchanged が差分なし、published が公開済み。
index_candidates は候補ごとの判定・除外理由・会話数を示す。waiting は回答待ち、partial は照合先の一部が未確認。
refused は旧版を維持。unconfirmed_source は移動・未同期・削除または観測不足で原本を要確認。
unrecoverable は承認時の版がない。invalid_scope は巡回対象と指定原本の範囲を要確認。
name_conflict では手修正と定義を本人に確認する。公開失敗時は doberman index --refresh で再試行。
手順の不備は ``invalid_guide``、既存定義との衝突は ``name_conflict``。手順書だけ反映済みなら版を確認して再構築する。
``sniff``（``patrol --sniff``。改名前の ``status`` も同じに読む）は、失敗を含む run と時間を計測した直近の 1 件を読む。

会話の履歴は 1 会話 1 JSONL（Issue #384）。会話の一覧・本文・削除は Husky と共有する（Issue #412）。
一覧（``list-chats``）の ``chats_listed`` は出した会話の数と読めなかった数を出す。``chat_unreadable`` は
履歴か記録を読めず ``error`` つきで出した会話（容量の整理の規則 5 が読んだ会話も同じ）。``dog`` は会話の
種別、``reason`` は ``history_unreadable`` か ``chat_record_unreadable``、``kind`` は例外の型。
1 会話の本文（``chat-turns``）の ``chat_turns_read`` は返したターン数と、末尾に改行の無い断片（書き込みの中断）が
無く欠けなく返せたか（``complete``）を出す。
削除（``delete-chat``）の ``chat_deleted`` は会話用フォルダを消したパスの形（``folders``）を出す。
実行中の会話の削除は ``error``（``kind`` は ``SessionBusy``）。
断片のある会話は開くときに ``history_rebuild_refused``（``history_tail_incomplete``）で止め、Provider を呼ばない。
それでも保存に来たら ``journal_write_failed``（同じ理由）で追記しない。
依頼本文・LLM の応答・メモリ本文・再開 token は出力へ複製しない。失敗理由は名前の形をした値だけを出す。
議事録のファイル名はメモリ操作のパスと同じく長さ制限つきで出す。
容量の整理（``groom``、#3203）は、消した・消さなかった候補の id と理由、合計サイズを出す。
規則 5 の会話用フォルダ（#3364）は、会話の種別（``dog``）と鍵（``conversation``）、最後に使った日時（``last_used``）、
フォルダの名前（``path``）を出す。会話は一覧と同じ発言のある会話で数え、30 日経っていない・フォルダが無い会話は
``groom_conversations_scanned`` の件数、読めない会話は ``groom_excluded`` と ``chat_unreadable`` で出す（Issue #412）。
``groom_applied`` の ``logs_listed`` は実行ログを消すとき犬の全件を数えた回数（Issue #353）。
候補の走査は単位（``sessions`` は規則 1〜3、``logs`` は規則 4、``conversations`` は規則 5）ごとに並行に進み
（#3607）、単位ごとの件数とかかった時間（``groom_scanned`` の ``elapsed_ms``）を出す。失敗した単位は
``groom_scan_failed`` の ``unit`` と例外の型の名前（``reason``）で、``groom_planned`` の ``failed_units`` にも出す。
ほかの単位の候補は出す。一覧は保存せず、形に合わない id は ``path_not_allowed``（Issue #350）。以前の版だけが出す
``groom_plan_save_failed``（#3455）と理由 ``plan_missing``・``plan_invalid``・``not_in_plan``・``plan_entry_mismatch``。
作業の月・年フォルダへの移動（``patrol --target work``、#3308）は、議事録の移動と同じ形で、動かした・動かさなかった
作業の元と先（project からの相対パス）と理由、移動先の年月を出す。理由 ``routine_definitions`` は、
``3_Work/Routine/``（ルーチンの定義の置き場、#3380）を移動・``TAG.md`` の補完・目次の対象から外したこと。
議事録の移動（``patrol``、#3205）は、動かした・動かさなかった議事録の元と先（project からの相対パス、#3257）と
理由、移動先の年月を出す。
タグの整備（Issue #90）は、議事録・作業・データ（フォルダ）で同じ手順のイベントを出す。頭は議事録が
``minutes``、作業が ``work``、データのフォルダが ``data_folders``（ファイル 1 件を聞く bury の ``data_tag*`` と、
Issue #90 より前の形の ``data_folder_*`` と分ける）、ルーチンが ``routine``（Doberman は集めるだけで書かない）。
``{頭}_tagged`` は ID・新しく書いたか書き足したか（``mode``）・足したキーと聞いた Property の名前、``{頭}_tag_failed``
は理由、``{頭}_tag_mismatched`` は形の合わないタグ（古い形は ``unknown_key``。書き換えない）の場所と理由の名前、
``{頭}_tag_unreadable`` は読めなかったタグ、``{頭}_tag_id_reissued`` は写したタグに目次の段で付け直した新旧の ID、
``{頭}_tag_id_duplicate`` は決められない同じ ID の場所の一覧を出す（値は出さない）。目次（``{対象}_index_written``。
議事録・作業・データ・ルーチン）は載せた数・載せなかった数と、切れた参照（``{対象}_index_link_broken``。前の作業と
使ったルーチン）を出す。データの管理用の値は ``data_folders_state_written``・``_removed``・``_failed``。案件の整備定義
（#3207）は Issue #90 から読まないので、``definition_*`` は古い実行にだけ残る。
``sniff`` が数える対象ごとの未整備の件数（#3208）は、``{対象}_sniffed`` の件数と目次の状態、数えられなかった
``{対象}_sniff_failed`` の理由の名前を出す。整備では直らない物（Issue #94）は総数 ``mismatched``・
``duplicates_total``・``broken_links_total`` だけを写し、場所は ``{頭}_tag_mismatched``・``{頭}_tag_id_duplicate``・
``{対象}_index_link_broken`` に出る（作業を調べるとルーチンも読む。目次は ``target_index_listed`` の ``routine``）。
対象別の目次は *_index_listed にページと除外名、*_index_list_failed に失敗理由が残る（#3608）。
しまう予定は ``*_bury_planned`` で出る。Outlook メールの抜粋は本文の出どころ ``body`` と失敗の内訳 ``error`` を出す。
画像を渡せなかった理由は ``image_unsupported``・``image_rejected``。詳細は ``doctor_data``。
1 件ずつの呼び出しの時間切れ（#3260）は、理由 ``timeout``（要点の書き出しは ``digest_timeout``）と、対象の名前、
待った秒数（``waited_seconds``）と上限（``limit_seconds``）を出す。
案件のフォルダ構成 ``MAINTENANCE.md``（#3393）は、対象ごとに読んだ結果（``maintenance_loaded`` の ``outcome`` が
``absent`` なら日付の整理、``loaded`` なら ``MAINTENANCE.md`` の整理）・見つけた場所（``file``。#3613 の
``.doggies/maintenance/{target}/`` か対象フォルダの直下）・整理の方式（``organize``。``month`` でフォルダが無ければ
日付の整理）・フォルダの名前・ハッシュ、拒否の理由と場所を出す。新旧 2 か所の両方にあれば理由
``duplicate_location`` で、``file`` が新しい置き場、``location`` が対象フォルダの直下のものである。
会話で合意した整理ルールの保存は ``maintenance_rule_saved`` に対象・結果・プロジェクトからの相対パス、拒否は
``maintenance_rule_rejected`` に対象・理由・場所が出る。
MAINTENANCE.md のフォルダへしまう bury（利用者向けの言葉は「振り分け」）は、日付の移動と同じイベントに
``layout`` が ``maintenance`` で付く。判断（選んだフォルダ）・移した・動かさなかった議事録とデータと作業の元と先と
理由・件数を出す（説明と基準の本文、判断の資料は出さない）。作業（``3_Work/MAINTENANCE.md``、#3574）は
``target`` が ``work`` で、今日の作業を動かさなかったこと（``current_day``）も理由として出す。
Codex を起動するときに切った機能（``codex_features_disabled``、#3325）は、機能の名前（``features``）を出す。
改名（#3399）の前の RunLog も今の名前で読む。``patrol --sniff``・``--bury``・``--tag`` は ``sniff``・``bury``・``tag``。
目次だけを作り直す ``patrol --index`` は種類 ``patrol-index`` で、語彙と読み方は ``patrol.INDEX_DIAGNOSTICS`` にある。
端末の会話の画面（``doberman chat`` を端末で開いたとき、#3424）は、実行の種類 ``chat-interactive`` として読む。
子の起動・入力・終了・kill の出来事（``chat_spawned``・``chat_exited`` など）の名前と数、子の RunLog の
フォルダの名前を出す。子を起動できない・入力を送れない・子を kill した・wire を読めないときは失敗に数える。
会話の中身は子の ``chat`` の実行に残る。
会話で LLM が無い名前の道具を呼んだこと（#3556）は ``tool_not_found`` として出し、失敗に数える。Claude CLI が
``tool_result`` に返す ``No such tool available: <名前>`` の文言に依り、呼ばれた名前（``tool``）だけを出す（引数・本文は
出さない）。道具が見つかって中で失敗したエラーは数えない。Codex の呼び損ねはこの文言で残らないので数えない。
リンクかどうかを調べられず、リンクとして扱ったこと（``link_check_failed``、#3302。共有の ``paths`` が書く語で、読み方は
``core/doctor/common.md``）は、パス（``path``）・例外の型（``error``）・``errno``・``winerror`` を出す。同じ実行で
``link``・``linked_entry`` として外した物の原因がこれ。

- 実行の種類（``_LEGACY_RUN_KINDS``）: ``list-turns``・``delete-conversation``・``free-up``・``status`` を
  ``list-chats``・``delete-chat``・``groom``・``sniff`` として出す
- 実行フォルダ ``{時刻}-sniff`` は版で 2 通りある。#3403 より前の版では整備（今の ``patrol``）、この後の版では
  調べるだけの ``sniff``。名前では区別できないので中身で見分ける（``_sniff_kind``）。改名前の整備は必ず
  ``sniff_started`` を残し、今の ``sniff`` は決して残さないので、あれば ``patrol``。今の ``sniff`` だけが残す
  ``minutes_status``・``{対象}_sniffed``・``{対象}_sniff_failed`` があれば ``sniff``。どちらも無い・events が無い・
  読めないときは ``patrol`` に倒す（整備の実行を診断から落とさないため）。
  見分けた根拠を ``run_kind_evidence``（``sniff_started``・``sniff_events``・``no_sniff_marker``・
  ``events_missing``・``events_unreadable``）に残す
- イベント（``_LEGACY_EVENTS``、完全一致）: ``free_up_*``・``sniff_started`` を
  ``groom_*``・``patrol_started`` に読み替えて語彙と突き合わせる（元と先のパスの
  扱い ``_RELATIVE_PATHS`` も新名の行が効く）。``status`` の件数のイベント ``sniff_status``・``sniff_status_failed``
  は、payload の ``target`` で ``{対象}_sniffed``・``{対象}_sniff_failed`` に読み替える。``target`` が対象の名前で
  ない古い行は、旧名のまま読む（語彙に旧名の行を残す）
- summary の失敗理由（``failed_reasons``）にも同じ表を当てる（理由にだけ出る ``free_up_not_deleted`` を足した
  ``_LEGACY_REASONS``）。イベントから数えた失敗と同じ 1 件が 2 つの名前で並ばない。表に無い名前は書かれたまま出す
自動整備（``patrol --auto``・``--due``・``--stopped``）は、実行の種類 ``patrol-all``（host と子）・``patrol-due``
（時期の判定。失敗か ``patrol_source_skipped`` を含む run と、時間を計測した直近の 1 件と、直近の 1 件）・
``patrol-stop``（利用者の停止の記録）として読む。``trigger`` で手動と自動を分ける（#226）。対象ごと・まとまりごとの
件数、止めた理由（``consecutive_failures``・``provider_limit``・提供元の混雑（HTTP 429）の ``provider_rate_limited``
（#32）・子が台帳を書かずに終わった ``child_exit``・呼び出しの失敗が残った ``failures_left``。最後のものだけは後の
対象を続ける、#3531）、子の終了コード、台帳の読み書きの結果、時期の判定の理由を出す。
案件に戻ったときの確認（#223）は ``patrol_due_checked`` で読む。``reason`` が ``recently_checked`` なら、変更なしを
確認してから 60 分未満なので入力を調べ直さなかった（``patrol_sources_scanned`` が無い）。``checked_age_s`` は直近の
正常な確認からの経過秒、``previous_reason`` はその確認の判定、``recorded`` は今回の確認を
``.doggies/doberman/patrol-check.json`` に記録したか。調べ直した run で ``recorded`` が false なら、``unreadable``
（読めない入力があった対象）か ``patrol_check_write_failed``（記録の書き込みの失敗）を見る。無効設定（``disabled``）・
当日停止（``stopped_today``）・実行中（``running``）は調べず記録もしない。再開する対象か台帳の読取異常があれば、
60 分未満でも調べ直しを省かない。確認日時は知らせにも Desktop の applog にも載せず、RunLog の
``patrol_due_checked`` の ``checked_at``（直近の正常な確認の日時。無ければ null）にだけ残す（#248）。要約では
``checked_age_s`` と run の時刻で読む（``settled`` は #248 より前の run だけが持つ、片付いた確認の日時を送ったか）。
``previous_settled`` が true なら、直近の確認は変更ありだが、その ``check_id`` を受け取った自動整備が全対象を
正常に終えたので省いた（#238）。キーコンテクストの判定（#249、Issue #312）は ``context``（調べ直した run だけ。
自動反映が要れば ``due``）と ``unlaunched``（要ると判定したのに始まっていない処理 ``reflect``・``tidy``。あれば
60 分以内でも調べ直す）で読む（``patrol_all.CHECK_DIAGNOSTICS``）。
自動整備の ``patrol_check_settled`` は片付けを記録したか（``settled``）と、しなかった理由を出す（理由の一覧は
``patrol_all.CHECK_DIAGNOSTICS``）。記録しなければ次の到達は従来どおり調べ直す。手動の ``--all`` は記録しない。
``patrol_check_unreadable`` は記録が読めない（``invalid_shape``・未来の時刻の ``future``・例外の型）ので未確認とした。
対象が ``left``（``tried_this_run``）なら残りがあり実行は ``done``。
入力の印から外したもの（#3667）は ``patrol_source_skipped`` の対象・project からの相対パス・理由（``link``・
列挙かファイル情報の取得に失敗した ``unreadable``）・例外の型・``errno``・``winerror`` で出す。
``unreadable`` は印に残して続けるので失敗に数えない。260 文字を超える場所は拡張長の綴りで読むので、
``winerror`` 3 なら長さ以外を疑う。
``patrol_sources_scanned``（#3672）の ``entries`` は印の件数、``skipped`` はリンクと読めなかった項目の件数。
``elapsed_ms`` は印を作った時間をミリ秒で表す。``{対象}_sniffed``・``{対象}_sniff_failed`` では対象の確認全体を計る。
止めた後に始めなかった 1 件は ``*_failed`` の理由 ``halted``、利用上限で落ちた 1 件は理由 ``provider_limit``、
提供元の混雑で落ちた 1 件は理由 ``provider_rate_limited`` で出る。
Desktop の自動整備は applog の ``[doberman-auto-patrol]``（doctor は読まない。末尾に ``project=``）。``arrived``・
``due due=… reason=… check_id=… last=<id>|none``・``due_failed``・``started trigger=…``・``finished outcome=…``・
``stop_recorded``・``stop_record_failed``・``stop_chat_failed``・``context status=due|none|failed``（キーコンテクストの
判定。``due`` ならフォルダの整備が要らなくても本体を起動する、Issue #312）・``*_start_failed``。1 回の整備（#257）は
``run_finished outcome=done|idle|failed|stopped tasks=… failed=…``。
重ねた到達・手動は ``skipped=busy [reason=checking|running]``、重ねた判定の 2 つ目の会話は ``*_start skipped=running``、
停止は ``stop_requested``、後続は ``skipped=stopped``。
Desktop の会話一覧（``list-chats``）の取得判断は applog の ``[doberman-history]``（#189。末尾に ``project=``）。
``started reason=first``（初回・失敗後）・``started reason=retry``（再試行）・``started reason=unlisted``（一覧に
無い終了済みの会話を選んだ）・``reused``（取得済みの一覧を使い回した）・``skipped=loading``（取得中）・
``failed detail=…``・``row_advanced added=…``（閉じた会話の保存済みのターンを一覧の行へ足した。次に選ぶと本文だけ
読み直す）。同じ起動中のタブ切替では取り直さないので、一覧が古いと言われたら ``reused`` と最後の ``started`` を見る。
字数と返事待ちの照会は context-proposal-status の key_context_size と applog の [doberman-context-status]。
started gen=…、completed gen=… duration_ms=…、failed gen=… detail=…、stale gen=… latest=…（後の照会で不採用）。
[doberman-sniff]・arrival_sniff は #237 より前の記録。

キーコンテクストの自動反映（Issue #312）: 自動整備（``patrol --auto``）が議事録で確定した事実だけを ``charter.md``・
``stakeholders.md`` へ書く（返事を待たず、会話も作らない）。値の意味は ``PROPOSAL_DIAGNOSTICS``・``CHECK_DIAGNOSTICS``。
- 要否は ``patrol-due`` の ``context_reflect_check``、実行は ``patrol-all`` の host の ``patrol_context_reflect``
- 結果は子（``target`` が ``context``）の ``context_reflect_finished`` と文書ごとの ``context_reflect_file``（行数だけ）
- ``context_reflect_failed``・``conflict``・``minutes_changed`` は議事録を判断済みにせず、次の確認が調べ直す
- 「反映されない」は、AI の見送り（``no_change``。会話で相談する）か、当日停止・無効・60 分以内で未判定かを見る
- ``context_proposal_retired`` は Issue #312 より前の返事待ちの案を捨てた記録（反映しない。会話の履歴は残る）

語彙を足したら ``_VOCABULARY`` に行を足す（憲章 5）。
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path

from rich.console import Console

from doggies.commands import pinned_files
from doggies.commands.doberman.context_proposals import PROPOSAL_DIAGNOSTICS
from doggies.commands.doberman.patrol import INDEX_DIAGNOSTICS
from doggies.commands.doberman.patrol_all import CHECK_DIAGNOSTICS
from doggies.commands.doberman import doctor_data
from doggies.paths import WORK_DIR
from doggies.services.runlog import RunLog

# 改名前の版が作った RunLog の run_kind → 今の名前（#3399）。ディレクトリ名は昔のまま残るので、読み替えて出す。
# 後続の改名の PR は、ここへ行を足す。足し忘れると、その実行が診断から黙って消える（``_RUN`` はここから組み立てる）。
# 例外: #3461 の改名より前の run（``{時刻}-session`` など）は読み替えず、診断から外す（受け入れ済み）。
_LEGACY_RUN_KINDS: dict[str, str] = {
    "list-turns": "list-chats",
    "delete-conversation": "delete-chat",
    "free-up": "groom",
    "status": "sniff",
}
# ``{時刻}-sniff`` は、改名前の整備（今の ``patrol``）か今の ``sniff`` かを中身で見分ける（``_sniff_kind``）。
# 改名前の版が作った RunLog のイベント名 → 今の名前（#3399）。``_inspect_events`` の入口で 1 回だけ読み替える。
_LEGACY_EVENTS: dict[str, str] = {
    "free_up_candidate": "groom_candidate",
    "free_up_excluded": "groom_excluded",
    "free_up_logs_scanned": "groom_logs_scanned",
    "free_up_conversations_scanned": "groom_conversations_scanned",
    "free_up_planned": "groom_planned",
    "free_up_deleted": "groom_deleted",
    "free_up_kept": "groom_kept",
    "free_up_delete_failed": "groom_delete_failed",
    "free_up_applied": "groom_applied",
    "free_up_refused": "groom_refused",
    # 改名前の整備の始まり。今の ``sniff`` はこの名前を決して出さない（``_sniff_kind`` の手がかり）。
    "sniff_started": "patrol_started",
}
# 改名前の版の summary の失敗理由（``failed_reasons``）→ 今の名前。イベントの表に、理由にだけ出る名前を足したもの。
_LEGACY_REASONS: dict[str, str] = _LEGACY_EVENTS | {"free_up_not_deleted": "groom_not_deleted"}
#: ``sniff`` が調べる対象（``sniff._TARGETS``。sniff は LLM の部品まで読み込むので import しない）。
_SNIFF_TARGETS = ("minutes", "work", "data")
# 改名前の ``status`` の件数のイベント → 今の名前の末尾。payload の ``target`` を前に付ける（``_current_event``）。
_LEGACY_SNIFF_EVENTS = {"sniff_status": "_sniffed", "sniff_status_failed": "_sniff_failed"}
# 今の ``sniff`` だけが残すイベント（``_sniff_kind`` の手がかり）。
_SNIFF_MARKERS = frozenset(
    {"minutes_status", *(f"{target}_{name}" for target in _SNIFF_TARGETS for name in ("sniffed", "sniff_failed"))}
)
_RUN_KINDS = (
    "chat",
    "chat-interactive",
    "reframe",
    "sniff",
    "context-proposal-status",
    "list-chats",
    "chat-turns",
    "delete-chat",
    "fork-chat",
    "context-operation",
    "patrol",
    "tag",
    "bury",
    "groom",
    "patrol-all",
    "patrol-index",
    "patrol-due",
    "context-proposal-check",
    "context-proposal-dismiss",
    "patrol-stop",
    "index",
    "maintenance-init",
)
_RUN = re.compile(r"(\d{8}-\d{6})-(" + "|".join((*_RUN_KINDS, *_LEGACY_RUN_KINDS)) + r")(?:-(\d+))?\Z")
_NAME = re.compile(r"[A-Za-z0-9_.:-]{1,100}\Z")
# 例外 message は ``snake_case`` の理由名のときだけ写す（``SystemExit(1)`` の "1" や本文を除く）。
_REASON = re.compile(r"[a-z]+(?:_[a-z]+)+\Z")
_TOOL_NOT_FOUND = re.compile(r"Error: No such tool available: ([^\s<]+)")

# ``turn_error_result.result`` / ``turn_process_error.errors`` は本文や任意の文字列になりうるので写さない。
_VOCABULARY: dict[str, tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...], bool]] = {
    "object_catalog": (("outcome", "reason"), ("listed",), (), False),
    "object_history": (("reason",), ("count",), (), False),
    "index_candidates": (("outcome", "reason"), ("conversations", "excluded", "days"), (), False),
    "index_error": (("error_type",), ("errno",), (), False),
    "index_proposed": ((), ("sources", "rows", "input_bytes"), (), False),
    "index_finished": (("outcome", "reason"), (), (), False),
    "context_file_operation": (("command", "reason"), (), ("path",), False),
    "history_operation": (("command", "reason"), (), (), False),
    "codex_mcp_scope": ((), (), (), False),
    # Codex を起動するときに切った機能の名前（#3325）。切ったのは設計どおりなので失敗に数えない。
    "codex_features_disabled": (("features",), (), (), False),
    "codex_context_mcp_status": (("state", "reason"), (), (), False),
    "context_tool_rejected": (("tool", "reason"), (), (), True),
    # 無い名前の道具の呼び出し（#3556）。``tool_result`` の文言から作る（``_tool_not_found``）。
    "tool_not_found": (("tool",), (), (), True),
    # CLI の「許可しますか」を檻と stage の宣言だけで畳んだ記録（#3141）。deny は元々の挙動なので失敗に数えない。
    "cli_ask_resolved": (("tool", "decision", "reason", "isolation_class"), (), (), False),
    # 檻の子をどの実行ファイルで起動したか（#3244）。パスは写さない。``source`` が ``path`` のときだけ
    # 「子が親と別の実行環境の doggies で動いた（版が違いうる）」として失敗に数える（``_failures``）。
    "confined_entrypoint": (("enforcement", "source"), (), (), False),
    "response_started": (("response_id",), ("seq",), (), False),
    "response_text_delta": (("response_id", "message_id"), ("seq", "block_index"), (), False),
    "response_text_done": (("response_id", "message_id"), ("seq", "block_index", "chars"), (), False),
    "response_finished": (("response_id", "outcome", "reason", "final_message_id"), ("seq",), (), False),
    "turn_error_result": (("subtype",), (), (), True),
    "turn_process_error": (("subtype", "terminal_reason"), ("api_error_status", "exit_code"), (), True),
    # resume 先の会話記録が CLI 側に無かった（#2610）。session id と探したパスは写さない。
    "resume_state_missing": (("backend", "next_action"), (), (), True),
    # 失敗は summary.json の error_type で数える（run_failed は同じ例外の行）。
    "run_failed": (("kind", "message"), (), (), False),
    # 議事録の確認台帳（#2583）。
    "minutes_status": ((), ("new", "revised"), (), False),
    "minutes_review_targets": ((), ("count",), ("files",), False),
    "minutes_reviewed": ((), ("count",), ("files", "changed_during_turn"), False),
    "minutes_unreadable": ((), (), ("files",), True),
    # 未確認議事録の要点の書き出し（#2669）。要点の本文は写さない。
    "minutes_digest_settled": ((), ("bundles",), (), False),
    "minutes_digest_bundles": ((), ("count", "files_per_bundle", "bytes_per_bundle"), (), False),
    "minutes_digest_started": ((), ("bundle", "input_bytes"), (), False),
    "minutes_digest_completed": ((), ("bundle", "output_bytes", "elapsed_ms"), (), False),
    "minutes_digest_failed": (("reason",), ("bundle", "waited_seconds", "limit_seconds"), ("files",), True),
    "minutes_review_prompt": ((), ("input_bytes", "reviewed", "failed"), (), False),
    "ledger_unreadable": ((), (), ("files",), True),
    "ledger_write_failed": (("reason",), (), ("file",), True),
    # 会話記録（#2591）。
    "journal_write_failed": (("reason",), (), (), True),
    # 一覧・本文・削除（``saved_conversations``、Issue #412）。失敗と、会話を開けない理由は ``error``（kind・reason）。
    "chats_listed": ((), ("conversations", "unreadable"), (), False),
    "chat_unreadable": (("dog", "chat_key", "reason", "kind"), (), (), True),
    # complete は末尾の断片が無く、対象の会話を欠けなく返せたか。
    "chat_turns_read": (("chat_key",), ("turns",), (), False),
    "chat_deleted": (("chat_key", "folders"), (), (), False),
    "error": (("kind", "reason"), (), (), True),
    # 容量の整理（#3203）。パスはファイル名だけを写し、会議は session、犬の実行は dog と run で読む（#3227）。
    # 規則 5（#3364）の会話は dog と conversation で読み、path は会話用フォルダの名前（excluded は会話の記録の名前）。
    "groom_candidate": (
        ("id", "reason", "session", "dog", "run", "conversation", "last_used"),
        ("rule", "size_bytes"),
        ("path",),
        False,
    ),
    "groom_excluded": (("id", "reason", "session", "dog", "run", "conversation"), ("rule",), ("path",), False),
    "groom_logs_scanned": (("dog",), ("runs", "kept_newest", "kept_recent", "candidates"), (), False),
    "groom_conversations_scanned": (
        ("dog",),
        ("conversations", "kept_recent", "no_folder", "candidates"),
        (),
        False,
    ),
    # 走査の単位（sessions / logs / conversations、#3607）ごとの件数と時間。失敗した単位は failed_units（Issue #350）。
    "groom_scanned": (("unit",), ("candidates", "excluded", "elapsed_ms"), (), False),
    "groom_scan_failed": (("unit", "reason"), ("elapsed_ms",), (), True),
    "groom_planned": (("failed_units",), ("candidates", "total_bytes"), (), False),
    "groom_selection_read": ((), ("selected_count", "argv_chars"), (), False),
    "groom_deleted": (("id", "session", "dog", "run", "conversation"), ("rule", "size_bytes"), ("path",), False),
    "groom_kept": (("id", "reason", "dog", "conversation"), ("rule",), (), False),
    # 失敗の段階・パス（entry）・OS の番号・元の型名（error）。reason は access_denied / in_use / os_error（#39）。
    "groom_delete_failed": (
        ("id", "reason", "session", "dog", "run", "conversation", "stage", "error"),
        ("rule", "errno", "winerror"),
        ("path", "entry"),
        True,
    ),
    "groom_applied": ((), ("deleted", "kept", "failed", "not_deleted", "freed_bytes", "logs_listed"), (), False),
    "groom_refused": (("reason", "failure_stage"), ("selected_count", "argv_chars", "errno", "winerror"), (), True),
    # 以前の版だけが出す（plan.json を保存できなかった、#3455。Issue #350 で廃止。groom_applied の not_deleted も）。
    "groom_plan_save_failed": (("reason",), ("errno", "winerror", "candidates"), ("file",), True),
}


# Chat vocabulary deliberately excludes prompt/response bodies and provider tokens.
for _event in (
    "chat_started",
    "ready",
    "provider_session_identified",
    "turn_queued",
    "turn_started",
    "prompt_sent",
    "turn_stop_requested",
    "turn_stopped",
    "turn_completed",
    "turn_failed",
    "turn_failed_cause",
    "provider_session_mismatch",
    "command_rejected",
    "turn_rejected",
    "stop_ignored",
    "changes_observed",
    "metadata_write_failed",
    "chat_titled",
    "shutdown_escalated",
    "chat_error",
    "chat_ended",
    "turn_stop_failed",
    "shutdown_forced",
    "context_compacted",
):
    _VOCABULARY[_event] = (
        ("turn_key", "outcome", "stop_result", "reason", "proposal_outcome"),
        ("elapsed_ms",),
        (),
        _event
        in {
            "turn_failed",
            "turn_failed_cause",
            "provider_session_mismatch",
            "metadata_write_failed",
            "shutdown_escalated",
            "shutdown_forced",
            "chat_error",
        },
    )

_VOCABULARY["chat_started"] = (("turn_key", "outcome", "stop_result", "reason"), ("elapsed_ms",), (), False)
# 題名を決めた。source は generated / fallback / cancelled / attachment_only（#180）。題名そのものは写さない。
_VOCABULARY["chat_titled"] = (("turn_key", "source"), (), (), False)

# wire に書けなくなった。``kind`` / ``errno`` で POSIX の EPIPE と Windows の errno 22 を見分ける（#3464）。
_VOCABULARY["wire_closed"] = (("last_event", "kind"), ("errno",), (), False)
# 長命トークン未設定の予告（#3107）。文言は wire にあり、ここは何の予告か（key）だけを写す。
_VOCABULARY["preflight_warning"] = (("key",), (), (), False)
# リンクかどうかを調べられず、リンクとして扱った（#3302）。共有の paths が書くので Doberman の run にも出る。
_VOCABULARY["link_check_failed"] = (("error",), ("errno", "winerror"), ("path",), False)
_VOCABULARY["context_compacted"] = (("trigger",), ("pre_tokens", "post_tokens", "duration_ms"), (), False)
_VOCABULARY["context_usage"] = ((), ("total_tokens", "max_tokens", "percentage", "auto_compact_threshold"), (), False)
# provider の再試行の知らせ（#3103）。共通の backend が書くので Doberman の run にも出る。
_VOCABULARY["turn_retrying"] = (
    ("cause", "provider_cause"),
    ("attempt", "max_attempts", "retry_delay_ms", "waited_ms", "http_status"),
    (),
    False,
)
# patrol・tag・bury の始まり（#3257、#3399）。対象・role（host か子か）・mode（今は apply だけ）・件数・backend。
# judge_limit は MAINTENANCE.md の判断の上限（#3433。省略時は limit と同じ値。host が日付で移す実行の始まりには無い）。
for _event in ("patrol_started", "tag_started", "bury_started"):
    _VOCABULARY[_event] = (("target", "role", "mode", "backend", "bury_run"), ("limit", "judge_limit"), (), False)
# 自動整備（patrol --all、#3489）。始まり（host か子か・対象・まとまりの件数）、まとまりごとと対象ごとの件数、止めた理由
# （consecutive_failures・provider_limit・provider_rate_limited（#32）・failures_left、#3531）、子の終了、
# 台帳の読み書き、時期の判定と利用者の停止の記録。trigger は手動か自動か、auto_stopped_at は引き継いだ当日停止（#226）。
# 止めた後に始めなかった 1 件は、各対象の *_failed の理由 halted で出る。
_PATROL_ALL_COUNTS = ("batch", "batches", "processed", "written", "failed", "remaining", "worked")
_PATROL_ALL_STARTED = ("role", "trigger", "target", "backend", "bury_run", "auto_stopped_at")
_VOCABULARY["patrol_all_started"] = (_PATROL_ALL_STARTED, ("batch",), (), False)
_VOCABULARY["patrol_all_batch_settled"] = (("target",), _PATROL_ALL_COUNTS, (), False)
_VOCABULARY["patrol_all_target_settled"] = (("target", "state", "reason"), _PATROL_ALL_COUNTS, (), False)
_VOCABULARY["patrol_all_halted"] = (("target", "reason"), (), (), True)
_VOCABULARY["patrol_all_child_exited"] = (("target", "error"), ("rc",), (), False)
_VOCABULARY["patrol_all_settled"] = (("trigger", "outcome", "reason"), (), (), False)
_VOCABULARY["patrol_ledger_written"] = (("outcome", "reason"), (), (), False)
_VOCABULARY["patrol_ledger_unreadable"] = (("reason",), (), (), False)
_VOCABULARY["patrol_ledger_write_failed"] = (("reason",), (), (), True)
_VOCABULARY.update(PROPOSAL_DIAGNOSTICS)
_VOCABULARY.update(CHECK_DIAGNOSTICS | INDEX_DIAGNOSTICS)
_VOCABULARY["patrol_source_skipped"] = (("target", "reason", "error"), ("errno", "winerror"), (), False)
_VOCABULARY["patrol_sources_scanned"] = (("target",), ("entries", "skipped", "elapsed_ms"), (), False)
_VOCABULARY["patrol_stop_recorded"] = (("outcome", "trigger"), (), (), False)
# 議事録の月・年フォルダへの移動（bury、#3205）。移動先のフォルダは to_year / to_month。元と先のパスは project からの
# 相対で写す（_RELATIVE_PATHS、#3257）。一緒に動いた PDF（with）は名前だけ。
# LLM を呼ぶ実行では、移動は host の RunLog に残る。confined の子の RunLog は minutes_bury_carried で
# host の run を指す。
# MAINTENANCE.md のフォルダへしまったとき（#3393）は layout: maintenance と移動先のフォルダ（to_folder）が付く。
_VOCABULARY["minutes_buried"] = (
    ("kind", "to_year", "to_month", "layout"),
    (),
    ("from", "to", "with", "to_folder"),
    False,
)
_VOCABULARY["minutes_bury_planned"] = (
    ("kind", "to_year", "to_month", "layout"),
    (),
    ("from", "to", "with", "to_folder"),
    False,
)
_VOCABULARY["minutes_bury_kept"] = (("reason", "layout"), (), ("path",), False)
_VOCABULARY["minutes_bury_failed"] = (
    ("kind", "reason", "rollback", "layout"),
    ("errno", "winerror"),
    ("from", "to"),
    True,
)
_VOCABULARY["minutes_bury_markers"] = ((), ("with_target", "without_target", "unreadable"), (), False)
_VOCABULARY["minutes_bury_completed"] = (
    ("today", "mode", "layout"),
    ("moved", "planned", "kept", "failed", "stayed", "judged", "undecided", "judge_failed", "remaining"),
    (),
    False,
)
# handoff は受け渡しのファイルを読み終えて消せたか（removed か、消せなかった例外の型、#3257）。
_VOCABULARY["minutes_bury_carried"] = (("host_run_id", "outcome", "handoff"), (), (), False)
# 作業を月・年フォルダへしまう（bury。#3308、``work_bury.py``）。議事録と同じ形で、kind は work（作業 1 つ）か
# folder（去年以前の月のフォルダごと）。元と先・動かさなかったもののパスは 3_Work/ からの相対で写す（_RELATIVE_PATHS）。
# work_bury_kept の reason の名前と意味は work_bury.py の docstring の表が正本（routine_definitions は #3380）。
# 3_Work/MAINTENANCE.md のフォルダへ振り分けたとき（#3574）は、議事録と同じく layout: maintenance と移動先の
# フォルダ（to_folder）が付き、まとめに判断の件数が加わる。振り分けだけの理由（current_day など）は bury.py の表が正本。
_VOCABULARY["work_buried"] = (("kind", "to_year", "to_month", "layout"), (), ("to_folder",), False)
_VOCABULARY["work_bury_planned"] = (("kind", "to_year", "to_month", "layout"), (), ("to_folder",), False)
_VOCABULARY["work_bury_kept"] = (("reason", "layout"), (), (), False)
_VOCABULARY["work_bury_failed"] = (("kind", "reason", "rollback", "layout"), ("errno", "winerror"), (), True)
_VOCABULARY["work_bury_completed"] = (
    ("today", "mode", "layout"),
    ("moved", "planned", "kept", "failed", "stayed", "judged", "undecided", "judge_failed", "remaining"),
    (),
    False,
)
_VOCABULARY["work_bury_carried"] = (("host_run_id", "outcome", "handoff"), (), (), False)
# sniff が数える対象ごとの未整備の件数（#3208、#3399）。数えられなかった対象は理由の名前だけを写す。
# 旧名 sniff_status・sniff_status_failed と、Issue #94 より前の sniff だけが出した件数は、古い行を読むためだけに残す。
_LEGACY_SNIFF_COUNTS = ("unsupported", "broken", "empty", "invalid", "unexamined", "gone", "fields_missing")
_TAG_COUNTS = ("incomplete", "absent", "complete", "tagged", "mismatched", "unreadable")
_SNIFF_COUNTED: tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...], bool] = (
    ("target", "index", "pages_error"),
    (
        *_TAG_COUNTS,
        "movable",
        *_LEGACY_SNIFF_COUNTS,
        "duplicates_total",
        "broken_links_total",
        "elapsed_ms",
    ),
    ("pages_refused",),
    False,
)
for _event in (*(f"{target}_sniffed" for target in _SNIFF_TARGETS), "sniff_status"):
    _VOCABULARY[_event] = _SNIFF_COUNTED
_VOCABULARY["target_index_listed"] = (("target",), (), ("refused",), False)
_VOCABULARY["target_index_list_failed"] = (("target", "reason"), (), (), True)
for _event in (*(f"{target}_sniff_failed" for target in _SNIFF_TARGETS), "sniff_status_failed"):
    _VOCABULARY[_event] = (("target", "reason"), ("elapsed_ms",), (), True)
# work_scan_truncated は上限で走査を止めた作業の場所と採用件数（作業の古い形の TAG.md の走査、patrol_sources）。
_VOCABULARY["work_scan_truncated"] = ((), ("listed",), ("file",), False)
_VOCABULARY.update(doctor_data.VOCABULARY)  # データのタグと目次（doctor_data.py）
# タグと 4 つの目次（Issue #90、commands/doberman/tags.py。読み書きは共有の domain/common/tags.py、検査は型の定義
# core/object_types.yaml）。{頭} は minutes・work・data_folders（データのフォルダのタグ。data_tag*・data_folder_* と
# 分ける）・routine（集めるだけで書かないので mismatched・unreadable・id_duplicate だけが出る）、{対象} は minutes・
# work・data・routine。file は 1_Communication/Minutes/・3_Work/・3_Work/Routine/ から、データは project からの相対
# （_RELATIVE_PATHS が project からの相対に直す）。値（題名・人名・話題）は残さず、ID・Property・理由の名前だけ。
# - {頭}_tag_scanned: 件数（incomplete は書く物＝タグの無い物と欠けたタグ、absent はそのうちタグの無い物、complete、
#   tagged は型の定義に合うタグの付いた物＝complete と欠けたタグ（Issue #115）、mismatched は形の合わないタグ、
#   unreadable は読めない物）と、選んだ件数・上限
# - {頭}_tag_mismatched: 形の合わないタグ。書き換えない（消せば次の整備で付け直す）。reasons: unknown_key は型の定義
#   に無いキー（古い形）、no_tag は先頭の塊の無い TAG.md、too_large は 256 KiB 超の TAG.md、invalid_frontmatter・
#   invalid_yaml・not_mapping・yaml_alias・duplicate_key は読めない塊、bad_id・id_type_mismatch・target_type_mismatch
#   は ID の形と型、not_text・not_list・not_one_line・blank・too_long・too_many・not_datetime は値
# - {頭}_tag_unreadable: タグのファイルを開けない（link・hardlink・path_too_long・unreadable・invalid_name）
# - {頭}_tag_started / _tagged / _tag_changed / _tag_failed / _tag_settled: 聞いた Property（asked。タグの無い議事録は
#   participants・topics、ほかは空の topics だけ）、書いたキー（added）・答えが空で書かなかったキー（empty）、mode
#   （new は新しいタグ、fill は空のキーの書き足し）、ID、確認台帳の引き継ぎ（ledger）。失敗の理由は tag_refused
#   （共有の write_tag が書かなかった。detail は理由の名前）・verify_mismatch（読み直すと型に合わない・ID が違う）・
#   invalid_output（LLM の応答が形に合わない。detail は規則の名前）・tag_changed・write_failed など
# - {頭}_tag_id_reissued: 同じ ID が 2 か所にあり、前回の目次（書き換える前の ALL_INDEX.md）と同じ場所の側を元として、
#   ほかの場所（file）に新しい ID を付け直した（old_id → new_id。共有の replace_id）。_reissue_failed は理由の名前
# - {頭}_tag_id_duplicate: 同じ ID が 2 か所以上にあり、元を決められない（前回の目次に無い・前回も重なっていた・
#   どれも動いた。ルーチンは常にこれ）。どれも書き換えず、目次には両方載る
# - {対象}_index_link_broken: id の Property（field。previous_work・routine）の指す ID（target）が指す先の目次に無い
# - {対象}_index_written: listed は載せた行、not_listed は ID の無いタグ・形の合わないタグなど、duplicates・
#   broken_links は件数。outcome no_routines はルーチンも目次も無い、reissue_failed は ID を付け直せず未記入。行は JSON
#   （- {"id": …, "path": …}）で日時の新しい順、最新の印・切り詰めは無い。_index_line_truncated・reissued は以前の版だけ
# - data_folders_state_written / _removed / _failed: データのフォルダの管理用の値
#   .doggies/doberman/tag-state/{ID}.json（指紋・件数・実行番号）を書いた・どのタグにも無い ID の物を消した・失敗した
for _prefix in ("minutes", "work", "data_folders", "routine"):
    _VOCABULARY[f"{_prefix}_tag_scanned"] = ((), (*_TAG_COUNTS, "selected", "limit"), (), False)
    _VOCABULARY[f"{_prefix}_tag_mismatched"] = (("reasons",), (), ("file",), False)
    _VOCABULARY[f"{_prefix}_tag_unreadable"] = (("reason",), (), ("file",), False)
    _VOCABULARY[f"{_prefix}_tag_started"] = (("asked",), ("input_bytes",), ("file",), False)
    _VOCABULARY[f"{_prefix}_tagged"] = (
        ("id", "mode", "added", "empty", "asked", "ledger", "reason"),
        ("elapsed_ms",),
        ("file",),
        False,
    )
    _VOCABULARY[f"{_prefix}_tag_changed"] = (("reason",), (), ("file",), False)
    _VOCABULARY[f"{_prefix}_tag_failed"] = (("reason", "detail"), doctor_data.TAG_FAILED_NUMBERS, ("file",), True)
    _VOCABULARY[f"{_prefix}_tag_settled"] = (
        ("halted",),
        ("processed", "written", "changed", "failed", "remaining", "unprocessed", "carried_over"),
        (),
        False,
    )
    _VOCABULARY[f"{_prefix}_tag_id_reissued"] = (("old_id", "new_id", "ledger"), (), ("file",), False)
    _VOCABULARY[f"{_prefix}_tag_id_reissue_failed"] = (("id", "reason"), (), ("file",), True)
    _VOCABULARY[f"{_prefix}_tag_id_duplicate"] = (("id", "decided"), (), ("files",), False)
for _target in ("minutes", "work", "data", "routine"):
    _VOCABULARY[f"{_target}_index_link_broken"] = (("field", "target"), (), ("file",), False)
    _VOCABULARY[f"{_target}_index_line_truncated"] = (("columns",), ("bytes",), ("file",), False)
    _VOCABULARY[f"{_target}_index_written"] = (
        ("outcome", "reason"),
        (
            "listed",
            "not_listed",
            "mismatched",
            "unreadable",
            "reissued",
            "duplicates",
            "broken_links",
            "pages",
            "bytes",
            "errno",
            "winerror",
        ),
        (),
        False,
    )
_VOCABULARY["data_folders_state_written"] = (("id",), ("files",), ("file",), False)
_VOCABULARY["data_folders_state_removed"] = (("id",), (), (), False)
_VOCABULARY["data_folders_state_failed"] = (("action", "id", "reason"), (), (), False)
# 案件の整備定義（#3207）。Issue #90 で読まなくなった。それより前の run を読むためだけに残す。
_VOCABULARY["definition_loaded"] = (
    ("target", "outcome", "sha256", "fields"),
    ("field_count", "criteria_bytes", "bytes"),
    (),
    False,
)
_VOCABULARY["definition_rejected"] = (("target", "reason", "keyword", "location", "sha256"), ("bytes",), (), True)
# 案件のフォルダ構成 MAINTENANCE.md（#3393、#3613）。語彙の意味は上の docstring。フォルダの名前（folders）と
# 見つけたファイル（file）は名前だけ写す。説明・基準は RunLog に無い。
# 会話で合意した整理ルールの保存・拒否。保存先は相対パスで残す（_RELATIVE_PATHS）。
_VOCABULARY["maintenance_rule_saved"] = (("target", "outcome"), (), (), False)
_VOCABULARY["maintenance_rule_rejected"] = (("target", "reason", "location"), (), (), True)
_VOCABULARY["maintenance_loaded"] = (
    ("target", "outcome", "organize", "sha256"),
    ("folder_count", "criteria_bytes", "bytes"),
    ("file", "folders"),
    False,
)
_VOCABULARY["maintenance_rejected"] = (
    ("target", "reason", "keyword", "location", "sha256"),
    ("bytes",),
    ("file",),
    True,
)
# MAINTENANCE.md のフォルダへしまう判断の記録 .doggies/doberman/bury/{target}.json（#3393。受け渡しの
# .doggies/doberman/patrol/bury.json とは別）。読めない・形が違う・MAINTENANCE.md が変わった（reset）記録は使わず、
# 判断し直す。書けなかったときも、その実行の判断で移す。
for _event in ("bury_store_unreadable", "bury_store_invalid", "bury_store_reset", "bury_store_write_failed"):
    _VOCABULARY[_event] = (("target", "reason"), ("judged", "dropped"), (), False)
# MAINTENANCE.md による bury（#3393、``bury.py``）。移動・予定・動かさなかったもの・失敗・まとめは日付の移動と同じ
# イベントに layout: maintenance が付く（layout が無ければ日付の整理）。データは data_ で始まる同じ形のイベント。
# 判断は {target}_bury_judge_started / _judged（folder は選んだフォルダの名前か _undecided）/ _judge_failed。
for _target in ("minutes", "data", "work"):
    _VOCABULARY[f"{_target}_bury_judge_started"] = ((), ("input_bytes",), (), False)
    _VOCABULARY[f"{_target}_bury_judged"] = ((), ("elapsed_ms",), ("folder",), False)
    _VOCABULARY[f"{_target}_bury_judge_failed"] = (("reason", "detail"), doctor_data.TAG_FAILED_NUMBERS, (), True)
# 共通の backend が書く接続・応答の失敗（#3259。Husky の doctor と同じ語）。理由・段階・例外の型と、起動から失敗までの
# 時間・子の終了コード・同時の接続数を写す。子の stderr の末尾（``stderr_tail``）は本文になりうるので RunLog に留める。
# Codex のターンの失敗は provider の分類名（``provider_cause``）と HTTP ステータス（``http_status``）も写す（#32）。
# 理由 ``provider_rate_limited`` は provider の再試行が HTTP 429 で尽きたもの（待てば通りうる）。provider の
# メッセージ（``message``）は RunLog に留める。
_VOCABULARY["backend_failure"] = (
    ("provider", "reason", "phase", "error_type", "provider_cause"),
    ("elapsed_ms", "exit_code", "concurrent_connects", "http_status"),
    (),
    True,
)
# 端末の会話の画面（#3424、run_kind ``chat-interactive``）が、子の ``doberman chat --json`` の寿命を残す語。
# 画面は Husky と共通の部品（``commands/conversation_screen``）で、Husky の doctor の ``_INTERACTIVE_EVENTS`` と同じ語。
# 本文・argv・stderr・project のパスは写さない。子の RunLog（``child_runlog_dir``）はフォルダの名前だけを写す。
# 子を起動できない・入力を送れない・子を kill した・wire を読めないときは失敗に数える。
_VOCABULARY["interactive_started"] = (("backend",), (), (), False)
_VOCABULARY["chat_spawned"] = ((), ("pid",), (), False)
_VOCABULARY["chat_spawn_failed"] = (("error_type",), (), (), True)
_VOCABULARY["chat_ready"] = ((), ("seconds",), ("child_runlog_dir",), False)
_VOCABULARY["chat_exited"] = (
    ("ended_reason",),
    ("pid", "exit_code", "unparsed_lines"),
    ("child_runlog_dir",),
    False,
)
_VOCABULARY["stdin_written"] = (("message_type",), ("prompt_chars",), (), False)
_VOCABULARY["stdin_write_failed"] = (("message_type", "error_type"), (), (), True)
_VOCABULARY["close_requested"] = (("via", "reason"), ("queued",), (), False)
_VOCABULARY["close_waited"] = ((), ("seconds",), (), False)
_VOCABULARY["chat_killed"] = (("reason", "method", "result", "error_type"), ("pid", "returncode"), (), True)
_VOCABULARY["interactive_exit"] = (("via",), (), (), False)
_VOCABULARY["wire_line_unparsed"] = ((), ("length",), (), True)
_VOCABULARY["wire_line_too_long"] = ((), (), (), True)


def _read_log(project: Path, path: Path) -> str:
    if not path.resolve().is_relative_to(project.resolve()):
        raise ValueError("log_outside_project")
    return path.read_text(encoding="utf-8")


def _read_events(project: Path, run: Path) -> list[dict]:
    records = [json.loads(line) for line in _read_log(project, run / "events.jsonl").splitlines() if line.strip()]
    if any(not isinstance(record, dict) or not isinstance(record.get("payload", {}), dict) for record in records):
        raise ValueError("doberman_log_invalid_record")
    return records


def _name(value: object) -> str | None:
    return value if isinstance(value, str) and _NAME.fullmatch(value) else None


def _names(value: object) -> str | list[str] | None:
    """名前か、名前の一覧（足したキーなど）。"""
    if isinstance(value, list):
        return [name for item in value[:100] if (name := _name(item))]
    return _name(value)


def _file(value: object) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    name = value.replace("\\", "/").rsplit("/", 1)[-1]
    return name if len(name) <= 300 else None


def _files(value: object) -> str | list[str] | None:
    if isinstance(value, list):
        return [name for item in value if (name := _file(item))]
    return _file(value)


# RunLog の議事録・データのパスの起点（``minutes_ledger.MINUTES_RELDIR``・``data_scan.DATA_RELDIR``）。
# data_scan・data_tags は LLM の部品まで読み込むので import しない。
_MINUTES = "1_Communication/Minutes/"
_DATA = "2_Data/"
_WORK = f"{WORK_DIR.as_posix()}/"
_ROUTINE = f"{_WORK}Routine/"
_BURY_MOVE = ("from", "to")
_DATA_FILE = ("file",)

#: 名前だけでは場所が分からないので、相対パスのまま写すフィールド（#3211）。event → (起点, フィールド)。
#: RunLog の値は起点からの相対で、doctor は起点を前に付けて project からの相対パスにする（#3257）。
_RELATIVE_PATHS: dict[str, tuple[str, tuple[str, ...]]] = {
    **{f"{target}_sniffed": ("", ("pages",)) for target in _SNIFF_TARGETS},
    "target_index_listed": ("", ("pages",)),
    **{
        f"{prefix}_{event}": (base, ("file", "files"))
        for prefix, base in (("minutes", _MINUTES), ("work", _WORK), ("data_folders", ""), ("routine", _ROUTINE))
        for event in (
            "tag_mismatched",
            "tag_unreadable",
            "tag_started",
            "tagged",
            "tag_changed",
            "tag_failed",
            "tag_id_reissued",
            "tag_id_reissue_failed",
            "tag_id_duplicate",
        )
    },
    **{
        f"{target}_{event}": (base, ("file",))
        for target, base in (("minutes", _MINUTES), ("work", _WORK), ("data", ""), ("routine", _ROUTINE))
        for event in ("index_link_broken", "index_line_truncated")
    },
    "data_folders_state_written": ("", ("file",)),
    **doctor_data.RELATIVE_PATHS,  # 整理ルールの保存と、標準の MAINTENANCE.md を置く maintenance-init（#9）
    "patrol_source_skipped": ("", ("path",)),
    "maintenance_rule_rejected": ("", ("path", "location")),
    "minutes_buried": (_MINUTES, _BURY_MOVE),
    "minutes_bury_planned": (_MINUTES, _BURY_MOVE),
    "minutes_bury_failed": (_MINUTES, _BURY_MOVE),
    "minutes_bury_kept": (_MINUTES, ("path",)),
    "work_buried": (_WORK, _BURY_MOVE),
    "work_bury_planned": (_WORK, _BURY_MOVE),
    "work_bury_failed": (_WORK, _BURY_MOVE),
    "work_bury_kept": (_WORK, ("path",)),
    "data_tag_unsupported": (_DATA, _DATA_FILE),
    "data_tag_gone": (_DATA, ("files",)),
    **dict.fromkeys(("data_tag_examined", "data_tag_examine_capped"), (_DATA, _DATA_FILE)),
    "data_tag_reused": (_DATA, _DATA_FILE),
    **{
        event: (_DATA, ("folder",))
        for event in (
            "data_folder_tag_started",
            "data_folder_tag_failed",
            "data_folder_tagged",
            "data_tag_grouped",
            "data_tag_headers_read",
            "data_tag_bundled",
            "data_tag_bundles_capped",
            "data_bundle_tag_started",
        )
    },
    "data_bundle_tag_failed": (_DATA, ("folder", "file")),
    "data_tag_backed_up": (_DATA, ("folder",)),
    "data_tag_excerpted": (_DATA, _DATA_FILE),
    "data_tag_started": (_DATA, _DATA_FILE),
    "data_tagged": (_DATA, _DATA_FILE),
    "data_tag_changed": (_DATA, _DATA_FILE),
    "data_tag_failed": (_DATA, _DATA_FILE),
    "data_buried": (_DATA, _BURY_MOVE),
    "data_bury_planned": (_DATA, _BURY_MOVE),
    "data_bury_failed": (_DATA, _BURY_MOVE),
    "data_bury_kept": (_DATA, ("path",)),
    **{
        f"{target}_{event}": (base, ("path",))
        for target, base in (("minutes", _MINUTES), ("data", _DATA), ("work", _WORK))
        for event in ("bury_judge_started", "bury_judged", "bury_judge_failed")
    },
}


def _relative(value: object, base: str = "") -> str | list[str] | None:
    """相対パス（``/`` 区切り。絶対パス・``..``・``\\`` を含むものは写さない）。一覧なら写せるものだけ。"""
    if isinstance(value, list):
        return [path for item in value[:100] if isinstance(path := _relative(item, base), str)]
    if not isinstance(value, str) or not value or len(value) > 300 or "\\" in value or value.startswith("/"):
        return None
    if value == ".":  # 起点そのもの（議事録のフォルダがリンクだったとき）
        return base or None
    return None if ".." in value.split("/") or ":" in value else base + value


def _number(value: object) -> int | float | list[int | float] | None:
    """数値か、数値の配列（束ごとの件数・バイト数）。"""
    if isinstance(value, list):
        return [number for item in value[:100] if isinstance(number := _number(item), (int, float))]
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return value
    return None


def _inspect_summary(run: Path, project: Path) -> dict:
    try:
        summary = json.loads(_read_log(project, run / "summary.json"))
    except FileNotFoundError:
        return {"result": "interrupted", "evidence": "summary_missing"}
    if not isinstance(summary, dict):
        raise ValueError("doberman_log_invalid_summary")
    report: dict = {}
    if started_at := _name(summary.get("started_at")):
        report["started_at"] = started_at
    status = summary.get("status")
    if status == "completed":
        report["result"] = "completed"
    elif status == "failed":
        report["result"] = "error"
        if error_type := _name(summary.get("error_type")):
            report["error_type"] = error_type
        reasons = summary.get("failed_reasons")
        if isinstance(reasons, list):
            names = [_name(item.get("reason")) for item in reasons if isinstance(item, dict)]
            # イベントと同じ表で今の名前にする（同じ 1 件が旧名と新名で 2 つ並ばないように、#3399）。
            report["failed_reasons"] = [_LEGACY_REASONS.get(name, name) for name in names if name]
    elif status == "running":
        report |= {"result": "interrupted", "evidence": "summary_status_running"}
    else:
        raise ValueError("doberman_log_invalid_status")
    return report


def _memory_operation(payload: dict) -> dict:
    """許可した探索量と成否だけ。検索語・説明・本文は写さない。"""
    operation: dict = {}
    if command := _name(payload.get("command")):
        operation["command"] = command
    if isinstance(path := payload.get("path"), str) and len(path) <= 300:
        operation["path"] = path
    if type(payload.get("ok")) is bool:
        operation["ok"] = payload["ok"]
    if reason := _name(payload.get("reason")):
        operation["reason"] = reason
    # 利用者が desktop で直した記憶（#3079）。無ければ犬の操作。
    if payload.get("origin") == "desktop":
        operation["origin"] = "desktop"
    for key in (
        "scanned_count",
        "scanned_bytes",
        "matched_count",
        "returned_count",
        "returned_bytes",
        "invalid_metadata_count",
        "omitted_count",
        "elapsed_ms",
    ):
        value = payload.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
            operation[key] = value
    if type(payload.get("scan_complete")) is bool:
        operation["scan_complete"] = payload["scan_complete"]
    metadata_reasons = payload.get("invalid_metadata_reasons")
    if isinstance(metadata_reasons, dict):
        allowed = {
            "unterminated_frontmatter",
            "header_too_large",
            "invalid_mapping",
            "invalid_description_type",
            "description_too_long",
            "invalid_yaml",
        }
        operation["invalid_metadata_reasons"] = {
            key: value
            for key, value in metadata_reasons.items()
            if key in allowed and type(value) is int and value >= 0
        }
    return operation


def _vocabulary_entry(event: str, payload: dict) -> dict:
    names, numbers, files, _ = _VOCABULARY[event]
    entry: dict = {"event": event}
    # 真偽を写すフィールド。history の理由と changed・truncated の読み方は context_files.append_history（#3731）
    flags = ("ok", "changed", "truncated") if event in ("context_file_operation", "history_operation") else ()
    flags += {
        "codex_mcp_scope": ("inherited_user_mcp",),
        "cli_ask_resolved": ("confined",),
        "chat_turns_read": ("complete",),  # 1 会話の本文を欠けなく返せたか（#183）
        "patrol_check_settled": ("settled",),  # 自動整備が確認に片付けを記録したか（#238）
    }.get(event, ())
    entry |= {flag: payload[flag] for flag in flags if type(payload.get(flag)) is bool}
    for flag in ("due", "recorded", "settled", "previous_settled"):  # 時期の判定と停止・確認の記録（#3489、#223、#238）
        if event in ("patrol_due_checked", "patrol_stop_recorded") and type(payload.get(flag)) is bool:
            entry[flag] = payload[flag]
    if event == "backend_failure" and isinstance(payload.get("stderr_tail"), str):
        entry["stderr_tail_recorded"] = True  # 中身は RunLog の events.jsonl で読む（#3259）
    if key := _name(payload.get("turn_key")):
        entry["turn_key"] = key
    entry |= {field: value for field in names if (value := _names(payload.get(field)))}
    if "message" in entry and not (isinstance(entry["message"], str) and _REASON.fullmatch(entry["message"])):
        del entry["message"]
    entry |= {field: value for field in numbers if (value := _number(payload.get(field))) is not None}
    entry |= {field: value for field in files if (value := _files(payload.get(field))) is not None}
    base, relative = _RELATIVE_PATHS.get(event, ("", ()))
    entry |= {field: value for field in relative if (value := _relative(payload.get(field), base))}
    return entry


def _tool_not_found(payload: dict) -> dict | None:
    preview = payload.get("content_preview")
    if payload.get("is_error") is not True or not isinstance(preview, str):
        return None
    if not (found := _TOOL_NOT_FOUND.search(preview)):
        return None
    return _vocabulary_entry("tool_not_found", {"turn_key": payload.get("turn_key"), "tool": found.group(1)})


def _current_event(event: str, payload: dict) -> str:
    """改名前のイベント名を今の名前にする。``sniff_status*`` は payload の ``target`` で対象ごとの名前へ。"""
    if event in _LEGACY_SNIFF_EVENTS and (target := payload.get("target")) in _SNIFF_TARGETS:
        return f"{target}{_LEGACY_SNIFF_EVENTS[event]}"
    return _LEGACY_EVENTS.get(event, event)


def _inspect_events(records: list[dict]) -> dict:
    report: dict = {}
    events = []
    memory = []
    for record in records:
        event, payload = record.get("event"), record.get("payload", {})
        event = _current_event(event, payload) if isinstance(event, str) else event
        if event in ("key_context_changed", "memory_changed"):
            # true=変わった / false=変わらない / null=判定不能。基本文脈と共有メモリは別々（#2583）。
            changed = payload.get("changed")
            report[event] = changed if type(changed) is bool else None
        elif event == "memory_operation":
            memory.append(_memory_operation(payload))
        elif event == "tool_result" and (entry := _tool_not_found(payload)) is not None:
            events.append(entry)
        elif event in _VOCABULARY:
            events.append(_vocabulary_entry(event, payload))
    if events:
        report["events"] = events
    if memory:
        report["memory_operations"] = memory
    return report


def _failures(report: dict) -> list[str]:
    failures = []
    if report.get("result") == "interrupted":
        failures.append(report["evidence"])
    elif report.get("result") == "error":
        # mark_failed で理由を積んだ run は、その理由が失敗の名前になる（status_failed を重ねない）。
        reasons = report.get("failed_reasons") or []
        if "error_type" in report or not reasons:
            failures.append(report.get("error_type", "status_failed"))
        failures.extend(reasons)
    failures.extend(entry["event"] for entry in report.get("events", ()) if _VOCABULARY[entry["event"]][3])
    failures.extend(
        f"{entry['event']}_failed:" + entry.get("reason", "missing_reason")
        for entry in report.get("events", ())
        if entry["event"] in ("context_file_operation", "history_operation") and entry.get("ok") is False
    )
    failures.extend(
        "response_failed:" + entry.get("reason", "missing_reason")
        for entry in report.get("events", ())
        if entry["event"] == "response_finished" and entry.get("outcome") == "failed"
    )
    failures.extend(
        "child_runtime_differs"
        for entry in report.get("events", ())
        if entry["event"] == "confined_entrypoint" and entry.get("source") == "path"
    )
    failures.extend(
        ":".join(filter(None, ("memory_operation_failed", operation.get("reason"))))
        for operation in report.get("memory_operations", ())
        if operation.get("ok") is False
    )
    if "log_error" in report:
        failures.append(report["log_error"])
    # 同じ理由の名前は 1 回だけ（summary の理由と同名の事象が重なる。件数は events で読む）。
    return list(dict.fromkeys(failures))


def _log_error(exc: Exception) -> str:
    if isinstance(exc, json.JSONDecodeError):
        return "doberman_log_invalid_json"
    return str(exc) if isinstance(exc, ValueError) else type(exc).__name__


def _load_events(project: Path, run: Path) -> tuple[list[dict] | None, str | None]:
    """``events.jsonl`` の記録。無ければ ``(None, None)``、読めなければ ``(None, 理由の名前)``。"""
    if not (run / "events.jsonl").exists():
        return None, None
    try:
        return _read_events(project, run), None
    except (OSError, ValueError) as exc:
        return None, _log_error(exc)


def _sniff_kind(entries: list[dict] | None, error: str | None) -> tuple[str, str]:
    """``{時刻}-sniff`` の実行の種類と根拠。改名前の整備なら ``patrol``、今の調べるだけなら ``sniff``（#3399）。

    見分けられなければ ``patrol`` に倒す（整備の実行を診断から落とさないため）。
    """
    if entries is None:
        return "patrol", "events_unreadable" if error else "events_missing"
    names = {entry.get("event") for entry in entries}
    if "sniff_started" in names:
        return "patrol", "sniff_started"
    if names & _SNIFF_MARKERS:
        return "sniff", "sniff_events"
    return "patrol", "no_sniff_marker"


def inspect_run(project: Path, run: Path) -> dict:
    """1 run の結果・失敗理由・文脈の変更・メモリ操作を、本文を読まずに返す。"""
    match = _RUN.fullmatch(run.name)
    kind = match[2] if match else None
    report: dict = {"run": run.name, "run_kind": _LEGACY_RUN_KINDS.get(kind, kind) if kind else None}
    entries, events_error = _load_events(project, run)
    if kind == "sniff":
        report["run_kind"], report["run_kind_evidence"] = _sniff_kind(entries, events_error)
    try:
        report |= _inspect_summary(run, project)
        if events_error is not None:
            report["log_error"] = events_error
        elif entries is not None:
            report |= _inspect_events(entries)
            started = [e["payload"].get("turn_key") for e in entries if e.get("event") == "turn_started"]
            if started:
                observed = any(
                    e.get("event") == "changes_observed" and e["payload"].get("turn_key") == started[-1]
                    for e in entries
                )
                report["last_turn_changes"] = "observed" if observed else "unconfirmed"
            if report.get("result") == "interrupted" and entries and (last := _name(entries[-1].get("event"))):
                report["last_event"] = last  # 途中で止められた実行が、どこまで進んでいたか（#3257）
            if report.get("run_kind") == "chat" and report.get("result") == "interrupted":
                report |= _chat_liveness(project, run, entries)
    except (OSError, ValueError) as exc:
        report["log_error"] = _log_error(exc)
    report["failures"] = _failures(report)
    return report


def _recent_reports(project: Path, limit: int) -> list[dict]:
    candidates = []
    for run in (project / ".doggies/logs/doberman").glob("*"):
        match = _RUN.fullmatch(run.name)
        if match is not None and run.is_dir():
            candidates.append(((match[1], int(match[3] or 1)), run))
    report = []
    timed_kinds: set[str] = set()
    latest_due = True  # 直近の到達の判定は、調べ直しを省いた run でも必ず出す（#223）
    for _, run in sorted(candidates, reverse=True):
        if len(report) == limit:
            break
        result = inspect_run(project, run)
        kind = result["run_kind"]
        events = result.get("events", ())
        timed = any("elapsed_ms" in entry for entry in events)
        skipped = any(entry["event"] == "patrol_source_skipped" for entry in events)
        first_due = kind == "patrol-due" and latest_due
        if (
            kind not in ("sniff", "context-proposal-status", "patrol-due")
            or result["failures"]
            or skipped
            or first_due
            or (timed and kind not in timed_kinds)
        ):
            report.append(result)
        if kind == "patrol-due":
            latest_due = False
        if timed:
            timed_kinds.add(kind)
    return report


def run_doctor(dir: str, *, limit: int = 5, json_output: bool = False) -> int:
    """直近の実行と履歴読取を診断し、診断自体も 1 つの RunLog に残す。"""
    project = Path(dir).resolve()
    if not project.is_dir():
        raise ValueError("project_directory_missing")
    report = _recent_reports(project, limit)
    with RunLog(cwd=project, dog="doberman", run_kind="doctor") as log:
        log.write_summary(
            check_type="doberman_run",
            run_count=len(report),
            error_count=sum(bool(result["failures"]) for result in report),
        )
    console = Console(highlight=False)
    if json_output:
        console.print_json(data={"runs": report})
    else:
        for result in report:
            console.print(json.dumps(result, ensure_ascii=False))
        if not report:
            console.print("ドーベルマンの実行記録がありません。")
    return int(not report or any(result["failures"] for result in report))


def _chat_liveness(project: Path, run: Path, entries: list[dict]) -> dict:
    from doggies.commands.session_lock import acquire_session_lock, SessionBusy, SessionLockError

    opened = next((e["payload"] for e in entries if e.get("event") == "chat_started"), {})
    key = opened.get("chat_key")
    if not key:
        return {"result": "unconfirmed", "evidence": "chat_identity_unavailable"}
    try:
        # 同じ会話を後から開いた実行は RunLog から探す。会話の記録に実行の名前を残さない（Issue #412）
        later = (e for o in run.parent.glob("*-chat*") if o.name > run.name for e in _load_events(project, o)[0] or ())
        if any(e.get("event") == "chat_started" and e["payload"].get("chat_key") == key for e in later):
            return {"result": "interrupted", "evidence": "newer_chat_run"}
        with acquire_session_lock(project, key, dog="doberman"):
            return {"result": "interrupted", "evidence": "chat_lock_released_without_terminal"}
    except SessionBusy:
        return {"result": "running", "evidence": "chat_lock_held"}
    except (OSError, ValueError, SessionLockError, pinned_files.JournalError):
        return {"result": "unconfirmed", "evidence": "chat_liveness_unreadable"}
