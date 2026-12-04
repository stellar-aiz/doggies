//! Windows backend: WinRT toast を直接呼ぶ（#2546）。起動形態の判定と設定値の語彙変換は
//! OS 非依存の純関数にしてホストの `cargo test` で検査し、WinRT 呼び出しだけを
//! `cfg(windows)` に閉じる。送信と取り下げは同じ token・アプリID を使う（#3134）。
#![cfg_attr(not(windows), allow(dead_code))]
use super::{Launch, Permission};
use std::path::Path;

/// インストールされていないアプリが名乗る既存の AppUserModelID。送り主は PowerShell。
const POWERSHELL_APP_ID: &str =
    "{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe";

/// `tauri dev` / `cargo run` の実行ファイルは `target\debug|release` 直下にあり、
/// AppUserModelID を持たない。旧 tauri-plugin-notification と同じ判定。
pub(crate) fn launch_of(exe_dir: &Path) -> Launch {
    let leaf = exe_dir.file_name().and_then(|name| name.to_str());
    let parent = exe_dir
        .parent()
        .and_then(|dir| dir.file_name())
        .and_then(|name| name.to_str());
    if parent == Some("target") && matches!(leaf, Some("debug" | "release")) {
        Launch::Unbundled
    } else {
        Launch::AppBundle
    }
}

/// `Windows.UI.Notifications.NotificationSetting` の整数値を権限語彙へ。
/// Enabled=0 だけが granted、DisabledForApplication=1 / DisabledForUser=2 /
/// DisabledByGroupPolicy=3 / DisabledByManifest=4 は denied、未知の値は unknown。
pub(crate) fn permission_of(setting: i32) -> Permission {
    match setting {
        0 => Permission::Granted,
        1..=4 => Permission::Denied,
        _ => Permission::Unknown,
    }
}

pub(crate) fn app_user_model_id(launch: Launch, identifier: &str) -> String {
    match launch {
        Launch::Unbundled => POWERSHELL_APP_ID.to_string(),
        Launch::AppBundle => identifier.to_string(),
    }
}

/// token_of が許可する ASCII 1〜64文字を可逆に分ける。tag/group は各64文字以内
/// （Windows 10 15063以降）。同じprefixでも後半の異なるtokenを上書きしない。
fn identity(token: &str) -> (String, String) {
    let (tag, suffix) = token.split_at(token.len().min(32));
    (tag.into(), format!("doggies-{suffix}"))
}

#[cfg(windows)]
mod native {
    use super::super::{
        Backend, Context, Launch, NativeError, OsError, Outcome, Permission, WindowsOperation,
    };
    use super::{app_user_model_id, identity, launch_of, permission_of};
    use ::windows::core::{IInspectable, Interface, HSTRING};
    use ::windows::Data::Xml::Dom::XmlDocument;
    use ::windows::Foundation::TypedEventHandler;
    use ::windows::UI::Notifications::{
        ToastNotification, ToastNotificationManager, ToastNotifier, ToastTemplateType,
    };

    pub(crate) const BACKEND: Backend = Backend::WindowsToast;

    /// toast はクリックの handler を通知ごとに持つので、起動時に設定するものは無い。
    pub(crate) fn install(_: Launch) {}

    pub(crate) fn launch() -> Launch {
        std::env::current_exe()
            .ok()
            .and_then(|exe| exe.parent().map(launch_of))
            .unwrap_or(Launch::Unbundled)
    }

    fn os_error(error: ::windows::core::Error) -> NativeError {
        NativeError::WindowsHresult(error.code().0)
    }

    fn notifier(context: &Context) -> Result<ToastNotifier, NativeError> {
        let id = app_user_model_id(context.launch, &context.identifier);
        ToastNotificationManager::CreateToastNotifierWithId(&HSTRING::from(id.as_str())).map_err(
            |error| NativeError::WindowsApi(WindowsOperation::CreateNotifier, error.code().0),
        )
    }

    pub(crate) fn status(context: &Context) -> Result<Permission, NativeError> {
        notifier(context)?
            .Setting()
            .map(|setting| permission_of(setting.0))
            .map_err(|error| NativeError::WindowsApi(WindowsOperation::GetSetting, error.code().0))
    }

    /// Identity-less desktop apps cannot read Setting before their first notification (#3136).
    /// Initialize only on an explicit enable, then read the real setting: never infer permission
    /// from ERROR_NOT_FOUND. Same workaround as Windows Community Toolkit's ToastNotifierCompat.
    pub(crate) fn request(context: &Context) -> Result<(Permission, Option<OsError>), NativeError> {
        request_with(|| status(context), || initialize_sender(context))
            .map(|permission| (permission, None))
    }

    fn request_with(
        mut status: impl FnMut() -> Result<Permission, NativeError>,
        initialize: impl FnOnce() -> Result<(), NativeError>,
    ) -> Result<Permission, NativeError> {
        match status() {
            Err(NativeError::WindowsApi(WindowsOperation::GetSetting, code))
                if code == 0x80070490_u32 as i32 =>
            {
                initialize()?;
                status()
            }
            result => result,
        }
    }

