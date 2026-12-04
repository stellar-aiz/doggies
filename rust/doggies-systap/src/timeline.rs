//! Placing captured packets on the wall clock (#2493).
//!
//! Pure decisions only: no WASAPI, no clocks, no I/O, so every case — late
//! first read, jitter, missing or odd timestamps, long gaps — is testable on any
//! host. The capture loop reads the clocks and the packet, hands them here, and
//! emits what comes back.
//!
//! PCM1 carries the wall-clock time of each packet's *end* (the Python reader
//! stores it as `started_at`/`ended_at` and the mixer places the track with it),
//! so every time returned here is an end time.
//!
//! Why this exists: the reader appends packets back to back. Audio the engine
//! never delivered (a stretch with nothing rendered, or a discontinuity) used
//! to vanish from `remote.wav`, shortening it and shifting everything after it
//! earlier against the microphone. Here such a gap becomes silent chunks so the
//! saved track keeps real time, and the gap is logged as either "no audio" (the
//! capture loop was waiting and the engine sent nothing) or "lost" (the loop
//! was reading and audio did not reach it).
//!
//! The rule is deliberately small (PR #2696 review): the first usable capture
//! time fixes the origin; a packet that starts later than the track has got to
//! is preceded by silence; anything else — no usable time, a time behind the
//! track, a jump too far ahead to fill — goes right after the previous packet
//! and is logged. QPC does not go backwards, and none of those were seen in 23
//! Windows recordings, so there is no clock-change handling; add it if the log
//! ever shows the need.
//!
//! The track is kept in *frames emitted* from a fixed origin. Each packet's
//! capture time says which frame it should start at; only the difference is
//! filled, so small gaps cannot pile up under the jitter tolerance and
//! fractional frames carry over to the next fill. Every stamp is the origin plus
//! the frames emitted so far, so the saved length and the stamped span always
//! agree, whatever the clock did.

/// One reading of the performance counter and the wall clock taken together,
/// so packet times come from when the audio was captured, not from when this
/// process got around to reading it.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Calibration {
    /// Performance-counter position in 100-ns units (the unit WASAPI reports).
    pub qpc_100ns: u64,
    /// Seconds since the Unix epoch at the same instant.
    pub wall_secs: f64,
}

impl Calibration {
    /// Pair a wall-clock reading with the performance counter read just before
    /// and just after it. The counter midpoint stands for the wall reading; the
    /// returned width (100-ns units) bounds the error of the pairing, so the
    /// caller can retry a slow read and log the width it kept.
    pub fn from_reads(
        qpc_before_100ns: u64,
        wall_secs: f64,
        qpc_after_100ns: u64,
    ) -> (Calibration, u64) {
        let (low, high) = if qpc_before_100ns <= qpc_after_100ns {
            (qpc_before_100ns, qpc_after_100ns)
        } else {
            (qpc_after_100ns, qpc_before_100ns)
        };
        let calibration = Calibration {
            qpc_100ns: low + (high - low) / 2,
            wall_secs,
        };
        (calibration, high - low)
    }
}

/// What the capture loop knows about one packet.
#[derive(Clone, Copy, Debug)]
pub struct Packet {
    /// Performance-counter position of the packet's first frame, 100-ns units.
    /// 0 means the device gave no position.
    pub qpc_100ns: u64,
    /// Device position of the packet's first frame (diagnostics only).
    pub device_position: u64,
    pub frames: u32,
    pub sample_rate: u32,
    /// `AUDCLNT_BUFFERFLAGS_TIMESTAMP_ERROR`.
    pub timestamp_error: bool,
    /// `AUDCLNT_BUFFERFLAGS_DATA_DISCONTINUITY`.
    pub discontinuity: bool,
    /// Wall-clock time when the packet was read. Places the first packet when
    /// it has no usable capture time.
    pub read_secs: f64,
    /// How long the capture loop sat waiting for the engine's event since the
    /// previous read (0 for a packet read straight after another). A gap the
    /// loop spent waiting is one the engine delivered nothing in.
    pub waited_secs: f64,
    /// The first packet from a device the capture moved to mid-recording
    /// (#3509). The gap before it was spent opening the device, not reading
    /// one: it is filled as no audio, and the previous device's position is
    /// not compared with this one's.
    pub new_device: bool,
}

