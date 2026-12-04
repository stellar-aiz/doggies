import AVFoundation
import SwiftUI

/// 1 回の録音。音源ごとの長さを見せ、文字起こしを実行して結果と所要時間・電池の減りを残す。
struct RecordingDetailView: View {
    let sessionDirectory: URL

    @State private var sourceInfo: [AudioSource: String] = [:]
    @State private var exportableFiles: [URL] = []
    @State private var transcript: String?
    @State private var status: String?
    @State private var isTranscribing = false

    private var transcriptURL: URL { sessionDirectory.appending(path: RecordingStore.transcriptFileName) }

    var body: some View {
        List {
            Section("音源") {
                ForEach(AudioSource.allCases, id: \.self) { source in
                    LabeledContent(source.label, value: sourceInfo[source] ?? "なし")
                }
            }
            Section("文字起こし") {
                Button(isTranscribing ? "文字起こし中…" : "端末で文字起こしする") {
                    Task { await transcribe() }
                }
                .disabled(isTranscribing)
                if let status {
                    Text(status).font(.footnote)
                }
                if let transcript {
                    Text(transcript).font(.footnote).textSelection(.enabled)
                }
            }
            Section("書き出し") {
                ShareLink(items: exportableFiles) {
                    Label("wav・transcript・broadcast.log を共有", systemImage: "square.and.arrow.up")
                }
            }
        }
        .navigationTitle(sessionDirectory.lastPathComponent)
        .onAppear(perform: reload)
    }

    /// ファイルを読むのは開いたときと文字起こしの後だけ（body の再計算のたびに wav を開かない）
    private func reload() {
        sourceInfo = Dictionary(uniqueKeysWithValues: AudioSource.allCases.compactMap { source in
            describe(sessionDirectory.appending(path: source.fileName)).map { (source, $0) }
        })
        let names = AudioSource.allCases.map(\.fileName) + [RecordingStore.transcriptFileName, RecordingStore.logFileName]
        exportableFiles = names
            .map { sessionDirectory.appending(path: $0) }
            .filter { FileManager.default.fileExists(atPath: $0.path(percentEncoded: false)) }
        transcript = try? String(contentsOf: transcriptURL, encoding: .utf8)
    }

    private func transcribe() async {
        isTranscribing = true
        defer { isTranscribing = false }
        let log = SessionLog(sessionDirectory: sessionDirectory)
        UIDevice.current.isBatteryMonitoringEnabled = true
        let batteryBefore = UIDevice.current.batteryLevel
        let clock = ContinuousClock()
        let started = clock.now
        log.write("文字起こし開始 battery=\(batteryBefore)")
        do {
            let lines = try await Transcription.transcribe(sessionDirectory: sessionDirectory)
            try Transcription.render(lines).write(to: transcriptURL, atomically: true, encoding: .utf8)
            let elapsed = clock.now - started
            let batteryAfter = UIDevice.current.batteryLevel
            let summary = "\(lines.count) 行 / \(elapsed.formatted(.units(allowed: [.minutes, .seconds]))) / 電池 \(batteryBefore) → \(batteryAfter)"
            log.write("文字起こし完了 \(summary)")
            status = summary
        } catch {
            log.write("文字起こし失敗 \(error)")
            status = "失敗: \(error.localizedDescription)"
        }
        reload()
    }

    private func describe(_ url: URL) -> String? {
        guard let file = try? AVAudioFile(forReading: url) else { return nil }
        let seconds = Double(file.length) / file.fileFormat.sampleRate
        let bytes = (try? url.resourceValues(forKeys: [.fileSizeKey]).fileSize) ?? 0
        return "\(Duration.seconds(seconds).formatted(.time(pattern: .hourMinuteSecond))) / \(ByteCountFormatter.string(fromByteCount: Int64(bytes), countStyle: .file))"
    }
}
