import AVFoundation
import Speech

/// 文字起こしの 1 発話。`start` は配信開始からの秒数（2 音源で共通の時刻）。
struct TranscriptLine: Sendable {
    let start: Double
    let source: AudioSource
    let text: String
}

/// 録音済みの wav を端末内の SpeechTranscriber で文字起こしする（#2359）。
///
/// 音源ごとに文字起こしし、時刻順に並べて `[remote]` / `[onsite]` の札を付ける。
/// 出力は `shepherd listen` の transcript と同じ 1 行 1 発話で、PC の `shepherd ingest` に
/// そのまま渡せる。
enum Transcription {
    static let locale = Locale(identifier: "ja-JP")

    static func transcribe(sessionDirectory: URL) async throws -> [TranscriptLine] {
        guard let supported = await SpeechTranscriber.supportedLocale(equivalentTo: locale) else {
            throw TranscriptionError.unsupportedLocale(locale.identifier)
        }
        // 日本語モデルは音源によらず同じなので、取得の確認は 1 回だけ（初回だけ実際に取得する）
        let probe = SpeechTranscriber(locale: supported, preset: .transcription)
        if let request = try await AssetInventory.assetInstallationRequest(supporting: [probe]) {
            try await request.downloadAndInstall()
        }
        var lines: [TranscriptLine] = []
        // 1 本ずつ（2 本同時に解析するとメモリと電池を倍使う）
        for source in AudioSource.allCases {
            let url = sessionDirectory.appending(path: source.fileName)
            guard FileManager.default.fileExists(atPath: url.path(percentEncoded: false)) else { continue }
            lines += try await transcribe(file: url, source: source, locale: supported)
        }
        return lines.sorted { $0.start < $1.start }
    }

    static func render(_ lines: [TranscriptLine]) -> String {
        lines.map { "\($0.source.label) \($0.text)" }.joined(separator: "\n") + "\n"
    }

    private static func transcribe(file url: URL, source: AudioSource, locale: Locale) async throws -> [TranscriptLine] {
        let transcriber = SpeechTranscriber(locale: locale, preset: .transcription)
        let audio = try AVAudioFile(forReading: url)
        let analyzer = SpeechAnalyzer(modules: [transcriber])

        let collector = Task {
            var lines: [TranscriptLine] = []
            for try await result in transcriber.results where result.isFinal {
                let text = String(result.text.characters).trimmingCharacters(in: .whitespacesAndNewlines)
                guard !text.isEmpty else { continue }
                lines.append(TranscriptLine(start: result.range.start.seconds, source: source, text: text))
            }
            return lines
        }
        do {
            if let end = try await analyzer.analyzeSequence(from: audio) {
                try await analyzer.finalizeAndFinish(through: end)
            } else {
                await analyzer.cancelAndFinishNow()
            }
        } catch {
            collector.cancel()
            throw error
        }
        return try await collector.value
    }
}

enum TranscriptionError: LocalizedError {
    case unsupportedLocale(String)

    var errorDescription: String? {
        switch self {
        case .unsupportedLocale(let id): "この端末の SpeechTranscriber は \(id) に対応していない"
        }
    }
}
