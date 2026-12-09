"""``doggies doctor doberman`` の語彙のうち、データのタグと目次の行（#3501。``doctor.py`` の行数を収めるため分けた）。

形は ``doctor._VOCABULARY`` と同じ: event → (写す名前のフィールド, 写す数値のフィールド, 写すファイル名のフィールド,
失敗に数えるか)。``doctor.py`` が ``_VOCABULARY`` に足す。

Issue #90 からデータのタグはフォルダごとに型の定義の 4 つのキー（id・name・date・topics）だけを書き、ファイルの行・束・
根拠・案件の項目を持たない。タグの整備のイベントは ``doctor.py`` の ``data_folders_*``（議事録・作業と同じ手順）で、
下の ``data_folder_tagged`` の行の数・束（``data_tag_bundled`` など）・``data_tag_grouped``・``data_tag_backed_up`` と
``basis_*`` は Issue #90 より前の実行にだけ残る（古い RunLog を読むために語彙を残す）。ファイル 1 件を聞く
``data_tag_started``・``data_tagged``・``data_tag_failed`` は、しまう段（bury）が散らばったファイルを聞くときに
今も出る。

データのタグ（``patrol --target data``、#3212）は、調べた・動いた・消えた件数、データごとの結果と理由、
抜粋を作れなかった理由、退避した目次の名前を出す（値は出さない）。データは project からの相対パスで出す（#3257）。
``data_folder_tagged`` の ``outcome`` が ``unchanged`` のフォルダは、``tagged_run_id`` のほかは前と同じなので書き直して
いない（#3531）。
手動整備で提供元が HTTP 429 を返したとき（#57）、``data_tag_settled`` の ``halted`` に停止理由、
``unprocessed`` に送信を見送った説明の件数を出す。見送った説明・振り分けごとの対象は ``data_llm_deferred``。
停止前に得た直置きのデータの説明を再利用したときは ``data_tag_reused`` の ``source`` が ``pending_loose_tag``。
概要の根拠（#3502）は、抜粋ごとの ``basis``（``read``・``partial``・``name_only``・``unopened``）と、整備後の全
TAG.md の根拠ごとの件数（``data_tag_settled`` の ``basis_*``）、フォルダごとの読めていない件数
（``data_folder_tagged`` の ``unread``）で出る。文字の層が無い PDF は抜粋の理由 ``no_text_layer``
（``text_chars`` は抜き出せた文字数）。メール（``.eml``）と ZIP は抜粋の ``format`` が ``email``・``zip``（#3522）。
Outlook のメール（``.msg``）は ``outlook`` で、本文の出どころが ``body``、``broken`` の内訳が ``error``（#3526）。
スキャンした PDF と画像のファイル（#3560）は、画像として渡すときだけ抜粋の ``images``（枚数）・``image_bytes``
（JPEG の合計）を持ち、``outcome`` は ``ok``。画像のファイルの ``format`` は ``image``、``image_pixels`` は元の幅×高さ。
画像を渡せなかった行の理由は ``image_unsupported``（画像を渡せない接続先）・``image_rejected``（LLM が受け付け
なかった）。
画像を渡した・落とした・名前だけの行を聞き直した件数は ``data_tag_settled`` の ``images_sent``・``images_dropped``・
``images_retried``、聞き直しの元の失敗は ``data_tag_image_rejected``。
件数の多いフォルダの束（#3503）は、束ごとに規則の名前（``data_tag_bundled`` の ``rule``: ``auto_mail`` は自動送信の
メールを送信元ごと、``numbered_names`` は数字だけが違う名前）・フォルダ・件数・束の印（``bundle``）・引き継いだか
（``outcome``: ``kept``・``new``）を出す。送信元・名前の型・件名は出さない。メールのヘッダを読んだ件数・自動送信の
件数・読めなかった件数・バイト数は ``data_tag_headers_read``、上限で載せなかった束の数は ``data_tag_bundles_capped``、
束の説明の呼び出しは ``data_bundle_tag_started``・``data_bundle_tag_failed`` で出る。

文脈メンテの道具の手順（#3714）: めったに使わない手順（フォルダの整理のしかた・探し方を決める手順）を
``maintenance``・``usecase`` の最初の結果に添えたことは ``context_procedure_sent`` の ``procedure`` で出る。
会話のプロセスごとに道具ごと 1 回だけで、2 回目以降は添えない。Codex では道具の呼び出しごとの ``context-operation`` に
残る。探し方を決め始めた ``usecase_started``（``usecase`` の ``start``）は、候補と見直しの数、中身が欠けた物の id
（``unavailable``）、``track.json`` を読めなかった理由（``track_error``）を出す。

基本文脈の字数（#3677）: ``key_context_size`` に、数えたファイルの名前（``files``）と同じ順の字数（``chars``）、合計
（``total``）、文字数上限（``limit``。以前の RunLog は ``line``）、上限との関係（``state``: ``over``・``within``）、
読めなかったファイル（``unreadable``。合計に含めず、名前だけ残す）を出す。会話では毎ターン残り、
最初のターンか（``turn``: ``first``・``continued``）と、整理の手順を前置したか
（``procedure``: ``tidy``・``none``。自動の更新案では常に ``none``）も出す。
``sniff`` でも同じ名前で残る（``turn``・``procedure`` は無い）。上限を超えても書き込みは拒まないので、失敗に数えない。

標準の MAINTENANCE.md を置く ``maintenance-init``（#9、実行の種類も同じ名前）は、置いた対象を ``maintenance_seeded``
（対象・相対パス・内容のハッシュ）、置かなかった対象を ``maintenance_seed_skipped``（対象・理由・相対パス）に出す。
理由は ``exists``（既にある）・``rejected``（今のファイルが拒否されている）・``missing_target``（対象フォルダが
無い）なら利用者の状態で、``lock_busy``（別の書き込みが文脈のロックを持っていた。どの対象も書いていない）・``io_error``・
``unsafe_entry``（リンクなど）なら失敗で level が error になる。``--dry-run`` は ``maintenance_seed_planned`` に
対象と、置く予定（``planned``）か飛ばす理由を出す。
"""

