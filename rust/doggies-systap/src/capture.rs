//! WASAPI loopback capture. The saving path records the playback device the
//! apps' sound is on and moves with it when it moves mid-recording (#408,
//! [`crate::follow::Chooser`]); process loopback (#45) is not used because it
//! hands back zeros for a call's voice. The STT path records the console
//! default.
//!
//! A render endpoint's own mix format is requested verbatim (no
//! `AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM`), which is guaranteed to be accepted in
//! shared mode; downmix and resampling are done in [`crate::audio`] instead.
//! Event-driven capture keeps firing during silence on Windows 10 1703+, so no
//! silent-render-stream workaround is needed (see PortAudio issue #935).

use std::collections::VecDeque;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::SyncSender;
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::Duration;
use std::time::{Instant, SystemTime, UNIX_EPOCH};

use wasapi::{DeviceEnumerator, Direction, Role, SampleType, StreamMode, WaveFormat};

use crate::audio::{decode_to_mono, Encoding, RateConverter};
use crate::endpoints::{self, Inspector};
use crate::follow::{
    decision_line, device_peaks, follow_query_failed_line, invalidated_line, is_device_invalidated,
    position_at_rate, switched_line, target_line, Chooser, Switch,
};
use crate::inspect::{PacketKinds, PeakWindow};
use crate::pcm_out::{self, placement_outs, Finished, OutLimits, Outbox};
use crate::timeline::{stats_line, verdict_line, Calibration, Limits, Packet, Timeline};

/// Event wait budget. Generous because a quiet meeting still has to survive it;
/// a lapsed wait is logged and retried rather than treated as end of stream.
const EVENT_TIMEOUT_MS: u32 = 2_000;
/// How often the saving path asks for the new default after the recorded
/// device went away (#3520).
const INVALIDATED_POLL: Duration = Duration::from_millis(200);

/// Run the capture loop, appending mono samples to `sink` until the process dies.
///
/// `ready` receives the capture sample rate once the stream is running (or the
/// setup error), so the caller can emit the ready signal without racing.
pub fn capture_loop(sink: Arc<Mutex<Vec<f32>>>, ready: SyncSender<Result<u32, String>>) {
    let _ = capture_packets(Some(sink), ready, Arc::new(AtomicBool::new(false)), None);
}

/// 保存専用のPCM protocol。認識器とはキューもプロセスも共有しない。
pub fn capture_pcm(
    ready: SyncSender<Result<u32, String>>,
    stop: Arc<AtomicBool>,
    fixed: Option<&str>,
) -> Result<(), ()> {
    capture_packets(None, ready, stop, fixed)
}

