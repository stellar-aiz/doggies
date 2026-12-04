//! macOS / Windows 以外（配布しない platform）。前提不成立として扱い、OS には触れない。
use super::{Backend, Context, Launch, NativeError, OsError, Outcome, Permission};

pub(super) const BACKEND: Backend = Backend::None;

pub(super) fn launch() -> Launch {
    Launch::Unbundled
}

pub(super) fn install(_: Launch) {}

pub(super) fn status(_: &Context) -> Result<Permission, NativeError> {
    Err(NativeError::Precondition)
}

pub(super) fn request(_: &Context) -> Result<(Permission, Option<OsError>), NativeError> {
    Err(NativeError::Precondition)
}

pub(super) fn deliver(
    _: &Context,
    _: &str,
    _: &str,
    _: Option<&str>,
) -> Result<(Outcome, Option<OsError>), NativeError> {
    Err(NativeError::Precondition)
}

pub(super) fn withdraw(_: &Context, _: &[String]) -> Result<Outcome, NativeError> {
    Err(NativeError::Precondition)
}