from __future__ import annotations

# 1 件の失敗の数値。時間切れ（理由 ``timeout``、#3260）は待った秒数と上限を持つ。
TAG_FAILED_NUMBERS = ("errno", "winerror", "waited_seconds", "limit_seconds")
VOCABULARY: dict[str, tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...], bool]] = {}
# データのタグと目次（#3501）。抜粋・種類・概要・話題・受領元・短い名前の値は RunLog に無い。file・files は
# 2_Data/ からの相対パス、folder は TAG.md を付けるフォルダ（末尾が /。_RELATIVE_PATHS、#3257）。件数の
# incomplete・fields_missing・complete はフォルダ、unexamined はファイル（直置きを含む）の数。案件の整備定義（#3255）の
# 聞いた項目は data_folder_tagged の asked（名前だけ）。上限に当たったフォルダは揃った行までを書き（waiting は
# 聞けなかったファイルの数）、次の実行が続きを聞く。
VOCABULARY["data_tag_scanned"] = (
    (),
    (
        "folders",
        "complete",
        "incomplete",
        "fields_missing",
        "unexamined",
        "unsupported",
        "gone",
        "grouped",
        "loose",
        "cached",
        "limit",
    ),
    (),
    False,
)
VOCABULARY["data_tag_unsupported"] = (("reason",), (), ("file",), False)
VOCABULARY["data_tag_gone"] = ((), (), ("files",), False)
VOCABULARY["data_hash_cache_unreadable"] = (("reason",), (), (), False)
VOCABULARY["data_hash_cache_write_failed"] = (("reason",), (), (), False)
# outcome が unreadable のファイルは TAG.md に「開けなかった」の行として載り、フォルダは落ち着く。落ち着いたフォルダの
# そのファイルは実行のたびに読み直してみる（読めたら作り直す。host で読めたら印だけを残し、次の子が作り直す、#3502）。
# data_changed（読む間に変わった）は次の実行に回す。自動整備では、読めた後に印（バイト数と更新日時）だけが変わった
# ファイルを同じ実行でもう 1 回だけ読む（聞いたフォルダも LLM に聞かずに読み直す）。1 回の実行で読むのは 2 回まで
# （data_scan.READ_LIMIT）で、上限に届いたので読まなかったことは data_tag_examine_capped に残る（#3609）。
# 自動整備の対象の state が left（理由 tried_this_run）なのは、同じ実行で聞いた・読めなかった・書けなかった・読む間に
# 変わった物だけが残ったとき。内訳は各対象の *_failed の理由・data_tag_examined の data_changed・data_tag_unsupported・
# data_tag_examine_capped で読む（#3609）。
VOCABULARY["data_tag_examined"] = (("outcome",), ("bytes", "elapsed_ms"), ("file",), False)
VOCABULARY["data_tag_examine_capped"] = ((), (), ("file",), False)
VOCABULARY["data_tag_budget_reached"] = (
    ("reason",),
    ("examined", "examined_bytes", "max_files", "max_bytes"),
    (),
    False,
)
# ファイル 1 件の呼び出し（種類・概要、直置きなら短い名前）。data_tag_reused の source が legacy は #78 より前の版
# だけで、以前のファイルごとのタグ（.doggies/doberman/data-tags/）から行を作り、LLM に聞いていない（今は読まない）。
# 抜粋（#3502）: purpose が ask は LLM に渡す資料、basis はこの実行で知った根拠の無い値（bury が判断に使った値）に
# 概要の根拠を足すためだけ（LLM は呼ばない。読む量の上限に数える）。basis は概要の根拠の名前（read・partial は抜粋を
# 途中で切った・name_only は中身を読めず名前と大きさだけ・unopened は開けなかった）。outcome の no_text_layer は、
# 読んだページの文字（text_chars、空白を除く）が 1 ページ平均 50 字未満の PDF（スキャンした画像など）。
# format の email（.eml）はヘッダ・添付の名前・本文の先頭、zip（.zip）は中のファイル名の一覧だけを読む（#3522）。
# どちらも outcome の broken はメール・ZIP として読めない（ヘッダが 1 つも無い・ZIP の終端が見つからない。Office の
# 形式は先頭が PK でないときも）。ZIP の形の形式（excel・powerpoint・word・zip）の too_large_to_excerpt は、中央
# ディレクトリ（名前の一覧）が 4 MiB を超えたので開いていない（excel はファイルが 20 MiB を超えたときも）。先頭 4 MiB
# より大きいメールと 200 件を超える ZIP は truncated（basis は partial）。パスワード付きの ZIP も名前は読めるので read。
# 件数（名前は出さない）: zip の files は中のファイル（フォルダの項目を除く）、locked はそのうちパスワード付き、
# email・outlook の attachments は添付（添付のメールを含む）。
# format の outlook（.msg）は olefile で項目だけを読む（#3526）。body は本文の出どころ: text・html（タグを落とした）・
# rtf_only（RTF だけなので展開せず partial）・too_large（本文が 4 MiB を超え開かず partial）・none。日付は元のヘッダの
# Date、無ければ送信日時を実行した PC の時刻帯で書く。too_large_to_excerpt は 100 MiB 超。error は broken・unreadable
# の内訳（例外を経由しない broken には付かない。ZIP の終端が無い・Word の本文の部品が無い・PDF を開けない・
# メールにヘッダが無いなど）: 例外のクラス名（OleFileError は olefile が構造の欠陥として止めた）か、not_ole（先頭が
# OLE でない）・no_mail_fields（OLE だがメールの項目が 1 つも無い）。
# 画像（#3560）: LLM に聞く抜粋（purpose が ask）では、文字の層が無い PDF の先頭 2 ページと、画像のファイル（format の
# image。.png・.jpg・.jpeg・.gif・.webp・.bmp・.tif・.tiff）の先頭 2 枚を、長辺 1568 px・1 枚 1 MiB までの JPEG にして
# 渡す（ディスクには書かない）。images は枚数、image_bytes は JPEG の合計バイト、image_pixels は元の画像の幅×高さ。
# 画像を作れたら outcome は ok で、3 ページ（枚）以上なら truncated（basis は partial）。too_large_to_excerpt は
# 画像のファイルが 50 MiB 超・画素が 4,000 万超・縮めても 1 MiB を超えた、broken は画像として読めない（error は例外の
# クラス名。UnidentifiedImageError は Pillow が形式を見分けられなかった）。PDF のページを描けなかったときも
# broken（error が付く）。purpose が basis の抜粋は画像を作らない（画像のファイルは unsupported_format）。
# 画像を渡せなかった行の理由: image_unsupported は画像を渡せない接続先、image_rejected は LLM が画像つきの依頼を
# 受け付けず、画像なしで聞き直した。
# 全体から取る段（#3597。purpose が ask のときだけ）: sampling は取り方。same_as_head は先頭の抜粋が切れていないので
# そのまま、head_and_windows は前半が先頭・後半が全体に等間隔の窓 6 つ（positions は各窓の始まりの全体での %、
# whole_chars は全体として読んだ字数。テキスト 8 MiB・PDF 500 ページ・Word の XML 8 MiB を超えた分は読まない）、
# head_and_slides は 21 枚目より後ろのスライドの冒頭（slides_shown は並べた枚数）、all_sheets は全シートの行数・先頭と
# 末尾の 3 行・16 列目より右（sheets_shown はシート数）、tiled_pages はスキャン PDF の先頭・1/4・1/2・3/4 のページを
# 2 ページずつ横に並べた画像 2 枚（pages_shown はページ番号）、head_only は切れているが先頭の抜粋のまま（ZIP・画像の
# ファイルは全体の段を持たない。全体の段で失敗したら sampling_error に例外のクラス名か読めなかった理由の名前）。
# 全体から取っても truncated のまま（basis は partial）。Excel は 16 行目・16 列目より先に文字があれば truncated。
VOCABULARY["data_tag_excerpted"] = (
    ("format", "outcome", "purpose", "basis", "body", "error", "sampling", "sampling_error"),
    (
        "chars",
        "pages_read",
        "text_chars",
        "files",
        "locked",
        "attachments",
        "images",
        "image_bytes",
        "image_pixels",
        "positions",
        "pages_shown",
        "slides_shown",
        "sheets_shown",
        "whole_chars",
        "elapsed_ms",
    ),
    ("file",),
    False,
)
# data_tag_started の images・image_bytes は依頼に載せようとした画像の枚数と JPEG の合計バイト（#3560。画像の中身は
# RunLog に無い）。画像を渡せない接続先なら名前だけで聞き、行の理由は image_unsupported。画像つきの呼び出しが画像と
# 関係しうる失敗（例外の reason が provider_error か無く、元が接続・時間切れでない）で終わったら
# data_tag_image_rejected（detail は例外の
# クラス名）を残し、開き直した backend で名前だけで 1 回聞き直す（行の理由は image_rejected）。認証・上限・接続・
# 時間切れは聞き直さず data_tag_failed になる。
VOCABULARY["data_tag_started"] = ((), ("input_bytes", "definition_bytes", "images", "image_bytes"), ("file",), False)
VOCABULARY["data_tag_image_rejected"] = (("detail",), (), ("file",), False)
VOCABULARY["data_tagged"] = (("mode", "reason", "asked", "inherited"), ("elapsed_ms",), ("file",), False)
VOCABULARY["data_tag_reused"] = (("source",), (), ("file",), False)
VOCABULARY["data_tag_failed"] = (("reason", "detail"), (*TAG_FAILED_NUMBERS, "input_bytes"), ("file",), True)
# フォルダの呼び出し（概要・話題と案件の項目。ファイルは読まず TAG.md の本文の行だけを資料にする）と TAG.md の書き込み。
# 件数が多い・本文が大きすぎるフォルダは種類ごとのまとめ（data_tag_grouped の reason が count・too_large）。
# 読めない TAG.md は、走査のときのバイト列を .doggies/doberman/data-tag-backups/ へ退避して作り直す
# （data_tag_backed_up。#78 より前の版は退避のときに読み直していた）。format 1 の TAG.md は reason が unknown_format、
# 印のある行に根拠の列が無いものは invalid_field（#78 より前の版は読めるタグとして行の種類・概要を引き継いでいた）。
# 開けなかった TAG.md（tag_unreadable）は退避できないので作り直さない（data_folder_tag_failed の reason が
# backup_failed、detail が tag_unreadable）。書く直前に今の TAG.md が走査のときと違えば data_tag_changed
# （tag_changed）。
# unread はフォルダの読めていない件数（件数から read・partial を引いたもの。開けなかったファイルも TAG.md の行に
# 載り、LLM が答えられず行の無いファイルも数える、#3502）。
# 名前の空白を詰めて書いた行・例（#3534）は作り直しの対象（incomplete）で、行の種類・概要は引き継ぐ（詰めた行は
# 名前の列だけを直し、LLM は呼ばない。rows_kept に数える）。rows_reused は #78 より前の版のログだけに出る
# （以前のファイルごとのタグから作った行の数）。
VOCABULARY["data_folder_tag_started"] = ((), ("input_bytes", "definition_bytes"), ("folder",), False)
VOCABULARY["data_folder_tag_failed"] = (("reason", "detail"), TAG_FAILED_NUMBERS, ("folder",), True)
VOCABULARY["data_llm_deferred"] = (("kind", "reason"), (), ("file",), False)
VOCABULARY["data_folder_tagged"] = (
    ("outcome", "listing", "asked"),
    (
        "rows_kept",
        "rows_new",
        "rows_reused",
        "waiting",
        "unread",
        "bundles",
        "bundles_asked",
        "bundles_waiting",
        "elapsed_ms",
    ),
    ("folder",),
    False,
)
VOCABULARY["data_tag_grouped"] = (("reason",), ("files",), ("folder",), False)
# 件数で grouped になるフォルダの束（#3503）。rule は auto_mail（自動送信のヘッダを持つ .eml・.msg を From ごと）・
# numbered_names（数字の並びを # に置き換えた名前の型ごと）。bundle は束の顔ぶれの印（送信元・名前の型は RunLog に
# 無い）。outcome の kept は印の合う行を引き継いだ、new は説明を聞く。説明を聞けなかった束は印の無い行で書かれ、
# フォルダの contents・groups は空になり、次の実行が聞き直す。フォルダの概要・話題は束と拡張子の行の顔ぶれ（groups）が
# 変わったときだけ聞き直す（data_folder_tagged の asked が空なら聞いていない）。
# data_tag_headers_read の files は .eml と .msg（元のメールのヘッダを読む。無ければ自動送信とみなさない、#3526）、
# bytes は 1 件 64 KiB までの見積もり（.msg は複合ファイルの表も読むので実際の量ではない）。
VOCABULARY["data_tag_headers_read"] = ((), ("files", "automatic", "failed", "bytes", "elapsed_ms"), ("folder",), False)
VOCABULARY["data_tag_bundled"] = (("rule", "bundle", "outcome"), ("files",), ("folder",), False)
VOCABULARY["data_tag_bundles_capped"] = ((), ("kept", "dropped"), ("folder",), False)
VOCABULARY["data_bundle_tag_started"] = (("rule", "bundle"), ("input_bytes",), ("folder",), False)
VOCABULARY["data_bundle_tag_failed"] = (
    ("reason", "detail", "bundle"),
    TAG_FAILED_NUMBERS,
    ("folder", "file"),
    True,
)
VOCABULARY["data_tag_backed_up"] = (("reason",), (), ("folder", "file"), False)
VOCABULARY["data_tag_changed"] = (("reason",), (), ("file",), False)
# basis_* は整備後の全 TAG.md の概要の根拠ごとの件数（#3502）。reused は #78 より前の版のログだけに出る（以前の
# ファイルごとのタグから作った行の数）。images_sent は画像を載せて
# 答えを得た件数、images_dropped は画像を作ったが載せられず名前だけで聞いた件数（image_unsupported・image_rejected）、
# images_retried は画像を渡す前に名前だけで書いた行（理由が no_text_layer の PDF・unsupported_format の画像）を
# 1 回だけ聞き直した件数（#3560。そのフォルダは整備の要るものに数える）。
VOCABULARY["data_tag_settled"] = (
    ("budget", "halted"),
    (
        "examined",
        "examined_bytes",
        "processed",
        "written",
        "reused",
        "changed",
        "failed",
        "unprocessed",
        "remaining",
        "basis_read",
        "basis_partial",
        "basis_name_only",
        "basis_unopened",
        "images_sent",
        "images_dropped",
        "images_retried",
    ),
    (),
    False,
)
# 目次 .doggies/index/data/ALL_INDEX.md（1 ファイル、bytes はその大きさ。pages は分けていたころの run だけ、#11）。
# 以前の形の目次は消さず、目次とも扱わない（#20。2_Data の中にあれば普通のデータ）。
VOCABULARY["data_index_scanned"] = ((), ("listed", "with_summary", "topics"), (), False)
VOCABULARY["data_index_written"] = (
    ("outcome", "reason"),
    ("listed", "pages", "bytes", "errno", "winerror"),
    (),
    False,
)
# ユースケースの目次 .doggies/index/{usecase}_INDEX.md（#3351。1 ファイル、pages は分けていたころの run だけ、#11）。
# 名前・件数・理由だけ（説明・言葉・案内は無い）。
# どの対象（data・minutes・work）の整備でも、その対象の目次の後に作り直す（#3572）。
# 拒んだ定義は失敗に数える（usecase は使えない名前なら null）。書けなかった目次は usecase_index_written の outcome
# （refused_unmarked・write_failed）、定義のフォルダを読めなかったのは usecase_index_settled の outcome（unreadable）。
# 古い実行では、議事録・作業の整備定義が拒まれていると、その対象（target）を条件に持つ目次は変えなかった（outcome
# skipped・reason target_unavailable・detail definition_rejected。失敗には数えない）。Issue #90 から整備定義は読まない。
# 定義の消えた目次は usecase_index_removed（reason は definition_gone）。
# Issue #93 から定義は型（type）と物（things）で書き、目次は 3 つの ALL_INDEX.md の行の話題の完全一致で集める。
# 拒否の理由に legacy_find（古い find の形）・duplicate_thing（物の名前の重なり）・duplicate_term（1 つの物の中の
# 言葉の重なり）がある。usecase_index_written の thing_hits は物ごとの件数（物の順）、empty_things は 1 件も
# 集まらなかった物の位置（0 始まり）、hits は 2 つの欄に載った行を 1 件と数えた数。outcome source_unreadable は
# ALL_INDEX.md を読めずに目次を書かなかった（reason は型の名前。会話の保存だけ）。
VOCABULARY["usecase_definition_rejected"] = (
    ("usecase", "reason", "keyword", "location", "sha256"),
    ("bytes",),
    (),
    True,
)
VOCABULARY["usecase_index_written"] = (
    ("usecase", "outcome", "reason", "target", "detail"),
    ("hits", "thing_hits", "empty_things", "pages", "bytes", "errno", "winerror"),
    (),
    False,
)
VOCABULARY["usecase_index_removed"] = (("usecase", "reason"), (), ("file",), False)
# 会話の道具 usecase（#3537、stage は reframe）。保存は usecase_definition_saved（outcome は written・
# unchanged、sha256 は保存した定義の版）、削除は usecase_definition_deleted（sha256 は消した定義の版）。目次は上と
# 同じ usecase_index_written・usecase_index_removed を stage reframe で残す。拒否は usecase_definition_rejected を
# stage reframe で残し、理由には定義の理由に加えて conflict（版が違う）・not_found・invalid_command・
# invalid_params・lock_busy・unsafe_entry・OSError の名前がある。read は残さない。
# 値（説明・言葉・案内・当たった行）は無い。
VOCABULARY["usecase_definition_saved"] = (("usecase", "outcome", "sha256"), ("bytes",), (), False)
VOCABULARY["usecase_definition_deleted"] = (("usecase", "sha256"), (), (), False)
# 探し方の候補（#3551）。decline で断った・save の candidate で定義にした候補の id と outcome（declined・
# already_declined・adopted・not_found・読めない理由）、残りの候補の数。
VOCABULARY["usecase_candidate_declined"] = (("candidate", "outcome"), ("remaining",), (), False)
VOCABULARY["usecase_candidate_adopted"] = (("candidate", "outcome", "usecase"), ("remaining",), (), False)
# 文脈メンテの道具に添えた手順の名前と、探し方を決め始めたとき（#3714）。意味は上の docstring。
VOCABULARY["context_procedure_sent"] = (("procedure",), (), (), False)
VOCABULARY["key_context_size"] = (
    ("state", "turn", "procedure"),
    ("chars", "total", "limit", "line"),
    ("files", "unreadable"),
    False,
)
VOCABULARY["usecase_started"] = (("unavailable", "track_error"), ("candidates", "reviews"), (), False)
# 見直し（#3559）。定義の保存（中身が変わった）・削除で、その名前を含む見直しを外した id と outcome（dropped・
# 読めない理由）。
VOCABULARY["usecase_review_dropped"] = (("usecase", "outcome", "review_ids"), (), (), False)
# sniff が読んだユースケースの定義（Issue #93）。outcome は定義のフォルダの状態（unreadable なら reason が例外の名前）、
# reasons は整備で拒まれる定義の理由の名前（定義の並び）、usecases はその名前（使えない名前は載せない）。
VOCABULARY["usecase_definitions_checked"] = (("outcome", "reason", "reasons", "usecases"), (), (), False)
# track の子が依頼文に載せた目次の話題（Issue #93）: 3 つの ALL_INDEX.md の行の数、載せた話題の数とその上限。
# 候補の物は話題で絞り、物の残らない候補は track_candidate_dropped の理由 no_topics。ALL_INDEX.md を読めなければ
# track_failed の理由 index_unreadable（見直しでは review_failed の detail）。track.json の前の版（候補が terms を
# 持つ）は、候補と分析済みの印を捨てて読む（断った候補と見直しは残る）。
VOCABULARY["track_topics"] = ((), ("rows", "topics", "max_topics"), (), False)
# usecase_index_settled（Issue #93 から）: sources は型ごとの ALL_INDEX.md の状態（loaded・absent・例外の名前）、
# rows は型ごとの行の数、skipped_rows は形の合わない行の数（どれも議事録・作業・データの順の一覧）。outcome
# source_unreadable は読めない型があったので、どの目次も書かず消さなかった（reason は最初の型の名前）。
# 古い実行の targets は走査した対象、unavailable は整備定義が拒まれて使えなかった対象の名前、
# data・minutes・work は対象ごとの当てる相手の数、untagged はタグの無いデータのフォルダの数。
# elapsed_ms は読みと書き込みに要した時間。
VOCABULARY["usecase_index_settled"] = (
    ("outcome", "reason", "targets", "unavailable", "sources"),
    (
        "rows",
        "skipped_rows",
        "definitions",
        "written",
        "unchanged",
        "rejected",
        "skipped",
        "failed",
        "removed",
        "ignored",
        "untagged",
        "data",
        "minutes",
        "work",
        "elapsed_ms",
    ),  # fmt: skip
    (),
    False,
)

