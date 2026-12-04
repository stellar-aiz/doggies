import AVFoundation
import Foundation
import ScreenCaptureKit
import Speech

/// Common surface for native (SpeechAnalyzer) capture implementations.
@available(macOS 26.0, *)
protocol NativeCapture: AnyObject {
    func start(onTranscript: @escaping (String) -> Void) async throws
    func stop()
}

/// Shared SpeechAnalyzer wiring: ja-JP transcriber + AsyncStream pipe.
@available(macOS 26.0, *)
final class NativeAnalyzerPipe {
    let transcriber: SpeechTranscriber
    let analyzer: SpeechAnalyzer
    let analyzerFormat: AVAudioFormat
    private let inputStream: AsyncStream<AnalyzerInput>
    let continuation: AsyncStream<AnalyzerInput>.Continuation
    private var analyzerTask: Task<Void, Error>?
    private var consumerTask: Task<Void, Error>?

    init(language: String) async throws {
        // ``language`` は ISO 639-1 (ja / en) または BCP-47 (ja-JP) のどちらでも受ける。
        // 言語によって locale サフィックスが異なる (ja-JP / en-US …) ため、"-JP" を
        // ハードコードせず supportedLocales の prefix 一致から解決する (#753)。
        let supported = await SpeechTranscriber.supportedLocales
        guard let matched = supported.first(where: { $0.identifier(.bcp47).hasPrefix(language) }) else {
            let ids = supported.map { $0.identifier(.bcp47) }.joined(separator: ", ")
            throw NSError(
                domain: "doggies-systap", code: 10,
                userInfo: [
                    NSLocalizedDescriptionKey: "SpeechAnalyzer does not support locale '\(language)'. Available: \(ids)"
                ])
        }
        let locale = matched

        let t = SpeechTranscriber(
            locale: locale,
            transcriptionOptions: [],
            reportingOptions: [],
            attributeOptions: []
        )
        if let install = try await AssetInventory.assetInstallationRequest(supporting: [t]) {
            fputs("[systap] downloading speech assets (first run)...\n", stderr)
            try await install.downloadAndInstall()
        }
        self.transcriber = t
        self.analyzer = SpeechAnalyzer(modules: [t])

        guard let fmt = await SpeechAnalyzer.bestAvailableAudioFormat(compatibleWith: [t]) else {
            throw NSError(
                domain: "doggies-systap", code: 11,
                userInfo: [NSLocalizedDescriptionKey: "no compatible audio format from SpeechAnalyzer"])
        }
        self.analyzerFormat = fmt

        let (s, c) = AsyncStream.makeStream(of: AnalyzerInput.self)
        self.inputStream = s
        self.continuation = c
    }

    func startAnalyzer(onTranscript: @escaping (String) -> Void) {
        analyzerTask = Task { [weak self] in
            guard let self else { return }
            try await self.analyzer.start(inputSequence: self.inputStream)
        }
        consumerTask = Task { [weak self] in
            guard let self else { return }
            for try await result in self.transcriber.results where result.isFinal {
                let text = String(result.text.characters)
                if !text.isEmpty {
                    onTranscript(text)
                }
            }
        }
    }

    func finish() async {
        continuation.finish()
        try? await analyzer.finalizeAndFinishThroughEndOfInput()
        _ = await analyzerTask?.result
        _ = await consumerTask?.result
    }
}

// MARK: - System audio (ScreenCaptureKit → SpeechAnalyzer)

@available(macOS 26.0, *)
final class NativeSystemCapture: NSObject, NativeCapture, SCStreamDelegate, SCStreamOutput, @unchecked Sendable {
    private let language: String
    private var pipe: NativeAnalyzerPipe?
    private var stream: SCStream?
    private let sourceSampleRate: Double = 48000
    private let lock = NSLock()
    private var pending: [Float] = []
    private let chunkOutFrames = 1600  // 100ms at 16kHz

    init(language: String) {
        self.language = language
    }

