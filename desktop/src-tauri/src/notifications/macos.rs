//! macOS backend: UN framework で権限の照会・要求と配送を一つの身元で行う（#2546）。
//! 旧実装は配送だけ deprecated の NSUserNotificationCenter（開発版は Terminal 名義）だった。
//! クリックは delegate の `didReceiveNotificationResponse` で受け、`userInfo` の token を返す
//! （#2605）。`willPresentNotification` は実装しないので、前面にあるときは今どおり出さない。
use super::{
    activate, notification_id, wait, Backend, Context, Launch, NativeError, OsError, Outcome,
    Permission, DELIVER_TIMEOUT, REQUEST_TIMEOUT, STATUS_TIMEOUT,
};
use block2::{DynBlock, RcBlock};
use objc2::{define_class, msg_send, rc::Retained, runtime::ProtocolObject, AllocAnyThread};
use objc2_foundation::{
    NSArray, NSBundle, NSDictionary, NSError, NSObject, NSObjectProtocol, NSString,
};
use objc2_user_notifications::{
    UNAuthorizationOptions, UNAuthorizationStatus, UNMutableNotificationContent,
    UNNotificationRequest, UNNotificationResponse, UNNotificationSetting, UNNotificationSettings,
    UNUserNotificationCenter, UNUserNotificationCenterDelegate,
};
use std::{ptr::NonNull, sync::mpsc};

const TOKEN_KEY: &str = "token";

define_class!(
    #[unsafe(super(NSObject))]
    #[name = "DoggiesNotificationDelegate"]
    struct Delegate;

    unsafe impl NSObjectProtocol for Delegate {}

    unsafe impl UNUserNotificationCenterDelegate for Delegate {
        #[unsafe(method(userNotificationCenter:didReceiveNotificationResponse:withCompletionHandler:))]
        fn did_receive(
            &self,
            _center: &UNUserNotificationCenter,
            response: &UNNotificationResponse,
            completion: &DynBlock<dyn Fn()>,
        ) {
            activate(token_of(
                &response.notification().request().content().userInfo(),
            ));
            completion.call(());
        }
    }
);

impl Delegate {
    fn new() -> Retained<Self> {
        let this = Self::alloc().set_ivars(());
        unsafe { msg_send![super(this), init] }
    }
}

fn token_of(user_info: &NSDictionary) -> Option<String> {
    let value = user_info.objectForKey(&NSString::from_str(TOKEN_KEY))?;
    value
        .downcast_ref::<NSString>()
        .map(|token| token.to_string())
}

/// UN framework の delegate は weak 参照なので、プロセスの寿命まで手放さない（1 個だけ）。
/// `.app` の外では framework が NSException を投げる（#2542）ので触らない。
pub(super) fn install(launch: Launch) {
    if launch != Launch::AppBundle {
        return;
    }
    let _ = objc2::exception::catch(|| {
        let delegate = Delegate::new();
        UNUserNotificationCenter::currentNotificationCenter()
            .setDelegate(Some(ProtocolObject::from_ref(&*delegate)));
        std::mem::forget(delegate);
    });
}

pub(super) const BACKEND: Backend = Backend::Un;

/// 直接起動した開発バイナリは bundle proxy を持たず、UN framework が NSException を投げる
/// （#2542）。`.app` 拡張子と identifier の有無で判定する（#2543 と同じ）。
pub(super) fn launch() -> Launch {
    let bundle = NSBundle::mainBundle();
    let path = bundle.bundlePath().to_string();
    let bundled = std::path::Path::new(&path)
        .extension()
        .is_some_and(|ext| ext == "app")
        && bundle.bundleIdentifier().is_some_and(|id| !id.is_empty());
    if bundled {
        Launch::AppBundle
    } else {
        Launch::Unbundled
    }
}

fn center(context: &Context) -> Result<Retained<UNUserNotificationCenter>, NativeError> {
    if context.launch != Launch::AppBundle {
        return Err(NativeError::Precondition);
    }
    Ok(UNUserNotificationCenter::currentNotificationCenter())
}

fn permission_of(status: UNAuthorizationStatus, alert: UNNotificationSetting) -> Permission {
    match status {
        UNAuthorizationStatus::NotDetermined => Permission::Default,
        UNAuthorizationStatus::Authorized if alert == UNNotificationSetting::Enabled => {
            Permission::Granted
        }
        _ => Permission::Denied,
    }
}

pub(super) fn status(context: &Context) -> Result<Permission, NativeError> {
    let center = center(context)?;
    let (sender, receiver) = mpsc::channel();
    let completion = RcBlock::new(move |settings: NonNull<UNNotificationSettings>| {
        // The framework owns settings for the duration of this callback.
        let settings = unsafe { settings.as_ref() };
        let _ = sender.send(permission_of(
            settings.authorizationStatus(),
            settings.alertSetting(),
        ));
    });
    center.getNotificationSettingsWithCompletionHandler(&completion);
    wait(receiver, STATUS_TIMEOUT)
}

/// NSError の domain と code だけを取り出す。文章（localizedDescription / userInfo）は読まない。
fn os_error(error: *mut NSError) -> Option<OsError> {
    // The framework owns error for the duration of the completion callback.
    let error = unsafe { error.as_ref() }?;
    Some(OsError {
        domain: error.domain().to_string(),
        code: error.code() as i64,
        native_operation: None,
    })
}

