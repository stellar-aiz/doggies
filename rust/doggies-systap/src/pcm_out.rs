//! Writing PCM1 for the saving path (#2493).
//!
//! The capture thread hands what to write — captured audio, and silence as a
//! list of chunks — to an [`Outbox`]; the outbox turns it into PCM1 on the
//! writer it was given. Sequence numbers, end times and bytes are exactly what
//! the capture loop has always written; only who does the writing moves.
//!
//! Why a thread of its own: writing a long fill (118 s of silence is 22.65 MB)
//! to a reader that takes ~25-31 ms/MB kept the capture thread away from
//! WASAPI for over half a second, and the 22 ms capture buffer overran — real
//! audio was lost right after every long silence (2026-10-21 recordings). Now
//! `send` only queues and never waits for the reader; the writer thread writes.
//!
//! - Silence is queued as the timeline's chunks, never as samples: the writer
//!   writes the zeros chunk by chunk.
//! - Captured audio waiting to be written is capped
//!   ([`OutLimits::max_backlog_frames`]), and so is the number of messages
//!   ([`OutLimits::max_queue_messages`]). A send that does not fit puts the
//!   outbox in the stalled state ([`Stall`]): until captured audio fits again,
//!   packets go as the same length of silence — the time axis stays — and all
//!   silence is deferred as one run. The outbox reports entering and leaving
//!   it on stderr.
//! - A write failure is seen by the caller ([`Outbox::failed`]); frames that
//!   were never written are counted as unsent, never as sent.
//! - [`Outbox::finish`] writes END1 after everything queued before it, and
//!   gives up at [`OutLimits::stop_deadline`] (shorter than the reader's 10 s)
//!   without END1, so the reader sees an incomplete capture.

use std::io::Write;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::mpsc::{channel, Receiver, RecvTimeoutError, Sender};
use std::sync::{Arc, Mutex};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};

use crate::timeline::{Chunk, Placement};

/// One thing to write, in order.
#[derive(Clone, Debug, PartialEq)]
pub enum Out {
    /// A captured packet (released held audio is sent one packet at a time).
    Audio { samples: Vec<f32>, end_secs: f64 },
    /// Silence, as the timeline cut it (each chunk at most one second). No
    /// samples are carried: the writer writes the zeros.
    Silence { chunks: Vec<Chunk> },
}

impl Out {
    fn frames(&self) -> u64 {
        match self {
            Out::Audio { samples, .. } => samples.len() as u64,
            Out::Silence { chunks } => chunks.iter().map(|c| u64::from(c.frames)).sum(),
        }
    }
}

#[derive(Clone, Copy, Debug)]
pub struct OutLimits {
    /// Most captured (not silent) frames waiting to be written. Beyond it a
    /// packet's samples are dropped and the same length of silence is sent, so
    /// the time axis stays and the loss is reported.
    pub max_backlog_frames: u64,
    /// How long `finish` waits for the writer to drain before giving up
    /// without END1 (shorter than the reader's 10 s).
    pub stop_deadline: Duration,
}

impl Default for OutLimits {
    fn default() -> Self {
        OutLimits {
            max_backlog_frames: 120 * 48_000,
            stop_deadline: Duration::from_secs(9),
        }
    }
}

impl OutLimits {
    /// Most messages waiting in the queue (#2744): twice the backlog in 10 ms
    /// packets, so it is reached only when the reader has stopped. Not a limit
    /// of its own: it follows the backlog.
    pub fn max_queue_messages(&self, sample_rate: u32) -> u64 {
        2 * self.max_backlog_frames / u64::from((sample_rate / 100).max(1))
    }
}

/// What happened to one `send`.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Sent {
    Queued,
    /// Not queued: the outbox is stalled ([`Stall`]). Captured audio went as
    /// silence; silence joined the deferred run.
    Deferred,
    /// The writer has failed; nothing more will be written.
    WriterFailed,
}

/// The stalled state (#2744): a send found no room — the captured-audio
/// backlog or the message limit was reached, so the reader has stopped
/// keeping up. From then nothing is queued: captured packets go as the same
/// length of silence, and all silence (those and the fills between them)
/// gathers here as one run instead of a message per packet, so the queue
/// cannot grow while the reader is away. It ends at the first captured packet
/// that fits again (or at `finish`): the run is queued as one message, then
/// that packet. Silence alone never ends it, so the state does not flicker
/// while the backlog is still full.
///
/// The run cannot be capped by dropping: silence keeps the time axis, and the
/// reader places frames back to back. It costs one chunk (16 bytes) per second
/// of continuous silence — about 58 KB for an hour with the reader away — plus
/// one per jump in time.
struct Stall {
    since: Instant,
    deferred: Vec<Chunk>,
    deferred_frames: u64,
    replaced_frames: u64,
}

/// Totals for the log. `audio_frames` / `silence_frames` count only what was
/// written; what was queued but never written is `unsent_frames`.
#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct OutStats {
    pub messages: u64,
    pub audio_frames: u64,
    pub silence_frames: u64,
    pub replaced_frames: u64,
    pub unsent_frames: u64,
    pub max_write_ms: f64,
    /// Longest wait between queuing a message and having written it.
    pub max_lag_ms: f64,
    pub max_backlog_frames: u64,
    /// Frames (captured and silent) still to write when `finish` was called.
    pub backlog_at_stop_frames: u64,
    /// Most messages waiting in the queue at once (#2744: bounded).
    pub max_queue_messages: u64,
    /// Times the outbox stalled ([`Stall`]).
    pub stalls: u64,
    /// Longest run of silence deferred while stalled.
    pub max_deferred_frames: u64,
    /// From `finish` until END1 was written (or the deadline).
    pub drain_ms: f64,
}

/// How `finish` ended.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Finished {
    /// Everything was written, then END1.
    Ended,
    /// The writer failed; END1 was not written.
    WriterFailed,
    /// The writer did not drain within the deadline; END1 was not written.
    TimedOut,
}

/// PCM1 for one packet: magic, rate, frame count, sequence, end time, Float32LE.
pub fn encode_pcm1(sample_rate: u32, sequence: u64, samples: &[f32], end_secs: f64) -> Vec<u8> {
    let mut packet = Vec::with_capacity(28 + samples.len() * 4);
    packet.extend_from_slice(b"PCM1");
    packet.extend_from_slice(&sample_rate.to_le_bytes());
    packet.extend_from_slice(&(samples.len() as u32).to_le_bytes());
    packet.extend_from_slice(&sequence.to_le_bytes());
    packet.extend_from_slice(&end_secs.to_le_bytes());
    for sample in samples {
        packet.extend_from_slice(&sample.to_le_bytes());
    }
    packet
}

