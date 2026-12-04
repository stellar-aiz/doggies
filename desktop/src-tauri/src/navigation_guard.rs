// doggies のウィンドウを、doggies 自身の画面以外のページへ移さない（#3140）。
//
// 共通の画面で PDF を WebView の標準の表示で見せると、PDF の中の URI リンク（`https://…`）を押したときに
// メインのウィンドウそのものがそのページへ移り、doggies の画面に戻れなくなった（Windows で確認）。
// PDF に限らず、どの経路から来ても止めるため、ウィンドウの移動（トップレベルのナビゲーション）を
// ここ 1 か所で判定する。止めたら画面へ `navigation-blocked` を送り、画面側が案内を出す。
//
// 記録は scheme と host だけにする（URL のパスやクエリに個人情報・トークンが入りうるため）。

use tauri::plugin::{Builder, TauriPlugin};
use tauri::{Emitter, Manager, Runtime, Url};

/// 止めたことを画面へ知らせるイベント名。renderer 側 `lib/file-preview.ts` の `onNavigationBlocked` と揃える。
pub const BLOCKED_EVENT: &str = "navigation-blocked";

pub fn init<R: Runtime>() -> TauriPlugin<R> {
    Builder::new("navigation-guard")
        .on_navigation(|webview, url| {
            let dev_url = if tauri::is_dev() {
                webview.app_handle().config().build.dev_url.clone()
            } else {
                None
            };
            if is_app_url(url, dev_url.as_ref()) {
                return true;
            }
            log::warn!(
                "navigation action=blocked window={} scheme={} host={}",
                webview.label(),
                url.scheme(),
                url.host_str().unwrap_or("-")
            );
            // ナビゲーションの判定中は WebView2 の main thread の中にいるので、通知は後で送る。
            let app = webview.app_handle().clone();
            let label = webview.label().to_string();
            tauri::async_runtime::spawn(async move {
                if let Err(e) = app.emit_to(label.as_str(), BLOCKED_EVENT, ()) {
                    log::warn!("navigation action=notify_failed window={label} error={e}");
                }
            });
            false
        })
        .build()
}

/// doggies 自身の画面の URL か。配布版は `tauri://localhost`（mac）・`http(s)://tauri.localhost`（Windows）、
/// 開発版は設定の `devUrl` と同じ出どころ（scheme・host・port）だけを通す。
fn is_app_url(url: &Url, dev_url: Option<&Url>) -> bool {
    match url.scheme() {
        "tauri" => return true,
        "about" => return url.as_str() == "about:blank",
        "http" | "https" if url.host_str() == Some("tauri.localhost") => return true,
        _ => {}
    }
    dev_url.is_some_and(|dev| {
        dev.scheme() == url.scheme()
            && dev.host_str() == url.host_str()
            && dev.port_or_known_default() == url.port_or_known_default()
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn url(s: &str) -> Url {
        Url::parse(s).unwrap()
    }

    #[test]
    fn allows_the_app_itself() {
        let dev = url("http://localhost:6021");
        for allowed in [
            "tauri://localhost/projects",
            "http://tauri.localhost/index.html",
            "https://tauri.localhost/",
            "about:blank",
            "http://localhost:6021/projects?x=1",
        ] {
            assert!(is_app_url(&url(allowed), Some(&dev)), "{allowed}");
        }
    }

    #[test]
    fn blocks_external_pages_and_other_local_ports() {
        let dev = url("http://localhost:6021");
        for blocked in [
            "https://example.com/",
            "http://localhost:8080/",
            "http://127.0.0.1:6021/",
            "file:///C:/Windows/System32/calc.exe",
            "javascript:alert(1)",
            "about:srcdoc",
        ] {
            assert!(!is_app_url(&url(blocked), Some(&dev)), "{blocked}");
        }
    }

    #[test]
    fn release_does_not_allow_the_dev_server() {
        assert!(!is_app_url(&url("http://localhost:6021/"), None));
        assert!(is_app_url(&url("http://tauri.localhost/"), None));
    }
}
