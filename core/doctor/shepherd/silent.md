### 🔇 黙った失敗（最頻・最重要）
`status: completed` でも実行が極端に短く、`events.jsonl` に議事録の出力イベントも無ければ、**実質失敗の疑い**がある。会議中の LLM はバックヤードチャットだけなので（#3185）、host と worker の `turn_count` が 0 なのは質問が無かった会議では正常。費用 0 や金額キー無しだけでは判定しない（Codex は費用を返さず、Claude の実値 0 もありうる）。多くは音声が一度も取れていないので、`shepherd/audio.md`を確認する。 議事録が出ていても、`audio_recording_all_silent`（#345）があれば録音全体が無音で、中身の無い議事録になっている。この場合も `shepherd/audio.md` から原因を読む。