/// What the capture thread puts on the queue for one placement, in the order
/// the capture loop has always written it: the silence before the packet, then
/// the packet.
pub fn placement_outs(placement: &Placement, packet: Vec<f32>) -> Vec<Out> {
    let mut outs = Vec::with_capacity(2);
    if !placement.fill.is_empty() {
        outs.push(Out::Silence {
            chunks: placement.fill.clone(),
        });
    }
    outs.push(Out::Audio {
        samples: packet,
        end_secs: placement.packet_end,
    });
    outs
}

/// The line `finish` leaves in the log.
pub fn stats_line(finished: Finished, stats: &OutStats) -> String {
    let finished = match finished {
        Finished::Ended => "ended",
        Finished::WriterFailed => "writer_failed",
        Finished::TimedOut => "timed_out",
    };
    format!(
        "[systap:stats] writer finished={finished} messages={} audio_frames={} silence_frames={} \
         replaced_frames={} unsent_frames={} max_write_ms={:.1} max_lag_ms={:.1} max_backlog_frames={} \
         backlog_at_stop_frames={} max_queue_messages={} stalls={} max_deferred_frames={} drain_ms={:.1}",
        stats.messages,
        stats.audio_frames,
        stats.silence_frames,
        stats.replaced_frames,
        stats.unsent_frames,
        stats.max_write_ms,
        stats.max_lag_ms,
        stats.max_backlog_frames,
        stats.backlog_at_stop_frames,
        stats.max_queue_messages,
        stats.stalls,
        stats.max_deferred_frames,
        stats.drain_ms,
    )
}

/// Whether a send fits under `limit` queued messages: it queues its own
/// message, and first the deferred run of silence when there is one. (Only
/// the run queued at stop may go one past the limit, before END1.)
fn has_room(queued: u64, deferred_run: bool, limit: u64) -> bool {
    queued + 1 + u64::from(deferred_run) <= limit
}

/// The line when the outbox stalls. Not "dropped": nothing is lost yet.
fn stalled_line(
    queued_messages: u64,
    backlog_frames: u64,
    limits: &OutLimits,
    rate: u32,
) -> String {
    format!(
        "[systap:stats] writer stalled queued_messages={queued_messages} backlog_frames={backlog_frames} \
         (limits {} messages, {} frames); nothing more is queued until captured audio fits",
        limits.max_queue_messages(rate),
        limits.max_backlog_frames
    )
}

/// The line at the first captured packet sent as silence in a stall: makes
/// the reader count the capture as incomplete.
fn replacing_line(limits: &OutLimits, rate: u32) -> String {
    format!(
        "[systap] dropped: writer backlog over {} frames or {} messages; captured audio is sent as silence until it drains",
        limits.max_backlog_frames,
        limits.max_queue_messages(rate)
    )
}

/// The lines when a stall ends: when captured audio fit again, or at stop.
fn resumed_lines(stall: &Stall, at_stop: bool) -> Vec<String> {
    let mut lines = vec![format!(
        "[systap:stats] writer resumed{} after_ms={:.0} deferred_frames={} replaced_frames={}",
        if at_stop { " at stop" } else { "" },
        stall.since.elapsed().as_secs_f64() * 1000.0,
        stall.deferred_frames,
        stall.replaced_frames
    )];
    if stall.replaced_frames > 0 && !at_stop {
        lines.push(format!(
            "[systap] dropped: writer backlog drained; {} captured frames were sent as silence",
            stall.replaced_frames
        ));
    }
    lines
}

/// A write of silence this long or longer gets its own line (it is what used
/// to keep the capture thread away from WASAPI).
const LOGGED_WRITE_MS: f64 = 10.0;

enum Msg {
    Out(Out, Instant),
    End,
}

/// What both threads see.
#[derive(Default)]
struct Shared {
    failed: AtomicBool,
    /// Set when `finish` gave up: the writer stops and never writes END1.
    abandoned: AtomicBool,
    /// Captured frames queued and not yet written (the capped backlog).
    audio_backlog: AtomicU64,
    /// All frames queued and not yet written (for the stop line).
    all_backlog: AtomicU64,
    /// Messages queued and not yet taken by the writer.
    queued_messages: AtomicU64,
    stats: Mutex<OutStats>,
}

impl Shared {
    fn stats(&self) -> std::sync::MutexGuard<'_, OutStats> {
        self.stats.lock().unwrap_or_else(|e| e.into_inner())
    }
}

/// The capture side of the writer thread.
pub struct Outbox {
    tx: Option<Sender<Msg>>,
    done: Receiver<Finished>,
    shared: Arc<Shared>,
    writer: Option<JoinHandle<()>>,
    limits: OutLimits,
    sample_rate: u32,
    /// Set while stalled; the one place that state lives.
    stall: Option<Stall>,
    /// Where the stall lines go (stderr; a test keeps them).
    report: Box<dyn FnMut(String)>,
}

