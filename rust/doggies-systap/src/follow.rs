//! Which playback device the saving capture listens to, and when it moves
//! (#3509).
//!
//! The recording follows Windows' default communications device: that is the
//! one that moved to the headset when one was plugged in mid-meeting, while the
//! console default stayed on the laptop speakers. The capture opens the new
//! device and closes the old one only once the new one is open, so a device
//! that cannot be opened leaves the recording on the old one.
//!
//! Portable (no WASAPI) so the decisions and the log lines are unit-tested on
//! any host; only `capture` (Windows) uses it.

/// After a device failed to open, wait this long before trying it again, and
/// twice as long after each further failure up to [`RETRY_MAX_SECS`] (#3520).
/// Opening runs on the capture thread, so a device that keeps failing must not
/// keep it from reading the recorded one.
pub const RETRY_SECS: f64 = 2.0;
pub const RETRY_MAX_SECS: f64 = 60.0;

/// `AUDCLNT_E_DEVICE_INVALIDATED`: the endpoint went away (a headset was
/// unplugged). Not a loss of audio the engine had: the capture moves on (#3520).
const DEVICE_INVALIDATED: u32 = 0x8889_0004;

/// Whether a failed read is the recorded device going away.
pub fn is_device_invalidated(hresult: Option<i32>) -> bool {
    hresult.is_some_and(|code| code as u32 == DEVICE_INVALIDATED)
}

/// The device being recorded, and the last one that failed to open.
pub struct Follow {
    /// `None` when the recorded device's id could not be read at start: the
    /// first id the monitor reports is then taken as it (#3520).
    current: Option<String>,
    /// Device, when it last failed, and the wait before trying it again.
    failed: Option<(String, f64, f64)>,
    /// When the capture last moved. A target the monitor saw before then is
    /// stale (#3520: after the recorded device went away the capture asks
    /// Windows directly, ahead of the monitor's next poll).
    moved_at: f64,
}

impl Follow {
    pub fn new(current: Option<String>) -> Follow {
        Follow {
            current,
            failed: None,
            moved_at: f64::NEG_INFINITY,
        }
    }

    pub fn current(&self) -> &str {
        self.current.as_deref().unwrap_or("")
    }

    /// The device to open now: the target (seen to become the default at
    /// `changed_at`), when it is not the one recorded, was not seen before the
    /// last move, and is not waiting out a retry after failing to open.
    pub fn device_to_open(&mut self, target: &str, changed_at: f64, now: f64) -> Option<String> {
        if changed_at < self.moved_at {
            return None;
        }
        let Some(current) = &self.current else {
            self.current = Some(target.to_string());
            return None;
        };
        if target == current {
            return None;
        }
        match &self.failed {
            Some((id, at, wait)) if id == target && now - at < *wait => None,
            _ => Some(target.to_string()),
        }
    }

    pub fn opened(&mut self, id: String, at_unix: f64) {
        self.current = Some(id);
        self.failed = None;
        self.moved_at = at_unix;
    }

    /// Record a failed open. Returns the line to log the first time a device
    /// fails, so retries do not repeat it.
    pub fn failed(&mut self, id: &str, reason: &str, at_unix: f64) -> Option<String> {
        let (first, wait) = match &self.failed {
            Some((f, _, wait)) if f == id => (false, (wait * 2.0).min(RETRY_MAX_SECS)),
            _ => (true, RETRY_SECS),
        };
        self.failed = Some((id.to_string(), at_unix, wait));
        first.then(|| {
            format!(
                "[systap:device] switch_failed role=Communications current_id={:?} target_id={id:?} \
                 reason={reason:?} at_unix={at_unix:.3}",
                self.current()
            )
        })
    }
}

/// What the saving capture records (#45).
pub enum Target<'a> {
    /// Every app's audio except systap's own process tree (process loopback),
    /// whichever device each app plays to.
    Process { exclude_pid: u32 },
    /// One playback device: the communications default, followed when it
    /// changes. `fallback_reason` is why process loopback could not be opened
    /// (only on the line at start).
    Device {
        /// `name=…` or `name_error=…`.
        name_field: &'a str,
        fallback_reason: Option<&'a str>,
    },
}

/// The line naming what the saving capture records: at start, and again when
/// it moves to another device. The reader shows it next to the PC audio
/// indicator and logs it (#45).
pub fn target_line(target: &Target) -> String {
    match target {
        Target::Process { exclude_pid } => {
            format!("[systap:target] mode=process scope=all_apps exclude_pid={exclude_pid}")
        }
        Target::Device {
            name_field,
            fallback_reason,
        } => {
            let mut line = format!("[systap:target] mode=device role=Communications {name_field}");
            if let Some(reason) = fallback_reason {
                line.push_str(&format!(" fallback_reason={reason:?}"));
            }
            line
        }
    }
}

