//! OS 通知の単一入口（#2546）。
//!
//! 利用可否・権限・送信・取り下げを 4 つのコマンドに閉じ、ネイティブ呼び出しはすべて `with_native`
//! の境界（別スレッド・ObjC 例外の捕捉・有界の待ち・固定語彙）を通す。結果は
//! `lifecycle::emit` で `event=notification` として applog に残り、`doctor env` が読む。
//! renderer は report を表示・保存するだけで、OS の通知 API には届かない。
//!
//! 通知の見出しと本文は renderer が「作業」一覧と同じ規則で組む（#2605。#2531・#2546 の
//! 「自由文を受け取らない」決定は撤回）。Rust は長さを切り詰めて OS に渡すだけで、文面も
//! token も applog には残さない。通知のクリックは `activate` が main ウィンドウを前面に出し、
//! 送信時に受け取った token を `notification-activated` として renderer へ返す。
//!
//! 取り下げ（#2618）は、利用者がアプリでその作業を見たときに renderer が token で頼む。OS の
//! 通知の識別子を token から導くので、どの通知かを token だけで指せる。
use serde::{Deserialize, Serialize};
use serde_json::json;
use std::{
    sync::{mpsc, OnceLock},
    time::Duration,
};
use tauri::{Emitter, Manager};

#[cfg(target_os = "macos")]
mod macos;
#[cfg(target_os = "macos")]
use macos as backend;
mod windows;
#[cfg(windows)]
use windows as backend;
#[cfg(not(any(target_os = "macos", windows)))]
mod unsupported;
#[cfg(not(any(target_os = "macos", windows)))]
use unsupported as backend;

// OS が表示しきれない長さは渡さない（macOS のバナーは 2 行、Windows の toast は 3〜4 行程度）。
const TITLE_MAX_CHARS: usize = 80;
const BODY_MAX_CHARS: usize = 160;
// renderer の token は UUID（36 文字）。それより長いものは token として扱わない。
const TOKEN_MAX_CHARS: usize = 64;
// 一度に取り下げる token の上限。renderer が覚える通知の数（MAX_ACTIVATIONS）と同じ。
const WITHDRAW_MAX_TOKENS: usize = 20;
const ACTIVATED_EVENT: &str = "notification-activated";
const MAIN_WINDOW: &str = "main";
// OS の完了 callback を待つ上限。Windows の WinRT 呼び出しは同期なので macOS だけが使う。
#[cfg_attr(not(target_os = "macos"), allow(dead_code))]
pub(crate) const STATUS_TIMEOUT: Duration = Duration::from_secs(5);
#[cfg_attr(not(target_os = "macos"), allow(dead_code))]
pub(crate) const REQUEST_TIMEOUT: Duration = Duration::from_secs(60);
#[cfg_attr(not(target_os = "macos"), allow(dead_code))]
pub(crate) const DELIVER_TIMEOUT: Duration = Duration::from_secs(5);

#[derive(Serialize, Clone, Copy, PartialEq, Eq, Debug)]
#[serde(rename_all = "snake_case")]
pub enum Stage {
    Status,
    Enable,
    Send,
    Withdraw,
}

/// macOS: `.app` の中か。Windows: cargo の `target\debug|release` 直下ではないか（インストール
/// 済みかどうかまでは断定しない）。
#[derive(Serialize, Clone, Copy, PartialEq, Eq, Debug)]
#[serde(rename_all = "snake_case")]
pub enum Launch {
    AppBundle,
    Unbundled,
}

#[derive(Serialize, Clone, Copy, PartialEq, Eq, Debug)]
#[serde(rename_all = "snake_case")]
#[allow(dead_code)] // 1 platform につき 1 値しか構築されない
pub enum Backend {
    Un,
    WindowsToast,
    None,
}

#[derive(Serialize, Clone, Copy, PartialEq, Eq, Debug)]
#[serde(rename_all = "snake_case")]
#[allow(dead_code)] // `default` は macOS の未決定、`unknown` は失敗時にしか現れない
pub enum Permission {
    Granted,
    Denied,
    Default,
    Unsupported,
    Unknown,
}

/// `accepted` は OS が受理した完了通知を得たとき（取り下げは完了通知が無いので、OS に
/// 依頼できたとき）。`refused` は OS に渡す前に doggies が断ったとき。`rejected` は OS が
/// 断ったか、受理を確認できなかったとき。
#[derive(Serialize, Clone, Copy, PartialEq, Eq, Debug)]
#[serde(rename_all = "snake_case")]
pub enum Outcome {
    Accepted,
    Rejected,
    Refused,
}

