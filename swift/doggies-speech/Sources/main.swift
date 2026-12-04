/// doggies-speech: Apple SpeechAnalyzer (macOS 26+) で音声を転写する。
///
/// # ファイルモード（デフォルト）
///   doggies-speech <path-to-wav> [--locale ja-JP]
///
/// # ストリーミングモード
///   doggies-speech --stream [--locale ja-JP]
///   stdin: Int16 LE 16kHz mono のバイト列を逐次受け取り、
///   isFinal セグメントを stdout に 1 行ずつ出力する。
///
/// ## 設計メモ
/// - Kanary.app の dyld_info 解析より、SpeechAnalyzer は Int16 16kHz を要求する
///   (`bestAvailableAudioFormat` → `1ch 16000Hz Int16`)
/// - 終了は `finalizeAndFinishThroughEndOfInput()` が正しい API
///   (`finish(after: CMTime)` は誤りでクラッシュする)
/// - `analyzeSequence(AsyncSequence<AnalyzerInput>)` は Kanary も使わない
///   ファイルモード `analyzeSequence(from: AVAudioFile)` のみ Kanary の fixups に存在する
///
/// Exit codes: 0=成功  1=引数エラー  2=ファイル未存在  3=転写失敗

import AVFoundation
import CoreMedia
import Foundation
import Speech

@main
struct DoggiesSpeech {
    static func main() async {
        var args = Array(CommandLine.arguments.dropFirst())

        var localeID = "ja-JP"
        if let idx = args.firstIndex(of: "--locale"), idx + 1 < args.count {
            localeID = args[idx + 1]
            args.remove(at: idx + 1)
            args.remove(at: idx)
        }

        if args.contains("--stream") {
            if #available(macOS 26, *) {
                await runStreaming(localeID: localeID)
            } else {
                fputs("error: SpeechAnalyzer requires macOS 26 or newer\n", stderr)
                exit(3)
            }
            return
        }

        guard let path = args.first else {
            fputs("Usage: doggies-speech <path-to-wav> [--locale <BCP-47>]\n", stderr)
            fputs("       doggies-speech --stream [--locale <BCP-47>]\n", stderr)
            exit(1)
        }

        let url = URL(fileURLWithPath: path)
        guard FileManager.default.fileExists(atPath: url.path) else {
            fputs("error: file not found: \(path)\n", stderr)
            exit(2)
        }

        if #available(macOS 26, *) {
            await runFile(url: url, localeID: localeID)
        } else {
            fputs("error: SpeechAnalyzer requires macOS 26 or newer\n", stderr)
            exit(3)
        }
    }
}

// MARK: - ストリーミングモード