fn capture_packets(
    sink: Option<Arc<Mutex<Vec<f32>>>>,
    ready: SyncSender<Result<u32, String>>,
    stop: Arc<AtomicBool>,
    fixed: Option<&str>,
) -> Result<(), ()> {
    // The saving path places packets on the wall clock (#2493) and follows the
    // apps' sound from device to device (#3509, #408); the STT path
    // (`sink`) keeps appending samples from the console default as before.
    let saving = sink.is_none();
    let Started {
        enumerator,
        mut loopback,
        mut chooser,
        defaults,
    } = match setup(saving, fixed) {
        Ok(c) => c,
        Err(e) => {
            let _ = ready.send(Err(e));
            return Err(());
        }
    };
    // The recording keeps the rate it starts with; a device at another rate is
    // converted to it (#3509).
    let stream_rate = loopback.client.sample_rate;
    let _ = ready.send(Ok(stream_rate));

    let follows_device = chooser.is_some();
    let endpoint_monitor = follows_device
        .then(|| EndpointMonitor::start(defaults))
        .flatten();
    // The last meters the chooser decided on.
    let mut peaks_seen = 0u64;
    // The next packet placed is the first from a device moved to mid-recording.
    let mut new_device = false;
    // Only the saving path reads the clocks, so the STT path starts as before.
    let calibration = saving.then(calibrate);
    let limits = Limits::default();
    let mut timeline = Timeline::default();
    // PCM1 is written by a thread of its own; this thread only queues, so a
    // slow reader (a long fill is tens of MB) never keeps it from WASAPI (#2493).
    let mut outbox =
        saving.then(|| Outbox::start(std::io::stdout(), stream_rate, OutLimits::default()));
    let mut busy = BusyStats::default();
    let mut waits = WaitStats::default();
    // What the packets held, and which apps played what to which device, so
    // the RunLog alone can say why a recording was silent (#345). Dropped
    // (and so stopped) when the capture returns.
    let mut kinds = PacketKinds::default();
    let _inspector = saving.then(Inspector::start).flatten();
    if let Some((_, width_100ns)) = calibration {
        eprintln!("{}", loopback.client.buffer_stats());
        eprintln!(
            "[systap:stats] calibration width_ms={:.3}",
            width_100ns as f64 / 10_000.0
        );
    }

    let mut queue: VecDeque<u8> = VecDeque::new();
    let mut writer_gone = false;
    // The device just moved away from, with its id: stopped, and read to the
    // end before the new one so the audio it still holds reaches the
    // recording (#3520).
    let mut retiring: Option<(Loopback, String)> = None;
    loop {
        let stopping = stop.load(Ordering::Acquire);
        if stopping {
            let _ = loopback.client._audio_client.stop_stream();
        } else if let (Some(monitor), Some(chooser)) = (&endpoint_monitor, chooser.as_mut()) {
            // The chooser decides on the meters the monitor read; this thread
            // only opens what it asks for and tells it what happened. Open the
            // new device before closing the old one: a device that cannot be
            // opened leaves the recording where it was (#3509). When the
            // recorded device went away, move at once rather than wait for the
            // next meters (#3520).
            let now = wall_now();
            let target = if let Some(gone_at) = loopback.invalidated {
                let latest = monitor.peaks_after(0);
                if let Some(p) = &latest {
                    peaks_seen = p.seq;
                }
                chooser
                    .lost(
                        latest.as_ref().map_or(&[][..], |p| &p.devices),
                        || default_id(&enumerator, &Role::Console).ok(),
                        now,
                    )
                    .map(|id| (id, gone_at))
            } else if let Some(peaks) = monitor.peaks_after(peaks_seen) {
                peaks_seen = peaks.seq;
                chooser
                    .decide(&peaks.devices, peaks.from, now)
                    .map(|decision| {
                        if !decision.retry {
                            eprintln!("{}", decision_line(chooser.current(), &decision, peaks.at));
                        }
                        (decision.target, peaks.at)
                    })
            } else {
                None
            };
            if let Some((id, changed_at)) = target {
                match Loopback::open_id(&id, stream_rate) {
                    Ok((next, name_field)) => {
                        eprintln!(
                            "{}",
                            switched_line(&Switch {
                                old_id: chooser.current(),
                                new_id: &id,
                                name_field: &name_field,
                                rate: next.client.sample_rate,
                                stream_rate,
                                changed_at_unix: changed_at,
                                opened_at_unix: wall_now(),
                            })
                        );
                        eprintln!("{}", target_line(&name_field, &id, false));
                        eprintln!("{}", next.client.buffer_stats());
                        if let Some(line) = &next.client.buffer_fallback {
                            eprintln!("{line}");
                        }
                        let old = std::mem::replace(&mut loopback, next);
                        let _ = old.client._audio_client.stop_stream();
                        if old.invalidated.is_none() {
                            retiring = Some((old, chooser.current().to_string()));
                        }
                        new_device = true;
                        chooser.opened(id, wall_now());
                    }
                    Err(reason) => {
                        if let Some(line) = chooser.failed(&id, &reason, now) {
                            eprintln!("{line}");
                        }
                    }
                }
            }
        }
        // Drain every packet the endpoint has queued, not just one. The event is
        // auto-reset and carries no count (wasapi `set_get_eventhandle`), so if
        // this thread is preempted for k device periods — likely, since
        // whisper-cli runs on the same box — a single read would consume one
        // packet and leave the other k-1 behind permanently. This is the loop
        // MSDN's "Capturing a Stream" prescribes. A device moved away from is
        // read first: its audio comes before the new one's (#3520).
        let sources = retiring
            .as_mut()
            .map(|(old, id)| (false, old, id.as_str()))
            .into_iter()
            .chain(std::iter::once((
                true,
                &mut loopback,
                chooser
                    .as_ref()
                    .map_or(fixed.unwrap_or_default(), Chooser::current),
            )));
        for (is_current, source, source_id) in sources {
            while source.invalidated.is_none() && !writer_gone {
                match source.client.capture.get_next_packet_size() {
                    Ok(Some(0)) | Ok(None) => break,
                    Ok(Some(_)) => {}
                    Err(e) => {
                        read_failed(saving, source, source_id, "could not read packet size", &e);
                        break;
                    }
                }
                queue.clear();
                let info = match source.client.capture.read_from_device_to_deque(&mut queue) {
                    Ok(info) => info,
                    Err(e) => {
                        read_failed(saving, source, source_id, "capture read failed", &e);
                        break;
                    }
                };
                let read_done = Instant::now();
                // How this read stands to the waits and reads before it, on one clock
                // (measurement for #2493: short losses when playback resumes).
                let context = waits.read(read_done);
                if saving && context.resumed {
                    eprintln!(
                    "[systap:stats] resume device_position={} qpc_100ns={} read_unix={:.3} discontinuity={} {}",
                    info.index,
                    info.timestamp,
                    wall_now(),
                    u8::from(info.flags.data_discontinuity),
                    context.fields()
                );
                }
                if info.flags.data_discontinuity {
                    if saving {
                        // Where and when, so the RunLog can line it up with the waits
                        // before it (#2493). The flag alone is not a loss: the first
                        // packet carries it, and so does loopback starting again after
                        // nothing was played. Whether audio was lost is the gap line's
                        // to say, from the capture times (PR #2696 review).
                        eprintln!(
                            "[systap:stats] discontinuity \
                         device_position={} qpc_100ns={} read_unix={:.3} {}",
                            info.index,
                            info.timestamp,
                            wall_now(),
                            context.fields()
                        );
                    } else {
                        eprintln!(
                        "[systap] the capture buffer overran; some audio was dropped by the engine"
                    );
                    }
                }
                if queue.is_empty() {
                    continue;
                }
                if saving {
                    kinds.record(
                        info.flags.silent,
                        queue.make_contiguous(),
                        source.client.encoding,
                    );
                }
                let mut mono = decode_to_mono(
                    queue.make_contiguous(),
                    source.client.encoding,
                    source.client.channels,
                );
                if info.flags.silent {
                    // AUDCLNT_BUFFERFLAGS_SILENT: the caller must treat the packet as
                    // silence. wasapi copies the raw buffer through and only reports
                    // the flag, and the contents are not guaranteed to be zeroed —
                    // stale bytes here would clear the RMS gate and make whisper
                    // hallucinate a transcript line for a stretch where nobody spoke.
                    mono.fill(0.0);
                }
                if let Some(ref sink) = sink {
                    if let Ok(mut buf) = sink.lock() {
                        buf.extend_from_slice(&mono);
                    }
                } else if let (Some((calibration, _)), Some(outbox)) = (&calibration, &mut outbox) {
                    let mono = source.converter.convert(mono);
                    if mono.is_empty() {
                        continue;
                    }
                    let packet = Packet {
                        qpc_100ns: info.timestamp,
                        device_position: position_at_rate(
                            info.index,
                            source.client.sample_rate,
                            stream_rate,
                        ),
                        frames: mono.len() as u32,
                        sample_rate: stream_rate,
                        timestamp_error: info.flags.timestamp_error,
                        discontinuity: info.flags.data_discontinuity,
                        read_secs: wall_now(),
                        waited_secs: context.waited.as_secs_f64(),
                        new_device: is_current && std::mem::take(&mut new_device),
                    };
                    let (placement, next) = timeline.place(calibration, &packet, &limits);
                    let fill_frames: u64 = placement.fill.iter().map(|c| u64::from(c.frames)).sum();
                    if let Some(line) = verdict_line(&placement.verdict, &packet, fill_frames) {
                        eprintln!("{line}");
                    }
                    timeline = next;
                    // Silence, then the packet — queued in the order the PCM1
                    // stream has always had.
                    for out in placement_outs(&placement, mono) {
                        outbox.send(out);
                    }
                    busy.record(read_done.elapsed());
                    if outbox.failed() {
                        // The writer has said so on stderr; nothing more can reach
                        // the reader.
                        writer_gone = true;
                        break;
                    }
                }
            }
        }
        // Closing the device moved away from, now that it is read to the end.
        retiring = None;
        if writer_gone {
            if let Some(outbox) = outbox.take() {
                eprintln!("{}", busy.line());
                eprintln!("{}", kinds.line());
                finish_outbox(outbox);
            }
            return Err(());
        }
        let lost = fixed.is_some() && loopback.invalidated.is_some();
        if stopping || lost {
            if let Some(outbox) = outbox.take() {
                // Placed frames, not written ones: the writer line below says
                // what reached the reader.
                eprintln!("{}", stats_line(&timeline));
                eprintln!("{}", busy.line());
                eprintln!("{}", kinds.line());
                eprintln!("{}", waits.line());
                finish_outbox(outbox);
            }
            if lost {
                eprintln!("[systap] error: fixed_device_lost");
                return Err(());
            }
            return Ok(());
        }
        if loopback.invalidated.is_some() {
            // Its event will not fire again: look for the new default soon.
            thread::sleep(INVALIDATED_POLL);
            continue;
        }
        let wait_started = Instant::now();
        // stellar:debt(perf) a silent recorded device keeps this wait for up to 2 s, so a move the monitor asked for waits for it (missed_secs ≈ 1 s in #408's sweep). upgrade: wake the loop when the target changes.
        let waited = loopback.client.event.wait_for_event(EVENT_TIMEOUT_MS);
        let wait_returned = Instant::now();
        // Not fatal: a silent stretch or a device period longer than the budget
        // both land here. wasapi reports a timeout and a failed wait as the same
        // error; how long the wait took tells them apart.
        let end = WaitEnd::classify(waited.is_ok(), wait_returned - wait_started);
        if let Err(e) = waited {
            eprintln!("[systap] waiting for audio event: {e}");
        }
        if let Some(pause) = end.backoff() {
            thread::sleep(pause);
        }
        waits.waited(end, wait_started, wait_returned, Instant::now());
    }
}

