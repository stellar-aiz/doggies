//! Which playback device the saving capture listens to, and when it moves
//! (#3509, #408).
//!
//! The recording follows the apps' sound: it records the playback device an
//! app is audibly playing to ([`Chooser`]), and moves when the sound moves (a
//! headset plugged in mid-meeting, a meeting app set to other speakers).
//! Process loopback, which recorded every app wherever it played (#45), hands
//! back zeros for streams played as communications — a Teams call's voice
//! (#408, microsoft/Windows-classic-samples#414); device loopback does not.
//! The capture opens the new device and closes the old one only once the new
//! one is open, so a device that cannot be opened leaves the recording on the
//! old one.
//!
//! Portable (no WASAPI) so the decisions and the log lines are unit-tested on
//! any host; only `capture` (Windows) uses it.

use crate::inspect::AUDIBLE_PEAK;

/// How many decisions in a row another device must be louder than an audible
/// recorded device before the capture moves to it (#408): long enough that two
/// devices playing at once do not make it go back and forth, short enough that
/// a meeting on the other device is not missed for long.
pub const LOUDER_DECISIONS: u32 = 3;

/// The loudest audible session per playback device, from `(device id, pid,
/// peak)` readings. systap's own sessions (`exclude_pid`) are not counted.
/// Sorted by device id so equal peaks choose the same device every time.
pub fn device_peaks<'a>(
    sessions: impl IntoIterator<Item = (&'a str, u32, f32)>,
    exclude_pid: u32,
) -> Vec<(String, f32)> {
    let mut peaks: std::collections::BTreeMap<&str, f32> = std::collections::BTreeMap::new();
    for (device, pid, peak) in sessions {
        if pid == exclude_pid || peak < AUDIBLE_PEAK {
            continue;
        }
        let entry = peaks.entry(device).or_insert(0.0);
        *entry = entry.max(peak);
    }
    peaks.into_iter().map(|(d, p)| (d.to_string(), p)).collect()
}

/// The loudest of [`device_peaks`]; the first in id order on a tie.
fn loudest(peaks: &[(String, f32)]) -> Option<&(String, f32)> {
    peaks
        .iter()
        .fold(None, |best: Option<&(String, f32)>, entry| match best {
            Some(b) if b.1 >= entry.1 => Some(b),
            _ => Some(entry),
        })
}

/// Why the capture starts on the device it does.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum StartReason {
    /// An app was audibly playing to it.
    Audible,
    /// Nothing was audible: Windows' console default, where apps play unless
    /// set otherwise (a Teams call played there in #408).
    ConsoleDefault,
}

impl StartReason {
    pub fn name(self) -> &'static str {
        match self {
            StartReason::Audible => "audible",
            StartReason::ConsoleDefault => "console_default",
        }
    }
}

/// A move [`Chooser::decide`] asks for, with what it saw, for the log.
#[derive(Debug, Clone, PartialEq)]
pub struct Decision {
    pub target: String,
    pub peak: f32,
    /// The recorded device's loudest session; `None` when nothing on it was
    /// audible.
    pub current_peak: Option<f32>,
    /// The target is the device that last failed to open: its move was logged
    /// already, so it is not logged again.
    pub retry: bool,
}

/// The one place that decides which playback device the saving capture
/// records (#3509, #3520, #408). It knows the device being recorded — the
/// capture tells it what it opened and what failed — and from the sessions'
/// meters, about once a second, picks the device to open:
/// - the recorded device has no audible session → the loudest audible device;
/// - it has one, and another device is louder [`LOUDER_DECISIONS`] times in a
///   row → that device;
/// - nothing is audible anywhere → stay;
/// - the recorded device went away → the loudest other device, else the
///   console default, the same id included should the device come back.
///
/// A device that failed to open is not tried again before its wait is over.
pub struct Chooser {
    /// The device being recorded. The saving capture opens it by id, so the
    /// id is always known.
    current: String,
    /// A louder device, and in how many decisions in a row it was.
    louder: Option<(String, u32)>,
    /// Device, when it last failed, and the wait before trying it again.
    failed: Option<(String, f64, f64)>,
    /// When the capture last moved. Meters read before then are stale (#3520:
    /// a device that went away is still in them).
    moved_at: f64,
}

impl Chooser {
    pub fn new(current: String) -> Chooser {
        Chooser {
            current,
            louder: None,
            failed: None,
            moved_at: f64::NEG_INFINITY,
        }
    }

