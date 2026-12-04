// リサーチ前提md に書かれた公式サイト URL が実在するかを確かめる primitive（#1193 再発防止）。
//
// なぜ要るか: 01（confirm-research-companyinfo）が軽量WEBサーチで書く「公式サイト URL」は、
// 検索結果に基づかず生成されうる。過去の実ランでは、実在しないドメイン
// （例: `www.example-client-ems.example`。正解は `www.example-client.example`）が前提md の正本になり、02
// （get-company-hpinfo）が `getaddrinfo ENOTFOUND` で空振り → 後続13ステップが「企業情報mdが
// 見当たりません」と断る連鎖になった。しかもゲート① の草案本文には URL が含まれないため、
// 人間の確認を一度も通らずに正本化されていた。
//
// そこで「重い調査（数十分）を始める前に URL の実在を desktop 側で確かめる」。判定は
// **DNS 解決 + TCP 接続**まで（HTTP は見ない）。理由は (1) 追加依存（reqwest/TLS）を持ち込まずに
// std だけで完結する、(2) 実際に起きた失敗クラス＝存在しないドメイン（NXDOMAIN）をそのまま捉える、
// (3) ページ単位の 404 判定は本来スキル側（WebFetch を持つ）の仕事、の3点。
// 到達できた場合も「ドメインは実在する」までしか主張しない（呼び出し側の文言もそれに合わせる）。

use std::net::{TcpStream, ToSocketAddrs};
use std::time::Duration;

/// URL 到達確認の結果。`resolved` = DNS 解決できた / `connected` = TCP 接続まで成功。
#[derive(serde::Serialize)]
pub struct UrlReachability {
    /// 判定に使ったホスト名（URL から取り出したもの）。
    pub host: String,
    pub port: u16,
    pub resolved: bool,
    pub connected: bool,
    /// 失敗理由（成功時は None）。renderer にそのまま出せる短い文字列。
    pub error: Option<String>,
}

/// `https://host/path?x` からホスト名とポートを取り出す（url crate を足さずに済む範囲の素朴な解析）。
fn split_host_port(url: &str) -> Result<(String, u16), String> {
    let trimmed = url.trim();
    let (scheme_port, rest) = match trimmed.split_once("://") {
        Some(("https", rest)) => (443u16, rest),
        Some(("http", rest)) => (80u16, rest),
        Some((other, _)) => return Err(format!("対応していないスキームです: {other}")),
        // スキーム省略（`www.example.com/foo`）は https とみなす。
        None => (443u16, trimmed),
    };
    let authority = rest
        .split(['/', '?', '#'])
        .next()
        .unwrap_or("")
        .rsplit('@') // user:pass@host を落とす
        .next()
        .unwrap_or("");
    if authority.is_empty() {
        return Err("URL からホスト名を取り出せません".to_string());
    }
    // IPv6 リテラル（[::1]:443）は現用途に無いため素朴に扱う。
    if let Some((host, port)) = authority.rsplit_once(':') {
        if let Ok(p) = port.parse::<u16>() {
            return Ok((host.to_string(), p));
        }
    }
    Ok((authority.to_string(), scheme_port))
}

/// URL のホストが実在するか（DNS 解決 → TCP 接続）を確かめる。ネットワーク越しの HTTP は行わない。
///
/// タイムアウトは接続ごとに 3 秒（前提確認ゲート直後の同期チェックなので待たせない）。DNS が
/// 引けなければ `resolved: false`（＝存在しないドメイン。今回の事故クラス）、引けたが繋がらなければ
/// `connected: false` を返す。呼び出し側は「調査を始める前の警告」として使う。
#[tauri::command]
pub fn check_url_reachable(url: String) -> Result<UrlReachability, String> {
    let (host, port) = split_host_port(&url)?;
    let addrs = match (host.as_str(), port).to_socket_addrs() {
        Ok(it) => it.collect::<Vec<_>>(),
        Err(e) => {
            return Ok(UrlReachability {
                host,
                port,
                resolved: false,
                connected: false,
                error: Some(format!("ドメイン名を解決できません: {e}")),
            })
        }
    };
    if addrs.is_empty() {
        return Ok(UrlReachability {
            host,
            port,
            resolved: false,
            connected: false,
            error: Some("ドメイン名を解決できません（アドレスなし）".to_string()),
        });
    }
    let mut last_err: Option<String> = None;
    for addr in &addrs {
        match TcpStream::connect_timeout(addr, Duration::from_secs(3)) {
            Ok(_) => {
                return Ok(UrlReachability {
                    host,
                    port,
                    resolved: true,
                    connected: true,
                    error: None,
                })
            }
            Err(e) => last_err = Some(e.to_string()),
        }
    }
    Ok(UrlReachability {
        host,
        port,
        resolved: true,
        connected: false,
        error: Some(format!(
            "ドメインは実在しますが接続できません: {}",
            last_err.unwrap_or_default()
        )),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn splits_https_default_port() {
        assert_eq!(
            split_host_port("https://www.example-client.example/company/").unwrap(),
            ("www.example-client.example".to_string(), 443)
        );
    }

    #[test]
    fn splits_http_default_port() {
        assert_eq!(
            split_host_port("http://example.co.jp").unwrap(),
            ("example.co.jp".to_string(), 80)
        );
    }

    #[test]
    fn splits_explicit_port_and_strips_query() {
        assert_eq!(
            split_host_port("https://example.com:8443/a?b=c#d").unwrap(),
            ("example.com".to_string(), 8443)
        );
    }

    #[test]
    fn assumes_https_when_scheme_missing() {
        assert_eq!(
            split_host_port("www.example.com/x").unwrap(),
            ("www.example.com".to_string(), 443)
        );
    }

    #[test]
    fn rejects_unsupported_scheme() {
        assert!(split_host_port("ftp://example.com").is_err());
    }

    #[test]
    fn rejects_empty_host() {
        assert!(split_host_port("https:///path").is_err());
    }

    #[test]
    fn nonexistent_domain_is_reported_unresolved() {
        // .invalid は RFC 2606 の予約 TLD（必ず解決に失敗する＝ネットワーク状態に依存しない）。
        let got =
            check_url_reachable("https://example-client-does-not-exist.invalid/".to_string()).unwrap();
        assert!(
            !got.resolved,
            "解決できないドメインは resolved=false: {got:?}",
            got = got.error
        );
        assert!(!got.connected);
        assert!(got.error.is_some());
    }
}
