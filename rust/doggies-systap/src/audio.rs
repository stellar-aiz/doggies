//! Pure audio math shared by the capture loop: PCM decoding, downmix, resampling,
//! level measurement and WAV serialization.
//!
//! Nothing here touches WASAPI, so it builds and unit-tests on any platform.

use std::fs::File;
use std::io::{self, BufWriter, Write};
use std::path::Path;

const TARGET_RATE: u32 = 16_000;

/// Interleaved PCM encodings this build decodes. A WASAPI shared-mode mix
/// format is 32-bit float in every configuration we have seen; 16-bit int is
/// kept because it is the one other format drivers are documented to report.
/// Anything else is rejected with a diagnostic in [`crate::capture`] rather
/// than decoded speculatively.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Encoding {
    F32,
    I16,
}

impl Encoding {
    fn bytes_per_sample(self) -> usize {
        match self {
            Encoding::F32 => 4,
            Encoding::I16 => 2,
        }
    }
}

/// Decode interleaved little-endian PCM into mono `f32` in `[-1.0, 1.0]`.
///
/// Channels are averaged rather than summed so a stereo mix keeps the same
/// level as a mono one. A trailing partial frame is dropped.
pub fn decode_to_mono(bytes: &[u8], encoding: Encoding, channels: u16) -> Vec<f32> {
    let channels = channels.max(1) as usize;
    let frame_bytes = encoding.bytes_per_sample() * channels;
    if frame_bytes == 0 {
        return Vec::new();
    }
    let mut out = Vec::with_capacity(bytes.len() / frame_bytes);
    for frame in bytes.chunks_exact(frame_bytes) {
        let mut acc = 0.0f32;
        for sample in frame.chunks_exact(encoding.bytes_per_sample()) {
            acc += match encoding {
                Encoding::F32 => f32::from_le_bytes([sample[0], sample[1], sample[2], sample[3]]),
                Encoding::I16 => i16::from_le_bytes([sample[0], sample[1]]) as f32 / 32768.0,
            };
        }
        out.push(acc / channels as f32);
    }
    out
}

/// Resample mono samples to 16 kHz by linear interpolation.
///
/// Mirrors the macOS implementation (`swift/doggies-systap`
/// `SystemAudioCapture.resampleTo16k`) so both platforms feed whisper-cli
/// audio of the same character.
pub fn resample_to_16k(samples: &[f32], from_rate: u32) -> Vec<f32> {
    if from_rate == TARGET_RATE || samples.is_empty() {
        return samples.to_vec();
    }
    let ratio = TARGET_RATE as f64 / from_rate as f64;
    let out_len = (samples.len() as f64 * ratio) as usize;
    let last = samples.len() - 1;
    (0..out_len)
        .map(|i| {
            let src = i as f64 / ratio;
            let lo = src as usize;
            let hi = (lo + 1).min(last);
            let frac = (src - lo as f64) as f32;
            samples[lo] * (1.0 - frac) + samples[hi] * frac
        })
        .collect()
}

/// Converts one device's mono samples to the recording's rate, packet by packet
/// (#3509). The recording keeps the rate it started with when the capture moves
/// to a device with another one.
///
/// Positions count from the device's first sample, so the output length follows
/// the input length without drift however the packets are cut. Linear
/// interpolation between neighbouring samples; the output stops one input
/// sample short of the latest packet and picks up there with the next one.
pub struct RateConverter {
    from: u32,
    to: u32,
    /// Input samples received before the current packet.
    consumed: u64,
    /// Output samples produced so far.
    produced: u64,
    /// The last input sample of the previous packet.
    last: f32,
}

impl RateConverter {
    pub fn new(from: u32, to: u32) -> RateConverter {
        RateConverter {
            from: from.max(1),
            to: to.max(1),
            consumed: 0,
            produced: 0,
            last: 0.0,
        }
    }

    pub fn convert(&mut self, samples: Vec<f32>) -> Vec<f32> {
        if self.from == self.to {
            return samples;
        }
        let Some(&tail) = samples.last() else {
            return Vec::new();
        };
        let start = self.consumed;
        let end = start + samples.len() as u64;
        let at = |index: u64| {
            if index < start {
                self.last
            } else {
                samples[(index - start) as usize]
            }
        };
        let step = f64::from(self.from) / f64::from(self.to);
        let mut out = Vec::with_capacity((samples.len() as f64 / step) as usize + 1);
        loop {
            let position = self.produced as f64 * step;
            let low = position.floor() as u64;
            if low + 1 >= end {
                break;
            }
            let frac = (position - low as f64) as f32;
            out.push(at(low) * (1.0 - frac) + at(low + 1) * frac);
            self.produced += 1;
        }
        self.consumed = end;
        self.last = tail;
        out
    }
}

pub fn rms(samples: &[f32]) -> f32 {
    if samples.is_empty() {
        return 0.0;
    }
    let sum: f32 = samples.iter().map(|s| s * s).sum();
    (sum / samples.len() as f32).sqrt()
}

