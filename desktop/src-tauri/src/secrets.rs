//! OS secure storage is owned here, once per desktop process.
//!
//! Renderer code names the capability a child needs; it never decides which keys belong to
//! that capability. Reads are cached for the process lifetime, including missing entries. The
//! mutex deliberately covers the native read: that is the smallest single-flight primitive and
//! keeps concurrent windows/spawns from presenting the same Keychain prompt more than once.

use serde::Deserialize;
use std::{collections::HashMap, sync::Mutex};
use tauri::State;

const SERVICE: &str = "doggies";
const OPENAI_API_KEY: &str = "openai_api_key";
const ANTHROPIC_API_KEY: &str = "anthropic_api_key";
const CLAUDE_CODE_OAUTH_TOKEN: &str = "claude_code_oauth_token";
// slack_bot_token は実行へ渡す経路が無いまま残っていたので外した（通知先の token は
// `project settings` の connector 宣言で置く。#2611）。keychain に残った値は消さない。
fn allowed_key(key: &str) -> bool {
    matches!(
        key,
        ANTHROPIC_API_KEY | CLAUDE_CODE_OAUTH_TOKEN | OPENAI_API_KEY
    )
}

#[derive(Clone, Debug, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum SecretCapability {
    Claude,
    Codex,
}

#[derive(Debug)]
enum BackendError {
    Denied(String),
    Other(String),
}

impl BackendError {
    fn result(&self) -> &'static str {
        match self {
            Self::Denied(_) => "denied",
            Self::Other(_) => "error",
        }
    }

    fn detail(&self) -> &str {
        match self {
            Self::Denied(detail) | Self::Other(detail) => detail,
        }
    }

    fn public_message(&self) -> String {
        match self {
            Self::Denied(_) => "secure storage access denied".to_string(),
            Self::Other(_) => "secure storage operation failed".to_string(),
        }
    }
}

trait SecretBackend: Send + Sync {
    fn get(&self, key: &str) -> Result<Option<String>, BackendError>;
    fn save(&self, key: &str, value: &str) -> Result<(), BackendError>;
    fn delete(&self, key: &str) -> Result<(), BackendError>;
}

struct KeyringBackend;

impl KeyringBackend {
    fn entry(key: &str) -> Result<keyring::Entry, BackendError> {
        keyring::Entry::new(SERVICE, key).map_err(Self::classify)
    }

    fn classify(error: keyring::Error) -> BackendError {
        let detail = error.to_string();
        match error {
            keyring::Error::NoStorageAccess(_) => BackendError::Denied(detail),
            _ => BackendError::Other(detail),
        }
    }
}

impl SecretBackend for KeyringBackend {
    fn get(&self, key: &str) -> Result<Option<String>, BackendError> {
        match Self::entry(key)?.get_password() {
            Ok(value) => Ok(Some(value)),
            Err(keyring::Error::NoEntry) => Ok(None),
            Err(error) => Err(Self::classify(error)),
        }
    }

    fn save(&self, key: &str, value: &str) -> Result<(), BackendError> {
        Self::entry(key)?
            .set_password(value)
            .map_err(Self::classify)
    }

    fn delete(&self, key: &str) -> Result<(), BackendError> {
        match Self::entry(key)?.delete_credential() {
            Ok(()) | Err(keyring::Error::NoEntry) => Ok(()),
            Err(error) => Err(Self::classify(error)),
        }
    }
}

pub struct SecretStore {
    backend: Box<dyn SecretBackend>,
    cache: Mutex<HashMap<String, Option<String>>>,
}

impl Default for SecretStore {
    fn default() -> Self {
        Self::new(Box::new(KeyringBackend))
    }
}

impl SecretStore {
    fn new(backend: Box<dyn SecretBackend>) -> Self {
        Self {
            backend,
            cache: Mutex::new(HashMap::new()),
        }
    }

    fn validate_key(&self, key: &str) -> Result<(), String> {
        if allowed_key(key) {
            Ok(())
        } else {
            log::warn!("secret_access action=reject key=unsupported result=unsupported");
            Err("unsupported secret key".to_string())
        }
    }

    fn validate_request(request: &str) -> Result<(), String> {
        if request.is_empty()
            || request.chars().count() > 128
            || request.chars().any(|character| {
                !(character.is_ascii_lowercase()
                    || character.is_ascii_digit()
                    || matches!(character, ' ' | '-' | '_'))
            })
        {
            return Err("invalid secret request label".to_string());
        }
        Ok(())
    }