impl Outbox {
    pub fn start<W: Write + Send + 'static>(
        writer: W,
        sample_rate: u32,
        limits: OutLimits,
    ) -> Self {
        Self::start_reporting(writer, sample_rate, limits, |line| eprintln!("{line}"))
    }

    fn start_reporting<W: Write + Send + 'static>(
        writer: W,
        sample_rate: u32,
        limits: OutLimits,
        report: impl FnMut(String) + 'static,
    ) -> Self {
        let (tx, rx) = channel();
        let (done_tx, done) = channel();
        let shared = Arc::new(Shared::default());
        let thread_shared = Arc::clone(&shared);
        let handle = thread::Builder::new()
            .name("systap-pcm-writer".into())
            .spawn(move || {
                let finished = run_writer(writer, sample_rate, &rx, &thread_shared);
                let _ = done_tx.send(finished);
            })
            .ok();
        if handle.is_none() {
            shared.failed.store(true, Ordering::Release);
        }
        Outbox {
            tx: Some(tx),
            done,
            shared,
            writer: handle,
            limits,
            sample_rate,
            stall: None,
            report: Box::new(report),
        }
    }

    pub fn failed(&self) -> bool {
        self.shared.failed.load(Ordering::Acquire)
    }

    /// Queue `out`, or defer it while stalled ([`Stall`]). Never waits for the
    /// reader.
    pub fn send(&mut self, out: Out) -> Sent {
        let frames = out.frames();
        if self.failed() {
            self.drop_deferred();
            self.shared.stats().unsent_frames += frames;
            return Sent::WriterFailed;
        }
        let queued = self.shared.queued_messages.load(Ordering::Acquire);
        let backlog = self.shared.audio_backlog.load(Ordering::Acquire);
        let has_run = self.stall.as_ref().is_some_and(|s| !s.deferred.is_empty());
        let room = has_room(
            queued,
            has_run,
            self.limits.max_queue_messages(self.sample_rate),
        );
        let fits = match &out {
            Out::Audio { .. } => room && backlog + frames <= self.limits.max_backlog_frames,
            // Silence never ends a stall (see `Stall`).
            Out::Silence { .. } => room && self.stall.is_none(),
        };
        if fits {
            if let Some(stall) = self.stall.take() {
                for line in resumed_lines(&stall, false) {
                    (self.report)(line);
                }
                if !self.queue_deferred(stall.deferred) {
                    // The writer is gone: this message cannot follow the run.
                    self.shared.stats().unsent_frames += frames;
                    return Sent::WriterFailed;
                }
            }
            return if self.queue(out) {
                Sent::Queued
            } else {
                Sent::WriterFailed
            };
        }
        if self.stall.is_none() {
            (self.report)(stalled_line(
                queued,
                backlog,
                &self.limits,
                self.sample_rate,
            ));
            self.shared.stats().stalls += 1;
            self.stall = Some(Stall {
                since: Instant::now(),
                deferred: Vec::new(),
                deferred_frames: 0,
                replaced_frames: 0,
            });
        }
        match out {
            Out::Audio { samples, end_secs } => {
                if self.stall.as_ref().is_some_and(|s| s.replaced_frames == 0) {
                    (self.report)(replacing_line(&self.limits, self.sample_rate));
                }
                self.shared.stats().replaced_frames += frames;
                if let Some(stall) = self.stall.as_mut() {
                    stall.replaced_frames += frames;
                }
                self.defer(Chunk {
                    frames: samples.len() as u32,
                    end_secs,
                });
            }
            Out::Silence { chunks } => {
                for chunk in chunks {
                    self.defer(chunk);
                }
            }
        }
        Sent::Deferred
    }

    /// Add `chunk` to the deferred run, joining it to the last chunk when it
    /// starts where that one ends and the two stay within one second (a PCM1
    /// packet's limit). A chunk that starts elsewhere keeps its own end time.
    fn defer(&mut self, chunk: Chunk) {
        let rate = self.sample_rate.max(1);
        let Some(stall) = self.stall.as_mut() else {
            return;
        };
        let start = chunk.end_secs - f64::from(chunk.frames) / f64::from(rate);
        match stall.deferred.last_mut() {
            Some(last)
                if last.frames + chunk.frames <= rate
                    && (start - last.end_secs).abs() < 0.5 / f64::from(rate) =>
            {
                last.frames += chunk.frames;
                last.end_secs = chunk.end_secs;
            }
            _ => stall.deferred.push(chunk),
        }
        stall.deferred_frames += u64::from(chunk.frames);
        let mut stats = self.shared.stats();
        stats.max_deferred_frames = stats.max_deferred_frames.max(stall.deferred_frames);
    }

    /// Queue a deferred run as one message. `false` when the writer is gone.
    fn queue_deferred(&mut self, chunks: Vec<Chunk>) -> bool {
        chunks.is_empty() || self.queue(Out::Silence { chunks })
    }

    /// Count the deferred run as never sent (the writer failed). The stall
    /// ends with it: nothing more will be written.
    fn drop_deferred(&mut self) {
        if let Some(stall) = self.stall.take() {
            if stall.deferred_frames > 0 {
                self.shared.stats().unsent_frames += stall.deferred_frames;
            }
        }
    }

    /// Put one message on the queue. `false` when the writer is gone.
    fn queue(&mut self, out: Out) -> bool {
        let frames = out.frames();
        let audio = if matches!(out, Out::Audio { .. }) {
            frames
        } else {
            0
        };
        let backlog = self.shared.audio_backlog.fetch_add(audio, Ordering::AcqRel) + audio;
        self.shared.all_backlog.fetch_add(frames, Ordering::AcqRel);
        let messages = self.shared.queued_messages.fetch_add(1, Ordering::AcqRel) + 1;
        {
            let mut stats = self.shared.stats();
            stats.max_backlog_frames = stats.max_backlog_frames.max(backlog);
            stats.max_queue_messages = stats.max_queue_messages.max(messages);
        }
        let queued = self
            .tx
            .as_ref()
            .is_some_and(|tx| tx.send(Msg::Out(out, Instant::now())).is_ok());
        if !queued {
            // The writer thread is gone.
            self.shared.audio_backlog.fetch_sub(audio, Ordering::AcqRel);
            self.shared.all_backlog.fetch_sub(frames, Ordering::AcqRel);
            self.shared.queued_messages.fetch_sub(1, Ordering::AcqRel);
            self.shared.failed.store(true, Ordering::Release);
            self.shared.stats().unsent_frames += frames;
            self.drop_deferred();
        }
        queued
    }

    /// Write END1 after everything queued, waiting at most the stop deadline.
    pub fn finish(mut self) -> (Finished, OutStats) {
        let started = Instant::now();
        if self.failed() {
            self.drop_deferred();
        } else if let Some(stall) = self.stall.take() {
            for line in resumed_lines(&stall, true) {
                (self.report)(line);
            }
            self.queue_deferred(stall.deferred);
        }
        self.shared.stats().backlog_at_stop_frames =
            self.shared.all_backlog.load(Ordering::Acquire);
        if let Some(tx) = self.tx.take() {
            let _ = tx.send(Msg::End);
        }
        let finished = match self.done.recv_timeout(self.limits.stop_deadline) {
            Ok(finished) => {
                if let Some(handle) = self.writer.take() {
                    let _ = handle.join();
                }
                finished
            }
            Err(RecvTimeoutError::Timeout) => {
                // Leave the writer behind (the process is about to end); it
                // stops at the next packet and never writes END1.
                self.shared.abandoned.store(true, Ordering::Release);
                let mut stats = self.shared.stats();
                stats.unsent_frames += self.shared.all_backlog.load(Ordering::Acquire);
                Finished::TimedOut
            }
            Err(RecvTimeoutError::Disconnected) => Finished::WriterFailed,
        };
        let mut stats = *self.shared.stats();
        stats.drain_ms = started.elapsed().as_secs_f64() * 1000.0;
        (finished, stats)
    }
}