/// How long the capture thread is away from WASAPI per packet (from the read
/// to having queued it). With the writer on its own thread this stays far
/// below the capture buffer, whatever the reader does (#2493).
#[derive(Default)]
struct BusyStats {
    packets: u64,
    max: Duration,
}

impl BusyStats {
    fn record(&mut self, busy: Duration) {
        self.packets += 1;
        self.max = self.max.max(busy);
    }

    fn line(&self) -> String {
        format!(
            "[systap:stats] capture packets={} max_busy_ms={:.1}",
            self.packets,
            self.max.as_secs_f64() * 1000.0
        )
    }
}

/// How the last event wait ended.
#[derive(Clone, Copy, Debug, PartialEq)]
enum WaitEnd {
    Signaled,
    /// Returned after about the full timeout: nothing to read.
    Timeout,
    /// Returned early without the event: the wait itself failed.
    Failed,
}

/// A wait that returned without the event after at least this long ran its
/// budget: a timeout. Sooner means the wait itself failed.
const TIMEOUT_AFTER: Duration = Duration::from_millis(EVENT_TIMEOUT_MS as u64 * 9 / 10);
/// Pause after a failed wait, so a broken handle cannot spin the CPU.
const FAILED_WAIT_BACKOFF: Duration = Duration::from_millis(100);

impl WaitEnd {
    fn classify(signaled: bool, waited: Duration) -> WaitEnd {
        if signaled {
            WaitEnd::Signaled
        } else if waited >= TIMEOUT_AFTER {
            WaitEnd::Timeout
        } else {
            WaitEnd::Failed
        }
    }

    /// How long to pause before waiting again. Only a failed wait pauses: a
    /// timeout has already waited the whole budget, and pausing after it kept
    /// the loop away from WASAPI for 100 ms just when playback could resume —
    /// the 22 ms capture buffer overran and the start of the audio was lost
    /// (#2493, sweep 2026-10-21: S20 / S22 / S23 lost 58 / 78 / 8 ms).
    fn backoff(self) -> Option<Duration> {
        match self {
            WaitEnd::Signaled | WaitEnd::Timeout => None,
            WaitEnd::Failed => Some(FAILED_WAIT_BACKOFF),
        }
    }

    fn name(self) -> &'static str {
        match self {
            WaitEnd::Signaled => "signaled",
            WaitEnd::Timeout => "timeout",
            WaitEnd::Failed => "failed",
        }
    }
}

/// The waits and reads of the capture loop on one clock (measurement for
/// #2493): what the loop was doing just before a read, so a short loss when
/// playback resumes can be tied to a timeout, the sleep after it, or a late
/// read.
#[derive(Default)]
struct WaitStats {
    signaled: u64,
    timeouts: u64,
    failed: u64,
    slept: Duration,
    /// Longest time between two reads that returned a packet.
    max_read_gap: Duration,
    last_end: Option<WaitEnd>,
    /// When the last wait returned, and when the sleep after it ended.
    last_returned: Option<Instant>,
    last_resumed_loop: Option<Instant>,
    last_read: Option<Instant>,
    /// Time spent inside waits since the last read (several waits when they
    /// time out): how long the engine gave nothing to read.
    waited_since_read: Duration,
}

/// What `WaitStats::read` saw for one read.
struct ReadContext {
    /// The first read after a stretch without packets (a wait that timed out,
    /// or no read for over 200 ms).
    resumed: bool,
    since_read: Option<Duration>,
    last_end: Option<WaitEnd>,
    since_wait: Option<Duration>,
    slept: Option<Duration>,
    /// Time spent waiting for the engine since the previous read (zero for a
    /// read straight after another in the same drain).
    waited: Duration,
}

impl ReadContext {
    fn fields(&self) -> String {
        let ms = |d: Option<Duration>| {
            d.map_or_else(
                || "none".into(),
                |d| format!("{:.1}", d.as_secs_f64() * 1000.0),
            )
        };
        format!(
            "since_read_ms={} last_wait={} since_wait_ms={} slept_ms={}",
            ms(self.since_read),
            self.last_end.map_or("none", WaitEnd::name),
            ms(self.since_wait),
            ms(self.slept)
        )
    }
}

impl WaitStats {
    fn waited(&mut self, end: WaitEnd, started: Instant, returned: Instant, resumed_loop: Instant) {
        self.waited_since_read += returned - started;
        match end {
            WaitEnd::Signaled => self.signaled += 1,
            WaitEnd::Timeout => self.timeouts += 1,
            WaitEnd::Failed => self.failed += 1,
        }
        self.slept += resumed_loop - returned;
        self.last_end = Some(end);
        self.last_returned = Some(returned);
        self.last_resumed_loop = Some(resumed_loop);
    }