    fn initialize_sender(context: &Context) -> Result<(), NativeError> {
        let initialize = || -> ::windows::core::Result<()> {
            let xml = content("doggies", "Notification initialization")?;
            // No banner, sound or persistent history. A bounded expiration backs up cleanup.
            let audio = xml.CreateElement(&HSTRING::from("audio"))?;
            audio.SetAttribute(&HSTRING::from("silent"), &HSTRING::from("true"))?;
            xml.DocumentElement()?.AppendChild(&audio)?;
            let toast = ToastNotification::CreateToastNotification(&xml)?;
            toast.SetSuppressPopup(true)?;
            toast.SetTag(&HSTRING::from("doggies-init"))?;
            toast.SetGroup(&HSTRING::from("doggies-init"))?;
            let ticks = std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap_or_default()
                .as_nanos()
                / 100;
            let expiration = ::windows::Foundation::DateTime {
                UniversalTime: ticks as i64 + 116444736000000000 + 150000000,
            };
            let expiration = ::windows::Foundation::PropertyValue::CreateDateTime(expiration)?
                .cast::<::windows::Foundation::IReference<::windows::Foundation::DateTime>>(
            )?;
            toast.SetExpirationTime(&expiration)?;
            let id = HSTRING::from(app_user_model_id(context.launch, &context.identifier));
            ToastNotificationManager::CreateToastNotifierWithId(&id)?.Show(&toast)?;
            ToastNotificationManager::History()?.RemoveGroupedTagWithId(
                &HSTRING::from("doggies-init"),
                &HSTRING::from("doggies-init"),
                &id,
            )?;
            Ok(())
        };
        initialize().map_err(|error| {
            NativeError::WindowsApi(WindowsOperation::InitializeSender, error.code().0)
        })
    }

    pub(crate) fn deliver(
        context: &Context,
        title: &str,
        body: &str,
        token: Option<&str>,
    ) -> Result<(Outcome, Option<OsError>), NativeError> {
        let toast =
            ToastNotification::CreateToastNotification(&content(title, body).map_err(os_error)?)
                .map_err(os_error)?;
        if let Some(token) = token {
            let (tag, group) = identity(token);
            toast.SetTag(&HSTRING::from(tag)).map_err(os_error)?;
            toast.SetGroup(&HSTRING::from(group)).map_err(os_error)?;
        }
        let token = token.map(str::to_string);
        // OS が保持する handler がこの通知の token を抱える。終了後のセッション復元は契約外。
        toast
            .Activated(&TypedEventHandler::<ToastNotification, IInspectable>::new(
                move |_, _| {
                    super::super::activate(token.clone());
                    Ok(())
                },
            ))
            .map_err(os_error)?;
        Ok(match notifier(context)?.Show(&toast) {
            Ok(()) => (Outcome::Accepted, None),
            Err(error) => (
                Outcome::Rejected,
                Some(OsError {
                    domain: "WindowsHRESULT".into(),
                    code: i64::from(error.code().0),
                    native_operation: None,
                }),
            ),
        })
    }

    /// DOM のテキストノードとして値を入れるので XML の特殊文字を文法として解釈しない。
    fn content(title: &str, body: &str) -> ::windows::core::Result<XmlDocument> {
        let xml = ToastNotificationManager::GetTemplateContent(ToastTemplateType::ToastText02)?;
        let nodes = xml.GetElementsByTagName(&HSTRING::from("text"))?;
        for (index, text) in [title, body].iter().enumerate() {
            nodes
                .Item(index as u32)?
                .AppendChild(&xml.CreateTextNode(&HSTRING::from(*text))?)?;
        }
        Ok(xml)
    }

    /// 該当する通知が既に無くても成功する。全件削除や別アプリの履歴には触らない。
    pub(crate) fn withdraw(context: &Context, tokens: &[String]) -> Result<Outcome, NativeError> {
        let id = HSTRING::from(app_user_model_id(context.launch, &context.identifier));
        let history = ToastNotificationManager::History().map_err(os_error)?;
        for token in tokens {
            let (tag, group) = identity(token);
            history
                .RemoveGroupedTagWithId(&HSTRING::from(tag), &HSTRING::from(group), &id)
                .map_err(os_error)?;
        }
        Ok(Outcome::Accepted)
    }

    #[cfg(test)]
    mod tests {
        use super::{NativeError, Permission, WindowsOperation};

