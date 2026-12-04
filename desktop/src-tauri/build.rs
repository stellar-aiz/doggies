fn main() {
    println!("cargo:rerun-if-env-changed=DOGGIES_BUILD_CHANNEL");
    let explicit = std::env::var("DOGGIES_BUILD_CHANNEL").ok();
    let channel = explicit.as_deref().unwrap_or(if tauri_build::is_dev() {
        "development"
    } else {
        "stable"
    });
    assert!(
        matches!(channel, "development" | "stable"),
        "DOGGIES_BUILD_CHANNEL must be development or stable"
    );
    println!("cargo:rustc-env=DOGGIES_BUILD_CHANNEL={channel}");
    println!(
        "cargo:rustc-env=DOGGIES_BUILD_CHANNEL_SOURCE={}",
        if explicit.is_some() {
            "explicit"
        } else {
            "build-mode"
        }
    );
    // custom command は ACL 対象（plugin command と同様に capability 宣言が要る）。
    // ここで宣言すると `allow-<command-name>`（アンダースコアはハイフン化）が
    // 自動生成され、capabilities/default.json 側でそれを許可する（#951）。
    // 宣言漏れの command は runtime で "not allowed" 拒否になる（#1045 実機検証で
    // kill_process_tree / terminate_process / read_project_file の漏れを確認して追加）。
    tauri_build::try_build(tauri_build::Attributes::new().app_manifest(
        tauri_build::AppManifest::new().commands(&[
            "start_doberman_chat",
            "send_doberman_prompt",
            "list_doberman_jobs",
            "get_doberman_job",
            "stop_doberman_turn",
            "close_doberman_chat",
            "forget_doberman_chat",
            "start_husky_chat",
            "send_husky_prompt",
            "list_husky_jobs",
            "get_husky_job",
            "stop_husky_turn",
            "close_husky_chat",
            "open_settings_window",
            "secret_exists",
            "save_secret",
            "delete_secret",
            "resolve_secret_env",
            "resolve_fixture_home_env",
            "register_listen_session",
            "unregister_listen_session",
            "kill_process_tree",
            "terminate_process",
            "read_project_file",
            "project_entry_exists",
            "show_project_entry",
            "read_project_file_for_edit",
            "read_project_image",
            "read_project_preview",
            "open_project_file",
            "read_project_pdf",
            "list_project_dir",
            "write_project_file",
            "import_chat_attachment",
            "canonicalize_project_dir",
            "open_project_folder",
            "check_url_reachable",
            "app_log_dir",
            "app_log_write",
            "export_sbom",
            "export_notices",
            "notification_status",
            "notification_enable",
            "notification_send",
            "notification_withdraw",
        ]),
    ))
    .expect("failed to run tauri-build");
}