    /// The devices to try first, in order: the loudest audible one, then the
    /// console default (so a device chosen for its sound that cannot be opened
    /// leaves the recording on the console default).
    pub fn start(
        peaks: &[(String, f32)],
        console_default: Option<&str>,
    ) -> Vec<(String, StartReason)> {
        let mut candidates: Vec<(String, StartReason)> = loudest(peaks)
            .map(|(id, _)| (id.clone(), StartReason::Audible))
            .into_iter()
            .collect();
        if let Some(console) = console_default.filter(|c| candidates.iter().all(|(id, _)| id != c))
        {
            candidates.push((console.to_string(), StartReason::ConsoleDefault));
        }
        candidates
    }

    pub fn current(&self) -> &str {
        &self.current
    }

    /// The device to move to, given [`device_peaks`] read from `read_from` on.
    pub fn decide(
        &mut self,
        peaks: &[(String, f32)],
        read_from: f64,
        now: f64,
    ) -> Option<Decision> {
        if read_from < self.moved_at {
            return None;
        }
        let (best, best_peak) = loudest(peaks)?.clone();
        let current_peak = peaks
            .iter()
            .find(|(id, _)| *id == self.current)
            .map(|(_, peak)| *peak);
        // A device only as loud as the recorded one is not louder (`loudest`
        // breaks ties by id, not in the recorded device's favour).
        if best == self.current || current_peak.is_some_and(|current| current >= best_peak) {
            self.louder = None;
            return None;
        }
        if current_peak.is_some() {
            let streak = match &self.louder {
                Some((id, n)) if *id == best => n + 1,
                _ => 1,
            };
            // Kept after a move that failed: the retry needs no new streak.
            self.louder = Some((best.clone(), streak));
            if streak < LOUDER_DECISIONS {
                return None;
            }
        }
        if self.waiting(&best, now) {
            return None;
        }
        Some(Decision {
            retry: self.failed.as_ref().is_some_and(|(id, _, _)| *id == best),
            target: best,
            peak: best_peak,
            current_peak,
        })
    }

    /// The device to move to now that the recorded one went away: the loudest
    /// other device in `peaks`, else `console_default()` (asked only then).
    pub fn lost(
        &self,
        peaks: &[(String, f32)],
        console_default: impl FnOnce() -> Option<String>,
        now: f64,
    ) -> Option<String> {
        let others: Vec<(String, f32)> = peaks
            .iter()
            .filter(|(id, _)| *id != self.current)
            .cloned()
            .collect();
        let target = loudest(&others)
            .map(|(id, _)| id.clone())
            .or_else(console_default)?;
        (!self.waiting(&target, now)).then_some(target)
    }

    fn waiting(&self, id: &str, now: f64) -> bool {
        matches!(&self.failed, Some((f, at, wait)) if f == id && now - at < *wait)
    }

    pub fn opened(&mut self, id: String, at_unix: f64) {
        self.current = id;
        self.louder = None;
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
                "[systap:device] switch_failed follow=sessions current_id={:?} target_id={id:?} \
                 reason={reason:?} at_unix={at_unix:.3}",
                self.current
            )
        })
    }
}

/// The line for a query of the sessions that failed: the devices it left out
/// cannot be chosen (#408). `at_unix` is `None` at start.
pub fn follow_query_failed_line(reason: &str, at_unix: Option<f64>) -> String {
    let mut line = format!("[systap:device] follow_query_failed reason={reason:?}");
    if let Some(at) = at_unix {
        line.push_str(&format!(" at_unix={at:.3}"));
    }
    line
}

/// The line for a move [`Chooser::decide`] asked for, before the capture opens
/// the device (its `switched` or `switch_failed` line follows). `at_unix` is
/// when the meters it decided on were last read.
pub fn decision_line(old_id: &str, decision: &Decision, at_unix: f64) -> String {
    let current_peak = decision
        .current_peak
        .map_or_else(|| "none".to_string(), |p| format!("{p:.3}"));
    let reason = if decision.current_peak.is_some() {
        "louder"
    } else {
        "current_silent"
    };
    format!(
        "[systap:device] follow_target follow=sessions reason={reason} old_id={:?} new_id={:?} \
         peak={:.3} old_peak={current_peak} at_unix={at_unix:.3}",
        old_id, decision.target, decision.peak,
    )
}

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

