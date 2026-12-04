import Foundation
import ScreenCaptureKit

/// Captures system audio output using ScreenCaptureKit (macOS 13.0+).
///
/// Flow: SCStream (capturesAudio) → CMSampleBuffer → Float[] accumulation
/// → 5-second chunks → resample to 16kHz → WAV → whisper-cli → "[remote] text" on stdout
///
/// Advantage over Core Audio Taps: works with all output devices including Bluetooth (A2DP + HFP).
@available(macOS 13.0, *)
final class SystemAudioCapture: NSObject, SCStreamDelegate, SCStreamOutput, @unchecked Sendable {
    private var stream: SCStream?
    private let audioQueue = DispatchQueue(label: "doggies.systap.capture")
    private var pcmOutput: Bool = false
    private var packetSequence: UInt64 = 0
    private var captureClockOffset: Double?
    private var accumulatedSamples: [Float] = []
    private let samplesLock = NSLock()
    private var flushTimer: Timer?

    private let modelPath: String
    private let language: String
    private let chunkSeconds: Double
    private let threads: Int
    private var onTranscript: ((String) -> Void)?
    private let capturedSampleRate: Double = 48000

    init(modelPath: String, language: String = "ja", chunkSeconds: Double = 5, threads: Int = 4) {
        self.modelPath = modelPath
        self.language = language
        self.chunkSeconds = chunkSeconds
        self.threads = threads
    }

    func start(pcmOutput: Bool = false, onTranscript: @escaping (String) -> Void) async throws {
        self.pcmOutput = pcmOutput
        self.onTranscript = onTranscript

        // Enumerate shareable content (triggers Screen Recording permission prompt if needed)
        let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: false)
        guard let display = content.displays.first else {
            throw CaptureError.setupFailed("No display found")
        }

        let config = SCStreamConfiguration()
        config.capturesAudio = true
        config.excludesCurrentProcessAudio = true
        config.sampleRate = Int(capturedSampleRate)
        config.channelCount = 1  // mono: simpler extraction, sufficient for STT

        let filter = SCContentFilter(display: display, excludingWindows: [])
        let s = SCStream(filter: filter, configuration: config, delegate: self)
        try s.addStreamOutput(self, type: .audio, sampleHandlerQueue: audioQueue)
        try await s.startCapture()
        stream = s