    fn read(&mut self, now: Instant) -> ReadContext {
        let since_read = self.last_read.map(|t| now - t);
        if let Some(gap) = since_read {
            self.max_read_gap = self.max_read_gap.max(gap);
        }
        self.last_read = Some(now);
        let resumed = self.last_end == Some(WaitEnd::Timeout)
            || since_read.is_some_and(|gap| gap > Duration::from_millis(200));
        let slept = match (self.last_returned, self.last_resumed_loop) {
            (Some(r), Some(l)) if l > r => Some(l - r),
            _ => None,
        };
        let context = ReadContext {
            resumed,
            since_read,
            last_end: self.last_end,
            since_wait: self.last_returned.map(|t| now - t),
            slept,
            waited: std::mem::take(&mut self.waited_since_read),
        };
        // The next read in the same drain has no wait before it.
        self.last_end = None;
        self.last_returned = None;
        self.last_resumed_loop = None;
        context
    }

    fn line(&self) -> String {
        format!(
            "[systap:stats] waits signaled={} timeouts={} failed={} slept_ms={:.0} max_read_gap_ms={:.1}",
            self.signaled,
            self.timeouts,
            self.failed,
            self.slept.as_secs_f64() * 1000.0,
            self.max_read_gap.as_secs_f64() * 1000.0
        )
    }
}

/// Write END1 after the queue (bounded by the stop deadline) and log how it went.
fn finish_outbox(outbox: Outbox) {
    let deadline = OutLimits::default().stop_deadline;
    let (finished, stats) = outbox.finish();
    if finished == Finished::TimedOut {
        eprintln!(
            "[systap] dropped: writer did not drain within {:.0}s (backlog_frames={} unsent_frames={}); END1 not sent",
            deadline.as_secs_f64(),
            stats.backlog_at_stop_frames,
            stats.unsent_frames
        );
    }
    eprintln!("{}", pcm_out::stats_line(finished, &stats));
}
fn wall_now() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs_f64()
}

/// Most attempts at a tight counter/wall-clock pairing before keeping the best.
const CALIBRATION_TRIES: usize = 5;
/// A pairing read within this (100-ns units, = 0.1 ms) is good enough.
const CALIBRATION_GOOD_WIDTH_100NS: u64 = 1_000;

/// Pair the performance counter with the wall clock, so packet positions (which
/// WASAPI reports on the performance counter, in 100-ns units) can be turned
/// into wall-clock times. The counter is read before and after the wall clock;
/// a slow pairing is retried a few times and the narrowest kept. Returns the
/// pairing and its width (100-ns units) for the log.
fn calibrate() -> (Calibration, u64) {
    use windows::Win32::System::Performance::{QueryPerformanceCounter, QueryPerformanceFrequency};
    let mut frequency = 0i64;
    // SAFETY: writes only the i64 it is given.
    unsafe {
        let _ = QueryPerformanceFrequency(&mut frequency);
    }
    let to_100ns =
        |count: i64| (count.max(0) as u128 * 10_000_000 / frequency.max(1) as u128) as u64;
    let read_counter = || {
        let mut count = 0i64;
        // SAFETY: writes only the i64 it is given.
        unsafe {
            let _ = QueryPerformanceCounter(&mut count);
        }
        to_100ns(count)
    };
    let mut best: Option<(Calibration, u64)> = None;
    for _ in 0..CALIBRATION_TRIES {
        let before = read_counter();
        let wall = wall_now();
        let after = read_counter();
        let candidate = Calibration::from_reads(before, wall, after);
        if best.is_none_or(|(_, width)| candidate.1 < width) {
            best = Some(candidate);
        }
        if candidate.1 <= CALIBRATION_GOOD_WIDTH_100NS {
            break;
        }
    }
    best.expect("at least one calibration attempt")
}

struct Client {
    capture: wasapi::AudioCaptureClient,
    event: wasapi::Handle,
    encoding: Encoding,
    channels: u16,
    sample_rate: u32,
    /// Buffer duration asked of Initialize (100-ns units).
    requested_buffer_hns: i64,
    default_period_hns: i64,
    min_period_hns: i64,
    /// What GetBufferSize reports after Initialize (frames), which may differ
    /// from what was asked.
    buffer_frames: Option<u32>,
    /// The `buffer fallback` line when the larger buffer was refused. The
    /// caller logs it once the device is open, so a device retried after
    /// failing does not repeat it (#3520).
    buffer_fallback: Option<String>,
    // Keeps the stream alive; dropping the client would stop capture.
    _audio_client: wasapi::AudioClient,
}

impl Client {
    /// The buffer actually granted, next to what was asked for (#2493).
    fn buffer_stats(&self) -> String {
        let actual = match self.buffer_frames {
            Some(frames) => format!(
                "{frames} ({:.1} ms)",
                f64::from(frames) * 1000.0 / f64::from(self.sample_rate.max(1))
            ),
            None => "unknown".to_string(),
        };
        format!(
            "[systap:stats] buffer requested_ms={:.1} actual_frames={actual} default_period_ms={:.1} min_period_ms={:.1} rate={} channels={} encoding={:?}",
            self.requested_buffer_hns as f64 / 10_000.0,
            self.default_period_hns as f64 / 10_000.0,
            self.min_period_hns as f64 / 10_000.0,
            self.sample_rate,
            self.channels,
            self.encoding,
        )
    }
}

/// Capture buffer asked of Initialize (100 ms, in 100-ns units) (#2493).
///
/// The engine sometimes writes several 10 ms periods at once; with the
/// engine's minimum buffer (22 ms measured) the excess was dropped as a short
/// gap (N × 480 − 1056 frames). Up to 7 periods at once were seen; 100 ms
/// holds 10. Measured on Windows 11: Initialize grants the requested size,
/// events still come every 10 ms, and packets are read no later than with
/// 22 ms. The Initialize remarks ask for 0 in shared event-driven mode
/// without saying what a non-zero value does, so a failure falls back to 0.
const REQUESTED_BUFFER_HNS: i64 = 1_000_000;

/// The larger buffer was refused and the stream was opened with 0 instead.
fn buffer_fallback_line(requested_hns: i64, reason: &str) -> String {
    format!(
        "[systap:stats] buffer fallback requested_ms={:.1} retried_ms=0.0 reason={reason}",
        requested_hns as f64 / 10_000.0
    )
}

/// How often the monitor reads the sessions' meters, and how many readings
/// (their highest) make one decision of the device to record (#408). A meter
/// read once a second could land in a pause between words.
const METER_EVERY: Duration = Duration::from_millis(250);
const METERS_PER_DECISION: u32 = 4;

