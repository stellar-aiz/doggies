//! `doggies-systap` for Windows — the system-audio half of `shepherd listen`.
//!
//! Same role and same stdout contract as the macOS Swift build in
//! `swift/doggies-systap` (`[systap:ready]`, then transcript lines); only the
//! capture API differs (WASAPI loopback instead of ScreenCaptureKit).
//! `services/systap.py` reads either one without caring which platform
//! produced it.
//!
//! Flow: WASAPI loopback → mono 16 kHz → N-second chunks → RMS gate → WAV →
//! `whisper-cli.exe` → stdout.
//!
//! Unlike the macOS build, `whisper-cli` is not looked up on PATH: the caller
//! passes `--whisper-cli` because on Windows the executable comes from the
//! whisper.cpp release zip that `doggies shepherd setup` unpacks into a
//! doggies-owned directory rather than from a package manager.

// The binary only does useful work on Windows, but the argument surface, the
// transcript splitting and everything in `audio` are portable and unit-tested
// on any host, so the crate stays buildable (and testable) off-Windows.
#![cfg_attr(not(windows), allow(dead_code))]

mod audio;
#[cfg(windows)]
mod capture;
// Which device the saving capture follows, and its log lines (#3509). Portable
// like `timeline`; only `capture` (Windows) uses it.
mod follow;
// Portable on purpose (no WASAPI) so it is unit-tested on any host; only
// `capture` (Windows) uses it.
mod timeline;
// The lines that say why a recording was silent (#345): packet kinds, apps'
// sessions, default devices. Portable like `timeline`; `capture` and
// `endpoints` (Windows) use it.
#[cfg(windows)]
mod endpoints;
mod inspect;
// Writes PCM1 on a thread of its own so the capture thread never waits for the
// reader (#2493). Portable like `timeline`; only `capture` (Windows) uses it.
mod pcm_out;

use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::Duration;

const READY_SIGNAL: &str = "[systap:ready]";
const TEMP_PREFIX: &str = "doggies_systap_";
/// Leftover chunk WAVs older than this are swept at startup. Well above the
/// lifetime of a live chunk file (seconds), so a second concurrent session's
/// in-flight WAV is never mistaken for residue.
const TEMP_RESIDUE_MAX_AGE: Duration = Duration::from_secs(600);
/// Chunks quieter than this are not worth a whisper invocation. Same threshold
/// as the macOS build.
const SILENCE_RMS: f32 = 0.001;
/// Most audio a single chunk may carry, however far behind transcription is.
///
/// whisper's runtime grows with the length of its input, so without a cap a
/// model slower than real time feeds itself: a late chunk is longer, a longer
/// chunk takes longer still, and both latency and memory run away over the
/// course of a meeting. Discarding the oldest audio keeps what is being said
/// *now*, which is what live advice needs, and bounds the loop.
const MAX_CHUNK_SECONDS: usize = 30;
/// Shortest chunk worth transcribing. Below this a chunk can never clear the
/// half-second floor the main loop applies, so it would be dropped in silence.
const MIN_CHUNK_SECONDS: f64 = 0.5;

struct Config {
    model_path: String,
    whisper_cli: PathBuf,
    language: String,
    chunk_seconds: f64,
    threads: u32,
}

fn usage() {
    eprintln!(
        "Usage: doggies-systap [options]
Options:
  --stt-backend <name>    STT backend: whisper (default: whisper)
                          'native' is macOS-only; Windows support is tracked separately.
  --source <name>         Audio source: system (default: system)
                          system: WASAPI loopback of the default playback device.
  --device-id <id>        PCM 保存時に再生先を固定（省略時は自動追従）
  --model <path>          Path to whisper GGML model (required)
  --whisper-cli <path>    Path to whisper-cli.exe (required)
  --language <code>       Language code (default: ja)
  --chunk-seconds <N>     Whisper chunk interval (default: 5)
  --threads <N>           Whisper threads (default: 4)
"
    );
}

