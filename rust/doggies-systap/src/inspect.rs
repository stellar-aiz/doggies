//! What the RunLog needs to tell, from the log alone, why a recording was
//! silent (#345): what the packets held, which apps played to which device and
//! whether any sound came out, and Windows' default devices with their mute and
//! volume.
//!
//! Portable on purpose (no WASAPI), like `timeline`, so the lines and the
//! change filter are unit-tested on any host; only `capture` and `endpoints`
//! (Windows) use them.

use std::collections::BTreeMap;

use crate::audio::Encoding;

/// The level from which a session counts as playing sound: the same threshold
/// as the Python side's `input_state_of` (`domain/shepherd/events.py`).
pub const AUDIBLE_PEAK: f32 = 0.002;

/// 一覧用の TSV。機器のピークは録音結果とは別で、測れなければ空欄。
pub fn playback_row(id: &str, name: &str, default: bool, peak: Option<f32>) -> Option<String> {
    // ID は固定選択時にそのまま渡す。書き換えが必要なものは候補にしない。
    if id.is_empty() || id.chars().any(char::is_control) {
        return None;
    }
    let name = name.replace(char::is_control, " ");
    let peak = peak
        .filter(|v| (0.0..=1.0).contains(v))
        .map(|v| v.to_string())
        .unwrap_or_default();
    Some(format!("{id}\t{name}\t{}\t{peak}", u8::from(default)))
}

/// Packets read from WASAPI, sorted by what they held, before any downmix
/// (#345). `AUDCLNT_BUFFERFLAGS_SILENT` packets are counted apart: their bytes
/// are not guaranteed to be zero, so they are neither "zero" nor "nonzero".
#[derive(Debug, Default, Clone, Copy, PartialEq, Eq)]
pub struct PacketKinds {
    pub silent_flag: u64,
    pub zero: u64,
    pub nonzero: u64,
}

impl PacketKinds {
    pub fn record(&mut self, silent_flag: bool, raw: &[u8], encoding: Encoding) {
        if silent_flag {
            self.silent_flag += 1;
        } else if all_zero(raw, encoding) {
            self.zero += 1;
        } else {
            self.nonzero += 1;
        }
    }

    pub fn line(&self) -> String {
        format!(
            "[systap:stats] packets silent_flag={} zero={} nonzero={}",
            self.silent_flag, self.zero, self.nonzero
        )
    }
}

/// Every sample is 0 (`-0.0` included). A trailing partial sample is ignored.
fn all_zero(raw: &[u8], encoding: Encoding) -> bool {
    match encoding {
        Encoding::F32 => raw
            .as_chunks::<4>()
            .0
            .iter()
            .all(|s| f32::from_le_bytes(*s) == 0.0),
        Encoding::I16 => raw
            .as_chunks::<2>()
            .0
            .iter()
            .all(|s| i16::from_le_bytes(*s) == 0),
    }
}

/// One of Windows' default endpoints and its mute and volume. Each value is
/// `Err` with the reason when it could not be read.
#[derive(Debug, Clone, PartialEq)]
pub struct Endpoint {
    /// `render` (playback) or `capture` (recording).
    pub flow: &'static str,
    /// `Console` or `Communications`.
    pub role: &'static str,
    pub id: Result<String, String>,
    pub name: Result<String, String>,
    pub muted: Result<bool, String>,
    pub volume: Result<f32, String>,
}

/// An app's audio session on a playback device. `peak` is the highest meter
/// reading seen over the interval the snapshot sums up.
#[derive(Debug, Clone, PartialEq)]
pub struct Session {
    pub process: Result<String, String>,
    pub pid: u32,
    /// `active`, `inactive` or `expired`.
    pub state: &'static str,
    pub device: String,
    pub muted: Result<bool, String>,
    pub volume: Result<f32, String>,
    pub peak: Result<f32, String>,
}