/// The line for the recorded device going away. Its own prefix: the reader
/// does not count it as a loss (#3520).
pub fn invalidated_line(id: &str, reason: &str, at_unix: f64) -> String {
    format!("[systap:device] invalidated id={id:?} reason={reason:?} at_unix={at_unix:.3}")
}

/// The device position in the recording's rate, so it adds up with the
/// converted frame counts in the gap lines (#3520).
pub fn position_at_rate(position: u64, device_rate: u32, stream_rate: u32) -> u64 {
    if device_rate == stream_rate || device_rate == 0 {
        return position;
    }
    (u128::from(position) * u128::from(stream_rate) / u128::from(device_rate)) as u64
}

/// What happened when the capture moved to another device.
pub struct Switch<'a> {
    pub old_id: &'a str,
    pub new_id: &'a str,
    /// `name=…` or `name_error=…`.
    pub name_field: &'a str,
    pub rate: u32,
    pub stream_rate: u32,
    /// When the monitor saw the default change (it polls about every second).
    pub changed_at_unix: f64,
    pub opened_at_unix: f64,
}

/// The line for a move. `missed_secs` is how long audio played on the new
/// device before the capture opened it: none of it is in the recording. The
/// change happened up to one poll before `changed_at_unix`, so it can be up to
/// a second longer.
pub fn switched_line(switch: &Switch) -> String {
    format!(
        "[systap:device] switched role=Communications old_id={:?} new_id={:?} {} rate={} stream_rate={} \
         changed_at_unix={:.3} opened_at_unix={:.3} missed_secs={:.3}",
        switch.old_id,
        switch.new_id,
        switch.name_field,
        switch.rate,
        switch.stream_rate,
        switch.changed_at_unix,
        switch.opened_at_unix,
        (switch.opened_at_unix - switch.changed_at_unix).max(0.0)
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    fn following(id: &str) -> Follow {
        Follow::new(Some(id.to_string()))
    }

    // #3509 AC-2: the communications default moved to another device → open it.
    #[test]
    fn a_new_target_is_opened() {
        let mut follow = following("speaker-a");
        assert_eq!(
            follow.device_to_open("headset-b", 0.0, 10.0),
            Some("headset-b".into())
        );
    }

    // #3509 AC-5: the target is the communications default only; while it stays
    // on the recorded device (the console default may change) nothing moves.
    #[test]
    fn the_same_target_stays() {
        let mut follow = following("speaker-a");
        assert_eq!(follow.device_to_open("speaker-a", 0.0, 10.0), None);
    }

    #[test]
    fn after_opening_the_new_device_is_current() {
        let mut follow = following("speaker-a");
        follow.opened("headset-b".into(), 0.0);
        assert_eq!(follow.current(), "headset-b");
        assert_eq!(follow.device_to_open("headset-b", 0.0, 10.0), None);
        assert_eq!(
            follow.device_to_open("speaker-a", 0.0, 10.0),
            Some("speaker-a".into())
        );
    }

    // #3520 AC-2: after moving because the recorded device went away, a target
    // the monitor saw before the move is stale and is not opened.
    #[test]
    fn a_target_seen_before_the_last_move_is_stale() {
        let mut follow = following("headset-b");
        follow.opened("speaker-a".into(), 50.0);
        assert_eq!(follow.device_to_open("headset-b", 49.5, 50.2), None);
        assert_eq!(
            follow.device_to_open("headset-c", 51.0, 51.0),
            Some("headset-c".into())
        );
    }

    // #3520 AC-4: an id unknown at start is not a move. The first id reported
    // becomes the recorded one.
    #[test]
    fn an_unknown_start_takes_the_first_target_without_moving() {
        let mut follow = Follow::new(None);
        assert_eq!(follow.current(), "");
        assert_eq!(follow.device_to_open("speaker-a", 0.0, 10.0), None);
        assert_eq!(follow.current(), "speaker-a");
        assert_eq!(
            follow.device_to_open("headset-b", 0.0, 11.0),
            Some("headset-b".into())
        );
    }

    // #3520 AC-3: a failure is logged once with its reason, and the wait before
    // the next try doubles from 2 s up to 60 s; opening resets it.
    #[test]
    fn a_failed_open_is_logged_once_and_retried_less_often() {
        let mut follow = following("speaker-a");
        let line = follow.failed("headset-b", "0x88890004", 10.0).unwrap();
        assert_eq!(
            line,
            "[systap:device] switch_failed role=Communications current_id=\"speaker-a\" \
             target_id=\"headset-b\" reason=\"0x88890004\" at_unix=10.000"
        );
        assert_eq!(follow.device_to_open("headset-b", 0.0, 11.9), None);
        assert_eq!(
            follow.device_to_open("headset-b", 0.0, 12.0),
            Some("headset-b".into())
        );
        assert!(follow.failed("headset-b", "0x88890004", 12.0).is_none());
        assert_eq!(follow.device_to_open("headset-b", 0.0, 15.9), None);
        assert_eq!(
            follow.device_to_open("headset-b", 0.0, 16.0),
            Some("headset-b".into())
        );
        let mut at = 16.0;
        for _ in 0..10 {
            assert!(follow.failed("headset-b", "0x88890004", at).is_none());
            at += 60.0;
        }
        assert_eq!(follow.device_to_open("headset-b", 0.0, at - 0.1), None);
        assert_eq!(
            follow.device_to_open("headset-b", 0.0, at),
            Some("headset-b".into())
        );
        // Another device is tried at once, and its failure is logged.
        assert_eq!(
            follow.device_to_open("headset-c", 0.0, at),
            Some("headset-c".into())
        );
        assert!(follow.failed("headset-c", "gone", at).is_some());
        follow.opened("headset-c".into(), 0.0);
        assert!(follow.failed("headset-b", "0x88890004", at + 1.0).is_some());
    }

    // #3520 AC-2: only the endpoint going away is a move; other read errors
    // stay losses.
    #[test]
    fn only_an_invalidated_device_is_a_move() {
        assert!(is_device_invalidated(Some(0x8889_0004u32 as i32)));
        assert!(!is_device_invalidated(Some(0x8889_0001u32 as i32)));
        assert!(!is_device_invalidated(None));
        let line = invalidated_line("headset-b", "device invalidated", 30.0);
        assert_eq!(
            line,
            "[systap:device] invalidated id=\"headset-b\" reason=\"device invalidated\" at_unix=30.000"
        );
        assert!(!line.starts_with("[systap]"));
    }

    // #3520 AC-4: positions of a 16 kHz device in a 48 kHz recording.
    #[test]
    fn positions_are_counted_at_the_recording_rate() {
        assert_eq!(position_at_rate(16_000, 16_000, 48_000), 48_000);
        assert_eq!(position_at_rate(48_000, 48_000, 48_000), 48_000);
        assert_eq!(position_at_rate(48_000, 48_000, 16_000), 16_000);
    }

    #[test]
    fn the_switch_line_says_what_was_missed() {
        let line = switched_line(&Switch {
            old_id: "speaker-a",
            new_id: "headset-b",
            name_field: "name=\"Jabra\"",
            rate: 16_000,
            stream_rate: 48_000,
            changed_at_unix: 100.0,
            opened_at_unix: 100.25,
        });
        assert_eq!(
            line,
            "[systap:device] switched role=Communications old_id=\"speaker-a\" new_id=\"headset-b\" \
             name=\"Jabra\" rate=16000 stream_rate=48000 changed_at_unix=100.000 \
             opened_at_unix=100.250 missed_secs=0.250"
        );
        // Neither line is read as a loss by the Python reader: it only counts
        // lines that start with `[systap]`.
        assert!(!line.starts_with("[systap]"));
    }

    // #45: the reader reads `mode` and `name` from this line; it is not a loss.
    #[test]
    fn the_target_line_names_what_is_recorded() {
        let process = target_line(&Target::Process { exclude_pid: 4242 });
        assert_eq!(
            process,
            "[systap:target] mode=process scope=all_apps exclude_pid=4242"
        );
        let fallback = target_line(&Target::Device {
            name_field: "name=\"LG ULTRAWIDE\"",
            fallback_reason: Some("process loopback activation failed: 0x80004001"),
        });
        assert_eq!(
            fallback,
            "[systap:target] mode=device role=Communications name=\"LG ULTRAWIDE\" \
             fallback_reason=\"process loopback activation failed: 0x80004001\""
        );
        let switched = target_line(&Target::Device {
            name_field: "name_error=\"not found\"",
            fallback_reason: None,
        });
        assert_eq!(
            switched,
            "[systap:target] mode=device role=Communications name_error=\"not found\""
        );
        for line in [process, fallback, switched] {
            assert!(!line.starts_with("[systap]"));
        }
    }
}
