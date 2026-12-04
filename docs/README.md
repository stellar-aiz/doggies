# docs — 記録

**設計の正典は `AGENTS.md` の憲章 5 原則**（confinement / provider 非依存 / minimum deps / 決定論と積極的制約 / observability）。ここにある文書はその適用記録であって正典ではなく、コードと食い違ったらコードが正しい。

| 置き場 | 中身 | frontmatter |
|---|---|---|
| `docs/*.md` | 今のコードで正しいことが求められる手順書（[desktop-app](desktop-app.md) / [cli-settings](cli-settings.md) / [macos_development_setup](macos_development_setup.md) / [windows_development_setup](windows_development_setup.md) / [security-architecture](security-architecture.md)）。古くなったら直す | `kind: guide` |
| `docs/history/` | 日付順の記録。決定（なぜそう決めたか）と調査・PoC・実機 acceptance。現行仕様の写しにしない。不要になれば消してよい | `date` / `kind: decision \| report` / `principles`（適用した原則） |

記録の当時の事実は後の実測値で上書きしない。今の仕様と食い違う記録を残す場合は frontmatter に `status: obsolete`（現行の挙動の根拠にしない）または `status: unimplemented`（合意のみでコードが無い）と `reason:` を足す。印の無い記録は、書かれた日付の時点で正しかったものとして読む。

記録を足すときは `docs/history/YYYYMMDD_slug.md` に frontmatter を付けて置く。決定は「決定」と「なぜ」の 2 節、3KB 以内を目安にする。
誤記の訂正・重複の圧縮は本文で行い、訂正履歴を積み重ねない。
対象が消えたら必要な理由だけ後継へ移して削除する（git 履歴で読める）。
測定の原データ（CSV / JSON / JSONL / TXT）は記録本文から参照し、
本文の frontmatter と日付で位置づける。原データ自体に frontmatter は付けない。

顧客対応の案内方針など、コードの仕様とは別の業務知識は
[ナレッジ索引](wiki/index.md)にまとめる。一次資料と統合した判断を分け、
案内方針を動作保証や実装済み機能の根拠として扱わない。
顧客の問い合わせ・返信原文や個別の端末情報は保存しない。