/// How far a packet may stray from where the track has got to.
#[derive(Clone, Copy, Debug)]
pub struct Limits {
    /// Starting at most this far after the track position is jitter: nothing is
    /// filled. It does not accumulate — the next packet is compared afresh.
    pub jitter_secs: f64,
    /// Starting at most this far before the track position is jitter too; more
    /// is a time behind the track, placed after the previous packet.
    pub behind_secs: f64,
    /// A forward jump beyond this is not audio to fill (it would write hours of
    /// silence for a bad time): placed after the previous packet.
    pub max_gap_secs: f64,
}

impl Default for Limits {
    fn default() -> Self {
        Limits {
            // Half a 10 ms engine period: below anything the engine can drop.
            jitter_secs: 0.005,
            behind_secs: 0.05,
            max_gap_secs: 3.0 * 60.0 * 60.0,
        }
    }
}

/// A run of silence to emit before the packet. Never longer than one second,
/// which is the most a PCM1 packet may carry.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Chunk {
    pub frames: u32,
    pub end_secs: f64,
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Verdict {
    /// On the track where its capture time says it belongs.
    Continuous,
    /// The packet started this long after the track position; the gap was
    /// filled with silence.
    Gap {
        secs: f64,
        /// How far the device position moved past the end of the previous
        /// packet (`None` before any packet). For the log: it does not tell
        /// "no audio" from "lost" (it can move on in both).
        device_skip_frames: Option<i64>,
        /// The capture loop sat waiting for the engine through at least half
        /// the gap: the engine delivered nothing, as when nothing is played
        /// (loopback sends no packets then). Not a loss, so not incomplete.
        /// So is the gap before the first packet of a device the capture moved
        /// to ([`Packet::new_device`], #3509).
        /// Otherwise the loop was reading and audio the engine had did not
        /// reach it (a buffer overflow, a glitch): a loss (PR #2696 review).
        no_audio: bool,
    },
    /// No usable capture time: placed right after the previous packet.
    Untimed,
    /// The capture time is this far behind the track: placed right after the
    /// previous packet.
    Behind { secs: f64 },
    /// The capture time is this far ahead, beyond `Limits::max_gap_secs`:
    /// placed right after the previous packet, not filled.
    TooFarAhead { secs: f64 },
}

impl Verdict {
    /// Whether audio was lost before this packet: the saved track is not a
    /// faithful capture. Placing a packet by estimate keeps its audio, so it is
    /// a timing anomaly, not a loss.
    /// (`verdict_line` is what the reader acts on; this states the rule.)
    #[cfg(test)]
    fn is_loss(&self) -> bool {
        matches!(
            self,
            Verdict::Gap {
                no_audio: false,
                ..
            }
        )
    }
}

#[derive(Clone, Debug, PartialEq)]
pub struct Placement {
    /// Silence to emit, in order, before the packet itself.
    pub fill: Vec<Chunk>,
    /// End time to stamp on the packet.
    pub packet_end: f64,
    pub verdict: Verdict,
}

/// Where the emitted track has got to.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Timeline {
    /// Wall-clock time of the track's first frame. `None` until placed.
    origin: Option<f64>,
    /// Frames emitted (captured and filled) since `origin`.
    emitted: u64,
    /// Device position just past the previous packet, for the gap line.
    last_device_end: Option<u64>,
    /// Captured frames emitted so far.
    pub real_frames: u64,
    /// Silent frames emitted to keep real time.
    pub filled_frames: u64,
    /// Packets after a filled gap: audio lost, and nothing played
    /// (`Gap::no_audio`).
    pub gaps: u64,
    pub no_audio_gaps: u64,
    /// Packets placed after the previous one by estimate (untimed, behind, too
    /// far ahead).
    pub timing_anomalies: u64,
    /// How far the track end ran ahead of the last timed packet's capture time
    /// (seconds; negative = behind). Shows device-clock drift in the log.
    pub lead_secs: f64,
}

