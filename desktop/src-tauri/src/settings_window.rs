//! Global settings opens as a child window and never disables main (#1920 / #2021).
//!
//! Main stays interactive while settings is open, so nothing has to be recovered when the
//! settings webview stops responding. The contract test below keeps the disable out.
use std::fmt;

use tauri::{
    AppHandle, Manager, PhysicalPosition, PhysicalSize, WebviewUrl, WebviewWindow,
    WebviewWindowBuilder, WindowEvent,
};

static OPEN: tauri::async_runtime::Mutex<()> = tauri::async_runtime::Mutex::const_new(());

const CENTER_ATTEMPTS: usize = 3;
const CENTER_TOLERANCE_DOUBLED: i64 = 2;

// One main-thread read of both windows: centering decides from a single snapshot.
#[derive(Clone, Copy)]
struct Geometry {
    parent_pos: PhysicalPosition<i32>,
    parent_size: PhysicalSize<u32>,
    child_pos: PhysicalPosition<i32>,
    child_size: PhysicalSize<u32>,
}

impl fmt::Display for Geometry {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(
            f,
            "main pos=({}, {}) size={}x{}, settings pos=({}, {}) size={}x{}",
            self.parent_pos.x,
            self.parent_pos.y,
            self.parent_size.width,
            self.parent_size.height,
            self.child_pos.x,
            self.child_pos.y,
            self.child_size.width,
            self.child_size.height,
        )
    }
}

fn centered_axis(parent_pos: i32, parent_size: u32, child_size: u32) -> Result<i32, String> {
    let offset = (i64::from(parent_size) - i64::from(child_size)).div_euclid(2);
    let target = i64::from(parent_pos)
        .checked_add(offset)
        .ok_or_else(|| "Settings center coordinate overflowed".to_string())?;
    i32::try_from(target).map_err(|_| "Settings center coordinate is outside i32 range".to_string())
}

fn centered_position(
    parent_pos: PhysicalPosition<i32>,
    parent_size: PhysicalSize<u32>,
    child_size: PhysicalSize<u32>,
) -> Result<PhysicalPosition<i32>, String> {
    Ok(PhysicalPosition::new(
        centered_axis(parent_pos.x, parent_size.width, child_size.width)?,
        centered_axis(parent_pos.y, parent_size.height, child_size.height)?,
    ))
}

fn doubled_center(pos: i32, size: u32) -> i64 {
    i64::from(pos) * 2 + i64::from(size)
}

fn centers_match(observed: Geometry) -> bool {
    let dx = (doubled_center(observed.parent_pos.x, observed.parent_size.width)
        - doubled_center(observed.child_pos.x, observed.child_size.width))
    .abs();
    let dy = (doubled_center(observed.parent_pos.y, observed.parent_size.height)
        - doubled_center(observed.child_pos.y, observed.child_size.height))
    .abs();
    dx <= CENTER_TOLERANCE_DOUBLED && dy <= CENTER_TOLERANCE_DOUBLED
}

fn read_geometry(main: &WebviewWindow, settings: &WebviewWindow) -> Result<Geometry, String> {
    Ok(Geometry {
        parent_pos: main.outer_position().map_err(|e| e.to_string())?,
        parent_size: main.outer_size().map_err(|e| e.to_string())?,
        child_pos: settings.outer_position().map_err(|e| e.to_string())?,
        child_size: settings.outer_size().map_err(|e| e.to_string())?,
    })
}

// Place and verify in separate main-thread turns. macOS defers the move: set_position
// reaches tao's set_frame_top_left_point_async, which queues setFrameTopLeftPoint: on
// the main queue, so the same turn can only read the pre-move frame and every
// comparison mismatches (#1997). Windows adjusts geometry on WM_DPICHANGED and
// SetWindowPos success alone is not evidence, so both platforms need the read-back;
// only its turn changes.
async fn center_once(
    app: &AppHandle,
    main: &WebviewWindow,
    settings: &WebviewWindow,
) -> Result<Geometry, String> {
    let (parent, child) = (main.clone(), settings.clone());
    on_main(app, move || {
        let observed = read_geometry(&parent, &child)?;
        let target = centered_position(
            observed.parent_pos,
            observed.parent_size,
            observed.child_size,
        )?;
        child.set_position(target).map_err(|e| e.to_string())
    })
    .await?;
    let (parent, child) = (main.clone(), settings.clone());
    on_main(app, move || read_geometry(&parent, &child)).await
}