@available(macOS 26, *)
func runStreaming(localeID: String) async {
    // stdin: Int16 LE 16kHz mono
    // stdout: isFinal セグメントを 1 行ずつ出力（fflush で即時フラッシュ）
    let transcriber = SpeechTranscriber(
        locale: Locale(identifier: localeID),
        transcriptionOptions: [],
        reportingOptions: [],
        attributeOptions: []
    )
    // locale の GeneralASR アセットが未DLだと SpeechAnalyzer は音声投入直後に
    // SFSpeechErrorDomain Code=4 で死ぬ (#1103)。systap (SpeechAnalyzerCapture.swift) と
    // 同様に、analyzer を回す前に初回のみ asset を取得しておく。
    do {
        if let install = try await AssetInventory.assetInstallationRequest(supporting: [transcriber]) {
            fputs("downloading speech assets (first run)...\n", stderr)
            try await install.downloadAndInstall()
        }
    } catch {
        fputs("error: speech asset install failed: \(error)\n", stderr)
        exit(3)
    }
    let analyzer = SpeechAnalyzer(modules: [transcriber])

    // SpeechAnalyzer が要求するフォーマット: 1ch 16000Hz Int16
    guard let int16Format = AVAudioFormat(
        commonFormat: .pcmFormatInt16,
        sampleRate: 16000, channels: 1, interleaved: true
    ) else {
        fputs("error: could not create Int16 audio format\n", stderr)
        exit(3)
    }

    let framesPerChunk: AVAudioFrameCount = 1600  // 100ms @ 16kHz
    let bytesPerChunk = Int(framesPerChunk) * 2   // Int16 = 2 bytes/sample

    let (stream, continuation) = AsyncStream<AnalyzerInput>.makeStream(bufferingPolicy: .bufferingNewest(50))

    // stdin 読み取りタスク（detached: FileHandle のブロッキング読み込みを隔離）
    let readerTask = Task.detached {
        let stdin = FileHandle.standardInput
        var carry = Data()
        var sampleOffset: Int64 = 0

        while true {
            let data = stdin.readData(ofLength: bytesPerChunk)
            if data.isEmpty { break }
            carry.append(data)

            while carry.count >= bytesPerChunk {
                let slice = carry.prefix(bytesPerChunk)
                carry.removeFirst(bytesPerChunk)
                if let buf = makeInt16Buffer(format: int16Format,
                                             frames: framesPerChunk,
                                             data: slice) {
                    let ts = CMTime(value: CMTimeValue(sampleOffset),
                                   timescale: CMTimeScale(int16Format.sampleRate))
                    if case .dropped = continuation.yield(AnalyzerInput(buffer: buf, bufferStartTime: ts)) {
                        fputs("[speech:live_skipped] frames=1600 sample_rate=16000\n", stderr)
                    }
                    sampleOffset += Int64(framesPerChunk)
                }
            }
        }
        // 末尾の端数フレームを処理
        if carry.count >= 2 {
            let frames = AVAudioFrameCount(carry.count / 2)
            if let buf = makeInt16Buffer(format: int16Format, frames: frames, data: carry) {
                let ts = CMTime(value: CMTimeValue(sampleOffset),
                               timescale: CMTimeScale(int16Format.sampleRate))
                continuation.yield(AnalyzerInput(buffer: buf, bufferStartTime: ts))
            }
        }
        continuation.finish()
    }

    // results 収集タスク（analyzeSequence と並行）
    let resultsTask = Task {
        for try await result in transcriber.results where result.isFinal {
            let text = String(result.text.characters)
                .trimmingCharacters(in: .whitespacesAndNewlines)
            if !text.isEmpty {
                print(text)
                fflush(stdout)
            }
        }
    }

    do {
        _ = try await analyzer.analyzeSequence(stream)
        try await analyzer.finalizeAndFinishThroughEndOfInput()
    } catch {
        fputs("error: \(error)\n", stderr)
        exit(3)
    }

    try? await resultsTask.value
    await readerTask.value
}

// MARK: - ファイルモード

@available(macOS 26, *)
func runFile(url: URL, localeID: String) async {
    let transcriber = SpeechTranscriber(
        locale: Locale(identifier: localeID),
        transcriptionOptions: [],
        reportingOptions: [],
        attributeOptions: []
    )
    let analyzer = SpeechAnalyzer(modules: [transcriber])

    do {
        // locale の GeneralASR アセット未DL時に転写直後に死ぬのを防ぐ (#1103)。
        // streaming 経路と同じく、初回のみ asset を取得しておく（既存 catch で exit(3)）。
        if let install = try await AssetInventory.assetInstallationRequest(supporting: [transcriber]) {
            fputs("downloading speech assets (first run)...\n", stderr)
            try await install.downloadAndInstall()
        }
        let audioFile = try AVAudioFile(forReading: url)

        let transcript = try await withThrowingTaskGroup(of: [String].self) { group in
            group.addTask {
                _ = try await analyzer.analyzeSequence(from: audioFile)
                try await analyzer.finalizeAndFinishThroughEndOfInput()
                return []
            }
            group.addTask {
                var lines: [String] = []
                for try await result in transcriber.results where result.isFinal {
                    let text = String(result.text.characters)
                        .trimmingCharacters(in: .whitespacesAndNewlines)
                    if !text.isEmpty { lines.append(text) }
                }
                return lines
            }
            var collected: [String] = []
            for try await lines in group { collected += lines }
            return collected
        }

        print(transcript.joined(separator: "\n"))
    } catch {
        fputs("error: \(error)\n", stderr)
        exit(3)
    }
}

// MARK: - ヘルパ

func makeInt16Buffer(format: AVAudioFormat, frames: AVAudioFrameCount, data: Data) -> AVAudioPCMBuffer? {
    guard let buf = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: frames) else { return nil }
    buf.frameLength = frames
    data.withUnsafeBytes { ptr in
        guard let src = ptr.bindMemory(to: Int16.self).baseAddress,
              let dst = buf.int16ChannelData?[0] else { return }
        dst.update(from: src, count: Int(frames))
    }
    return buf
}