/// The loudest audible session per playback device over one decision's
/// meters ([`device_peaks`]), read from `from` to `at`.
#[derive(Clone)]
struct Peaks {
    /// Counts up from 1 with each decision's meters.
    seq: u64,
    from: f64,
    at: f64,
    devices: Vec<(String, f32)>,
}

/// Observes the role defaults and the apps' sessions on another COM thread so
/// device queries cannot delay PCM reads, logs every change, and shares how
/// loud each device plays with the capture loop, whose [`Chooser`] decides
/// what to record (#3509, #408).
struct EndpointMonitor {
    stop: Arc<AtomicBool>,
    thread: Option<thread::JoinHandle<()>>,
    peaks: Arc<Mutex<Option<Peaks>>>,
}

impl EndpointMonitor {
    fn start(defaults: [Option<String>; 2]) -> Option<Self> {
        let stop = Arc::new(AtomicBool::new(false));
        let thread_stop = Arc::clone(&stop);
        let peaks = Arc::new(Mutex::new(None));
        let thread_peaks = Arc::clone(&peaks);
        let exclude_pid = std::process::id();
        let thread = thread::Builder::new()
            .name("systap-device-monitor".into())
            .spawn(move || {
                if let Err(e) = wasapi::initialize_mta().ok() {
                    eprintln!("[systap:device] monitor_error={e:?}");
                    return;
                }
                let enumerator = match DeviceEnumerator::new() {
                    Ok(enumerator) => enumerator,
                    Err(e) => {
                        eprintln!("[systap:device] monitor_error={e:?}");
                        return;
                    }
                };
                // Without it the recording stays on the device it started on.
                let sessions = endpoints::device_enumerator()
                    .inspect_err(|e| eprintln!("{}", follow_query_failed_line(e, None)))
                    .ok();
                let mut meters = PeakWindow::default();
                let mut meters_from = wall_now();
                let mut seq = 0u64;
                let mut meter_errors = Vec::new();
                let mut previous = defaults;
                let mut errors = [None, None];
                let mut tick = 0u32;
                while !thread_stop.load(Ordering::Acquire) {
                    thread::park_timeout(METER_EVERY);
                    if thread_stop.load(Ordering::Acquire) {
                        break;
                    }
                    if let Some(sessions) = &sessions {
                        let (readings, failed) = endpoints::session_peaks(sessions);
                        for (device, pid, peak) in &readings {
                            meters.observe(device, *pid, *peak);
                        }
                        // What could not be read, once per change: a device
                        // left out cannot be chosen.
                        if failed != meter_errors {
                            for reason in &failed {
                                eprintln!("{}", follow_query_failed_line(reason, Some(wall_now())));
                            }
                            meter_errors = failed;
                        }
                    }
                    tick = tick.wrapping_add(1);
                    if !tick.is_multiple_of(METERS_PER_DECISION) {
                        continue;
                    }
                    let now = wall_now();
                    seq += 1;
                    let read = Peaks {
                        seq,
                        from: meters_from,
                        at: now,
                        devices: device_peaks(meters.readings(), exclude_pid),
                    };
                    meters.clear();
                    meters_from = now;
                    if let Ok(mut peaks) = thread_peaks.lock() {
                        *peaks = Some(read);
                    }
                    for (index, role) in [Role::Console, Role::Communications].iter().enumerate() {
                        let result = enumerator
                            .get_default_device_for_role(&Direction::Render, role)
                            .and_then(|device| device.get_id())
                            .map_err(|e| e.to_string());
                        if let Some(line) = default_change_line(
                            *role,
                            &mut previous[index],
                            &mut errors[index],
                            result,
                            wall_now(),
                        ) {
                            eprintln!("{line}");
                        }
                    }
                }
            });
        let thread = match thread {
            Ok(thread) => thread,
            Err(error) => {
                eprintln!("[systap:device] monitor_error={error:?}");
                return None;
            }
        };
        Some(Self {
            stop,
            thread: Some(thread),
            peaks,
        })
    }

    /// The latest meters when newer than `seq` (the loop asks on every wake;
    /// only new meters are cloned). `0` asks for the latest.
    fn peaks_after(&self, seq: u64) -> Option<Peaks> {
        let peaks = self.peaks.lock().ok()?;
        peaks.as_ref().filter(|p| p.seq > seq).cloned()
    }
}

impl Drop for EndpointMonitor {
    fn drop(&mut self) {
        self.stop.store(true, Ordering::Release);
        if let Some(thread) = self.thread.take() {
            thread.thread().unpark();
            let _ = thread.join();
        }
    }
}

fn default_change_line(
    role: Role,
    previous: &mut Option<String>,
    last_error: &mut Option<String>,
    result: Result<String, String>,
    at_unix: f64,
) -> Option<String> {
    match result {
        Ok(id) => {
            *last_error = None;
            let line = match previous.as_ref() {
                Some(old) if old != &id => Some(format!(
                    "[systap:device] default_changed role={role} old_id={old:?} new_id={id:?} at_unix={at_unix:.3}"
                )),
                None => Some(format!(
                    "[systap:device] default_observed role={role} id={id:?} at_unix={at_unix:.3}"
                )),
                _ => None,
            };
            *previous = Some(id);
            line
        }
        Err(error) => {
            if last_error.as_ref() == Some(&error) {
                return None;
            }
            *last_error = Some(error.clone());
            Some(format!(
                "[systap:device] default_query_failed role={role} reason={error:?} at_unix={at_unix:.3}"
            ))
        }
    }
}

/// What [`setup`] opened.
struct Started {
    enumerator: DeviceEnumerator,
    loopback: Loopback,
    /// What the saving path records next, as it follows the apps' sound from
    /// device to device; `None` for the STT path.
    chooser: Option<Chooser>,
    /// The default ids for the monitor (console, communications).
    defaults: [Option<String>; 2],
}