impl Timeline {
    /// Decide how to emit `packet`, and the timeline after emitting it.
    pub fn place(
        &self,
        cal: &Calibration,
        packet: &Packet,
        limits: &Limits,
    ) -> (Placement, Timeline) {
        let rate = f64::from(packet.sample_rate.max(1));
        let duration = f64::from(packet.frames) / rate;
        let measured_start = (!packet.timestamp_error && packet.qpc_100ns != 0).then(|| {
            cal.wall_secs + (packet.qpc_100ns as f64 - cal.qpc_100ns as f64) / 10_000_000.0
        });
        let mut next = self.clone();
        let device_skip_frames = self
            .last_device_end
            .filter(|_| !packet.new_device)
            .map(|end| packet.device_position as i64 - end as i64);
        next.last_device_end = Some(packet.device_position + u64::from(packet.frames));

        // The first packet fixes the origin: its own time, or — with none — when
        // it was read (it is then reported as untimed).
        let origin = *next
            .origin
            .get_or_insert_with(|| measured_start.unwrap_or(packet.read_secs - duration));
        let position = origin + next.emitted as f64 / rate;

        let mut fill = Vec::new();
        let verdict = match measured_start {
            None => Verdict::Untimed,
            Some(raw) if raw - position > limits.max_gap_secs => Verdict::TooFarAhead {
                secs: raw - position,
            },
            Some(raw) if position - raw > limits.behind_secs => Verdict::Behind {
                secs: position - raw,
            },
            Some(raw) => {
                let missing = ((raw - origin) * rate).round() as i64 - next.emitted as i64;
                if missing as f64 > limits.jitter_secs * rate {
                    let missing = missing as u64;
                    fill = silence(origin, next.emitted, missing, packet.sample_rate);
                    next.emitted += missing;
                    next.filled_frames += missing;
                    let secs = missing as f64 / rate;
                    Verdict::Gap {
                        secs,
                        device_skip_frames,
                        no_audio: packet.new_device || packet.waited_secs * 2.0 >= secs,
                    }
                } else {
                    Verdict::Continuous
                }
            }
        };

        next.emitted += u64::from(packet.frames);
        next.real_frames += u64::from(packet.frames);
        let end = origin + next.emitted as f64 / rate;
        match verdict {
            Verdict::Continuous => {}
            Verdict::Gap { no_audio: true, .. } => next.no_audio_gaps += 1,
            Verdict::Gap { .. } => next.gaps += 1,
            _ => next.timing_anomalies += 1,
        }
        if let (Some(raw), Verdict::Continuous | Verdict::Gap { .. }) = (measured_start, verdict) {
            next.lead_secs = end - (raw + duration);
        }
        let placement = Placement {
            fill,
            packet_end: end,
            verdict,
        };
        (placement, next)
    }
}

/// `frames` of silence starting at track frame `from_frame`, cut into chunks of
/// at most one second, each stamped with its end time on the track.
fn silence(origin: f64, from_frame: u64, frames: u64, sample_rate: u32) -> Vec<Chunk> {
    let rate = sample_rate.max(1);
    let mut chunks = Vec::new();
    let mut emitted = 0u64;
    while emitted < frames {
        let size = (frames - emitted).min(u64::from(rate)) as u32;
        emitted += u64::from(size);
        chunks.push(Chunk {
            frames: size,
            end_secs: origin + (from_frame + emitted) as f64 / f64::from(rate),
        });
    }
    chunks
}

/// The stderr line for a packet that was not simply continuous, or `None`.
///
/// The Python reader (`SystemPCMCapture._diagnostic`) marks the remote track
/// incomplete for a line that starts with `[systap]` and contains `error`,
/// `dropped` or `overran`, and takes a line containing `error` as the failure
/// reason shown to the user. So only a loss is written as `[systap] dropped`;
/// "no audio" and timing anomalies have prefixes of their own the reader logs
/// without counting, and no line contains `error`. The raw packet values are
/// kept on the line so the RunLog shows why the packet was judged as it was.
pub fn verdict_line(verdict: &Verdict, packet: &Packet, fill_frames: u64) -> Option<String> {
    let raw = raw_values(packet);
    let waited_ms = packet.waited_secs * 1000.0;
    let line = match verdict {
        Verdict::Continuous => return None,
        Verdict::Gap {
            secs,
            device_skip_frames,
            no_audio: true,
        } => format!(
            "[systap:idle] no audio for {secs:.3}s before a packet, filled with {fill_frames} silent frames, \
             waited_ms={waited_ms:.1} device_skip_frames={} ({raw})",
            skip_text(*device_skip_frames)
        ),
        Verdict::Gap {
            secs,
            device_skip_frames,
            no_audio: false,
        } => format!(
            "[systap] dropped: {secs:.3}s of audio did not reach the capture loop before a packet, \
             filled with {fill_frames} silent frames, waited_ms={waited_ms:.1} device_skip_frames={} ({raw})",
            skip_text(*device_skip_frames)
        ),
        Verdict::Untimed => {
            format!("[systap:timing] packet without a usable time, placed after the previous one ({raw})")
        }
        Verdict::Behind { secs } => format!(
            "[systap:timing] packet time {secs:.3}s behind the track, placed after the previous one ({raw})"
        ),
        Verdict::TooFarAhead { secs } => format!(
            "[systap:timing] packet time {secs:.3}s ahead of the track, too far to fill, \
             placed after the previous one ({raw})"
        ),
    };
    Some(line)
}