/// The line naming what the saving capture records — one playback device,
/// chosen and followed by the apps' sound ([`Chooser`]) — at start, and again
/// when it moves to another device. `name_field` is `name=…` or
/// `name_error=…`. The reader shows the name next to the PC audio indicator
/// and logs it (#45, #408).
pub fn target_line(name_field: &str, id: &str, fixed: bool) -> String {
    let follow = if fixed { "fixed" } else { "sessions" };
    format!("[systap:target] mode=device follow={follow} {name_field} id={id:?}")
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
    /// When the meters the move was decided on were last read (about once a
    /// second), or when the recorded device went away.
    pub changed_at_unix: f64,
    pub opened_at_unix: f64,
}

/// The line for a move. `missed_secs` is how long audio played on the new
/// device before the capture opened it: none of it is in the recording. The
/// change happened up to one poll before `changed_at_unix`, so it can be up to
/// a second longer.
pub fn switched_line(switch: &Switch) -> String {
    format!(
        "[systap:device] switched follow=sessions old_id={:?} new_id={:?} {} rate={} stream_rate={} \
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

    fn recording(id: &str) -> Chooser {
        Chooser::new(id.to_string())
    }

    fn target(decision: Option<Decision>) -> Option<String> {
        decision.map(|d| d.target)
    }

    // #3509 AC-2 / AC-5: the sound moved to another device → open it; while
    // it stays on the recorded one, nothing moves.
    #[test]
    fn the_recorded_device_is_what_the_capture_opened() {
        let mut chooser = recording("speaker-a");
        assert_eq!(
            chooser.decide(&peaks(&[("speaker-a", 0.5)]), 0.0, 1.0),
            None
        );
        let b = peaks(&[("headset-b", 0.5)]);
        assert_eq!(
            target(chooser.decide(&b, 0.0, 1.0)),
            Some("headset-b".into())
        );
        // Not opened yet: still recording speaker-a, so it asks again.
        assert_eq!(chooser.current(), "speaker-a");
        assert_eq!(
            target(chooser.decide(&b, 0.0, 2.0)),
            Some("headset-b".into())
        );
        chooser.opened("headset-b".into(), 2.0);
        assert_eq!(chooser.current(), "headset-b");
        assert_eq!(chooser.decide(&b, 3.0, 4.0), None);
    }

    // #3520 AC-2: meters read before the last move are stale (a device that
    // went away is still in them) and move nothing.
    #[test]
    fn meters_read_before_the_last_move_are_stale() {
        let mut chooser = recording("headset-b");
        chooser.opened("speaker-a".into(), 50.0);
        let gone = peaks(&[("headset-b", 0.5)]);
        assert_eq!(chooser.decide(&gone, 49.5, 50.2), None);
        let c = peaks(&[("headset-c", 0.5)]);
        assert_eq!(
            target(chooser.decide(&c, 51.0, 52.0)),
            Some("headset-c".into())
        );
    }

    // #3520 AC-3: a failure is logged once with its reason, and the wait before
    // the next try doubles from 2 s up to 60 s; opening resets it. The retried
    // move is not logged again.
    #[test]
    fn a_failed_open_is_logged_once_and_retried_less_often() {
        let mut chooser = recording("speaker-a");
        let b = peaks(&[("headset-b", 0.5)]);
        assert!(!chooser.decide(&b, 0.0, 10.0).unwrap().retry);
        let line = chooser.failed("headset-b", "0x88890004", 10.0).unwrap();
        assert_eq!(
            line,
            "[systap:device] switch_failed follow=sessions current_id=\"speaker-a\" \
             target_id=\"headset-b\" reason=\"0x88890004\" at_unix=10.000"
        );
        assert_eq!(chooser.decide(&b, 0.0, 11.9), None);
        assert!(chooser.decide(&b, 0.0, 12.0).unwrap().retry);
        assert!(chooser.failed("headset-b", "0x88890004", 12.0).is_none());
        assert_eq!(chooser.decide(&b, 0.0, 15.9), None);
        assert!(chooser.decide(&b, 0.0, 16.0).is_some());
        let mut at = 16.0;
        for _ in 0..10 {
            assert!(chooser.failed("headset-b", "0x88890004", at).is_none());
            at += 60.0;
        }
        assert_eq!(chooser.decide(&b, 0.0, at - 0.1), None);
        assert!(chooser.decide(&b, 0.0, at).is_some());
        // Another device is tried at once, and its failure is logged.
        let c = peaks(&[("headset-c", 0.5)]);
        let decision = chooser.decide(&c, 0.0, at).unwrap();
        assert!(!decision.retry);
        assert!(chooser.failed("headset-c", "gone", at).is_some());
        chooser.opened("headset-c".into(), 0.0);
        assert!(chooser
            .failed("headset-b", "0x88890004", at + 1.0)
            .is_some());
    }

    // #408 AC-8 (b): a louder device that failed to open is retried after its
    // wait without three more decisions.
    #[test]
    fn a_failed_louder_move_keeps_its_streak() {
        let mut chooser = recording("speaker-a");
        let both = peaks(&[("headset-b", 0.4), ("speaker-a", 0.01)]);
        assert_eq!(chooser.decide(&both, 0.0, 1.0), None);
        assert_eq!(chooser.decide(&both, 0.0, 2.0), None);
        assert!(chooser.decide(&both, 0.0, 3.0).is_some());
        chooser.failed("headset-b", "x", 3.0);
        assert_eq!(chooser.decide(&both, 0.0, 4.0), None);
        assert!(chooser.decide(&both, 0.0, 5.0).unwrap().retry);
    }

    // #3520 / #408: the recorded device went away → the loudest other device,
    // else the console default, asked only then.
    #[test]
    fn a_lost_device_moves_to_the_loudest_other_or_the_console_default() {
        let chooser = recording("headset-b");
        let sound = peaks(&[("headset-b", 0.9), ("speaker-a", 0.1)]);
        assert_eq!(
            chooser.lost(&sound, || panic!("not asked"), 1.0),
            Some("speaker-a".into())
        );
        assert_eq!(
            chooser.lost(
                &peaks(&[("headset-b", 0.9)]),
                || Some("speaker-a".into()),
                1.0
            ),
            Some("speaker-a".into())
        );
        assert_eq!(chooser.lost(&[], || None, 1.0), None);
    }

    // #3520 AC-3: a device that failed is not tried again while it waits, also
    // after the recorded one went away.
    #[test]
    fn a_lost_device_waits_out_a_failed_target() {
        let mut chooser = recording("headset-b");
        chooser.failed("speaker-a", "x", 10.0);
        assert_eq!(chooser.lost(&[], || Some("speaker-a".into()), 11.0), None);
        assert_eq!(
            chooser.lost(&[], || Some("speaker-a".into()), 12.0),
            Some("speaker-a".into())
        );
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
            "[systap:device] switched follow=sessions old_id=\"speaker-a\" new_id=\"headset-b\" \
             name=\"Jabra\" rate=16000 stream_rate=48000 changed_at_unix=100.000 \
             opened_at_unix=100.250 missed_secs=0.250"
        );
        // Neither line is read as a loss by the Python reader: it only counts
        // lines that start with `[systap]`.
        assert!(!line.starts_with("[systap]"));
    }

    // #45 / #408 AC-5: the reader reads `mode` and `name` from this line; it is
    // not a loss.
    #[test]
    fn the_target_line_names_what_is_recorded() {
        let named = target_line("name=\"LG ULTRAWIDE\"", "A", false);
        assert_eq!(
            named,
            "[systap:target] mode=device follow=sessions name=\"LG ULTRAWIDE\" id=\"A\""
        );
        let unnamed = target_line("name_error=\"not found\"", "B", true);
        assert_eq!(
            unnamed,
            "[systap:target] mode=device follow=fixed name_error=\"not found\" id=\"B\""
        );
        for line in [named, unnamed] {
            assert!(!line.starts_with("[systap]"));
        }
    }

    // #408 AC-8 (f): the recorded device went away and came back under the
    // same id → it is opened again.
    #[test]
    fn a_device_that_went_away_can_be_opened_again_under_the_same_id() {
        let mut chooser = recording("speaker-a");
        assert_eq!(
            chooser.lost(&[], || Some("speaker-a".into()), 10.0),
            Some("speaker-a".into())
        );
        chooser.opened("speaker-a".into(), 10.0);
        assert_eq!(
            chooser.decide(&peaks(&[("speaker-a", 0.5)]), 11.0, 12.0),
            None
        );
    }

    fn peaks(entries: &[(&str, f32)]) -> Vec<(String, f32)> {
        entries.iter().map(|(d, p)| (d.to_string(), *p)).collect()
    }

    // #408 AC-8 (d): systap's own sessions and inaudible ones are not counted;
    // each device keeps its loudest session.
    #[test]
    fn device_peaks_keep_the_loudest_audible_session_of_others() {
        let readings = [
            ("speaker-a", 100, 0.2),
            ("speaker-a", 101, 0.5),
            ("headset-b", 4242, 0.9),
            ("headset-b", 102, 0.001),
            ("monitor-c", 103, 0.002),
        ];
        assert_eq!(
            device_peaks(readings, 4242),
            peaks(&[("monitor-c", 0.002), ("speaker-a", 0.5)])
        );
    }

    // #408 AC-8 (e): nothing audible at start → the console default.
    #[test]
    fn the_start_is_the_loudest_device_or_the_console_default() {
        assert_eq!(
            Chooser::start(&peaks(&[("a", 0.1), ("b", 0.4)]), Some("c")),
            vec![
                ("b".to_string(), StartReason::Audible),
                ("c".to_string(), StartReason::ConsoleDefault)
            ]
        );
        assert_eq!(
            Chooser::start(&peaks(&[("c", 0.4)]), Some("c")),
            vec![("c".to_string(), StartReason::Audible)]
        );
        assert_eq!(
            Chooser::start(&[], Some("c")),
            vec![("c".to_string(), StartReason::ConsoleDefault)]
        );
        assert!(Chooser::start(&[], None).is_empty());
    }

    // #408 AC-8 (a) / (c): the recorded device is silent and another plays →
    // move at once; nothing plays anywhere → stay.
    #[test]
    fn a_silent_device_is_left_at_once_for_one_that_plays() {
        let mut chooser = recording("monitor-c");
        assert_eq!(chooser.decide(&[], 0.0, 1.0), None);
        let decision = chooser
            .decide(&peaks(&[("speaker-a", 0.5)]), 0.0, 1.0)
            .unwrap();
        assert_eq!(
            decision,
            Decision {
                target: "speaker-a".into(),
                peak: 0.5,
                current_peak: None,
                retry: false,
            }
        );
        chooser.opened("speaker-a".into(), 1.0);
        assert_eq!(chooser.decide(&[], 2.0, 3.0), None);
        assert_eq!(chooser.current(), "speaker-a");
        assert_eq!(
            decision_line("monitor-c", &decision, 5.0),
            "[systap:device] follow_target follow=sessions reason=current_silent \
             old_id=\"monitor-c\" new_id=\"speaker-a\" peak=0.500 old_peak=none at_unix=5.000"
        );
    }

    // #408 AC-8 (b): a quiet app on the recorded device does not hold the
    // capture there while a louder device plays: it moves after three
    // decisions in a row, not two; an equal or quieter device never moves it.
    #[test]
    fn a_louder_device_wins_after_three_decisions_in_a_row() {
        let mut chooser = recording("speaker-a");
        let both = peaks(&[("headset-b", 0.4), ("speaker-a", 0.003)]);
        assert_eq!(chooser.decide(&both, 0.0, 1.0), None);
        assert_eq!(chooser.decide(&both, 0.0, 1.0), None);
        // A decision where the recorded device is the loudest starts over.
        assert_eq!(
            chooser.decide(&peaks(&[("headset-b", 0.1), ("speaker-a", 0.3)]), 0.0, 1.0),
            None
        );
        assert_eq!(chooser.decide(&both, 0.0, 1.0), None);
        assert_eq!(chooser.decide(&both, 0.0, 1.0), None);
        let decision = chooser.decide(&both, 0.0, 1.0).unwrap();
        assert_eq!(decision.target, "headset-b");
        assert_eq!(decision.current_peak, Some(0.003));
        assert!(decision_line("speaker-a", &decision, 1.0).contains(
            "reason=louder old_id=\"speaker-a\" new_id=\"headset-b\" peak=0.400 old_peak=0.003"
        ));
        chooser.opened("headset-b".into(), 1.0);
        let tie = peaks(&[("a-first", 0.4), ("headset-b", 0.4)]);
        for _ in 0..5 {
            assert_eq!(chooser.decide(&tie, 2.0, 3.0), None);
        }
    }

    // The same string is in tests/commands/test_shepherd_pcm_capture.py: not a
    // loss (it does not start with `[systap]`).
    #[test]
    fn a_failed_session_query_is_named_with_its_reason() {
        let line = follow_query_failed_line(
            "session enumeration failed on \"speaker-a\": Windows error 0x88890004",
            Some(5.0),
        );
        assert_eq!(
            line,
            "[systap:device] follow_query_failed reason=\"session enumeration failed on \
             \\\"speaker-a\\\": Windows error 0x88890004\" at_unix=5.000"
        );
        assert!(!line.starts_with("[systap]"));
        assert_eq!(
            follow_query_failed_line("device enumeration failed: x", None),
            "[systap:device] follow_query_failed reason=\"device enumeration failed: x\""
        );
    }
}