/// COM, the device enumerator, and what is recorded first. The saving path
/// records the device the apps' sound is on, else the console default (#408);
/// the STT path keeps the console default.
fn setup(saving: bool, fixed: Option<&str>) -> Result<Started, String> {
    wasapi::initialize_mta()
        .ok()
        .map_err(|e| format!("COM initialization failed: {e}"))?;

    let enumerator =
        DeviceEnumerator::new().map_err(|e| format!("device enumeration failed: {e}"))?;
    let console_id = default_id(&enumerator, &Role::Console);
    let communications_id = default_id(&enumerator, &Role::Communications);
    let (device, selected_id, selection, loopback) = if let Some(id) = fixed {
        let device = endpoints::device_by_id(id).map_err(|e| format!("fixed_device_lost: {e}"))?;
        if device.get_direction() != Direction::Render {
            return Err("fixed_device_lost: not a playback device".into());
        }
        let stream =
            Loopback::open(&device, None).map_err(|e| format!("fixed_device_lost: {e}"))?;
        (
            device,
            Ok(id.to_owned()),
            "follow=fixed reason=user".into(),
            Some(stream),
        )
    } else if saving {
        let (readings, failed) = match endpoints::device_enumerator() {
            Ok(sessions) => endpoints::session_peaks(&sessions),
            Err(e) => (Vec::new(), vec![e]),
        };
        for reason in &failed {
            eprintln!("{}", follow_query_failed_line(reason, None));
        }
        let peaks = device_peaks(
            readings
                .iter()
                .map(|(device, pid, peak)| (device.as_str(), *pid, *peak)),
            std::process::id(),
        );
        let console = console_id.as_ref().ok().map(String::as_str);
        let mut open_failed = Vec::new();
        let mut opened = None;
        for (id, reason) in Chooser::start(&peaks, console) {
            match endpoints::device_by_id(&id)
                .and_then(|device| Loopback::open(&device, None).map(|loopback| (device, loopback)))
            {
                Ok((device, loopback)) => {
                    opened = Some((device, id, reason, loopback));
                    break;
                }
                Err(e) => open_failed.push(format!("{id}: {e}")),
            }
        }
        let Some((device, id, reason, loopback)) = opened else {
            return Err(format!(
                "no playback device could be opened: {}",
                if open_failed.is_empty() {
                    format!(
                        "no default Console playback device ({})",
                        console_id.clone().err().unwrap_or_default()
                    )
                } else {
                    open_failed.join("; ")
                }
            ));
        };
        let mut selection = format!("follow=sessions reason={}", reason.name());
        if !open_failed.is_empty() {
            selection.push_str(&format!(" open_failed={:?}", open_failed.join("; ")));
        }
        (device, Ok(id), selection, Some(loopback))
    } else {
        let role = Role::Console;
        let device = enumerator
            .get_default_device_for_role(&Direction::Render, &role)
            .map_err(|e| format!("no default {role} playback device: {e}"))?;
        let id = device.get_id().map_err(|e| e.to_string());
        (device, id, format!("role={role}"), None)
    };
    let selected_name = device.get_friendlyname().map_err(|e| e.to_string());
    let name_field = diagnostic_field("name", &selected_name);
    eprintln!(
        "[systap:device] selected {selection} {} {name_field}",
        diagnostic_field("id", &selected_id),
    );
    if saving {
        eprintln!(
            "{}",
            target_line(
                &name_field,
                selected_id.as_deref().unwrap_or_default(),
                fixed.is_some()
            )
        );
    }
    log_defaults(&console_id, &communications_id);
    let loopback = match loopback {
        Some(loopback) => loopback,
        None => Loopback::open(&device, None)?,
    };
    if let Some(line) = &loopback.client.buffer_fallback {
        eprintln!("{line}");
    }
    Ok(Started {
        enumerator,
        loopback,
        chooser: (saving && fixed.is_none()).then(|| Chooser::new(selected_id.unwrap_or_default())),
        defaults: [console_id.ok(), communications_id.ok()],
    })
}

/// Windows' console and communications defaults at start, for the log, with
/// their names (#345: an id alone cannot tell a headset from the speakers).
fn log_defaults(console_id: &Result<String, String>, communications_id: &Result<String, String>) {
    for (role, id) in [
        (Role::Console, console_id),
        (Role::Communications, communications_id),
    ] {
        let name = id.clone().and_then(|id| {
            endpoints::device_by_id(&id)
                .and_then(|device| device.get_friendlyname().map_err(|e| e.to_string()))
        });
        eprintln!(
            "[systap:device] default role={role} {} {}",
            diagnostic_field("id", id),
            diagnostic_field("name", &name)
        );
    }
}

/// One device's loopback stream, for as long as the capture listens to it
/// (#3509): the client, and the conversion of its samples to the recording's
/// rate.
struct Loopback {
    client: Client,
    converter: RateConverter,
    /// When the endpoint went away (a headset was unplugged): not read again,
    /// and the capture moves to another device (#3520, #408).
    invalidated: Option<f64>,
}

impl Loopback {
    /// `stream_rate` is the recording's rate when moving to this device
    /// mid-recording; `None` for the first device, whose rate the recording
    /// takes.
    fn open(device: &wasapi::Device, stream_rate: Option<u32>) -> Result<Loopback, String> {
        let client = open_client(device)?;
        let to = stream_rate.unwrap_or(client.sample_rate);
        Ok(Loopback {
            converter: RateConverter::new(client.sample_rate, to),
            client,
            invalidated: None,
        })
    }

    /// Open the device with this id mid-recording. Returns its name field for
    /// the log.
    fn open_id(id: &str, stream_rate: u32) -> Result<(Loopback, String), String> {
        let device =
            endpoints::device_by_id(id).map_err(|e| format!("device lookup failed: {e}"))?;
        let name = device.get_friendlyname().map_err(|e| e.to_string());
        let loopback = Loopback::open(&device, Some(stream_rate))?;
        Ok((loopback, diagnostic_field("name", &name)))
    }
}

/// Open `device`'s loopback in its own mix format and start it.
fn open_client(device: &wasapi::Device) -> Result<Client, String> {
    // Loopback = capture *from* the render endpoint. The direction mismatch
    // below is what makes wasapi set AUDCLNT_STREAMFLAGS_LOOPBACK.
    let new_client = || {
        device
            .get_iaudioclient()
            .map_err(|e| format!("could not open audio client: {e}"))
    };
    let audio_client = new_client()?;
    let format = audio_client
        .get_mixformat()
        .map_err(|e| format!("could not read mix format: {e}"))?;
    let channels = format.get_nchannels();
    let sample_rate = format.get_samplespersec();
    let bits = format.get_bitspersample();
    let sample_type = format
        .get_subformat()
        .map_err(|e| format!("could not read mix sample format: {e}"))?;
    let encoding = match (sample_type, bits) {
        (SampleType::Float, 32) => Encoding::F32,
        (SampleType::Int, 16) => Encoding::I16,
        _ => {
            return Err(format!(
                "unsupported mix format: {sample_type:?} {bits}-bit"
            ))
        }
    };
    let (default_period, min_period) = audio_client
        .get_device_period()
        .map_err(|e| format!("could not read device period: {e}"))?;
    start_client(
        audio_client,
        new_client,
        Opening {
            format,
            encoding,
            channels,
            sample_rate,
            default_period_hns: default_period,
            min_period_hns: min_period,
        },
    )
}