/// Parse argv. `Err(())` means the process should exit non-zero; the reason has
/// already been written to stderr.
fn parse_args(args: &[String]) -> Result<Config, ()> {
    let mut model_path = String::new();
    let mut whisper_cli = String::new();
    let mut language = "ja".to_string();
    let mut chunk_seconds = 5.0f64;
    let mut threads = 4u32;

    let mut i = 0;
    while i < args.len() {
        let flag = args[i].as_str();
        if flag == "--help" || flag == "-h" {
            usage();
            return Err(());
        }
        let value = match args.get(i + 1) {
            Some(v) => v.clone(),
            None => {
                eprintln!("[systap] error: {flag} requires a value");
                return Err(());
            }
        };
        match flag {
            "--model" => model_path = value,
            "--whisper-cli" => whisper_cli = value,
            "--language" => language = value,
            "--chunk-seconds" => chunk_seconds = value.parse().unwrap_or(chunk_seconds),
            "--threads" => threads = value.parse().unwrap_or(threads),
            // Accepted for parity with the macOS build so the Python caller can
            // pass one argument list, but only the values this build implements
            // are allowed through — a silent fallback would transcribe with a
            // backend the user did not ask for.
            "--stt-backend" | "--source" => {
                let expected = if flag == "--stt-backend" {
                    "whisper"
                } else {
                    "system"
                };
                if value != expected {
                    eprintln!(
                        "[systap] error: {flag} {value} is not supported on Windows (expected: {expected})"
                    );
                    return Err(());
                }
            }
            _ => {
                eprintln!("[systap] error: unknown argument: {flag}");
                return Err(());
            }
        }
        i += 2;
    }

    if model_path.is_empty() {
        eprintln!("[systap] error: --model is required");
        usage();
        return Err(());
    }
    if whisper_cli.is_empty() {
        eprintln!("[systap] error: --whisper-cli is required");
        usage();
        return Err(());
    }
    // `parse::<f64>` happily accepts -1, nan, inf and 1e30, and every one of
    // those panics later in `Duration::from_secs_f64` / `Instant + Duration` —
    // after the ready signal is already on stdout, which leaves the caller
    // believing system audio is live. Below MIN_CHUNK_SECONDS is just as bad but
    // silent: the chunk never reaches `min_samples`, so nothing is ever
    // transcribed. Reject here, while a non-zero exit still means something.
    if !(MIN_CHUNK_SECONDS..=MAX_CHUNK_SECONDS as f64).contains(&chunk_seconds) {
        eprintln!(
            "[systap] error: --chunk-seconds must be between {MIN_CHUNK_SECONDS} and {MAX_CHUNK_SECONDS} (got {chunk_seconds})"
        );
        return Err(());
    }
    Ok(Config {
        model_path,
        whisper_cli: PathBuf::from(whisper_cli),
        language,
        chunk_seconds,
        threads,
    })
}

/// Split whisper-cli's output into the transcript lines to emit, one per line
/// of whisper output.
///
/// Bracketed-only lines (`[BLANK_AUDIO]`, `(music)`) are whisper's own
/// structural markers and are dropped here. Language-specific filler filtering
/// is left to `services/whisper.py`, which owns that vocabulary for both
/// platforms — but it only works if each whisper line reaches it separately.
/// Joining first would hand Python one line and let its substring-based
/// `is_noise` discard a whole chunk because one of the lines in it was noise,
/// taking real speech with it. macOS filters per line before joining, so
/// emitting per line is also what keeps the two platforms equivalent.
fn transcript_lines(stdout: &str) -> Vec<&str> {
    stdout
        .lines()
        .map(str::trim)
        .filter(|l| !l.is_empty())
        .filter(|l| {
            !((l.starts_with('[') && l.ends_with(']')) || (l.starts_with('(') && l.ends_with(')')))
        })
        .collect()
}

fn transcribe(config: &Config, wav_path: &Path) -> Vec<String> {
    let Ok(output) = Command::new(&config.whisper_cli)
        .args([
            "--model",
            &config.model_path,
            "--language",
            &config.language,
            "--threads",
            &config.threads.to_string(),
            "--no-timestamps",
        ])
        .arg(wav_path)
        .output()
        .map_err(|e| eprintln!("[systap] whisper-cli failed to start: {e}"))
    else {
        return Vec::new();
    };
    if !output.status.success() {
        eprintln!("[systap] whisper-cli exited with {}", output.status);
        return Vec::new();
    }
    transcript_lines(&String::from_utf8_lossy(&output.stdout))
        .into_iter()
        .map(str::to_owned)
        .collect()
}

