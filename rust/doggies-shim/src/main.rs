//! `doggies-shim` — a launcher that runs the command written next to it.
//!
//! On Windows, a Python `subprocess.run(["rhodopsin", ...])` without a shell goes
//! straight to `CreateProcess`, which only appends `.exe` to a bare name: a
//! `.cmd` / `.bat` shim is never found (#2119). doggies therefore copies this
//! executable into its shim directory under the tool's name (`rhodopsin.exe`) and
//! writes the command to run into a sibling file (`rhodopsin.target`, one argv
//! element per line, UTF-8). The launcher appends its own arguments, inherits
//! stdio and returns the child's exit code.
//!
//! It knows nothing about the tool: the name and the sibling file decide the
//! role. `services/husky_office.ensure_office_shims` writes both.

use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, ExitCode};

/// Exit code when the launcher itself cannot do its job (no target file, empty
/// target, spawn failure). Matches what Poppler returns for usage errors, so a
/// broken shim never looks like a successful conversion.
const LAUNCHER_FAILURE: u8 = 99;

const TARGET_SUFFIX: &str = "target";

/// The sibling file that holds the command: `<dir>/<stem>.target`.
fn target_path(exe: &Path) -> PathBuf {
    exe.with_extension(TARGET_SUFFIX)
}

/// Parse the target file: one argv element per line, blank lines ignored,
/// a trailing `\r` (CRLF) stripped.
fn parse_target(text: &str) -> Vec<String> {
    text.lines()
        .map(|line| line.strip_suffix('\r').unwrap_or(line))
        .filter(|line| !line.is_empty())
        .map(str::to_owned)
        .collect()
}

fn run() -> Result<u8, String> {
    let exe = env::current_exe().map_err(|e| format!("cannot locate itself: {e}"))?;
    let target = target_path(&exe);
    let text = fs::read_to_string(&target)
        .map_err(|e| format!("cannot read {}: {e}", target.display()))?;
    let command = parse_target(&text);
    let (program, prefix) = command
        .split_first()
        .ok_or_else(|| format!("{} is empty", target.display()))?;
    let status = Command::new(program)
        .args(prefix)
        .args(env::args_os().skip(1))
        .status()
        .map_err(|e| format!("cannot start {program}: {e}"))?;
    // A child killed without an exit code (no such thing on Windows, but keep
    // the launcher honest elsewhere) is reported as a failure, never as 0.
    Ok(status.code().map_or(LAUNCHER_FAILURE, |code| {
        u8::try_from(code).unwrap_or(LAUNCHER_FAILURE)
    }))
}

fn main() -> ExitCode {
    match run() {
        Ok(code) => ExitCode::from(code),
        Err(message) => {
            eprintln!("doggies-shim: {message}");
            ExitCode::from(LAUNCHER_FAILURE)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn target_sits_next_to_the_exe_with_the_same_stem() {
        let exe = Path::new(r"C:\Users\u\.doggies\office\shims\pdftoppm.exe");
        assert_eq!(
            target_path(exe),
            Path::new(r"C:\Users\u\.doggies\office\shims\pdftoppm.target")
        );
        assert_eq!(
            target_path(Path::new("/x/shims/pdftoppm")),
            Path::new("/x/shims/pdftoppm.target")
        );
    }

    #[test]
    fn target_lines_are_argv_elements_and_crlf_is_tolerated() {
        let text = "C:\\Program Files\\doggies\\doggies.exe\r\ntool\r\nexec\r\n--python\r\n-m\r\ndoggies.services.husky_pdftoppm\r\n";
        assert_eq!(
            parse_target(text),
            vec![
                r"C:\Program Files\doggies\doggies.exe",
                "tool",
                "exec",
                "--python",
                "-m",
                "doggies.services.husky_pdftoppm",
            ]
        );
    }

    #[test]
    fn empty_target_has_no_program() {
        assert!(parse_target("\n\n").is_empty());
    }
}