/// How [`start_client`] initializes a loopback client.
struct Opening {
    format: WaveFormat,
    encoding: Encoding,
    channels: u16,
    sample_rate: u32,
    default_period_hns: i64,
    min_period_hns: i64,
}

/// Initialize `audio_client` for event-driven shared loopback capture and
/// start it. `new_client` makes a fresh one for the retry with the engine's
/// default buffer.
fn start_client(
    mut audio_client: wasapi::AudioClient,
    new_client: impl Fn() -> Result<wasapi::AudioClient, String>,
    opening: Opening,
) -> Result<Client, String> {
    let initialize = |client: &mut wasapi::AudioClient, buffer_duration_hns: i64| {
        client
            .initialize_client(
                &opening.format,
                &Direction::Capture,
                &StreamMode::EventsShared {
                    autoconvert: false,
                    buffer_duration_hns,
                },
            )
            .map_err(|e| e.to_string())
    };
    let mut buffer_fallback = None;
    let requested_buffer_hns = match initialize(&mut audio_client, REQUESTED_BUFFER_HNS) {
        Ok(()) => REQUESTED_BUFFER_HNS,
        Err(first) => {
            // A client whose Initialize failed is not reused; a fresh one
            // gets the documented 0 (the engine's minimum, 22 ms measured).
            buffer_fallback = Some(buffer_fallback_line(REQUESTED_BUFFER_HNS, &first));
            audio_client = new_client()?;
            initialize(&mut audio_client, 0).map_err(|e| {
                format!(
                    "loopback initialization failed: {e} (after {first} with the larger buffer)"
                )
            })?;
            0
        }
    };

    let event = audio_client
        .set_get_eventhandle()
        .map_err(|e| format!("could not create audio event: {e}"))?;
    let capture = audio_client
        .get_audiocaptureclient()
        .map_err(|e| format!("could not open capture client: {e}"))?;
    let buffer_frames = audio_client.get_buffer_size().ok();
    audio_client
        .start_stream()
        .map_err(|e| format!("could not start loopback stream: {e}"))?;

    Ok(Client {
        capture,
        event,
        encoding: opening.encoding,
        channels: opening.channels,
        sample_rate: opening.sample_rate,
        requested_buffer_hns,
        default_period_hns: opening.default_period_hns,
        min_period_hns: opening.min_period_hns,
        buffer_frames,
        buffer_fallback,
        _audio_client: audio_client,
    })
}

/// A read from `source` failed. When the capture follows a device (the saving
/// path, #3509), the endpoint going away is recorded once under the
/// device prefix and the capture moves on (#3520);
/// anything else is a loss: "dropped" is what the reader counts as incomplete
/// capture (SystemPCMCapture._diagnostic), whatever the error says.
fn read_failed(
    saving: bool,
    source: &mut Loopback,
    id: &str,
    what: &str,
    error: &wasapi::WasapiError,
) {
    let code = match error {
        wasapi::WasapiError::Windows(e) => Some(e.code().0),
        _ => None,
    };
    if saving && is_device_invalidated(code) {
        let at = wall_now();
        source.invalidated = Some(at);
        eprintln!("{}", invalidated_line(id, &format!("{what}: {error}"), at));
    } else {
        eprintln!("[systap] dropped: {what}: {error}");
    }
}

/// The id of Windows' default playback device for `role` right now.
fn default_id(enumerator: &DeviceEnumerator, role: &Role) -> Result<String, String> {
    enumerator
        .get_default_device_for_role(&Direction::Render, role)
        .and_then(|device| device.get_id())
        .map_err(|e| e.to_string())
}