/// Remove chunk WAVs left behind by a previous run that was hard-killed.
///
/// The process is expected to be terminated abruptly (Windows has no SIGTERM
/// equivalent, so `services/systap.py` ends up calling TerminateProcess), which
/// means the final in-flight chunk can only be cleaned up on the next start.
fn sweep_temp_residue() {
    let Ok(entries) = std::fs::read_dir(std::env::temp_dir()) else {
        return;
    };
    for entry in entries.flatten() {
        let name = entry.file_name();
        let Some(name) = name.to_str() else { continue };
        if !name.starts_with(TEMP_PREFIX) || !name.ends_with(".wav") {
            continue;
        }
        let old_enough = entry
            .metadata()
            .and_then(|m| m.modified())
            .map(|t| t.elapsed().unwrap_or_default() > TEMP_RESIDUE_MAX_AGE)
            .unwrap_or(false);
        if old_enough {
            let _ = std::fs::remove_file(entry.path());
        }
    }
}

/// PCM の引数は決まった順序で受け取る。固定先の指定漏れを自動追従にしない。
fn pcm_device(args: &[String]) -> Result<Option<&str>, ()> {
    match args {
        [] => Ok(None),
        [flag, id]
            if flag == "--device-id"
                && !id.trim().is_empty()
                && !id.starts_with('-')
                && !id.contains(':')
                && !id.chars().any(char::is_control) =>
        {
            Ok(Some(id))
        }
        _ => Err(()),
    }
}

#[cfg(windows)]
fn main() {
    use std::io::Write;
    use std::sync::mpsc::sync_channel;
    use std::sync::{Arc, Mutex};
    use std::time::Instant;

    let args: Vec<String> = std::env::args().skip(1).collect();
    if args == ["--list-devices"] {
        if let Err(reason) = endpoints::list_playback_devices() {
            eprintln!("[systap] error: {reason}");
            std::process::exit(4);
        }
        return;
    }
    if args
        .get(..4)
        .is_some_and(|a| a == ["--stt-backend", "pcm", "--source", "system"])
    {
        let Ok(device) = pcm_device(&args[4..]) else {
            usage();
            std::process::exit(2);
        };
        run_pcm(device.map(str::to_owned));
        return;
    }
    let config = match parse_args(&args) {
        Ok(c) => c,
        Err(()) => std::process::exit(1),
    };

    if !config.whisper_cli.is_file() {
        eprintln!(
            "[systap] error: whisper-cli not found: {}",
            config.whisper_cli.display()
        );
        std::process::exit(3);
    }

    let sink: Arc<Mutex<Vec<f32>>> = Arc::new(Mutex::new(Vec::new()));
    let (ready_tx, ready_rx) = sync_channel(1);
    let capture_sink = Arc::clone(&sink);
    let capture_thread = std::thread::spawn(move || capture::capture_loop(capture_sink, ready_tx));

    // Runs while the capture thread does COM init and device setup, so it costs
    // nothing against the latency of the ready signal the caller waits on.
    sweep_temp_residue();

    let sample_rate = match ready_rx.recv() {
        Ok(Ok(rate)) => rate,
        Ok(Err(e)) => {
            eprintln!("[systap] error: {e}");
            std::process::exit(4);
        }
        Err(_) => {
            eprintln!("[systap] error: capture thread died during setup");
            std::process::exit(4);
        }
    };

    println!("{READY_SIGNAL}");
    let _ = std::io::stdout().flush();

    let chunk = Duration::from_secs_f64(config.chunk_seconds);
    let min_samples = (sample_rate as f64 * 0.5) as usize;
    let max_samples = sample_rate as usize * MAX_CHUNK_SECONDS;
    let mut wav_seq: u64 = 0;
    let mut behind = false;
    // Set *after* each take, so the period is `chunk` end-to-end rather than
    // `chunk + whisper runtime`. Getting this wrong makes every chunk carry the
    // previous transcription's runtime as extra audio, which lengthens the next
    // transcription — the runaway the max_samples clamp below then has to absorb.
    let mut deadline = Instant::now() + chunk;
    loop {
        std::thread::sleep(deadline.saturating_duration_since(Instant::now()));

        // A panic in the capture thread (wasapi unwraps its ReleaseBuffer) leaves
        // the sink silently empty forever without poisoning the mutex, so the
        // liveness check has to be explicit. Exiting lets the caller see EOF
        // instead of a live process that never emits another line.
        if capture_thread.is_finished() {
            eprintln!("[systap] error: audio capture stopped; no further system audio");
            std::process::exit(4);
        }

        let mut samples = match sink.lock() {
            // Hand the capture thread a buffer that is already sized for the
            // next chunk; `take` would leave it empty and make the audio thread
            // regrow it by repeated reallocation while holding this lock.
            Ok(mut buf) => {
                let reuse = Vec::with_capacity(buf.len());
                std::mem::replace(&mut *buf, reuse)
            }
            Err(_) => {
                eprintln!("[systap] error: capture buffer poisoned");
                std::process::exit(4);
            }
        };
        deadline = Instant::now() + chunk;
        if samples.len() > max_samples {
            samples.drain(..samples.len() - max_samples);
            if !behind {
                eprintln!(
                    "[systap] transcription is slower than real time; dropping audio older than {MAX_CHUNK_SECONDS}s"
                );
                behind = true;
            }
        } else {
            behind = false;
        }
        if samples.len() < min_samples || audio::rms(&samples) <= SILENCE_RMS {
            continue;
        }

        wav_seq += 1;
        let wav_path =
            std::env::temp_dir().join(format!("{TEMP_PREFIX}{}_{wav_seq}.wav", std::process::id()));
        let resampled = audio::resample_to_16k(&samples, sample_rate);
        if let Err(e) = audio::write_wav_16k_mono(&wav_path, &resampled) {
            eprintln!("[systap] could not write chunk WAV: {e}");
            continue;
        }
        for line in transcribe(&config, &wav_path) {
            println!("{line}");
        }
        let _ = std::io::stdout().flush();
        let _ = std::fs::remove_file(&wav_path);
    }
}