impl Session {
    pub fn audible(&self) -> bool {
        matches!(self.peak, Ok(peak) if peak >= AUDIBLE_PEAK)
    }
}

/// What one look at the devices and sessions found. `errors` are the queries
/// that failed (an enumeration that failed leaves its part empty).
#[derive(Debug, Clone, Default, PartialEq)]
pub struct Snapshot {
    pub defaults: Vec<Endpoint>,
    pub sessions: Vec<Session>,
    pub errors: Vec<String>,
}

impl Snapshot {
    /// The log lines, a header first so the RunLog can tell one snapshot from
    /// the next.
    pub fn lines(&self, at_unix: f64) -> Vec<String> {
        let mut lines = vec![format!(
            "[systap:sessions] at_unix={at_unix:.3} defaults={} sessions={} audible={} errors={}",
            self.defaults.len(),
            self.sessions.len(),
            self.sessions.iter().filter(|s| s.audible()).count(),
            self.errors.len()
        )];
        lines.extend(self.defaults.iter().map(endpoint_line));
        lines.extend(self.sessions.iter().map(session_line));
        lines.extend(
            self.errors
                .iter()
                .map(|e| format!("[systap:sessions] error={e:?}")),
        );
        lines
    }

    /// What has to change for the snapshot to be logged again: everything
    /// but the meter readings, of which only "audible or not" counts, and the
    /// volumes, to two decimals.
    fn key(&self) -> String {
        let mut parts: Vec<String> = self
            .defaults
            .iter()
            .map(|e| {
                format!(
                    "{}|{}|{:?}|{:?}|{:?}|{}",
                    e.flow,
                    e.role,
                    e.id,
                    e.name,
                    e.muted,
                    rounded(&e.volume)
                )
            })
            .collect();
        let mut sessions: Vec<String> = self
            .sessions
            .iter()
            .map(|s| {
                format!(
                    "{:?}|{}|{}|{}|{:?}|{}|{}",
                    s.process,
                    s.pid,
                    s.state,
                    s.device,
                    s.muted,
                    rounded(&s.volume),
                    s.audible()
                )
            })
            .collect();
        sessions.sort();
        parts.extend(sessions);
        parts.extend(self.errors.iter().cloned());
        parts.join("\n")
    }
}

fn rounded(value: &Result<f32, String>) -> String {
    match value {
        Ok(v) => format!("{v:.2}"),
        Err(e) => format!("error:{e}"),
    }
}

/// `[systap:device] default …` for one default endpoint. The playback lines
/// keep the shape `default role=… id=…` they had before #345, with the name,
/// mute and volume after it; recording lines are `default_input`.
pub fn endpoint_line(e: &Endpoint) -> String {
    let kind = if e.flow == "capture" {
        "default_input"
    } else {
        "default"
    };
    format!(
        "[systap:device] {kind} role={} {} {} {} {}",
        e.role,
        field("id", &e.id),
        field("name", &e.name),
        bool_field("muted", &e.muted),
        volume_field("volume", &e.volume),
    )
}

fn session_line(s: &Session) -> String {
    format!(
        "[systap:sessions] session {} pid={} state={} device={:?} {} {} {} audible={}",
        field("process", &s.process),
        s.pid,
        s.state,
        s.device,
        bool_field("muted", &s.muted),
        volume_field("volume", &s.volume),
        volume_field("peak", &s.peak),
        s.audible()
    )
}

fn field(name: &str, value: &Result<String, String>) -> String {
    match value {
        Ok(value) => format!("{name}={value:?}"),
        Err(error) => format!("{name}_error={error:?}"),
    }
}

fn bool_field(name: &str, value: &Result<bool, String>) -> String {
    match value {
        Ok(value) => format!("{name}={value}"),
        Err(error) => format!("{name}_error={error:?}"),
    }
}

fn volume_field(name: &str, value: &Result<f32, String>) -> String {
    match value {
        Ok(value) => format!("{name}={value:.3}"),
        Err(error) => format!("{name}_error={error:?}"),
    }
}