    fn read(&self, key: &str, request: &str, capability: &str) -> Result<Option<String>, String> {
        self.validate_key(key)?;
        Self::validate_request(request)?;
        let mut cache = self
            .cache
            .lock()
            .map_err(|_| "secret cache unavailable".to_string())?;
        if let Some(value) = cache.get(key) {
            let result = if value.is_some() { "found" } else { "missing" };
            log::info!(
                "secret_access action=read key={key} request={request} capability={capability} source=cache result={result}"
            );
            return Ok(value.clone());
        }

        match self.backend.get(key) {
            Ok(value) => {
                let result = if value.is_some() { "found" } else { "missing" };
                log::info!(
                    "secret_access action=read key={key} request={request} capability={capability} source=native result={result}"
                );
                cache.insert(key.to_string(), value.clone());
                Ok(value)
            }
            Err(error) => {
                log::warn!(
                    "secret_access action=read key={key} request={request} capability={capability} source=native result={} detail={}",
                    error.result(),
                    error.detail()
                );
                Err(error.public_message())
            }
        }
    }

    fn save(&self, key: &str, value: &str) -> Result<(), String> {
        self.validate_key(key)?;
        self.backend.save(key, value).map_err(|error| {
            log::warn!(
                "secret_access action=save key={key} request=settings capability=settings source=native result={} detail={}",
                error.result(),
                error.detail()
            );
            error.public_message()
        })?;
        self.cache
            .lock()
            .map_err(|_| "secret cache unavailable".to_string())?
            .insert(key.to_string(), Some(value.to_string()));
        log::info!(
            "secret_access action=save key={key} request=settings capability=settings source=native result=found"
        );
        Ok(())
    }

    fn delete(&self, key: &str) -> Result<(), String> {
        self.validate_key(key)?;
        self.backend.delete(key).map_err(|error| {
            log::warn!(
                "secret_access action=delete key={key} request=settings capability=settings source=native result={} detail={}",
                error.result(),
                error.detail()
            );
            error.public_message()
        })?;
        self.cache
            .lock()
            .map_err(|_| "secret cache unavailable".to_string())?
            .insert(key.to_string(), None);
        log::info!(
            "secret_access action=delete key={key} request=settings capability=settings source=native result=missing"
        );
        Ok(())
    }

    pub fn resolve(
        &self,
        capabilities: &[SecretCapability],
        request: &str,
    ) -> Result<HashMap<String, String>, String> {
        Self::validate_request(request)?;
        let mut env = HashMap::new();
        if capabilities.contains(&SecretCapability::Claude) {
            if let Some(value) = self.read(ANTHROPIC_API_KEY, request, "claude")? {
                env.insert("ANTHROPIC_API_KEY".to_string(), value);
            }
            if let Some(value) = self.read(CLAUDE_CODE_OAUTH_TOKEN, request, "claude")? {
                env.insert("CLAUDE_CODE_OAUTH_TOKEN".to_string(), value);
            }
        }
        if capabilities.contains(&SecretCapability::Codex) {
            if let Some(value) = self.read(OPENAI_API_KEY, request, "codex")? {
                env.insert("OPENAI_API_KEY".to_string(), value);
            }
        }
        Ok(env)
    }
}

#[tauri::command]
pub fn secret_exists(store: State<'_, SecretStore>, key: String) -> Result<bool, String> {
    Ok(store.read(&key, "settings", "settings")?.is_some())
}

#[tauri::command]
pub fn save_secret(
    store: State<'_, SecretStore>,
    key: String,
    value: String,
) -> Result<(), String> {
    store.save(&key, &value)
}

#[tauri::command]
pub fn delete_secret(store: State<'_, SecretStore>, key: String) -> Result<(), String> {
    store.delete(&key)
}

