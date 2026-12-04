use tauri::Manager;
// 犬の spawn と進捗の受け取りは tauri-plugin-shell の JS 側イベント API に任せる
// （#949 意思決定 #1）。secrets（#951）は OS keychain アクセスという Rust 側でしか
// 実装できない機能のため custom command を新設する。tauri-plugin-dialog（org_root の
// フォルダ選択、#950）は引き続き JS 側 API のみ使う。
//
// **ハスキー chat はこの決定の対象外である（#2121 で撤回）。** renderer が spawn すると
// プロセスの寿命が webview の寿命に縛られ、画面をリロードした瞬間に停止ハンドル（pid）ごと
// 手綱を失って子プロセスが孤児化する。したがってハスキー chat だけは所有権を Rust 側の
// `husky_jobs` へ移す。ただし撤回したのは**所有者の位置**だけで、決定の趣旨（進捗ストリームを
// Rust 側 Channel<T> で relay し直さない）は保つ: `husky_jobs` は event を relay せず、
// 意味づけ済み snapshot を renderer に polling させる。他の犬は従来どおり JS 側 spawn のまま。

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    lifecycle::install_panic_hook();
    let builder = tauri::Builder::default();
    // 振る舞いの試験のときだけ、埋め込みの WebDriver の窓口を入れる（#3454）。127.0.0.1 だけで待ち受け、
    // ポートは env `TAURI_WEBDRIVER_PORT`（無ければ 4445）。配布版（feature なし）には入らない。
    #[cfg(feature = "webdriver")]
    let builder = builder.plugin(tauri_plugin_wdio_webdriver::init());
    builder
        .manage(conversation_jobs::ConversationJobs::default())
        .manage(listen_registry::ListenRegistry::default())
        .manage(secrets::SecretStore::default())
        .plugin(tauri_plugin_shell::init())
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_opener::init())
        // doggies のウィンドウを外部のページへ移さない（#3140。PDF の中のリンクなど）。
        .plugin(navigation_guard::init())
        .invoke_handler(tauri::generate_handler![
            conversation_jobs::resolve_fixture_home_env,
            conversation_jobs::forget_doberman_chat,
            conversation_jobs::start_doberman_chat,
            conversation_jobs::send_doberman_prompt,
            conversation_jobs::list_doberman_jobs,
            conversation_jobs::get_doberman_job,
            conversation_jobs::stop_doberman_turn,
            conversation_jobs::close_doberman_chat,
            conversation_jobs::start_husky_chat,
            conversation_jobs::send_husky_prompt,
            conversation_jobs::list_husky_jobs,
            conversation_jobs::get_husky_job,
            conversation_jobs::stop_husky_turn,
            conversation_jobs::close_husky_chat,
            settings_window::open_settings_window,
            secrets::secret_exists,
            secrets::save_secret,
            secrets::delete_secret,
            secrets::resolve_secret_env,
            listen_registry::register_listen_session,
            listen_registry::unregister_listen_session,
            proc::kill_process_tree,
            proc::terminate_process,
            fsread::read_project_file,
            fsread::project_entry_exists,
            open_folder::show_project_entry,
            fsread::read_project_file_for_edit,
            fsread::read_project_image,
            fsread::read_project_preview,
            fsread::open_project_file,
            pdf_preview::read_project_pdf,
            fsread::list_project_dir,
            fsread::write_project_file,
            chat_attachments::import_chat_attachment,
            fsread::canonicalize_project_dir,
            open_folder::open_project_folder,
            nethost::check_url_reachable,
            applog::app_log_dir,
            applog::app_log_write,
            sbom::export_sbom,
            notices::export_notices,
            notifications::notification_status,
            notifications::notification_enable,
            notifications::notification_send,
            notifications::notification_withdraw,
        ])
        .setup(|app| {
            // 窓口の permission は capability のファイルに書かない（書くと feature の無いビルドにも名前が残る）。
            // feature のときだけ、実行時に main のウィンドウへ足す（#3454）。
            #[cfg(feature = "webdriver")]
            app.add_capability(
                tauri::ipc::CapabilityBuilder::new("webdriver")
                    .window("main")
                    .permission("wdio-webdriver:default"),
            )?;
            // release ビルド（配布物）でもログプラグインを有効化する（#1744）。
            // 従来は debug 限定で、配布ビルドは起動不良の切り分け手段が無かった。
            // debug: Stdout も出して従来の開発体験を維持。release: windows_subsystem="windows"
            // で stdout がどこにも届かないため LogDir のみだが、これで OS 標準のログ
            // ディレクトリにファイルが残る（`applog::app_log_dir` が同じ場所をフロントへ返す）。
            let targets = if cfg!(debug_assertions) {
                vec![
                    tauri_plugin_log::Target::new(tauri_plugin_log::TargetKind::Stdout),
                    tauri_plugin_log::Target::new(tauri_plugin_log::TargetKind::LogDir {
                        file_name: None,
                    }),
                ]
            } else {
                vec![tauri_plugin_log::Target::new(
                    tauri_plugin_log::TargetKind::LogDir { file_name: None },
                )]
            };
            app.handle().plugin(
                tauri_plugin_log::Builder::default()
                    .level(log::LevelFilter::Info)
                    .targets(targets)
                    // ローテーション上限（#1744 意思決定 #1）: 1MB × 直近3世代。既定
                    // （40KB・KeepOne）では起動不良の切り分けに要る複数セッション分の
                    // ログがすぐ上書きされてしまうため引き上げる。
                    .max_file_size(1_000_000)
                    .rotation_strategy(tauri_plugin_log::RotationStrategy::KeepSome(3))
                    .build(),
            )?;
            // 起動時に必ず 1 行残す（#1744 AC-2）。プラグイン登録だけではアプリ側が
            // 何もログを出さない限りファイルが空のままで「有効化されている」ことを
            // 確認できないため、起動確認用の最小限の1行を明示的に出す。
            log::info!(
                "doggies-desktop started (version {})",
                app.package_info().version
            );
            // Windows starts hidden in the platform config so no standard frame flashes
            // before custom chrome is selected.
            let main = app.get_webview_window("main").ok_or("main window missing")?;
            let chrome = (|| -> tauri::Result<()> {
                #[cfg(target_os = "windows")]
                main.set_decorations(false)?;
                if env!("DOGGIES_BUILD_CHANNEL") == "development" {
                    main.set_title("doggies (DEV)")?;
                }
                #[cfg(target_os = "windows")]
                {
                    fit_initial_window(&main)?;
                    main.show()?;
                }
                Ok(())
            })();
            if let Err(error) = chrome {
                log::error!("main window chrome initialization failed: {error}");
                return Err(error.into());
            }
            notifications::install(app.handle());
            lifecycle::ready(app.handle());
            Ok(())
        })
        .on_window_event(|window, event| {
            let name = match event {
                tauri::WindowEvent::CloseRequested { .. } => Some("window_close_requested"),
                tauri::WindowEvent::Destroyed => Some("window_destroyed"),
                _ => None,
            };
            if let Some(name) = name {
                if let Some(webview) = window.app_handle().get_webview_window(window.label()) {
                    lifecycle::window_event(&webview, name);
                } else {
                    lifecycle::emit(serde_json::json!({"source":"native", "event":name, "window":lifecycle::label(window.label())}));
                }
            }
        })
        .build(tauri::generate_context!())
        .expect("error while building tauri application")
        // アプリ終了時に実行中のハスキーをプロセスグループごと落とす（#2121 / #2673）。落とさないと
        // 孫の `claude` CLI が孤児として残る（#1005 が停止ボタン経路で解いた穴が、終了経路には残っていた）。
        .run(|app, event| {
            if let tauri::RunEvent::ExitRequested { code, .. } = &event {
                lifecycle::emit(serde_json::json!({"source":"native", "event":"exit_requested", "code":code, "reason":"api_unspecified"}));
            }
            if matches!(event, tauri::RunEvent::Exit) {
                // 録音中の shepherd listen にも停止を要求する（#2873）。
                listen_registry::shutdown(&app.state::<listen_registry::ListenRegistry>());
                conversation_jobs::shutdown(&app.state::<conversation_jobs::ConversationJobs>());
                lifecycle::exit();
            }
        });
}