#[cfg(not(windows))]
fn main() {
    eprintln!(
        "[systap] error: this build captures system audio via WASAPI and only runs on Windows."
    );
    eprintln!("[systap] on macOS use the Swift build in swift/doggies-systap (make systap).");
    std::process::exit(1);
}

#[cfg(test)]
mod tests {
    use super::*;

    fn args(items: &[&str]) -> Vec<String> {
        items.iter().map(|s| s.to_string()).collect()
    }

    #[test]
    fn pcm_requires_an_explicit_valid_fixed_device_or_no_option() {
        assert_eq!(pcm_device(&[]), Ok(None));
        assert_eq!(pcm_device(&args(&["--device-id", "X"])), Ok(Some("X")));
        for id in ["", " ", "bad\nline", "--help", "https://invalid.test"] {
            assert!(pcm_device(&args(&["--device-id", id])).is_err());
        }
        assert!(pcm_device(&args(&["--device-id"])).is_err());
        assert!(pcm_device(&args(&["--other", "X"])).is_err());
    }

    fn minimal() -> Vec<String> {
        args(&["--model", "m.bin", "--whisper-cli", "w.exe"])
    }

    #[test]
    fn defaults_match_the_macos_build() {
        let c = parse_args(&minimal()).unwrap();
        assert_eq!(c.language, "ja");
        assert_eq!(c.chunk_seconds, 5.0);
        assert_eq!(c.threads, 4);
    }

    #[test]
    fn accepts_the_full_python_argument_list() {
        let mut a = minimal();
        a.extend(args(&[
            "--stt-backend",
            "whisper",
            "--source",
            "system",
            "--language",
            "en",
            "--chunk-seconds",
            "3",
            "--threads",
            "8",
        ]));
        let c = parse_args(&a).unwrap();
        assert_eq!(c.language, "en");
        assert_eq!(c.chunk_seconds, 3.0);
        assert_eq!(c.threads, 8);
    }

    #[test]
    fn rejects_native_stt_backend() {
        let mut a = minimal();
        a.extend(args(&["--stt-backend", "native"]));
        assert!(parse_args(&a).is_err());
    }

    #[test]
    fn rejects_mic_source() {
        let mut a = minimal();
        a.extend(args(&["--source", "mic"]));
        assert!(parse_args(&a).is_err());
    }