# データの直置きのファイルを 1 件ずつ {YYYYMMDD}_{短い名前}/ へ移したものは layout が folder（#3501）。移した後の
# フルパスが 260 文字以上になるものは移さない（data_bury_kept の reason が path_too_long）。
# reason の名前と意味は bury.py の docstring の表が正本。元と先・1 件のパスは対象フォルダからの相対で写す。
VOCABULARY["data_buried"] = (("kind", "layout"), (), ("from", "to", "with", "to_folder"), False)
VOCABULARY["data_bury_planned"] = (("kind", "layout"), (), ("from", "to", "with", "to_folder"), False)
VOCABULARY["data_bury_kept"] = (("reason", "layout"), (), ("path",), False)
VOCABULARY["data_bury_failed"] = (
    ("kind", "reason", "rollback", "layout"),
    ("errno", "winerror"),
    ("from", "to"),
    True,
)
_BURY_COUNTS = ("moved", "planned", "kept", "failed", "stayed", "judged", "undecided", "judge_failed", "remaining")
VOCABULARY["data_bury_completed"] = (
    ("today", "mode", "layout"),
    (*_BURY_COUNTS, "cached_explanations", "judge_unprocessed"),
    (),
    False,
)

# 標準の MAINTENANCE.md を置く maintenance-init（#9）。飛ばした理由のうち lock_busy・io_error・unsafe_entry は run を
# mark_failed（理由が失敗の名前になる）、exists・rejected・missing_target は利用者の状態。
VOCABULARY["maintenance_seed_planned"] = (("target", "outcome"), (), (), False)
VOCABULARY["maintenance_seeded"] = (("target", "sha256"), (), (), False)
VOCABULARY["maintenance_seed_skipped"] = (("target", "reason"), (), (), False)
#: 整理ルールの置き場は project からの相対パスのまま写す（``doctor._RELATIVE_PATHS`` に足す）。
RELATIVE_PATHS: dict[str, tuple[str, tuple[str, ...]]] = {
    event: ("", ("path",))
    for event in (
        "maintenance_rule_saved",
        "maintenance_seed_planned",
        "maintenance_seeded",
        "maintenance_seed_skipped",
    )
}