fn skip_text(device_skip_frames: Option<i64>) -> String {
    device_skip_frames.map_or_else(|| "unknown".to_string(), |n| n.to_string())
}

fn raw_values(packet: &Packet) -> String {
    format!(
        "qpc_100ns={} device_position={} frames={} rate={} timestamp_flag={} discontinuity={}",
        packet.qpc_100ns,
        packet.device_position,
        packet.frames,
        packet.sample_rate,
        u8::from(packet.timestamp_error),
        u8::from(packet.discontinuity)
    )
}

/// Totals for the RunLog. Uses its own prefix so the reader logs it without
/// treating it as a capture problem, whatever the field names contain.
pub fn stats_line(timeline: &Timeline) -> String {
    format!(
        "[systap:stats] timeline real_frames={} filled_frames={} gaps={} no_audio_gaps={} timing_anomalies={} lead_ms={:.1}",
        timeline.real_frames,
        timeline.filled_frames,
        timeline.gaps,
        timeline.no_audio_gaps,
        timeline.timing_anomalies,
        timeline.lead_secs * 1000.0
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    const RATE: u32 = 48_000;
    const CAL: Calibration = Calibration {
        qpc_100ns: 1_000_000_000,
        wall_secs: 1_000.0,
    };

    fn device_at(t: f64) -> u64 {
        ((t - 900.0) * f64::from(RATE)).round() as u64
    }

    /// A packet whose first frame was captured at wall time `start`.
    fn packet_at(start: f64, frames: u32, rate: u32) -> Packet {
        let qpc = CAL.qpc_100ns as f64 + (start - CAL.wall_secs) * 10_000_000.0;
        Packet {
            qpc_100ns: qpc.round() as u64,
            device_position: device_at(start),
            frames,
            sample_rate: rate,
            timestamp_error: false,
            discontinuity: false,
            read_secs: start + f64::from(frames) / f64::from(rate),
            waited_secs: 0.0,
            new_device: false,
        }
    }

    fn at(start: f64) -> Packet {
        packet_at(start, 480, RATE)
    }

    fn untimed(read_secs: f64) -> Packet {
        Packet {
            qpc_100ns: 0,
            read_secs,
            ..at(read_secs - 0.01)
        }
    }

    struct Run {
        placements: Vec<Placement>,
        timeline: Timeline,
    }

    impl Run {
        fn filled(&self) -> u64 {
            self.placements
                .iter()
                .flat_map(|p| &p.fill)
                .map(|c| u64::from(c.frames))
                .sum()
        }
    }

    fn run(packets: &[Packet]) -> Run {
        let mut timeline = Timeline::default();
        let placements = packets
            .iter()
            .map(|packet| {
                let (placement, next) = timeline.place(&CAL, packet, &Limits::default());
                timeline = next;
                placement
            })
            .collect();
        Run {
            placements,
            timeline,
        }
    }

    #[test]
    fn calibration_takes_the_counter_midpoint_and_reports_the_width() {
        let (cal, width) = Calibration::from_reads(1_000, 5.0, 1_200);
        assert_eq!(
            cal,
            Calibration {
                qpc_100ns: 1_100,
                wall_secs: 5.0
            }
        );
        assert_eq!(width, 200);
        assert_eq!(Calibration::from_reads(1_200, 5.0, 1_000).1, 200);
    }

    #[test]
    fn back_to_back_packets_are_continuous_and_stamped_with_their_ends() {
        let r = run(&[at(1_000.0), at(1_000.01), at(1_000.02)]);
        assert!(r
            .placements
            .iter()
            .all(|p| p.verdict == Verdict::Continuous && p.fill.is_empty()));
        assert!((r.placements[2].packet_end - 1_000.03).abs() < 1e-9);
        assert_eq!(r.timeline.real_frames, 3 * 480);
    }

    #[test]
    fn jitter_within_tolerance_is_normal_and_does_not_pile_up() {
        let r = run(&[at(1_000.0), at(1_000.013), at(1_000.020_5)]);
        assert_eq!(r.filled(), 0);
        // Stamps wobbling ±3 ms around real time never fill: each packet is
        // compared with where the track is, not with the one before it.
        let packets: Vec<_> = (0..100)
            .map(|i| at(1_000.0 + f64::from(i) * 0.01 + if i % 2 == 0 { 0.003 } else { -0.003 }))
            .collect();
        assert_eq!(run(&packets).filled(), 0);
    }

    #[test]
    fn a_gap_is_filled_with_one_second_chunks_ending_where_the_packet_starts() {
        let r = run(&[at(1_000.0), at(1_002.51)]);
        let fill = &r.placements[1].fill;
        assert_eq!(r.filled(), (2.5 * f64::from(RATE)) as u64);
        assert!(fill.iter().all(|c| c.frames <= RATE));
        assert!((fill.last().unwrap().end_secs - 1_002.51).abs() < 1e-9);
        assert!((r.placements[1].packet_end - 1_002.52).abs() < 1e-9);
    }

    #[test]
    fn gap_just_over_tolerance_gets_a_short_fill() {
        let r = run(&[at(1_000.0), at(1_000.016)]);
        assert!(matches!(r.placements[1].verdict, Verdict::Gap { .. }));
        assert_eq!(r.filled(), 288); // 6 ms
    }

    // PR #2696 review: a gap the capture loop spent waiting for the engine is
    // nothing played, not a loss; one it spent reading is a loss.
    #[test]
    fn a_gap_spent_waiting_is_no_audio_and_one_spent_reading_is_a_loss() {
        let gap_after = |waited_secs: f64| {
            let mut second = at(1_001.51);
            second.waited_secs = waited_secs;
            run(&[at(1_000.0), second]).placements[1].verdict
        };
        // Nothing played for 1.5 s: the loop waited (through timeouts) all along.
        let idle = gap_after(1.5);
        assert!(matches!(idle, Verdict::Gap { no_audio: true, .. }));
        assert!(!idle.is_loss());
        // At least half the gap waited still counts as the engine sending nothing.
        assert!(matches!(
            gap_after(0.75),
            Verdict::Gap { no_audio: true, .. }
        ));
        // The loop was reading (an overflow, a glitch): audio was lost.
        let lost = gap_after(0.0);
        assert!(matches!(
            lost,
            Verdict::Gap {
                no_audio: false,
                ..
            }
        ));
        assert!(lost.is_loss());
        assert!(matches!(
            gap_after(0.7),
            Verdict::Gap {
                no_audio: false,
                ..
            }
        ));
    }

    // A buffer overflow while reading every 10 ms (2026-10-21 recordings: 384
    // to 1,824 frames) and the ~0.2 s the engine pauses loopback when playback
    // starts (2026-10-22 18:11:57: waited 222 ms) fall on the two sides.
    #[test]
    fn recorded_gaps_fall_on_the_expected_side() {
        let mut overflow = at(1_000.028);
        overflow.discontinuity = true;
        let r = run(&[at(1_000.0), overflow]);
        assert!(matches!(
            r.placements[1].verdict,
            Verdict::Gap {
                no_audio: false,
                ..
            }
        ));
        assert_eq!((r.timeline.gaps, r.timeline.no_audio_gaps), (1, 0));
        let mut resume = at(1_000.211);
        resume.discontinuity = true;
        resume.waited_secs = 0.222;
        let r = run(&[at(1_000.0), resume]);
        assert!(matches!(
            r.placements[1].verdict,
            Verdict::Gap { no_audio: true, .. }
        ));
        assert_eq!((r.timeline.gaps, r.timeline.no_audio_gaps), (0, 1));
    }

    #[test]
    fn gap_reports_how_far_the_device_position_moved() {
        let skip_of = |advance: u64| {
            let first = at(1_000.0);
            let mut second = at(1_001.51);
            second.device_position = first.device_position + advance;
            match run(&[first, second]).placements[1].verdict {
                Verdict::Gap {
                    device_skip_frames, ..
                } => device_skip_frames,
                other => panic!("{other:?}"),
            }
        };
        assert_eq!(skip_of(480 + 72_000), Some(72_000));
        assert_eq!(skip_of(480), Some(0));
    }

    // #3509: moving to another device mid-recording. The gap before its first
    // packet is filled as no audio (not a loss, so the reader does not mark
    // the recording incomplete), and the old device's position is not compared
    // with the new one's.
    #[test]
    fn the_gap_before_a_new_device_is_no_audio_not_a_loss() {
        let first = at(1_000.0);
        let mut moved = at(1_001.5);
        moved.new_device = true;
        moved.device_position = 0;
        let r = run(&[first, moved]);
        match r.placements[1].verdict {
            Verdict::Gap {
                no_audio,
                device_skip_frames,
                ..
            } => {
                assert!(no_audio);
                assert_eq!(device_skip_frames, None);
            }
            other => panic!("{other:?}"),
        }
        assert_eq!((r.timeline.gaps, r.timeline.no_audio_gaps), (0, 1));
        assert_eq!(r.filled(), 72_000 - 480);
        let line = verdict_line(&r.placements[1].verdict, &moved, r.filled()).unwrap();
        assert!(line.starts_with("[systap:idle]"), "{line}");
        assert!(!line.contains("dropped"), "{line}");
        // Without the mark the same gap, read without waiting, is a loss.
        moved.new_device = false;
        assert!(matches!(
            run(&[first, moved]).placements[1].verdict,
            Verdict::Gap {
                no_audio: false,
                ..
            }
        ));
    }

    #[test]
    fn a_late_first_read_starts_the_track_at_the_capture_time() {
        let mut first = at(1_000.0);
        first.read_secs = 1_000.5;
        let r = run(&[first]);
        assert!((r.placements[0].packet_end - 1_000.01).abs() < 1e-9);
    }

    // No usable time: right after the previous packet, logged, not filled.
    #[test]
    fn an_untimed_packet_goes_after_the_previous_one() {
        let mut bad = at(1_003.0);
        bad.timestamp_error = true;
        let r = run(&[at(1_000.0), bad, untimed(1_005.0)]);
        assert_eq!(r.placements[1].verdict, Verdict::Untimed);
        assert_eq!(r.placements[2].verdict, Verdict::Untimed);
        assert_eq!(r.filled(), 0);
        assert!((r.placements[2].packet_end - 1_000.03).abs() < 1e-9);
        assert_eq!(r.timeline.timing_anomalies, 2);
        assert!(!r.placements[1].verdict.is_loss());
    }

    // The first packet without a time starts the track when it was read.
    #[test]
    fn an_untimed_first_packet_starts_the_track_when_it_was_read() {
        let r = run(&[untimed(1_000.02), at(1_001.0)]);
        assert!((r.placements[0].packet_end - 1_000.02).abs() < 1e-9);
        assert!(matches!(r.placements[1].verdict, Verdict::Gap { .. }));
    }

    #[test]
    fn a_time_behind_the_track_goes_after_the_previous_one() {
        let r = run(&[at(1_000.0), at(1_000.01), at(999.0)]);
        assert!(
            matches!(r.placements[2].verdict, Verdict::Behind { secs } if (secs - 1.02).abs() < 1e-6)
        );
        assert!((r.placements[2].packet_end - 1_000.03).abs() < 1e-9);
        assert_eq!(r.filled(), 0);
        // A little behind is jitter.
        let r = run(&[at(1_000.0), at(1_000.0)]);
        assert_eq!(r.placements[1].verdict, Verdict::Continuous);
    }

    #[test]
    fn a_jump_too_far_ahead_is_not_filled() {
        let r = run(&[at(1_000.0), at(1_000.0 + 4.0 * 3_600.0)]);
        assert!(matches!(
            r.placements[1].verdict,
            Verdict::TooFarAhead { .. }
        ));
        assert_eq!(r.filled(), 0);
        assert!((r.placements[1].packet_end - 1_000.02).abs() < 1e-9);
    }

    #[test]
    fn counters_follow_the_verdicts() {
        let mut idle = at(1_002.0);
        idle.waited_secs = 1.0;
        let r = run(&[
            at(1_000.0),      // start
            at(1_001.0),      // lost
            idle,             // no audio
            untimed(1_003.0), // timing
            at(990.0),        // timing (behind)
        ]);
        assert_eq!(
            (
                r.timeline.gaps,
                r.timeline.no_audio_gaps,
                r.timeline.timing_anomalies
            ),
            (1, 1, 2)
        );
        assert_eq!(r.timeline.real_frames, 5 * 480);
    }

    #[test]
    fn lead_shows_how_far_the_track_ran_ahead_of_the_clock() {
        let r = run(&[at(1_000.0), at(1_000.009_8)]);
        assert!((r.timeline.lead_secs - 0.0002).abs() < 1e-6);
    }

    /// What `SystemPCMCapture._diagnostic` treats as an incomplete capture.
    fn reader_marks_incomplete(line: &str) -> bool {
        line.starts_with("[systap]")
            && ["error", "dropped", "overran"]
                .iter()
                .any(|w| line.contains(w))
    }

    #[test]
    fn only_a_loss_is_read_as_incomplete_and_no_line_reads_as_an_error() {
        let packet = at(1_000.0);
        let lines = |verdict: Verdict| verdict_line(&verdict, &packet, 480).expect("has a line");
        let gap = |no_audio| Verdict::Gap {
            secs: 0.01,
            device_skip_frames: None,
            no_audio,
        };
        assert!(reader_marks_incomplete(&lines(gap(false))));
        for fine in [
            gap(true),
            Verdict::Untimed,
            Verdict::Behind { secs: 1.0 },
            Verdict::TooFarAhead { secs: 99_999.0 },
        ] {
            let line = lines(fine);
            assert!(!reader_marks_incomplete(&line), "{line}");
            assert!(!line.contains("error"), "{line}");
        }
        assert_eq!(verdict_line(&Verdict::Continuous, &packet, 0), None);
    }

    /// The exact lines `tests/commands/test_shepherd_pcm_capture.py` feeds the
    /// Python reader. Change both together.
    #[test]
    fn golden_lines_shared_with_the_python_reader_test() {
        let mut packet = at(1_000.0);
        packet.qpc_100ns = 123_456_789;
        packet.device_position = 96_000;
        packet.discontinuity = true;
        let lost = Verdict::Gap {
            secs: 0.018,
            device_skip_frames: Some(864),
            no_audio: false,
        };
        assert_eq!(
            verdict_line(&lost, &packet, 864).unwrap(),
            "[systap] dropped: 0.018s of audio did not reach the capture loop before a packet, \
             filled with 864 silent frames, waited_ms=0.0 device_skip_frames=864 \
             (qpc_100ns=123456789 device_position=96000 frames=480 rate=48000 timestamp_flag=0 discontinuity=1)"
        );
        let mut waited = packet;
        waited.discontinuity = false;
        waited.waited_secs = 1.5;
        let idle = Verdict::Gap {
            secs: 1.5,
            device_skip_frames: Some(480),
            no_audio: true,
        };
        assert_eq!(
            verdict_line(&idle, &waited, 72_000).unwrap(),
            "[systap:idle] no audio for 1.500s before a packet, filled with 72000 silent frames, \
             waited_ms=1500.0 device_skip_frames=480 \
             (qpc_100ns=123456789 device_position=96000 frames=480 rate=48000 timestamp_flag=0 discontinuity=0)"
        );
        assert_eq!(
            verdict_line(&Verdict::Behind { secs: 1.02 }, &waited, 0).unwrap(),
            "[systap:timing] packet time 1.020s behind the track, placed after the previous one \
             (qpc_100ns=123456789 device_position=96000 frames=480 rate=48000 timestamp_flag=0 discontinuity=0)"
        );
        let timeline = Timeline {
            real_frames: 1,
            filled_frames: 2,
            gaps: 4,
            no_audio_gaps: 7,
            timing_anomalies: 5,
            lead_secs: 0.0062,
            ..Timeline::default()
        };
        assert_eq!(
            stats_line(&timeline),
            "[systap:stats] timeline real_frames=1 filled_frames=2 gaps=4 no_audio_gaps=7 timing_anomalies=5 lead_ms=6.2"
        );
    }

    #[test]
    fn stats_line_is_never_read_as_a_capture_problem() {
        let line = stats_line(&Timeline::default());
        assert!(line.starts_with("[systap:stats]"));
        assert!(!reader_marks_incomplete(&line), "{line}");
    }
}