    func start(onTranscript: @escaping (String) -> Void) async throws {
        let pipe = try await NativeAnalyzerPipe(language: language)
        self.pipe = pipe
        pipe.startAnalyzer(onTranscript: onTranscript)

        let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: false)
        guard let display = content.displays.first else {
            throw NSError(
                domain: "doggies-systap", code: 12,
                userInfo: [NSLocalizedDescriptionKey: "no display found"])
        }
        let config = SCStreamConfiguration()
        config.capturesAudio = true
        config.excludesCurrentProcessAudio = true
        config.sampleRate = Int(sourceSampleRate)
        config.channelCount = 1
        let filter = SCContentFilter(display: display, excludingWindows: [])
        let s = SCStream(filter: filter, configuration: config, delegate: self)
        try s.addStreamOutput(self, type: .audio, sampleHandlerQueue: .global())
        try await s.startCapture()
        stream = s
    }

    func stop() {
        guard let s = stream else { return }
        stream = nil
        let sem = DispatchSemaphore(value: 0)
        Task.detached { [pipe] in
            try? await s.stopCapture()
            await pipe?.finish()
            sem.signal()
        }
        _ = sem.wait(timeout: .now() + 3.0)
    }

    func stream(_ stream: SCStream, didStopWithError error: Error) {
        fputs("[systap] SCStream stopped: \(error)\n", stderr)
    }

    func stream(_ stream: SCStream, didOutputSampleBuffer sampleBuffer: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .audio else { return }
        guard let samples = extractFloats(from: sampleBuffer) else { return }
        ingest(srcSamples: samples)
    }

    private func extractFloats(from buffer: CMSampleBuffer) -> [Float]? {
        guard let bb = CMSampleBufferGetDataBuffer(buffer) else { return nil }
        var length = 0
        var dp: UnsafeMutablePointer<CChar>?
        guard
            CMBlockBufferGetDataPointer(
                bb, atOffset: 0, lengthAtOffsetOut: nil, totalLengthOut: &length, dataPointerOut: &dp)
                == kCMBlockBufferNoErr,
            let dp
        else { return nil }
        let count = length / MemoryLayout<Float>.size
        let p = UnsafeRawPointer(dp).assumingMemoryBound(to: Float.self)
        return Array(UnsafeBufferPointer(start: p, count: count))
    }

    private func ingest(srcSamples: [Float]) {
        // Downsample 48k → 16k linear interp
        let ratio = 16000.0 / sourceSampleRate
        let outCount = Int(Double(srcSamples.count) * ratio)
        var down = [Float](repeating: 0, count: outCount)
        for i in 0..<outCount {
            let srcIdx = Double(i) / ratio
            let lo = Int(srcIdx)
            let hi = min(lo + 1, srcSamples.count - 1)
            let frac = Float(srcIdx - Double(lo))
            down[i] = srcSamples[lo] * (1 - frac) + srcSamples[hi] * frac
        }

        lock.lock()
        pending.append(contentsOf: down)
        while pending.count >= chunkOutFrames {
            let chunk = Array(pending.prefix(chunkOutFrames))
            pending.removeFirst(chunkOutFrames)
            lock.unlock()
            emitChunk(chunk)
            lock.lock()
        }
        lock.unlock()
    }

    private func emitChunk(_ floats: [Float]) {
        guard let pipe else { return }
        guard let buf = AVAudioPCMBuffer(pcmFormat: pipe.analyzerFormat, frameCapacity: AVAudioFrameCount(floats.count))
        else { return }
        buf.frameLength = AVAudioFrameCount(floats.count)
        if let p = buf.int16ChannelData?[0] {
            for i in 0..<floats.count {
                let clamped = max(-1.0, min(1.0, floats[i]))
                p[i] = Int16(clamped * 32767)
            }
        } else if let p = buf.floatChannelData?[0] {
            for i in 0..<floats.count {
                p[i] = floats[i]
            }
        }
        pipe.continuation.yield(AnalyzerInput(buffer: buf))
    }
}

// MARK: - Mic (AVAudioEngine → SpeechAnalyzer)