#[derive(Serialize, Clone, Copy, PartialEq, Eq, Debug)]
#[serde(rename_all = "snake_case")]
pub enum Fault {
    None,
    Precondition,
    NativeException,
    Timeout,
    TaskFailed,
}

#[derive(Serialize, Deserialize, Clone, Copy, PartialEq, Eq, Debug)]
#[serde(rename_all = "snake_case")]
pub enum Agent {
    Meeting,
    Work,
    Dev,
    Plan,
}

/// OS のエラー識別子（macOS の NSError domain/code、Windows の HRESULT）。
/// 文章（localizedDescription / userInfo / WinRT の message）は読まない。
#[derive(Serialize, Clone, PartialEq, Eq, Debug)]
pub struct OsError {
    #[serde(rename = "error_domain")]
    pub domain: String,
    #[serde(rename = "error_code")]
    pub code: i64,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub native_operation: Option<WindowsOperation>,
}

/// Fixed API names, never exception text or application data.
#[derive(Serialize, Clone, Copy, PartialEq, Eq, Debug)]
#[serde(rename_all = "snake_case")]
pub enum WindowsOperation {
    CreateNotifier,
    GetSetting,
    InitializeSender,
}

/// 4 コマンド共通の戻り値。例外や OS の文章は持たず、renderer はこれを表示・保存するだけ。
#[derive(Serialize, Clone, PartialEq, Eq, Debug)]
pub struct Report {
    pub stage: Stage,
    pub launch: Launch,
    pub backend: Backend,
    pub permission: Permission,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub outcome: Option<Outcome>,
    pub fault: Fault,
    /// OS がエラーを返したときだけ `error_domain` / `error_code` として出る。
    #[serde(flatten)]
    pub os_error: Option<OsError>,
}

/// 境界の内側で起きた失敗。語彙と OS エラー番号だけを持ち、例外文や経路は持たない。
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
#[allow(dead_code)] // `timeout` は完了 callback を待つ macOS だけが構築する
pub(crate) enum NativeError {
    Precondition,
    NativeException,
    Timeout,
    TaskFailed,
    WindowsHresult(i32),
    WindowsApi(WindowsOperation, i32),
}

impl NativeError {
    fn fault(self) -> Fault {
        match self {
            NativeError::Precondition => Fault::Precondition,
            NativeError::NativeException => Fault::NativeException,
            NativeError::Timeout => Fault::Timeout,
            NativeError::TaskFailed => Fault::TaskFailed,
            NativeError::WindowsHresult(_) | NativeError::WindowsApi(_, _) => {
                Fault::NativeException
            }
        }
    }
}

pub(crate) struct Context {
    pub launch: Launch,
    /// Windows の AppUserModelID（アプリ識別子）。macOS は bundle の身元を OS が持つので読まない。
    #[cfg_attr(not(windows), allow(dead_code))]
    pub identifier: String,
}

/// 唯一の障害境界。OS の API はこの中でしか呼ばない。
///
/// - `spawn_blocking`: OS の完了 callback を同期的に待つので、IPC の非同期 runtime を塞がない。
/// - `objc2::exception::catch`（macOS）: ObjC の NSException を `NativeError::NativeException`
///   に変え、プロセスの abort（#2542）にしない。例外の文言は捨てる。
/// - 待ちは `wait` で有界にする。timeout は「確認できなかった」の記録であって、進行中の
///   ネイティブ処理を止める手段ではない（遅れて届いた callback は閉じた channel に落ちる）。
pub(crate) async fn with_native<T, F>(op: F) -> Result<T, NativeError>
where
    T: Send + 'static,
    F: FnOnce() -> Result<T, NativeError> + Send + 'static,
{
    tauri::async_runtime::spawn_blocking(move || guarded(op))
        .await
        .map_err(|_| NativeError::TaskFailed)?
}

fn guarded<T>(op: impl FnOnce() -> Result<T, NativeError>) -> Result<T, NativeError> {
    #[cfg(target_os = "macos")]
    {
        objc2::exception::catch(std::panic::AssertUnwindSafe(op))
            .unwrap_or(Err(NativeError::NativeException))
    }
    #[cfg(not(target_os = "macos"))]
    {
        op()
    }
}

#[cfg_attr(not(target_os = "macos"), allow(dead_code))]
pub(crate) fn wait<T>(receiver: mpsc::Receiver<T>, timeout: Duration) -> Result<T, NativeError> {
    receiver
        .recv_timeout(timeout)
        .map_err(|_| NativeError::Timeout)
}

type Step = Result<(Permission, Option<Outcome>, Option<OsError>), NativeError>;