// Keep the initial restore bounds inside the monitor work area at native DPI.
// Otherwise 1280x800 on a 150% 1080p display leaves the footer below the taskbar,
// including after maximize -> restore. Applies to main only; keeps either frame style.
#[cfg(target_os = "windows")]
fn fit_initial_window(window: &tauri::WebviewWindow) -> tauri::Result<()> {
    let monitor = window.current_monitor()?.ok_or_else(|| {
        std::io::Error::other("main window monitor unavailable during initialization")
    })?;
    let work = monitor.work_area();
    let outer = window.outer_size()?;
    let inner = window.inner_size()?;
    let original_position = window.outer_position()?;
    let (position, size) = fitted_window_bounds(original_position, outer, work);
    log::info!(
        "main window initial bounds: position={original_position:?} outer={outer:?} inner={inner:?} work={work:?} fitted_position={position:?} fitted_outer={size:?}"
    );
    if size != outer {
        window.set_size(tauri::PhysicalSize::new(
            size.width
                .saturating_sub(outer.width.saturating_sub(inner.width)),
            size.height
                .saturating_sub(outer.height.saturating_sub(inner.height)),
        ))?;
    }
    if position != original_position {
        window.set_position(position)?;
    }
    Ok(())
}

#[cfg(any(target_os = "windows", test))]
fn fitted_window_bounds(
    position: tauri::PhysicalPosition<i32>,
    outer: tauri::PhysicalSize<u32>,
    work: &tauri::PhysicalRect<i32, u32>,
) -> (tauri::PhysicalPosition<i32>, tauri::PhysicalSize<u32>) {
    let size = tauri::PhysicalSize::new(
        outer.width.min(work.size.width),
        outer.height.min(work.size.height),
    );
    let position = tauri::PhysicalPosition::new(
        position.x.clamp(
            work.position.x,
            work.position
                .x
                .saturating_add_unsigned(work.size.width - size.width),
        ),
        position.y.clamp(
            work.position.y,
            work.position
                .y
                .saturating_add_unsigned(work.size.height - size.height),
        ),
    );
    (position, size)
}