fn diagnostic_field(name: &str, value: &Result<String, String>) -> String {
    match value {
        Ok(value) => format!("{name}={value:?}"),
        Err(error) => format!("{name}_error={error:?}"),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn endpoint_change_is_logged_once_and_query_failure_keeps_the_last_id() {
        let mut previous = Some("speaker-a".to_string());
        let mut error = None;
        assert!(default_change_line(
            Role::Console,
            &mut previous,
            &mut error,
            Ok("speaker-a".into()),
            10.0
        )
        .is_none());
        let change = default_change_line(
            Role::Console,
            &mut previous,
            &mut error,
            Ok("speaker-b".into()),
            11.0,
        )
        .unwrap();
        assert!(change
            .contains("role=Console old_id=\"speaker-a\" new_id=\"speaker-b\" at_unix=11.000"));
        assert!(default_change_line(
            Role::Console,
            &mut previous,
            &mut error,
            Ok("speaker-b".into()),
            12.0
        )
        .is_none());
        let failure = default_change_line(
            Role::Console,
            &mut previous,
            &mut error,
            Err("device unavailable".into()),
            13.0,
        )
        .unwrap();
        assert!(failure.contains("default_query_failed role=Console"));
        assert!(default_change_line(
            Role::Console,
            &mut previous,
            &mut error,
            Err("device unavailable".into()),
            14.0
        )
        .is_none());
        let recovered = default_change_line(
            Role::Console,
            &mut previous,
            &mut error,
            Ok("speaker-c".into()),
            15.0,
        )
        .unwrap();
        assert!(recovered.contains("old_id=\"speaker-b\" new_id=\"speaker-c\""));
    }

    #[test]
    fn endpoint_that_was_unavailable_at_start_is_reported_when_observed() {
        let mut previous = None;
        let mut error = None;
        let line = default_change_line(
            Role::Communications,
            &mut previous,
            &mut error,
            Ok("headset-b".into()),
            20.0,
        )
        .unwrap();
        assert!(
            line.contains("default_observed role=Communications id=\"headset-b\" at_unix=20.000")
        );
        assert!(default_change_line(
            Role::Communications,
            &mut previous,
            &mut error,
            Ok("headset-b".into()),
            21.0,
        )
        .is_none());
    }

    #[test]
    fn endpoint_diagnostics_escape_names_and_report_lookup_failure() {
        assert_eq!(
            diagnostic_field("name", &Ok("Speakers\nA".into())),
            "name=\"Speakers\\nA\""
        );
        assert_eq!(
            diagnostic_field("id", &Err("not found".into())),
            "id_error=\"not found\""
        );
    }

    fn at(base: Instant, ms: u64) -> Instant {
        base + Duration::from_millis(ms)
    }

    fn ms(n: u64) -> Duration {
        Duration::from_millis(n)
    }

    // A wait that ran its whole budget is a timeout; one that came back at
    // once is a failed wait. Both are the same error from wasapi. The line is
    // 90% of the 2 s budget (1.8 s).
    #[test]
    fn a_wait_is_a_timeout_or_a_failure_by_how_long_it_took() {
        assert_eq!(WaitEnd::classify(false, ms(2_000)), WaitEnd::Timeout);
        assert_eq!(WaitEnd::classify(false, ms(2_150)), WaitEnd::Timeout);
        assert_eq!(WaitEnd::classify(false, ms(1_800)), WaitEnd::Timeout);
        assert_eq!(WaitEnd::classify(false, ms(1_799)), WaitEnd::Failed);
        assert_eq!(WaitEnd::classify(false, ms(0)), WaitEnd::Failed);
        assert_eq!(WaitEnd::classify(true, ms(5)), WaitEnd::Signaled);
        assert_eq!(WaitEnd::classify(true, ms(2_000)), WaitEnd::Signaled);
    }

    // The 2026-10-21 sweep (sweep-20261021-154426): after every real timeout
    // the loop slept 100 ms, and playback that started then lost its first
    // 8-78 ms (S20, S22, S23). A real timeout already waited 2 s, so there is
    // nothing to spin on: wait again at once.
    #[test]
    fn no_pause_after_a_real_timeout() {
        assert_eq!(WaitEnd::Timeout.backoff(), None);
        assert_eq!(WaitEnd::classify(false, ms(1_800)).backoff(), None);
    }

    // A wait that fails at once would spin the CPU: keep the pause.
    #[test]
    fn pause_after_a_wait_that_failed_at_once() {
        assert_eq!(WaitEnd::Failed.backoff(), Some(ms(100)));
        assert_eq!(WaitEnd::classify(false, ms(1_799)).backoff(), Some(ms(100)));
        assert_eq!(WaitEnd::Signaled.backoff(), None);
    }

    #[test]
    fn waits_are_counted_with_the_time_slept() {
        let base = Instant::now();
        let mut waits = WaitStats::default();
        waits.waited(WaitEnd::Timeout, base, at(base, 2_000), at(base, 2_000));
        waits.waited(
            WaitEnd::Failed,
            at(base, 3_000),
            at(base, 3_001),
            at(base, 3_101),
        );
        waits.waited(
            WaitEnd::Signaled,
            at(base, 3_101),
            at(base, 4_010),
            at(base, 4_010),
        );
        assert_eq!((waits.signaled, waits.timeouts, waits.failed), (1, 1, 1));
        assert_eq!(waits.slept, ms(100));
    }

    // The first read after a timeout is a resume: it says when the wait
    // returned. A timeout no longer pauses (see `no_pause_after_a_real_timeout`),
    // so nothing was slept.
    #[test]
    fn the_read_after_a_timeout_is_a_resume_with_no_sleep() {
        let base = Instant::now();
        let mut waits = WaitStats::default();
        waits.read(base);
        waits.waited(
            WaitEnd::Timeout,
            at(base, 10),
            at(base, 2_010),
            at(base, 2_010),
        );
        let first = waits.read(at(base, 2_012));
        assert!(first.resumed);
        assert_eq!(first.last_end, Some(WaitEnd::Timeout));
        assert_eq!(first.slept, None);
        assert_eq!(first.since_wait, Some(ms(2)));
        assert_eq!(
            first.fields(),
            "since_read_ms=2012.0 last_wait=timeout since_wait_ms=2.0 slept_ms=none"
        );
    }

    // After a failed wait the loop pauses; the next read carries that pause,
    // and later reads in the same drain do not.
    #[test]
    fn the_read_after_a_failed_wait_carries_the_pause_before_it() {
        let base = Instant::now();
        let mut waits = WaitStats::default();
        waits.read(base);
        waits.waited(
            WaitEnd::Failed,
            at(base, 2_000),
            at(base, 2_010),
            at(base, 2_110),
        );
        let first = waits.read(at(base, 2_112));
        assert!(first.resumed);
        assert_eq!(first.last_end, Some(WaitEnd::Failed));
        assert_eq!(first.slept, Some(ms(100)));
        assert_eq!(first.since_wait, Some(ms(102)));
        assert_eq!(first.since_read, Some(ms(2_112)));
        assert_eq!(
            first.fields(),
            "since_read_ms=2112.0 last_wait=failed since_wait_ms=102.0 slept_ms=100.0"
        );
        let next = waits.read(at(base, 2_113));
        assert!(!next.resumed);
        assert_eq!(next.last_end, None);
        assert_eq!(waits.max_read_gap, Duration::from_millis(2_112));
    }

    // The time spent waiting adds up over the timeouts before a read (what
    // tells "nothing was played" from a loss, PR #2696 review), and the next
    // read in the same drain has waited nothing.
    #[test]
    fn the_wait_before_a_read_adds_up_over_timeouts() {
        let base = Instant::now();
        let mut waits = WaitStats::default();
        waits.read(base);
        waits.waited(
            WaitEnd::Timeout,
            at(base, 1),
            at(base, 2_001),
            at(base, 2_001),
        );
        waits.waited(
            WaitEnd::Signaled,
            at(base, 2_001),
            at(base, 2_500),
            at(base, 2_500),
        );
        let first = waits.read(at(base, 2_501));
        assert_eq!(first.waited, ms(2_499));
        assert_eq!(waits.read(at(base, 2_502)).waited, Duration::ZERO);
    }

    #[test]
    fn steady_reads_after_signaled_waits_are_not_resumes() {
        let base = Instant::now();
        let mut waits = WaitStats::default();
        waits.read(base);
        waits.waited(WaitEnd::Signaled, base, at(base, 10), at(base, 10));
        let read = waits.read(at(base, 10));
        assert!(!read.resumed);
        assert_eq!(read.slept, None);
    }

    // The same string is in tests/commands/test_shepherd_pcm_capture.py: a
    // refused buffer is a stats line, not a loss, even when the reason reads
    // like an error.
    #[test]
    fn a_refused_buffer_is_a_stats_line() {
        assert_eq!(REQUESTED_BUFFER_HNS, 1_000_000);
        assert_eq!(
            buffer_fallback_line(REQUESTED_BUFFER_HNS, "Windows error 0x88890019"),
            "[systap:stats] buffer fallback requested_ms=100.0 retried_ms=0.0 reason=Windows error 0x88890019"
        );
    }
}