/// 境界の結果を report の語彙へ。前提不成立は `unsupported` / `refused`、それ以外の失敗は
/// `unknown` / `rejected`（送信と取り下げだけが outcome を持つ）。
fn resolve(stage: Stage, step: Step) -> (Permission, Option<Outcome>, Fault, Option<OsError>) {
    match step {
        Ok((permission, outcome, os_error)) => (permission, outcome, Fault::None, os_error),
        Err(error) => {
            let precondition = error == NativeError::Precondition;
            let permission = if precondition {
                Permission::Unsupported
            } else {
                Permission::Unknown
            };
            let outcome =
                matches!(stage, Stage::Send | Stage::Withdraw).then_some(if precondition {
                    Outcome::Refused
                } else {
                    Outcome::Rejected
                });
            let os_error = match error {
                NativeError::WindowsHresult(code) => Some(OsError {
                    domain: "WindowsHRESULT".into(),
                    code: i64::from(code),
                    native_operation: None,
                }),
                NativeError::WindowsApi(operation, code) => Some(OsError {
                    domain: "WindowsHRESULT".into(),
                    code: i64::from(code),
                    native_operation: Some(operation),
                }),
                _ => None,
            };
            (permission, outcome, error.fault(), os_error)
        }
    }
}

async fn run<F>(stage: Stage, agent: Option<Agent>, identifier: String, op: F) -> Report
where
    F: FnOnce(&Context) -> Step + Send + 'static,
{
    // bundle / exe のパス読み取りは例外を投げない（#2543 から同じ経路）。
    let launch = backend::launch();
    let context = Context { launch, identifier };
    let (permission, outcome, fault, os_error) =
        resolve(stage, with_native(move || op(&context)).await);
    let report = Report {
        stage,
        launch,
        backend: backend::BACKEND,
        permission,
        outcome,
        fault,
        os_error,
    };
    let mut fields = serde_json::to_value(&report).unwrap_or_else(|_| json!({}));
    fields["source"] = json!("native");
    fields["event"] = json!("notification");
    if let Some(agent) = agent {
        fields["agent"] = json!(agent);
    }
    crate::lifecycle::emit(fields);
    report
}

/// 前後の空白を落とし、末尾を `…` にして `max` 文字以内へ。
fn clip(text: &str, max: usize) -> String {
    let text = text.trim();
    if text.chars().count() <= max {
        return text.to_string();
    }
    let mut clipped: String = text.chars().take(max - 1).collect();
    clipped.push('…');
    clipped
}

/// 英数字と `-` だけの短い文字列を token として受け取る。それ以外はクリックを返さない。
fn token_of(token: &str) -> Option<String> {
    let valid = !token.is_empty()
        && token.chars().count() <= TOKEN_MAX_CHARS
        && token.chars().all(|c| c.is_ascii_alphanumeric() || c == '-');
    valid.then(|| token.to_string())
}

/// OS の通知の識別子。token から導くので、取り下げで同じ通知を指せる。
#[cfg_attr(not(target_os = "macos"), allow(dead_code))]
pub(crate) fn notification_id(token: &str) -> String {
    format!("doggies-{token}")
}

static APP: OnceLock<tauri::AppHandle> = OnceLock::new();

/// 起動時に 1 度だけ呼ぶ。クリックを受け取る先（AppHandle）を覚え、macOS は delegate を設定する。
pub fn install(app: &tauri::AppHandle) {
    let _ = APP.set(app.clone());
    backend::install(backend::launch());
}

/// 通知のクリック（OS から呼ばれる）。main ウィンドウを前面に出し、token を renderer へ返す。
/// 遷移の結果は renderer が `completion_notification` に残す（#2605 意思決定 3）。
#[cfg_attr(not(any(target_os = "macos", windows)), allow(dead_code))]
pub(crate) fn activate(token: Option<String>) {
    let Some(app) = APP.get() else { return };
    if let Some(window) = app.get_webview_window(MAIN_WINDOW) {
        let _ = window.unminimize();
        let _ = window.show();
        let _ = window.set_focus();
    }
    if let Some(token) = token {
        let _ = app.emit_to(MAIN_WINDOW, ACTIVATED_EVENT, token);
    }
}

fn identifier(app: &tauri::AppHandle) -> String {
    app.config().identifier.clone()
}

#[tauri::command]
pub async fn notification_status(app: tauri::AppHandle) -> Report {
    run(Stage::Status, None, identifier(&app), |context| {
        backend::status(context).map(|permission| (permission, None, None))
    })
    .await
}

#[tauri::command]
pub async fn notification_enable(app: tauri::AppHandle) -> Report {
    run(Stage::Enable, None, identifier(&app), |context| {
        backend::request(context).map(|(permission, os_error)| (permission, None, os_error))
    })
    .await
}