#[cfg(test)]
mod window_bounds_tests {
    use super::fitted_window_bounds;
    use tauri::{PhysicalPosition as Position, PhysicalRect as Rect, PhysicalSize as Size};

    #[test]
    fn fits_150_percent_initial_window_above_taskbar() {
        let work = Rect {
            position: Position::new(0, 0),
            size: Size::new(1920, 1008),
        };
        assert_eq!(
            fitted_window_bounds(Position::new(0, 0), Size::new(1942, 1106), &work),
            (Position::new(0, 0), Size::new(1920, 1008))
        );
    }

    #[test]
    fn preserves_fitting_bounds_and_clamps_on_negative_monitor() {
        let work = Rect {
            position: Position::new(-1920, 0),
            size: Size::new(1920, 1008),
        };
        let size = Size::new(1200, 800);
        assert_eq!(
            fitted_window_bounds(Position::new(-1800, 20), size, &work),
            (Position::new(-1800, 20), size)
        );
        assert_eq!(
            fitted_window_bounds(Position::new(-100, -40), size, &work),
            (Position::new(-1200, 0), size)
        );
    }
}

mod applog;
mod chat_attachments;
mod core_command;
mod fsread;
mod lifecycle;
mod navigation_guard;
mod pdf_guard;
mod pdf_preview;
mod listen_registry;
mod nethost;
mod notices;
mod notifications;
mod open_folder;
mod proc;
mod sbom;
mod secrets;
mod settings_window;

mod conversation_jobs;