// Centering is decoration and never gates reachability of the settings window: an
// unverifiable placement logs the observed geometry and opens anyway (#1997).
async fn place_centered(app: &AppHandle, main: &WebviewWindow, settings: &WebviewWindow) {
    let mut last = Err("no attempt ran".to_string());
    for _ in 0..CENTER_ATTEMPTS {
        last = center_once(app, main, settings).await;
        if last.as_ref().is_ok_and(|observed| centers_match(*observed)) {
            return;
        }
    }
    let detail = match last {
        Ok(observed) => format!("left {observed}"),
        Err(error) => format!("failed: {error}"),
    };
    log::warn!(
        "Settings window centering unverified after {CENTER_ATTEMPTS} attempts, opening anyway: last placement {detail}"
    );
}

// Run one window action on the event loop and await its result: centering has to place
// and verify in separate main-thread turns (see center_once).
async fn on_main<T: Send + 'static>(
    app: &AppHandle,
    action: impl FnOnce() -> Result<T, String> + Send + 'static,
) -> Result<T, String> {
    let (tx, mut rx) = tauri::async_runtime::channel(1);
    app.run_on_main_thread(move || {
        let _ = tx.try_send(action());
    })
    .map_err(|e| e.to_string())?;
    rx.recv()
        .await
        .ok_or_else(|| "Settings activation interrupted".to_string())?
}

// INFO so the open -> close round trip is readable off the app log alone (#2021). One
// site covers all three presents: new window, reuse of an open one, and rollback retry.
fn present(window: &WebviewWindow) -> Result<(), String> {
    window
        .show()
        .and_then(|_| window.set_focus())
        .map_err(|e| e.to_string())?;
    log::info!("Settings window presented");
    Ok(())
}

async fn open_settings_window_inner(app: AppHandle) -> Result<(), String> {
    let _open = OPEN.lock().await;
    if let Some(window) = app.get_webview_window("settings") {
        return on_main(&app, move || present(&window)).await;
    }
    let main = app
        .get_webview_window("main")
        .ok_or("Main window not found")?;
    let window = WebviewWindowBuilder::new(
        &app,
        "settings",
        WebviewUrl::App("index.html?window=settings".into()),
    )
    .title(if env!("DOGGIES_BUILD_CHANNEL") == "development" {
        "設定 — doggies (DEV)"
    } else {
        "設定"
    })
    .visible(false)
    .inner_size(800.0, 700.0)
    .min_inner_size(640.0, 480.0)
    .resizable(true)
    .minimizable(false)
    .maximizable(false)
    // 設定ウィンドウは Rust 生成で tauri.conf.json5 の windows[0] を通らないため、
    // main と同じ拡大・縮小ショートカットをここで明示する（#2182）。
    .zoom_hotkeys_enabled(true)
    // `started` is the first response, so an unreachable dev server leaves no page_load at all (#2728).
    .on_page_load(|window, payload| {
        let finished = matches!(payload.event(), tauri::webview::PageLoadEvent::Finished);
        crate::lifecycle::emit(crate::lifecycle::page_load_fields(
            window.label(),
            finished,
            payload.url(),
        ));
    })
    .parent(&main)
    .map_err(|e| e.to_string())?
    .build()
    .map_err(|e| e.to_string())?;
    log::info!("Settings window created");

    // Closing settings only hands focus back; main was never disabled, so a settings
    // window that dies without ever emitting this costs nothing.
    let owner = main.clone();
    window.on_window_event(move |event| {
        if !matches!(event, WindowEvent::Destroyed) {
            return;
        }
        log::info!("Settings window destroyed");
        if let Err(error) = owner.set_focus() {
            log::warn!("Settings main refocus failed: {error}");
        }
    });

    place_centered(&app, &main, &window).await;

    let opened = window.clone();
    let result = on_main(&app, move || present(&opened)).await;
    if result.is_err() {
        // destroy() only requests destruction, so the window can outlive this rollback.
        if let Err(error) = window.destroy() {
            log::error!("Settings rollback destroy failed: {error}");
            let _ = present(&window); // Keep the surviving window reachable for retry.
        }
    }
    result
}