#[tauri::command]
pub async fn notification_send(
    app: tauri::AppHandle,
    agent: Agent,
    title: String,
    body: String,
    token: String,
) -> Report {
    let title = clip(&title, TITLE_MAX_CHARS);
    let body = clip(&body, BODY_MAX_CHARS);
    let token = token_of(&token);
    run(Stage::Send, Some(agent), identifier(&app), move |context| {
        let permission = backend::status(context)?;
        if permission != Permission::Granted {
            return Ok((permission, Some(Outcome::Refused), None));
        }
        backend::deliver(context, &title, &body, token.as_deref())
            .map(|(outcome, os_error)| (permission, Some(outcome), os_error))
    })
    .await
}

/// 利用者がアプリで見た作業の通知を OS から消す（#2618）。token として通らないものは捨てる。
#[tauri::command]
pub async fn notification_withdraw(app: tauri::AppHandle, tokens: Vec<String>) -> Report {
    let tokens: Vec<String> = tokens
        .iter()
        .filter_map(|token| token_of(token))
        .take(WITHDRAW_MAX_TOKENS)
        .collect();
    run(Stage::Withdraw, None, identifier(&app), move |context| {
        if tokens.is_empty() {
            return Err(NativeError::Precondition);
        }
        let permission = backend::status(context)?;
        backend::withdraw(context, &tokens).map(|outcome| (permission, Some(outcome), None))
    })
    .await
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn windows_api_failures_keep_operation_and_hresult_without_granting() {
        for operation in [
            WindowsOperation::CreateNotifier,
            WindowsOperation::GetSetting,
            WindowsOperation::InitializeSender,
        ] {
            for code in [0x80070490_u32 as i32, 0x80070005_u32 as i32] {
                let (permission, _, fault, error) =
                    resolve(Stage::Enable, Err(NativeError::WindowsApi(operation, code)));
                assert_eq!(permission, Permission::Unknown);
                assert_eq!(fault, Fault::NativeException);
                let error = error.unwrap();
                assert_eq!(error.native_operation, Some(operation));
                assert_eq!(error.code, i64::from(code));
                assert_eq!(error.domain, "WindowsHRESULT");
            }
        }
    }

    #[test]
    fn windows_hresult_survives_every_native_failure_stage_without_an_error_message() {
        let code = 0x80070005_u32 as i32;
        for stage in [Stage::Status, Stage::Enable, Stage::Send, Stage::Withdraw] {
            let (permission, outcome, fault, error) =
                resolve(stage, Err(NativeError::WindowsHresult(code)));
            assert_eq!(permission, Permission::Unknown);
            assert_eq!(fault, Fault::NativeException);
            assert_eq!(
                outcome,
                matches!(stage, Stage::Send | Stage::Withdraw).then_some(Outcome::Rejected)
            );
            assert_eq!(
                error,
                Some(OsError {
                    domain: "WindowsHRESULT".into(),
                    code: i64::from(code),
                    native_operation: None,
                })
            );
        }
    }

    #[test]
    fn precondition_is_unsupported_and_refused_while_other_faults_are_unknown_and_rejected() {
        assert_eq!(
            resolve(Stage::Send, Err(NativeError::Precondition)),
            (
                Permission::Unsupported,
                Some(Outcome::Refused),
                Fault::Precondition,
                None
            )
        );
        assert_eq!(
            resolve(Stage::Send, Err(NativeError::NativeException)),
            (
                Permission::Unknown,
                Some(Outcome::Rejected),
                Fault::NativeException,
                None
            )
        );
        assert_eq!(
            resolve(Stage::Enable, Err(NativeError::Timeout)),
            (Permission::Unknown, None, Fault::Timeout, None)
        );
        assert_eq!(
            resolve(Stage::Status, Ok((Permission::Denied, None, None))),
            (Permission::Denied, None, Fault::None, None)
        );
    }

    #[test]
    fn report_serializes_to_the_doctor_vocabulary_without_free_text() {
        let report = Report {
            stage: Stage::Send,
            launch: Launch::Unbundled,
            backend: Backend::Un,
            permission: Permission::Unsupported,
            outcome: Some(Outcome::Refused),
            fault: Fault::Precondition,
            os_error: None,
        };
        assert_eq!(
            serde_json::to_value(&report).unwrap(),
            json!({"stage":"send","launch":"unbundled","backend":"un","permission":"unsupported","outcome":"refused","fault":"precondition"})
        );
        assert_eq!(
            serde_json::to_value(Report {
                stage: Stage::Status,
                outcome: None,
                ..report
            })
            .unwrap(),
            json!({"stage":"status","launch":"unbundled","backend":"un","permission":"unsupported","fault":"precondition"})
        );
    }

    #[test]
    fn os_error_appears_as_domain_and_code_only_when_the_os_returned_one() {
        let os_error = OsError {
            domain: "UNErrorDomain".into(),
            code: 1,
            native_operation: None,
        };
        assert_eq!(
            resolve(
                Stage::Send,
                Ok((
                    Permission::Granted,
                    Some(Outcome::Rejected),
                    Some(os_error.clone())
                ))
            ),
            (
                Permission::Granted,
                Some(Outcome::Rejected),
                Fault::None,
                Some(os_error.clone())
            )
        );
        let report = Report {
            stage: Stage::Send,
            launch: Launch::AppBundle,
            backend: Backend::Un,
            permission: Permission::Granted,
            outcome: Some(Outcome::Rejected),
            fault: Fault::None,
            os_error: Some(os_error),
        };
        assert_eq!(
            serde_json::to_value(&report).unwrap(),
            json!({"stage":"send","launch":"app_bundle","backend":"un","permission":"granted","outcome":"rejected","fault":"none","error_domain":"UNErrorDomain","error_code":1})
        );
    }

    #[test]
    fn long_title_and_body_are_clipped() {
        assert_eq!(
            clip("  経営会議の論点整理  ", TITLE_MAX_CHARS),
            "経営会議の論点整理"
        );
        let clipped = clip(&"あ".repeat(TITLE_MAX_CHARS + 5), TITLE_MAX_CHARS);
        assert_eq!(clipped.chars().count(), TITLE_MAX_CHARS);
        assert!(clipped.ends_with('…'));
        assert_eq!(
            clip(&"x".repeat(BODY_MAX_CHARS), BODY_MAX_CHARS)
                .chars()
                .count(),
            BODY_MAX_CHARS
        );
        assert!(serde_json::from_str::<Agent>("\"secret\"").is_err());
    }

    #[test]
    fn withdraw_carries_an_outcome_and_its_report_has_no_token() {
        assert_eq!(
            resolve(Stage::Withdraw, Err(NativeError::Precondition)),
            (
                Permission::Unsupported,
                Some(Outcome::Refused),
                Fault::Precondition,
                None
            )
        );
        let report = Report {
            stage: Stage::Withdraw,
            launch: Launch::AppBundle,
            backend: Backend::Un,
            permission: Permission::Granted,
            outcome: Some(Outcome::Accepted),
            fault: Fault::None,
            os_error: None,
        };
        assert_eq!(
            serde_json::to_value(&report).unwrap(),
            json!({"stage":"withdraw","launch":"app_bundle","backend":"un","permission":"granted","outcome":"accepted","fault":"none"})
        );
        let uuid = "0b8f1c2e-3d4a-4b5c-8d6e-7f8091a2b3c4";
        assert_eq!(notification_id(uuid), format!("doggies-{uuid}"));
    }

    #[test]
    fn only_short_alphanumeric_tokens_are_kept() {
        let uuid = "0b8f1c2e-3d4a-4b5c-8d6e-7f8091a2b3c4";
        assert_eq!(token_of(uuid).as_deref(), Some(uuid));
        assert_eq!(token_of(""), None);
        assert_eq!(token_of("/Users/secret/project"), None);
        assert_eq!(token_of(&"a".repeat(TOKEN_MAX_CHARS + 1)), None);
    }

    #[test]
    fn send_report_carries_neither_text_nor_token() {
        let report = Report {
            stage: Stage::Send,
            launch: Launch::AppBundle,
            backend: Backend::Un,
            permission: Permission::Granted,
            outcome: Some(Outcome::Accepted),
            fault: Fault::None,
            os_error: None,
        };
        let serialized = serde_json::to_string(&report).unwrap();
        for leaked in ["title", "body", "token"] {
            assert!(!serialized.contains(leaked), "{leaked}");
        }
    }

    #[test]
    fn task_results_pass_the_boundary_unchanged() {
        let ok = tauri::async_runtime::block_on(with_native(|| Ok::<u8, NativeError>(7)));
        assert_eq!(ok, Ok(7));
        let err =
            tauri::async_runtime::block_on(with_native(|| Err::<u8, _>(NativeError::Timeout)));
        assert_eq!(err, Err(NativeError::Timeout));
        let (_sender, receiver) = mpsc::channel::<()>();
        assert_eq!(
            wait(receiver, Duration::from_millis(1)),
            Err(NativeError::Timeout)
        );
    }
}