/// The writer thread: write each message in order, then END1.
fn run_writer<W: Write>(
    mut writer: W,
    sample_rate: u32,
    rx: &Receiver<Msg>,
    shared: &Shared,
) -> Finished {
    let mut sequence = 0u64;
    let mut failed = false;
    for msg in rx.iter() {
        let (out, queued) = match msg {
            Msg::End => break,
            Msg::Out(out, queued) => (out, queued),
        };
        shared.queued_messages.fetch_sub(1, Ordering::AcqRel);
        let frames = out.frames();
        let audio = if matches!(out, Out::Audio { .. }) {
            frames
        } else {
            0
        };
        if failed || shared.abandoned.load(Ordering::Acquire) {
            // Counted, never written: the reader is gone or `finish` gave up.
            if failed {
                shared.stats().unsent_frames += frames;
            }
            shared.audio_backlog.fetch_sub(audio, Ordering::AcqRel);
            shared.all_backlog.fetch_sub(frames, Ordering::AcqRel);
            continue;
        }
        let started = Instant::now();
        let mut written_audio = 0u64;
        let mut written_silence = 0u64;
        let result = match &out {
            Out::Audio { samples, end_secs } => {
                let r = writer.write_all(&encode_pcm1(sample_rate, sequence, samples, *end_secs));
                sequence += 1;
                if r.is_ok() {
                    written_audio = frames;
                }
                r
            }
            Out::Silence { chunks } => chunks.iter().try_for_each(|chunk| {
                let zeros = vec![0.0f32; chunk.frames as usize];
                let r =
                    writer.write_all(&encode_pcm1(sample_rate, sequence, &zeros, chunk.end_secs));
                sequence += 1;
                if r.is_ok() {
                    written_silence += u64::from(chunk.frames);
                }
                r
            }),
        };
        let write_ms = started.elapsed().as_secs_f64() * 1000.0;
        let lag_ms = queued.elapsed().as_secs_f64() * 1000.0;
        shared.audio_backlog.fetch_sub(audio, Ordering::AcqRel);
        shared.all_backlog.fetch_sub(frames, Ordering::AcqRel);
        {
            let mut stats = shared.stats();
            stats.messages += 1;
            stats.audio_frames += written_audio;
            stats.silence_frames += written_silence;
            stats.max_write_ms = stats.max_write_ms.max(write_ms);
            stats.max_lag_ms = stats.max_lag_ms.max(lag_ms);
            if result.is_err() {
                stats.unsent_frames += frames - written_audio - written_silence;
            }
        }
        if written_silence > 0 && write_ms >= LOGGED_WRITE_MS {
            eprintln!(
                "[systap:stats] write frames={written_silence} bytes={} write_ms={write_ms:.1} lag_ms={lag_ms:.1}",
                written_silence * 4
            );
        }
        if result.is_err() {
            failed = true;
            shared.failed.store(true, Ordering::Release);
            eprintln!("[systap] dropped: could not write PCM to stdout");
        }
    }
    if failed {
        return Finished::WriterFailed;
    }
    if shared.abandoned.load(Ordering::Acquire) {
        return Finished::TimedOut;
    }
    match writer.write_all(b"END1").and_then(|()| writer.flush()) {
        Ok(()) => Finished::Ended,
        Err(_) => {
            shared.failed.store(true, Ordering::Release);
            eprintln!("[systap] dropped: could not write PCM to stdout");
            Finished::WriterFailed
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::RefCell;
    use std::rc::Rc;
    use std::sync::{Arc, Condvar, Mutex};
    use std::thread;

    const RATE: u32 = 48_000;

    /// A stdout stand-in: keeps the bytes, can be slow, can be held shut, can
    /// fail after some bytes.
    #[derive(Clone, Default)]
    struct Sink {
        bytes: Arc<Mutex<Vec<u8>>>,
        /// Milliseconds per MB written (the reader's pace in the 2026-10-21
        /// recording was about 25-31 ms/MB).
        ms_per_mb: f64,
        /// While true, writes wait (a reader that stopped reading).
        held: Arc<(Mutex<bool>, Condvar)>,
        /// Fail once this many bytes have been written.
        fail_after: Option<usize>,
    }

    impl Sink {
        fn slow(ms_per_mb: f64) -> Self {
            Sink {
                ms_per_mb,
                ..Sink::default()
            }
        }

        fn hold(&self, on: bool) {
            let (lock, cvar) = &*self.held;
            *lock.lock().unwrap() = on;
            cvar.notify_all();
        }

        fn bytes(&self) -> Vec<u8> {
            self.bytes.lock().unwrap().clone()
        }
    }

    impl Write for Sink {
        fn write(&mut self, buf: &[u8]) -> std::io::Result<usize> {
            {
                let (lock, cvar) = &*self.held;
                let mut held = lock.lock().unwrap();
                while *held {
                    held = cvar.wait(held).unwrap();
                }
            }
            let mut bytes = self.bytes.lock().unwrap();
            if let Some(limit) = self.fail_after {
                if bytes.len() + buf.len() > limit {
                    return Err(std::io::Error::new(
                        std::io::ErrorKind::BrokenPipe,
                        "reader gone",
                    ));
                }
            }
            bytes.extend_from_slice(buf);
            drop(bytes);
            if self.ms_per_mb > 0.0 {
                thread::sleep(Duration::from_secs_f64(
                    buf.len() as f64 / 1e6 * self.ms_per_mb / 1000.0,
                ));
            }
            Ok(buf.len())
        }

        fn flush(&mut self) -> std::io::Result<()> {
            Ok(())
        }
    }

    /// `secs` of silence cut into one-second chunks ending at `end_secs`.
    fn silence(secs: u32, end_secs: f64) -> Out {
        let chunks = (0..secs)
            .map(|i| Chunk {
                frames: RATE,
                end_secs: end_secs - f64::from(secs - 1 - i),
            })
            .collect();
        Out::Silence { chunks }
    }

    fn audio(end_secs: f64) -> Out {
        Out::Audio {
            samples: vec![0.25; 480],
            end_secs,
        }
    }

    /// The PCM1 stream as the capture loop has always written it, built by
    /// hand (not with `encode_pcm1`) so the two can disagree.
    fn expected(outs: &[Out]) -> Vec<u8> {
        let mut bytes = Vec::new();
        let mut seq = 0u64;
        let mut packet = |samples: &[f32], end: f64| {
            bytes.extend_from_slice(b"PCM1");
            bytes.extend_from_slice(&RATE.to_le_bytes());
            bytes.extend_from_slice(&(samples.len() as u32).to_le_bytes());
            bytes.extend_from_slice(&seq.to_le_bytes());
            bytes.extend_from_slice(&end.to_le_bytes());
            for s in samples {
                bytes.extend_from_slice(&s.to_le_bytes());
            }
            seq += 1;
        };
        for out in outs {
            match out {
                Out::Audio { samples, end_secs } => packet(samples, *end_secs),
                Out::Silence { chunks } => {
                    for c in chunks {
                        packet(&vec![0.0; c.frames as usize], c.end_secs);
                    }
                }
            }
        }
        bytes.extend_from_slice(b"END1");
        bytes
    }

    fn timed<T>(f: impl FnOnce() -> T) -> (T, Duration) {
        let started = Instant::now();
        let value = f();
        (value, started.elapsed())
    }

    // 118 s of fill (22.65 MB) at the measured pace took 557.7 ms in the
    // 2026-10-21 recording; the packet captured next must not wait for it.
    #[test]
    fn real_audio_right_after_a_118_second_fill_is_not_held_up() {
        let sink = Sink::slow(30.0);
        let mut outbox = Outbox::start(sink.clone(), RATE, OutLimits::default());
        let (_, fill_took) = timed(|| outbox.send(silence(118, 1_118.0)));
        let (sent, audio_took) = timed(|| outbox.send(audio(1_118.01)));
        assert_eq!(sent, Sent::Queued);
        assert!(
            fill_took < Duration::from_millis(50),
            "queuing the fill took {fill_took:?}"
        );
        assert!(
            audio_took < Duration::from_millis(50),
            "queuing the audio took {audio_took:?}"
        );
        let (finished, stats) = outbox.finish();
        assert_eq!(finished, Finished::Ended);
        assert_eq!(stats.silence_frames, 118 * u64::from(RATE));
        assert_eq!(
            sink.bytes(),
            expected(&[silence(118, 1_118.0), audio(1_118.01)])
        );
    }

    // A slow reader never slows a send, and the bytes are the PCM1 stream as before.
    #[test]
    fn slow_reader_does_not_slow_sends_and_the_bytes_are_unchanged() {
        let sink = Sink::slow(30.0);
        let mut outbox = Outbox::start(sink.clone(), RATE, OutLimits::default());
        let mut outs = Vec::new();
        let mut slowest = Duration::ZERO;
        for i in 0..20 {
            let batch = [
                silence(5, 1_005.0 + f64::from(i) * 6.0),
                audio(1_005.01 + f64::from(i) * 6.0),
            ];
            for out in batch {
                outs.push(out.clone());
                let (_, took) = timed(|| outbox.send(out));
                slowest = slowest.max(took);
            }
        }
        assert!(
            slowest < Duration::from_millis(20),
            "slowest send {slowest:?}"
        );
        assert_eq!(outbox.finish().0, Finished::Ended);
        assert_eq!(sink.bytes(), expected(&outs));
    }

    // A reader that stopped: past the backlog limit, captured frames go as
    // silence (time axis kept) and the loss is reported, without blocking.
    #[test]
    fn full_backlog_replaces_audio_with_silence_and_says_so() {
        let sink = Sink::default();
        sink.hold(true);
        // Let the reader go after a while anyway, so a send that blocks makes
        // this test fail rather than hang.
        let release = {
            let sink = sink.clone();
            thread::spawn(move || {
                thread::sleep(Duration::from_millis(500));
                sink.hold(false);
            })
        };
        let limits = OutLimits {
            max_backlog_frames: 960,
            ..OutLimits::default()
        };
        let mut outbox = Outbox::start(sink.clone(), RATE, limits);
        let results: Vec<_> = (0..4)
            .map(|i| timed(|| outbox.send(audio(1_000.01 + f64::from(i) * 0.01))))
            .collect();
        assert!(results
            .iter()
            .all(|(_, took)| *took < Duration::from_millis(50)));
        assert_eq!(results[0].0, Sent::Queued);
        assert_eq!(results[1].0, Sent::Queued);
        assert_eq!(results[2].0, Sent::Deferred);
        assert_eq!(results[3].0, Sent::Deferred);
        release.join().unwrap();
        let (finished, stats) = outbox.finish();
        assert_eq!(finished, Finished::Ended);
        assert_eq!(stats.replaced_frames, 960);
        assert_eq!(stats.audio_frames + stats.silence_frames, 4 * 480);
        // The replaced packets keep their place and end time, as one run of
        // silence (#2744).
        let silent = Out::Silence {
            chunks: vec![Chunk {
                frames: 960,
                end_secs: 1_000.04,
            }],
        };
        assert_eq!(
            sink.bytes(),
            expected(&[audio(1_000.01), audio(1_000.02), silent])
        );
    }

    /// The PCM1 packets in `bytes`: (frames, end time, all zero), END1 checked.
    fn decode(bytes: &[u8]) -> Vec<(u32, f64, bool)> {
        let mut packets = Vec::new();
        let mut at = 0;
        while &bytes[at..at + 4] == b"PCM1" {
            let count = u32::from_le_bytes(bytes[at + 8..at + 12].try_into().unwrap());
            let end = f64::from_le_bytes(bytes[at + 20..at + 28].try_into().unwrap());
            let body = &bytes[at + 28..at + 28 + count as usize * 4];
            packets.push((count, end, body.iter().all(|b| *b == 0)));
            at += 28 + count as usize * 4;
        }
        assert_eq!(&bytes[at..], b"END1");
        packets
    }

    // #2744: a reader stopped past the backlog limit. The packets replaced by
    // silence and the fills between them are kept as one run inside the
    // outbox, so the queue stops growing however long the reader stays away;
    // once it is back, the same frames are written in order on the same times.
    #[test]
    fn a_stopped_reader_does_not_grow_the_queue_without_bound() {
        let sink = Sink::default();
        sink.hold(true);
        let limits = OutLimits {
            max_backlog_frames: 4_800,
            ..OutLimits::default()
        };
        let mut outbox = Outbox::start(sink.clone(), RATE, limits);
        let mut end = 1_000.0;
        let mut total = 0u64;
        for i in 0..20_000 {
            if i % 100 == 50 {
                end += 0.01;
                outbox.send(Out::Silence {
                    chunks: vec![Chunk {
                        frames: 480,
                        end_secs: end,
                    }],
                });
                total += 480;
            }
            end += 0.01;
            outbox.send(audio(end));
            total += 480;
        }
        let queued = outbox.shared.queued_messages.load(Ordering::Acquire);
        assert!(queued <= 2 * 10 + 4, "{queued} messages queued");
        // The reader comes back and catches up; audio queues again, after the run.
        sink.hold(false);
        let deadline = Instant::now() + Duration::from_secs(5);
        while outbox.shared.all_backlog.load(Ordering::Acquire) > 0 && Instant::now() < deadline {
            thread::sleep(Duration::from_millis(5));
        }
        assert_eq!(outbox.send(audio(end + 0.01)), Sent::Queued);
        total += 480;
        let (finished, stats) = outbox.finish();
        assert_eq!(finished, Finished::Ended);
        assert!(stats.max_queue_messages <= 2 * 10 + 4, "{stats:?}");
        assert!(stats.max_deferred_frames > 0);
        assert_eq!(stats.audio_frames + stats.silence_frames, total);
        let packets = decode(&sink.bytes());
        assert_eq!(packets.iter().map(|p| u64::from(p.0)).sum::<u64>(), total);
        // Back to back on the time axis, each at most one second.
        let mut previous = 1_000.0;
        for (frames, end, _) in &packets {
            assert!(*frames <= RATE);
            assert!((end - previous - f64::from(*frames) / f64::from(RATE)).abs() < 1e-6);
            previous = *end;
        }
        // The first ten packets made it before the limit; the last came after.
        assert!(packets[..10].iter().all(|p| !p.2));
        assert!(!packets.last().unwrap().2);
    }

    fn chunk(frames: u32, end_secs: f64) -> Out {
        Out::Silence {
            chunks: vec![Chunk { frames, end_secs }],
        }
    }

    // #2744 review: silence alone (no audio to fill the backlog) must not grow
    // the queue either while the reader is away.
    #[test]
    fn silence_alone_while_the_reader_is_away_is_bounded_too() {
        let sink = Sink::default();
        sink.hold(true);
        // 8 messages: twice the backlog of four 10 ms packets.
        let limits = OutLimits {
            max_backlog_frames: 4 * 480,
            ..OutLimits::default()
        };
        assert_eq!(limits.max_queue_messages(RATE), 8);
        let mut outbox = Outbox::start(sink.clone(), RATE, limits);
        for i in 0..10_000 {
            outbox.send(chunk(480, 1_000.01 + f64::from(i) * 0.01));
        }
        let queued = outbox.shared.queued_messages.load(Ordering::Acquire);
        assert!(queued <= 8, "{queued} messages queued");
        assert!(outbox.shared.stats().max_queue_messages <= 8);
        sink.hold(false);
        let (finished, stats) = outbox.finish();
        assert_eq!(finished, Finished::Ended);
        // Only the run queued at stop may go past the limit, once, before END1.
        assert!(stats.max_queue_messages <= 9, "{stats:?}");
        assert_eq!(stats.silence_frames, 10_000 * 480);
        let packets = decode(&sink.bytes());
        let mut previous = 1_000.0;
        for (frames, end, silent) in &packets {
            assert!(*silent && *frames <= RATE);
            assert!((end - previous - f64::from(*frames) / f64::from(RATE)).abs() < 1e-6);
            previous = *end;
        }
    }

    // Room is checked for everything a send puts on the queue: the deferred run
    // of silence and the message itself, so a send never passes the limit.
    #[test]
    fn a_send_never_passes_the_message_limit() {
        // (queued, deferred run, limit) → room for this send
        assert!(has_room(2, false, 3));
        assert!(!has_room(3, false, 3));
        assert!(has_room(1, true, 3));
        assert!(!has_room(2, true, 3)); // the run and the audio need two
    }

    // The writer gone while silence was deferred: the run and the message that
    // came with it are both counted as unsent (re-review P1).
    #[test]
    fn a_writer_gone_at_the_flush_counts_the_message_as_unsent_too() {
        let sink = Sink::default();
        sink.hold(true);
        let limits = OutLimits {
            max_backlog_frames: 480,
            ..OutLimits::default()
        };
        let mut outbox = Outbox::start(sink.clone(), RATE, limits);
        assert_eq!(outbox.send(audio(1_000.01)), Sent::Queued);
        assert_eq!(outbox.send(audio(1_000.02)), Sent::Deferred);
        // The writer has taken the first packet (the queue limit here is two
        // messages: the run and the next packet).
        wait_until(|| outbox.shared.queued_messages.load(Ordering::Acquire) == 0);
        // The writer thread is gone without having reported a failure.
        outbox.tx = None;
        outbox.shared.audio_backlog.store(0, Ordering::Release);
        assert_eq!(outbox.send(audio(1_000.03)), Sent::WriterFailed);
        assert_eq!(outbox.shared.stats().unsent_frames, 2 * 480);
        sink.hold(false);
    }

    // Deferred silence is joined only where it continues the previous run: a
    // run that starts elsewhere keeps its own end time.
    #[test]
    fn deferred_silence_is_joined_only_where_it_is_continuous() {
        let sink = Sink::default();
        sink.hold(true);
        let limits = OutLimits {
            max_backlog_frames: 480,
            ..OutLimits::default()
        };
        let mut outbox = Outbox::start(sink.clone(), RATE, limits);
        assert_eq!(outbox.send(audio(1_000.01)), Sent::Queued);
        assert_eq!(outbox.send(audio(1_000.02)), Sent::Deferred);
        assert_eq!(outbox.send(chunk(480, 1_000.03)), Sent::Deferred); // continues
        assert_eq!(outbox.send(chunk(480, 1_005.0)), Sent::Deferred); // starts elsewhere
        sink.hold(false);
        assert_eq!(outbox.finish().0, Finished::Ended);
        let packets = decode(&sink.bytes());
        let ends: Vec<_> = packets.iter().map(|p| (p.0, p.1)).collect();
        assert_eq!(ends, vec![(480, 1_000.01), (960, 1_000.03), (480, 1_005.0)]);
    }

    // Stopping while the reader is still away: the deferred silence goes out
    // with the rest or is counted as unsent — never lost from the counts.
    #[test]
    fn stopping_while_the_reader_is_away_counts_deferred_silence_as_unsent() {
        let sink = Sink::default();
        sink.hold(true);
        let limits = OutLimits {
            max_backlog_frames: 480,
            stop_deadline: Duration::from_millis(100),
        };
        let mut outbox = Outbox::start(sink.clone(), RATE, limits);
        for i in 0..50 {
            outbox.send(audio(1_000.01 + f64::from(i) * 0.01));
        }
        let (finished, stats) = outbox.finish();
        sink.hold(false);
        assert_eq!(finished, Finished::TimedOut);
        assert!(stats.max_deferred_frames > 0);
        assert_eq!(
            stats.audio_frames + stats.silence_frames + stats.unsent_frames,
            50 * 480
        );
    }

    // The reader went away while silence was deferred: it is unsent, and
    // nothing more is queued.
    #[test]
    fn a_failed_writer_counts_deferred_silence_as_unsent() {
        let sink = Sink {
            fail_after: Some(0),
            ..Sink::default()
        };
        let limits = OutLimits {
            max_backlog_frames: 480,
            ..OutLimits::default()
        };
        let mut outbox = Outbox::start(sink.clone(), RATE, limits);
        for i in 0..50 {
            outbox.send(audio(1_000.01 + f64::from(i) * 0.01));
        }
        let deadline = Instant::now() + Duration::from_secs(2);
        while !outbox.failed() && Instant::now() < deadline {
            thread::sleep(Duration::from_millis(5));
        }
        assert_eq!(outbox.send(audio(1_000.6)), Sent::WriterFailed);
        let (finished, stats) = outbox.finish();
        assert_eq!(finished, Finished::WriterFailed);
        assert_eq!(stats.audio_frames + stats.silence_frames, 0);
        assert_eq!(stats.unsent_frames, 51 * 480);
    }

    // The reader went away: the failure reaches the capture side, and what was
    // not written is counted as unsent, never as sent.
    #[test]
    fn closed_stdout_is_reported_and_unsent_frames_are_not_counted_as_sent() {
        let sink = Sink {
            fail_after: Some(2 * (28 + 480 * 4)),
            ..Sink::default()
        };
        let mut outbox = Outbox::start(sink.clone(), RATE, OutLimits::default());
        for i in 0..5 {
            outbox.send(audio(1_000.01 + f64::from(i) * 0.01));
        }
        // The writer may notice a little later than the send that failed.
        let deadline = Instant::now() + Duration::from_secs(2);
        while !outbox.failed() && Instant::now() < deadline {
            thread::sleep(Duration::from_millis(5));
        }
        assert!(outbox.failed());
        assert_eq!(outbox.send(audio(1_000.06)), Sent::WriterFailed);
        let (finished, stats) = outbox.finish();
        assert_eq!(finished, Finished::WriterFailed);
        assert_eq!(stats.audio_frames, 2 * 480);
        assert_eq!(stats.unsent_frames, 4 * 480);
        assert!(!sink.bytes().ends_with(b"END1"));
    }

    // Stopping right after a long fill: `finish` gives up at the deadline
    // instead of waiting for the slow reader, and writes no END1.
    #[test]
    fn stop_during_a_long_fill_gives_up_at_the_deadline_without_end1() {
        let sink = Sink::slow(30.0);
        let limits = OutLimits {
            stop_deadline: Duration::from_millis(100),
            ..OutLimits::default()
        };
        let mut outbox = Outbox::start(sink.clone(), RATE, limits);
        let (_, sent_took) = timed(|| outbox.send(silence(118, 1_118.0)));
        let ((finished, stats), finish_took) = timed(|| outbox.finish());
        assert!(
            sent_took + finish_took < Duration::from_millis(400),
            "{sent_took:?} + {finish_took:?}"
        );
        assert_eq!(finished, Finished::TimedOut);
        assert!(stats.backlog_at_stop_frames > 0);
        assert!(!sink.bytes().ends_with(b"END1"));
    }

    // Stopping with held audio: its slots (silence before each, then the
    // packet) are written in order, then END1.
    #[test]
    fn stop_with_held_audio_writes_it_in_order_then_end1() {
        let sink = Sink::default();
        let mut outbox = Outbox::start(sink.clone(), RATE, OutLimits::default());
        let outs = [
            audio(1_000.01),
            silence(2, 1_002.0),
            audio(1_002.01),
            audio(1_002.02),
        ];
        for out in outs.clone() {
            assert_eq!(outbox.send(out), Sent::Queued);
        }
        let (finished, stats) = outbox.finish();
        assert_eq!(finished, Finished::Ended);
        assert_eq!(
            (stats.audio_frames, stats.silence_frames),
            (3 * 480, 2 * u64::from(RATE))
        );
        assert_eq!(sink.bytes(), expected(&outs));
    }

    // ---- the production path: timeline placements → placement_outs → Outbox ----

    use crate::timeline::{Calibration, Limits, Packet, Timeline};

    const CAL: Calibration = Calibration {
        qpc_100ns: 1_000_000_000,
        wall_secs: 1_000.0,
    };

    fn timed_packet(start: f64) -> Packet {
        Packet {
            qpc_100ns: (CAL.qpc_100ns as f64 + (start - CAL.wall_secs) * 10_000_000.0).round()
                as u64,
            device_position: ((start - 900.0) * f64::from(RATE)).round() as u64,
            frames: 480,
            sample_rate: RATE,
            timestamp_error: false,
            discontinuity: false,
            read_secs: start + 0.01,
            waited_secs: 0.0,
            new_device: false,
        }
    }

    /// What the capture loop wrote before the writer thread, for the same
    /// placements: the fill chunks, then the packet.
    fn old_capture_loop_bytes(placements: &[(Placement, Vec<f32>)]) -> Vec<u8> {
        let mut outs = Vec::new();
        for (placement, samples) in placements {
            for c in &placement.fill {
                outs.push(Out::Silence { chunks: vec![*c] });
            }
            outs.push(Out::Audio {
                samples: samples.clone(),
                end_secs: placement.packet_end,
            });
        }
        expected(&outs)
    }

    /// Run packets through the timeline and the outbox as `capture.rs` does.
    /// Returns the slowest send and the placements (for the reference bytes).
    fn capture(packets: &[Packet], outbox: &mut Outbox) -> (Duration, Vec<(Placement, Vec<f32>)>) {
        let mut timeline = Timeline::default();
        let mut placements = Vec::new();
        let mut slowest = Duration::ZERO;
        for (i, packet) in packets.iter().enumerate() {
            let samples = vec![i as f32 / 1000.0; packet.frames as usize];
            let (placement, next) = timeline.place(&CAL, packet, &Limits::default());
            timeline = next;
            placements.push((placement.clone(), samples.clone()));
            for out in placement_outs(&placement, samples) {
                let (_, took) = timed(|| outbox.send(out));
                slowest = slowest.max(took);
            }
        }
        (slowest, placements)
    }

    // The 2026-10-21 case on the production path: 118 s with nothing played,
    // then playback again. Queuing never waits for the slow reader, and the
    // bytes are what the old capture loop wrote.
    #[test]
    fn production_path_after_a_118_second_gap_is_not_held_up_and_bytes_are_unchanged() {
        let sink = Sink::slow(30.0);
        let mut outbox = Outbox::start(sink.clone(), RATE, OutLimits::default());
        let mut packets: Vec<_> = (0..3)
            .map(|i| timed_packet(1_000.0 + f64::from(i) * 0.01))
            .collect();
        packets.extend((0..50).map(|i| timed_packet(1_118.03 + f64::from(i) * 0.01)));
        let (slowest, placements) = capture(&packets, &mut outbox);
        assert!(
            slowest < Duration::from_millis(50),
            "slowest send {slowest:?}"
        );
        assert_eq!(outbox.finish().0, Finished::Ended);
        assert_eq!(sink.bytes(), old_capture_loop_bytes(&placements));
    }

    // Stopping right after the long gap on the production path: bounded, no END1.
    #[test]
    fn production_path_stop_during_a_long_fill_is_bounded() {
        let sink = Sink::slow(30.0);
        let limits = OutLimits {
            stop_deadline: Duration::from_millis(100),
            ..OutLimits::default()
        };
        let mut outbox = Outbox::start(sink.clone(), RATE, limits);
        let packets = [timed_packet(1_000.0), timed_packet(1_118.0)];
        let _ = capture(&packets, &mut outbox);
        let ((finished, stats), took) = timed(|| outbox.finish());
        assert_eq!(finished, Finished::TimedOut);
        assert!(took < Duration::from_millis(400), "{took:?}");
        assert!(stats.unsent_frames > 0);
        assert!(!sink.bytes().ends_with(b"END1"));
    }

    /// An outbox whose stall lines are kept for the test.
    fn reporting(sink: &Sink, limits: OutLimits) -> (Outbox, Rc<RefCell<Vec<String>>>) {
        let lines = Rc::new(RefCell::new(Vec::new()));
        let kept = Rc::clone(&lines);
        let outbox = Outbox::start_reporting(sink.clone(), RATE, limits, move |line| {
            kept.borrow_mut().push(line);
        });
        (outbox, lines)
    }

    fn wait_until(done: impl Fn() -> bool) {
        let deadline = Instant::now() + Duration::from_secs(5);
        while !done() && Instant::now() < deadline {
            thread::sleep(Duration::from_millis(5));
        }
    }

    // #2744 review: the queue limit follows the backlog (twice it in 10 ms
    // packets), not a number of its own.
    #[test]
    fn the_message_limit_follows_the_backlog() {
        assert_eq!(OutLimits::default().max_queue_messages(RATE), 24_000);
        let limits = OutLimits {
            max_backlog_frames: 480,
            ..OutLimits::default()
        };
        assert_eq!(limits.max_queue_messages(RATE), 2);
        assert_eq!(limits.max_queue_messages(16_000), 6);
    }

    // #2744 review: a stall of silence alone says when it starts and when it
    // ends, and is not reported as a loss.
    #[test]
    fn a_stall_of_silence_alone_says_when_it_starts_and_ends() {
        let sink = Sink::default();
        sink.hold(true);
        let limits = OutLimits {
            max_backlog_frames: 4 * 480,
            ..OutLimits::default()
        };
        let (mut outbox, lines) = reporting(&sink, limits);
        let sent: Vec<_> = (0..20)
            .map(|i| outbox.send(chunk(480, 1_000.01 + f64::from(i) * 0.01)))
            .collect();
        assert!(sent.contains(&Sent::Queued) && sent.contains(&Sent::Deferred));
        {
            let lines = lines.borrow();
            assert_eq!(lines.len(), 1, "{lines:?}");
            assert!(lines[0].starts_with("[systap:stats] writer stalled queued_messages="));
            assert!(lines[0].contains("(limits 8 messages, 1920 frames)"));
        }
        // The reader is back; the next captured packet ends the stall.
        sink.hold(false);
        wait_until(|| outbox.shared.queued_messages.load(Ordering::Acquire) == 0);
        assert_eq!(outbox.send(audio(1_000.21)), Sent::Queued);
        let (finished, stats) = outbox.finish();
        assert_eq!(finished, Finished::Ended);
        let lines = lines.borrow();
        assert_eq!(lines.len(), 2, "{lines:?}");
        assert!(lines[1].starts_with("[systap:stats] writer resumed after_ms="));
        assert!(lines[1].ends_with(" replaced_frames=0"));
        assert!(lines.iter().all(|l| !l.starts_with("[systap]")));
        assert_eq!((stats.stalls, stats.replaced_frames), (1, 0));
    }

    // A stall that replaces captured audio: one "dropped" line when the first
    // packet goes as silence and one when it drains, and one line each for
    // the stall's start and end — not one per packet.
    #[test]
    fn a_stall_that_replaces_audio_says_so_once() {
        let sink = Sink::default();
        sink.hold(true);
        let limits = OutLimits {
            max_backlog_frames: 960,
            ..OutLimits::default()
        };
        let (mut outbox, lines) = reporting(&sink, limits);
        // #3539: wait until the writer has taken the first packet and waits on
        // the held sink, so the stall starts with a known queue whichever
        // thread runs first.
        outbox.send(audio(1_000.01));
        wait_until(|| outbox.shared.queued_messages.load(Ordering::Acquire) == 0);
        for i in 1..6 {
            outbox.send(audio(1_000.01 + f64::from(i) * 0.01));
        }
        {
            let lines = lines.borrow();
            assert_eq!(lines.len(), 2, "{lines:?}");
            assert!(
                lines[0].starts_with(
                    "[systap:stats] writer stalled queued_messages=1 backlog_frames=960 "
                ),
                "{lines:?}"
            );
            assert_eq!(
                lines[1],
                "[systap] dropped: writer backlog over 960 frames or 4 messages; captured audio is sent as silence until it drains"
            );
        }
        sink.hold(false);
        wait_until(|| outbox.shared.audio_backlog.load(Ordering::Acquire) == 0);
        assert_eq!(outbox.send(audio(1_000.07)), Sent::Queued);
        let (_, stats) = outbox.finish();
        let lines = lines.borrow();
        assert_eq!(lines.len(), 4, "{lines:?}");
        assert!(lines[2].starts_with("[systap:stats] writer resumed after_ms="));
        assert!(lines[2].ends_with(" deferred_frames=1920 replaced_frames=1920"));
        assert_eq!(
            lines[3],
            "[systap] dropped: writer backlog drained; 1920 captured frames were sent as silence"
        );
        assert_eq!((stats.stalls, stats.replaced_frames), (1, 4 * 480));
    }

    // Stopping while stalled: the stall's end is said, at stop.
    #[test]
    fn a_stall_still_on_at_stop_says_it_ended_at_stop() {
        let sink = Sink::default();
        sink.hold(true);
        let limits = OutLimits {
            max_backlog_frames: 480,
            ..OutLimits::default()
        };
        let (mut outbox, lines) = reporting(&sink, limits);
        outbox.send(audio(1_000.01));
        outbox.send(audio(1_000.02));
        sink.hold(false);
        assert_eq!(outbox.finish().0, Finished::Ended);
        let lines = lines.borrow();
        assert_eq!(lines.len(), 3, "{lines:?}");
        assert!(lines[2].starts_with("[systap:stats] writer resumed at stop after_ms="));
        assert!(lines[2].ends_with(" deferred_frames=480 replaced_frames=480"));
    }

    #[test]
    fn stats_line_is_a_stats_line() {
        let line = stats_line(Finished::TimedOut, &OutStats::default());
        assert!(line.starts_with("[systap:stats] writer finished=timed_out "));
        assert!(!line.contains("error"));
        // Same text as `_SYSTAP_WRITER_STATS` in the Python reader test.
        let stats = OutStats {
            messages: 4652,
            audio_frames: 2_263_872,
            silence_frames: 11_181_499,
            replaced_frames: 0,
            unsent_frames: 0,
            max_write_ms: 557.7,
            max_lag_ms: 560.2,
            max_backlog_frames: 27_360,
            backlog_at_stop_frames: 0,
            max_queue_messages: 57,
            stalls: 0,
            max_deferred_frames: 0,
            drain_ms: 1.3,
        };
        assert_eq!(
            stats_line(Finished::Ended, &stats),
            "[systap:stats] writer finished=ended messages=4652 audio_frames=2263872 silence_frames=11181499 \
             replaced_frames=0 unsent_frames=0 max_write_ms=557.7 max_lag_ms=560.2 max_backlog_frames=27360 \
             backlog_at_stop_frames=0 max_queue_messages=57 stalls=0 max_deferred_frames=0 drain_ms=1.3"
        );
        // Same text as `_SYSTAP_WRITER_STALLED` in the Python reader test.
        let line = stalled_line(23_999, 0, &OutLimits::default(), RATE);
        assert_eq!(
            line,
            "[systap:stats] writer stalled queued_messages=23999 backlog_frames=0 (limits 24000 messages, 5760000 frames); \
             nothing more is queued until captured audio fits"
        );
    }
}