@available(macOS 26.0, *)
final class NativeMicCapture: NativeCapture, @unchecked Sendable {
    private let language: String
    private var pipe: NativeAnalyzerPipe?
    private var engine: AVAudioEngine?
    private let lock = NSLock()
    private var pending: [Float] = []
    private let chunkOutFrames = 1600  // 100ms at 16kHz
    private let ingestQueue = DispatchQueue(label: "doggies-systap.mic.ingest")

    init(language: String) {
        self.language = language
    }

    func start(onTranscript: @escaping (String) -> Void) async throws {
        let pipe = try await NativeAnalyzerPipe(language: language)
        self.pipe = pipe
        pipe.startAnalyzer(onTranscript: onTranscript)

        let engine = AVAudioEngine()
        let inputNode = engine.inputNode
        let inputFormat = inputNode.outputFormat(forBus: 0)
        let inputSampleRate = inputFormat.sampleRate
        guard inputSampleRate > 0 else {
            throw NSError(
                domain: "doggies-systap", code: 13,
                userInfo: [NSLocalizedDescriptionKey: "AVAudioEngine inputNode has no format (mic permission denied?)"])
        }
        fputs("[systap] mic input format: \(inputFormat)\n", stderr)

        // Move converter work off the audio thread to avoid SIGTRAP we saw in poc-mic.
        // The tap copies raw samples, then ingestQueue does conversion + chunking + yield.
        let ratio = 16000.0 / inputSampleRate
        inputNode.installTap(onBus: 0, bufferSize: 4096, format: inputFormat) { [weak self] buffer, _ in
            guard let self else { return }
            // Extract Float32 samples (mono) — assumes 1 channel; if stereo, take channel 0.
            guard let p = buffer.floatChannelData?[0] else { return }
            let count = Int(buffer.frameLength)
            let samples = Array(UnsafeBufferPointer(start: p, count: count))
            self.ingestQueue.async {
                self.ingest(srcSamples: samples, ratio: ratio)
            }
        }
        try engine.start()
        self.engine = engine
    }

    func stop() {
        if let e = engine {
            e.inputNode.removeTap(onBus: 0)
            e.stop()
            engine = nil
        }
        let sem = DispatchSemaphore(value: 0)
        Task.detached { [pipe] in
            await pipe?.finish()
            sem.signal()
        }
        _ = sem.wait(timeout: .now() + 3.0)
    }

    private func ingest(srcSamples: [Float], ratio: Double) {
        let outCount = Int(Double(srcSamples.count) * ratio)
        if outCount == 0 { return }
        var down = [Float](repeating: 0, count: outCount)
        for i in 0..<outCount {
            let srcIdx = Double(i) / ratio
            let lo = Int(srcIdx)
            let hi = min(lo + 1, srcSamples.count - 1)
            let frac = Float(srcIdx - Double(lo))
            down[i] = srcSamples[lo] * (1 - frac) + srcSamples[hi] * frac
        }

        lock.lock()
        pending.append(contentsOf: down)
        while pending.count >= chunkOutFrames {
            let chunk = Array(pending.prefix(chunkOutFrames))
            pending.removeFirst(chunkOutFrames)
            lock.unlock()
            emitChunk(chunk)
            lock.lock()
        }
        lock.unlock()
    }

    private func emitChunk(_ floats: [Float]) {
        guard let pipe else { return }
        guard let buf = AVAudioPCMBuffer(pcmFormat: pipe.analyzerFormat, frameCapacity: AVAudioFrameCount(floats.count))
        else { return }
        buf.frameLength = AVAudioFrameCount(floats.count)
        if let p = buf.int16ChannelData?[0] {
            for i in 0..<floats.count {
                let clamped = max(-1.0, min(1.0, floats[i]))
                p[i] = Int16(clamped * 32767)
            }
        } else if let p = buf.floatChannelData?[0] {
            for i in 0..<floats.count {
                p[i] = floats[i]
            }
        }
        pipe.continuation.yield(AnalyzerInput(buffer: buf))
    }
}