pub(super) fn request(context: &Context) -> Result<(Permission, Option<OsError>), NativeError> {
    let center = center(context)?;
    let (sender, receiver) = mpsc::channel();
    let completion = RcBlock::new(move |_: objc2::runtime::Bool, error: *mut NSError| {
        let _ = sender.send(os_error(error));
    });
    center.requestAuthorizationWithOptions_completionHandler(
        UNAuthorizationOptions::Alert | UNAuthorizationOptions::Sound,
        &completion,
    );
    let os_error = wait(receiver, REQUEST_TIMEOUT)?;
    status(context).map(|permission| (permission, os_error))
}

pub(super) fn deliver(
    context: &Context,
    title: &str,
    body: &str,
    token: Option<&str>,
) -> Result<(Outcome, Option<OsError>), NativeError> {
    let center = center(context)?;
    let content = UNMutableNotificationContent::new();
    content.setTitle(&NSString::from_str(title));
    content.setBody(&NSString::from_str(body));
    if let Some(token) = token {
        let user_info = NSDictionary::from_slices(
            &[&*NSString::from_str(TOKEN_KEY)],
            &[&*NSString::from_str(token)],
        );
        // userInfo is a plist dictionary; NSString keys and values are valid plist objects.
        unsafe {
            content.setUserInfo(Retained::cast_unchecked::<NSDictionary>(user_info).as_ref())
        };
    }
    // token から導いた識別子なら、取り下げで同じ通知を指せる（#2618）。
    let identifier = NSString::from_str(&token.map(notification_id).unwrap_or_else(|| {
        format!(
            "doggies-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap_or_default()
                .as_millis()
        )
    }));
    let request =
        UNNotificationRequest::requestWithIdentifier_content_trigger(&identifier, &content, None);
    let (sender, receiver) = mpsc::channel();
    let completion = RcBlock::new(move |error: *mut NSError| {
        // Only domain and code; the NSError text never leaves this callback.
        let _ = sender.send(os_error(error));
    });
    center.addNotificationRequest_withCompletionHandler(&request, Some(&completion));
    wait(receiver, DELIVER_TIMEOUT).map(|os_error| match os_error {
        None => (Outcome::Accepted, None),
        Some(os_error) => (Outcome::Rejected, Some(os_error)),
    })
}

/// 通知センターに残る通知を識別子で消す。完了 callback の無い API なので、依頼できたら
/// `accepted`。該当の通知がもう無くても OS は何も返さない。
pub(super) fn withdraw(context: &Context, tokens: &[String]) -> Result<Outcome, NativeError> {
    let center = center(context)?;
    let identifiers: Vec<_> = tokens
        .iter()
        .map(|token| NSString::from_str(&notification_id(token)))
        .collect();
    center.removeDeliveredNotificationsWithIdentifiers(&NSArray::from_retained_slice(&identifiers));
    Ok(Outcome::Accepted)
}

#[cfg(test)]
mod tests {
    use super::super::with_native;
    use super::*;
    use objc2_foundation::NSException;
    use tauri::async_runtime::block_on;

    fn context() -> Context {
        Context {
            launch: launch(),
            identifier: "com.stellar-aiz.doggies".into(),
        }
    }

    #[test]
    fn unbundled_test_process_refuses_every_stage_before_touching_the_framework() {
        // The cargo test binary is not an .app, exactly like `tauri dev` (#2542).
        assert_eq!(launch(), Launch::Unbundled);
        assert_eq!(
            block_on(with_native(|| status(&context()))),
            Err(NativeError::Precondition)
        );
        assert_eq!(
            block_on(with_native(|| request(&context()))),
            Err(NativeError::Precondition)
        );
        assert_eq!(
            block_on(with_native(|| deliver(
                &context(),
                "doggies",
                "fixture",
                None
            ))),
            Err(NativeError::Precondition)
        );
        assert_eq!(
            block_on(with_native(|| withdraw(&context(), &["fixture".into()]))),
            Err(NativeError::Precondition)
        );
    }

    #[test]
    fn thrown_objc_exception_becomes_a_fault_and_the_process_survives() {
        let result = block_on(with_native(|| -> Result<(), NativeError> {
            let exception = NSException::new(
                &NSString::from_str("DoggiesNotificationFixture"),
                Some(&NSString::from_str("must-not-persist-reason")),
                None,
            )
            .unwrap();
            exception.raise()
        }));
        assert_eq!(result, Err(NativeError::NativeException));
    }

    #[test]
    fn ns_error_keeps_domain_and_code_and_null_means_no_error() {
        let error = unsafe {
            NSError::errorWithDomain_code_userInfo(&NSString::from_str("UNErrorDomain"), 1, None)
        };
        assert_eq!(
            os_error(Retained::as_ptr(&error).cast_mut()),
            Some(OsError {
                domain: "UNErrorDomain".into(),
                code: 1,
                native_operation: None,
            })
        );
        assert_eq!(os_error(std::ptr::null_mut()), None);
    }

    #[test]
    fn authorization_maps_to_the_bounded_permission_vocabulary() {
        assert_eq!(
            permission_of(
                UNAuthorizationStatus::NotDetermined,
                UNNotificationSetting::NotSupported
            ),
            Permission::Default
        );
        assert_eq!(
            permission_of(
                UNAuthorizationStatus::Authorized,
                UNNotificationSetting::Enabled
            ),
            Permission::Granted
        );
        assert_eq!(
            permission_of(
                UNAuthorizationStatus::Authorized,
                UNNotificationSetting::Disabled
            ),
            Permission::Denied
        );
        assert_eq!(
            permission_of(
                UNAuthorizationStatus::Denied,
                UNNotificationSetting::Enabled
            ),
            Permission::Denied
        );
    }
}