#[tauri::command]
pub async fn open_settings_window(app: AppHandle) -> Result<(), String> {
    let result = open_settings_window_inner(app).await;
    if let Err(error) = &result {
        log::error!("Settings window activation failed: {error}");
    }
    result
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Everything above the test module, minus line comments: the needles cannot match
    /// themselves, and naming a banned API to explain the ban is not a violation
    /// (same rule as `stripComments` in `src/architecture-contract.test.ts`).
    fn production_source() -> String {
        include_str!("settings_window.rs")
            .split("mod tests")
            .next()
            .expect("split always yields a leading segment")
            .lines()
            .map(|line| line.split_once("//").map_or(line, |(code, _)| code))
            .collect::<Vec<_>>()
            .join("\n")
    }

    // Modal main is not a #1920 requirement, and the API that does it resolves to a
    // different implementation per OS (on macOS it locked the app up, #2021). Keep both
    // the disable and any hand-written platform branch out of this module.
    #[test]
    fn never_disables_main_and_carries_no_platform_branch() {
        let source = production_source();
        for needle in [
            "set_enabled",
            "cfg(target_os",
            "cfg(target_family",
            "cfg(windows",
            "cfg(unix",
        ] {
            assert!(
                !source.contains(needle),
                "settings_window.rs must not use `{needle}` (#2021)"
            );
        }
    }

    #[test]
    fn centers_normal_geometry() {
        let pos = centered_position(
            PhysicalPosition::new(100, 50),
            PhysicalSize::new(1000, 800),
            PhysicalSize::new(800, 700),
        )
        .unwrap();
        assert_eq!(pos, PhysicalPosition::new(200, 100));
    }

    #[test]
    fn centers_on_negative_monitor_coordinates() {
        let pos = centered_position(
            PhysicalPosition::new(-1920, 0),
            PhysicalSize::new(1920, 1080),
            PhysicalSize::new(800, 700),
        )
        .unwrap();
        assert_eq!(pos, PhysicalPosition::new(-1360, 190));
    }

    #[test]
    fn centers_child_larger_than_parent() {
        let pos = centered_position(
            PhysicalPosition::new(100, 100),
            PhysicalSize::new(600, 400),
            PhysicalSize::new(800, 700),
        )
        .unwrap();
        assert_eq!(pos, PhysicalPosition::new(0, -50));
    }

    #[test]
    fn negative_odd_difference_uses_floor_semantics() {
        let pos = centered_position(
            PhysicalPosition::new(100, 100),
            PhysicalSize::new(600, 500),
            PhysicalSize::new(803, 701),
        )
        .unwrap();
        assert_eq!(pos, PhysicalPosition::new(-2, -1));
    }

    #[test]
    fn rejects_i32_coordinate_overflow() {
        assert!(centered_position(
            PhysicalPosition::new(i32::MAX, 0),
            PhysicalSize::new(u32::MAX, 100),
            PhysicalSize::new(0, 100),
        )
        .is_err());
    }

    #[test]
    fn center_tolerance_is_one_physical_pixel_per_axis() {
        assert!(centers_match(Geometry {
            parent_pos: PhysicalPosition::new(0, 0),
            parent_size: PhysicalSize::new(800, 700),
            child_pos: PhysicalPosition::new(1, 1),
            child_size: PhysicalSize::new(800, 700),
        }));
        assert!(!centers_match(Geometry {
            parent_pos: PhysicalPosition::new(0, 0),
            parent_size: PhysicalSize::new(800, 700),
            child_pos: PhysicalPosition::new(2, 0),
            child_size: PhysicalSize::new(800, 700),
        }));
    }

    #[test]
    fn uncentered_geometry_reports_both_windows() {
        // The WARN payload must let doctor read the observed offset off the log alone.
        let observed = Geometry {
            parent_pos: PhysicalPosition::new(120, 60),
            parent_size: PhysicalSize::new(1600, 1000),
            child_pos: PhysicalPosition::new(0, 0),
            child_size: PhysicalSize::new(800, 700),
        };
        assert!(!centers_match(observed));
        assert_eq!(
            observed.to_string(),
            "main pos=(120, 60) size=1600x1000, settings pos=(0, 0) size=800x700"
        );
    }
}