        #[test]
        fn only_missing_setting_is_initialized_then_permission_is_read_again() {
            use std::cell::Cell;
            for permission in [Permission::Granted, Permission::Denied, Permission::Unknown] {
                let reads = Cell::new(0);
                let initialized = Cell::new(false);
                let result = super::request_with(
                    || {
                        reads.set(reads.get() + 1);
                        if initialized.get() {
                            Ok(permission)
                        } else {
                            Err(NativeError::WindowsApi(
                                WindowsOperation::GetSetting,
                                0x80070490_u32 as i32,
                            ))
                        }
                    },
                    || {
                        initialized.set(true);
                        Ok(())
                    },
                );
                assert_eq!(result, Ok(permission));
                assert_eq!(reads.get(), 2);
            }
            for operation in [
                WindowsOperation::CreateNotifier,
                WindowsOperation::GetSetting,
            ] {
                for code in [0x80070490_u32 as i32, 0x80070005_u32 as i32] {
                    if operation == WindowsOperation::GetSetting && code == 0x80070490_u32 as i32 {
                        continue;
                    }
                    let error = NativeError::WindowsApi(operation, code);
                    assert_eq!(
                        super::request_with(|| Err(error), || panic!("unexpected initialization")),
                        Err(error)
                    );
                }
            }
        }

        #[test]
        fn initialization_or_repeated_status_failure_is_never_granted() {
            let missing =
                NativeError::WindowsApi(WindowsOperation::GetSetting, 0x80070490_u32 as i32);
            let denied =
                NativeError::WindowsApi(WindowsOperation::InitializeSender, 0x80070005_u32 as i32);
            assert_eq!(
                super::request_with(|| Err(missing), || Err(denied)),
                Err(denied)
            );
            assert_eq!(
                super::request_with(|| Err(missing), || Ok(())),
                Err(missing)
            );
            for permission in [Permission::Granted, Permission::Denied, Permission::Unknown] {
                assert_eq!(
                    super::request_with(|| Ok(permission), || panic!("unexpected initialization")),
                    Ok(permission)
                );
            }
        }

        #[test]
        fn native_error_keeps_hresult_without_the_os_message() {
            let code = ::windows::core::HRESULT(0x80070005_u32 as i32);
            let error = ::windows::core::Error::new(code, "private-title");
            assert_eq!(
                super::os_error(error),
                super::NativeError::WindowsHresult(code.0)
            );
        }

        #[test]
        fn content_preserves_xml_characters_and_japanese() {
            let title = "作業 <A> & B";
            let body = "本文 > \"引用\" & 確認";
            let xml = super::content(title, body).unwrap();
            let nodes = xml
                .GetElementsByTagName(&windows::core::HSTRING::from("text"))
                .unwrap();
            assert_eq!(
                nodes.Item(0).unwrap().InnerText().unwrap().to_string(),
                title
            );
            assert_eq!(
                nodes.Item(1).unwrap().InnerText().unwrap().to_string(),
                body
            );
        }
    }
}

#[cfg(windows)]
pub(super) use native::*;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn notification_identity_preserves_the_entire_token_within_os_limits() {
        for token in [
            "a".into(),
            "a".repeat(32),
            "a".repeat(64),
            format!("{}b", "a".repeat(63)),
        ] {
            let (tag, group) = identity(&token);
            assert!(!tag.is_empty() && tag.len() <= 64 && group.len() <= 64);
            assert_eq!(
                format!("{tag}{}", group.strip_prefix("doggies-").unwrap()),
                token
            );
            assert_eq!(identity(&token), (tag, group));
        }
        assert_ne!(
            identity(&"a".repeat(64)),
            identity(&format!("{}b", "a".repeat(63)))
        );
    }

    #[test]
    fn cargo_target_tree_is_unbundled_and_everything_else_is_app_bundle() {
        assert_eq!(
            launch_of(Path::new("C:/src/doggies/target/debug")),
            Launch::Unbundled
        );
        assert_eq!(
            launch_of(Path::new("C:/src/doggies/target/release")),
            Launch::Unbundled
        );
        assert_eq!(
            launch_of(Path::new("C:/Program Files/doggies")),
            Launch::AppBundle
        );
        assert_eq!(
            launch_of(Path::new("C:/src/other/debug")),
            Launch::AppBundle
        );
        assert_eq!(launch_of(Path::new("/")), Launch::AppBundle);
    }

    #[test]
    fn notification_setting_maps_to_the_bounded_permission_vocabulary() {
        assert_eq!(permission_of(0), Permission::Granted);
        for disabled in 1..=4 {
            assert_eq!(
                permission_of(disabled),
                Permission::Denied,
                "setting {disabled}"
            );
        }
        assert_eq!(permission_of(5), Permission::Unknown);
        assert_eq!(permission_of(-1), Permission::Unknown);
    }

    #[test]
    fn dev_tree_uses_the_powershell_identity_and_installed_uses_the_app_identifier() {
        assert_eq!(
            app_user_model_id(Launch::Unbundled, "com.stellar-aiz.doggies"),
            POWERSHELL_APP_ID
        );
        assert_eq!(
            app_user_model_id(Launch::AppBundle, "com.stellar-aiz.doggies"),
            "com.stellar-aiz.doggies"
        );
    }
}