/// Write mono samples as a 16-bit PCM WAV at [`TARGET_RATE`] — the only format
/// whisper-cli is fed.
pub fn write_wav_16k_mono(path: &Path, samples: &[f32]) -> io::Result<()> {
    const BITS: u16 = 16;
    let data_size = samples.len() as u32 * (BITS as u32 / 8);
    let mut w = BufWriter::new(File::create(path)?);

    w.write_all(b"RIFF")?;
    w.write_all(&(36 + data_size).to_le_bytes())?;
    w.write_all(b"WAVE")?;
    w.write_all(b"fmt ")?;
    w.write_all(&16u32.to_le_bytes())?;
    w.write_all(&1u16.to_le_bytes())?; // PCM
    w.write_all(&1u16.to_le_bytes())?; // mono
    w.write_all(&TARGET_RATE.to_le_bytes())?;
    w.write_all(&(TARGET_RATE * BITS as u32 / 8).to_le_bytes())?;
    w.write_all(&(BITS / 8).to_le_bytes())?;
    w.write_all(&BITS.to_le_bytes())?;
    w.write_all(b"data")?;
    w.write_all(&data_size.to_le_bytes())?;

    for s in samples {
        let clamped = s.clamp(-1.0, 1.0);
        w.write_all(&((clamped * 32767.0) as i16).to_le_bytes())?;
    }
    w.flush()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn decode_f32_stereo_averages_channels() {
        let mut bytes = Vec::new();
        bytes.extend_from_slice(&1.0f32.to_le_bytes());
        bytes.extend_from_slice(&0.0f32.to_le_bytes());
        let mono = decode_to_mono(&bytes, Encoding::F32, 2);
        assert_eq!(mono, vec![0.5]);
    }

    #[test]
    fn decode_i16_scales_to_unit_range() {
        let bytes = i16::MAX.to_le_bytes();
        let mono = decode_to_mono(&bytes, Encoding::I16, 1);
        assert!((mono[0] - 1.0).abs() < 1e-4);
    }

    #[test]
    fn decode_drops_trailing_partial_frame() {
        // 6 bytes = one complete i16 stereo frame (4 bytes) plus a stray half frame.
        let bytes = [0u8; 6];
        assert_eq!(decode_to_mono(&bytes, Encoding::I16, 2).len(), 1);
    }

    #[test]
    fn resample_48k_thirds_the_length() {
        let samples = vec![0.5f32; 4800];
        assert_eq!(resample_to_16k(&samples, 48_000).len(), 1600);
    }

    #[test]
    fn resample_is_identity_at_target_rate() {
        let samples = vec![0.1, 0.2, 0.3];
        assert_eq!(resample_to_16k(&samples, TARGET_RATE), samples);
    }

    #[test]
    fn resample_preserves_a_constant_signal() {
        let samples = vec![0.25f32; 441];
        for s in resample_to_16k(&samples, 44_100) {
            assert!((s - 0.25).abs() < 1e-6);
        }
    }

    // #3509: a device at another rate keeps the recording's rate, and the
    // length follows the input with no drift however the packets are cut.
    #[test]
    fn rate_converter_keeps_length_across_packets() {
        for (from, to) in [(16_000u32, 48_000u32), (48_000, 16_000), (44_100, 48_000)] {
            let mut converter = RateConverter::new(from, to);
            let mut out = 0usize;
            let mut fed = 0usize;
            for size in [160usize, 480, 7, 441, 1024].iter().cycle().take(500) {
                out += converter.convert(vec![0.5; *size]).len();
                fed += size;
            }
            let expected = fed as f64 * f64::from(to) / f64::from(from);
            assert!(
                (out as f64 - expected).abs() <= f64::from(to) / f64::from(from) + 1.0,
                "{from}->{to}: {out} vs {expected}"
            );
        }
    }

    #[test]
    fn rate_converter_gives_the_same_samples_however_packets_are_cut() {
        let signal: Vec<f32> = (0..4_800).map(|i| (i as f32 * 0.01).sin()).collect();
        let mut whole = RateConverter::new(16_000, 48_000);
        let mut expected = whole.convert(signal.clone());
        expected.extend(whole.convert(vec![0.0]));
        let mut cut = RateConverter::new(16_000, 48_000);
        let mut out = Vec::new();
        for part in signal.chunks(333) {
            out.extend(cut.convert(part.to_vec()));
        }
        out.extend(cut.convert(vec![0.0]));
        assert_eq!(out.len(), expected.len());
        for (a, b) in out.iter().zip(&expected) {
            assert!((a - b).abs() < 1e-6);
        }
    }

    #[test]
    fn rate_converter_is_identity_at_the_same_rate_and_keeps_a_constant() {
        let mut same = RateConverter::new(48_000, 48_000);
        assert_eq!(same.convert(vec![0.1, 0.2, 0.3]), vec![0.1, 0.2, 0.3]);
        let mut up = RateConverter::new(16_000, 48_000);
        for s in up.convert(vec![0.25; 160]) {
            assert!((s - 0.25).abs() < 1e-6);
        }
        assert!(RateConverter::new(16_000, 48_000)
            .convert(Vec::new())
            .is_empty());
    }

    #[test]
    fn rms_of_silence_is_zero() {
        assert_eq!(rms(&[0.0; 128]), 0.0);
        assert_eq!(rms(&[]), 0.0);
    }

    #[test]
    fn wav_has_44_byte_header_and_16bit_samples() {
        let dir = std::env::temp_dir().join(format!("doggies-systap-test-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("out.wav");
        write_wav_16k_mono(&path, &[0.0, 1.0, -1.0]).unwrap();
        let bytes = std::fs::read(&path).unwrap();
        assert_eq!(bytes.len(), 44 + 3 * 2);
        assert_eq!(&bytes[0..4], b"RIFF");
        assert_eq!(&bytes[8..12], b"WAVE");
        assert_eq!(
            u32::from_le_bytes(bytes[24..28].try_into().unwrap()),
            TARGET_RATE
        );
        assert_eq!(i16::from_le_bytes(bytes[46..48].try_into().unwrap()), 32767);
        std::fs::remove_dir_all(&dir).ok();
    }
}