        if pcmOutput { return }
        DispatchQueue.main.async { [weak self] in
            guard let self else { return }
            self.flushTimer = Timer.scheduledTimer(withTimeInterval: self.chunkSeconds, repeats: true) {
                [weak self] _ in
                self?.flushAndTranscribe()
            }
        }
    }

    func stop() {
        flushTimer?.invalidate()
        flushTimer = nil
        guard let s = stream else { return }
        stream = nil

        // Block until stopCapture completes: Foundation.exit(0) must not fire
        // while coreaudiod still holds HAL resources, otherwise macOS audio
        // output goes glitchy until `killall coreaudiod`.
        let semaphore = DispatchSemaphore(value: 0)
        Task.detached {
            try? await s.stopCapture()
            semaphore.signal()
        }
        if semaphore.wait(timeout: .now() + 3.0) == .timedOut {
            fputs("[systap] error: stopCapture timeout\n", stderr)
            return
        }
        audioQueue.sync {}
        if pcmOutput {
            FileHandle.standardOutput.write(Data("END1".utf8))
        }
    }

    deinit { stop() }

    // MARK: - SCStreamDelegate

    func stream(_ stream: SCStream, didStopWithError error: Error) {
        fputs("[systap] stream stopped with error: \(error)\n", stderr)
    }

    // MARK: - SCStreamOutput

    func stream(_ stream: SCStream, didOutputSampleBuffer sampleBuffer: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .audio else { return }
        guard let samples = extractSamples(from: sampleBuffer) else { return }
        if pcmOutput {
            // 保存専用protocol: magic, rate, frames, sequence, 収音終了の壁時計, Float32LE。
            var packet = Data("PCM1".utf8)
            packet.appendLE(UInt32(capturedSampleRate))
            packet.appendLE(UInt32(samples.count))
            packet.appendLE(packetSequence)
            let captureTime = CMTimeGetSeconds(CMSampleBufferGetPresentationTimeStamp(sampleBuffer))
            let duration = Double(samples.count) / capturedSampleRate
            if captureClockOffset == nil {
                captureClockOffset = Date().timeIntervalSince1970 - duration - captureTime
            }
            packet.appendLE((captureTime + captureClockOffset! + duration).bitPattern)
            for sample in samples { packet.appendLE(sample.bitPattern) }
            packetSequence += 1
            FileHandle.standardOutput.write(packet)
            return
        }
        samplesLock.lock()
        accumulatedSamples.append(contentsOf: samples)
        samplesLock.unlock()
    }

    private func extractSamples(from buffer: CMSampleBuffer) -> [Float]? {
        guard let blockBuffer = CMSampleBufferGetDataBuffer(buffer) else { return nil }
        var length = 0
        var dataPointer: UnsafeMutablePointer<CChar>?
        guard
            CMBlockBufferGetDataPointer(
                blockBuffer, atOffset: 0,
                lengthAtOffsetOut: nil, totalLengthOut: &length,
                dataPointerOut: &dataPointer
            ) == kCMBlockBufferNoErr, let dp = dataPointer
        else { return nil }
        let count = length / MemoryLayout<Float>.size
        let floatPtr = UnsafeRawPointer(dp).assumingMemoryBound(to: Float.self)
        return Array(UnsafeBufferPointer(start: floatPtr, count: count))
    }

    // MARK: - Flush → WAV → whisper-cli

    private func flushAndTranscribe() {
        samplesLock.lock()
        let samples = accumulatedSamples
        accumulatedSamples.removeAll(keepingCapacity: true)
        samplesLock.unlock()

        let minSamples = Int(capturedSampleRate * 0.5)
        guard samples.count > minSamples else { return }

        let rms = sqrt(samples.map { $0 * $0 }.reduce(0, +) / Float(samples.count))
        guard rms > 0.001 else { return }

        let capturedRate = Int(capturedSampleRate)
        Task.detached { [weak self] in
            guard let self else { return }
            let wavPath = NSTemporaryDirectory() + "doggies_systap_\(UUID().uuidString).wav"
            defer { try? FileManager.default.removeItem(atPath: wavPath) }

            let resampled = Self.resampleTo16k(samples: samples, fromRate: capturedRate)
            Self.writeWAV(samples: resampled, sampleRate: 16000, path: wavPath)

            if let text = self.transcribe(wavPath: wavPath) {
                self.onTranscript?(text)
            }
        }
    }

    // MARK: - Resample to 16kHz

    private static func resampleTo16k(samples: [Float], fromRate: Int) -> [Float] {
        guard fromRate != 16000 else { return samples }
        let ratio = Double(16000) / Double(fromRate)
        let outputCount = Int(Double(samples.count) * ratio)
        var output = [Float](repeating: 0, count: outputCount)
        for i in 0..<outputCount {
            let srcIdx = Double(i) / ratio
            let lo = Int(srcIdx)
            let hi = min(lo + 1, samples.count - 1)
            let frac = Float(srcIdx - Double(lo))
            output[i] = samples[lo] * (1 - frac) + samples[hi] * frac
        }
        return output
    }

    // MARK: - WAV writer (16-bit PCM mono)

    private static func writeWAV(samples: [Float], sampleRate: Int, path: String) {
        let numSamples = samples.count
        let bitsPerSample = 16
        let byteRate = sampleRate * bitsPerSample / 8
        let dataSize = numSamples * (bitsPerSample / 8)
        let fileSize = 36 + dataSize

        var data = Data(capacity: 44 + dataSize)
        data.append(contentsOf: "RIFF".utf8)
        data.appendLE(UInt32(fileSize))
        data.append(contentsOf: "WAVE".utf8)
        data.append(contentsOf: "fmt ".utf8)
        data.appendLE(UInt32(16))
        data.appendLE(UInt16(1))  // PCM
        data.appendLE(UInt16(1))  // mono
        data.appendLE(UInt32(sampleRate))
        data.appendLE(UInt32(byteRate))
        data.appendLE(UInt16(bitsPerSample / 8))
        data.appendLE(UInt16(bitsPerSample))
        data.append(contentsOf: "data".utf8)
        data.appendLE(UInt32(dataSize))

        for sample in samples {
            let clamped = max(-1.0, min(1.0, sample))
            data.appendLE(Int16(clamped * 32767))
        }
        try? data.write(to: URL(fileURLWithPath: path))
    }

    // MARK: - Transcribe

    private func transcribe(wavPath: String) -> String? {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/env")
        process.arguments = [
            "whisper-cli",
            "--model", modelPath,
            "--language", language,
            "--threads", String(threads),
            "--no-timestamps",
            wavPath,
        ]
        let pipe = Pipe()
        process.standardOutput = pipe
        process.standardError = FileHandle.nullDevice

        do {
            try process.run()
            process.waitUntilExit()
        } catch { return nil }

        guard process.terminationStatus == 0 else { return nil }

        let outputData = pipe.fileHandleForReading.readDataToEndOfFile()
        guard let output = String(data: outputData, encoding: .utf8) else { return nil }

        let lines = output.components(separatedBy: .newlines)
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
            .filter { !Self.isNoise($0) }

        let text = lines.joined(separator: " ")
        return text.isEmpty ? nil : text
    }

    private static func isNoise(_ line: String) -> Bool {
        let noise = [
            "ご視聴", "字幕", "チャンネル登録", "次の動画", "ありがとうございま",
            "[BLANK_AUDIO]", "[Start speaking]",
        ]
        if (line.hasPrefix("(") && line.hasSuffix(")")) || (line.hasPrefix("[") && line.hasSuffix("]")) { return true }
        if noise.contains(where: { line.contains($0) }) { return true }
        if line.count <= 3 { return true }
        return false
    }
}

// MARK: - Error

enum CaptureError: Error, LocalizedError {
    case setupFailed(String)
    var errorDescription: String? {
        switch self {
        case .setupFailed(let msg): return "Audio capture setup failed: \(msg)"
        }
    }
}