#[tauri::command]
pub fn resolve_secret_env(
    store: State<'_, SecretStore>,
    capabilities: Vec<SecretCapability>,
    request: String,
) -> Result<HashMap<String, String>, String> {
    store.resolve(&capabilities, &request)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        sync::{Arc, Barrier},
        thread,
        time::Duration,
    };

    #[derive(Clone, Default)]
    struct FakeBackend {
        values: Arc<Mutex<HashMap<String, Option<String>>>>,
        reads: Arc<Mutex<HashMap<String, usize>>>,
        fail: Arc<Mutex<Option<&'static str>>>,
        delay: Duration,
    }

    impl FakeBackend {
        fn with_values(values: &[(&str, Option<&str>)]) -> Self {
            let fake = Self::default();
            for (key, value) in values {
                fake.values.lock().unwrap().insert(
                    (*key).to_string(),
                    value.map(std::string::ToString::to_string),
                );
            }
            fake
        }

        fn reads(&self, key: &str) -> usize {
            *self.reads.lock().unwrap().get(key).unwrap_or(&0)
        }
    }

    impl SecretBackend for FakeBackend {
        fn get(&self, key: &str) -> Result<Option<String>, BackendError> {
            *self
                .reads
                .lock()
                .unwrap()
                .entry(key.to_string())
                .or_default() += 1;
            if !self.delay.is_zero() {
                thread::sleep(self.delay);
            }
            match *self.fail.lock().unwrap() {
                Some("denied") => return Err(BackendError::Denied("fake denied".into())),
                Some(_) => return Err(BackendError::Other("fake error".into())),
                None => {}
            }
            Ok(self.values.lock().unwrap().get(key).cloned().flatten())
        }

        fn save(&self, key: &str, value: &str) -> Result<(), BackendError> {
            self.values
                .lock()
                .unwrap()
                .insert(key.to_string(), Some(value.to_string()));
            Ok(())
        }

        fn delete(&self, key: &str) -> Result<(), BackendError> {
            self.values.lock().unwrap().insert(key.to_string(), None);
            Ok(())
        }
    }

    fn store(fake: &FakeBackend) -> SecretStore {
        SecretStore::new(Box::new(fake.clone()))
    }

    #[test]
    fn no_capability_performs_no_native_reads() {
        let fake = FakeBackend::default();
        assert!(store(&fake)
            .resolve(&[], "project list")
            .unwrap()
            .is_empty());
        assert_eq!(fake.reads(ANTHROPIC_API_KEY), 0);
        assert_eq!(fake.reads(CLAUDE_CODE_OAUTH_TOKEN), 0);
    }

    #[test]
    fn resolves_only_requested_capabilities_and_caches_found_and_missing() {
        let fake = FakeBackend::with_values(&[
            (ANTHROPIC_API_KEY, Some("api")),
            (CLAUDE_CODE_OAUTH_TOKEN, None),
        ]);
        let store = store(&fake);
        let first = store
            .resolve(&[SecretCapability::Claude], "husky chat")
            .unwrap();
        let second = store
            .resolve(&[SecretCapability::Claude], "shepherd lead")
            .unwrap();
        assert_eq!(
            first,
            HashMap::from([("ANTHROPIC_API_KEY".into(), "api".into())])
        );
        assert_eq!(second, first);
        assert_eq!(fake.reads(ANTHROPIC_API_KEY), 1);
        assert_eq!(fake.reads(CLAUDE_CODE_OAUTH_TOKEN), 1);
    }

    #[test]
    fn codex_key_is_scoped_cached_updated_and_deleted() {
        let fake = FakeBackend::with_values(&[(OPENAI_API_KEY, Some("old"))]);
        let store = store(&fake);
        assert!(store.resolve(&[], "project list").unwrap().is_empty());
        assert!(store
            .resolve(&[SecretCapability::Claude], "husky chat")
            .unwrap()
            .is_empty());
        assert_eq!(fake.reads(OPENAI_API_KEY), 0);
        for _ in 0..2 {
            assert_eq!(
                store
                    .resolve(&[SecretCapability::Codex], "husky chat")
                    .unwrap(),
                HashMap::from([("OPENAI_API_KEY".into(), "old".into())])
            );
        }
        assert_eq!(fake.reads(OPENAI_API_KEY), 1);
        store.save(OPENAI_API_KEY, "new").unwrap();
        assert_eq!(
            store
                .resolve(&[SecretCapability::Codex], "husky chat")
                .unwrap()["OPENAI_API_KEY"],
            "new"
        );
        store.delete(OPENAI_API_KEY).unwrap();
        assert!(store
            .resolve(&[SecretCapability::Codex], "husky chat")
            .unwrap()
            .is_empty());
    }

    #[test]
    fn codex_denied_read_is_not_cached_or_replaced() {
        let fake = FakeBackend::default();
        *fake.fail.lock().unwrap() = Some("denied");
        let store = store(&fake);
        assert!(store
            .resolve(&[SecretCapability::Codex], "husky chat")
            .is_err());
        *fake.fail.lock().unwrap() = None;
        assert!(store
            .resolve(&[SecretCapability::Codex], "husky chat")
            .unwrap()
            .is_empty());
        assert_eq!(fake.reads(OPENAI_API_KEY), 2);
    }

    #[test]
    fn concurrent_first_reads_are_single_flight() {
        let fake = FakeBackend {
            delay: Duration::from_millis(25),
            ..FakeBackend::with_values(&[(ANTHROPIC_API_KEY, Some("api"))])
        };
        let store = Arc::new(store(&fake));
        let barrier = Arc::new(Barrier::new(5));
        let threads: Vec<_> = (0..4)
            .map(|_| {
                let store = Arc::clone(&store);
                let barrier = Arc::clone(&barrier);
                thread::spawn(move || {
                    barrier.wait();
                    store.resolve(&[SecretCapability::Claude], "husky chat")
                })
            })
            .collect();
        barrier.wait();
        for thread in threads {
            assert!(thread.join().unwrap().is_ok());
        }
        assert_eq!(fake.reads(ANTHROPIC_API_KEY), 1);
        assert_eq!(fake.reads(CLAUDE_CODE_OAUTH_TOKEN), 1);
    }

    #[test]
    fn save_and_delete_replace_cached_state() {
        let fake = FakeBackend::with_values(&[(ANTHROPIC_API_KEY, Some("old"))]);
        let store = store(&fake);
        assert_eq!(
            store
                .resolve(&[SecretCapability::Claude], "husky chat")
                .unwrap()["ANTHROPIC_API_KEY"],
            "old"
        );
        store.save(ANTHROPIC_API_KEY, "new").unwrap();
        assert_eq!(
            store
                .resolve(&[SecretCapability::Claude], "husky chat")
                .unwrap()["ANTHROPIC_API_KEY"],
            "new"
        );
        store.delete(ANTHROPIC_API_KEY).unwrap();
        assert!(!store
            .resolve(&[SecretCapability::Claude], "husky chat")
            .unwrap()
            .contains_key("ANTHROPIC_API_KEY"));
        assert_eq!(fake.reads(ANTHROPIC_API_KEY), 1);
    }

    #[test]
    fn denied_and_error_are_not_cached() {
        for failure in ["denied", "error"] {
            let fake = FakeBackend::default();
            *fake.fail.lock().unwrap() = Some(failure);
            let store = store(&fake);
            assert!(store
                .resolve(&[SecretCapability::Claude], "husky chat")
                .is_err());
            assert!(store
                .resolve(&[SecretCapability::Claude], "husky chat")
                .is_err());
            assert_eq!(fake.reads(ANTHROPIC_API_KEY), 2);
        }
    }

    #[test]
    fn rejects_unknown_keys_and_unsafe_request_labels() {
        let fake = FakeBackend::default();
        let store = store(&fake);
        assert!(store.read("unknown", "settings", "settings").is_err());
        assert!(store
            .resolve(&[SecretCapability::Claude], "bad\nrequest")
            .is_err());
        assert!(store
            .resolve(&[SecretCapability::Claude], "bad capability=fake")
            .is_err());
        assert_eq!(fake.reads(ANTHROPIC_API_KEY), 0);
    }

    // Real credential-store I/O is intentionally opt-in. Normal `cargo test --lib` must never
    // display an OS authentication prompt or mutate a developer/CI credential store.
    #[test]
    #[ignore = "set DOGGIES_RUN_KEYCHAIN_TEST=1 and run this test explicitly"]
    fn real_keychain_round_trip_opt_in() {
        assert_eq!(
            std::env::var("DOGGIES_RUN_KEYCHAIN_TEST").as_deref(),
            Ok("1")
        );
        let backend = KeyringBackend;
        let key = format!("doggies-test-secret-{}", std::process::id());
        let _ = backend.delete(&key);
        assert_eq!(backend.get(&key).unwrap(), None);
        backend.save(&key, "test-value").unwrap();
        assert_eq!(backend.get(&key).unwrap(), Some("test-value".into()));
        backend.delete(&key).unwrap();
        assert_eq!(backend.get(&key).unwrap(), None);
    }
}
