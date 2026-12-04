//! `rhodopsin` as shipped by doggies: the upstream command-line interface, built from the
//! revision pinned in `Cargo.toml` (#2900). Arguments, result documents, exit codes and
//! `manifest.json` are those of the upstream binary.
fn main() -> std::process::ExitCode {
    rhodopsin::cli::run()
}