    #[test]
    fn rejects_unknown_argument() {
        let mut a = minimal();
        a.extend(args(&["--exclude-current-process", "true"]));
        assert!(parse_args(&a).is_err());
    }

    #[test]
    fn requires_model_and_whisper_cli() {
        assert!(parse_args(&args(&["--whisper-cli", "w.exe"])).is_err());
        assert!(parse_args(&args(&["--model", "m.bin"])).is_err());
    }

    #[test]
    fn emits_one_line_per_whisper_line() {
        // Joining these would hand services/whisper.py a single line, where its
        // substring-based is_noise cannot separate them (#1549 C8).
        assert_eq!(
            transcript_lines("  こんにちは \n 会議を始めます \n"),
            vec!["こんにちは", "会議を始めます"]
        );
    }

    #[test]
    fn keeps_real_speech_that_shares_a_chunk_with_noise() {
        // macOS drops the noise line and keeps the rest; emitting per line is
        // what lets Python reach the same outcome (#1549 C8).
        assert_eq!(
            transcript_lines("ご視聴ありがとうございました\n来週の見積もりを出します\n"),
            vec!["ご視聴ありがとうございました", "来週の見積もりを出します"]
        );
    }

    #[test]
    fn drops_structural_markers() {
        assert!(transcript_lines("[BLANK_AUDIO]\n").is_empty());
        assert_eq!(
            transcript_lines("[BLANK_AUDIO]\n本題に入ります\n(music)\n"),
            vec!["本題に入ります"]
        );
    }

    #[test]
    fn empty_output_yields_no_line() {
        assert!(transcript_lines("\n  \n").is_empty());
    }

    #[test]
    fn rejects_chunk_seconds_that_would_panic_later() {
        // Duration::from_secs_f64 panics on these; parse::<f64> accepts them all,
        // and the panic would land after [systap:ready] was printed (#1549 C3).
        for bad in ["-1", "nan", "inf", "1e30"] {
            let mut a = minimal();
            a.extend(args(&["--chunk-seconds", bad]));
            assert!(
                parse_args(&a).is_err(),
                "should reject --chunk-seconds {bad}"
            );
        }
    }

    #[test]
    fn rejects_chunk_seconds_below_the_transcribable_floor() {
        // 0.1s can never reach min_samples, so it would transcribe nothing in
        // silence rather than failing (#1549 C3).
        let mut a = minimal();
        a.extend(args(&["--chunk-seconds", "0.1"]));
        assert!(parse_args(&a).is_err());
    }

    #[test]
    fn rejects_chunk_seconds_above_the_backlog_cap() {
        // Above the cap every chunk is clamped, so half of each one is silently
        // discarded and the "slower than real time" diagnostic is a lie (#1549 C2).
        let mut a = minimal();
        a.extend(args(&["--chunk-seconds", "60"]));
        assert!(parse_args(&a).is_err());
    }

    #[test]
    fn accepts_the_boundaries() {
        for good in ["0.5", "30"] {
            let mut a = minimal();
            a.extend(args(&["--chunk-seconds", good]));
            assert!(
                parse_args(&a).is_ok(),
                "should accept --chunk-seconds {good}"
            );
        }
    }
}

#[cfg(windows)]
fn run_pcm(device: Option<String>) {
    use std::io::Read;
    use std::sync::atomic::{AtomicBool, Ordering};
    use std::sync::{mpsc::sync_channel, Arc};
    let stop = Arc::new(AtomicBool::new(false));
    let input_stop = Arc::clone(&stop);
    std::thread::spawn(move || {
        let mut input = Vec::new();
        let _ = std::io::stdin().read_to_end(&mut input);
        input_stop.store(true, Ordering::Release);
    });
    let (ready_tx, ready_rx) = sync_channel(1);
    let capture =
        std::thread::spawn(move || capture::capture_pcm(ready_tx, stop, device.as_deref()));
    match ready_rx.recv() {
        Ok(Ok(_)) => eprintln!("{READY_SIGNAL}"),
        result => {
            eprintln!("[systap] error: capture setup failed: {result:?}");
            std::process::exit(4);
        }
    }
    if !matches!(capture.join(), Ok(Ok(()))) {
        std::process::exit(4);
    }
}