/// Lets a snapshot through when it differs from the last one let through
/// (the first always does).
#[derive(Default)]
pub struct ChangeFilter {
    last: Option<String>,
}

impl ChangeFilter {
    pub fn changed(&mut self, snapshot: &Snapshot) -> bool {
        let key = snapshot.key();
        if self.last.as_ref() == Some(&key) {
            return false;
        }
        self.last = Some(key);
        true
    }
}

/// The highest meter reading per session over an interval, polled once a
/// second so a short burst of sound between snapshots still counts.
#[derive(Default)]
pub struct PeakWindow {
    peaks: BTreeMap<(String, u32), f32>,
}

impl PeakWindow {
    pub fn observe(&mut self, device: &str, pid: u32, peak: f32) {
        let entry = self.peaks.entry((device.to_string(), pid)).or_insert(0.0);
        *entry = entry.max(peak);
    }

    /// The highest reading for this session since the last `clear`, if any.
    pub fn peak(&self, device: &str, pid: u32) -> Option<f32> {
        self.peaks.get(&(device.to_string(), pid)).copied()
    }

    pub fn clear(&mut self) {
        self.peaks.clear();
    }

    /// Every session's highest reading since the last `clear`, as `(device,
    /// pid, peak)`.
    pub fn readings(&self) -> impl Iterator<Item = (&str, u32, f32)> {
        self.peaks
            .iter()
            .map(|((device, pid), peak)| (device.as_str(), *pid, *peak))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn device_rows_keep_ids_and_distinguish_zero_from_unmeasured() {
        assert_eq!(
            playback_row("A", "機器\t名\n", true, Some(0.0)).unwrap(),
            "A\t機器 名 \t1\t0"
        );
        assert_eq!(
            playback_row("B", "同名", false, None).unwrap(),
            "B\t同名\t0\t"
        );
        assert_eq!(
            playback_row("C", "同名", false, Some(0.5)).unwrap(),
            "C\t同名\t0\t0.5"
        );
        assert!(playback_row("X\tY", "機器", false, None).is_none());
    }

    fn f32_bytes(samples: &[f32]) -> Vec<u8> {
        samples.iter().flat_map(|s| s.to_le_bytes()).collect()
    }

    #[test]
    fn packets_are_sorted_into_silent_flag_zero_and_nonzero() {
        let mut kinds = PacketKinds::default();
        kinds.record(true, &f32_bytes(&[0.5, 0.5]), Encoding::F32); // flag wins over stale bytes
        kinds.record(false, &f32_bytes(&[0.0, -0.0, 0.0]), Encoding::F32);
        kinds.record(false, &f32_bytes(&[0.0, 0.001]), Encoding::F32);
        kinds.record(false, &[0, 0, 0, 0], Encoding::I16);
        kinds.record(false, &[0, 0, 1, 0], Encoding::I16);
        assert_eq!(
            kinds,
            PacketKinds {
                silent_flag: 1,
                zero: 2,
                nonzero: 2
            }
        );
        assert_eq!(
            kinds.line(),
            "[systap:stats] packets silent_flag=1 zero=2 nonzero=2"
        );
    }

    fn endpoint(flow: &'static str, role: &'static str, name: &str) -> Endpoint {
        Endpoint {
            flow,
            role,
            id: Ok(format!("{{{flow}-{role}}}")),
            name: Ok(name.to_string()),
            muted: Ok(false),
            volume: Ok(0.5),
        }
    }

    fn teams(peak: f32) -> Session {
        Session {
            process: Ok("ms-teams.exe".into()),
            pid: 4242,
            state: "active",
            device: "Headset (Jabra)".into(),
            muted: Ok(false),
            volume: Ok(1.0),
            peak: Ok(peak),
        }
    }

    fn snapshot(peak: f32) -> Snapshot {
        Snapshot {
            defaults: vec![
                endpoint("render", "Communications", "Headset (Jabra)"),
                endpoint("capture", "Communications", "Microphone (Jabra)"),
            ],
            sessions: vec![teams(peak)],
            errors: vec![],
        }
    }

    #[test]
    fn snapshot_lines_name_devices_apps_and_whether_sound_came_out() {
        assert_eq!(
            snapshot(0.2).lines(100.0),
            vec![
                "[systap:sessions] at_unix=100.000 defaults=2 sessions=1 audible=1 errors=0",
                "[systap:device] default role=Communications id=\"{render-Communications}\" \
                 name=\"Headset (Jabra)\" muted=false volume=0.500",
                "[systap:device] default_input role=Communications id=\"{capture-Communications}\" \
                 name=\"Microphone (Jabra)\" muted=false volume=0.500",
                "[systap:sessions] session process=\"ms-teams.exe\" pid=4242 state=active \
                 device=\"Headset (Jabra)\" muted=false volume=1.000 peak=0.200 audible=true",
            ]
        );
    }

    #[test]
    fn values_that_could_not_be_read_say_why() {
        let snapshot = Snapshot {
            defaults: vec![Endpoint {
                flow: "capture",
                role: "Console",
                id: Err("no default".into()),
                name: Err("no default".into()),
                muted: Err("E_NOTFOUND".into()),
                volume: Err("E_NOTFOUND".into()),
            }],
            sessions: vec![Session {
                process: Err("access denied".into()),
                pid: 0,
                state: "inactive",
                device: "Speakers".into(),
                muted: Ok(true),
                volume: Ok(0.0),
                peak: Err("no meter".into()),
            }],
            errors: vec!["session enumeration failed on \"Speakers\": E_FAIL".into()],
        };
        assert_eq!(
            snapshot.lines(1.0),
            vec![
                "[systap:sessions] at_unix=1.000 defaults=1 sessions=1 audible=0 errors=1",
                "[systap:device] default_input role=Console id_error=\"no default\" \
                 name_error=\"no default\" muted_error=\"E_NOTFOUND\" volume_error=\"E_NOTFOUND\"",
                "[systap:sessions] session process_error=\"access denied\" pid=0 state=inactive \
                 device=\"Speakers\" muted=true volume=0.000 peak_error=\"no meter\" audible=false",
                "[systap:sessions] error=\"session enumeration failed on \\\"Speakers\\\": E_FAIL\"",
            ]
        );
    }

    #[test]
    fn a_snapshot_is_logged_again_only_when_something_but_the_meter_level_changes() {
        let mut filter = ChangeFilter::default();
        assert!(filter.changed(&snapshot(0.2)), "the first is always logged");
        assert!(!filter.changed(&snapshot(0.5)), "still audible: same");
        assert!(filter.changed(&snapshot(0.0)), "went quiet");
        let mut muted = snapshot(0.0);
        muted.defaults[1].muted = Ok(true);
        assert!(filter.changed(&muted), "the microphone was muted");
        let mut moved = muted.clone();
        moved.defaults[0].name = Ok("Speakers (Realtek)".into());
        assert!(
            filter.changed(&moved),
            "the default playback device changed"
        );
        let mut failed = moved.clone();
        failed.errors.push("boom".into());
        assert!(filter.changed(&failed), "a failed query is logged");
        assert!(!filter.changed(&failed));
    }

    #[test]
    fn the_window_keeps_each_sessions_highest_reading_until_cleared() {
        let mut window = PeakWindow::default();
        window.observe("Speakers", 7, 0.1);
        window.observe("Speakers", 7, 0.4);
        window.observe("Speakers", 7, 0.0);
        window.observe("Headset", 7, 0.05);
        assert_eq!(window.peak("Speakers", 7), Some(0.4));
        assert_eq!(window.peak("Headset", 7), Some(0.05));
        window.clear();
        assert_eq!(window.peak("Speakers", 7), None);
    }
}
