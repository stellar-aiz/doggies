# 共有の診断の手引き

この手引きの `<案件ログ>` は、診断対象の端末にある
`~/.doggies/logs/projects/<案件キー>/` を指す。診断時に渡された
`shepherd/` や `tool/` の親がこの場所。ほかの案件を探索しない。
旧版が案件フォルダ内に残したログは移行せず、この版の doctor では診断しない。

## 失敗シグネチャ表（症状 → 原因 → 対処）

- [desktop 表示言語・i18n](shared/desktop-language.md)
- [desktop ツリー読込・links_skipped / full_list](shared/desktop-tree.md)
- [desktop ウィンドウ消失・lifecycle・タブ切替えの所要時間](shared/desktop-window.md)
- [desktop のフォルダを開く・open_folder](shared/desktop-open-folder.md)
- [desktop のファイル表示・PDF 無害化・pdf_sanitize](shared/desktop-file-viewer.md)
- [desktop の返答文の Web リンク・[web-link] failed](shared/desktop-web-link.md)
- [desktop の会話イベント・turn_completed / turn_rejected](shared/desktop-chat.md)
- [ログの構造・tool run・backend_failure / turn_process_error / system_prompt_file](shared/run-errors.md)
- [backend・認証の解決・llm_backend_resolved / claude_auth_relay / codex_auth_preflight](shared/backend.md)
- [設定・保存形式・schema_version / org_name_set](shared/settings.md)
- [版・plugin・道具・bind・env_snapshot / tool_refused](shared/build.md)
- [依存パックから入れたモデルと plugin・setup_pack_started / setup_pack_asset_download_failed / setup_pack_plugin_refused](shared/deps-pack.md)
- [利用の許諾・activation key file・activation_checked / activation_imported](shared/activation.md)
- [Claude 一斉ログアウト・invalid_grant](shared/claude-login.md)
- [Claude の送り先とプロキシ・claude_endpoint_resolved](shared/claude-endpoint.md)
- [Codex API キー・codex_auth_resolved](shared/codex-key.md)
- [外部通知部品・connector_call / notification_delivery](shared/connector.md)
- [檻の子の版違い・confined_entrypoint・child_skills_bridged](shared/confined-build.md)
- [LLM が書いた内容・文脈の圧縮・tool_use / assistant_text / context_compacted](shared/turn-activity.md)
- [スキルが見つからない・Unknown skill](shared/skill-missing.md)
- [案件の利用実績・usage_recorded / usage_write_failed / usage_cleanup](shared/usage.md)
- [改善候補の抽出・improvements_completed / improvements_refused](shared/improvements.md)
- [個人索引・index_completed / index_refused](shared/index.md)
- [作業場所・work_start_decided / work_start_refused](shared/work-start.md)
- [会話のロック・置き場・lock_refused / local_area_unavailable](shared/session-lock.md)
- [リンクの検査・link_check_failed](shared/link-check.md)
- [共有メモリ・memory_operation / memory_access](shared/memory.md)
- [Codex Web 調査・WebSearch / WebFetch](shared/web-research.md)
